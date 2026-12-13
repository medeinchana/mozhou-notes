import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from unittest.mock import Mock

import httpx
import pytest
import requests

from app.enmus.task_status_enums import TaskStatus
from app.services import note, task_recovery
from app.transcriber import aliyun, bcut, groq, online


def _run(tmp_path, engine, provider="bcut", backup=""):
    gen = note.NoteGenerator.__new__(note.NoteGenerator)
    gen.transcriber_type, gen.fallback_type, gen.transcriber = provider, backup, engine
    gen._handle_exception = gen._update_status = Mock()
    return gen._transcribe_audio(str(tmp_path / "lesson.mp4"), tmp_path / "lesson_transcript.json",
                                 TaskStatus.TRANSCRIBING)


@pytest.fixture
def audio(tmp_path, monkeypatch):
    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"full lecture")
    monkeypatch.setattr(online, "audio_files", Mock(side_effect=lambda *a, **kw: nullcontext([(video, 0.0)])))
    monkeypatch.setattr(online, "credentials", lambda _: ("private-key", "https://test.invalid"))
    monkeypatch.setattr(task_recovery.time, "sleep", Mock())
    return video


def _result(text):
    return {"state": 4, "result": json.dumps({"utterances": [
        {"transcript": text, "start_time": 0, "end_time": 1000},
    ]})}


def _bcut():
    engine = bcut.BcutTranscriber()
    engine._upload = Mock()
    engine._create_task = Mock(return_value="original-id")
    engine._query_result = Mock(side_effect=requests.Timeout())
    return engine


def test_bcut_timeout_and_restart_query_original_task(tmp_path, audio):
    engine = _bcut()
    with pytest.raises(ConnectionError):
        _run(tmp_path, engine)
    assert engine._query_result.call_count == 3
    engine._upload.assert_called_once()
    engine._create_task.assert_called_once()
    resumed = _bcut()
    resumed._query_result = lambda: _result(resumed.task_id)
    assert _run(tmp_path, resumed).full_text == "original-id"
    resumed._upload.assert_not_called()
    resumed._create_task.assert_not_called()
    online.audio_files.assert_called_once()
    assert not (tmp_path / "lesson.asr.json").exists()


def test_restart_only_unlocks_interrupted_tasks(tmp_path, monkeypatch):
    from filelock import FileLock
    from app.db import library_dao
    from app.services.task_status import update_status

    monkeypatch.setattr(library_dao, "NOTE_OUTPUT_DIR", tmp_path)
    tasks = [{"id": name} for name in ("paused", "running", "completed")]
    monkeypatch.setattr(library_dao, "list_notes", Mock(return_value=(tasks, len(tasks))))
    monkeypatch.setattr(library_dao, "set_note_status", Mock())
    for task in tasks:
        update_status(task["id"], TaskStatus.TRANSCRIBING, output_dir=tmp_path)
    update_status("completed", TaskStatus.SUCCESS, output_dir=tmp_path)
    with FileLock(tmp_path / "running.asr.lock"):
        task_recovery.recover_transcriptions()
    library_dao.set_note_status.assert_called_once_with("paused", "FAILED")
    state = json.loads((tmp_path / "paused.status.json").read_bytes())
    assert state["status"] == "FAILED" and "重试" in state["message"]


def test_412_keeps_original_job_and_cooldown_after_restart(tmp_path, audio, monkeypatch):
    first = _bcut()
    first._query_result.side_effect = bcut.BcutQueryBlocked("HTTP 412")
    with pytest.raises(bcut.BcutQueryBlocked):
        _run(tmp_path, first)
    resumed = _bcut()
    resumed._query_result = lambda: _result(resumed.task_id)
    with pytest.raises(bcut.BcutQueryBlocked):
        _run(tmp_path, resumed)
    later = bcut.time.time() + 301
    monkeypatch.setattr(bcut.time, "time", lambda: later)
    assert _run(tmp_path, resumed).full_text == "original-id"
    resumed._upload.assert_not_called()


def test_poll_limit_does_not_discard_an_accepted_job(tmp_path, audio):
    engine = _bcut()
    engine._query_result = lambda: {"state": 2}
    with pytest.raises(bcut.BcutTaskFailed):
        _run(tmp_path, engine)
    resumed = _bcut()
    resumed._query_result = lambda: _result(resumed.task_id)
    assert _run(tmp_path, resumed).full_text == "original-id"
    resumed._upload.assert_not_called()


def test_corrupt_paid_progress_does_not_trigger_a_new_upload(tmp_path, audio, monkeypatch):
    progress = online.TranscriptionProgress(tmp_path / "lesson.asr.json", str(audio))
    progress.save("aliyun", job="")
    monkeypatch.setattr(aliyun, "_upload", Mock(side_effect=AssertionError("must not upload")))
    with pytest.raises(RuntimeError, match="进度"):
        _run(tmp_path, aliyun.AliyunTranscriber(), "aliyun")
    aliyun._upload.assert_not_called()


def test_resume_paid_backup_only_while_enabled(tmp_path, audio, monkeypatch):
    client = Mock()
    client.post.return_value = httpx.Response(200, json={"output": {"task_id": "paid-job"}})
    monkeypatch.setattr(online, "client", lambda: nullcontext(client))
    monkeypatch.setattr(aliyun, "_upload", Mock(return_value="oss://signed"))
    monkeypatch.setattr(aliyun, "_read_task", Mock(side_effect=TimeoutError()))
    backup = Mock(return_value=aliyun.AliyunTranscriber())
    monkeypatch.setattr(note, "get_transcriber", backup)
    engine = _bcut()
    engine._query_result.side_effect = bcut.BcutQueryBlocked("HTTP 412")
    for _ in range(2):
        with pytest.raises(TimeoutError):
            _run(tmp_path, engine, backup="aliyun")
    client.post.assert_called_once()
    engine._upload.assert_called_once()
    engine._query_result = lambda: _result("免费")
    assert _run(tmp_path, engine).full_text == "免费"
    assert backup.call_count == 2


def test_different_media_does_not_resume_previous_upload(tmp_path, audio):
    with pytest.raises(ConnectionError):
        _run(tmp_path, _bcut())
    audio.write_bytes(b"a different video")
    engine = _bcut()
    engine._query_result = lambda: _result("new")
    assert _run(tmp_path, engine).full_text == "new"
    engine._upload.assert_called_once()


def test_preparation_can_overlap_but_cloud_session_stays_serial(monkeypatch):
    waiting, prepared, second_upload = threading.Event(), threading.Event(), threading.Event()
    engine = _bcut()

    def encode(path):
        if path == "second":
            prepared.set()
        return nullcontext([(path, 0.0)])

    def upload(path):
        if path == "second":
            second_upload.set()
        engine.active = path

    def query():
        if engine.active == "first":
            waiting.set()
            assert prepared.wait(timeout=3)
            assert not second_upload.is_set()
        return _result(engine.active)

    engine._upload, engine._query_result = upload, query
    monkeypatch.setattr(online, "audio_files", encode)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(engine.transcript, "first")
        assert waiting.wait(timeout=3)
        second = pool.submit(engine.transcript, "second")
        assert first.result(timeout=5).full_text == "first"
        assert second.result(timeout=5).full_text == "second"


def test_aliyun_resume_does_not_create_second_paid_task(tmp_path, audio, monkeypatch):
    client = Mock()
    client.post.return_value = httpx.Response(200, json={"output": {"task_id": "accepted"}})
    monkeypatch.setattr(online, "client", lambda: nullcontext(client))
    monkeypatch.setattr(aliyun, "_upload", Mock(return_value="oss://signed-location"))
    read = Mock(side_effect=[TimeoutError(), [{"sentences": [
        {"text": "整课", "begin_time": 0, "end_time": 4000}]}]])
    monkeypatch.setattr(aliyun, "_read_task", read)
    with pytest.raises(TimeoutError):
        _run(tmp_path, aliyun.AliyunTranscriber(), "aliyun")
    saved = (tmp_path / "lesson.asr.json").read_text(encoding="utf-8")
    assert "private-key" not in saved and "signed-location" not in saved
    assert _run(tmp_path, aliyun.AliyunTranscriber(), "aliyun").full_text == "整课"
    client.post.assert_called_once()
    aliyun._upload.assert_called_once()
    assert [call.args[-1] for call in read.call_args_list] == ["accepted", "accepted"]
    assert not (tmp_path / "lesson.asr.json").exists()


def test_groq_paid_chunk_retry_keeps_original_timeline(tmp_path, audio, monkeypatch):
    second = tmp_path / "part2.mp3"
    second.write_bytes(b"second part")
    monkeypatch.setattr(online, "audio_files", lambda *a, **kw: nullcontext([(audio, 0.0), (second, 2700.036)]))
    requests_sent = []

    def request(req):
        number = 1 if b"full lecture" in req.content else 2
        requests_sent.append(number)
        if len(requests_sent) == 2:
            raise httpx.ReadTimeout("uncertain")
        return httpx.Response(200, json={"language": "zh", "segments": [
            {"text": str(number), "start": 0.2, "end": 1.3}]})

    monkeypatch.setattr(online, "client", lambda: httpx.Client(transport=httpx.MockTransport(request)))
    with pytest.raises(RuntimeError, match="连接中断"):
        _run(tmp_path, groq.GroqTranscriber(), "groq")
    assert requests_sent == [1, 2]
    result = _run(tmp_path, groq.GroqTranscriber(), "groq")
    assert requests_sent == [1, 2, 2]
    assert result.full_text == "1 2"
    assert result.segments[-1].start == pytest.approx(2700.236)
    assert not (tmp_path / "lesson.asr.json").exists()
