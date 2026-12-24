"""The voice service's calls to the agent (turns, barge-in) and core (calls,
transcripts, latency marks, menu names). Protocols here; HTTP clients below; fakes
in ``orderbol_voice.fakes``."""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any, Protocol
from uuid import UUID

import httpx2

from pycommon.tracing import add_outbound_headers

TIMEOUT_S = 10.0
TURN_TIMEOUT_S = 60.0  # a whole agent turn, model calls included


class ServiceError(RuntimeError):
    """A service refused or could not be reached; ``status`` is its answer, if any."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AgentClient(Protocol):
    def stream_turn(
        self,
        thread_id: str,
        text: str,
        *,
        channel: str,
        table_number: int | None,
        phone_hash: str | None = None,
        caller_phone: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """The turn's events: ``text`` per sentence, ``readback``, ``placed``,
        ``handoff``, ``contact_saved``, then ``done`` (or ``error``)."""
        ...

    async def heard(self, thread_id: str, text: str) -> dict[str, Any]: ...

    async def summary(self, turns: list[dict[str, str]]) -> dict[str, Any] | None: ...

    async def forget(self, thread_id: str) -> None: ...

    async def retention(self, days: int) -> int: ...

    async def aclose(self) -> None: ...


class CallsClient(Protocol):
    async def create(
        self,
        *,
        pipeline: str,
        channel: str,
        table_number: int | None,
        script_id: str | None = None,
        line: str = "browser",
    ) -> str: ...

    async def consent(self, call_id: str) -> None: ...

    async def turn(self, call_id: str, role: str, text: str) -> None: ...

    async def marks(
        self, call_id: str, turn: int, marks: Mapping[str, float], *, truncated: bool
    ) -> None: ...

    async def end(
        self,
        call_id: str,
        *,
        outcome: str,
        cart_id: str | None,
        recording_path: str | None,
        cost_estimate_paise: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None: ...

    async def dish_names(self) -> list[str]: ...

    async def register_contact(
        self,
        *,
        phone: str,
        whatsapp_consent: bool,
        cart_id: str | None = None,
        order_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def retention(self) -> list[str]: ...

    async def detail(self, call_id: str) -> dict[str, Any]: ...

    async def delete(self, call_id: str) -> None: ...

    async def issue_pass(self, code: str) -> str: ...

    async def redeem_pass(self, token: str) -> None: ...

    async def save_summary(
        self,
        call_id: str,
        *,
        summary: str,
        usage: dict[str, Any],
        cost_estimate_paise: int | None,
    ) -> None: ...

    async def aclose(self) -> None: ...


@contextlib.contextmanager
def _errors(what: str) -> Iterator[None]:
    """Network failures surface as ServiceError, like refusals."""
    try:
        yield
    except httpx2.HTTPError as exc:
        raise ServiceError(f"{what}: {type(exc).__name__}") from exc


def _check(resp: httpx2.Response, what: str) -> None:
    if resp.status_code >= 400:
        code = ""
        with contextlib.suppress(ValueError):
            code = resp.json().get("error", {}).get("code", "")
        raise ServiceError(f"{what}: HTTP {resp.status_code} {code}".strip(), resp.status_code)


class HttpAgent:
    def __init__(
        self, base_url: str, token: str, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(TIMEOUT_S, read=TURN_TIMEOUT_S),
            transport=transport,
            event_hooks={"request": [add_outbound_headers]},
        )

    async def stream_turn(
        self,
        thread_id: str,
        text: str,
        *,
        channel: str,
        table_number: int | None,
        phone_hash: str | None = None,
        caller_phone: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        body: dict[str, Any] = {
            "thread_id": thread_id,
            "text": text,
            "channel": channel,
            "table_number": table_number,
        }
        if phone_hash is not None:
            body["phone_hash"] = phone_hash
        if caller_phone is not None:
            body["caller_phone"] = caller_phone
        with _errors("agent turn"):
            async with self._client.stream("POST", "/internal/turn/stream", json=body) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    _check(resp, "agent turn")
                kind = ""
                async for line in resp.aiter_lines():
                    if line.startswith("event: "):
                        kind = line[7:].strip()
                    elif line.startswith("data: ") and kind:
                        yield {"type": kind, **json.loads(line[6:])}
                        kind = ""

    async def heard(self, thread_id: str, text: str) -> dict[str, Any]:
        with _errors("agent heard"):
            resp = await self._client.post(
                f"/internal/threads/{thread_id}/heard", json={"text": text}
            )
        _check(resp, "agent heard")
        result: dict[str, Any] = resp.json()
        return result

    async def summary(self, turns: list[dict[str, str]]) -> dict[str, Any] | None:
        """A short summary of a finished call, or None if the agent has no model."""
        with _errors("summary"):
            resp = await self._client.post("/internal/summary", json={"turns": turns})
        if resp.status_code == 503:
            return None
        _check(resp, "summary")
        made: dict[str, Any] = resp.json()
        return made

    async def forget(self, thread_id: str) -> None:
        """Delete what the agent remembers of a conversation."""
        with _errors("forget"):
            resp = await self._client.delete(f"/internal/threads/{thread_id}")
        _check(resp, "forget")

    async def retention(self, days: int) -> int:
        """Delete conversations whose last turn is older than this; how many there were."""
        with _errors("agent retention"):
            resp = await self._client.post("/internal/retention", json={"days": days})
        _check(resp, "agent retention")
        return int(resp.json()["threads_deleted"])

    async def aclose(self) -> None:
        await self._client.aclose()


class HttpCalls:
    def __init__(
        self, base_url: str, token: str, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self._client = httpx2.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"authorization": f"Bearer {token}"},
            timeout=TIMEOUT_S,
            transport=transport,
            event_hooks={"request": [add_outbound_headers]},
        )

    async def _post(self, path: str, body: Any, what: str) -> httpx2.Response:
        with _errors(what):
            resp = await self._client.post(path, json=body)
        _check(resp, what)
        return resp

    async def create(
        self,
        *,
        pipeline: str,
        channel: str,
        table_number: int | None,
        script_id: str | None = None,
        line: str = "browser",
    ) -> str:
        body = {
            "pipeline": pipeline,
            "channel": channel,
            "table_number": table_number,
            "script_id": script_id,
            "line": line,
        }
        resp = await self._post("/calls", body, "create call")
        return str(UUID(resp.json()["call_id"]))

    async def consent(self, call_id: str) -> None:
        await self._post(f"/calls/{call_id}/consent", {}, "consent")

    async def turn(self, call_id: str, role: str, text: str) -> None:
        await self._post(f"/calls/{call_id}/turns", {"role": role, "text": text}, "turn")

    async def marks(
        self, call_id: str, turn: int, marks: Mapping[str, float], *, truncated: bool
    ) -> None:
        body = {"turn": turn, "marks": dict(marks), "truncated": truncated}
        await self._post(f"/calls/{call_id}/marks", body, "marks")

    async def end(
        self,
        call_id: str,
        *,
        outcome: str,
        cart_id: str | None,
        recording_path: str | None,
        cost_estimate_paise: int | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        body = {
            "outcome": outcome,
            "cart_id": cart_id,
            "recording_path": recording_path,
            "cost_estimate_paise": cost_estimate_paise,
            "usage": usage,
        }
        await self._post(f"/calls/{call_id}/end", body, "end call")

    async def dish_names(self) -> list[str]:
        with _errors("menu"):
            resp = await self._client.get("/menu")
        _check(resp, "menu")
        return [i["name_en"] for c in resp.json()["categories"] for i in c["items"]]

    async def register_contact(
        self,
        *,
        phone: str,
        whatsapp_consent: bool,
        cart_id: str | None = None,
        order_id: str | None = None,
    ) -> dict[str, Any]:
        """The guest's number, for the order if it is placed (its cart is closed), else for
        the open cart, else for whatever they order next."""
        body = {"phone": phone, "whatsapp_consent": whatsapp_consent}
        if order_id is not None or cart_id is not None:
            path = f"/orders/{order_id}" if order_id is not None else f"/carts/{cart_id}"
            with _errors("attach contact"):
                resp = await self._client.put(f"{path}/contact", json=body)
            _check(resp, "attach contact")
            data: dict[str, Any] = resp.json()["contact"]
            return data
        resp = await self._post("/contacts", body, "register contact")
        result: dict[str, Any] = resp.json()
        return result

    async def retention(self) -> list[str]:
        resp = await self._post("/calls/retention", {}, "retention")
        return list(resp.json()["recording_paths"])

    async def detail(self, call_id: str) -> dict[str, Any]:
        with _errors("call"):
            resp = await self._client.get(f"/calls/{call_id}")
        _check(resp, "call")
        found: dict[str, Any] = resp.json()
        return found

    async def delete(self, call_id: str) -> None:
        with _errors("delete call"):
            resp = await self._client.delete(f"/calls/{call_id}")
        _check(resp, "delete call")

    async def issue_pass(self, code: str) -> str:
        """A pass of the public demo for an invite code; refused if its budget is used up."""
        resp = await self._post("/demo/passes", {"code": code}, "demo pass")
        return str(resp.json()["token"])

    async def redeem_pass(self, token: str) -> None:
        """Use a pass of the public demo for one call; refused (403) if it is not good."""
        await self._post("/demo/passes/redeem", {"token": token}, "demo pass")

    async def save_summary(
        self,
        call_id: str,
        *,
        summary: str,
        usage: dict[str, Any],
        cost_estimate_paise: int | None,
    ) -> None:
        body = {"summary": summary, "usage": usage, "cost_estimate_paise": cost_estimate_paise}
        with _errors("summary"):
            resp = await self._client.put(f"/calls/{call_id}/summary", json=body)
        _check(resp, "summary")

    async def aclose(self) -> None:
        await self._client.aclose()
