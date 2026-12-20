"""Voice comparison suite: scripts, scoring, the CLI's guards, and one collection from the
real core API on Postgres. No call is made and nothing is paid."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from alembic import command
from core_testkit import alembic_config, drop_schema, reset_runtime_data
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from starlette.testclient import TestClient

from orderbol_core.main import create_app as create_core_app
from orderbol_core.seed import build_rows, load_menu
from orderbol_core.settings import Settings as CoreSettings
from orderbol_evals.agent.dataset import MenuIndex
from orderbol_evals.settings import Settings
from orderbol_evals.voice import cli
from orderbol_evals.voice.dataset import Script, Scripts, check, load, sheet
from orderbol_evals.voice.report import markdown
from orderbol_evals.voice.scoring import ScriptedCall, collect, score, summarize

ROWS = build_rows(load_menu())
MENU = MenuIndex.of(ROWS)
ITEMS = {row["slug"]: str(row["id"]) for row in ROWS.items}
NOW = "2026-12-20T10:00:00+00:00"


def _script(**fields: Any) -> Script:
    expect = {"cart": [{"item": "butter-naan", "qty": 2}], "placed": True}
    return Script.model_validate({"id": "v01", "turns": ["x"], "expect": expect, **fields})


def _call(**fields: Any) -> dict[str, Any]:
    marks = [
        {"turn": 1, "truncated": False, "speech_end": 1000, "tts_first_audio": 1800},
        {"turn": 2, "truncated": True, "speech_end": 5000, "tts_first_audio": 6200},
        {"turn": 3, "truncated": False, "speech_end": 9000},  # no reply audio: not a latency
    ]
    return {
        "script_id": "v01",
        "started_at": NOW,
        "ended_at": NOW,
        "consent_played": True,
        "outcome": "placed",
        "cart_id": "c1",
        "latency_marks": marks,
        "cost_estimate_paise": 300,
        **fields,
    }


def _cart(qty: int = 2, status: str = "ordered") -> dict[str, Any]:
    line = {"item_id": ITEMS["butter-naan"], "qty": qty, "options": []}
    return {"status": status, "lines": [line]}


def test_committed_scripts_are_consistent_with_the_seed() -> None:
    scripts = load()
    assert check(scripts, MENU) == []
    assert len(scripts.scripts) == 10
    assert sum(s.interrupt is not None for s in scripts.scripts) == 3
    assert not all(s.expect.placed for s in scripts.scripts)
    wrong = Scripts(
        version=1, scripts=(_script(expect={"cart": [{"item": "x", "qty": 1}], "placed": True}),)
    )
    assert check(wrong, MENU, size=None) == [
        "v01: 'x' is not on the menu",
        "no script has an interruption",
    ]


def test_the_sheet_gives_both_addresses_of_a_call() -> None:
    text = sheet(
        Scripts(version=1, scripts=(_script(channel="dine_in", table=4),)), "http://x/call"
    )
    assert "http://x/call?table=4&script=v01" in text
    assert "http://x/call?table=4&pipeline=b&script=v01" in text


def test_scores_the_cart_the_order_and_the_interruption() -> None:
    script = _script(interrupt="while it answers")
    good = score(script, ScriptedCall(_call(), _cart(), 1), MENU)
    assert (good["cart_match"], good["placed_as_expected"]) == (True, True)
    assert good["interruption_handled"] is True
    assert good["latency_ms"] == [800.0, 1200.0]

    wrong_cart = score(script, ScriptedCall(_call(), _cart(qty=3), 0), MENU)
    assert wrong_cart["cart_match"] is False
    assert wrong_cart["interruption_handled"] is False
    not_placed = score(
        script, ScriptedCall(_call(outcome="no_order"), _cart(status="open"), 0), MENU
    )
    assert not_placed["cart_match"] is True
    assert not_placed["placed_as_expected"] is False
    nothing = score(script, ScriptedCall(_call(cart_id=None, outcome="hangup"), None, 0), MENU)
    assert nothing["actual_cart"] == []
    assert nothing["cart_match"] is False
    never_cut = _call(latency_marks=[{"turn": 1, "truncated": False, "speech_end": 1}])
    assert score(script, ScriptedCall(never_cut, _cart(), 0), MENU)["interruption_handled"] is False
    assert score(_script(), ScriptedCall(_call(), _cart(), 0), MENU)["interruption_handled"] is None


def test_a_summary_never_fills_in_a_missing_cost_or_latency() -> None:
    scores = [score(_script(), ScriptedCall(_call(), _cart(), 0), MENU)]
    assert summarize("A", scores)["mean_cost_paise"] == 300
    assert summarize("A", scores)["latency_ms"] == {"n": 2, "p50": 800.0, "p95": 1200.0}
    scores.append(score(_script(), ScriptedCall(_call(cost_estimate_paise=None), _cart(), 0), MENU))
    assert summarize("A", scores)["mean_cost_paise"] is None
    empty = summarize("B", [])
    assert empty["latency_ms"] == {"n": 0, "p50": None, "p95": None}
    assert empty["mean_cost_paise"] is None


def _core(calls: dict[str, list[dict[str, Any]]]) -> httpx2.MockTransport:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/calls":
            return httpx2.Response(200, json={"calls": calls[request.url.params["pipeline"]]})
        return httpx2.Response(200, json=_cart())

    return httpx2.MockTransport(answer)


def test_only_the_newest_finished_call_of_a_script_counts() -> None:
    later = "2026-12-20T11:00:00+00:00"
    log = {
        "A": [
            _call(ended_at=None),
            _call(started_at=later, outcome="handoff"),
            _call(),
            _call(script_id="other"),
            _call(script_id=None),
        ],
        "B": [_call(consent_played=False)],
    }
    scripts = Scripts(version=1, scripts=(_script(),))
    with httpx2.Client(base_url="http://core", transport=_core(log)) as core:
        found = collect(core, scripts)
        assert list(found) == [("A", "v01")]
        assert found["A", "v01"].call["outcome"] == "handoff"
        assert found["A", "v01"].repeats == 1
        since = dt.datetime.fromisoformat("2026-12-20T12:00:00+00:00")
        assert collect(core, scripts, since=since) == {}


@pytest.fixture
def results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(cli, "RAW_RESULTS_DIR", tmp_path / "raw")
    return tmp_path


def _run(calls: dict[str, list[dict[str, Any]]], setup: str | None = "a test") -> int:
    args = argparse.Namespace(command="run", setup=setup, since=None)
    settings = Settings.model_construct(
        core_url="http://core", internal_token_voice=SecretStr("t" * 32)
    )
    return cli.cmd_run(args, settings, _core(calls))


def test_an_incomplete_set_of_calls_is_not_a_result(results: Path) -> None:
    assert _run({"A": [], "B": []}) == cli.EXIT_FAILED
    assert _run({"A": [_call()], "B": []}) == cli.EXIT_FAILED
    assert not (results / "results").exists()
    [report] = (results / "raw" / "voice_partial").glob("*.md")
    assert "Incomplete, not a result" in report.read_text(encoding="utf-8")


def test_a_full_set_of_calls_is_written_without_what_was_said(results: Path) -> None:
    calls = [_call(script_id=s.id) for s in load().scripts]
    assert _run({"A": calls, "B": calls}, setup=None) == cli.EXIT_USAGE
    assert _run({"A": calls, "B": calls}) == cli.EXIT_OK
    [path] = (results / "results" / "voice").glob("*.json")
    run = json.loads(path.read_text(encoding="utf-8"))
    assert run["missing"] == []
    assert [s["calls"] for s in run["summaries"]] == [10, 10]
    assert "transcript" not in path.read_text(encoding="utf-8")
    assert "| B: realtime model | 10 | 0/10 |" in markdown(run)


@pytest.fixture
def core(pg_dsn: str) -> Iterator[tuple[TestClient, dict[str, str]]]:
    """The real core API on the test database."""
    database = make_url(pg_dsn).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"refusing to reset {database!r}: the test database name must end in _test")
    asyncio.run(drop_schema(pg_dsn))
    command.upgrade(alembic_config(pg_dsn), "head")
    asyncio.run(reset_runtime_data(pg_dsn, ROWS))
    tokens = {name: secrets.token_hex(24) for name in ("gateway", "mcp", "agent", "voice")}
    app = create_core_app(
        CoreSettings(
            database_url=pg_dsn,
            internal_token_gateway=tokens["gateway"],
            internal_token_mcp=tokens["mcp"],
            internal_token_agent=tokens["agent"],
            internal_token_voice=tokens["voice"],
            confirm_token_keys=f"k1:{secrets.token_hex(32)}",
            confirm_token_active_kid="k1",
            embedding_provider="none",
        )
    )
    with TestClient(app, headers={"authorization": f"Bearer {tokens['voice']}"}) as client:
        yield client, tokens


def test_reads_a_call_and_its_cart_from_the_real_core(
    core: tuple[TestClient, dict[str, str]],
) -> None:
    client, tokens = core
    script = next(s for s in load().scripts if s.id == "v10")  # a cart that is never placed
    body = {"pipeline": "B", "channel": "takeaway", "script_id": script.id}
    call_id = client.post("/calls", json=body).raise_for_status().json()["call_id"]
    mcp = {"authorization": f"Bearer {tokens['mcp']}"}
    cart = (
        client.post("/carts", json={"channel": "takeaway"}, headers=mcp).raise_for_status().json()
    )
    line = {"item_id": ITEMS["chicken-biryani"], "qty": 1, "expected_version": cart["version"]}
    client.post(f"/carts/{cart['id']}/lines", json=line, headers=mcp).raise_for_status()
    client.post(f"/calls/{call_id}/consent").raise_for_status()
    marks = {"turn": 1, "marks": {"speech_end": 1000, "tts_first_audio": 1900}}
    client.post(f"/calls/{call_id}/marks", json=marks).raise_for_status()
    end = {"outcome": "no_order", "cart_id": cart["id"], "cost_estimate_paise": 512}
    client.post(f"/calls/{call_id}/end", json=end).raise_for_status()

    found = collect(client, load())  # type: ignore[arg-type]  # same interface as httpx2.Client
    assert list(found) == [("B", "v10")]
    result = score(script, found["B", "v10"], MENU)
    assert result["cart_match"] is True
    assert result["placed_as_expected"] is True
    assert result["latency_ms"] == [900.0]
    assert result["cost_paise"] == 512
