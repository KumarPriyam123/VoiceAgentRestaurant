"""Menu search pieces that need no database: constraint parsing, filters,
fusion, scoring, documents and the embedders' contracts."""

import json
import math
from pathlib import Path
from typing import get_args
from uuid import uuid4

import httpx2
import pytest

from orderbol_core.api.models import Allergen
from orderbol_core.main import build_embedder
from orderbol_core.schema import EMBEDDING_DIM
from orderbol_core.search.constraints import Filters, parse_constraints
from orderbol_core.search.documents import ItemText, doc_hash, embedding_text, terms
from orderbol_core.search.embedder import (
    OPENAI_EMBEDDINGS_URL,
    OPENAI_MODEL,
    E5OnnxEmbedder,
    EmbedderError,
    HashEmbedder,
    OpenAIEmbedder,
    cosine,
)
from orderbol_core.search.fusion import rrf
from orderbol_core.search.normalize import match_form
from orderbol_core.search.service import aligned, term_score, word_sim
from orderbol_core.seed import ALLERGENS, load_menu
from orderbol_core.settings import Settings
from orderbol_core.store.search import TermHit

# ---------- constraints from the guest's words ----------

NONE = Filters(available_only=False)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("kuch bina pyaaz-lehsun ka", Filters(veg=True, jain_only=True, available_only=False)),
        ("no onion no garlic dal", Filters(veg=True, jain_only=True, available_only=False)),
        ("लहसुन प्याज़ के बिना", Filters(veg=True, jain_only=True, available_only=False)),
        ("jain thali", Filters(veg=True, jain_only=True, available_only=False)),
        ("not too spicy veg starter", Filters(veg=True, max_spice=1, available_only=False)),
        ("bilkul teekha nahi", Filters(max_spice=0, available_only=False)),
        ("not spicy", Filters(max_spice=0, available_only=False)),
        ("zyada teekha nahi", Filters(max_spice=1, available_only=False)),
        ("kam teekha", Filters(max_spice=1, available_only=False)),
        ("mild please", Filters(max_spice=1, available_only=False)),
        ("non veg starter", Filters(veg=False, available_only=False)),
        ("non-veg", Filters(veg=False, available_only=False)),
        ("mujhe nuts se allergy hai", Filters(exclude_allergens=("nuts",), available_only=False)),
        ("kaju allergy", Filters(exclude_allergens=("nuts",), available_only=False)),
        ("dairy free starter", Filters(exclude_allergens=("dairy",), available_only=False)),
        ("biryani without egg", Filters(exclude_allergens=("egg",), available_only=False)),
        ("eggless cake", Filters(exclude_allergens=("egg",), available_only=False)),
        (
            "no prawns or fish",
            Filters(exclude_allergens=("fish", "shellfish"), available_only=False),
        ),
        # Words that only look like constraints.
        ("chicken tikka", NONE),
        ("egg curry", NONE),
        ("fish fry", NONE),
        ("garlic naan", NONE),
        ("pyaaz pakoda", NONE),
        ("spicy chicken", NONE),
        ("veg ya non-veg kuch bhi", NONE),
    ],
)
def test_parse_constraints(text: str, expected: Filters) -> None:
    assert parse_constraints(text).filters == expected


def test_constraint_words_are_consumed_but_dish_words_stay() -> None:
    parsed = parse_constraints("not too spicy veg starter")
    kept = [t for i, t in enumerate(parsed.tokens) if i not in parsed.consumed]
    assert kept == ["starter"]


def test_veg_and_non_veg_together_is_noted_not_filtered() -> None:
    parsed = parse_constraints("veg ya non veg")
    assert parsed.filters.veg is None
    assert parsed.notes


def test_allergy_mention_without_a_known_allergen_still_counts() -> None:
    assert parse_constraints("mujhe allergy hai").allergy_mentioned


# ---------- filters ----------


def test_merge_keeps_the_stricter_side() -> None:
    a = Filters(max_spice=2, exclude_allergens=("nuts",), categories=("desserts", "drinks"))
    b = Filters(max_spice=1, exclude_allergens=("dairy",), categories=("drinks",), veg=True)
    merged = a.merge(b)
    assert merged.max_spice == 1
    assert merged.exclude_allergens == ("dairy", "nuts")
    assert merged.categories == ("drinks",)
    assert merged.veg is True
    assert merged.available_only is True


def test_conflicting_diets_are_contradictory() -> None:
    assert Filters(veg=True).merge(Filters(veg=False)).contradictory
    assert Filters(jain_only=True).merge(Filters(veg=False)).contradictory
    assert not Filters(veg=True).merge(Filters(veg=True)).contradictory


def test_violations_name_each_broken_filter() -> None:
    f = Filters(veg=True, jain_only=True, max_spice=1, exclude_allergens=("nuts",))
    broken = f.violations(
        is_veg=False,
        is_jain=False,
        spice_level=3,
        category="x",
        allergens=["nuts", "dairy"],
        available=False,
    )
    assert broken == ["veg", "jain", "max_spice", "allergen:nuts", "available"]


def test_api_allergens_match_the_seed() -> None:
    assert set(get_args(Allergen)) == ALLERGENS


# ---------- fusion and scoring ----------


def test_rrf_rewards_agreement_and_is_stable() -> None:
    fused = rrf([["a", "b", "c"], ["b", "a"], ["b"]])
    assert [k for k, _ in fused] == ["b", "a", "c"]
    assert math.isclose(dict(fused)["c"], 1 / 63)
    assert rrf([["x", "y"]]) == [("x", 1 / 61), ("y", 1 / 62)]
    assert rrf([]) == []


def _hit(term: str, kind: str = "name", sim: float = 0.0, wsim: float = 0.0) -> TermHit:
    return TermHit(
        item_id=uuid4(),
        kind=kind,
        term=term,
        folded=match_form(term),
        similarity=sim,
        word_similarity=wsim,
    )


def test_term_score_orders_exact_contained_fuzzy_and_tags() -> None:
    exact = term_score(_hit("Butter Chicken", sim=1.0, wsim=1.0), "buter chiken")
    contained = term_score(_hit("butter chicken", sim=0.6, wsim=1.0), "buter chiken kadai panir")
    fuzzy = term_score(_hit("butter chicken", sim=0.55, wsim=0.6), "butr chikn")
    tag = term_score(_hit("dessert", kind="tag", sim=1.0, wsim=1.0), "desert")
    assert exact == 1.0
    assert contained == pytest.approx(0.5 + 0.45 * 2 / 4)
    assert fuzzy <= 0.85
    assert tag == 0.5


def test_a_partial_name_explains_less_than_a_misspelled_whole_name() -> None:
    """ "galik nan" (garlic naan, misheard): the alias "nan" is inside it, but
    "garlik nan" explains both words, so it must stay within reach."""
    nan = term_score(_hit("nan", sim=0.4, wsim=1.0), "galik nan")
    garlic = term_score(_hit("garlik nan", sim=0.62, wsim=0.62), "galik nan")
    assert nan < 0.75  # never a confident match on half the words
    assert nan - garlic < 0.2  # both stay candidates


def test_an_exact_word_beats_a_look_alike_word() -> None:
    palak = term_score(_hit("palak panir", sim=0.6, wsim=0.6), "panir")
    water = term_score(_hit("pani", sim=0.57, wsim=0.8), "panir")
    assert palak > water


def test_word_sim_matches_pg_trgm_padding() -> None:
    assert word_sim("nan", "nan") == 1.0
    # {"  n", " na", "nan", "an "} vs {"  n", " na", "naa", "aan", "an "}: 3 shared of 6;
    # Postgres agrees: SELECT similarity('nan', 'naan') = 0.5
    assert word_sim("nan", "naan") == pytest.approx(0.5)
    assert aligned("palak panir", "panir") > aligned("pani", "panir")


# ---------- normalisation and documents ----------


@pytest.mark.parametrize(
    ("text", "form"),
    [
        ("do plate chole masala", "chole masala"),
        ("mujhe ek shahi tukda chahiye", "shahi tukda"),
        ("chicken 65", "chicken 65"),
        ("पनीर टिक्का", "paneer tikka"),
        ("Butter-Naan!", "butter naan"),
    ],
)
def test_match_form(text: str, form: str) -> None:
    """Fillers and quantities go; spelling and script fold to one form."""
    assert match_form(text) == match_form(form)
    assert len(match_form(text).split()) == len(form.split())


def _item(**changes: object) -> ItemText:
    base: dict[str, object] = {
        "name_en": "Garlic Naan",
        "name_hi": "गार्लिक नान",
        "aliases": ("lehsun naan", "garlic nan"),
        "description": "Naan with chopped garlic.",
        "category_en": "Breads",
        "category_hi": "ब्रेड",
        "category_tags": ("bread", "roti"),
        "is_veg": True,
        "is_jain": False,
        "spice_level": 0,
    }
    base.update(changes)
    return ItemText(**base)  # type: ignore[arg-type]  # test data built by keyword


def test_terms_cover_both_scripts_aliases_and_tags_once() -> None:
    found = terms(_item(aliases=("lehsun naan", "garlic nan", "Garlic naan")))
    kinds = {(t.kind, t.folded) for t in found}
    assert ("name", match_form("garlic naan")) in kinds
    assert ("alias", match_form("lehsun naan")) in kinds
    assert ("tag", "bread") in kinds
    folded = [t.folded for t in found]
    assert len(folded) == len(set(folded))


def test_doc_hash_follows_the_embedded_text() -> None:
    a = _item()
    assert doc_hash(a) == doc_hash(_item())
    assert doc_hash(a) != doc_hash(_item(description="Naan with garlic and butter."))
    assert "गार्लिक नान" in embedding_text(a)


def test_no_spoken_form_names_two_dishes() -> None:
    """After folding (spelling variants, both scripts), every name and alias
    must point at one dish, or search could not tell them apart."""
    owners: dict[str, set[str]] = {}
    menu = load_menu()
    for category in menu.categories:
        for item in category.items:
            text = ItemText(
                name_en=item.name_en,
                name_hi=item.name_hi,
                aliases=tuple(item.aliases),
                description=item.description,
                category_en=category.name_en,
                category_hi=category.name_hi,
                category_tags=tuple(category.tags),
                is_veg=item.veg,
                is_jain=item.jain,
                spice_level=item.spice,
            )
            for t in terms(text):
                if t.kind != "tag":
                    owners.setdefault(t.folded, set()).add(item.slug)
    shared = {form: slugs for form, slugs in owners.items() if len(slugs) > 1}
    assert shared == {}


# ---------- embedders ----------


async def test_hash_embedder_is_deterministic_and_normalised() -> None:
    emb = HashEmbedder()
    a, b = await emb.embed_documents(["paneer tikka", "paneer tikka"])
    assert a == b
    assert len(a) == EMBEDDING_DIM
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-5)
    assert emb.calls == 2
    q = await emb.embed_query("paneer")
    assert cosine(q, a) > cosine(q, (await emb.embed_documents(["gulab jamun"]))[0])


def _openai(handler: object) -> OpenAIEmbedder:
    return OpenAIEmbedder("sk-test", transport=httpx2.MockTransport(handler))  # type: ignore[arg-type]


async def test_openai_embedder_request_and_response() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert str(request.url) == OPENAI_EMBEDDINGS_URL
        assert request.headers["Authorization"] == "Bearer sk-test"
        body = json.loads(request.content)
        seen.append(body)
        data = [
            {"object": "embedding", "index": i, "embedding": [float(i + 1)] * EMBEDDING_DIM}
            for i in range(len(body["input"]))
        ]
        return httpx2.Response(
            200, json={"data": list(reversed(data)), "usage": {"total_tokens": 7}}
        )

    emb = _openai(handler)
    vectors = await emb.embed_documents(["a", "b"])
    assert seen == [
        {"model": OPENAI_MODEL, "input": ["a", "b"], "dimensions": 384, "encoding_format": "float"}
    ]
    assert len(vectors) == 2
    assert math.isclose(sum(x * x for x in vectors[1]), 1.0, rel_tol=1e-5)
    assert emb.tokens_used == 7
    assert emb.model_id == "openai/text-embedding-3-small@384"


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(429, json={"error": {"message": "rate limited"}}),
        httpx2.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]}),
        httpx2.Response(200, json={"data": []}),
    ],
)
async def test_openai_embedder_errors_are_embedder_errors(response: httpx2.Response) -> None:
    emb = _openai(lambda _request: response)
    with pytest.raises(EmbedderError):
        await emb.embed_query("paneer")


async def test_openai_network_failure_is_an_embedder_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    with pytest.raises(EmbedderError):
        await _openai(handler).embed_query("paneer")


async def test_local_model_missing_is_an_embedder_error(tmp_path: Path) -> None:
    emb = E5OnnxEmbedder(tmp_path)
    assert not emb.available()
    with pytest.raises(EmbedderError):
        await emb.embed_query("paneer")


def test_build_embedder_degrades_to_none(offline_settings: Settings, tmp_path: Path) -> None:
    assert build_embedder(offline_settings) is None  # provider "none" in tests
    local = offline_settings.model_copy(
        update={"embedding_provider": "local", "embedding_model_dir": tmp_path}
    )
    assert build_embedder(local) is None
    openai = offline_settings.model_copy(
        update={"embedding_provider": "openai", "openai_api_key": None}
    )
    assert build_embedder(openai) is None
