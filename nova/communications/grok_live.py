"""Grok Voice (xAI) as a voice engine, over the media bridge.

One model hears and speaks. xAI takes the phone's own 8 kHz mu-law in both directions, so
audio passes through untouched. The wire contract follows the runtime's own Grok voice
engine (``speech/voice/grok_live.py``), which people use on the desktop and in the terminal;
``tests/platform/test_communications_live_models.py`` fails if the two drift apart.

Vendor contract: https://docs.x.ai/developers/model-capabilities/audio/speech-to-speech
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from typing import Callable, ClassVar

from nova.communications import phrases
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

log = logging.getLogger(__name__)

SOCKET = "wss://api.x.ai/v1/realtime"
DEFAULT_MODEL = "grok-voice-latest"
VOICES = ("eve", "ara", "rex", "sal", "leo")
DEFAULT_VOICE = "ara"
#: xAI fixes this format at 8 kHz, so no rate is sent.
PHONE_AUDIO = {"type": "audio/pcmu"}
SILENCE_MS = 700
#: mu-law is one byte a sample.
BYTES_PER_MS = 8


class GrokCall(LiveRelay):
    label = "Grok Voice"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        #: Tool calls whose response has not finished: call id -> (tool, arguments).
        self._calls: dict[str, tuple[str, str]] = {}
        #: What the model has said in the response in progress.
        self._words = ""
        self._item = ""
        self._item_from = 0.0
        self._plays_until = 0.0

    def setup(self) -> dict:
        tools = [{"type": "function", "name": LOOKUP_TOOL, "description": LOOKUP_DESCRIPTION,
                  "parameters": LOOKUP_SCHEMA}] if self._request.delegation else []
        return {"type": "session.update", "session": {
            "voice": pick_voice(self._request.voice, VOICES, DEFAULT_VOICE),
            "instructions": instructions_for(self._request),
            "turn_detection": {"type": "server_vad", "silence_duration_ms": SILENCE_MS},
            "audio": {"input": {"format": dict(PHONE_AUDIO),
                                "transcription": {"model": "grok-transcribe"}},
                      "output": {"format": dict(PHONE_AUDIO)}},
            "tools": tools}}

    def accepted(self, message: dict) -> bool:
        if message.get("type") == "error":
            raise ProviderError(f"Grok Voice refused the call: {_reason(message)}")
        if message.get("type") != "session.updated":
            return False
        audio = (message.get("session") or {}).get("audio") or {}
        for side in ("input", "output"):
            kind = ((audio.get(side) or {}).get("format") or {}).get("type")
            if kind and kind != PHONE_AUDIO["type"]:
                raise ProviderError(f"Grok Voice set {kind} for {side}, not phone audio")
        return True

    def greet(self) -> None:
        self.to_model({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": OPENING}]}})
        self.to_model({"type": "response.create"})

    def send_audio(self, payload: str) -> None:
        self.to_model({"type": "input_audio_buffer.append", "audio": payload})

    def say_goodbye(self) -> None:
        """Exact words, spoken without another pass through the model."""
        self.to_model({"type": "response.cancel"})
        self.stop_playing()
        self.to_model({"type": "conversation.item.create", "item": {
            "type": "force_message", "role": "assistant", "interruptible": False,
            "content": [{"type": "output_text",
                         "text": phrases.goodbye(self._request.language)}]}})

    def handle(self, message: dict) -> None:
        handler = self._HANDLERS.get(str(message.get("type")))
        if handler is not None:
            handler(self, message)

    def _partial(self, message: dict) -> None:
        self.guard("caller", str(message.get("transcript") or ""))

    def _caller_said(self, message: dict) -> None:
        # Repeated as "in_progress" while the caller is still talking; only the last counts.
        if message.get("status") == "in_progress":
            self._partial(message)
        else:
            self.turn("caller", str(message.get("transcript") or ""))

    def _speaking(self, message: dict) -> None:
        self._words += str(message.get("delta") or "")
        self.guard("agent", self._words)

    def _reported(self, message: dict) -> None:
        log.warning("Grok Voice reported an error mid-call: %s", _reason(message))

    def _audio(self, message: dict) -> None:
        payload = message.get("delta") or message.get("audio")
        if not payload:
            return
        starts = max(self._clock(), self._plays_until)
        item = str(message.get("item_id") or "")
        if item != self._item:
            self._item, self._item_from = item, starts
        self._plays_until = starts + len(payload) * 3 / 4 / BYTES_PER_MS / 1000
        self.play(payload)

    def _interrupted(self, _message: dict) -> None:
        """Audio arrives faster than it plays. Tell the model how much was really heard, or it
        believes it finished a sentence the caller cut off."""
        now = self._clock()
        self.stop_playing()
        if self._item and now < self._plays_until:
            self.to_model({"type": "conversation.item.truncate", "item_id": self._item,
                           "content_index": 0,
                           "audio_end_ms": max(0, int((now - self._item_from) * 1000))})
        self._plays_until, self._item = now, ""

    def _note_call(self, call) -> None:
        if isinstance(call, dict) and call.get("call_id") and \
                call.get("type") in ("function_call", "response.function_call_arguments.done"):
            name, arguments = self._calls.get(call["call_id"], ("", ""))
            self._calls[call["call_id"]] = (str(call.get("name") or name),
                                            str(call.get("arguments") or arguments))

    def _finished(self, message: dict) -> None:
        """Run the tools of a response that completed. One the caller interrupted runs none."""
        response = message.get("response") or {}
        words, self._words = self._words.strip(), ""
        if words:
            cut = response.get("status") in ("cancelled", "incomplete")
            self.turn("agent", words + (" [interrupted]" if cut else ""))
        for item in response.get("output") or []:
            self._note_call(item)
        calls, self._calls = self._calls, {}
        if response.get("status") != "completed" or not calls or self.opted_out:
            return
        for call_id, (tool, arguments) in calls.items():
            try:
                parsed = json.loads(arguments or "{}")
            except ValueError:
                parsed = {}
            self.to_model({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": call_id,
                "output": json.dumps(self.lookup(tool, parsed), ensure_ascii=False)}})
        self.to_model({"type": "response.create"})

    #: Event -> handler. Both spellings of the audio events are in use, as in the runtime.
    _HANDLERS: ClassVar[dict[str, Callable[[GrokCall, dict], None]]] = {
        "response.output_audio.delta": _audio,
        "response.audio.delta": _audio,
        "response.output_audio_transcript.delta": _speaking,
        "response.audio_transcript.delta": _speaking,
        "input_audio_buffer.speech_started": _interrupted,
        "conversation.item.input_audio_transcription.updated": _partial,
        "conversation.item.input_audio_transcription.completed": _caller_said,
        "response.function_call_arguments.done": _note_call,
        "response.output_item.done": lambda self, message: self._note_call(message.get("item")),
        "response.done": _finished,
        "error": _reported,
    }


def _reason(message: dict) -> str:
    error = message.get("error")
    if isinstance(error, dict):
        error = error.get("message") or error.get("code")
    return str(error or message.get("message") or "no reason given")[:300]


class GrokLiveVoice(LiveVoice):
    id = "grok-live"
    relay = GrokCall
    default_model = DEFAULT_MODEL

    def address(self) -> tuple[str, dict[str, str]]:
        return (f"{SOCKET}?{urllib.parse.urlencode({'model': self.model})}",
                {"Authorization": f"Bearer {self._key}"})
