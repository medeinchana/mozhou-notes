import json
from contextlib import nullcontext
from unittest.mock import Mock

import httpx
import pytest

from app.enmus.task_status_enums import TaskStatus
from app.routers import config as routes
from app.services import note
from app.services.provider import ProviderService
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.transcriber import funasr_transcriber


def test_defaults_migration_and_explicit_backup(tmp_path, monkeypatch):
    monkeypatch.delenv("TRANSCRIBER_TYPE", raising=False)
    path = tmp_path / "transcriber.json"
    mgr = TranscriberConfigManager(str(path))
    assert mgr.get_transcriber_type() == "bcut"
    assert mgr.get_config()["fallback_type"] == "funasr"
    path.write_text(json.dumps({"transcriber_type": "kuaishou", "hotwords": "Python"}))
    assert mgr.get_config()["fallback_type"] == "funasr"
    assert mgr.get_transcriber_type() == "bcut"
    assert json.loads(path.read_text())["transcriber_type"] == "bcut"
    assert mgr.get_hotwords() == "Python"
    mgr.update_config("bcut", fallback_type="groq")
    assert mgr.update_config("bcut", hotwords="PCB")["fallback_type"] == "groq"
    assert mgr.update_config("funasr")["fallback_type"] == ""
    assert mgr.update_config("bcut")["fallback_type"] == "funasr"
    mgr.update_config("bcut", fallback_type="")
    assert mgr.update_config("bcut", hotwords="FPGA")["fallback_type"] == ""
    path.write_text(json.dumps({"transcriber_type": "bcut", "fallback_type": "", "whisper_model_size": "old"}))
    assert mgr.get_config()["fallback_type"] == ""
    assert json.loads(path.read_text())["fallback_type"] == ""
    for invalid in ("kuaishou", "bcut", "other"):
        with pytest.raises(ValueError):
            mgr.update_config("bcut", fallback_type=invalid)


def test_config_exposes_only_credential_status_and_skips_gpu(tmp_path, monkeypatch):
    mgr = TranscriberConfigManager(str(tmp_path / "transcriber.json"))
    mgr.update_config("bcut")
    monkeypatch.setattr(routes, "transcriber_config_manager", mgr)
    monkeypatch.setattr(routes, "get_cuda_info", Mock(side_effect=AssertionError))
    monkeypatch.setattr(routes, "is_funasr_downloaded", lambda: True)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-secret")
    monkeypatch.setattr(ProviderService, "get_provider_by_id", lambda _: None)
    resp = routes.get_transcriber_config()
    assert b"test-secret" not in resp.body
    data = json.loads(resp.body)["data"]
    assert data["fallback_type"] == "funasr" and data["funasr_ready"]
    assert data["credential_errors"]["aliyun"] == ""
    assert "API Key" in data["credential_errors"]["groq"]
    for engine, fallback in [("invalid", ""), ("bcut", "groq"), ("groq", ""), ("funasr", "funasr")]:
        resp = routes.update_transcriber_config(routes.TranscriberConfigRequest(
            transcriber_type=engine, fallback_type=fallback))
        assert json.loads(resp.body)["code"] != 0
        assert mgr.get_config()["fallback_type"] == "funasr"
    resp = routes.update_transcriber_config(routes.TranscriberConfigRequest(
        transcriber_type="bcut", fallback_type="aliyun"))
    assert json.loads(resp.body)["data"]["fallback_type"] == "aliyun"
    for backup in ("", "funasr"):
        resp = routes.update_transcriber_config(routes.TranscriberConfigRequest(
            transcriber_type="bcut", fallback_type=backup))
        assert json.loads(resp.body)["data"]["fallback_type"] == backup
        assert mgr.get_config()["fallback_type"] == backup


@pytest.mark.parametrize("failure, attempts", [
    (note.BcutQueryBlocked("HTTP 412"), 1),
    (note.BcutTaskFailed("任务失败"), 1),
    (ConnectionError(), 3),
    (TimeoutError(), 3),
])
def test_bcut_uses_local_backup_with_task_hotwords(tmp_path, monkeypatch, failure, attempts):
    monkeypatch.setattr("app.services.task_recovery.time.sleep", Mock())
    monkeypatch.setattr(funasr_transcriber, "is_funasr_downloaded", lambda: True)
    gen = note.NoteGenerator.__new__(note.NoteGenerator)
    gen.transcriber_type, gen.fallback_type, gen.hotwords = "bcut", "funasr", "FPGA"
    gen._update_status, gen.transcriber = Mock(), Mock()
    gen.transcriber.transcript.side_effect = failure
    local = Mock()
    local.transcript.return_value = note.TranscriptResult("zh", "本地结果", [])
    monkeypatch.setattr(note, "get_transcriber", Mock(return_value=local))
    audio = tmp_path / "complete.mp4"
    audio.write_bytes(b"video")
    cache = tmp_path / "lecture_transcript.json"
    progress = note.TranscriptionProgress(tmp_path / "lecture.asr.json", str(audio))
    progress.save("bcut", job="pending")
    for _ in range(2):
        result = gen._transcribe_audio(str(audio), cache, TaskStatus.TRANSCRIBING)
        assert result.full_text == "本地结果"
    assert not progress.path.exists()
    assert gen.transcriber.transcript.call_count == attempts
    note.get_transcriber.assert_called_once_with("funasr", hotwords="FPGA")
    local.transcript.assert_called_once_with(file_path=str(audio))
    assert any("本地 FunASR" in call.kwargs.get("message", "") for call in gen._update_status.call_args_list)


def test_unavailable_local_backup_does_not_block_bcut_or_upload_again(tmp_path, monkeypatch):
    monkeypatch.setattr(funasr_transcriber, "is_funasr_downloaded", lambda: False)
    monkeypatch.setattr(note, "get_transcriber", Mock(side_effect=AssertionError))
    gen = note.NoteGenerator.__new__(note.NoteGenerator)
    gen.transcriber_type, gen.fallback_type = "bcut", "funasr"
    gen._update_status, gen._handle_exception, gen.transcriber = Mock(), Mock(), Mock()
    gen.transcriber.transcript.return_value = note.TranscriptResult("zh", "必剪成功", [])
    assert gen._transcribe_audio("a.mp4", tmp_path / "ok.json", TaskStatus.TRANSCRIBING).full_text == "必剪成功"
    gen.transcriber.transcript.side_effect = note.BcutTaskFailed("任务失败")
    with pytest.raises(RuntimeError, match="FunASR.*下载"):
        gen._transcribe_audio("a.mp4", tmp_path / "missing.json", TaskStatus.TRANSCRIBING)
    gen.fallback_type = ""
    with pytest.raises(note.BcutTaskFailed):
        gen._transcribe_audio("a.mp4", tmp_path / "off.json", TaskStatus.TRANSCRIBING)
    note.get_transcriber.assert_not_called()


def test_paid_timeout_is_not_resubmitted(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.task_recovery.time.sleep", Mock())
    generator = note.NoteGenerator.__new__(note.NoteGenerator)
    generator._update_status = generator._handle_exception = Mock()
    generator.transcriber_type = "aliyun"
    generator.transcriber = Mock()
    generator.transcriber.transcript.side_effect = TimeoutError("timeout")
    cache = tmp_path / "lesson_transcript.json"
    with pytest.raises(TimeoutError):
        generator._transcribe_audio("lesson.mp4", cache, TaskStatus.TRANSCRIBING)
    generator.transcriber.transcript.assert_called_once()
    assert not cache.exists()


def test_bad_settings_never_switch_local_files_to_online(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"transcriber_type": "funa', encoding="utf-8")
    mgr = TranscriberConfigManager(str(path))
    assert mgr.get_transcriber_type() == "funasr"
    assert mgr.get_config()["fallback_type"] == ""


@pytest.mark.parametrize("backup", ["aliyun", "funasr"])
def test_no_automatic_backup_for_silent_or_invalid_media(tmp_path, monkeypatch, backup):
    calls = Mock(side_effect=AssertionError("must not upload"))
    monkeypatch.setattr(note, "get_transcriber", calls)
    gen = note.NoteGenerator()
    gen.transcriber_type = "bcut"
    gen.fallback_type = backup
    gen._update_status = gen._handle_exception = Mock()
    gen.transcriber = Mock()
    for exc in (note.NoSpeechError("silent"), FileNotFoundError("missing")):
        gen.transcriber.transcript.side_effect = exc
        with pytest.raises(type(exc)):
            gen._transcribe_audio("not-available.mp4", tmp_path / "tr.json", TaskStatus.TRANSCRIBING)
    calls.assert_not_called()


def test_local_backup_hotwords_are_part_of_material_cache_key():
    from app.services.material_cache import _source_key

    gen = Mock(transcriber_type="bcut", fallback_type="funasr", hotwords="PCB")
    args = (gen, None, "https://example.test/video", "bilibili", "medium", None)
    key = _source_key(*args)
    gen.hotwords = "FPGA"
    assert _source_key(*args) != key
    gen.fallback_type = ""
    key = _source_key(*args)
    gen.hotwords = "PCB"
    assert _source_key(*args) == key


def test_online_credentials_respect_disabled_providers_and_official_hosts(monkeypatch):
    from app.transcriber import online

    provider = {"enabled": 0, "api_key": "secret", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1"}
    monkeypatch.setattr(ProviderService, "get_provider_by_id", lambda _: provider)
    assert "启用" in online.credential_error("aliyun")
    provider["enabled"] = 1
    assert online.credentials("aliyun") == ("secret", "https://dashscope.aliyuncs.com/api/v1")
    provider["base_url"] = "https://test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    assert online.credentials("aliyun")[1] == "https://test.cn-beijing.maas.aliyuncs.com/api/v1"
    provider["base_url"] = "https://dashscope.aliyuncs.com.example.invalid"
    assert online.credential_error("aliyun")
    assert online.credential_error("groq")


def test_failed_aliyun_subtask_never_fetches_a_result():
    from app.transcriber import aliyun

    response = httpx.Response(200, json={"output": {"task_status": "SUCCEEDED", "results": [{
        "subtask_status": "FAILED", "transcription_url": "https://example.invalid/result?Signature=private"
    }]}})
    client = Mock()
    client.get.return_value = response
    with pytest.raises(RuntimeError, match="未能完成") as error:
        aliyun._read_task(client, "https://dashscope.aliyuncs.com/api/v1", {}, "task-1")
    assert "private" not in str(error.value)
    client.get.assert_called_once()


def test_cli_status_reports_cloud_without_cpu_flags():
    from app.cli.commands import _format_human

    line = _format_human("status", {"health": {"transcriber_summary": {
        "type": "bcut", "fallback_type": "aliyun",
    }}})
    assert "必剪" in line and "阿里云" in line and "CUDA" not in line
    line = _format_human("status", {"health": {"transcriber_summary": {
        "type": "bcut", "fallback_type": "funasr", "funasr_ready": False,
    }}})
    assert "必剪" in line and "本地 FunASR" in line and "模型未就绪" in line


def test_groq_cannot_silently_drop_a_partial_result(online_audio, monkeypatch):
    from app.transcriber import groq, online

    def missing_timestamps(req):
        return httpx.Response(200, json={"text": "没有时间戳的段落", "segments": []})

    monkeypatch.setattr(online, "client", lambda: httpx.Client(transport=httpx.MockTransport(missing_timestamps)))
    with pytest.raises(RuntimeError, match="分段字幕"):
        groq.GroqTranscriber().transcript(str(online_audio))


@pytest.fixture
def online_audio(tmp_path, monkeypatch):
    from app.transcriber import online

    audio = tmp_path / "private-file-name.mp3"
    audio.write_bytes(b"complete-track")
    monkeypatch.setattr(ProviderService, "get_provider_by_id", lambda _: None)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dummy-key")
    monkeypatch.setenv("GROQ_API_KEY", "dummy-key")
    monkeypatch.setattr(online, "audio_files", lambda *a, **kw: nullcontext([(audio, 0.0)]))
    return audio


def test_aliyun_upload_poll_and_subtitles(online_audio, monkeypatch):
    from app.transcriber import aliyun, online

    steps = []

    def request(req):
        steps.append(req.url.path)
        if req.url.host == "dashscope.aliyuncs.com":
            assert req.headers["Authorization"] == "Bearer dummy-key"
        else:
            assert "Authorization" not in req.headers
        if req.url.path.endswith("/uploads"):
            assert req.url.params["model"] == "paraformer-v2"
            assert req.url.params["action"] == "getPolicy"
            return httpx.Response(200, json={"data": {
                "upload_host": "https://test.oss-cn-beijing.aliyuncs.com",
                "upload_dir": "folder", "oss_access_key_id": "access", "signature": "signature",
                "policy": "policy", "x_oss_object_acl": "private", "x_oss_forbid_overwrite": "true",
            }})
        if req.url.path == "/":
            assert b"complete-track" in req.content and b"private-file-name" not in req.content
            assert b"folder/audio.mp3" in req.content
            return httpx.Response(200)
        if req.url.path.endswith("/transcription"):
            assert req.headers["X-DashScope-Async"] == "enable"
            assert req.headers["X-DashScope-OssResourceResolve"] == "enable"
            assert json.loads(req.content)["input"]["file_urls"] == ["oss://folder/audio.mp3"]
            return httpx.Response(200, json={"output": {"task_id": "task-1"}})
        if req.url.path.endswith("/tasks/task-1"):
            assert req.method == "GET"
            if len(steps) == 4:
                return httpx.Response(200, json={"output": {"task_status": "RUNNING"}})
            return httpx.Response(200, json={"output": {"task_status": "SUCCEEDED", "results": [{
                "subtask_status": "SUCCEEDED",
                "transcription_url": "https://test.oss-cn-beijing.aliyuncs.com/result?Signature=private",
            }]}})
        assert req.url.path == "/result"
        return httpx.Response(200, json={"transcripts": [{"sentences": [
            {"begin_time": 200, "end_time": 2200, "text": "开头"},
            {"begin_time": 1365000, "end_time": 1366290, "text": "结尾"},
        ]}]})

    monkeypatch.setattr(online, "client", lambda: httpx.Client(transport=httpx.MockTransport(request)))
    monkeypatch.setattr(aliyun.time, "sleep", Mock())
    result = aliyun.AliyunTranscriber().transcript(str(online_audio))
    assert len(steps) == 6 and result.segments[0].start == 0.2
    assert result.segments[-1].end == 1366.29 and "结尾" in result.full_text
    assert "Signature" not in str(result.raw)


def test_groq_whole_course_with_absolute_timestamps(online_audio, monkeypatch):
    from app.transcriber import groq, online

    monkeypatch.delenv("GROQ_TRANSCRIBER_MODEL", raising=False)
    monkeypatch.setattr(online, "audio_files", lambda *a, **kw: nullcontext([
        (online_audio, 0.0), (online_audio, 2700.036)]))
    requests = []

    def request(req):
        requests.append(req)
        assert req.url.path == "/openai/v1/audio/transcriptions"
        assert b"whisper-large-v3-turbo" in req.content
        assert b"private-file-name" not in req.content and b"complete-track" in req.content
        return httpx.Response(200, json={"language": "zh", "segments": [
            {"start": 0.2, "end": 4.1, "text": "第%d段" % len(requests)}]})

    monkeypatch.setattr(online, "client", lambda: httpx.Client(transport=httpx.MockTransport(request)))
    result = groq.GroqTranscriber().transcript(str(online_audio))
    assert len(requests) == 2
    assert result.segments[1].start == pytest.approx(2700.236)
    assert "第1段" in result.full_text and "第2段" in result.full_text
