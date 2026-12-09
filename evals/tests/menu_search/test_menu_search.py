"""Menu search eval: dataset builder, label checks, metrics and one full run
against a throwaway local database (with a fake embedder)."""

import asyncio
from pathlib import Path

import pytest

from orderbol_core.dev.db_reset import UnsafeDsnError
from orderbol_core.search.embedder import HashEmbedder
from orderbol_core.seed import load_menu
from orderbol_evals.asr.dishes import DishMatcher
from orderbol_evals.asr.vocab import Vocabulary
from orderbol_evals.menu_search import runner
from orderbol_evals.menu_search.build_resolve import Fragment, fragments_of_line, select
from orderbol_evals.menu_search.cli import check_all, dataset_files
from orderbol_evals.menu_search.dataset import (
    Query,
    QuerySet,
    check_queries,
    dishes,
    load_queries,
    load_resolve,
    relevant_set,
)
from orderbol_evals.menu_search.metrics import (
    AMBIGUOUS_WITH,
    AMBIGUOUS_WITHOUT,
    CORRECT_MATCH,
    NO_MATCH,
    WRONG_MATCH,
    recall_at,
    reciprocal_rank,
    resolve_outcome,
    score_resolve,
)
from orderbol_evals.menu_search.report import markdown

# ---------- builder ----------


def _line(reference: str, hypothesis: str, missed: list[str]) -> dict[str, object]:
    norm = Vocabulary.load().normaliser
    return {
        "engine": "fake-engine",
        "utt_id": "u1",
        "hypothesis": hypothesis,
        "hypothesis_norm": norm.text(hypothesis),
        "reference_norm": norm.text(reference),
        "dishes_missed": missed,
    }


def test_fragments_take_the_hypothesis_words_under_each_dish() -> None:
    vocab = Vocabulary.load()
    matcher = DishMatcher(vocab.items, vocab.normaliser)
    line = _line(
        "ek butter chicken aur do garlic naan", "ek butar chikan aur do galik naan", ["garlic-naan"]
    )
    found = {f.expected: f for f in fragments_of_line(line, matcher, vocab.normaliser)}
    assert found["butter-chicken"].text == "butar chikan"
    assert found["garlic-naan"].text == "galik naan"
    assert found["garlic-naan"].missed_in_p02
    assert not found["butter-chicken"].missed_in_p02


def test_failed_transcriptions_give_no_fragments() -> None:
    vocab = Vocabulary.load()
    matcher = DishMatcher(vocab.items, vocab.normaliser)
    line = _line("ek butter chicken", "", [])
    assert fragments_of_line({**line, "error": "timeout"}, matcher, vocab.normaliser) == []
    assert fragments_of_line(line, matcher, vocab.normaliser) == []


def _frag(dish: str, heard: str, missed: bool) -> Fragment:
    return Fragment(heard, dish, "e", f"u-{dish}-{heard}", dish, heard, missed)


def test_select_is_deterministic_noisy_and_balanced() -> None:
    frags = [
        _frag(f"dish{d}", f"heard{d}-{v}", missed=(v % 2 == 0)) for d in range(30) for v in range(4)
    ]
    frags.append(Fragment("clean", "dish0", "e", "u", "same", "same", True))  # not noisy
    test, dev = select(frags, n_test=20, n_dev=8)
    assert (test, dev) == select(list(reversed(frags)), n_test=20, n_dev=8)
    assert len(test) == 20
    assert len(dev) == 8
    assert not {f.text for f in test} & {f.text for f in dev}
    assert all(f.heard != f.reference for f in test + dev)
    assert 8 <= sum(f.missed_in_p02 for f in test) <= 12
    assert any(f.missed_in_p02 for f in dev)
    assert any(not f.missed_in_p02 for f in dev)


# ---------- datasets ----------


def test_committed_datasets_are_consistent_with_the_seed() -> None:
    assert check_all(load_menu()) == []
    queries = load_queries(dataset_files("test")["queries"])
    resolve = load_resolve(dataset_files("test")["resolve"])
    assert len(queries.queries) == 60
    assert len(resolve.items) == 40
    assert resolve.label == "synthetic-audio hypotheses"


def test_label_errors_are_caught() -> None:
    menu = load_menu()
    bad = QuerySet(
        unavailable=["kheer"],
        queries=[
            Query(id="a", kind="exact", text="x", relevant=["no-such-dish"]),
            Query(
                id="b",
                kind="constraint",
                text="veg please",
                constraints={"veg": True},  # type: ignore[arg-type]
                relevant=["butter-chicken"],
            ),
            Query(id="c", kind="exact", text="kheer", relevant=["kheer"]),
        ],
    )
    problems = check_queries(bad, menu)
    assert any("a: unknown dish" in p for p in problems)
    assert any("b: relevant dish butter-chicken breaks ['veg']" in p for p in problems)
    assert any("c: relevant dish kheer breaks ['available']" in p for p in problems)


def test_relevant_where_resolves_against_the_menu() -> None:
    menu = dishes(load_menu(), ["gulab-jamun"])
    q = Query(
        id="q",
        kind="constraint",
        text="koi dessert",
        relevant_where={"categories": ["desserts"], "exclude_allergens": ["nuts"]},  # type: ignore[arg-type]
    )
    assert relevant_set(q, menu) == []  # the only nut-free dessert is sold out


# ---------- metrics ----------


def test_recall_and_reciprocal_rank() -> None:
    assert recall_at(["a", "b", "c"], ["c", "z"]) == 0.5
    assert recall_at(list("abcdef"), list("abcdefg")) == 1.0  # capped at k
    assert recall_at(["a"], []) is None
    assert reciprocal_rank(["x", "a"], ["a"]) == 0.5
    assert reciprocal_rank(["x"], ["a"]) == 0.0


@pytest.mark.parametrize(
    ("status", "candidates", "outcome"),
    [
        ("matched", ["a"], CORRECT_MATCH),
        ("matched", ["b"], WRONG_MATCH),
        ("ambiguous", ["b", "a"], AMBIGUOUS_WITH),
        ("ambiguous", ["b", "c"], AMBIGUOUS_WITHOUT),
        ("no_match", ["a"], NO_MATCH),
    ],
)
def test_resolve_outcomes(status: str, candidates: list[str], outcome: str) -> None:
    assert resolve_outcome(status, candidates, "a") == outcome


def test_score_resolve() -> None:
    score = score_resolve(
        [("matched", ["a"], "a"), ("matched", ["b"], "a"), ("ambiguous", ["a", "b"], "a")]
    )
    assert score.outcomes[WRONG_MATCH] == 1
    assert score.top1 == pytest.approx(2 / 3)
    assert score.usable == pytest.approx(2 / 3)


# ---------- the eval database ----------


def test_eval_dsn_sits_next_to_the_dev_database() -> None:
    dsn = runner.eval_dsn("postgresql://u:p@127.0.0.1:55432/orderbol")
    assert dsn == "postgresql://u:p@127.0.0.1:55432/orderbol_eval"
    assert runner.eval_dsn(dsn) == dsn


def test_recreate_refuses_anything_but_a_local_eval_database() -> None:
    with pytest.raises(UnsafeDsnError):
        asyncio.run(runner.recreate("postgresql://u:p@db.example.com:5432/orderbol_eval"))
    with pytest.raises(ValueError, match="must end in _eval"):
        asyncio.run(runner.recreate("postgresql://u:p@127.0.0.1:55432/orderbol"))


def test_full_run_has_no_violations(pg_dsn: str, tmp_path: Path) -> None:
    """The whole suite end to end on <test db>_eval, with the fake embedder."""
    dsn = runner.eval_dsn(pg_dsn)
    asyncio.run(runner.recreate(dsn))
    runner.migrate(dsn)
    files = dataset_files("test")
    queries, resolve = load_queries(files["queries"]), load_resolve(files["resolve"])
    outcome = asyncio.run(
        runner.evaluate(dsn, load_menu(), queries, resolve, {"hash": HashEmbedder()})
    )
    import datetime as dt

    summary = runner.summarize(
        outcome,
        dataset={"name": "test", **runner.dataset_info(files, queries, resolve)},
        created_at=dt.datetime(2026, 12, 9, tzinfo=dt.UTC),
    )
    assert summary["violations"] == 0, [c["violation_details"] for c in summary["search"]]
    assert [c["config"] for c in summary["search"]] == ["lexical", "vector:hash", "hybrid:hash"]
    assert [c["config"] for c in summary["resolve"]] == ["lexical", "hybrid:hash"]
    lexical = summary["search"][0]
    assert lexical["queries"] == 60
    assert lexical["recall_at_5"] > 0.5  # a floor against a broken run, not a claim
    assert "## Resolve" in markdown(summary)
