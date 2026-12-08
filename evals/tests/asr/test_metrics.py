import pytest

from orderbol_evals.asr.metrics import char_edits, percentile, word_edits


def test_word_edits_corpus_level() -> None:
    edits = word_edits(["a b c d", "e f"], ["a x c", "e f g"])
    # one substitution, one deletion, one insertion over six reference words
    assert (edits.substitutions, edits.deletions, edits.insertions) == (1, 1, 1)
    assert edits.reference_units == 6
    assert edits.rate == pytest.approx(3 / 6)


def test_empty_hypothesis_deletes_every_word() -> None:
    edits = word_edits(["ek chai"], [""])
    assert (edits.deletions, edits.rate) == (2, 1.0)


def test_char_edits_count_spaces() -> None:
    edits = char_edits(["ab cd"], ["abcd"])
    assert edits.reference_units == 5
    assert edits.errors == 1


@pytest.mark.parametrize(
    ("refs", "hyps", "error"),
    [([], [], "no utterances"), (["a"], [], "length"), ([" "], ["a"], "empty")],
    ids=["none", "length", "empty-ref"],
)
def test_bad_inputs_are_rejected(refs: list[str], hyps: list[str], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        word_edits(refs, hyps)


def test_percentile_nearest_rank() -> None:
    values = [float(v) for v in range(1, 21)]  # 1..20
    assert percentile(values, 50) == 10
    assert percentile(values, 95) == 19
    assert percentile(values, 100) == 20
    assert percentile([7.0], 95) == 7.0
    with pytest.raises(ValueError, match="no values"):
        percentile([], 50)
