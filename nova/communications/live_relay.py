"""What every directly connected speech-to-speech model shares on a phone call.

The carrier streams the call to the media bridge; a :class:`LiveRelay` passes the caller's
audio to the model and the model's voice back. A subclass knows one vendor's messages and
nothing else. The rules live here, so they are the same whichever model talks:

* **Knowledge** is reached through one tool, ``lookup_knowledge(question)``: the read-only,
  audited lookup every engine uses. Any other tool is refused, so nothing said on a call
  makes the gateway act.
* **Spoken opt-outs** are caught in the caller's transcript. The contact is suppressed at
  once, the caller hears a goodbye, and the call ends whether or not the model cooperates.
* **The transcript**, both sides, feeds the redacting transcriber and the payment guard.
* **A model that drops mid-call** fails the engine, so the call moves to the agent's next
  one instead of leaving the caller in silence.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from abc import ABC, abstractmethod
from contextlib import suppress
from typing import Any, Callable, Mapping, Optional

from nova.communications import phrases
from nova.communications.contracts import (
    CallHooks,
    MediaChannel,
    ProviderError,
    StreamTarget,
    StreamVoiceEngine,
    VoiceSessionRequest,
)

log = logging.getLogger(__name__)

#: Opens a WebSocket. Injectable so tests never touch the network.
Connector = Callable[[str, Mapping[str, str]], MediaChannel]

LOOKUP_TOOL = "lookup_knowledge"
LOOKUP_DESCRIPTION = ("Look up a fact about the company. Returns the matching passages, or says "
                      "nothing was found.")
LOOKUP_SCHEMA = {"type": "object", "required": ["question"], "properties": {
    "question": {"type": "string", "description": "What to look up, in a full sentence."}}}
OPENING = "(The call has just connected. Greet them and say why you are calling.)"
#: Seconds the caller gets to hear the goodbye before the call is ended.
GOODBYE_SECONDS = 8.0
START_TIMEOUT = 10.0

CALL_RULES = (
    "You are on a live phone call; the caller has already heard that you are an AI. Keep "
    "replies short and spoken. Never read out or ask for card, bank or identity numbers. If "
    "the caller asks not to be called again, say they will not be, say goodbye, and stop."
)
_FACTS = (
    " For any fact about the company, call lookup_knowledge and answer only from what it "
    "returns; if it does not cover the question, say you don't have that and offer to follow "
    "up in writing. Never invent a fact."
)
_NO_FACTS = (
    " You cannot look anything up on this call. For any fact about the company that is not in "
    "these instructions, say you don't have that and offer to follow up in writing."
)


def connect(url: str, headers: Mapping[str, str]) -> MediaChannel:
    from nova.communications.ws import connect as open_socket

    return open_socket(url, headers)


def instructions_for(request: VoiceSessionRequest) -> str:
    text = f"{request.instructions}\n\n{CALL_RULES}{_FACTS if request.delegation else _NO_FACTS}"
    if request.language:
        text += f" Speak in this language: {request.language}."
    return text.strip()


def pick_voice(wanted: str, known: tuple[str, ...], default: str) -> str:
    """The agent's voice if this model has it. An agent names one voice for every engine in
    its order, so a fallback must not refuse the call over another vendor's voice name."""
    return next((name for name in known if name.lower() == wanted.strip().lower()), default)


class LiveVoice(StreamVoiceEngine):
    """A speech model reached straight from the media bridge with the tenant's own API key."""

    relay: type[LiveRelay]
    default_model = ""

    def __init__(self, *, api_key: str, media_url: str, model: str = "",
                 connector: Connector = connect) -> None:
        if not api_key:
            raise ValueError(f"{self.id} needs an API key")
        if not media_url.startswith("wss://"):
            raise ValueError(f"the media bridge URL must be public wss://, got {media_url!r}")
        self._key = api_key
        self._media_url = media_url
        self.model = model or self.default_model
        self._connector = connector

    @abstractmethod
    def address(self) -> tuple[str, dict[str, str]]:
        """The model's WebSocket URL and headers. The key goes in a header, never the URL."""

    def bridge_target(self, call_id: str, token: str) -> StreamTarget:
        return StreamTarget(self._media_url, {"call_id": call_id, "token": token})

    def converse(self, media: MediaChannel, stream_sid: str, request: VoiceSessionRequest,
                 hooks: CallHooks) -> None:
        model = self._connector(*self.address())
        try:
            self.relay(media=media, model=model, model_name=self.model, stream_sid=stream_sid,
                       request=request, hooks=hooks).run()
        finally:
            with suppress(OSError, EOFError):
                model.close()


class LiveRelay(ABC):
    """One call relayed between the carrier's stream and the model's WebSocket."""

    label = ""

    def __init__(self, *, media: MediaChannel, model: MediaChannel, model_name: str,
                 stream_sid: str, request: VoiceSessionRequest, hooks: CallHooks,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._media, self._model = media, model
        self._model_name = model_name
        self._sid = stream_sid
        self._request = request
        self._hooks = hooks
        self._clock = clock
        self._send_lock = threading.Lock()
        self._done = threading.Event()
        self._goodbye_by: Optional[float] = None
        self._dropped = ""
        self.opted_out = False

    # -- what a vendor defines ------------------------------------------------------------

    @abstractmethod
    def setup(self) -> dict:
        """The first message: instructions, voice, audio formats, the lookup tool."""

    @abstractmethod
    def accepted(self, message: dict) -> bool:
        """Whether this message says the setup took effect. Raises ``ProviderError`` if refused."""

    @abstractmethod
    def greet(self) -> None:
        """Have the model speak first."""

    @abstractmethod
    def send_audio(self, payload: str) -> None:
        """Pass on one chunk of the caller's audio: base64 mu-law, 8 kHz."""

    @abstractmethod
    def handle(self, message: dict) -> None:
        """Act on one message from the model."""

    @abstractmethod
    def say_goodbye(self) -> None:
        """Have the model confirm the opt-out and say goodbye."""

    # -- the call -------------------------------------------------------------------------

    def run(self) -> None:
        try:
            self.to_model(self.setup())
            self._await_setup()
            self.greet()
        except EOFError as exc:
            raise ProviderError(f"{self.label} closed the connection: {exc}") from exc
        reader = threading.Thread(target=self._from_model, name="live-relay", daemon=True)
        reader.start()
        try:
            self._from_caller()
        finally:
            self._done.set()
            with suppress(OSError, EOFError):
                self._model.close()  # wakes the reader
            reader.join(timeout=5)
        if self._dropped:
            if self.opted_out:
                self._end()  # never hand someone who opted out to another engine
            else:
                raise ProviderError(f"{self.label} dropped the call: {self._dropped}")

    def _await_setup(self) -> None:
        deadline = self._clock() + START_TIMEOUT
        while self._clock() < deadline:
            try:
                message = json.loads(self._model.recv(timeout=START_TIMEOUT))
            except (EOFError, TimeoutError, TypeError, ValueError) as exc:
                raise ProviderError(f"{self.label} did not start: {exc}") from exc
            if isinstance(message, dict) and self.accepted(message):
                return
        raise ProviderError(f"{self.label} did not start in time")

    def _from_caller(self) -> None:
        while not self._done.is_set():
            if self._goodbye_by is not None and self._clock() >= self._goodbye_by:
                self._end()
                return
            try:
                message = json.loads(self._media.recv(timeout=0.5))
            except TimeoutError:
                continue
            except EOFError:
                return
            except (TypeError, ValueError):
                continue
            event = message.get("event")
            media = message.get("media") or {}
            if event == "stop":
                return
            if event == "media" and media.get("payload") and \
                    media.get("track", "inbound") in ("inbound", "inbound_track"):
                try:
                    self.send_audio(media["payload"])
                except EOFError as exc:
                    self._dropped = str(exc) or "connection closed"
                    return

    def _from_model(self) -> None:
        while not self._done.is_set():
            try:
                message = json.loads(self._model.recv())
            except EOFError as exc:
                self._drop(str(exc) or "connection closed")
                return
            except (TypeError, ValueError):
                continue
            try:
                if isinstance(message, dict):
                    self.handle(message)
            except EOFError:
                return  # either side closed while we were answering; its own loop says which
            except Exception as exc:
                log.exception("%s message could not be handled", self.label)
                self._drop(f"{type(exc).__name__}: {exc}")
                return

    def _drop(self, reason: str) -> None:
        if not self._done.is_set():
            self._dropped = reason
            self._done.set()

    # -- for subclasses -------------------------------------------------------------------

    def to_model(self, message: dict) -> None:
        with self._send_lock:
            self._model.send(json.dumps(message))

    def _to_caller(self, message: dict) -> None:
        self._media.send(json.dumps(message))

    def play(self, payload: str) -> None:
        """Send the caller one chunk of the model's voice: base64 mu-law, 8 kHz."""
        self._to_caller({"event": "media", "streamSid": self._sid, "media": {"payload": payload}})

    def stop_playing(self) -> None:
        """The caller spoke over the model: drop what they have not heard yet."""
        self._to_caller({"event": "clear", "streamSid": self._sid})

    def guard(self, speaker: str, text: str) -> None:
        """Text still arriving: enough to pause a recording before the digits, not after."""
        if text and self._hooks.heard is not None:
            self._hooks.heard(speaker, text)

    def turn(self, speaker: str, text: str) -> None:
        """One finished turn."""
        text = text.strip()
        if not text:
            return
        self.guard(speaker, text)
        if self._hooks.said is not None:
            self._hooks.said(speaker, text)
        if speaker == "caller":
            self.check_opt_out(text)

    def check_opt_out(self, text: str) -> None:
        if self.opted_out or not phrases.asks_not_to_be_called(text):
            return
        self.opted_out = True
        if self._hooks.opt_out is not None:
            self._hooks.opt_out(text)
        if self._done.is_set():
            return  # they said it as they hung up: suppressed all the same
        self._goodbye_by = self._clock() + GOODBYE_SECONDS
        self.say_goodbye()

    def lookup(self, tool: Any, arguments: Any) -> dict:
        """Run the one permitted tool. ``arguments`` is what the model sent, parsed."""
        if tool != LOOKUP_TOOL or self._hooks.answer is None:
            return {"error": "That tool is not available on this call."}
        question = str(arguments.get("question") or "") if isinstance(arguments, dict) else ""
        try:
            answer = self._hooks.answer(question) if question else ""
        except Exception:
            log.exception("knowledge lookup failed on a %s call", self.label)
            answer = ""
        return {"result": answer or "Not found. Offer to follow up in writing."}

    def _end(self) -> None:
        self._done.set()
        if self._hooks.end_call is not None:
            self._hooks.end_call()
