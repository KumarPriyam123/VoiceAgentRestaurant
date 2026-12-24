"""Interactive recording helper behind ``scripts/record.sh``.

Shows each prompt in Roman and Devanagari, records 16 kHz mono 16-bit WAV,
offers keep / re-record / play / skip / quit, warns about silent, clipped or
too-short takes, and writes the manifest after every kept clip (so quitting
loses nothing). The first session of a speaker starts with the consent step.

Audio capture is behind the ``Recorder`` protocol; the sounddevice
implementation is only imported when a real microphone is used.
"""

from __future__ import annotations

import datetime as dt
import queue
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from orderbol_evals.asr.audio import SAMPLE_RATE, levels, sha256_bytes, wav_bytes, write_atomic
from orderbol_evals.asr.manifest import (
    TRAINING_SPEAKER,
    Row,
    audio_path,
    read_manifest,
    upsert,
    utt_id,
    validate_speaker,
    write_manifest,
)
from orderbol_evals.asr.prompts import Prompt
from orderbol_evals.asr.speakers import (
    CONSENT_USES,
    ConsentText,
    add_test_speaker,
    consent_version,
    has_consent,
    is_retired,
    record_consent,
)

MAX_SECONDS = 30.0
BLOCK_MS = 50


TRAINING_USES = (
    "train a speech-recognition model (OrderBol P08)",
    "upload to a private Kaggle dataset for the training",
    "the trained model may be published, the recordings may not",
)


class _QuitError(Exception):
    """The speaker chose q during a take."""


class Recorder(Protocol):
    def record(self, wait_for_stop: Callable[[], object]) -> bytes:
        """Record until ``wait_for_stop`` returns; mono 16-bit PCM at 16 kHz."""
        ...

    def play(self, pcm: bytes) -> None: ...


class SoundDeviceRecorder:
    """Microphone capture with sounddevice (PortAudio). Not unit-tested: needs hardware."""

    def __init__(self, device: int | str | None = None) -> None:
        import sounddevice as sd

        self._sd: Any = sd
        self.device = device
        self.overflowed = False

    def _open(self, rate: int, chunks: queue.Queue[bytes]) -> Any:
        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            try:
                chunks.put_nowait(bytes(indata))
            except queue.Full:  # bounded: never queue more than MAX_SECONDS
                self.overflowed = True

        return self._sd.RawInputStream(
            samplerate=rate,
            channels=1,
            dtype="int16",
            blocksize=rate * BLOCK_MS // 1000,
            device=self.device,
            callback=callback,
        )

    def record(self, wait_for_stop: Callable[[], object]) -> bytes:
        max_blocks = int(MAX_SECONDS * 1000 / BLOCK_MS) + 2
        chunks: queue.Queue[bytes] = queue.Queue(maxsize=max_blocks)
        self.overflowed = False
        rate = SAMPLE_RATE
        try:
            stream = self._open(rate, chunks)
        except self._sd.PortAudioError:
            # Some devices cannot open at 16 kHz; record natively and resample.
            info = self._sd.query_devices(self.device, "input")
            rate = int(info["default_samplerate"])
            stream = self._open(rate, chunks)
        with stream:
            wait_for_stop()
        pcm = b"".join(chunks.get_nowait() for _ in range(chunks.qsize()))
        pcm = pcm[: int(MAX_SECONDS * rate) * 2]
        if rate != SAMPLE_RATE:
            from orderbol_evals.asr.resample import resample_pcm16

            pcm = resample_pcm16(pcm, rate, SAMPLE_RATE)
        return pcm

    def play(self, pcm: bytes) -> None:
        import numpy as np

        self._sd.play(np.frombuffer(pcm, dtype="<i2"), SAMPLE_RATE, device=None)
        self._sd.wait()


@dataclass
class Console:
    ask: Callable[[str], str] = input
    say: Callable[[str], None] = print


def choose_prompts(
    prompts: Sequence[Prompt], rows: Sequence[Row], speaker: str, count: int
) -> list[Prompt]:
    """Prompts this speaker has not recorded, least-recorded first, in prompt order."""
    done = {r.prompt_id for r in rows if r.source == "real" and r.speaker_id == speaker}
    recorded = Counter(r.prompt_id for r in rows if r.source == "real")
    todo = [p for p in prompts if p.prompt_id not in done]
    order = {p.prompt_id: i for i, p in enumerate(prompts)}
    todo.sort(key=lambda p: (recorded[p.prompt_id], order[p.prompt_id]))
    return todo[:count]


def obtain_consent(
    console: Console,
    data_dir: Path,
    speaker: str,
    consent: ConsentText,
    now: Callable[[], dt.datetime],
    uses: tuple[str, ...] = CONSENT_USES,
) -> bool:
    console.say(consent.text)
    console.say("")
    if console.ask("Is the speaker 18 or older? (yes/no): ").strip().lower() not in ("y", "yes"):
        console.say("Recording needs a speaker aged 18 or older. Nothing was saved.")
        return False
    name = console.ask(
        "Speaker: type your full name to sign (kept only on this computer): "
    ).strip()
    if not name:
        console.say("No name given. Nothing was saved.")
        return False
    if console.ask("Speaker: type I AGREE to consent: ").strip() != "I AGREE":
        console.say("Consent not given. Nothing was saved.")
        return False
    path = record_consent(data_dir, speaker, consent, name, now(), uses)
    console.say(f"Consent recorded ({path.name}, consent version {consent.version}).")
    return True


@dataclass
class Session:
    speaker: str
    data_dir: Path
    manifest_path: Path
    test_speakers_path: Path | None  # None: a speaker who records for training (P08)
    prompts: list[Prompt]
    consent: ConsentText
    recorder: Recorder
    console: Console
    now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)
    uses: tuple[str, ...] = CONSENT_USES
    delete_command: str = "scripts/asr.sh delete"

    def run(self, count: int) -> int:
        """Record up to ``count`` prompts; returns how many clips were kept."""
        if self.test_speakers_path is not None:
            validate_speaker("real", self.speaker)
        elif not TRAINING_SPEAKER.match(self.speaker):
            raise ValueError(f"bad training speaker id {self.speaker!r} (expected T01, …)")
        say, ask = self.console.say, self.console.ask
        if is_retired(self.data_dir, self.speaker):
            say(f"{self.speaker} withdrew consent earlier; use a new id.")
            return 0
        if not has_consent(self.data_dir, self.speaker, self.consent.version):
            agreed = consent_version(self.data_dir, self.speaker)
            if agreed is not None:
                say(
                    f"{self.speaker} agreed to consent version {agreed}; the notice changed "
                    f"(version {self.consent.version}). Please read it again."
                )
            if not obtain_consent(
                self.console, self.data_dir, self.speaker, self.consent, self.now, self.uses
            ):
                if agreed is not None:
                    say(
                        f"Earlier recordings of {self.speaker} stay out of scoring. "
                        f"To delete them: {self.delete_command} --speaker {self.speaker}"
                    )
                return 0
        rows = read_manifest(self.manifest_path)
        todo = choose_prompts(self.prompts, rows, self.speaker, count)
        if not todo:
            say(f"{self.speaker} has recorded every prompt.")
            return 0
        kept = 0
        for n, prompt in enumerate(todo, 1):
            say("")
            say(f"{self.speaker} · {n}/{len(todo)} · {prompt.prompt_id}")
            say(f"  Roman : {prompt.text_roman}")
            say(f"  हिंदी  : {prompt.text_deva}")
            choice = ask("Enter = record, s = skip, q = quit: ").strip().lower()
            if choice == "q":
                break
            if choice == "s":
                continue
            try:
                pcm = self._take(prompt)
            except _QuitError:
                break
            if pcm is not None:
                rows = self._keep(rows, prompt, pcm)
                kept += 1
        say(f"Kept {kept} clip(s) for {self.speaker}.")
        return kept

    def _take(self, prompt: Prompt) -> bytes | None:
        say, ask = self.console.say, self.console.ask
        while True:
            pcm = self.recorder.record(lambda: ask("Recording... speak, then press Enter to stop"))
            duration_ms = len(pcm) * 1000 // (2 * SAMPLE_RATE)
            lv = levels(pcm)
            say(
                f"{duration_ms / 1000:.1f} s, peak {lv.peak_dbfs:.0f} dBFS, "
                f"level {lv.rms_dbfs:.0f} dBFS"
            )
            for problem in lv.problems(duration_ms):
                say(f"  warning: {problem}")
            while True:
                choice = (
                    ask("Enter = keep, r = re-record, p = play, s = skip, q = quit: ")
                    .strip()
                    .lower()
                )
                if choice == "p":
                    self.recorder.play(pcm)
                    continue
                break
            if choice == "r":
                continue
            if choice == "s":
                return None
            if choice == "q":
                raise _QuitError
            return pcm

    def _keep(self, rows: list[Row], prompt: Prompt, pcm: bytes) -> list[Row]:
        data = wav_bytes(pcm)
        rel = audio_path("real", self.speaker, prompt.prompt_id)
        write_atomic(self.data_dir / rel, data)
        row = Row(
            utt_id=utt_id(self.speaker, prompt.prompt_id),
            source="real",
            speaker_id=self.speaker,
            prompt_id=prompt.prompt_id,
            path=rel,
            duration_ms=len(pcm) * 1000 // (2 * SAMPLE_RATE),
            sha256=sha256_bytes(data),
            ref_roman=prompt.text_roman,
            ref_deva=prompt.text_deva,
            dish_ids=prompt.dish_ids,
        )
        rows = upsert(rows, row)
        write_manifest(self.manifest_path, rows)
        if self.test_speakers_path is not None:
            add_test_speaker(self.test_speakers_path, self.speaker)
        return rows
