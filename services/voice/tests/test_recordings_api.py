"""Internal call-recording serving endpoint in voice (P10, I7)."""

import secrets
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from orderbol_voice.audio import wav_bytes
from orderbol_voice.main import create_app
from orderbol_voice.settings import Settings


def _client(tmp_path: Path, gateway_token: str | None) -> TestClient:
    settings = Settings(
        internal_token_voice=secrets.token_hex(24),
        internal_token_gateway=gateway_token,
        voice_recordings_dir=str(tmp_path),
    )
    return TestClient(create_app(settings))


def test_recording_endpoint_requires_gateway_token_and_serves_wav(tmp_path: Path) -> None:
    gateway_token = secrets.token_hex(24)
    call_id = str(uuid.uuid4())
    folder = tmp_path / call_id
    folder.mkdir(parents=True)
    payload = wav_bytes(b"\x00\x00" * 160)
    (folder / "guest.wav").write_bytes(payload)

    with _client(tmp_path, gateway_token) as client:
        # Missing or wrong token -> 401
        assert client.get(f"/internal/recordings/{call_id}/guest").status_code == 401
        assert (
            client.get(
                f"/internal/recordings/{call_id}/guest",
                headers={"Authorization": f"Bearer {'x' * 48}"},
            ).status_code
            == 401
        )
        # Valid token serves WAV with private no-store header
        ok = client.get(
            f"/internal/recordings/{call_id}/guest",
            headers={"Authorization": f"Bearer {gateway_token}"},
        )
        assert ok.status_code == 200
        assert ok.headers["content-type"].startswith("audio/wav")
        assert ok.headers["cache-control"] == "private, no-store"
        assert ok.content == payload
        # Invalid track or missing file -> 422 / 404
        assert (
            client.get(
                f"/internal/recordings/{call_id}/other",
                headers={"Authorization": f"Bearer {gateway_token}"},
            ).status_code
            == 422
        )
        assert (
            client.get(
                f"/internal/recordings/{uuid.uuid4()}/guest",
                headers={"Authorization": f"Bearer {gateway_token}"},
            ).status_code
            == 404
        )
        # Non-UUID path segment -> 422 (prevents traversal)
        assert client.get(
            "/internal/recordings/..%2F..%2Fetc/guest",
            headers={"Authorization": f"Bearer {gateway_token}"},
        ).status_code in (404, 422)


def test_recording_endpoint_fails_closed_when_token_unconfigured(tmp_path: Path) -> None:
    call_id = str(uuid.uuid4())
    with _client(tmp_path, None) as client:
        resp = client.get(
            f"/internal/recordings/{call_id}/guest",
            headers={"Authorization": f"Bearer {'g' * 48}"},
        )
    assert resp.status_code == 503


def test_retention_endpoint_requires_n8n_or_gateway_token_and_sweeps(tmp_path: Path) -> None:
    from orderbol_voice.fakes import FakeAgent, FakeCalls

    n8n_token = secrets.token_hex(24)
    old_id = str(uuid.uuid4())
    folder = tmp_path / old_id
    folder.mkdir(parents=True)
    (folder / "guest.wav").write_bytes(wav_bytes(b"\x00\x00" * 80))

    fake_calls = FakeCalls()
    fake_calls.retention_paths = [f"{old_id}/guest.wav"]

    settings = Settings(
        internal_token_voice=secrets.token_hex(24),
        internal_token_n8n=n8n_token,
        voice_recordings_dir=str(tmp_path),
    )
    with TestClient(create_app(settings, calls=fake_calls, agent=FakeAgent())) as client:
        assert client.post("/internal/retention").status_code == 401
        ok = client.post(
            "/internal/retention",
            headers={"Authorization": f"Bearer {n8n_token}"},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json() == {
            "calls_deleted": 1,
            "recordings_deleted": 1,
            "folders_swept": 0,
            "conversations_deleted": 0,
        }
        assert not folder.exists()
