"""Menu vocabulary for the ASR suite: spoken forms, dish aliases and the normaliser.

Sources, all versioned in git:

- the seed menu (``services/core/seed/chulha.yaml``), read through core's
  validated loader;
- ``evals/asr/spoken_forms.yaml``: what a guest says for an item or option when
  the menu's Hindi name is a translation rather than a transliteration
  (``Steamed Rice`` / ``सादा चावल``), so Roman and Devanagari prompts say the same;
- ``evals/asr/lexicon.yaml``: reviewed Devanagari spellings of English words and
  Roman spelling variants the rules cannot derive;
- ``evals/asr/templates.yaml``: prompt templates (their aligned words join too).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from orderbol_core.search.hinglish import fold, roman_form, tokenize
from orderbol_core.seed import MenuSeed, load_menu
from orderbol_evals.asr.paths import ASR_DIR
from orderbol_evals.asr.text import (
    Lexicon,
    Normaliser,
    is_spelling_variant,
    is_transliteration_pair,
)

Text = Annotated[str, StringConstraints(min_length=1, max_length=120)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpokenForm(_Model):
    roman: Text
    deva: Text


class SpokenForms(_Model):
    items: dict[str, SpokenForm] = Field(default_factory=dict)
    sizes: dict[str, SpokenForm] = Field(default_factory=dict)
    spice_levels: dict[str, SpokenForm] = Field(default_factory=dict)
    addons: dict[str, SpokenForm] = Field(default_factory=dict)
    # item slug -> choice option key -> spoken form
    choices: dict[str, dict[str, SpokenForm]] = Field(default_factory=dict)


class CuratedLexicon(_Model):
    version: int
    devanagari: dict[Text, Text] = Field(default_factory=dict)
    roman_variants: list[list[Text]] = Field(default_factory=list)


class Quantity(_Model):
    value: Annotated[int, Field(ge=1, le=12)]
    roman: Text
    deva: Text


class Template(_Model):
    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+$")]
    roman: Text
    deva: Text


class Templates(_Model):
    version: int
    seed: int
    count: Annotated[int, Field(ge=1, le=2000)]
    quantities: list[Quantity] = Field(min_length=1)
    tables: Annotated[int, Field(ge=1, le=200)]
    templates: list[Template] = Field(min_length=1)


def _read_yaml(path: Path) -> object:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Option:
    key: str
    roman: str
    deva: str


@dataclass(frozen=True)
class Item:
    slug: str
    name_en: str
    name_hi: str
    roman: str  # what the prompt says, Roman script
    deva: str  # what the prompt says, Devanagari
    aliases: tuple[str, ...]
    sizes: tuple[Option, ...]
    spice: bool
    addons: tuple[Option, ...]
    choices: tuple[Option, ...]

    @property
    def written_forms(self) -> tuple[str, ...]:
        """Every way the dish may be written in a transcript."""
        forms = (self.name_en, self.name_hi, self.roman, self.deva, *self.aliases)
        return tuple(dict.fromkeys(forms))


class Vocabulary:
    """Menu + reviewed word lists → spoken forms and a shared ``Normaliser``."""

    def __init__(
        self,
        menu: MenuSeed,
        spoken: SpokenForms,
        curated: CuratedLexicon,
        templates: Templates,
    ) -> None:
        self.menu = menu
        self.spoken = spoken
        self.curated = curated
        self.templates = templates

    @classmethod
    def load(cls, asr_dir: Path = ASR_DIR, seed_file: Path | None = None) -> Vocabulary:
        menu = load_menu(seed_file) if seed_file else load_menu()
        return cls(
            menu,
            SpokenForms.model_validate(_read_yaml(asr_dir / "spoken_forms.yaml")),
            CuratedLexicon.model_validate(_read_yaml(asr_dir / "lexicon.yaml")),
            Templates.model_validate(_read_yaml(asr_dir / "templates.yaml")),
        )

    # ---------- parallel pairs ----------

    def _option_pairs(self) -> list[tuple[str, str]]:
        m, s = self.menu, self.spoken
        pairs: list[tuple[str, str]] = []
        for key, names in m.sizes.items():
            pairs.append((names.name_en, names.name_hi))
            if key in s.sizes:
                pairs.append((s.sizes[key].roman, s.sizes[key].deva))
        for key, names in m.spice_levels.items():
            pairs.append((names.name_en, names.name_hi))
            if key in s.spice_levels:
                pairs.append((s.spice_levels[key].roman, s.spice_levels[key].deva))
        for key, addon in m.addons.items():
            pairs.append((addon.name_en, addon.name_hi))
            if key in s.addons:
                pairs.append((s.addons[key].roman, s.addons[key].deva))
        for item in m.items:
            if item.choices:
                for key, opt in item.choices.options.items():
                    pairs.append((opt.name_en, opt.name_hi))
                    form = s.choices.get(item.slug, {}).get(key)
                    if form:
                        pairs.append((form.roman, form.deva))
        return pairs

    def parallel_pairs(self) -> list[tuple[str, str]]:
        """(Roman, Devanagari) texts that say the same thing word for word."""
        # Category names are never spoken in prompts and would join unrelated
        # words (Main Course / मेन kept "main" and "men", i.e. में, together).
        pairs: list[tuple[str, str]] = []
        for item in self.menu.items:
            pairs.append((item.name_en, item.name_hi))
            if item.slug in self.spoken.items:
                form = self.spoken.items[item.slug]
                pairs.append((form.roman, form.deva))
        pairs += self._option_pairs()
        for template in self.templates.templates:
            pairs.append((_strip_slots(template.roman), _strip_slots(template.deva)))
        for q in self.templates.quantities:
            pairs.append((q.roman, q.deva))
        return pairs

    @cached_property
    def lexicon(self) -> Lexicon:
        lex = Lexicon()
        preferred: list[str] = []
        for roman, _ in self.parallel_pairs():
            preferred += [fold(t) for t in tokenize(roman)]
        preferred += [fold(t) for v in self.curated.devanagari.values() for t in tokenize(v)]
        lex.prefer(preferred)

        for roman, deva in self.parallel_pairs():
            r_toks = [fold(t) for t in tokenize(roman)]
            d_toks = [roman_form(t) for t in tokenize(deva)]
            if len(r_toks) != len(d_toks):
                continue
            for a, b in zip(r_toks, d_toks, strict=True):
                if is_transliteration_pair(a, b):
                    lex.union(a, b)

        for item in self.menu.items:
            base = [fold(t) for t in tokenize(item.name_en)]
            for alias in item.aliases:
                toks = [fold(t) for t in tokenize(alias)]
                if len(toks) != len(base):
                    continue
                for a, b in zip(base, toks, strict=True):
                    if is_spelling_variant(a, b):
                        lex.union(a, b)

        for deva, roman in self.curated.devanagari.items():
            d_toks = [roman_form(t) for t in tokenize(deva)]
            r_toks = [fold(t) for t in tokenize(roman)]
            if len(d_toks) != len(r_toks):
                raise ValueError(f"lexicon.yaml: {deva!r} and {roman!r} differ in word count")
            for a, b in zip(r_toks, d_toks, strict=True):
                lex.union(a, b)
        for group in self.curated.roman_variants:
            folded = [fold(w) for w in group]
            for other in folded[1:]:
                lex.union(folded[0], other)
        return lex

    @cached_property
    def normaliser(self) -> Normaliser:
        return Normaliser(self.lexicon)

    # ---------- spoken forms ----------

    def _option(self, key: str, en: str, hi: str, override: SpokenForm | None) -> Option:
        if override:
            return Option(key, override.roman, override.deva)
        return Option(key, en.lower(), hi)

    @cached_property
    def items(self) -> list[Item]:
        m, s = self.menu, self.spoken
        out: list[Item] = []
        for item in m.items:
            form = s.items.get(item.slug)
            sizes = tuple(
                self._option(k, m.sizes[k].name_en, m.sizes[k].name_hi, s.sizes.get(k))
                for k in (item.sizes or {})
            )
            addons = tuple(
                self._option(k, m.addons[k].name_en, m.addons[k].name_hi, s.addons.get(k))
                for k in item.addons
            )
            choices = (
                tuple(
                    self._option(k, o.name_en, o.name_hi, s.choices.get(item.slug, {}).get(k))
                    for k, o in item.choices.options.items()
                )
                if item.choices
                else ()
            )
            out.append(
                Item(
                    slug=item.slug,
                    name_en=item.name_en,
                    name_hi=item.name_hi,
                    roman=form.roman if form else item.name_en.lower(),
                    deva=form.deva if form else item.name_hi,
                    aliases=tuple(item.aliases),
                    sizes=sizes,
                    spice=item.spice_choice,
                    addons=addons,
                    choices=choices,
                )
            )
        return out

    @cached_property
    def spice_levels(self) -> list[Option]:
        m, s = self.menu, self.spoken
        return [
            self._option(k, v.name_en, v.name_hi, s.spice_levels.get(k))
            for k, v in m.spice_levels.items()
        ]

    def script_mismatches(self) -> list[tuple[str, str, str]]:
        """Spoken forms whose Roman and Devanagari text normalise differently."""
        bad: list[tuple[str, str, str]] = []
        norm = self.normaliser

        def check(label: str, roman: str, deva: str) -> None:
            if norm.tokens(roman) != norm.tokens(deva):
                bad.append((label, roman, deva))

        for item in self.items:
            check(f"item {item.slug}", item.roman, item.deva)
            for opt in (*item.sizes, *item.addons, *item.choices):
                check(f"{item.slug} option {opt.key}", opt.roman, opt.deva)
        for opt in self.spice_levels:
            check(f"spice {opt.key}", opt.roman, opt.deva)
        for q in self.templates.quantities:
            check(f"quantity {q.value}", q.roman, q.deva)
        return bad


def _strip_slots(template: str) -> str:
    """Template text without its ``{slot}`` placeholders (for word alignment)."""
    out = []
    for word in template.split():
        if not (word.startswith("{") and word.rstrip(",.?!").endswith("}")):
            out.append(word)
    return " ".join(out)
