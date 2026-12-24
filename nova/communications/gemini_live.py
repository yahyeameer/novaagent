"""Gemini Live (Google) as a voice engine, over the media bridge.

One model hears and speaks. It takes 16 kHz PCM and answers in 24 kHz, so ``audio.py``
converts to and from the phone's mu-law. The wire contract follows the runtime's own Gemini
engine (``speech/voice/gemini_live.py``); ``tests/platform/test_communications_live_models.py``
fails if the two drift apart.

Google closes one connection after about ten minutes. ``spec_vendors.py`` therefore refuses
an agent whose calls may run longer than :data:`MAX_CALL_SECONDS` on this engine.

Vendor contract: https://ai.google.dev/api/live
"""

from __future__ import annotations

import base64
import binascii

from nova.communications.audio import ModelToPhone, PhoneToModel
from nova.communications.contracts import ProviderError
from nova.communications.live_relay import (
    LOOKUP_DESCRIPTION,
    LOOKUP_SCHEMA,
    LOOKUP_TOOL,
    OPENING,
    LiveRelay,
    LiveVoice,
    instructions_for,
    pick_voice,
)

SOCKET = ("wss://generativelanguage.googleapis.com/ws/"
          "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
DEFAULT_MODEL = "gemini-3.8-live"
VOICES = (
    "Puck", "Kore", "Charon", "Fenrir", "Aoede", "Leda", "Orus", "Zephyr", "Callirrhoe",
    "Autonoe", "Enceladus", "Iapetus", "Umbriel", "Algieba", "Despina", "Erinome", "Algenib",
    "Rasalgethi", "Laomedeia", "Achernar", "Alnilam", "Schedar", "Gacrux", "Pulcherrima",
    "Achird", "Zubenelgenubi", "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
)
DEFAULT_VOICE = "Kore"
MAX_CALL_SECONDS = 540
INPUT_TYPE = "audio/pcm;rate=16000"
OPT_OUT_UPDATE = ("(The caller has asked not to be called again. Confirm in one short sentence, in "
                  "their language, that they will not be called again, say goodbye, and say "
                  "nothing more.)")


class GeminiCall(LiveRelay):
    label = "Gemini Live"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._up, self._down = PhoneToModel(), ModelToPhone()
        #: Words of the turn in progress. Gemini sends them in pieces and marks no end.
        self._words = {"caller": "", "agent": ""}

    def setup(self) -> dict:
        voice = pick_voice(self._request.voice, VOICES, DEFAULT_VOICE)
        setup: dict = {
            "model": f"models/{self._model_name}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
            "systemInstruction": {"parts": [{"text": instructions_for(self._request)}]},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
        if self._request.delegation:
            setup["tools"] = [{"functionDeclarations": [{
                "name": LOOKUP_TOOL, "description": LOOKUP_DESCRIPTION,
                "parameters": LOOKUP_SCHEMA}]}]
        return {"setup": setup}

    def accepted(self, message: dict) -> bool:
        if "error" in message:
            raise ProviderError(f"Gemini Live refused the call: {str(message['error'])[:300]}")
        return "setupComplete" in message

    def greet(self) -> None:
        self.to_model({"realtimeInput": {"text": OPENING}})

    def say_goodbye(self) -> None:
        self.to_model({"realtimeInput": {"text": OPT_OUT_UPDATE}})

    def send_audio(self, payload: str) -> None:
        try:
            ulaw = base64.b64decode(payload)
        except (binascii.Error, ValueError):
            return
        self.to_model({"realtimeInput": {"audio": {
            "mimeType": INPUT_TYPE,
            "data": base64.b64encode(self._up.convert(ulaw)).decode("ascii")}}})

    def handle(self, message: dict) -> None:
        content = message.get("serverContent") or {}
        if content:
            self._content(content)
        calls = (message.get("toolCall") or {}).get("functionCalls") or []
        if calls:
            self.to_model({"toolResponse": {"functionResponses": [
                {"id": call.get("id"), "name": call.get("name"),
                 "response": self.lookup(call.get("name"), call.get("args"))}
                for call in calls]}})

    def _content(self, content: dict) -> None:
        if content.get("interrupted"):
            self.stop_playing()
            self._down.reset()
            self._flush("agent", " [interrupted]")
        heard = str((content.get("inputTranscription") or {}).get("text") or "")
        if heard:
            self._words["caller"] += heard
            self.guard("caller", self._words["caller"])
            # Not at the end of the turn: the model may answer before it is marked.
            self.check_opt_out(self._words["caller"])
        spoken = str((content.get("outputTranscription") or {}).get("text") or "")
        if spoken:
            self._flush("caller")
            self._words["agent"] += spoken
            self.guard("agent", self._words["agent"])
        for part in (content.get("modelTurn") or {}).get("parts") or []:
            data = (part.get("inlineData") or {}).get("data")
            ulaw = self._down.convert(base64.b64decode(data)) if data else b""
            if ulaw:
                self.play(base64.b64encode(ulaw).decode("ascii"))
        if content.get("turnComplete"):
            self._flush("caller")
            self._flush("agent")

    def _flush(self, speaker: str, mark: str = "") -> None:
        text, self._words[speaker] = self._words[speaker], ""
        if text.strip():
            self.turn(speaker, text.strip() + mark)

    def run(self) -> None:
        try:
            super().run()
        finally:
            # The last words before either side hung up.
            self._flush("caller")
            self._flush("agent")


class GeminiLiveVoice(LiveVoice):
    id = "gemini-live"
    relay = GeminiCall
    default_model = DEFAULT_MODEL

    def address(self) -> tuple[str, dict[str, str]]:
        return SOCKET, {"x-goog-api-key": self._key}
