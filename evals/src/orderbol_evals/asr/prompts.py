"""Generate the scripted order prompts from the seed menu and templates.

Deterministic: the same seed menu, ``templates.yaml`` and seed always produce the
same ``prompts.csv``. Templates are used round-robin; for each dish slot the
generator picks among the least-used eligible dishes, so the whole menu is
covered evenly and early prompts already span it.
"""

from __future__ import annotations

import csv
import io
import random
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from orderbol_evals.asr.vocab import Item, Option, Quantity, Template, Vocabulary

PROMPT_FIELDS = ("prompt_id", "template_id", "text_roman", "text_deva", "dish_ids")
_SLOT = re.compile(r"\{([a-z0-9]+)\}")


@dataclass(frozen=True)
class Prompt:
    prompt_id: str
    template_id: str
    text_roman: str
    text_deva: str
    dish_ids: tuple[str, ...]  # seed slugs, the menu's stable ids


def _needs(template: Template) -> set[str]:
    return set(_SLOT.findall(template.roman))


def _eligible(item: Item, slots: set[str]) -> bool:
    if "spice" in slots and not item.spice:
        return False
    if "size" in slots and not item.sizes:
        return False
    if "addon" in slots and not item.addons:
        return False
    return not ("choice" in slots and not item.choices)


class PromptGenerator:
    def __init__(self, vocab: Vocabulary) -> None:
        self.vocab = vocab
        self.cfg = vocab.templates
        # A seeded, reproducible sample: not used for anything secret.
        self.rng = random.Random(self.cfg.seed)  # noqa: S311
        self.used: Counter[str] = Counter()

    def _pick_items(self, n: int, first_needs: set[str]) -> list[Item]:
        chosen: list[Item] = []
        for slot_index in range(n):
            pool = [
                i
                for i in self.vocab.items
                if i not in chosen and (slot_index > 0 or _eligible(i, first_needs))
            ]
            if not pool:
                raise ValueError(f"no menu item fits slots {sorted(first_needs)}")
            least = min(self.used[i.slug] for i in pool)
            item = self.rng.choice([i for i in pool if self.used[i.slug] == least])
            self.used[item.slug] += 1
            chosen.append(item)
        return chosen

    def _qty(self) -> Quantity:
        return self.rng.choice(self.cfg.quantities)

    def _option(self, options: tuple[Option, ...] | list[Option]) -> Option:
        return self.rng.choice(list(options))

    def make(self, index: int) -> Prompt:
        template = self.cfg.templates[index % len(self.cfg.templates)]
        slots = _needs(template)
        if slots != set(_SLOT.findall(template.deva)):
            raise ValueError(f"template {template.id}: Roman and Devanagari slots differ")
        n_items = sum(1 for s in ("item", "item2", "item3") if s in slots)
        items = self._pick_items(
            n_items, {s for s in slots if s in {"spice", "size", "addon", "choice"}}
        )
        roman: dict[str, str] = {}
        deva: dict[str, str] = {}
        for slot, item in zip(("item", "item2", "item3"), items, strict=False):
            roman[slot], deva[slot] = item.roman, item.deva
        for slot in ("qty", "qty2"):
            if slot in slots:
                q = self._qty()
                roman[slot], deva[slot] = q.roman, q.deva
        first = items[0] if items else None
        if "spice" in slots:
            opt = self._option(self.vocab.spice_levels)
            roman["spice"], deva["spice"] = opt.roman, opt.deva
        if first is not None:
            for slot, options in (
                ("size", first.sizes),
                ("addon", first.addons),
                ("choice", first.choices),
            ):
                if slot in slots:
                    opt = self._option(options)
                    roman[slot], deva[slot] = opt.roman, opt.deva
        if "table" in slots:
            table = str(self.rng.randint(1, self.cfg.tables))
            roman["table"] = deva["table"] = table
        return Prompt(
            prompt_id=f"p{index + 1:03d}",
            template_id=template.id,
            text_roman=template.roman.format(**roman),
            text_deva=template.deva.format(**deva),
            dish_ids=tuple(i.slug for i in items),
        )

    def generate(self) -> list[Prompt]:
        return [self.make(i) for i in range(self.cfg.count)]


def generate_prompts(vocab: Vocabulary) -> list[Prompt]:
    return PromptGenerator(vocab).generate()


def prompts_csv(prompts: list[Prompt]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(PROMPT_FIELDS)
    for p in prompts:
        writer.writerow(
            (p.prompt_id, p.template_id, p.text_roman, p.text_deva, ";".join(p.dish_ids))
        )
    return buf.getvalue()


def write_prompts(prompts: list[Prompt], path: Path) -> None:
    path.write_bytes(prompts_csv(prompts).encode("utf-8"))


def read_prompts(path: Path) -> list[Prompt]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [
        Prompt(
            prompt_id=r["prompt_id"],
            template_id=r["template_id"],
            text_roman=r["text_roman"],
            text_deva=r["text_deva"],
            dish_ids=tuple(d for d in r["dish_ids"].split(";") if d),
        )
        for r in rows
    ]
