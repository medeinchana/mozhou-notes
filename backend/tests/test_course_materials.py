import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

from app.downloaders import bilibili_downloader as bili, bilibili_subtitle
from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services import note


URL = "https://www.bilibili.com/video/BV1DMxj6wEEN"


def test_fallback_subtitles_never_share_files_across_parts(tmp_path, monkeypatch):
    barrier = threading.Barrier(2)
    paths = []

    class FakeYdl:
        def __init__(self, opts):
            self.template = opts["outtmpl"]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, url, download):
            path = Path(self.template % {"ext": "zh.srt"})
            paths.append(path)
            path.write_text(f"1\n00:00:00,000 --> 00:00:01,000\n第{url[-1]}集\n", encoding="utf-8")
            barrier.wait(timeout=5)
            return {"requested_subtitles": {"zh": {"ext": "srt"}}}

    monkeypatch.setattr(bili.yt_dlp, "YoutubeDL", FakeYdl)
    monkeypatch.setattr(bili, "BilibiliSubtitleFetcher", lambda: Mock(fetch_subtitles=lambda _: None))
    downloader = bili.BilibiliDownloader.__new__(bili.BilibiliDownloader)
    downloader._apply_login = Mock()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda p: downloader.download_subtitles(f"{URL}?p={p}", str(tmp_path)), [1, 2]))
    assert len(set(paths)) == 2
    assert [r.full_text for r in results] == ["第1集", "第2集"]
    assert not any(tmp_path.iterdir())


def test_explicit_missing_part_must_not_use_first_cid(monkeypatch):
    view = Mock()
    view.json.return_value = {"code": 0, "data": {"cid": 41, "pages": [{"cid": 41}, {"cid": 42}]}}
    monkeypatch.setattr(bilibili_subtitle.requests, "get", Mock(return_value=view))
    fetcher = bilibili_subtitle.BilibiliSubtitleFetcher.__new__(bilibili_subtitle.BilibiliSubtitleFetcher)
    fetcher._cookie = ""
    assert fetcher._get_cid("BV1DMxj6wEEN") == 41
    assert fetcher._get_cid("BV1DMxj6wEEN", 2) == 42
    assert fetcher._get_cid("BV1DMxj6wEEN", 3) is None
    view.json.return_value["data"]["pages"] = []
    assert fetcher._get_cid("BV1DMxj6wEEN", 2) is None


def _pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(note, "NOTE_OUTPUT_DIR", tmp_path)
    downloader, engine = Mock(), Mock()
    audio = tmp_path / "lesson.m4a"
    audio.write_bytes(b"complete lecture")
    downloader.download_subtitles.return_value = None
    downloader.download.return_value = AudioDownloadResult(str(audio), "示例课", 20, None, "bilibili", "demo", {})
    engine.transcript.return_value = TranscriptResult("zh", "课程字幕", [TranscriptSegment(1, 20, "课程字幕")])

    def generate(task, part=1, section=None, engine_type="bcut", style="detailed", save=None, status=None):
        generator = note.NoteGenerator.__new__(note.NoteGenerator)
        generator.transcriber_type = engine_type
        generator.fallback_type = ""
        generator.transcriber = engine
        generator._get_downloader = Mock(return_value=downloader)
        generator._get_gpt = Mock()
        generator._save_metadata = save or Mock()
        generator._update_status = status or Mock()
        generator._sync_live_task_meta = Mock()
        generator._summarize_text = lambda **kw: f"# {kw['style']}"
        return generator.generate(f"{URL}?p={part}", "bilibili", task_id=task, section=section, style=style)

    return generate, downloader, engine


def test_result_published_before_metadata_and_status(tmp_path, monkeypatch):
    generate, _, _ = _pipeline(tmp_path, monkeypatch)
    events = []

    def save(**kwargs):
        data = json.loads((tmp_path / "course.json").read_bytes())
        assert data["style"] == "exam" and "exam" in data["markdown"]
        assert data["transcript"]["full_text"] == "课程字幕"
        events.append("SAVED")

    def status(task_id, state, **kwargs):
        events.append(state.value)

    assert generate("course", style="exam", save=save, status=status)
    assert events[-3:] == ["SAVING", "SAVED", "SUCCESS"]


def test_interrupted_result_replacement_keeps_previous_note(tmp_path, monkeypatch):
    generate, _, _ = _pipeline(tmp_path, monkeypatch)
    destination = tmp_path / "course.json"
    destination.write_bytes(b'{"markdown":"original"}')
    replace = Path.replace

    def fail_on_publish(path, target):
        if target == destination:
            raise OSError("disk full")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_on_publish)
    saved = Mock()
    status = Mock()
    assert generate("course", save=saved, status=status) is None
    assert status.call_args.args[1].value == "FAILED"
    saved.assert_not_called()
    assert json.loads(destination.read_bytes()) == {"markdown": "original"}
    assert not list(tmp_path.glob("*.tmp"))


def test_simultaneous_notes_share_only_materials(tmp_path, monkeypatch):
    generate, downloader, engine = _pipeline(tmp_path, monkeypatch)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda style: generate(style, style=style), ["skill", "exam"]))
    assert all(results)
    assert "skill" in results[0].markdown and "exam" in results[1].markdown
    assert results[0].transcript.full_text == results[1].transcript.full_text
    assert downloader.download_subtitles.call_count == downloader.download.call_count == engine.transcript.call_count == 1
    assert len(list(tmp_path.glob("*_transcript.json"))) == 2
    assert len(list(tmp_path.glob("*_audio.json"))) == 2


def test_illustrated_rewrite_of_metadata_does_not_break_reuse(tmp_path, monkeypatch):
    generate, downloader, engine = _pipeline(tmp_path, monkeypatch)
    assert generate("first")
    meta = tmp_path / "first_audio.json"
    meta.write_text(json.dumps(json.loads(meta.read_bytes())), encoding="utf-8")
    assert generate("second")
    downloader.download.assert_called_once()
    engine.transcript.assert_called_once()
    (tmp_path / "second_transcript.json").write_text("{}", encoding="utf-8")
    assert generate("third").transcript.full_text == "课程字幕"
    assert engine.transcript.call_count == 2


def test_failed_task_can_share_its_materials_after_successful_retry(tmp_path, monkeypatch):
    generate, downloader, engine = _pipeline(tmp_path, monkeypatch)
    engine.transcript.side_effect = RuntimeError("中断")
    assert generate("resume") is None
    engine.transcript.side_effect = None
    assert generate("resume")
    assert generate("new")
    downloader.download.assert_called_once()
    assert engine.transcript.call_count == 2


def test_materials_separate_parts_ranges_engines_and_user_subtitles(tmp_path, monkeypatch):
    generate, downloader, engine = _pipeline(tmp_path, monkeypatch)
    assert generate("one")
    assert generate("two", part=2)
    assert generate("clip", section="0-10")
    assert generate("alternate", engine_type="funasr")
    assert engine.transcript.call_count == 4
    (tmp_path / "custom_transcript.json").write_text(json.dumps({
        "segments": [{"start": 0, "end": 1, "text": "手工字幕"}], "full_text": "手工字幕",
    }), encoding="utf-8")
    assert generate("custom").transcript.full_text == "手工字幕"
    assert generate("again").transcript.full_text == "课程字幕"
    assert engine.transcript.call_count == 4
    (tmp_path / "lesson.m4a").write_bytes(b"changed")
    assert generate("changed")
    assert engine.transcript.call_count == 5


def test_cached_scout_rebinds_every_path_and_checks_files_and_timing(tmp_path, monkeypatch):
    from app.services import visual_scout

    video = tmp_path / "course.mp4"
    video.write_bytes(b"course")
    root = tmp_path / "vision"
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "notes"))

    def extract(source, folder, **kwargs):
        frame = {"id": "kf-0001", "rel_path": "frames/kf-0001-000000500.jpg"}
        sheet = {"frames": [frame], "rel_path": "sheets/sheet-000.jpg"}
        for row in (frame, sheet):
            path = folder / row["rel_path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"picture")
            row["path"] = str(path)
        return {"frames": [frame], "sheets": [sheet], "stats": {}}

    compute = Mock(side_effect=extract)
    monkeypatch.setattr(visual_scout, "_extract_scout", compute)

    def run(name, end=5, course=True):
        return visual_scout.scout_video(video, root / name, course_detail=course,
                                        segments=[{"start": 0, "end": end, "text": name}])

    original, reused = run("one"), run("two")
    assert compute.call_count == 1
    for item in (reused["frames"][0], reused["sheets"][0], reused["sheets"][0]["frames"][0]):
        assert Path(item["path"]).is_relative_to(root / "two")
        assert Path(item["path"]).read_bytes() == b"picture"
    Path(original["frames"][0]["path"]).unlink()
    assert Path(reused["frames"][0]["path"]).read_bytes() == b"picture"
    Path(reused["sheets"][0]["path"]).write_bytes(b"broken")
    run("three")
    run("four", end=10)
    run("five", course=False)
    video.write_bytes(b"new course")
    run("six")
    assert compute.call_count == 5
