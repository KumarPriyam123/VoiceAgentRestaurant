"""Load and check the menu search datasets in ``evals/menu_search``.

Every dish slug in a dataset must exist in the seed, and every relevant set is
resolved against the seed (with the dataset's sold-out dishes applied) before
anything runs, so a typo in a label fails loudly instead of lowering a score.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from orderbol_core.search.constraints import Filters
from orderbol_core.seed import ALLERGENS, MenuSeed

Kind = Literal["exact", "misspelling", "devanagari", "descriptive", "constraint", "sold_out"]
KINDS: tuple[Kind, ...] = (
    "exact",
    "misspelling",
    "devanagari",
    "descriptive",
    "constraint",
    "sold_out",
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class FilterSpec(_Model):
    veg: bool | None = None
    jain_only: bool = False
    max_spice: Annotated[int, Field(ge=0, le=3)] | None = None
    categories: list[str] | None = None
    exclude_allergens: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _known_allergens(self) -> FilterSpec:
        unknown = set(self.exclude_allergens) - ALLERGENS
        if unknown:
            raise ValueError(f"unknown allergens {sorted(unknown)}")
        return self

    def to_filters(self, available_only: bool = True) -> Filters:
        return Filters(
            veg=self.veg,
            jain_only=self.jain_only,
            max_spice=self.max_spice,
            categories=tuple(self.categories) if self.categories is not None else None,
            exclude_allergens=tuple(sorted(self.exclude_allergens)),
            available_only=available_only,
        )


class Query(_Model):
    id: str
    kind: Kind
    text: Annotated[str, Field(min_length=1, max_length=300)]
    filters: FilterSpec | None = None
    constraints: FilterSpec | None = None
    relevant: list[str] | None = None
    relevant_where: FilterSpec | None = None
    absent: list[str] = Field(default_factory=list)
    notice: bool = False

    @model_validator(mode="after")
    def _one_relevance(self) -> Query:
        if (self.relevant is None) == (self.relevant_where is None):
            raise ValueError(f"{self.id}: give exactly one of relevant or relevant_where")
        return self

    def hard_filters(self) -> Filters:
        """What every returned dish must satisfy: explicit filters, the guest's
        stated constraints and availability."""
        out = Filters()
        for spec in (self.filters, self.constraints):
            if spec is not None:
                out = out.merge(spec.to_filters())
        return out


class QuerySet(_Model):
    unavailable: list[str] = Field(default_factory=list)
    queries: list[Query] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> QuerySet:
        ids = [q.id for q in self.queries]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate query ids")
        return self


class ResolveItem(_Model):
    id: str
    text: Annotated[str, Field(min_length=1, max_length=200)]
    expected: str
    engine: str
    utt_id: str
    missed_in_p02: bool


class Source(_Model):
    file: str
    sha256: str


class ResolveSet(_Model):
    purpose: str
    audio: str
    label: str
    built_by: str
    sources: list[Source]
    items: list[ResolveItem] = Field(min_length=1)


@dataclass(frozen=True)
class Dish:
    slug: str
    category: str
    veg: bool
    jain: bool
    spice: int
    allergens: tuple[str, ...]
    available: bool

    def breaks(self, filters: Filters) -> list[str]:
        return filters.violations(
            is_veg=self.veg,
            is_jain=self.jain,
            spice_level=self.spice,
            category=self.category,
            allergens=self.allergens,
            available=self.available,
        )


def dishes(menu: MenuSeed, unavailable: list[str]) -> dict[str, Dish]:
    sold_out = set(unavailable)
    return {
        item.slug: Dish(
            slug=item.slug,
            category=category.slug,
            veg=item.veg,
            jain=item.jain,
            spice=item.spice,
            allergens=tuple(item.allergens),
            available=item.slug not in sold_out,
        )
        for category in menu.categories
        for item in category.items
    }


def relevant_set(query: Query, menu: dict[str, Dish]) -> list[str]:
    if query.relevant is not None:
        return list(query.relevant)
    assert query.relevant_where is not None  # _one_relevance
    where = query.relevant_where.to_filters()
    return [slug for slug, dish in menu.items() if not dish.breaks(where)]


def check_queries(qs: QuerySet, menu_seed: MenuSeed) -> list[str]:
    """Label errors: unknown slugs or categories, relevant dishes that are sold
    out or break the query's own hard filters."""
    menu = dishes(menu_seed, qs.unavailable)
    categories = {c.slug for c in menu_seed.categories}
    problems = [f"unavailable: unknown dish {s}" for s in qs.unavailable if s not in menu]
    for q in qs.queries:
        unknown: list[str] = []
        specs = [s for s in (q.filters, q.constraints, q.relevant_where) if s is not None]
        for spec in specs:
            for c in spec.categories or []:
                if c not in categories:
                    unknown.append(f"{q.id}: unknown category {c}")
        for slug in [*(q.relevant or []), *q.absent]:
            if slug not in menu:
                unknown.append(f"{q.id}: unknown dish {slug}")
        problems += unknown
        if unknown:
            continue  # the checks below need every slug to exist
        hard = q.hard_filters()
        relevant = relevant_set(q, menu)
        for slug in relevant:
            broken = menu[slug].breaks(hard)
            if broken:
                problems.append(f"{q.id}: relevant dish {slug} breaks {broken}")
        if q.relevant_where is not None and not relevant:
            problems.append(f"{q.id}: relevant_where matches no dish")
        if q.kind == "sold_out" and relevant:
            problems.append(f"{q.id}: a sold_out query has no relevant dish")
        if q.kind == "sold_out" and not any(not menu[s].available for s in q.absent):
            problems.append(f"{q.id}: a sold_out query must name a sold-out dish in absent")
    return problems


def check_resolve(rs: ResolveSet, menu_seed: MenuSeed) -> list[str]:
    slugs = {item.slug for item in menu_seed.items}
    problems = [f"{r.id}: unknown dish {r.expected}" for r in rs.items if r.expected not in slugs]
    ids = [r.id for r in rs.items]
    if len(set(ids)) != len(ids):
        problems.append("duplicate resolve ids")
    return problems


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_queries(path: Path) -> QuerySet:
    return QuerySet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def load_resolve(path: Path) -> ResolveSet:
    return ResolveSet.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
