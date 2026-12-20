"""The call scripts (``evals/voice/scripts.yaml``) and their checks."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from orderbol_evals.agent.dataset import Conversation, MenuIndex
from orderbol_evals.agent.dataset import Dataset as Conversations
from orderbol_evals.agent.dataset import check as check_conversations
from orderbol_evals.asr.paths import EVALS_DIR

SCRIPTS = EVALS_DIR / "voice" / "scripts.yaml"
EXPECTED_SIZE = 10


class Script(Conversation):
    interrupt: str | None = None  # where the caller cuts in, if they should


class Scripts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    scripts: tuple[Script, ...]


def load(path: Path = SCRIPTS) -> Scripts:
    return Scripts.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def check(scripts: Scripts, menu: MenuIndex, *, size: int | None = EXPECTED_SIZE) -> list[str]:
    """Problems with the scripts against the menu seed (empty when consistent)."""
    conversations = Conversations(version=scripts.version, conversations=scripts.scripts)
    problems = check_conversations(conversations, menu, size=size)
    if not any(s.interrupt for s in scripts.scripts):
        problems.append("no script has an interruption")
    return problems


def sheet(scripts: Scripts, page: str) -> str:
    """What the caller reads, with the address of each call."""
    lines = ["Same person, microphone, room and network for both pipelines.", ""]
    for s in scripts.scripts:
        table = f"table={s.table}&" if s.table is not None else ""
        lines.append(f"{s.id}  A: {page}?{table}script={s.id}")
        lines.append(f"     B: {page}?{table}pipeline=b&script={s.id}")
        lines += [f"     {i}. {text}" for i, text in enumerate(s.turns, 1)]
        if s.interrupt:
            lines.append(f"     Interrupt: {s.interrupt}")
        lines.append("")
    return "\n".join(lines)
