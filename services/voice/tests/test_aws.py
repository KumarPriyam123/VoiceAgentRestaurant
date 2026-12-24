"""Recordings in S3 and the work after a call through SQS, against moto's in-memory AWS."""

import asyncio
import json
import secrets
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from orderbol_voice.aws import client
from orderbol_voice.fakes import FakeAgent, FakeCalls
from orderbol_voice.jobs import SqsJobs
from orderbol_voice.main import create_app
from orderbol_voice.recording import Recording
from orderbol_voice.retention import run_retention
from orderbol_voice.settings import Settings
from orderbol_voice.storage import S3Recordings, key

BUCKET = "recordings-test"
SECOND = b"\x01\x00" * 16_000


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        client("s3").create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"}
        )
        yield


async def recorded(root: Path) -> str:
    call_id = str(uuid.uuid4())
    recording = await Recording.open(root, call_id)
    await recording.write("guest", SECOND)
    await recording.write("assistant", SECOND)
    await recording.close()
    return call_id


def keys() -> set[str]:
    return {o["Key"] for o in client("s3").list_objects_v2(Bucket=BUCKET).get("Contents", [])}


async def test_a_finished_recording_moves_to_the_bucket(aws: None, tmp_path: Path) -> None:
    store = S3Recordings(tmp_path, client("s3"), BUCKET)
    call_id = await recorded(tmp_path)

    assert await store.save(call_id)
    assert keys() == {key(call_id, "guest"), key(call_id, "assistant")}
    assert not (tmp_path / call_id).exists()  # nothing of the guest stays on this machine


async def test_a_recording_that_cannot_be_stored_is_not_called_stored(
    aws: None, tmp_path: Path
) -> None:
    store = S3Recordings(tmp_path, client("s3"), "no-such-bucket")
    assert not await store.save(await recorded(tmp_path))


async def test_retention_deletes_the_bucket_copy(aws: None, tmp_path: Path) -> None:
    store = S3Recordings(tmp_path, client("s3"), BUCKET)
    old, kept = await recorded(tmp_path), await recorded(tmp_path)
    await store.save(old)
    await store.save(kept)
    calls = FakeCalls()
    calls.retention_paths = [f"{old}/guest.wav"]

    result = await run_retention(calls, FakeAgent(), store, 30)
    assert result["recordings_deleted"] == 1
    assert keys() == {key(kept, "guest"), key(kept, "assistant")}


def test_the_gateway_reads_a_track_from_the_bucket_in_parts(aws: None, tmp_path: Path) -> None:
    token = secrets.token_hex(24)
    settings = Settings(
        internal_token_voice=secrets.token_hex(24),
        internal_token_gateway=token,
        voice_recordings_dir=str(tmp_path),
        recordings_bucket=BUCKET,
    )
    call_id = str(uuid.uuid4())
    client("s3").put_object(Bucket=BUCKET, Key=key(call_id, "guest"), Body=b"0123456789")
    with TestClient(create_app(settings)) as http:
        http.headers["authorization"] = f"Bearer {token}"
        path = f"/internal/recordings/{call_id}/guest"
        whole = http.get(path)
        assert (whole.status_code, whole.content) == (200, b"0123456789")
        assert whole.headers["cache-control"] == "private, no-store"
        part = http.get(path, headers={"range": "bytes=2-4"})
        assert (part.status_code, part.content) == (206, b"234")
        assert part.headers["content-range"] == "bytes 2-4/10"
        assert http.get(path, headers={"range": "bytes=99-"}).status_code == 416
        assert http.get(f"/internal/recordings/{uuid.uuid4()}/guest").status_code == 404
        http.headers["authorization"] = "Bearer wrong"
        assert http.get(path).status_code == 401


async def test_a_job_that_fails_comes_back_and_one_that_works_does_not(aws: None) -> None:
    sqs = client("sqs")
    url = sqs.create_queue(QueueName="post-call", Attributes={"VisibilityTimeout": "0"})["QueueUrl"]
    done = asyncio.Event()
    seen: list[str] = []

    async def handler(call_id: str) -> None:
        seen.append(call_id)
        if len(seen) == 1:
            raise RuntimeError("the agent is restarting")
        done.set()

    call_id = str(uuid.uuid4())
    jobs: Any = SqsJobs(handler, sqs, url)
    await jobs.put(call_id)
    await asyncio.wait_for(done.wait(), 20)
    await asyncio.sleep(0.5)  # it is deleted after the handler returns
    await jobs.aclose()
    assert seen == [call_id, call_id]
    assert "Messages" not in sqs.receive_message(QueueUrl=url)


async def test_a_job_holds_nothing_but_the_calls_id(aws: None) -> None:
    sqs = client("sqs")
    url = sqs.create_queue(QueueName="post-call")["QueueUrl"]

    async def never(call_id: str) -> None:
        raise AssertionError(call_id)

    jobs = SqsJobs(never, sqs, url)
    await jobs.aclose()  # so that this test reads the queue, not the worker
    await jobs.put("a-call")
    [message] = sqs.receive_message(QueueUrl=url)["Messages"]
    assert json.loads(message["Body"]) == {"call_id": "a-call"}
