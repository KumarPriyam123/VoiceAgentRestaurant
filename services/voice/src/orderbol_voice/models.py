"""Download the pinned Silero VAD model: ``scripts/voice.sh models`` (asks first).

The file is checked against its git blob id and size at the pinned tag, so a
changed or truncated download is refused."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx2

from orderbol_voice.settings import Settings
from orderbol_voice.vad import SILERO_SIZE, SILERO_URL, silero_is_valid, silero_path


def download(models_root: Path) -> Path:
    target = silero_path(models_root)
    if target.is_file() and silero_is_valid(target.read_bytes()):
        return target
    resp = httpx2.get(SILERO_URL, timeout=60.0, follow_redirects=True)
    resp.raise_for_status()
    data = resp.content
    if not silero_is_valid(data):
        raise SystemExit(
            f"refused: {SILERO_URL} returned {len(data)} bytes that do not match the pinned "
            f"model ({SILERO_SIZE} bytes)"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(target)
    return target


def main() -> None:
    settings = Settings()
    path = download(Path(settings.voice_model_dir))
    sys.stdout.write(f"Silero VAD ready: {path}\n")


if __name__ == "__main__":
    main()
