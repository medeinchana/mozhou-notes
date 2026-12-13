"""Comprehensive unit & integration tests for OpenFilm-style native workflow & illustrated notes."""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.cli.client import ShizhiClient
from app.cli.commands import build_parser, main as cli_main
from app.cli.mcp_server import ShizhiMCPServer, TOOL_DEFINITIONS
from app.db import library_dao
from app.db.engine import Base
from app.db.models import note_groups, video_tasks  # noqa: F401 - register ORM models
from app.enmus.task_status_enums import TaskStatus
from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.routers import library as library_router
from app.routers import note as note_router
from app.services import agent_workflow, note as note_service, visual_analysis, visual_scout
from app.utils.path_helper import get_data_dir


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB, note_results, SHIZHI_DATA_ROOT, styles config, and audit log."""
    db_file = tmp_path / "workflow_test.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=eng)

    note_dir = tmp_path / "note_results"
    note_dir.mkdir(parents=True, exist_ok=True)
    data_root = tmp_path / "shizhi_root"
    styles_file = tmp_path / "config" / "note_styles.json"
    audit_file = tmp_path / "agent_audit.jsonl"

    monkeypatch.setattr(library_dao, "SessionLocal", TestSession)
    monkeypatch.setattr(library_dao, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setattr(agent_workflow, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setattr(note_router, "NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(note_dir))
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(data_root))
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(styles_file))
    monkeypatch.setenv("SHIZHI_AUDIT_FILE", str(audit_file))
    monkeypatch.setenv("SHIZHI_KEEP_CWD", "1")
    monkeypatch.setenv("SHIZHI_OFFLINE", "1")

    yield {
        "tmp_path": tmp_path,
        "note_dir": note_dir,
        "data_root": data_root,
        "audit_file": audit_file,
    }
    eng.dispose()


def _make_fake_scout(video_path: Path, output_dir: Path, **kwargs) -> Dict[str, Any]:
    """Deterministic fake visual_scout.scout_video producing real files inside vision_dir."""
    frames_dir = output_dir / "frames"
    sheets_dir = output_dir / "sheets"
    frames_dir.mkdir(parents=True, exist_ok=True)
    sheets_dir.mkdir(parents=True, exist_ok=True)

    f1 = frames_dir / "kf-0001-000005000.jpg"
    f2 = frames_dir / "kf-0002-000018000.jpg"
    f1.write_bytes(b"\xff\xd8\xff\xd9")
    f2.write_bytes(b"\xff\xd8\xff\xd9")
    s1 = sheets_dir / "sheet-001.jpg"
    s1.write_bytes(b"\xff\xd8\xff\xd9")

    frames = [
        {
            "id": "kf-0001",
            "index": 1,
            "timestamp_ms": 5000,
            "timestamp_seconds": 5.0,
            "timestamp_label": "00:05",
            "path": str(f1),
            "rel_path": "frames/kf-0001-000005000.jpg",
            "sharpness": 240.5,
            "face_area_ratio": 0.0,
            "non_face_edge_density": 0.14,
            "is_talking_head": False,
            "priority_score": 4.2,
        },
        {
            "id": "kf-0002",
            "index": 2,
            "timestamp_ms": 18000,
            "timestamp_seconds": 18.0,
            "timestamp_label": "00:18",
            "path": str(f2),
            "rel_path": "frames/kf-0002-000018000.jpg",
            "sharpness": 310.0,
            "face_area_ratio": 0.0,
            "non_face_edge_density": 0.18,
            "is_talking_head": False,
            "priority_score": 4.8,
        },
    ]
    sheets = [
        {
            "index": 1,
            "path": str(s1),
            "rel_path": "sheets/sheet-001.jpg",
            "frames": list(frames),
        }
    ]
    return {
        "duration_seconds": 42.0,
        "candidate_count": 12,
        "selected_count": 2,
        "sheet_count": 1,
        "max_frames": 12,
        "yunet_used": True,
        "cv2_used": True,
        "stats": {
            "blank_dropped": 1,
            "blur_dropped": 2,
            "static_dropped": 7,
            "talking_head_downweighted": 2,
        },
        "frames": frames,
        "sheets": sheets,
    }


def _install_fake_pipeline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Stub NoteGenerator downloader + transcriber while strictly forbidding any LLM calls."""
    media_dir = Path(get_data_dir()) / "downloads"
    media_dir.mkdir(parents=True, exist_ok=True)
    fake_video = media_dir / "BV1nativeDemo1.mp4"
    fake_video.write_bytes(b"fake-mp4-video-bytes")
    fake_audio = media_dir / "BV1nativeDemo1.mp3"
    fake_audio.write_bytes(b"fake-mp3-audio-bytes")

    calls: Dict[str, Any] = {
        "download_media": [],
        "download_video": [],
        "get_transcript": [],
        "scout_video": [],
        "index_task": [],
    }

    class FakeDownloader:
        def download_subtitles(self, video_url: str):
            return None

        def download_video(self, video_url: str, section=None):
            calls["download_video"].append((video_url, section))
            return str(fake_video)

    class FakeNoteGenerator:
        def __init__(self):
            self.video_path = None
            self.video_img_urls = []

        def _get_downloader(self, platform: str):
            return FakeDownloader()

        def _get_gpt(self, *args, **kwargs):
            raise AssertionError("prepare_note_materials MUST NOT call any LLM!")

        def _download_media(
            self,
            downloader,
            video_url,
            quality,
            audio_cache_file: Path,
            status_phase,
            platform,
            output_path,
            screenshot,
            video_understanding,
            video_interval,
            grid_size,
            skip_download=False,
            section=None,
        ):
            calls["download_media"].append(
                {
                    "video_url": video_url,
                    "platform": platform,
                    "video_understanding": video_understanding,
                    "skip_download": skip_download,
                    "section": section,
                }
            )
            if video_understanding:
                self.video_path = fake_video
            meta = AudioDownloadResult(
                file_path=str(fake_audio),
                title="Transformer 注意力机制深度精讲",
                duration=42.0,
                cover_url="/static/cover/demo.jpg",
                platform=platform,
                video_id="BV1nativeDemo1",
                raw_info={"tags": ["AI", "Transformer"]},
                video_path=str(fake_video) if video_understanding else None,
            )
            audio_cache_file.write_text(json.dumps(meta.__dict__, ensure_ascii=False), encoding="utf-8")
            return meta

        def _get_transcript(self, audio_meta, transcript_cache_file: Path, *, allow_visual_only=False):
            calls["get_transcript"].append((audio_meta.file_path, transcript_cache_file.stem.removesuffix("_transcript")))
            tr = TranscriptResult(
                language="zh",
                full_text="首先看多头注意力架构图。接着我们推导缩放点积注意力公式。",
                segments=[
                    TranscriptSegment(start=5.0, end=12.0, text="首先看多头注意力架构图。"),
                    TranscriptSegment(start=18.0, end=28.0, text="接着我们推导缩放点积注意力公式。"),
                ],
            )
            transcript_cache_file.write_text(
                json.dumps(
                    {
                        "language": tr.language,
                        "full_text": tr.full_text,
                        "segments": [s.__dict__ for s in tr.segments],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return tr

    def _wrapped_scout(video_path: Path, output_dir: Path, **kwargs):
        calls["scout_video"].append((str(video_path), str(output_dir)))
        return _make_fake_scout(video_path, output_dir, **kwargs)

    class FakeVectorStore:
        def index_task(self, tid: str):
            calls["index_task"].append(tid)

    monkeypatch.setattr(agent_workflow, "NoteGenerator", FakeNoteGenerator)
    monkeypatch.setattr(visual_scout, "scout_video", _wrapped_scout)
    monkeypatch.setattr("app.services.vector_store.VectorStoreManager", FakeVectorStore)
    return calls, fake_video


# ---------------------------------------------------------------------------
# 1. TaskStatus.PREPARED & Strengthened Illustrated Prompt Tests
# ---------------------------------------------------------------------------


def test_library_paging_uses_same_clamped_page_size_for_offsets(isolated_env):
    with library_dao.SessionLocal() as session:
        session.add_all([
            video_tasks.VideoTask(task_id=f"p-{i}", video_id=f"v-{i}", platform="local")
            for i in range(207)
        ])
        session.commit()
    first, total = library_dao.list_notes(page_size=250)
    second, _ = library_dao.list_notes(page=2, page_size=250)
    assert total == 207 and len(first) == 200
    assert [n["id"] for n in first + second] == [f"p-{i}" for i in reversed(range(207))]


def test_task_status_prepared_enum_and_description():
    assert TaskStatus.PREPARED.value == "PREPARED"
    assert TaskStatus.description(TaskStatus.PREPARED) == "素材已就绪"


def test_illustrated_visual_extras_prompt_requires_inline_figures_and_skips_talking_heads():
    extras = note_service._build_illustrated_visual_extras(
        "## 画面识别\n\n### 00:05\n\n**屏幕文字**\n\n- Attention(Q,K,V)",
        [
            {"timestamp_label": "00:05", "url": "/media/vision/t1/frames/kf-0001-000005000.jpg"},
            {"timestamp_label": "00:18", "url": "/media/vision/t1/frames/kf-0002-000018000.jpg"},
        ],
    )
    assert "图文并茂" in extras
    assert "4–10" in extras
    assert "![具体画面内容说明（mm:ss）](/media/vision/...)" in extras
    assert "纯主播口播" in extras
    assert "/media/vision/t1/frames/kf-0001-000005000.jpg" in extras


# ---------------------------------------------------------------------------
# 2. prepare_note_materials + reuse existing task_id + commit_note_content
# ---------------------------------------------------------------------------


def test_prepare_new_source_and_commit_illustrated_note_end_to_end(isolated_env, monkeypatch):
    calls, _fake_video = _install_fake_pipeline(monkeypatch, isolated_env["tmp_path"])
    note_dir = isolated_env["note_dir"]
    monkeypatch.setenv("SHIZHI_DESKTOP_PORT", "38485")

    publish = agent_workflow.update_status

    def check_manifest(task_id, status, **kwargs):
        if status == TaskStatus.PREPARED:
            ready = json.loads((note_dir / f"{task_id}.prepared.json").read_text(encoding="utf-8"))
            assert ready["task_id"] == task_id
            assert "OpenFilm" not in ready["illustration_guide"]
            assert "AGY" not in kwargs["message"]
        if status == TaskStatus.SUCCESS:
            saved = library_dao.get_note(task_id)
            assert saved["status"] == "SUCCESS" and saved["markdown"].strip()
            assert json.loads((note_dir / f"{task_id}.prepared.json").read_text(encoding="utf-8"))["status"] == "SUCCESS"
        return publish(task_id, status, **kwargs)

    monkeypatch.setattr(agent_workflow, "update_status", check_manifest)

    # 1. Prepare from a Bilibili share text (ZERO LLM calls!)
    manifest = agent_workflow.prepare_note_materials(
        "【Transformer精讲】 https://www.bilibili.com/video/BV1nativeDemo1?spm_id_from=333",
        style="feynman",
        illustrated=True,
    )
    tid = manifest["task_id"]
    assert manifest["status"] == "PREPARED"
    assert manifest["platform"] == "bilibili"
    assert manifest["style"] == "feynman"
    assert manifest["style_prompt"]
    assert manifest["illustrated"] is True
    assert manifest["transcript_segments_count"] == 2
    assert len(manifest["frames"]) == 2
    assert len(manifest["contact_sheets"]) == 1
    assert manifest["contact_sheets"][0]["frame_indices"] == [1, 2]
    assert manifest["contact_sheets"][0]["frames"] == ["kf-0001", "kf-0002"]
    assert manifest["contact_sheets"][0]["timestamps"] == ["00:05", "00:18"]
    assert manifest["contact_sheets"][0]["url"] == f"/media/vision/{tid}/sheets/sheet-001.jpg"
    assert manifest["frames"][0]["url"] == f"/media/vision/{tid}/frames/kf-0001-000005000.jpg"
    assert manifest["web_url"].endswith(f"/#/notes/{tid}")

    # Verify _download_media ran with video_understanding=True and skip_download=False
    assert len(calls["download_media"]) == 1
    assert calls["download_media"][0]["video_understanding"] is True
    assert calls["download_media"][0]["skip_download"] is False

    # Verify clean timestamped _transcript.txt for direct host read_file
    tr_txt = Path(manifest["transcript_file"]).read_text(encoding="utf-8")
    assert "[00:05] 首先看多头注意力架构图。" in tr_txt
    assert "[00:18] 接着我们推导缩放点积注意力公式。" in tr_txt

    # Verify scout_manifest.json, .prepared.json, .status.json, and SQLite status
    scout_manifest_path = Path(manifest["vision_dir"]) / "scout_manifest.json"
    assert scout_manifest_path.is_file()
    assert (note_dir / f"{tid}.prepared.json").is_file()
    status_data = json.loads((note_dir / f"{tid}.status.json").read_text(encoding="utf-8"))
    assert status_data["status"] == "PREPARED"

    db_note = library_dao.get_note(tid)
    assert db_note is not None and db_note["status"] == "PREPARED"

    # list_prepared_notes & get_prepared_manifest
    pending = agent_workflow.list_prepared_notes()
    assert len(pending) == 1
    assert pending[0]["task_id"] == tid
    assert pending[0]["web_url"] == f"http://127.0.0.1:38485/#/notes/{tid}"
    assert Path(pending[0]["manifest_file"]) == (note_dir / f"{tid}.prepared.json").resolve()
    assert pending[0]["frame_count"] == 2
    assert pending[0]["contact_sheet_count"] == 1
    assert len(pending[0]["frames"]) == 2
    assert len(pending[0]["contact_sheets"]) == 1

    loaded_manifest = agent_workflow.get_prepared_manifest(tid)
    assert loaded_manifest["task_id"] == tid
    assert loaded_manifest["status"] == "PREPARED"

    # Path traversal protection
    with pytest.raises(ValueError, match="无效任务 ID"):
        agent_workflow.get_prepared_manifest("../secret")

    # 2. Commit illustrated note from Host AGY with accidental markdown fence + inline screenshots
    grp = library_dao.create_group("深度学习")
    raw_markdown = (
        "```markdown\n"
        "# Transformer 注意力机制图文精讲\n\n"
        "## 一、多头注意力架构\n\n"
        f"![多头注意力结构图（00:05）](/media/vision/{tid}/frames/kf-0001-000005000.jpg)\n\n"
        "将输入映射到多组 Q/K/V 子空间并行计算。\n\n"
        "## 二、缩放点积公式\n\n"
        f"![缩放点积注意力公式推导（00:18）](/media/vision/{tid}/frames/kf-0002-000018000.jpg)\n\n"
        "$$\\mathrm{Attention}(Q,K,V)=\\mathrm{softmax}\\left(\\frac{QK^T}{\\sqrt{d_k}}\\right)V$$\n"
        "```"
    )
    committed = agent_workflow.commit_note_content(
        tid,
        raw_markdown,
        style="feynman",
        title="Transformer 注意力机制图文精讲",
        group_id=grp["id"],
        author_agent="agy",
    )
    assert committed["status"] == "SUCCESS"
    assert committed["title"] == "Transformer 注意力机制图文精讲"
    assert committed["group_id"] == grp["id"]
    assert committed["embedded_images_count"] == 2
    assert len(committed["embedded_images"]) == 2
    assert calls["index_task"] == [tid]

    # Check saved JSON, MD, status, DB, and synced vision gallery
    saved_json = json.loads((note_dir / f"{tid}.json").read_text(encoding="utf-8"))
    assert "```markdown" not in saved_json["markdown"]
    assert saved_json["markdown"].startswith("> 来源链接：https://www.bilibili.com/video/BV1nativeDemo1")
    assert saved_json["audio_meta"]["title"] == "Transformer 注意力机制图文精讲"
    assert len(saved_json["transcript"]["segments"]) == 2
    assert (note_dir / f"{tid}_markdown.md").read_text(encoding="utf-8") == saved_json["markdown"]

    # Re-committing with an existing source link must NOT duplicate `> 来源链接：`
    re_commit = agent_workflow.commit_note_content(
        tid,
        saved_json["markdown"] + "\n\n补充段落。",
        author_agent="agy",
    )
    assert re_commit["status"] == "SUCCESS"
    re_saved = json.loads((note_dir / f"{tid}.json").read_text(encoding="utf-8"))
    assert re_saved["markdown"].count("> 来源链接：") == 1
    assert (note_dir / f"{tid}_markdown.md").read_text(encoding="utf-8") == re_saved["markdown"]

    vision_dir = Path(manifest["vision_dir"])
    v_result = json.loads((vision_dir / "result.json").read_text(encoding="utf-8"))
    v_state = json.loads((vision_dir / "state.json").read_text(encoding="utf-8"))
    assert v_result == v_state
    assert v_result["status"] == "done"
    assert v_result["mode"] == "keyframes"
    assert v_result["model"] == "agy"
    assert len(v_result["frames"]) == 2
    assert v_result["frames"][0]["timestamp_label"] == "00:05"
    assert f"/media/vision/{tid}/frames/kf-0001-000005000.jpg" in v_result["markdown"]

    assert library_dao.get_note(tid)["status"] == "SUCCESS"
    assert agent_workflow.list_prepared_notes() == []


@pytest.mark.parametrize("has_subtitle", [True, False])
def test_prepare_reuses_subtitles_before_configured_online_asr(isolated_env, monkeypatch, has_subtitle):
    from app.services.transcriber_config_manager import TranscriberConfigManager

    settings = TranscriberConfigManager(str(isolated_env["tmp_path"] / "asr.json"))
    settings.update_config("bcut", fallback_type="aliyun")
    monkeypatch.setattr(note_service, "TranscriberConfigManager", lambda: settings)
    downloader = Mock()
    lesson = TranscriptResult("zh", "课程内容", [TranscriptSegment(0, 42, "课程内容")])
    downloader.download_subtitles.return_value = lesson if has_subtitle else None
    monkeypatch.setattr(note_service.NoteGenerator, "_get_downloader", lambda *_: downloader)
    metadata = AudioDownloadResult("class.mp4", "课堂", 42, None, "bilibili", "BV1nativeDemo1", {})
    download = Mock(return_value=metadata)
    monkeypatch.setattr(note_service.NoteGenerator, "_download_media", download)
    engine = Mock()
    engine.transcript.return_value = lesson
    select = Mock(return_value=engine)
    monkeypatch.setattr(note_service, "get_transcriber", select)
    result = agent_workflow.prepare_note_materials(
        "https://www.bilibili.com/video/BV1nativeDemo1", style="detailed", illustrated=False)
    assert "课程内容" in Path(result["transcript_file"]).read_text(encoding="utf-8")
    assert download.call_args.kwargs["skip_download"] is has_subtitle
    if has_subtitle:
        select.assert_not_called()
    else:
        select.assert_called_once()
        assert select.call_args.kwargs["transcriber_type"] == "bcut"
        engine.transcript.assert_called_once_with(file_path="class.mp4")


def test_course_preparation_skips_video_path_for_audio_files(isolated_env, monkeypatch):
    from app.downloaders import local_downloader

    root = isolated_env["tmp_path"]
    monkeypatch.setattr(local_downloader, "PROJECT_ROOT", root)
    (root / "uploads").mkdir(exist_ok=True)
    (root / "uploads" / "lecture.wav").write_bytes(b"test audio")
    monkeypatch.setattr(local_downloader.LocalDownloader, "probe_duration", lambda self, path: 5)
    engine = Mock()
    engine.transcript.return_value = TranscriptResult("zh", "概念定义", [TranscriptSegment(0, 5, "概念定义")])
    monkeypatch.setattr(note_service.NoteGenerator, "_init_transcriber", lambda self: engine)
    result = agent_workflow.prepare_note_materials("/uploads/lecture.wav", style="skill", illustrated=True)
    assert result["status"] == "PREPARED"
    assert result["illustrated"] is False and not result["frames"]
    assert "纯音频" in result["visual_warning"]
    assert "概念定义" in Path(result["transcript_file"]).read_text(encoding="utf-8")


def test_prepare_and_workbench_share_transcript_but_keep_tasks_independent(isolated_env, monkeypatch):
    calls, _ = _install_fake_pipeline(monkeypatch, isolated_env["tmp_path"])
    url = "https://www.bilibili.com/video/BV1nativeDemo1?p=2"
    first = agent_workflow.prepare_note_materials(source=url, style="skill", illustrated=False)
    generator = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
    downloader = Mock()
    generator._get_downloader = Mock(return_value=downloader)
    generator._get_gpt = generator._save_metadata = generator._update_status = Mock()
    generator._summarize_text = Mock(return_value="另一篇笔记")
    result = generator.generate(url, "bilibili", task_id="second-note", style="detailed")
    assert result and "注意力" in result.transcript.full_text
    downloader.download_subtitles.assert_not_called()
    downloader.download.assert_not_called()
    assert len(calls["get_transcript"]) == 1
    assert library_dao.get_note(first["task_id"])["status"] == "PREPARED"
    with pytest.raises(ValueError, match="原链接"):
        agent_workflow.prepare_note_materials(task_id=first["task_id"], source=url.replace("p=2", "p=1"))
    with pytest.raises(ValueError, match="时间范围"):
        agent_workflow.prepare_note_materials(task_id=first["task_id"], section="1-5")


def test_recover_transcription_keeps_progress_through_restart(isolated_env):
    from app.services.task_recovery import recover_transcriptions
    from app.services.task_status import update_status

    task_id = "paused-task"
    root = isolated_env["note_dir"]
    library_dao.upsert_note(task_id, {"status": "TRANSCRIBING", "title": "课程"})
    update_status(task_id, TaskStatus.TRANSCRIBING, output_dir=root)
    progress = root / f"{task_id}.asr.json"
    progress.write_text('{"job":"original"}')
    recover_transcriptions()
    assert library_dao.get_note(task_id)["status"] == "FAILED"
    assert json.loads(progress.read_bytes())["job"] == "original"
    library_dao.delete_note(task_id)
    assert not progress.exists()


def test_prepare_existing_success_task_reuses_cache_and_never_downgrades_status(isolated_env, monkeypatch):
    calls, fake_video = _install_fake_pipeline(monkeypatch, isolated_env["tmp_path"])
    note_dir = isolated_env["note_dir"]
    tid = "existing-done-001"

    # Seed an existing COMPLETED text-only note (with audio-only cached earlier, NO video_path yet)
    library_dao.upsert_note(
        tid,
        {
            "video_id": "BV1oldAudioOnly",
            "platform": "bilibili",
            "title": "已有完成的纯文字笔记",
            "duration": 120,
            "status": "SUCCESS",
        },
    )
    (note_dir / f"{tid}.status.json").write_text(
        json.dumps({"status": "SUCCESS", "message": "完成"}),
        encoding="utf-8",
    )
    (note_dir / f"{tid}.request.json").write_text(
        json.dumps({"video_url": "https://www.bilibili.com/video/BV1oldAudioOnly", "platform": "bilibili", "style": "detailed"}),
        encoding="utf-8",
    )
    (note_dir / f"{tid}.json").write_text(
        json.dumps(
            {
                "markdown": "> 来源链接：https://www.bilibili.com/video/BV1oldAudioOnly\n\n## 原纯文字笔记",
                "audio_meta": {
                    "file_path": str(isolated_env["tmp_path"] / "missing.mp3"),
                    "title": "已有完成的纯文字笔记",
                    "duration": 120,
                    "platform": "bilibili",
                    "video_id": "BV1oldAudioOnly",
                    "raw_info": {},
                    "video_path": None,
                },
                "transcript": {
                    "language": "zh",
                    "full_text": "缓存的转写内容。",
                    "segments": [{"start": 1.0, "end": 4.0, "text": "缓存的转写内容。"}],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    manifest = agent_workflow.prepare_note_materials(task_id=tid, illustrated=True)

    # Reused cached transcript (transcriber NEVER called!), fell back to download_video for frames
    assert calls["get_transcript"] == []
    assert len(calls["download_video"]) == 1
    assert len(calls["scout_video"]) == 1
    assert len(manifest["frames"]) == 2
    assert len(manifest["contact_sheets"]) == 1

    # CRITICAL: existing SUCCESS status MUST remain intact in both SQLite and .status.json
    assert manifest["status"] == "SUCCESS"
    assert library_dao.get_note(tid)["status"] == "SUCCESS"
    assert json.loads((note_dir / f"{tid}.status.json").read_text(encoding="utf-8"))["status"] == "SUCCESS"


# ---------------------------------------------------------------------------
# 3. FastAPI Endpoints: /prepare, /prepared, /{id}/prepared, /{id}/commit, /{id}/illustrate
# ---------------------------------------------------------------------------


def test_fastapi_prepare_prepared_commit_and_illustrate_endpoints(isolated_env, monkeypatch):
    calls, fake_video = _install_fake_pipeline(monkeypatch, isolated_env["tmp_path"])
    note_dir = isolated_env["note_dir"]

    app = FastAPI()
    app.include_router(library_router.router, prefix="/api")
    app.include_router(note_router.router, prefix="/api")
    client = TestClient(app)

    # 1. POST /api/notes/prepare (async_mode=True returns PENDING immediately; TestClient runs background task)
    r_async = client.post(
        "/api/notes/prepare",
        json={
            "video_url": "https://www.bilibili.com/video/BV1nativeDemo1",
            "style": "detailed",
            "illustrated": True,
            "async_mode": True,
        },
    )
    assert r_async.status_code == 200
    body_async = r_async.json()
    assert body_async["code"] == 0, body_async
    assert body_async["data"]["status"] == "PENDING"
    tid = body_async["data"]["task_id"]

    # After TestClient executes background_tasks, note is PREPARED
    r_list = client.get("/api/notes/prepared")
    assert r_list.status_code == 200
    list_body = r_list.json()
    assert list_body["code"] == 0
    assert len(list_body["data"]) == 1
    assert list_body["data"][0]["task_id"] == tid
    assert list_body["data"][0]["contact_sheet_count"] == 1

    # GET /api/notes/{task_id}/prepared returns full manifest
    r_manifest = client.get(f"/api/notes/{tid}/prepared")
    assert r_manifest.status_code == 200
    manifest_body = r_manifest.json()
    assert manifest_body["code"] == 0
    assert manifest_body["data"]["task_id"] == tid
    assert len(manifest_body["data"]["frames"]) == 2

    # Missing prepared manifest returns code=404
    r_missing = client.get("/api/notes/nonexistent-id/prepared")
    assert r_missing.json()["code"] == 404

    # GET /api/task_status/{task_id} reports PREPARED cleanly
    r_stat = client.get(f"/api/task_status/{tid}").json()
    assert r_stat["code"] == 0
    assert r_stat["data"]["status"] == "PREPARED"

    # 2. POST /api/notes/{task_id}/commit
    r_commit = client.post(
        f"/api/notes/{tid}/commit",
        json={
            "markdown": f"# 图文精讲\n\n![关键架构图（00:05）](/media/vision/{tid}/frames/kf-0001-000005000.jpg)\n\n正文内容。",
            "style": "detailed",
            "author_agent": "codex",
        },
    )
    assert r_commit.status_code == 200
    commit_body = r_commit.json()
    assert commit_body["code"] == 0, commit_body
    assert commit_body["data"]["status"] == "SUCCESS"
    assert commit_body["data"]["embedded_images_count"] == 1

    # 3. POST /api/notes/{task_id}/illustrate on a completed text-only note (visual NOT yet done -> runs analyze + rewrite)
    tid2 = "text-only-002"
    library_dao.upsert_note(
        tid2,
        {
            "video_id": "BV1nativeDemo1",
            "platform": "bilibili",
            "title": "纯文字机器学习课",
            "duration": 42,
            "status": "SUCCESS",
        },
    )
    (note_dir / f"{tid2}.json").write_text(
        json.dumps(
            {
                "markdown": "> 来源链接：https://www.bilibili.com/video/BV1nativeDemo1\n\n## 纯文字",
                "audio_meta": {
                    "title": "纯文字机器学习课",
                    "video_id": "BV1nativeDemo1",
                    "platform": "bilibili",
                    "video_path": str(fake_video),
                    "raw_info": {},
                },
                "transcript": {
                    "language": "zh",
                    "full_text": "损失函数下降曲线非常清晰。",
                    "segments": [{"start": 5.0, "end": 12.0, "text": "损失函数下降曲线非常清晰。"}],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    analyze_calls: List[tuple] = []

    def _fake_analyze(video, task_id, mode="keyframes", transcript=None, caption="", public_upload_consent=False, course_detail=False):
        if mode == "agent-clips":
            assert public_upload_consent is True
        analyze_calls.append((str(video), task_id, mode, course_detail))
        vdir = visual_analysis._directory(task_id, mode)
        res = {
            "status": "done",
            "mode": mode,
            "markdown": f"## 画面识别\n\n### 00:05\n\n![关键帧](/media/vision/{task_id}/frames/kf-0001-000005000.jpg)\n\n**画面事实**\n\n- 展示损失函数下降曲线",
            "frames": [
                {
                    "id": "kf-0001",
                    "timestamp_ms": 5000,
                    "timestamp_label": "00:05",
                    "url": f"/media/vision/{task_id}/frames/kf-0001-000005000.jpg",
                }
            ],
        }
        if mode == "agent-clips":
            res["markdown"] = "自动选段：运行并显示计算结果"
            res["frames"] = []
        (vdir / "result.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        (vdir / "state.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        return res

    monkeypatch.setattr(visual_analysis, "analyze", _fake_analyze)

    captured_sources = []

    class StubGPT:
        def summarize(self, source):
            captured_sources.append(source)
            return (
                "## 损失函数下降分析\n\n"
                f"![损失函数下降曲线（00:05）](/media/vision/{tid2}/frames/kf-0001-000005000.jpg)\n\n"
                "曲线显示梯度稳定收敛。"
            )

    monkeypatch.setattr(
        note_service.NoteGenerator,
        "_get_gpt",
        lambda self, model_name, provider_id: StubGPT(),
    )

    r_ill = client.post(
        f"/api/notes/{tid2}/illustrate",
        json={"provider_id": "deepseek", "model_name": "deepseek-v4.1-flash", "style": "skill", "mode": "keyframes"},
    )
    assert r_ill.status_code == 200
    ill_body = r_ill.json()
    assert ill_body["code"] == 0, ill_body
    assert len(analyze_calls) == 1
    assert analyze_calls[0][-1] is True
    assert ill_body["data"]["style"] == "skill"
    assert ill_body["data"]["embedded_images_count"] == 1
    assert f"/media/vision/{tid2}/frames/kf-0001-000005000.jpg" in ill_body["data"]["markdown"]
    assert captured_sources[0].extras is not None
    assert "4–10" in captured_sources[0].extras

    # 4. Calling /illustrate again reuses already-done visual analysis (does NOT re-run analyze!)
    r_ill_cached = client.post(
        f"/api/notes/{tid2}/illustrate",
        json={"provider_id": "deepseek", "model_name": "deepseek-v4.1-flash", "style": "feynman"},
    )
    assert r_ill_cached.json()["code"] == 0
    assert len(analyze_calls) == 1
    assert r_ill_cached.json()["data"]["style"] == "feynman"

    # An explicit mode must use only that mode's evidence, and fresh public uploads need consent.
    req = {"mode": "agent-clips", "style": "skill", "provider_id": "deepseek", "model_name": "deepseek-v4.1-flash"}
    blocked = client.post(f"/api/notes/{tid2}/illustrate", json=req).json()
    assert blocked["code"] == 400 and "同意" in blocked["msg"]
    assert len(analyze_calls) == 1
    allowed = client.post(f"/api/notes/{tid2}/illustrate", json={**req, "public_upload_consent": True}).json()
    assert allowed["code"] == 0 and analyze_calls[-1][2] == "agent-clips"
    assert "自动选段：运行并显示计算结果" in captured_sources[-1].extras
    assert "展示损失函数下降曲线" not in captured_sources[-1].extras

    # 5. Synchronous POST /api/notes/prepare (async_mode=False, illustrated=False)
    r_sync = client.post(
        "/api/notes/prepare",
        json={
            "video_url": "https://www.bilibili.com/video/BV1nativeDemo1",
            "style": "minimal",
            "illustrated": False,
            "async_mode": False,
        },
    )
    sync_body = r_sync.json()
    assert sync_body["code"] == 0, sync_body
    assert sync_body["data"]["status"] == "PREPARED"
    assert sync_body["data"]["illustrated"] is False
    assert sync_body["data"]["contact_sheets"] == []
    assert sync_body["data"]["frames"] == []
    sync_tid = sync_body["data"]["task_id"]
    assert "transcript_with_timestamps" not in sync_body["data"]
    text = "[00:00] 第一条\n" + ("长课转写\n" * 11000)
    monkeypatch.setattr(agent_workflow, "_render_transcript_txt", lambda _: text)
    preview = client.post("/api/notes/prepare", json={
        "task_id": sync_tid, "include_transcript": True, "style": "skill", "illustrated": False,
    }).json()["data"]
    assert preview["transcript_with_timestamps"] == text[:48000]
    assert preview["transcript_truncated"] is True
    assert Path(preview["transcript_file"]).read_text(encoding="utf-8") == text
    assert "transcript_with_timestamps" not in agent_workflow.get_prepared_manifest(sync_tid)

    # /illustrate rejects non-SUCCESS note (400) and missing note (404); /commit rejects empty markdown (400)
    assert client.post(f"/api/notes/{sync_tid}/illustrate", json={}).json()["code"] == 400
    assert client.post("/api/notes/missing-note-xyz/illustrate", json={}).json()["code"] == 404
    assert client.post(f"/api/notes/{sync_tid}/commit", json={"markdown": "   "}).json()["code"] == 400


def test_main_app_mounts_all_openfilm_native_workflow_routes():
    import main as backend_main

    paths = {getattr(route, "path", "") for route in backend_main.app.routes}
    assert "/api/notes/prepare" in paths
    assert "/api/notes/prepared" in paths
    assert "/api/notes/{task_id}/prepared" in paths
    assert "/api/notes/{task_id}/commit" in paths
    assert "/api/notes/{task_id}/illustrate" in paths


# ---------------------------------------------------------------------------
# 4. CLI (`prepare`, `pending`, `commit`) + MCP (17 safe tools, 0 delete tools)
# ---------------------------------------------------------------------------


def test_cli_offline_prepare_pending_commit_and_online_http_modes(isolated_env, monkeypatch, capsys):
    _install_fake_pipeline(monkeypatch, isolated_env["tmp_path"])
    caller_dir = isolated_env["tmp_path"] / "caller_ws"
    caller_dir.mkdir(parents=True, exist_ok=True)

    # Verify CLI parser includes prepare/pending/commit and still 0 delete commands
    parser = build_parser()
    sub_action = next(a for a in parser._actions if isinstance(a, type(parser._subparsers._group_actions[0])))
    top_cmds = set(sub_action.choices.keys())
    assert {"prepare", "pending", "commit"}.issubset(top_cmds)
    for forbidden in ("delete", "rm", "remove", "clean", "clear", "purge"):
        assert forbidden not in top_cmds

    # Offline direct mode roundtrip
    offline_client = ShizhiClient(caller_cwd=caller_dir)
    assert cli_main(["prepare", "https://www.bilibili.com/video/BV1nativeDemo1", "--style", "feynman", "--json"], client=offline_client) == 0
    prep_out = json.loads(capsys.readouterr().out)
    assert prep_out["mode"] == "offline"
    assert prep_out["status"] == "PREPARED"
    tid = prep_out["task_id"]

    assert cli_main(["pending", "--json"], client=offline_client) == 0
    pend_out = json.loads(capsys.readouterr().out)
    assert pend_out["mode"] == "offline"
    assert pend_out["total"] == 1
    assert pend_out["items"][0]["task_id"] == tid

    draft_md = caller_dir / "draft.md"
    draft_md.write_text(
        f"# 离线精写图文笔记\n\n![结构图（00:05）](/media/vision/{tid}/frames/kf-0001-000005000.jpg)\n",
        encoding="utf-8",
    )
    assert cli_main(["commit", tid, "--file", "draft.md", "--author", "agy", "--json"], client=offline_client) == 0
    com_out = json.loads(capsys.readouterr().out)
    assert com_out["mode"] == "offline"
    assert com_out["status"] == "SUCCESS"
    assert com_out["embedded_images_count"] == 1

    # Online HTTP mocked mode roundtrip
    monkeypatch.delenv("SHIZHI_OFFLINE", raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/sys_check":
            return httpx.Response(200, json={"code": 0, "data": None})
        if path == "/api/note_styles":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"default_style": "detailed", "all": [{"value": "feynman", "label": "费曼讲解"}]}},
            )
        if path == "/api/notes/prepare":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "online-prep-1", "status": "PREPARED", "frames": [], "contact_sheets": []}},
            )
        if path == "/api/notes/prepared":
            return httpx.Response(
                200,
                json={"code": 0, "data": [{"task_id": "online-prep-1", "title": "在线备料", "status": "PREPARED"}]},
            )
        if path == "/api/notes/online-prep-1/commit":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "online-prep-1", "status": "SUCCESS", "markdown_length": 42, "embedded_images_count": 1}},
            )
        if path == "/api/notes/online-prep-1/illustrate":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"task_id": "online-prep-1", "style": "detailed", "markdown": "# 图文版", "embedded_images_count": 2}},
            )
        return httpx.Response(404, json={"code": 404, "msg": f"unhandled {path}"})

    transport = httpx.MockTransport(handler)
    online_client = ShizhiClient(base_url="http://127.0.0.1:8484", caller_cwd=caller_dir)
    monkeypatch.setattr(online_client, "_http_client", lambda url, timeout: httpx.Client(transport=transport, timeout=timeout))

    assert cli_main(["prepare", "https://www.bilibili.com/video/BV1nativeDemo1", "--style", "费曼讲解", "--json"], client=online_client) == 0
    on_prep = json.loads(capsys.readouterr().out)
    assert on_prep["mode"] == "online" and on_prep["task_id"] == "online-prep-1"

    assert cli_main(["pending", "--json"], client=online_client) == 0
    on_pend = json.loads(capsys.readouterr().out)
    assert on_pend["mode"] == "online" and on_pend["total"] == 1

    assert cli_main(["commit", "online-prep-1", "--markdown", "# 在线提交", "--json"], client=online_client) == 0
    on_com = json.loads(capsys.readouterr().out)
    assert on_com["mode"] == "online" and on_com["status"] == "SUCCESS"

    on_ill = online_client.illustrate("online-prep-1")
    assert on_ill["mode"] == "online" and on_ill["embedded_images_count"] == 2


@pytest.mark.parametrize("tool", ["shizhi_prepare", "shizhi_note"])
def test_link_waits_for_style_before_download(isolated_env, monkeypatch, tool):
    client = ShizhiClient(caller_cwd=isolated_env["tmp_path"])
    server = ShizhiMCPServer(client=client)
    start = Mock(return_value={"task_id": "accepted"})
    monkeypatch.setattr(client, "prepare" if tool == "shizhi_prepare" else "create_note", start)
    custom = client.add_custom_style(name="我的电路课", prompt="逐步对照图纸")["item"]
    args = {"source": "https://www.bilibili.com/video/BV1nativeDemo1"}

    def run():
        response = server.handle_request({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args},
        })
        assert not response["result"]["isError"]
        return json.loads(response["result"]["content"][0]["text"])

    for style in (None, " ", "missing-style"):
        args["style"] = style
        options = run()
        assert options["needs_style"] is True
        assert {"skill", "exam_sprint", custom["value"]} <= {item["value"] for item in options["styles"]}
        assert all("prompt" not in item for item in options["styles"])
        start.assert_not_called()
    args["style"] = custom["value"]
    assert run()["task_id"] == "accepted"
    start.assert_called_once()
    assert start.call_args.kwargs["style"] == custom["value"]
    if tool == "shizhi_prepare":
        args.clear()
        args["task_id"] = "resume"
        assert run()["task_id"] == "accepted"
        assert start.call_args.kwargs["style"] is None


def test_mcp_server_17_safe_tools_and_native_workflow_calls(isolated_env, monkeypatch):
    _install_fake_pipeline(monkeypatch, isolated_env["tmp_path"])
    caller_dir = isolated_env["tmp_path"] / "mcp_ws"
    caller_dir.mkdir(parents=True, exist_ok=True)
    client = ShizhiClient(caller_cwd=caller_dir)
    server = ShizhiMCPServer(client=client)

    # 1. Verify tools/list exposes 17 safe tools and 0 delete tools
    list_resp = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert list_resp is not None
    tools = list_resp["result"]["tools"]
    tool_names = [t["name"] for t in tools]
    assert len(tool_names) == len(TOOL_DEFINITIONS) == 17
    assert {"shizhi_prepare", "shizhi_pending", "shizhi_commit"}.issubset(set(tool_names))
    for name in tool_names:
        low = name.lower()
        assert "delete" not in low and "clean" not in low and "remove" not in low and "purge" not in low

    # 2. shizhi_prepare -> shizhi_pending -> shizhi_commit via JSON-RPC stdio
    prep_resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "shizhi_prepare",
                "arguments": {
                    "source": "https://www.bilibili.com/video/BV1nativeDemo1",
                    "style": "detailed",
                    "illustrated": True,
                },
            },
        }
    )
    assert prep_resp is not None and prep_resp["result"]["isError"] is False
    prep_data = json.loads(prep_resp["result"]["content"][0]["text"])
    tid = prep_data["task_id"]
    assert prep_data["status"] == "PREPARED"
    assert len(prep_data["contact_sheets"]) == 1

    pend_resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "shizhi_pending", "arguments": {"limit": 10}},
        }
    )
    assert pend_resp is not None and pend_resp["result"]["isError"] is False
    pend_data = json.loads(pend_resp["result"]["content"][0]["text"])
    assert pend_data["total"] == 1
    assert pend_data["items"][0]["task_id"] == tid

    com_resp = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "shizhi_commit",
                "arguments": {
                    "task_id": tid,
                    "markdown": f"# MCP 图文笔记\n\n![核心公式（00:18）](/media/vision/{tid}/frames/kf-0002-000018000.jpg)\n",
                    "author_agent": "agy-mcp",
                },
            },
        }
    )
    assert com_resp is not None and com_resp["result"]["isError"] is False
    com_data = json.loads(com_resp["result"]["content"][0]["text"])
    assert com_data["status"] == "SUCCESS"
    assert com_data["embedded_images_count"] == 1
