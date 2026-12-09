"""Messages the browser sends over the call WebSocket (JSON text frames).
Binary frames carry PCM16 audio. See docs/voice-protocol.md."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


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


ClientMessage = Annotated[Playback | Mute | End, Field(discriminator="type")]
CLIENT_MESSAGE: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)
MAX_TEXT_FRAME = 2048
