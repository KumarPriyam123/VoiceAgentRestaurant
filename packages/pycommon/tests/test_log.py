import json
import logging

import pytest

from pycommon.log import JsonFormatter, call_id_var, mask_phones, request_id_var


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("call me on 9876543210 please", "call me on ********10 please"),
        ("+91 98765 43210", "**********10"),
        ("+919876543210", "**********10"),
        ("09876543210", "*********10"),
        ("98765-43210", "********10"),
        ("+44 7911123456", "**********56"),
    ],
)
def test_mask_phones_masks_numbers(raw: str, expected: str) -> None:
    assert mask_phones(raw) == expected


@pytest.mark.parametrize(
    "safe",
    [
        "order 1042 total 45000 paise",
        "cart version 12345",
        "table 7",
        "2026-12-06T10:00:00",
    ],
)
def test_mask_phones_leaves_other_numbers(safe: str) -> None:
    assert mask_phones(safe) == safe


def _record(msg: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_adds_context_and_masks() -> None:
    fmt = JsonFormatter("core")
    rid = request_id_var.set("req-1")
    cid = call_id_var.set("call-9")
    try:
        line = fmt.format(_record("guest 9876543210 ordered", phone="9876543210", qty=2))
    finally:
        request_id_var.reset(rid)
        call_id_var.reset(cid)
    data = json.loads(line)
    assert data["service"] == "core"
    assert data["request_id"] == "req-1"
    assert data["call_id"] == "call-9"
    assert "9876543210" not in line
    assert data["msg"] == "guest ********10 ordered"
    assert data["phone"] == "********10"
    assert data["qty"] == 2


def test_json_formatter_never_masks_correlation_ids() -> None:
    line = JsonFormatter("core").format(_record("x", request_id="9876543210"))
    assert json.loads(line)["request_id"] == "9876543210"
