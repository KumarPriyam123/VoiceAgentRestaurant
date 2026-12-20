"""Messages the browser sends over the call WebSocket (JSON text frames).
Binary frames carry PCM16 audio. See docs/voice-protocol.md."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

MAX_SDP = 32_000


class _Msg(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Playback(_Msg):
    """Progress of one assistant audio segment in the browser's player. The
    recording notice is segment 0: its ``done`` is the guest's consent (I7)."""

    type: Literal["playback"]
    seq: int = Field(ge=0)
    state: Literal["started", "done", "stopped"]
    played_ms: float = Field(ge=0, le=600_000)


class Mute(_Msg):
    type: Literal["mute"]
    muted: bool


class End(_Msg):
    type: Literal["end"]


class Offer(_Msg):
    """Pipeline B: the browser's WebRTC offer. Accepted once, after consent."""

    type: Literal["offer"]
    sdp: str = Field(min_length=1, max_length=MAX_SDP)


class Connected(_Msg):
    """Pipeline B: the browser's WebRTC connection is up, so speech will be heard."""

    type: Literal["connected"]


class Contact(_Msg):
    """Guest's WhatsApp number with explicit checkbox consent from the web page (P09, I7)."""

    type: Literal["contact"]
    phone: str = Field(min_length=10, max_length=24)
    whatsapp_consent: bool


ClientMessage = Annotated[
    Playback | Mute | End | Offer | Connected | Contact, Field(discriminator="type")
]
CLIENT_MESSAGE: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)
MAX_TEXT_FRAME = 2048
MAX_OFFER_FRAME = 2 * MAX_SDP  # JSON escapes the line breaks of the SDP
