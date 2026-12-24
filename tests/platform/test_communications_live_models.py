"""Grok Voice and Gemini Live on a phone call, against scripted models speaking their protocols."""

from __future__ import annotations

import base64
import json
import math
import threading
from array import array

import pytest

from nova.communications import gemini_live, grok_live, phrases
from nova.communications.assemble import build_gateway, missing_credentials
from nova.communications.audio import ModelToPhone, PhoneToModel, encode_sample
from nova.communications.contracts import (
    CallHooks,
    ProviderError,
    VoiceSessionRequest,
)
from nova.communications.live_relay import LOOKUP_TOOL
from nova.communications.media import bridge
from nova.communications.spec import parse_communications
from nova.communications.store import CommsStore
from nova.audit import AuditLog
from nova.errors import SpecError

from tests.platform.test_communications_live import Scripted, wait_for

REQUEST = VoiceSessionRequest(call_id="call-1", tenant_id="acme", agent="caller",
                              instructions="Help with the order.", voice="marin",
                              language="en-US", delegation=True)
MEDIA_URL = "wss://calls.acme.example/media/x"
SILENCE = base64.b64encode(b"\xff" * 160).decode()


class Rig:
    """One engine between a scripted carrier stream and a scripted model."""

    def __init__(self, engine, hello, request=REQUEST):
        self.media, self.model = Scripted(), Scripted()
        self.said, self.heard, self.opted, self.ended, self.asked = [], [], [], [], []
        self.connected, self.failed = [], []
        self.clock = [100.0]
        self.voice = engine(api_key="k-secret", media_url=MEDIA_URL,
                            connector=lambda url, headers: (self.connected.append((url, headers)),
                                                            self.model)[1])
        self.hooks = CallHooks(
            answer=lambda q: (self.asked.append(q), "Refunds within 30 days.")[1],
            opt_out=self.opted.append, end_call=lambda: self.ended.append(True),
            heard=lambda who, text: self.heard.append((who, text)),
            said=lambda who, text: self.said.append((who, text)))
        relay, rig = engine.relay, self

        class Clocked(relay):
            def __init__(self, **kwargs):
                super().__init__(**kwargs, clock=lambda: rig.clock[0])

        self.voice.relay = Clocked
        self.request = request
        if hello:
            self.model.push(hello)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            self.voice.converse(self.media, "MZ1", self.request, self.hooks)
        except ProviderError as exc:
            self.failed.append(str(exc))

    def start(self):
        self.thread.start()
        return self

    def hang_up(self):
        self.media.push({"event": "stop"})
        self.thread.join(timeout=5)
        assert not self.thread.is_alive()

    def caller_says(self, payload=SILENCE, track="inbound"):
        self.media.push({"event": "media", "media": {"track": track, "payload": payload}})

    def played(self):
        return [m["media"]["payload"] for m in self.media.json_sent() if m["event"] == "media"]

    def cleared(self):
        return [m for m in self.media.json_sent() if m["event"] == "clear"]


GROK_HELLO = {"type": "session.updated", "session": {"audio": {
    "input": {"format": {"type": "audio/pcmu"}}, "output": {"format": {"type": "audio/pcmu"}}}}}
ENGINES = [(grok_live.GrokLiveVoice, GROK_HELLO), (gemini_live.GeminiLiveVoice, {"setupComplete": {}})]


@pytest.fixture
def grok():
    rig = Rig(*ENGINES[0]).start()
    yield rig
    rig.hang_up()


@pytest.fixture
def gemini():
    rig = Rig(*ENGINES[1]).start()
    yield rig
    rig.hang_up()


# -- both ------------------------------------------------------------------------------------


@pytest.mark.parametrize("engine, hello", ENGINES)
def test_the_key_travels_in_a_header_and_never_in_the_url(engine, hello):
    rig = Rig(engine, hello).start()
    rig.hang_up()
    url, headers = rig.connected[0]
    assert url.startswith("wss://") and "k-secret" not in url
    assert any("k-secret" in value for value in headers.values())


@pytest.mark.parametrize("engine, hello", ENGINES)
def test_a_model_that_drops_mid_call_fails_the_engine_so_another_can_take_over(engine, hello):
    rig = Rig(engine, hello).start()
    wait_for(lambda: len(rig.model.sent) >= 2, "the greeting request")
    rig.model.close()
    rig.thread.join(timeout=5)
    assert rig.failed and "dropped" in rig.failed[0]


@pytest.mark.parametrize("engine, hello", ENGINES)
def test_a_caller_hanging_up_is_not_a_failure(engine, hello):
    rig = Rig(engine, hello).start()
    rig.media.close()
    rig.thread.join(timeout=5)
    assert not rig.failed


@pytest.mark.parametrize("engine, refusal", [
    (grok_live.GrokLiveVoice, {"type": "error", "error": {"message": "bad key"}}),
    (gemini_live.GeminiLiveVoice, {"error": {"message": "bad key"}}),
])
def test_a_refused_session_says_why(engine, refusal):
    rig = Rig(engine, refusal).start()
    rig.thread.join(timeout=5)
    assert rig.failed and "bad key" in rig.failed[0]


@pytest.mark.parametrize("engine, hello", ENGINES)
def test_without_knowledge_no_tool_is_offered(engine, hello):
    rig = Rig(engine, hello, VoiceSessionRequest(
        call_id="c", tenant_id="t", agent="a", instructions="Hi.", voice="", language="",
        delegation=False)).start()
    rig.hang_up()
    assert LOOKUP_TOOL not in rig.model.sent[0]


# -- Grok Voice ------------------------------------------------------------------------------


def grok_words(rig, text, status="completed", output=()):
    rig.model.push({"type": "response.output_audio_transcript.delta", "delta": text})
    rig.model.push({"type": "response.done", "response": {"status": status, "output": list(output)}})


def test_grok_opens_with_our_rules_on_phone_audio_and_speaks_first(grok):
    wait_for(lambda: len(grok.model.sent) >= 3, "the opening")
    setup, hello, go = grok.model.json_sent()[:3]
    session = setup["session"]
    assert session["instructions"].startswith("Help with the order.")
    assert session["voice"] == "ara"  # "marin" is another vendor's voice
    assert session["audio"]["input"]["format"] == session["audio"]["output"]["format"] == {
        "type": "audio/pcmu"}
    assert [t["name"] for t in session["tools"]] == [LOOKUP_TOOL]
    assert hello["item"]["role"] == "user" and go == {"type": "response.create"}


def test_grok_audio_passes_untouched_and_only_the_callers_side_is_sent(grok):
    grok.caller_says("AAEC", track="outbound")
    grok.caller_says("AAEC")
    grok.model.push({"type": "response.output_audio.delta", "item_id": "i1", "delta": "f39+"})
    wait_for(lambda: grok.played() == ["f39+"], "the model's voice")
    wait_for(lambda: {"type": "input_audio_buffer.append", "audio": "AAEC"}
             in grok.model.json_sent(), "the caller's voice")
    assert sum("append" in m for m in grok.model.sent) == 1


def test_grok_interrupted_is_told_how_much_was_really_heard(grok):
    second = base64.b64encode(b"\xff" * 8000).decode()
    grok.model.push({"type": "response.output_audio.delta", "item_id": "i1", "delta": second})
    wait_for(grok.played, "the model's voice")
    grok.clock[0] += 0.25
    grok.model.push({"type": "input_audio_buffer.speech_started"})
    wait_for(lambda: grok.model.json_sent()[-1]["type"] == "conversation.item.truncate", "truncate")
    assert grok.cleared()
    cut = grok.model.json_sent()[-1]
    assert (cut["item_id"], cut["audio_end_ms"]) == ("i1", 250)


def test_grok_looks_things_up_once_and_refuses_any_other_tool(grok):
    calls = [{"type": "function_call", "call_id": "t1", "name": LOOKUP_TOOL,
              "arguments": '{"question": "refunds?"}'},
             {"type": "function_call", "call_id": "t2", "name": "issue_refund", "arguments": "{}"}]
    grok.model.push({"type": "response.function_call_arguments.done", **{
        k: v for k, v in calls[0].items() if k != "type"}})
    grok.model.push({"type": "response.output_item.done", "item": calls[0]})
    grok.model.push({"type": "response.done", "response": {"status": "completed", "output": calls}})
    wait_for(lambda: sum("function_call_output" in m for m in grok.model.sent) == 2, "results")
    wait_for(lambda: grok.model.json_sent()[-1] == {"type": "response.create"}, "the next reply")
    outputs = {m["item"]["call_id"]: json.loads(m["item"]["output"])
               for m in grok.model.json_sent() if "function_call_output" in json.dumps(m)}
    assert outputs["t1"] == {"result": "Refunds within 30 days."}
    assert "error" in outputs["t2"] and grok.asked == ["refunds?"]


def test_grok_runs_no_tool_from_a_reply_the_caller_cut_off(grok):
    grok.model.push({"type": "response.function_call_arguments.done", "call_id": "t1",
                     "name": LOOKUP_TOOL, "arguments": '{"question": "refunds?"}'})
    grok_words(grok, "Let me", status="cancelled")
    wait_for(lambda: grok.said, "the turn")
    assert grok.said == [("agent", "Let me [interrupted]")] and not grok.asked


def test_grok_partial_words_reach_the_payment_guard_but_not_the_transcript(grok):
    done = "conversation.item.input_audio_transcription.completed"
    grok.model.push({"type": done, "status": "in_progress", "transcript": "my card number"})
    grok.model.push({"type": done, "status": "completed", "transcript": "my card number is"})
    wait_for(lambda: grok.said, "the turn")
    assert grok.said == [("caller", "my card number is")]
    assert grok.heard[0] == ("caller", "my card number")


@pytest.mark.parametrize("language, words", [("en-US", "Please stop calling me."),
                                             ("ar-EG", "لا تتصلوا بي مرة أخرى")])
def test_grok_opt_out_is_kept_at_once_in_the_callers_language(language, words):
    rig = Rig(*ENGINES[0], VoiceSessionRequest(
        call_id="c", tenant_id="t", agent="a", instructions="Hi.", voice="", language=language,
        delegation=True)).start()
    rig.model.push({"type": "conversation.item.input_audio_transcription.completed",
                    "transcript": words})
    wait_for(lambda: "force_message" in rig.model.sent[-1], "the goodbye")
    assert rig.opted == [words] and not rig.ended
    assert rig.model.json_sent()[-1]["item"]["content"][0]["text"] == phrases.goodbye(language)
    rig.clock[0] += 9
    rig.thread.join(timeout=5)
    assert rig.ended


def test_after_an_opt_out_a_drop_ends_the_call_instead_of_trying_another_engine():
    rig = Rig(*ENGINES[0]).start()
    rig.model.push({"type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "Stop calling me"})
    wait_for(lambda: rig.opted, "the opt-out")
    rig.model.close()
    rig.thread.join(timeout=5)
    assert rig.ended and not rig.failed


# -- Gemini Live -----------------------------------------------------------------------------


def content(**fields):
    return {"serverContent": fields}


def test_gemini_opens_with_our_rules_and_speaks_first(gemini):
    wait_for(lambda: len(gemini.model.sent) >= 2, "the opening")
    setup, hello = gemini.model.json_sent()[:2]
    setup = setup["setup"]
    assert setup["model"] == "models/gemini-3.8-live"
    assert setup["systemInstruction"]["parts"][0]["text"].startswith("Help with the order.")
    voice = setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]
    assert voice == {"voiceName": "Kore"}
    assert "just connected" in hello["realtimeInput"]["text"]


def test_gemini_audio_is_converted_both_ways(gemini):
    gemini.caller_says()  # 20 ms of phone audio
    wait_for(lambda: "audio/pcm" in gemini.model.sent[-1], "the caller's voice")
    sent = gemini.model.json_sent()[-1]["realtimeInput"]["audio"]
    assert sent["mimeType"] == "audio/pcm;rate=16000"
    assert len(base64.b64decode(sent["data"])) == 640  # 20 ms at 16 kHz, 2 bytes a sample
    pcm = base64.b64encode(bytes(4800)).decode()  # 100 ms at 24 kHz
    gemini.model.push(content(modelTurn={"parts": [{"inlineData": {"data": pcm}}]}))
    wait_for(gemini.played, "the model's voice")
    assert 780 <= len(base64.b64decode(gemini.played()[0])) <= 800  # 100 ms at 8 kHz


def test_gemini_pieces_become_whole_turns_and_an_interruption_is_marked(gemini):
    for piece in ("Where is ", "my order?"):
        gemini.model.push(content(inputTranscription={"text": piece}))
    gemini.model.push(content(outputTranscription={"text": "It left "}))
    gemini.model.push(content(outputTranscription={"text": "today."}))
    gemini.model.push(content(turnComplete=True))
    gemini.model.push(content(outputTranscription={"text": "Also, "}))
    gemini.model.push(content(interrupted=True))
    wait_for(lambda: len(gemini.said) == 3, "three turns")
    assert gemini.said == [("caller", "Where is my order?"), ("agent", "It left today."),
                           ("agent", "Also, [interrupted]")]
    assert gemini.cleared()


def test_gemini_looks_things_up_and_refuses_any_other_tool(gemini):
    gemini.model.push({"toolCall": {"functionCalls": [
        {"id": "f1", "name": LOOKUP_TOOL, "args": {"question": "refunds?"}},
        {"id": "f2", "name": "issue_refund", "args": {}}]}})
    wait_for(lambda: "toolResponse" in gemini.model.sent[-1], "results")
    first, second = gemini.model.json_sent()[-1]["toolResponse"]["functionResponses"]
    assert (first["id"], first["response"]) == ("f1", {"result": "Refunds within 30 days."})
    assert "error" in second["response"] and gemini.asked == ["refunds?"]


def test_gemini_opt_out_is_heard_across_pieces_and_ends_the_call():
    rig = Rig(*ENGINES[1]).start()
    for piece in ("Please stop ", "calling me"):
        rig.model.push(content(inputTranscription={"text": piece}))
    wait_for(lambda: gemini_live.OPT_OUT_UPDATE in rig.model.sent[-1], "the goodbye")
    assert rig.opted == ["Please stop calling me"]
    rig.clock[0] += 9
    rig.thread.join(timeout=5)
    assert rig.ended and rig.opted == ["Please stop calling me"]


def test_gemini_keeps_the_last_words_of_a_caller_who_hangs_up():
    rig = Rig(*ENGINES[1]).start()
    rig.model.push(content(inputTranscription={"text": "Thanks, bye"}))
    wait_for(lambda: rig.heard, "the words")
    rig.hang_up()
    assert rig.said == [("caller", "Thanks, bye")]


# -- audio -----------------------------------------------------------------------------------


def tone(hz, rate, seconds=0.25, level=12000):
    return array("h", (round(level * math.sin(2 * math.pi * hz * n / rate))
                       for n in range(int(rate * seconds))))


def loudness(samples):
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def linear(ulaw):
    return array("h", PhoneToModel().convert(ulaw))[1::2]


def test_mu_law_matches_the_standards_reference_points():
    assert [encode_sample(s) for s in (0, -1, 32767, -32768, 1000, -1000)] == [
        0xFF, 0x7F, 0x80, 0x00, 0xCE, 0x4E]
    decoded = linear(bytes(range(256)))
    assert (decoded[0x00], decoded[0x80], decoded[0xFF]) == (-32124, 32124, 0)
    assert all(encode_sample(value) in (code, 0xFF) for code, value in enumerate(decoded))


def test_a_voice_tone_survives_and_a_too_high_one_is_filtered_out():
    kept = linear(ModelToPhone().convert(tone(1000, 24000).tobytes()))[50:]
    assert 0.93 < loudness(kept) / loudness(tone(1000, 24000)) < 1.07
    hiss = linear(ModelToPhone().convert(tone(7000, 24000).tobytes()))[50:]
    assert loudness(hiss) < 0.02 * loudness(tone(7000, 24000))


def test_chunk_boundaries_do_not_change_the_audio():
    pcm = tone(440, 24000).tobytes()
    pieces = ModelToPhone()
    split = b"".join(pieces.convert(pcm[at:at + 997]) for at in range(0, len(pcm), 997))
    assert split == ModelToPhone().convert(pcm)


# -- declaring, building, and one call through the real gateway ------------------------------


def declaration(engine, **profile):
    return {"communications": {
        "allow_test_providers": True, "voice_providers": [engine],
        "telephony_providers": ["mock-telephony"], "caller_ids": ["+15555550100"],
        "disclosure": "This is Acme's AI assistant.",
        "purposes": [{"id": "support", "instructions": "Help."}],
        "agents": [{"agent": "caller", "telephony": "mock-telephony", "caller_id": "+15555550100",
                    "voice": {"primary": engine}, "purposes": ["support"],
                    "contact_groups": ["customers"], **profile}]}}


@pytest.mark.parametrize("engine, key, socket", [
    ("grok-live", "XAI_API_KEY", "/media/grok-live"),
    ("gemini-live", "GEMINI_API_KEY", "/media/gemini-live"),
])
def test_an_engine_is_built_only_with_its_key(tmp_path, engine, key, socket):
    raw = declaration(engine)
    raw["communications"]["grok" if engine == "grok-live" else "gemini"] = {"model": "own-model-1"}
    spec = parse_communications(raw)
    env = {"CALL_BRIDGE_SECRET": "s" * 32}
    assert missing_credentials(spec, env)[engine] == [key]
    audit = AuditLog(tmp_path / "audit.jsonl", tenant_id="acme")

    def build(env):
        return build_gateway(spec, store=CommsStore(tmp_path / "c.db", tenant_id="acme"),
                             audit=audit, env=env, public_url="https://calls.acme.example")

    assert engine not in build(env).voices
    voice = build({**env, key: "k"}).voices[engine]
    assert voice.model == "own-model-1"
    assert voice.bridge_target("c1", "t").url == f"wss://calls.acme.example{socket}"


def test_gemini_refuses_calls_longer_than_its_connection_lasts():
    parse_communications(declaration("grok-live", max_call_seconds=1800))
    with pytest.raises(SpecError, match="540 or less"):
        parse_communications(declaration("gemini-live", max_call_seconds=600))


# -- the runtime's own engines, which these follow -------------------------------------------


def test_the_wire_contract_matches_the_runtimes_own_engines():
    runtime_grok = pytest.importorskip("speech.voice.grok_live")
    runtime_gemini = pytest.importorskip("speech.voice.gemini_live")
    assert (grok_live.DEFAULT_MODEL, grok_live.DEFAULT_VOICE, grok_live.VOICES) == (
        runtime_grok.DEFAULT_GROK_LIVE_MODEL, runtime_grok.DEFAULT_GROK_LIVE_VOICE,
        runtime_grok.GROK_LIVE_VOICES)
    assert (gemini_live.DEFAULT_MODEL, gemini_live.DEFAULT_VOICE, gemini_live.VOICES) == (
        runtime_gemini.DEFAULT_GEMINI_LIVE_MODEL, runtime_gemini.DEFAULT_GEMINI_LIVE_VOICE,
        runtime_gemini.GEMINI_LIVE_VOICES)

    def ours(engine, hello):
        rig = Rig(engine, hello).start()
        rig.hang_up()
        return rig.model.json_sent()[0]

    mine, theirs = ours(*ENGINES[0])["session"], runtime_grok.build_session_update({})["session"]
    assert set(mine) == set(theirs) and set(mine["audio"]["input"]) == set(theirs["audio"]["input"])
    assert mine["turn_detection"] == theirs["turn_detection"]
    mine, theirs = ours(*ENGINES[1])["setup"], runtime_gemini.build_gemini_setup({})
    assert set(mine) <= set(theirs)
    assert mine["generationConfig"] == theirs["generationConfig"]


@pytest.mark.parametrize("engine, hello", ENGINES)
def test_a_stream_without_the_calls_token_never_reaches_the_model(tmp_path, engine, hello):
    spec = parse_communications(declaration(engine.id))
    rig = Rig(engine, hello)
    from nova.communications import CallGateway

    gateway = CallGateway(spec, CommsStore(tmp_path / "c.db", tenant_id="acme"),
                          AuditLog(tmp_path / "audit.jsonl", tenant_id="acme"), {},
                          voices={engine.id: rig.voice}, call_secret=b"s" * 32)
    rig.media.push({"event": "start", "streamSid": "MZ1", "start": {
        "customParameters": {"call_id": "guess", "token": "guess"}}})
    bridge(gateway, rig.media, f"/media/{engine.id}")
    assert not rig.connected and rig.media.closed


def test_a_call_dropped_mid_conversation_is_carried_on_by_the_next_engine(tmp_path):
    """The first engine had already connected, which used to make the gateway turn the second
    one away and leave the caller in silence."""
    from nova.communications import CallGateway, CallStatus, Contact
    from nova.communications.mock import MockTelephony

    raw = declaration("grok-live", approval="never")
    raw["communications"]["voice_providers"] = ["grok-live", "gemini-live"]
    raw["communications"]["calling_hours"] = {"start": "00:00", "end": "23:59"}
    raw["communications"]["agents"][0]["voice"] = {"primary": "grok-live",
                                                   "fallbacks": ["gemini-live"]}
    first, second = Rig(*ENGINES[0]), Rig(*ENGINES[1])
    store = CommsStore(tmp_path / "c.db", tenant_id="acme")
    store.put_contact(Contact("maria", "+15555550101", "UTC", ("customers",)))
    store.grant_consent("maria", "ai_voice", evidence="signed form", at="2026-10-01T00:00:00Z")
    carrier = MockTelephony()
    gateway = CallGateway(parse_communications(raw), store,
                          AuditLog(tmp_path / "audit.jsonl", tenant_id="acme"),
                          {carrier.id: carrier}, call_secret=b"s" * 32,
                          voices={"grok-live": first.voice, "gemini-live": second.voice})
    record = gateway.request_call(agent="caller", contact_id="maria", purpose="support",
                                  idempotency_key="k1").record
    store.advance(record.call_id, CallStatus.ANSWERED, at="2026-10-01T00:00:01Z")
    store.set_voice(record.call_id, engine="grok-live", at="2026-10-01T00:00:01Z")

    def stream(rig, engine):
        rig.media.push({"event": "start", "streamSid": f"MZ-{engine}", "start": {
            "customParameters": {"call_id": record.call_id,
                                 "token": gateway.call_token(record.call_id)}}})
        thread = threading.Thread(target=bridge, daemon=True,
                                  args=(gateway, rig.media, f"/media/{engine}"))
        thread.start()
        return thread

    thread = stream(first, "grok-live")
    grok_words(first, "Your order left today.")
    wait_for(lambda: store.turns(record.call_id), "the first engine's words")
    first.model.close()
    thread.join(timeout=5)
    assert len(carrier.redirected) == 1

    thread = stream(second, "gemini-live")
    wait_for(lambda: len(second.model.sent) >= 2, "the second engine to start")
    prompt = second.model.json_sent()[0]["setup"]["systemInstruction"]["parts"][0]["text"]
    assert "agent: Your order left today." in prompt and "already in progress" in prompt
    second.media.push({"event": "stop"})
    thread.join(timeout=5)

    # Bound once: the same proof does not open a second session on the call.
    third = Rig(*ENGINES[1])
    gateway.voices["gemini-live"] = third.voice
    stream(third, "gemini-live").join(timeout=5)
    assert not third.connected
