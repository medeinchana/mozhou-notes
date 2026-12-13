import json
from unittest.mock import Mock

from fastapi import BackgroundTasks
import pytest

from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.routers import note as router
from app.services.note import NoteGenerator
from app.services.task_recovery import NoSpeechError
from app.services.transcriber_config_manager import TranscriberConfigManager
from app.enmus.task_status_enums import TaskStatus


def test_subtitled_course_downloads_only_video_and_reuses_it_on_retry(tmp_path, monkeypatch):
    from app.services import note, visual_analysis
    from app.models.audio_model import AudioDownloadResult

    monkeypatch.setattr(note, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(visual_analysis, "configuration", lambda: {})
    analyze = Mock(return_value={"markdown": "## 画面\n标题"})
    monkeypatch.setattr(visual_analysis, "analyze", analyze)
    downloader = Mock()
    video = tmp_path / "course.mp4"
    video.write_bytes(b"local course")
    downloader.download_video.return_value = str(video)
    downloader.download_subtitles.return_value = TranscriptResult("zh", "字幕", [TranscriptSegment(0, 2, "字幕")])
    downloader.download.return_value = AudioDownloadResult("", "课程", 2, None, "bilibili", "demo", {})
    for _ in range(2):
        generator = NoteGenerator.__new__(NoteGenerator)
        generator.video_img_urls = []
        generator.video_path = None
        generator._get_downloader = Mock(return_value=downloader)
        generator._get_gpt = Mock()
        generator._save_metadata = generator._update_status = Mock()
        generator._summarize_text = Mock(return_value="课程笔记")
        result = generator.generate("https://example.invalid/lesson", "bilibili", task_id="demo",
                                    style="skill", image_recognition=True)
        assert result and result.audio_meta.video_path == str(video)
        assert generator.video_path == video
    assert downloader.download_subtitles.call_count == 1
    assert downloader.download_video.call_count == 1
    assert downloader.download.call_count == 1
    assert downloader.download.call_args.kwargs["skip_download"] is True


def test_missing_audio_file_is_downloaded_again(tmp_path):
    from app.models.audio_model import AudioDownloadResult
    audio = AudioDownloadResult(str(tmp_path / "missing.wav"), "课", 5, None, "local", "demo", {})
    cache = tmp_path / "demo_audio.json"
    cache.write_text(json.dumps(vars(audio)), encoding="utf-8")
    generator = NoteGenerator.__new__(NoteGenerator)
    generator._update_status = Mock()
    downloader = Mock()
    downloader.download.return_value = audio
    generator._download_media(downloader, "demo", "medium", cache, TaskStatus.DOWNLOADING,
                              "local", None, False, False, 0, [])
    assert downloader.download.call_count == 1


def test_empty_transcript_does_not_call_summary_model(tmp_path):
    generator = NoteGenerator.__new__(NoteGenerator)
    gpt = Mock()
    with pytest.raises(NoSpeechError, match='未识别到有效语音'):
        generator._summarize_text(
            None, TranscriptResult('zh', '', []), gpt,
            tmp_path / 'empty_markdown.md', False, False, [], None, None, [],
        )
    gpt.summarize.assert_not_called()


def test_only_no_speech_can_continue_to_authorized_visual_analysis(tmp_path):
    generator = NoteGenerator.__new__(NoteGenerator)
    generator._transcribe_audio = Mock(side_effect=NoSpeechError("无有效语音"))
    audio = Mock(file_path="course.mp4", raw_info={})
    cache = tmp_path / "task_transcript.json"
    with pytest.raises(NoSpeechError):
        generator._get_transcript(audio, cache)
    result = generator._get_transcript(audio, cache, allow_visual_only=True)
    assert not result.segments and not result.full_text
    generator._transcribe_audio.side_effect = RuntimeError("模型加载失败")
    with pytest.raises(RuntimeError, match="模型加载失败"):
        generator._get_transcript(audio, cache, allow_visual_only=True)


def test_empty_cached_transcript_is_replaced_by_new_recognition(tmp_path):
    cache = tmp_path / 'task_transcript.json'
    cache.write_text(json.dumps({'language': 'zh', 'full_text': '', 'segments': []}))
    generator = NoteGenerator.__new__(NoteGenerator)
    generator._update_status = Mock()
    generator._handle_exception = Mock()
    generator.transcriber = Mock()
    generator.transcriber.transcript.return_value = TranscriptResult('zh', '有效语音', [TranscriptSegment(0, 1, '有效语音')])
    result = generator._transcribe_audio('audio.m4a', cache, TaskStatus.TRANSCRIBING)
    assert result.full_text == '有效语音'
    generator.transcriber.transcript.assert_called_once()
    assert json.loads(cache.read_text(encoding='utf-8'))['segments']


def test_repeated_platform_failure_uses_only_selected_backup(tmp_path, monkeypatch):
    from app.services import note, task_recovery
    from app.transcriber.bcut import BcutTaskFailed

    generator = NoteGenerator.__new__(NoteGenerator)
    generator._update_status = Mock()
    generator.transcriber_type = "bcut"
    generator.fallback_type = "aliyun"
    generator.transcriber = Mock()
    generator.transcriber.transcript.side_effect = BcutTaskFailed("B站ASR任务失败，状态码: 3")
    backup = Mock()
    backup.transcript.return_value = TranscriptResult("zh", "备用结果", [TranscriptSegment(0, 1, "备用结果")])
    monkeypatch.setattr(note, "get_transcriber", Mock(return_value=backup))
    monkeypatch.setattr(task_recovery.time, "sleep", Mock())
    cache = tmp_path / "retry_transcript.json"
    result = generator._transcribe_audio("lecture.mp3", cache, TaskStatus.TRANSCRIBING)
    assert generator.transcriber.transcript.call_count == 3
    assert result.full_text == "备用结果"
    note.get_transcriber.assert_called_once_with("aliyun")
    backup.transcript.assert_called_once_with(file_path="lecture.mp3")
    generator._transcribe_audio("lecture.mp3", cache, TaskStatus.TRANSCRIBING)
    backup.transcript.assert_called_once()


def test_full_text_without_timestamps_is_preserved():
    result = NoteGenerator._validate_transcript(TranscriptResult('zh', '有效语音', []))
    assert result.segments[0].text == '有效语音'


def test_retry_keeps_original_part_and_rejects_duplicate(tmp_path, monkeypatch):
    task_id = '00000000-0000-0000-0000-000000000123'
    monkeypatch.setattr(router, 'NOTE_OUTPUT_DIR', str(tmp_path))
    monkeypatch.setenv('NOTE_OUTPUT_DIR', str(tmp_path))
    monkeypatch.setattr(router, 'get_note', lambda _: {'video_id': 'BV1DMxj6wEEN', 'status': 'FAILED'})
    set_status = Mock()
    monkeypatch.setattr(router, 'set_note_status', set_status)
    monkeypatch.setattr(TranscriberConfigManager, 'is_model_ready', lambda _: {'ready': True})
    request = router.VideoRequest(
        task_id=task_id, video_url='https://www.bilibili.com/video/BV1DMxj6wEEN?p=22',
        platform='bilibili', quality='medium', model_name='test-model', provider_id='test-provider',
    )
    router.run_note_task(
        task_id, request.video_url, request.platform, request.quality,
        model_name=request.model_name, provider_id=request.provider_id,
        executor=Mock(run=Mock(return_value=None)),
    )
    snapshot = json.loads((tmp_path / f'{task_id}.request.json').read_text(encoding='utf-8'))
    assert snapshot['video_url'].endswith('?p=22')
    assert 'api_key' not in snapshot
    (tmp_path / f'{task_id}.status.json').write_text('{"status":"FAILED"}')
    queue = BackgroundTasks()
    assert json.loads(router.generate_note(request, queue).body)['code'] == 0
    assert json.loads(router.generate_note(request, queue).body)['code'] == 409
    assert len(queue.tasks) == 1
    set_status.assert_called_once_with(task_id, 'PENDING')


def test_retry_cannot_reuse_cache_for_another_part(tmp_path, monkeypatch):
    task_id = '00000000-0000-0000-0000-000000000124'
    monkeypatch.setattr(router, 'NOTE_OUTPUT_DIR', str(tmp_path))
    monkeypatch.setattr(router, 'get_note', lambda _: {'video_id': 'BV1DMxj6wEEN', 'status': 'FAILED'})
    monkeypatch.setattr(TranscriberConfigManager, 'is_model_ready', lambda _: {'ready': True})
    (tmp_path / f'{task_id}.request.json').write_text(json.dumps({'video_url': 'https://www.bilibili.com/video/BV1DMxj6wEEN?p=22'}))
    queue = BackgroundTasks()
    request = router.VideoRequest(task_id=task_id, video_url='https://www.bilibili.com/video/BV1DMxj6wEEN?p=24', platform='bilibili', quality='medium', model_name='test', provider_id='test')
    assert json.loads(router.generate_note(request, queue).body)['code'] == 400
    assert not queue.tasks
    request.video_url = "https://www.bilibili.com/video/BV1DMxj6wEEN?p=22"
    request.section = "30-60"
    assert json.loads(router.generate_note(request, queue).body)['code'] == 400
    assert not queue.tasks
