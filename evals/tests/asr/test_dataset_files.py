"""The committed dataset files are reproducible and consistent."""

from asr_testkit import prompts, vocab

from orderbol_evals.asr.cli import lexicon_classes_text
from orderbol_evals.asr.dataset import check_dataset
from orderbol_evals.asr.manifest import read_manifest
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.prompts import generate_prompts, prompts_csv
from orderbol_evals.asr.speakers import read_test_speakers


def test_prompts_csv_is_generated_and_up_to_date() -> None:
    expected = prompts_csv(generate_prompts(vocab()))
    assert (ASR_DIR / "prompts.csv").read_text(encoding="utf-8") == expected
    # deterministic: a second generation gives the same prompts
    assert prompts_csv(generate_prompts(vocab())) == expected


def test_lexicon_classes_snapshot_is_up_to_date() -> None:
    current = (ASR_DIR / "lexicon_classes.txt").read_text(encoding="utf-8")
    assert current == lexicon_classes_text(vocab()), "run: scripts/asr.sh lexicon --write"


def test_menu_spoken_forms_agree_across_scripts() -> None:
    assert vocab().script_mismatches() == []


def test_first_150_prompts_cover_every_dish() -> None:
    slugs = {i.slug for i in vocab().items}
    covered = {d for p in prompts()[:150] for d in p.dish_ids}
    assert covered == slugs


def test_reference_dishes_are_found_in_every_prompt() -> None:
    from orderbol_evals.asr.dishes import DishMatcher

    matcher = DishMatcher(vocab().items, vocab().normaliser)
    for p in prompts():
        for text in (p.text_roman, p.text_deva):
            found = sorted(m.slug for m in matcher.find(text))
            assert found == sorted(p.dish_ids), (p.prompt_id, text)


def test_manifest_and_speaker_list_are_consistent() -> None:
    rows = read_manifest(ASR_DIR / "manifest.csv")
    problems = check_dataset(vocab(), list(prompts()), rows, ASR_DIR / "TEST_SPEAKERS.txt", None)
    assert problems == []
    real = {r.speaker_id for r in rows if r.source == "real"}
    assert real <= set(read_test_speakers(ASR_DIR / "TEST_SPEAKERS.txt"))
