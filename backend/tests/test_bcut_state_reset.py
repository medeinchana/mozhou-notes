"""墨舟笔记必剪分片上传上下文隔离单测 + `events` 并发多集临时文件清理防误删测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.models.transcriber_model import TranscriptResult
from app.transcriber import bcut as bcut_mod
from app.transcriber.bcut import BcutTranscriber
import events
from events.handlers import cleanup_temp_files, is_matching_media_artifact


class _MockBcutResponse:
    def __init__(self, json_body: dict | None = None, etag: str = "") -> None:
        self._json_body = json_body or {}
        self.headers = {"Etag": etag}
        self.url = ""

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._json_body


class _MockBcutSession:
    """模拟必剪三阶段上传协议：申请上传票据 -> PUT 二进制分片 -> 提交 ETag 合并。"""

    def __init__(self, per_size: int, slice_count: int) -> None:
        self.per_size = per_size
        self.slice_count = slice_count
        self.committed: list[dict] = []

    def post(
        self,
        url: str,
        data: str | None = None,
        headers: dict | None = None,
        timeout: float | None = None,
    ) -> _MockBcutResponse:
        _ = headers
        assert timeout and timeout > 0
        assert data is not None
        if url == bcut_mod.API_REQ_UPLOAD:
            req = json.loads(data)
            return _MockBcutResponse(
                {
                    "code": 0,
                    "data": {
                        "in_boss_key": "boss-key",
                        "resource_id": "res-id",
                        "upload_id": "up",
                        "upload_urls": [f"https://up.example.invalid/{idx}" for idx in range(self.slice_count)],
                        "per_size": self.per_size,
                        "size": req["size"],
                    },
                }
            )
        if url == bcut_mod.API_COMMIT_UPLOAD:
            self.committed.append(json.loads(data))
            return _MockBcutResponse({"code": 0, "data": {"download_url": "https://dl.example.invalid/audio"}})
        raise AssertionError(f"未预期的 POST 地址: {url}")

    def put(
        self,
        url: str,
        data: bytes | None = None,
        headers: dict | None = None,
        timeout: tuple[float, float] | float | None = None,
    ) -> _MockBcutResponse:
        _ = (data, headers)
        assert timeout
        return _MockBcutResponse(etag=f"etag-{url.rsplit('/', 1)[-1]}")


def _perform_upload(
    engine: BcutTranscriber,
    folder: Path,
    filename: str,
    payload: bytes,
    slices: int,
) -> list[dict]:
    target = folder / filename
    target.write_bytes(payload)
    mock_session = _MockBcutSession(per_size=5, slice_count=slices)
    engine.session = mock_session  # type: ignore[assignment]
    engine._upload(str(target))
    return mock_session.committed


def test_reused_bcut_instance_never_leaks_previous_upload_etags(tmp_path: Path) -> None:
    engine = BcutTranscriber()

    first_commits = _perform_upload(engine, tmp_path, "ep1.mp3", b"abc", slices=1)
    assert first_commits[0]["Etags"].split(",") == ["etag-0"]

    second_commits = _perform_upload(engine, tmp_path, "ep2.mp3", b"abcdefgh", slices=2)
    assert second_commits[0]["Etags"].split(",") == ["etag-0", "etag-1"]


def test_single_slice_upload_commits_expected_ticket_metadata(tmp_path: Path) -> None:
    engine = BcutTranscriber()
    committed = _perform_upload(engine, tmp_path, "single.mp3", b"xyz", slices=1)
    assert committed[0]["Etags"] == "etag-0"
    assert committed[0]["UploadId"] == "up"


def test_transient_slice_timeout_retries_only_affected_slice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    track = tmp_path / "lecture.mp3"
    track.write_bytes(b"123456789012")

    engine = BcutTranscriber()
    mock_session = _MockBcutSession(per_size=5, slice_count=3)
    engine.session = mock_session  # type: ignore[assignment]

    sent_chunks: list[bytes] = []
    orig_put = mock_session.put

    def _flaky_put(url: str, data: bytes | None = None, **kwargs: object) -> _MockBcutResponse:
        assert data is not None
        sent_chunks.append(data)
        if len(sent_chunks) == 2:
            raise bcut_mod.requests.Timeout("slice read timeout")
        return orig_put(url, data=data, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(mock_session, "put", _flaky_put)
    monkeypatch.setattr(bcut_mod.time, "sleep", lambda _s: None)

    engine._upload(str(track))
    assert sent_chunks == [b"12345", b"67890", b"67890", b"12"]
    assert mock_session.committed[0]["Etags"] == "etag-0,etag-1,etag-2"


def test_events_cleanup_never_deletes_concurrent_multi_digit_episodes(tmp_path: Path) -> None:
    """回归验证：清理 `BV1xx_p1` 时仅删除同主干与 `__part` 临时切片，绝不误删 `BV1xx_p10`..`BV1xx_p19`。"""
    p1_mp3 = tmp_path / "BV1xx_p1.mp3"
    p1_m4a = tmp_path / "BV1xx_p1.m4a"
    p1_slice = tmp_path / "BV1xx_p1__part00.mp3"
    for target in (p1_mp3, p1_m4a, p1_slice):
        target.write_bytes(b"temp-p1")

    protected_episodes = [tmp_path / f"BV1xx_p{ep}.mp3" for ep in range(10, 20)]
    protected_section = tmp_path / "BV1xx_p1_sec_0_60.mp3"
    protected_meta = tmp_path / "BV1xx_p1.request.json"
    protected_subdir = tmp_path / "BV1xx_p1"
    protected_subdir.mkdir()
    for keep in (*protected_episodes, protected_section, protected_meta):
        keep.write_bytes(b"active-task")

    assert is_matching_media_artifact("BV1xx_p1.mp3", "BV1xx_p1") is True
    assert is_matching_media_artifact("BV1xx_p1__part00.mp3", "BV1xx_p1") is True
    assert is_matching_media_artifact("BV1xx_p10.mp3", "BV1xx_p1") is False

    removed = cleanup_temp_files({"file_path": str(p1_mp3)})
    assert len(removed) == 3
    assert not p1_mp3.exists()
    assert not p1_m4a.exists()
    assert not p1_slice.exists()

    for keep in (*protected_episodes, protected_section, protected_meta):
        assert keep.exists(), f"并发分集或元数据被误删: {keep.name}"
    assert protected_subdir.is_dir()


def test_register_handler_is_idempotent_and_wires_bcut_on_finish(tmp_path: Path) -> None:
    assert events.register_handler() is True
    receiver_count = len(events.transcription_finished.receivers)
    assert events.register_handler() is True
    assert len(events.transcription_finished.receivers) == receiver_count

    finished_ep = tmp_path / "BV9abc_p1.mp3"
    sibling_ep = tmp_path / "BV9abc_p10.mp3"
    finished_ep.write_bytes(b"done")
    sibling_ep.write_bytes(b"still-running")

    BcutTranscriber().on_finish(str(finished_ep), TranscriptResult("zh", "ok", []))
    assert not finished_ep.exists()
    assert sibling_ep.exists()
