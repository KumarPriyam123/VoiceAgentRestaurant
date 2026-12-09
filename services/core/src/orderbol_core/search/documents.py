"""What search knows about each menu item, built from core's own menu data.

Three views of one item:

- ``terms``: its names, aliases and tags in folded Roman form, one row each,
  for trigram matching (``menu_search_terms``).
- ``search_text``: the folded words of names, aliases, description and tags,
  for full-text search.
- ``embedding_text``: a readable passage (both scripts) for the embedding model,
  and ``doc_hash``, the hash that decides whether an embedding is stale.

Everything is derived from columns staff and the seed already maintain, so the
search index never holds facts the menu does not.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from orderbol_core.search.normalize import fold_tokens, match_form

SPICE_WORDS = {0: "not spicy", 1: "mild", 2: "spicy", 3: "very spicy"}

# Bump when the embedding text format changes: every item is then re-embedded.
DOC_FORMAT = "1"


@dataclass(frozen=True, slots=True)
class ItemText:
    """The menu facts search uses for one item."""

    name_en: str
    name_hi: str
    aliases: tuple[str, ...]
    description: str
    category_en: str
    category_hi: str
    category_tags: tuple[str, ...]
    is_veg: bool
    is_jain: bool
    spice_level: int


@dataclass(frozen=True, slots=True)
class Term:
    kind: str  # name | alias | tag
    term: str  # as written in the menu
    folded: str  # match form


def diet_tags(item: ItemText) -> list[str]:
    tags = ["veg", "vegetarian"] if item.is_veg else ["non veg"]
    if item.is_jain:
        tags.append("jain")
    tags.append("mild" if item.spice_level <= 1 else "spicy")
    return tags


def terms(item: ItemText) -> list[Term]:
    """Names, aliases and tags in match form, each form once (a name wins over
    an alias that folds to it, an alias over a tag)."""
    raw = [
        ("name", item.name_en),
        ("name", item.name_hi),
        *(("alias", a) for a in item.aliases),
        ("tag", item.category_en),
        *(("tag", t) for t in (*item.category_tags, *diet_tags(item))),
    ]
    out: list[Term] = []
    seen: set[str] = set()
    for kind, term in raw:
        folded = match_form(term)
        if folded and folded not in seen:
            seen.add(folded)
            out.append(Term(kind, term, folded))
    return out


def search_text(item: ItemText) -> str:
    """Folded words for full-text search (Postgres ``simple`` configuration)."""
    parts = [
        item.name_en,
        item.name_hi,
        *item.aliases,
        item.description,
        item.category_en,
        *item.category_tags,
        *diet_tags(item),
    ]
    words: list[str] = []
    for part in parts:
        words.extend(t for t in fold_tokens(part) if not t.isdigit() or len(t) > 1)
    return " ".join(words)


def embedding_text(item: ItemText) -> str:
    """A readable passage for the embedding model, in both scripts."""
    diet = "Vegetarian" if item.is_veg else "Non-vegetarian"
    if item.is_jain:
        diet += ", Jain (no onion, no garlic)"
    tags = ", ".join(item.category_tags)
    return (
        f"{item.name_en} ({item.name_hi}). Also called: {', '.join(item.aliases)}. "
        f"{item.category_en} ({item.category_hi}){': ' + tags if tags else ''}. "
        f"{item.description} {diet}. {SPICE_WORDS[item.spice_level].capitalize()}."
    )


def doc_hash(item: ItemText) -> str:
    """Hash of everything an embedding depends on (text and its format)."""
    payload = f"{DOC_FORMAT}\n{embedding_text(item)}".encode()
    return hashlib.sha256(payload).hexdigest()
