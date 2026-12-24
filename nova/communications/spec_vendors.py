"""Per-vendor settings that are configuration, not secrets: which Telnyx Call Control app
dials, which ElevenLabs agent talks. The keys for both live with the gateway."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from nova._fields import Doc
from nova.communications.gemini_live import MAX_CALL_SECONDS as GEMINI_MAX_SECONDS
from nova.errors import SpecError

TELNYX = "telnyx"
ELEVENLABS = "elevenlabs-agents"
GROK = "grok-live"
GEMINI = "gemini-live"
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_AGENT_ID = re.compile(r"^agent_[A-Za-z0-9]{8,64}$")


@dataclass(frozen=True)
class VendorSpec:
    telnyx_connection_id: str = ""
    elevenlabs_agent_id: str = ""
    #: ElevenLabs' regional API host, e.g. ``api.eu.residency.elevenlabs.io``. Empty: global.
    elevenlabs_host: str = ""
    #: A speech model to use instead of the engine's default. Empty: the default.
    grok_model: str = ""
    gemini_model: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.telnyx_connection_id:
            out["telnyx"] = {"connection_id": self.telnyx_connection_id}
        if self.elevenlabs_agent_id:
            out["elevenlabs"] = {"agent_id": self.elevenlabs_agent_id,
                                 **({"host": self.elevenlabs_host} if self.elevenlabs_host else {})}
        if self.grok_model:
            out["grok"] = {"model": self.grok_model}
        if self.gemini_model:
            out["gemini"] = {"model": self.gemini_model}
        return out


def _model(doc: Optional[Doc], key: str) -> str:
    if doc is None:
        return ""
    model = doc.str_("model")
    doc.reject_unknown()
    if model and not _MODEL_ID.match(model):
        raise SpecError(f"{model!r} is not a model id", field=f"communications.{key}.model",
                        source=doc.source)
    return model


def longest_call(engines: tuple[str, ...]) -> tuple[int, str]:
    """The longest call every one of these engines can hold, and which engine sets it."""
    return (GEMINI_MAX_SECONDS, GEMINI) if GEMINI in engines else (3600, "")


def parse_vendors(telnyx: Optional[Doc], elevenlabs: Optional[Doc], *, telephony: tuple,
                  voice: tuple, source, grok: Optional[Doc] = None,
                  gemini: Optional[Doc] = None) -> VendorSpec:
    connection = telnyx.str_("connection_id") if telnyx is not None else ""
    agent = elevenlabs.str_("agent_id") if elevenlabs is not None else ""
    host = elevenlabs.str_("host") if elevenlabs is not None else ""
    for doc in (telnyx, elevenlabs):
        if doc is not None:
            doc.reject_unknown()
    if TELNYX in telephony and not connection:
        raise SpecError("telnyx.connection_id is required to dial through Telnyx: the Call "
                        "Control application's id", field="communications.telnyx", source=source)
    if ELEVENLABS in voice and not _AGENT_ID.match(agent):
        raise SpecError("elevenlabs.agent_id (agent_...) is required to talk through "
                        "ElevenLabs Agents", field="communications.elevenlabs", source=source)
    if host and not re.match(r"^api(\.[a-z]{2})?(\.residency)?\.elevenlabs\.io$", host):
        raise SpecError("must be an ElevenLabs API host, e.g. api.eu.residency.elevenlabs.io",
                        field="communications.elevenlabs.host", source=source)
    return VendorSpec(telnyx_connection_id=connection, elevenlabs_agent_id=agent,
                      elevenlabs_host=host, grok_model=_model(grok, "grok"),
                      gemini_model=_model(gemini, "gemini"))
