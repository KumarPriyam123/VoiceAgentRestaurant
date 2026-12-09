"""``orderbol-eval menu-search ...`` and ``orderbol-eval run menu_search``."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from collections.abc import Callable
from pathlib import Path

from orderbol_core.dev.db_reset import UnsafeDsnError
from orderbol_core.search.embedder import (
    E5_REPO,
    E5_REVISION,
    E5OnnxEmbedder,
    Embedder,
    OpenAIEmbedder,
    e5_is_downloaded,
)
from orderbol_core.seed import MenuSeed, load_menu
from orderbol_evals.asr.paths import EVALS_DIR, RAW_RESULTS_DIR, RESULTS_DIR
from orderbol_evals.asr.runner import stamp_for
from orderbol_evals.menu_search import runner
from orderbol_evals.menu_search.build_resolve import build
from orderbol_evals.menu_search.dataset import (
    check_queries,
    check_resolve,
    load_queries,
    load_resolve,
)
from orderbol_evals.menu_search.report import markdown
from orderbol_evals.settings import Settings

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

MENU_SEARCH_DIR = EVALS_DIR / "menu_search"
SUITE = "menu_search"

# text-embedding-3-small: $0.02 per 1M input tokens, checked 2026-12-09 at
# https://developers.openai.com/api/docs/guides/embeddings
OPENAI_USD_PER_1M_TOKENS = 0.02

Ask = Callable[[str], str]


def _err(msg: str) -> None:
    sys.stderr.write(msg + "\n")


def _out(msg: str) -> None:
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def dataset_files(dataset: str) -> dict[str, Path]:
    suffix = "" if dataset == "test" else "_dev"
    return {
        "queries": MENU_SEARCH_DIR / f"queries{suffix}.yaml",
        "resolve": MENU_SEARCH_DIR / f"resolve{suffix}.yaml",
    }


def add_run_arguments(run: argparse.ArgumentParser) -> None:
    group = run.add_argument_group("menu_search")
    group.add_argument(
        "--dataset",
        choices=("test", "dev"),
        default="test",
        help="test is reported; dev is for tuning and only written to results/raw",
    )
    group.add_argument(
        "--embedder",
        action="append",
        choices=("e5", "openai"),
        help="embedding models to compare (default: e5 when downloaded); openai is paid",
    )


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    ms = sub.add_parser("menu-search", help="menu search dataset tools").add_subparsers(
        dest="menu_search_command", required=True
    )
    ms.add_parser("check", help="validate the datasets against the menu seed")
    build_p = ms.add_parser(
        "build-resolve", help="rebuild resolve.yaml and resolve_dev.yaml from P02 raw ASR output"
    )
    build_p.add_argument("--raw", action="append", type=Path, required=True)
    build_p.add_argument(
        "--skip",
        action="append",
        default=[],
        metavar="FILE:ENGINE",
        help="leave an engine out of one raw file (e.g. one re-run in a later file)",
    )


def check_all(menu: MenuSeed) -> list[str]:
    problems: list[str] = []
    for dataset in ("test", "dev"):
        files = dataset_files(dataset)
        problems += [
            f"{files['queries'].name}: {p}"
            for p in check_queries(load_queries(files["queries"]), menu)
        ]
        problems += [
            f"{files['resolve'].name}: {p}"
            for p in check_resolve(load_resolve(files["resolve"]), menu)
        ]
    test_q = load_queries(dataset_files("test")["queries"])
    dev_q = load_queries(dataset_files("dev")["queries"])
    overlap = {q.text for q in test_q.queries} & {q.text for q in dev_q.queries}
    problems += [f"query in both test and dev: {t!r}" for t in sorted(overlap)]
    test_r = load_resolve(dataset_files("test")["resolve"])
    dev_r = load_resolve(dataset_files("dev")["resolve"])
    overlap = {r.text for r in test_r.items} & {r.text for r in dev_r.items}
    problems += [f"resolve text in both test and dev: {t!r}" for t in sorted(overlap)]
    return problems


def cmd_check() -> int:
    problems = check_all(load_menu())
    for p in problems:
        _err(p)
    if problems:
        return EXIT_FAILED
    _out("menu search datasets: ok")
    return EXIT_OK


def cmd_build_resolve(args: argparse.Namespace) -> int:
    skip: dict[Path, set[str]] = {}
    by_name = {p.name: p for p in args.raw}
    for entry in args.skip:
        name, _, engine = entry.partition(":")
        if name not in by_name or not engine:
            _err(f"--skip {entry!r}: expected FILE:ENGINE with FILE one of the --raw files")
            return EXIT_USAGE
        skip.setdefault(by_name[name], set()).add(engine)
    n_test, n_dev = build(args.raw, skip, MENU_SEARCH_DIR)
    _out(f"wrote {n_test} test and {n_dev} dev fragments to {MENU_SEARCH_DIR}")
    return EXIT_OK


def openai_estimate_tokens(menu: MenuSeed, texts: list[str]) -> int:
    """An upper bound: a token is never shorter than one UTF-8 byte."""
    doc_bytes = 0
    for category in menu.categories:
        for item in category.items:
            parts = [item.name_en, item.name_hi, item.description, *item.aliases]
            parts += [category.name_en, category.name_hi, *category.tags]
            doc_bytes += sum(len(p.encode()) + 1 for p in parts) + 64  # labels, spice words
    return doc_bytes + sum(len(t.encode()) for t in texts)


def build_embedders(
    keys: list[str] | None,
    settings: Settings,
    menu: MenuSeed,
    texts: list[str],
    ask: Ask,
    yes: bool,
) -> dict[str, Embedder] | None:
    models_root = settings.embedding_model_dir
    if keys is None:
        if e5_is_downloaded(models_root):
            keys = ["e5"]
        else:
            _out(
                f"note: {E5_REPO} is not downloaded (scripts/search.sh models); "
                "running lexical search only"
            )
            keys = []
    embedders: dict[str, Embedder] = {}
    for key in dict.fromkeys(keys):
        if key == "e5":
            if not e5_is_downloaded(models_root):
                _err(
                    f"{E5_REPO}@{E5_REVISION[:12]} is not downloaded: run scripts/search.sh models"
                )
                return None
            embedders["e5"] = E5OnnxEmbedder(models_root)
        elif key == "openai":
            if settings.openai_api_key is None:
                _err("OPENAI_API_KEY is not set in .env")
                return None
            tokens = openai_estimate_tokens(menu, texts)
            usd = tokens / 1_000_000 * OPENAI_USD_PER_1M_TOKENS
            _out(
                f"OpenAI text-embedding-3-small: at most {tokens:,} tokens "
                f"(${OPENAI_USD_PER_1M_TOKENS}/1M) = at most ${usd:.4f}."
            )
            if not yes and ask("Spend this? Type yes to continue: ").strip().lower() != "yes":
                _err("cancelled")
                return None
            embedders["openai"] = OpenAIEmbedder(settings.openai_api_key.get_secret_value())
    return embedders


def cmd_run(args: argparse.Namespace, settings: Settings, ask: Ask) -> int:
    menu = load_menu()
    problems = check_all(menu)
    if problems:
        for p in problems:
            _err(p)
        return EXIT_USAGE
    files = dataset_files(args.dataset)
    queries = load_queries(files["queries"])
    resolve_set = load_resolve(files["resolve"])
    if settings.database_url is None:
        _err("DATABASE_URL is not set")
        return EXIT_USAGE
    texts = sorted({q.text for q in queries.queries} | {r.text for r in resolve_set.items})
    embedders = build_embedders(args.embedder, settings, menu, texts, ask, args.yes)
    if embedders is None:
        return EXIT_FAILED
    dsn = runner.eval_dsn(settings.database_url)
    try:
        asyncio.run(runner.recreate(dsn))
    except (UnsafeDsnError, ValueError) as exc:
        _err(f"refusing to use the eval database: {exc}")
        return EXIT_USAGE
    runner.migrate(dsn)
    _out(f"running {len(queries.queries)} queries and {len(resolve_set.items)} fragments ...")
    outcome = asyncio.run(runner.evaluate(dsn, menu, queries, resolve_set, embedders))
    now = dt.datetime.now(dt.UTC)
    summary = runner.summarize(
        outcome,
        dataset={"name": args.dataset, **runner.dataset_info(files, queries, resolve_set)},
        created_at=now,
    )
    md = markdown(summary)
    stamp = stamp_for(now)
    if args.dataset == "test":
        out_dir, raw_dir = RESULTS_DIR / SUITE, RAW_RESULTS_DIR / SUITE
    else:  # tuning numbers are never reported: keep them out of git
        out_dir = raw_dir = RAW_RESULTS_DIR / f"{SUITE}_dev"
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{stamp}.json").write_bytes(
        (json.dumps(summary, indent=2, ensure_ascii=False) + "\n").encode()
    )
    (out_dir / f"{stamp}.md").write_bytes(md.encode())
    (raw_dir / f"{stamp}.jsonl").write_bytes(
        "".join(
            json.dumps(r, ensure_ascii=False) + "\n" for r in runner.raw_lines(outcome)
        ).encode()
    )
    _out(md)
    _out(f"wrote {out_dir / stamp}.json, .md and {raw_dir / stamp}.jsonl")
    if summary["violations"]:
        _err(f"FAILED: {summary['violations']} filter violations")
        return EXIT_FAILED
    return EXIT_OK


def dispatch(args: argparse.Namespace, ask: Ask = input, settings: Settings | None = None) -> int:
    if args.command == "run":
        return cmd_run(args, settings or Settings(), ask)
    if args.menu_search_command == "check":
        return cmd_check()
    if args.menu_search_command == "build-resolve":
        return cmd_build_resolve(args)
    raise AssertionError(args.menu_search_command)  # pragma: no cover
