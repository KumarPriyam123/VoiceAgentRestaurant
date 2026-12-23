"""Where finished recordings live (I7): a folder on this machine, or an S3 bucket.

During a call both write to the local folder. With a bucket, the finished files are moved
there when the call ends, and the bucket's lifecycle rule deletes them after
RETENTION_DAYS even if the nightly retention run never comes."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from starlette.concurrency import iterate_in_threadpool
from starlette.responses import FileResponse, Response, StreamingResponse

from orderbol_voice.recording import TRACKS

log = logging.getLogger("orderbol.voice")

WAV = "audio/wav"
PRIVATE = {"Cache-Control": "private, no-store"}
CHUNK = 64 * 1024
CALL_FOLDER = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")  # a call's UUID


class RecordingStore:
    """Recordings in a folder: ``<root>/<call id>/<track>.wav``."""

    def __init__(self, root: Path) -> None:
        self.root = root

    async def save(self, call_id: str) -> bool:
        """Keep a finished recording. False: it could not be kept."""
        return True

    async def serve(self, call_id: str, track: str, byte_range: str | None) -> Response | None:
        """One track as an HTTP response, or None if there is none."""
        path = await asyncio.to_thread(self._file, call_id, track)
        return None if path is None else FileResponse(path, media_type=WAV, headers=PRIVATE)

    async def delete(self, relative: str) -> bool:
        """Delete the call folder that ``relative`` is or lies in."""
        return await asyncio.to_thread(self._remove, relative)

    async def sweep(self, retention_days: int) -> int:
        """Delete call folders not modified for ``retention_days``."""
        return len(await asyncio.to_thread(self._sweep, retention_days * 86_400))

    def _file(self, call_id: str, track: str) -> Path | None:
        root = self.root.resolve()
        path = (root / call_id / f"{track}.wav").resolve()
        return path if path.is_relative_to(root) and path.is_file() else None

    def _remove(self, relative: str) -> bool:
        call_id = folder_name(relative)
        if call_id is None or not self._folder(call_id).is_dir():
            return False
        shutil.rmtree(self._folder(call_id))
        return True

    def _folder(self, call_id: str) -> Path:
        """The call's own folder: never the root itself, nor anything outside it."""
        folder = (self.root / call_id).resolve()
        if folder.parent != self.root.resolve():
            raise ValueError("not a call folder")
        return folder

    def _sweep(self, older_than_s: float) -> list[str]:
        if not self.root.is_dir():
            return []
        cutoff = time.time() - older_than_s
        removed = []
        for child in self.root.iterdir():
            ours = CALL_FOLDER.fullmatch(child.name) and child.is_dir()
            if ours and child.stat().st_mtime < cutoff:
                shutil.rmtree(child)
                removed.append(child.name)
        return removed


class S3Recordings(RecordingStore):
    """Recordings in a private bucket: ``recordings/<call id>/<track>.wav``."""

    def __init__(self, root: Path, s3: Any, bucket: str) -> None:
        super().__init__(root)
        self._s3 = s3
        self._bucket = bucket

    async def save(self, call_id: str) -> bool:
        from orderbol_voice.aws import AWS_ERRORS

        try:
            await asyncio.to_thread(self._move, call_id)
        except AWS_ERRORS:
            log.exception("could not store the recording", extra={"call_id": call_id})
            return False
        return True

    async def serve(self, call_id: str, track: str, byte_range: str | None) -> Response | None:
        from botocore.exceptions import ClientError

        wanted = {"Range": byte_range} if byte_range else {}
        try:
            found = await asyncio.to_thread(
                self._s3.get_object, Bucket=self._bucket, Key=key(call_id, track), **wanted
            )
        except ClientError as err:
            code = err.response.get("Error", {}).get("Code")
            if code == "InvalidRange":
                return Response(status_code=416, headers=PRIVATE)
            if code in ("NoSuchKey", "404"):
                return None
            raise
        headers = {
            **PRIVATE,
            "Accept-Ranges": "bytes",
            "Content-Length": str(found["ContentLength"]),
        }
        if "ContentRange" in found:
            headers["Content-Range"] = found["ContentRange"]
        return StreamingResponse(
            iterate_in_threadpool(found["Body"].iter_chunks(CHUNK)),
            status_code=206 if "ContentRange" in found else 200,
            media_type=WAV,
            headers=headers,
        )

    async def delete(self, relative: str) -> bool:
        call_id = folder_name(relative)
        if call_id is None:
            return False
        await super().delete(relative)  # left behind if moving it failed
        await asyncio.to_thread(self._delete_objects, call_id)
        return True

    def _move(self, call_id: str) -> None:
        folder = self._folder(call_id)
        for track in TRACKS:
            wav = folder / f"{track}.wav"
            if wav.is_file():
                extra = {"ContentType": WAV}
                self._s3.upload_file(str(wav), self._bucket, key(call_id, track), ExtraArgs=extra)
        shutil.rmtree(folder, ignore_errors=True)

    def _delete_objects(self, call_id: str) -> None:
        for track in TRACKS:  # deleting an object that is not there is not an error
            self._s3.delete_object(Bucket=self._bucket, Key=key(call_id, track))


def key(call_id: str, track: str) -> str:
    return f"recordings/{call_id}/{track}.wav"


def folder_name(relative: str) -> str | None:
    """The call folder in a stored recording path; None if it does not start with one.

    Only a call's UUID passes, whatever the platform calls absolute: on Windows "/x" is
    not, and joining its first part to a folder gives the whole drive."""
    name = relative.replace("\\", "/").split("/", 1)[0]
    return name if CALL_FOLDER.fullmatch(name) else None
