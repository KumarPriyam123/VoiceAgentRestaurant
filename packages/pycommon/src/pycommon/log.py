"""Structured JSON logging with request and call correlation.

Every log line is one JSON object with ``ts``, ``level``, ``service``,
``logger``, ``msg``, ``request_id`` and ``call_id``. Phone numbers are masked
in the message and in string extras before anything is written (I7).
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
call_id_var: ContextVar[str | None] = ContextVar("call_id", default=None)

# Indian mobile numbers with optional +91 / 91 / 0 prefix and common separators,
# plus any other E.164-looking number that starts with "+".
_PHONE_RE = re.compile(
    r"(?<![\w+])"
    r"(?:"
    r"(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}"
    r"|\+\d{1,3}[\s-]?\d{6,12}"
    r")"
    r"(?!\w)"
)

# Attributes every LogRecord has; anything else was passed through ``extra=``.
_RECORD_ATTRS = frozenset(
    vars(logging.LogRecord("x", logging.INFO, "x", 0, "x", None, None)).keys()
) | {"message", "asctime", "taskName"}

# Correlation fields are never masked: they are opaque identifiers.
_UNMASKED_KEYS = frozenset({"request_id", "call_id"})

# Structured fields that carry phone numbers (including international WhatsApp ids
# without a leading "+", which the free-text regex alone would not match).
_PHONE_KEYS = frozenset(
    {"phone", "from", "to", "contact", "wa_id", "recipient_id", "customer_contact"}
)


def mask_phones(text: str) -> str:
    """Replace phone numbers with a mask that keeps only the last two digits."""

    def _mask(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return "*" * (len(digits) - 2) + digits[-2:]

    return _PHONE_RE.sub(_mask, text)


def _mask_phone_field(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 7:
        return "*" * (len(digits) - 2) + digits[-2:]
    return mask_phones(value)


def _mask_value(value: Any, key: str | None = None) -> Any:
    if isinstance(value, str):
        if key is not None and key.lower() in _PHONE_KEYS:
            return _mask_phone_field(value)
        return mask_phones(value)
    if isinstance(value, dict):
        return {k: _mask_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_mask_value(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    """Render a LogRecord as a single JSON line."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "msg": mask_phones(record.getMessage()),
            "request_id": request_id_var.get(),
            "call_id": call_id_var.get(),
        }
        for key, value in record.__dict__.items():
            if key in _RECORD_ATTRS or key.startswith("_"):
                continue
            payload[key] = value if key in _UNMASKED_KEYS else _mask_value(value, key)
        if record.exc_info:
            payload["exc"] = mask_phones(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(service: str, level: str = "INFO", stream: TextIO | None = None) -> None:
    """Send all logs (including uvicorn's) to stdout as JSON lines.

    ``stream`` overrides stdout, e.g. stderr for a stdio MCP server, whose stdout
    is the protocol wire.
    """
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Uvicorn installs its own handlers; route them through the root JSON handler.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    # Our middleware writes one access line per request; silence the duplicates.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
