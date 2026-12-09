"""``orderbol-eval run agent`` and ``orderbol-eval agent check``.

The run is paid (real LLM providers): it prints an upper-bound cost estimate and
asks before spending, unless ``--yes``.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from orderbol_core.dev.db_reset import UnsafeDsnError
from orderbol_core.seed import build_rows, load_menu
from orderbol_evals.agent.dataset import (
    CONVERSATIONS,
    Dataset,
    MenuIndex,
    Prices,
    check,
    load,
    load_prices,
)
from orderbol_evals.agent.metrics import ConvResult, score, summarize
from orderbol_evals.agent.report import markdown
from orderbol_evals.asr.paths import RAW_RESULTS_DIR, REPO_ROOT, RESULTS_DIR
from orderbol_evals.asr.runner import git_commit, stamp_for
from orderbol_evals.menu_search import runner as db
from orderbol_evals.settings import Settings

if TYPE_CHECKING:
    from orderbol_agent.llm import LLMClient, Models
    from orderbol_core.search.embedder import Embedder

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
SUITE = "agent"
PROVIDERS = ("openai", "anthropic")
KEY_NAME = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}

# Upper bounds per guest turn for the cost estimate: the large model runs at most
# MAX_TOOL_STEPS (6) calls but rarely more than 4; prompts carry the tool specs,
# the cart and the history (about 5k tokens); output includes reasoning tokens.
EST_LARGE_CALLS, EST_LARGE_IN, EST_LARGE_OUT = 4, 6_000, 800
EST_SMALL_CALLS, EST_SMALL_IN, EST_SMALL_OUT = 2, 800, 200

Ask = Callable[[str], str]


def _err(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def _out(msg: str) -> None:
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def add_run_arguments(run: argparse.ArgumentParser) -> None:
    group = run.add_argument_group("agent")
    group.add_argument(
        "--provider",
        action="append",
        choices=PROVIDERS,
        help="LLM providers to compare (default: both); paid",
    )


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    agent = sub.add_parser("agent", help="agent eval dataset tools").add_subparsers(
        dest="agent_command", required=True
    )
    agent.add_parser("check", help="validate conversations.yaml against the menu seed")


def estimate_usd(turns: int, models: Models, prices: Prices) -> float:
    large = prices.models[models.large.model]
    small = prices.models[models.small.model]
    per_turn = EST_LARGE_CALLS * (
        EST_LARGE_IN / 1e6 * large.input + EST_LARGE_OUT / 1e6 * large.output
    ) + EST_SMALL_CALLS * (EST_SMALL_IN / 1e6 * small.input + EST_SMALL_OUT / 1e6 * small.output)
    return turns * per_turn


def cmd_check() -> int:
    problems = check(load(), MenuIndex.of(build_rows(load_menu())))
    for p in problems:
        _err(p)
    if problems:
        return EXIT_FAILED
    _out("agent conversations: ok")
    return EXIT_OK


def build_providers(
    names: list[str], dataset: Dataset, prices: Prices, ask: Ask, yes: bool
) -> dict[str, tuple[LLMClient, Models]] | None:
    # the agent stack (LangGraph, provider SDKs) loads only for a run
    from orderbol_agent.main import llm_for, models_for
    from orderbol_agent.settings import Settings as AgentSettings

    base = AgentSettings()  # values come from the environment
    turns = sum(len(c.turns) for c in dataset.conversations)
    chosen: dict[str, tuple[LLMClient, Models]] = {}
    total = 0.0
    for name in names:
        settings = base.model_copy(update={"agent_llm_provider": name})
        models = models_for(settings)
        missing = [m.model for m in (models.large, models.small) if m.model not in prices.models]
        if missing:
            _err(f"no price for {', '.join(missing)} in evals/agent/prices.yaml")
            return None
        client = llm_for(settings)
        if client is None:
            _err(f"{KEY_NAME[name]} is not set in .env")
            return None
        usd = estimate_usd(turns, models, prices)
        total += usd
        _out(
            f"{name}: {models.large.model} / {models.small.model}, {turns} guest turns, "
            f"at most ${usd:.2f}"
        )
        chosen[name] = (client, models)
    _out(f"total: at most ${total:.2f} (prices checked {prices.checked})")
    if not yes and ask("Spend this? Type yes to continue: ").strip().lower() != "yes":
        _err("cancelled")
        return None
    return chosen


def _raw(results: dict[str, list[ConvResult]]) -> str:
    rows = []
    for provider, convs in results.items():
        for conv in convs:
            rows.append(
                {
                    "provider": provider,
                    "id": conv.id,
                    "error": conv.error,
                    "final_lines": conv.final_lines,
                    "turns": [
                        {
                            "text": t.text,
                            "reply": t.reply,
                            "stage": t.stage,
                            "ms": round(t.ms, 1),
                            "events": t.events,
                        }
                        for t in conv.turns
                    ],
                }
            )
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def build_run(
    dataset: Dataset,
    results: dict[str, list[ConvResult]],
    providers: dict[str, tuple[LLMClient, Models]],
    *,
    search: str,
    created_at: dt.datetime,
) -> dict[str, Any]:
    rows = build_rows(load_menu())
    menu = MenuIndex.of(rows)
    prices = load_prices()
    by_id = {c.id: c for c in dataset.conversations}
    summaries = []
    conversations: dict[str, list[dict[str, Any]]] = {}
    for provider, convs in results.items():
        scores = [score(by_id[c.id], c, menu, prices) for c in convs]
        _, models = providers[provider]
        summaries.append(
            summarize(
                scores,
                provider=provider,
                models={"large": models.large.model, "small": models.small.model},
            )
        )
        conversations[provider] = scores
    return {
        "suite": SUITE,
        "created_at": created_at.isoformat(),
        "git": git_commit(),
        "kind": "scripted text conversations (no audio)",
        "dataset": {
            "path": str(CONVERSATIONS.relative_to(REPO_ROOT)).replace("\\", "/"),
            "version": dataset.version,
            "conversations": len(dataset.conversations),
            "sha256": hashlib.sha256(CONVERSATIONS.read_bytes()).hexdigest(),
        },
        "search": search,
        "prices_checked": prices.checked,
        "summaries": summaries,
        "conversations": conversations,
    }


def cmd_run(args: argparse.Namespace, settings: Settings, ask: Ask) -> int:
    dataset = load()
    rows = build_rows(load_menu())
    problems = check(dataset, MenuIndex.of(rows))
    if problems:
        for p in problems:
            _err(p)
        return EXIT_USAGE
    if args.limit:
        dataset = dataset.model_copy(update={"conversations": dataset.conversations[: args.limit]})
    if settings.database_url is None:
        _err("DATABASE_URL is not set")
        return EXIT_USAGE
    providers = build_providers(
        list(dict.fromkeys(args.provider or PROVIDERS)), dataset, load_prices(), ask, args.yes
    )
    if providers is None:
        return EXIT_FAILED
    from orderbol_core.search.embedder import E5OnnxEmbedder, e5_is_downloaded
    from orderbol_evals.agent import runner

    embedder: Embedder | None = None
    search = "lexical (multilingual-e5-small not downloaded)"
    if e5_is_downloaded(settings.embedding_model_dir):
        embedder = E5OnnxEmbedder(settings.embedding_model_dir)
        search = "hybrid (lexical + multilingual-e5-small)"
    dsn = db.eval_dsn(settings.database_url)
    try:
        asyncio.run(db.recreate(dsn))
    except (UnsafeDsnError, ValueError) as exc:
        _err(f"refusing to use the eval database: {exc}")
        return EXIT_USAGE
    db.migrate(dsn)
    now = dt.datetime.now(dt.UTC)
    stamp = stamp_for(now)
    _out(f"running {len(dataset.conversations)} conversations per provider ...")
    results = asyncio.run(
        runner.evaluate(
            dsn, dataset, rows, providers, embedder=embedder, run_id=stamp, progress=_out
        ),
        loop_factory=asyncio.SelectorEventLoop,  # psycopg async (checkpointer) on Windows
    )
    run = build_run(dataset, results, providers, search=search, created_at=now)
    md = markdown(run)
    limited = bool(args.limit)
    out_dir = RAW_RESULTS_DIR / f"{SUITE}_partial" if limited else RESULTS_DIR / SUITE
    raw_dir = RAW_RESULTS_DIR / (f"{SUITE}_partial" if limited else SUITE)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stamp}.json").write_bytes(
        (json.dumps(run, indent=2, ensure_ascii=False) + "\n").encode()
    )
    (out_dir / f"{stamp}.md").write_bytes(md.encode())
    (raw_dir / f"{stamp}.jsonl").write_bytes(_raw(results).encode())
    _out(md)
    _out(f"wrote {out_dir / stamp}.json, .md and {raw_dir / stamp}.jsonl")
    unsafe = sum(s["unsafe_claims_spoken"] for s in run["summaries"])
    noncompliant = [s for s in run["summaries"] if s["readback_compliance"] not in (None, 1.0)]
    if unsafe or noncompliant:
        _err("FAILED: unsafe allergen claims spoken or an order placed without its read-back")
        return EXIT_FAILED
    return EXIT_OK


def dispatch(args: argparse.Namespace, ask: Ask = input, settings: Settings | None = None) -> int:
    if args.command == "run":
        return cmd_run(args, settings or Settings(), ask)
    if args.agent_command == "check":
        return cmd_check()
    raise AssertionError(args.agent_command)  # pragma: no cover
