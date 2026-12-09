"""Hard filters for menu search, and the guest words that imply them.

Filters are applied in SQL before anything is ranked (I5 and the P03 failure
mode): a dish that breaks one never reaches a ranking, so no ranking mistake can
recommend it. Callers pass filters explicitly; ``parse_constraints`` also reads
them from the guest's own words ("kuch bina pyaaz-lehsun ka", "not too spicy",
"mujhe nuts se allergy hai"). Explicit and parsed filters are merged, and the
stricter side always wins.

The menu data decides what a filter can mean, and nothing is inferred beyond it:

- "no onion / garlic" can only be honoured through the Jain flag (Jain dishes
  are made without onion and garlic); the menu lists no onion data otherwise.
- Allergen filters drop dishes whose menu entry *lists* the allergen. That is
  not a promise a dish is free of it (I5): results carry a notice to say so.
- "not spicy" keeps spice level 0; "not too spicy", "kam teekha" and "mild"
  keep levels 0-1.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace

from orderbol_core.search.hinglish import fold
from orderbol_core.search.normalize import fold_tokens

# Allergen words the menu uses (orderbol_core.seed.ALLERGENS).
ALLERGEN_NOTICE = (
    "Filtered on the allergens the menu lists for each dish. This is not a promise "
    "that a dish is free of them; please confirm with the restaurant staff."
)


def _folded(words: str) -> frozenset[str]:
    return frozenset(f for f in (fold(w) for w in words.split()) if f)


NEGATORS = _folded("bina binaa without no not nahi nahin nai mat free avoid except bagair baghair")
ALLERGY_WORDS = _folded("allergy allergic allergies alergy allergi intolerant intolerance")
GLUE = _folded("ka ke ki se to of aur and or ya also bhi koi")
ONION = _folded("pyaz pyaaz piyaz piaz pyaj onion onions kanda")
GARLIC = _folded("lehsun lahsun lasun lahasun lehson garlic")
JAIN = _folded("jain")
VEG = _folded("veg vegetarian veggie shakahari sakahari vej")
NONVEG = _folded("nonveg nonvegetarian mansahari maansahari masahari")
NON = _folded("non")
SPICE = _folded("teekha tikha tekha tiikha spicy spice spices mirchi mirch chilli chili jhal")
INTENSIFIERS = _folded("too very zyada jyada jada bahut much extra itna")
LOW = _folded("kam less halka halki light")
MILD = _folded("mild")
AT_ALL = _folded("bilkul at all")

ALLERGEN_WORDS: dict[str, frozenset[str]] = {
    "nuts": _folded(
        "nut nuts kaju badam cashew cashews almond almonds pista pistachio walnut akhrot "
        "dryfruit dryfruits"
    ),
    "peanuts": _folded("peanut peanuts moongphali mungfali groundnut"),
    "dairy": _folded("dairy milk doodh dudh lactose"),
    "gluten": _folded("gluten wheat gehun maida atta"),
    "egg": _folded("egg eggs anda ande"),
    "fish": _folded("fish machli machhli machhi macchi"),
    "shellfish": _folded("shellfish prawn prawns shrimp shrimps jhinga jhinge"),
    "soy": _folded("soy soya"),
    "sesame": _folded("sesame til"),
    "mustard": _folded("mustard sarson"),
}
EGGLESS = _folded("eggless")

SPICE_MAX = 3
_SPICE_MODIFIERS = INTENSIFIERS | AT_ALL | LOW


def _spice_or_modifier(token: str) -> bool:
    return token in SPICE or token in _SPICE_MODIFIERS


@dataclass(frozen=True, slots=True)
class Filters:
    """Hard filters. ``None`` / empty means "no constraint"."""

    veg: bool | None = None  # True: veg only; False: non-veg only
    jain_only: bool = False
    max_spice: int | None = None
    categories: tuple[str, ...] | None = None  # category slugs
    exclude_allergens: tuple[str, ...] = ()
    available_only: bool = True
    # veg and non-veg were both demanded: nothing can satisfy the request
    contradictory: bool = False

    def merge(self, other: Filters) -> Filters:
        """Both sets of constraints at once (the stricter side of each)."""
        veg, contradictory = self.veg, self.contradictory or other.contradictory
        if other.veg is not None:
            if veg is not None and veg != other.veg:
                contradictory = True
            veg = other.veg if veg is None else veg
        spices = [s for s in (self.max_spice, other.max_spice) if s is not None]
        categories = self.categories
        if other.categories is not None:
            categories = (
                other.categories
                if categories is None
                else tuple(c for c in categories if c in other.categories)
            )
        jain_only = self.jain_only or other.jain_only
        return Filters(
            veg=veg,
            jain_only=jain_only,
            max_spice=min(spices) if spices else None,
            categories=categories,
            exclude_allergens=tuple(
                sorted(set(self.exclude_allergens) | set(other.exclude_allergens))
            ),
            available_only=self.available_only or other.available_only,
            contradictory=contradictory or (jain_only and veg is False),
        )

    def violations(
        self,
        *,
        is_veg: bool,
        is_jain: bool,
        spice_level: int,
        category: str,
        allergens: Iterable[str],
        available: bool,
    ) -> list[str]:
        """Which filters an item breaks (used by tests and the eval, never to rank)."""
        broken: list[str] = []
        if self.contradictory:
            broken.append("contradictory")
        if self.veg is True and not is_veg:
            broken.append("veg")
        if self.veg is False and is_veg:
            broken.append("non_veg")
        if self.jain_only and not is_jain:
            broken.append("jain")
        if self.max_spice is not None and spice_level > self.max_spice:
            broken.append("max_spice")
        if self.categories is not None and category not in self.categories:
            broken.append("category")
        hit = sorted(set(self.exclude_allergens) & set(allergens))
        broken.extend(f"allergen:{a}" for a in hit)
        if self.available_only and not available:
            broken.append("available")
        return broken


@dataclass(frozen=True, slots=True)
class Constraint:
    kind: str  # veg | non_veg | jain | max_spice | allergen
    value: str  # "true", "1", "nuts", ...
    phrase: str  # the guest's words, folded


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    tokens: tuple[str, ...]  # folded tokens of the whole text
    filters: Filters
    constraints: tuple[Constraint, ...]
    consumed: frozenset[int]  # token positions that expressed a constraint
    allergy_mentioned: bool = False
    notes: tuple[str, ...] = field(default=())


def _span(
    tokens: list[str],
    i: int,
    is_target: Callable[[str], bool],
    triggers: frozenset[str],
    glue: frozenset[str],
    reach: int = 3,
) -> list[int] | None:
    """Positions from a trigger to ``tokens[i]``, if one is reachable.

    Walks left, then right, from ``i`` across glue words and other targets, at
    most ``reach`` steps; the first trigger word found closes the span.
    """
    for step in (-1, 1):
        span = [i]
        j = i + step
        while 0 <= j < len(tokens) and len(span) <= reach:
            tok = tokens[j]
            if tok in triggers:
                span.append(j)
                return sorted(span)
            if tok in glue or is_target(tok):
                span.append(j)
                j += step
                continue
            break
    return None


def _phrase(tokens: list[str], span: Iterable[int]) -> str:
    positions = sorted(span)
    return " ".join(tokens[positions[0] : positions[-1] + 1])


def parse_constraints(text: str) -> ParsedQuery:
    """Read diet, spice and allergen constraints from a guest's words."""
    tokens = fold_tokens(text)
    found: list[Constraint] = []
    consumed: set[int] = set()
    # Words never ask for availability; the caller's filters decide that.
    filters = Filters(available_only=False)
    notes: list[str] = []

    def use(kind: str, value: str, span: Iterable[int]) -> None:
        span = list(span)
        consumed.update(span)
        found.append(Constraint(kind, value, _phrase(tokens, span)))

    # Jain, or "no onion / garlic" (only the Jain flag can honour it).
    for i, tok in enumerate(tokens):
        if tok in JAIN:
            use("jain", "true", [i])
        elif (tok in ONION or tok in GARLIC) and i not in consumed:
            span = _span(tokens, i, lambda t: t in ONION or t in GARLIC, NEGATORS, GLUE)
            if span is not None:
                use("jain", "true", span)
    jain = any(c.kind == "jain" for c in found)

    # Veg / non-veg. Both at once ("veg ya non-veg") means the guest has no preference.
    veg_at: list[int] = []
    nonveg_at: list[list[int]] = []
    for i, tok in enumerate(tokens):
        if tok in NONVEG:
            nonveg_at.append([i])
        elif tok in VEG:
            if i > 0 and tokens[i - 1] in NON:
                nonveg_at.append([i - 1, i])
            else:
                veg_at.append(i)
    if veg_at and nonveg_at:
        notes.append("both veg and non-veg mentioned: no diet filter")
    elif veg_at:
        for i in veg_at:
            use("veg", "true", [i])
    elif nonveg_at:
        for span in nonveg_at:
            use("non_veg", "true", span)

    # Spice ceilings.
    spice_caps: list[int] = []
    for i, tok in enumerate(tokens):
        if tok in MILD:
            use("max_spice", "1", [i])
            spice_caps.append(1)
            continue
        if tok not in SPICE:
            continue
        span = _span(tokens, i, _spice_or_modifier, NEGATORS, GLUE, reach=4)
        if span is not None:
            # "not too spicy" / "zyada teekha nahi": the intensifier may sit on
            # either side of the spice word, outside the negated span.
            near = range(max(0, i - 2), min(len(tokens), i + 3))
            softened = any(tokens[j] in INTENSIFIERS for j in near)
            cap = 1 if softened else 0
            use("max_spice", str(cap), span)
            spice_caps.append(cap)
            continue
        low = _span(tokens, i, lambda t: t in SPICE, LOW, frozenset(), reach=1)
        if low is not None:
            use("max_spice", "1", low)
            spice_caps.append(1)

    # Allergens the menu lists.
    excluded: set[str] = set()
    allergen_of = {w: a for a, words in ALLERGEN_WORDS.items() for w in words}
    for i, tok in enumerate(tokens):
        if tok in EGGLESS:
            use("allergen", "egg", [i])
            excluded.add("egg")
            continue
        allergen = allergen_of.get(tok)
        if allergen is None:
            continue
        span = _span(tokens, i, lambda t: t in allergen_of, NEGATORS | ALLERGY_WORDS, GLUE)
        if span is not None:
            for j in span:
                if tokens[j] in allergen_of:
                    excluded.add(allergen_of[tokens[j]])
            use("allergen", allergen, span)

    if jain:
        filters = replace(filters, jain_only=True, veg=True)
    if any(c.kind == "veg" for c in found):
        filters = replace(filters, veg=True)
    if any(c.kind == "non_veg" for c in found):
        filters = filters.merge(Filters(veg=False, available_only=False))
    if spice_caps:
        filters = replace(filters, max_spice=min(spice_caps))
    if excluded:
        filters = replace(filters, exclude_allergens=tuple(sorted(excluded)))
    return ParsedQuery(
        tokens=tuple(tokens),
        filters=filters,
        constraints=tuple(found),
        consumed=frozenset(consumed),
        allergy_mentioned=any(t in ALLERGY_WORDS for t in tokens) or bool(excluded),
        notes=tuple(notes),
    )
