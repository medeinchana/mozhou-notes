"""测试 LocalDownloader、/api/upload、VideoRequest(platform='local') 及一键换风格重写 API。"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.downloaders import local_downloader as ld_mod
from app.downloaders.local_downloader import LocalDownloader, _resolve_media_bin
from app.routers import library as library_router
from app.routers import note as note_router
from app.services import note as note_service
from app.utils.path_helper import get_data_dir


def test_course_clip_uses_local_frame_time_and_original_jump_time():
    segment = note_service.TranscriptSegment
    source = note_service.TranscriptResult("zh", "字幕", [
        segment(590, 600, "之前"), segment(599, 601.5, "开头"),
        segment(605, 613, "演示"), segment(610, 620, "之后"),
    ])
    clip = note_service._slice_transcript_by_section(source, "10:00-10:10")
    assert clip.segments == [segment(0, 1.5, "开头"), segment(5, 10, "演示")]
    assert clip.full_text == "开头 演示"
    assert source.segments[1].start == 599
    note = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
    result = note._post_process_markdown(
        "## 演示 *Content-[00:05]", None, ["link"], Mock(video_id="BVtest"), "bilibili",
        section="10:00-10:10",
    )
    assert "[原片 @ 10:05](https://www.bilibili.com/video/BVtest?t=605)" in result


def test_browser_subtitles_also_follow_the_selected_clip(monkeypatch, tmp_path):
    monkeypatch.setattr(note_router, "NOTE_OUTPUT_DIR", str(tmp_path))
    transcript = {"full_text": "整堂课", "segments": [
        {"start": 0, "end": 10, "text": "第一题"},
        {"start": 605, "end": 612, "text": "第二题"},
    ]}
    note_router._persist_prefetched_transcript("clip", transcript, section="10:00-10:10")
    actual = json.loads((tmp_path / "clip_transcript.json").read_text(encoding="utf-8"))
    assert actual["full_text"] == "第二题"
    assert actual["segments"] == [{"start": 5, "end": 10, "text": "第二题"}]


def test_screenshot_failure_keeps_text_and_processes_next_frame(monkeypatch):
    screenshot = Mock(side_effect=[RuntimeError("missing"), "second.jpg"])
    monkeypatch.setattr(note_service, "generate_screenshot", screenshot)
    note = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
    code = '```python\nprint("Screenshot-00:05")\n```'
    result = note._insert_screenshots(f"{code}\n讲解 Screenshot-00:05\nScreenshot-00:06", Path("clip.mp4"))
    assert [c.args[2] for c in screenshot.call_args_list] == [5, 6]
    assert code in result and "讲解" in result and "second.jpg" in result


def test_course_gallery_skips_python_comments_in_fenced_code():
    code = "~~~python\n## 注释\nx = 10\n\nprint(x)\n~~~"
    visual = {"frames": [{"url": "/media/vision/one.jpg", "timestamp_ms": 3300}]}
    result = note_service._ensure_illustrated_markdown_has_images(code, "empty", visual)
    assert code in result and result.index("/media/vision/one.jpg") > result.rindex("~~~")


def _make_synthetic_video(target: Path, duration: float = 4.0) -> Path:
    """用本地 FFmpeg 生成带画面与音轨的真实测试 MP4。"""
    ffmpeg = _resolve_media_bin("ffmpeg")
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-f", "lavfi",
        "-i", f"color=c=navy:s=320x240:r=10:d={duration}",
        "-f", "lavfi",
        "-i", f"sine=frequency=440:duration={duration}",
        "-c:v", "libx264",
        "-g", "5",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-shortest",
        str(target),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="ignore")
    assert target.is_file() and target.stat().st_size > 0
    return target


def _make_synthetic_audio(target: Path, duration: float = 3.0) -> Path:
    """用本地 FFmpeg 生成纯音频文件（.mp3 / .wav）。"""
    ffmpeg = _resolve_media_bin("ffmpeg")
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-f", "lavfi",
        "-i", f"sine=frequency=520:duration={duration}",
        str(target),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="ignore")
    assert target.is_file() and target.stat().st_size > 0
    return target


# ---------------------------------------------------------------------------
# 1. LocalDownloader 测试
# ---------------------------------------------------------------------------


def test_resolve_media_bin_prefers_env_path(tmp_path, monkeypatch):
    fake_bin = tmp_path / "custom_ffmpeg"
    fake_bin.mkdir()
    exe_ext = ".exe" if ld_mod.sys.platform == "win32" else ""
    ffmpeg_file = fake_bin / f"ffmpeg{exe_ext}"
    ffprobe_file = fake_bin / f"ffprobe{exe_ext}"
    ffmpeg_file.write_bytes(b"stub")
    ffprobe_file.write_bytes(b"stub")

    # 指向目录
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(fake_bin))
    assert Path(_resolve_media_bin("ffmpeg")) == ffmpeg_file
    assert Path(_resolve_media_bin("ffprobe")) == ffprobe_file

    # 指向 ffmpeg 可执行文件时，ffprobe 也能从同目录解析
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(ffmpeg_file))
    assert Path(_resolve_media_bin("ffmpeg")) == ffmpeg_file
    assert Path(_resolve_media_bin("ffprobe")) == ffprobe_file


def test_local_downloader_uploads_video_resolution_and_cover_graceful(tmp_path, monkeypatch):
    monkeypatch.setattr(ld_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))

    uploads_dir = tmp_path / "uploads"
    video_file = _make_synthetic_video(uploads_dir / "a1b2c3d4_course_demo.mp4", duration=3.0)
    out_dir = tmp_path / "work_out"

    saved_covers = []

    def _fake_save_cover(path: str, subfolder: str = "cover") -> str:
        assert Path(path).is_file()
        saved_covers.append(path)
        return f"/static/{subfolder}/{Path(path).name}"

    monkeypatch.setattr(ld_mod, "save_cover_to_static", _fake_save_cover)

    dl = LocalDownloader()
    result = dl.download("/uploads/a1b2c3d4_course_demo.mp4", output_dir=str(out_dir))

    assert result.platform == "local"
    assert result.title == "course_demo"
    assert result.video_id == "a1b2c3d4_course_demo"
    assert result.video_path == str(video_file.resolve())
    assert Path(result.file_path).is_file()
    assert Path(result.file_path).parent.resolve() == out_dir.resolve()
    assert result.duration > 2.0
    assert result.cover_url is not None and result.cover_url.startswith("/static/cover/")
    assert len(saved_covers) == 1
    # 不污染原 uploads 目录
    assert list(uploads_dir.iterdir()) == [video_file]

    # 封面提取失败时优雅降级为 cover_url=None 而非抛错
    monkeypatch.setattr(dl, "extract_cover", Mock(side_effect=RuntimeError("no video frame")))
    result_no_cover = dl.download("/uploads/a1b2c3d4_course_demo.mp4", output_dir=str(out_dir))
    assert result_no_cover.cover_url is None
    assert result_no_cover.video_path == str(video_file.resolve())


def test_local_downloader_media_video_with_section_trim(tmp_path, monkeypatch):
    monkeypatch.setattr(ld_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))
    monkeypatch.setattr(ld_mod, "save_cover_to_static", lambda p, subfolder="cover": f"/static/{subfolder}/{Path(p).name}")

    media_root = Path(get_data_dir())
    video_file = _make_synthetic_video(media_root / "downloads" / "lesson_01.mp4", duration=5.0)
    out_dir = tmp_path / "trim_out"

    dl = LocalDownloader()

    # download_video 也支持 section 截取与 skip_download 签名
    no_trim_path = dl.download_video("/media/downloads/lesson_01.mp4", output_dir=str(out_dir), skip_download=True, section="00:01-00:03")
    assert Path(no_trim_path).resolve() == video_file.resolve()

    trimmed_video_str = dl.download_video("/media/downloads/lesson_01.mp4", output_dir=str(out_dir), section="00:01-00:03")
    trimmed_video = Path(trimmed_video_str)
    assert trimmed_video.is_file()
    assert trimmed_video.parent.resolve() == out_dir.resolve()
    assert trimmed_video.resolve() != video_file.resolve()
    trimmed_dur = dl.probe_duration(trimmed_video)
    assert 1.2 <= trimmed_dur <= 3.0

    # download() 带 section 时应返回截取后的 video_path 与缩短后的时长
    result = dl.download("/media/downloads/lesson_01.mp4", output_dir=str(out_dir), section="00:01-00:03")
    assert Path(result.video_path).resolve() == trimmed_video.resolve()
    assert Path(result.file_path).is_file()
    assert Path(result.file_path).suffix == ".mp3"
    assert 1.2 <= result.duration <= 3.0


@pytest.mark.parametrize("style", ["skill", "tutorial", "exam_sprint"])
def test_local_visual_course_without_audio_uses_visual_results_and_no_asr(tmp_path, monkeypatch, style):
    from types import SimpleNamespace
    from app.gpt.universal_gpt import UniversalGPT
    from app.services import note, visual_analysis

    monkeypatch.setattr(ld_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "files"))
    monkeypatch.setattr(note, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(ld_mod, "save_cover_to_static", lambda _: None)
    source = _make_synthetic_video(tmp_path / "uploads" / "lecture.mp4", duration=1.5)
    silent = source.with_name("silent.mp4")
    subprocess.run([_resolve_media_bin("ffmpeg"), "-loglevel", "error", "-i", str(source),
                    "-an", "-c:v", "copy", str(silent)], check=True)
    generator = note.NoteGenerator.__new__(note.NoteGenerator)
    generator.transcriber_type = "funasr"
    generator.transcriber = Mock()
    generator.video_img_urls = []
    generator.video_path = None
    generator._update_status = Mock()
    generator._save_metadata = Mock()
    downloader = LocalDownloader()
    downloader.download_subtitles = Mock(return_value=None)
    downloader.convert_to_mp3 = Mock(side_effect=AssertionError("extra audio encoding"))
    generator._get_downloader = Mock(return_value=downloader)
    gpt = UniversalGPT(Mock(), model="test")
    completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="# 画面笔记"))])
    gpt._chat_completion_create = Mock(return_value=completion)
    generator._get_gpt = Mock(return_value=gpt)
    monkeypatch.setattr(visual_analysis, "configuration", lambda: {})
    analyze = Mock(return_value={"markdown": "仅画面可见 print(total)", "frames": []})
    monkeypatch.setattr(visual_analysis, "analyze", analyze)
    result = generator.generate("/uploads/silent.mp4", "local", task_id="silent-test",
                                style=style, image_recognition=True)
    assert result is not None and "画面笔记" in result.markdown
    assert result.transcript.segments == [] and result.transcript.full_text == ""
    assert analyze.call_args.args[0].resolve() == silent.resolve()
    assert analyze.call_args.kwargs["course_detail"] is True
    assert "print(total)" in gpt._chat_completion_create.call_args.args[0][0]["content"]
    assert "未识别到语音" in gpt._chat_completion_create.call_args.args[0][0]["content"]
    generator.transcriber.transcript.assert_not_called()
    downloader.download_subtitles.assert_called_once()
    downloader.convert_to_mp3.assert_not_called()


def test_local_downloader_direct_path_inside_allowed_roots_and_traversal_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(ld_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))

    uploads_dir = tmp_path / "uploads"
    allowed_file = _make_synthetic_audio(uploads_dir / "voice_note.mp3", duration=1.5)

    # 在允许根目录之外创建同名文件，验证禁止越权访问
    secret_file = tmp_path / "secret.mp4"
    secret_file.write_bytes(b"secret")

    dl = LocalDownloader()

    # 直接路径在 uploads 根目录内：允许
    resolved = dl.resolve_local_path(str(allowed_file))
    assert resolved == allowed_file.resolve()

    # 越权路径与各类目录穿越：全部拒绝
    bad_inputs = [
        "/uploads/../secret.mp4",
        "/uploads/sub/../../secret.mp4",
        "/uploads/%2e%2e/secret.mp4",
        "/uploads/..\\secret.mp4",
        "/media/../secret.mp4",
        "/media/../../etc/passwd",
        "/uploads/",
        "/media/",
        str(secret_file),
        "https://example.com/video.mp4",
    ]
    for bad in bad_inputs:
        with pytest.raises(ValueError, match="不允许|非法|不在允许|不能为空|仅支持"):
            dl.resolve_local_path(bad)


def test_local_downloader_audio_only_skips_cover_and_supports_section(tmp_path, monkeypatch):
    monkeypatch.setattr(ld_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))

    uploads_dir = tmp_path / "uploads"
    audio_file = _make_synthetic_audio(uploads_dir / "podcast_ep1.wav", duration=4.0)
    out_dir = tmp_path / "audio_out"

    dl = LocalDownloader()
    cover_mock = Mock(side_effect=AssertionError("纯音频绝不应调用 extract_cover"))
    monkeypatch.setattr(dl, "extract_cover", cover_mock)

    # 无 section：直接返回原音频路径，不崩溃，cover_url=None, video_path=None
    res_full = dl.download("/uploads/podcast_ep1.wav", output_dir=str(out_dir))
    assert Path(res_full.file_path).resolve() == audio_file.resolve()
    assert res_full.cover_url is None
    assert res_full.video_path is None
    assert res_full.duration >= 3.5
    cover_mock.assert_not_called()

    # 带 section：截取为 mp3 输出到 output_dir
    res_trimmed = dl.download("/uploads/podcast_ep1.wav", output_dir=str(out_dir), section="00:01-00:02.5")
    assert Path(res_trimmed.file_path).is_file()
    assert Path(res_trimmed.file_path).suffix == ".mp3"
    assert Path(res_trimmed.file_path).parent.resolve() == out_dir.resolve()
    assert res_trimmed.cover_url is None
    assert res_trimmed.video_path is None
    assert 1.0 <= res_trimmed.duration <= 2.2
    cover_mock.assert_not_called()

    # skip_download=True：仅探测元信息，不调用转码
    res_skip = dl.download("/uploads/podcast_ep1.wav", output_dir=str(out_dir), skip_download=True)
    assert Path(res_skip.file_path).resolve() == audio_file.resolve()
    assert res_skip.video_path is None
    assert res_skip.duration >= 3.5


# ---------------------------------------------------------------------------
# 2. POST /api/upload 与 VideoRequest(platform="local") 测试
# ---------------------------------------------------------------------------


def test_upload_endpoint_sanitizes_streams_and_validates_suffix(tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(note_router, "UPLOAD_DIR", str(upload_dir))

    app = FastAPI()
    app.include_router(note_router.router, prefix="/api")
    client = TestClient(app)

    # 1.2 MB 负载验证分块流式写入 + 路径分隔符清洗 + 8 位 uuid 前缀
    payload = b"A" * (1024 * 1024 + 256 * 1024)
    resp = client.post(
        "/api/upload",
        files={"file": ("../../dir\\my lecture:01.MP4", payload, "video/mp4")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0, body
    data = body["data"]
    assert data["original_name"] == "my lecture:01.MP4"
    assert data["size"] == len(payload)
    assert re.fullmatch(r"[0-9a-f]{8}_[A-Za-z0-9_.-]+\.mp4", data["filename"])
    assert data["url"] == f"/uploads/{data['filename']}"
    saved = upload_dir / data["filename"]
    assert saved.is_file()
    assert saved.stat().st_size == len(payload)

    # 纯音频后缀与特殊 URL 字符（#/%）清洗放行
    audio_resp = client.post(
        "/api/upload",
        files={"file": ("录音#1 100%完整.m4a", b"fake-m4a", "audio/mp4")},
    )
    assert audio_resp.json()["code"] == 0
    audio_fname = audio_resp.json()["data"]["filename"]
    assert audio_fname.endswith(".m4a")
    assert "#" not in audio_fname and "%" not in audio_fname

    # 非法后缀拦截（不落盘）
    before_files = set(upload_dir.iterdir())
    for bad_name in ("malware.exe", "script.py", "page.html", "readme.txt", "no_ext"):
        bad_resp = client.post(
            "/api/upload",
            files={"file": (bad_name, b"bad", "application/octet-stream")},
        )
        assert bad_resp.json()["code"] == 400
    assert set(upload_dir.iterdir()) == before_files


def test_video_request_local_platform_validation():
    req_uploads = note_router.VideoRequest(
        video_url="/uploads/a1b2c3d4_demo.mp4",
        platform="local",
        quality="medium",
        model_name="deepseek-v4.1-flash",
        provider_id="deepseek",
    )
    assert req_uploads.platform == "local"
    assert req_uploads.video_url == "/uploads/a1b2c3d4_demo.mp4"

    req_media = note_router.VideoRequest(
        video_url="/media/downloads/course.mkv",
        platform="local",
        quality="medium",
        model_name="deepseek-v4.1-flash",
        provider_id="deepseek",
        section="00:10-01:20",
    )
    assert req_media.platform == "local"
    assert req_media.video_url == "/media/downloads/course.mkv"
    assert req_media.section == "00:10-01:20"

    # 省略 platform 时 /media/ 自动识别为 local
    req_inferred = note_router.VideoRequest(
        video_url="/media/audio.mp3",
        image_recognition=True, screenshot=True, video_understanding=True,
        platform="",
        quality="fast",
        model_name="deepseek-v4.1-flash",
        provider_id="deepseek",
    )
    assert req_inferred.platform == "local"
    assert not req_inferred.image_recognition and not req_inferred.screenshot and not req_inferred.video_understanding

    # 路径穿越与远程 URL 在 local 模式下必须被拒绝
    bad_local_urls = [
        "/uploads/../secret.mp4",
        "/media/downloads/../../secret.mp4",
        "/uploads/%2e%2e/secret.mp4",
        "/uploads/..\\secret.mp4",
        "/uploads/",
        "../secret.mp4",
        "https://www.bilibili.com/video/BV1DMxj6wEEN",
    ]
    for bad_url in bad_local_urls:
        with pytest.raises(ValidationError):
            note_router.VideoRequest(
                video_url=bad_url,
                platform="local",
                quality="medium",
                model_name="deepseek-v4.1-flash",
                provider_id="deepseek",
            )


# ---------------------------------------------------------------------------
# 3. 一键「换风格重写」服务与 POST /api/notes/{task_id}/rewrite 测试
# ---------------------------------------------------------------------------


def test_rewrite_note_endpoint_reuses_transcript_and_vision_and_reindexes(tmp_path, monkeypatch):
    task_id = "rewrite-task-001"
    note_dir = tmp_path / "note_results"
    note_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))

    # 写入原始笔记 JSON 与 request 快照
    original_note = {
        "markdown": "> 来源链接：https://www.bilibili.com/video/BV1xx411c7mD\n\n## 旧笔记",
        "transcript": {
            "language": "zh",
            "full_text": "今天我们讲解反向传播算法的链式求导过程。",
            "segments": [
                {"start": 0.0, "end": 5.0, "text": "今天我们讲解反向传播算法的链式求导过程。"},
                {"start": 5.0, "end": 12.0, "text": "梯度从输出层逐层传回隐藏层。"},
            ],
        },
        "audio_meta": {
            "title": "深度学习反向传播精讲",
            "raw_info": {"tags": ["深度学习", "反向传播"]},
        },
    }
    (note_dir / f"{task_id}.json").write_text(json.dumps(original_note, ensure_ascii=False), encoding="utf-8")
    (note_dir / f"{task_id}.request.json").write_text(
        json.dumps({
            "video_url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "provider_id": "prov-orig",
            "model_name": "orig-model",
        }),
        encoding="utf-8",
    )

    # 写入已完成的画面识别结果（keyframes）
    vision_dir = Path(get_data_dir()) / "vision" / task_id
    vision_dir.mkdir(parents=True, exist_ok=True)
    (vision_dir / "result.json").write_text(
        json.dumps(
            {
                "status": "done",
                "mode": "keyframes",
                "markdown": "## 画面识别\n\n### 00:05\n\n![关键帧](/media/vision/rewrite-task-001/frames/kf-0001.jpg)\n\n**屏幕文字**\n\n- ∂L/∂W = ∂L/∂y · ∂y/∂W",
                "frames": [
                    {
                        "timestamp_label": "00:05",
                        "url": "/media/vision/rewrite-task-001/frames/kf-0001.jpg",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 确保绝不触发下载或转写
    monkeypatch.setattr(
        note_service.NoteGenerator,
        "__init__",
        Mock(side_effect=AssertionError("重写绝不应初始化转写器")),
    )
    monkeypatch.setattr(
        note_service.ProviderService,
        "get_provider_by_id",
        staticmethod(lambda pid: {"id": pid, "enabled": 1, "api_key": "k-test", "base_url": "https://example.com/v1", "type": "custom", "name": "Test"}),
    )

    captured_sources = []
    captured_gpt_args = []

    class FakeGPT:
        def summarize(self, source):
            captured_sources.append(source)
            return "```markdown\n## 学术版反向传播推导\n\n结合公式 $\\partial L / \\partial W$。\n\n## AI 总结\n\n核心在于链式法则。\n```"

    def _fake_get_gpt(self, model_name, provider_id):
        captured_gpt_args.append((provider_id, model_name))
        return FakeGPT()

    monkeypatch.setattr(note_service.NoteGenerator, "_get_gpt", _fake_get_gpt)

    indexed_tasks = []

    class FakeVectorStore:
        def index_task(self, tid: str):
            indexed_tasks.append(tid)

    monkeypatch.setattr("app.services.vector_store.VectorStoreManager", FakeVectorStore)
    monkeypatch.setattr(
        library_router.library_dao,
        "get_note",
        lambda tid: {"id": tid, "status": "SUCCESS"} if tid == task_id else None,
    )

    app = FastAPI()
    app.include_router(library_router.router, prefix="/api")
    client = TestClient(app)

    # 1) 正常重写（携带视觉分析，自动复用 .request.json 模型）
    resp = client.post(
        f"/api/notes/{task_id}/rewrite",
        json={"style": "academic", "include_visual": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0, body
    assert body["msg"] == "已按新风格重写笔记"
    assert body["data"]["style"] == "academic"
    assert body["data"]["markdown"].startswith("> 来源链接：https://www.bilibili.com/video/BV1xx411c7mD")
    assert "## 学术版反向传播推导" in body["data"]["markdown"]
    assert "```markdown" not in body["data"]["markdown"]

    # 核验 GPT 调用参数：复用转写 + 视觉素材 + toc/summary
    assert captured_gpt_args == [("prov-orig", "orig-model")]
    src = captured_sources[0]
    assert src.style == "academic"
    assert src._format == ["toc", "summary"]
    assert len(src.segment) == 2
    assert "反向传播" in src.segment[0].text
    assert src.extras is not None
    assert "∂L/∂W" in src.extras
    assert "/media/vision/rewrite-task-001/frames/kf-0001.jpg" in src.extras

    # 核验持久化文件与 ChromaDB 向量索引刷新
    updated_json = json.loads((note_dir / f"{task_id}.json").read_text(encoding="utf-8"))
    assert updated_json["style"] == "academic"
    assert updated_json["markdown"] == body["data"]["markdown"]
    assert (note_dir / f"{task_id}_markdown.md").read_text(encoding="utf-8") == body["data"]["markdown"]
    assert indexed_tasks == [task_id]

    # 2) include_visual=False 不拼接视觉 extras，且显式 provider_id/model_name 覆盖快照
    resp2 = client.post(
        f"/api/notes/{task_id}/rewrite",
        json={
            "style": "xiaohongshu",
            "provider_id": "prov-explicit",
            "model_name": "model-explicit",
            "include_visual": False,
        },
    )
    assert resp2.json()["code"] == 0
    assert captured_gpt_args[-1] == ("prov-explicit", "model-explicit")
    assert captured_sources[-1].extras is None
    assert captured_sources[-1].style == "xiaohongshu"

    # 3) 不存在的笔记返回 404；空风格返回 400
    resp_404 = client.post("/api/notes/non-existent/rewrite", json={"style": "academic"})
    assert resp_404.json()["code"] == 404

    resp_400 = client.post(f"/api/notes/{task_id}/rewrite", json={"style": "   "})
    assert resp_400.json()["code"] == 400


def test_rewrite_fallback_prefers_deepseek_flash_and_rejects_missing_transcript(tmp_path, monkeypatch):
    task_id = "rewrite-fallback-002"
    note_dir = tmp_path / "note_results"
    note_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))

    # 缺少 transcript segments 应抛 ValueError
    (note_dir / f"{task_id}.json").write_text(
        json.dumps({"markdown": "## 空转写", "transcript": {"segments": []}, "audio_meta": {"title": "无转写"}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="转写"):
        note_service.rewrite_note_with_style(task_id, style="minimal")

    # 补上转写（无 .request.json），验证模型兜底优先选择 deepseek-v4.1-flash
    (note_dir / f"{task_id}.json").write_text(
        json.dumps({
            "markdown": "> 来源链接：/uploads/abc_local.mp4\n\n## 旧版",
            "transcript": {"segments": [{"start": 0.0, "end": 3.0, "text": "核心结论在这里。"}]},
            "audio_meta": {"title": "本地课程"},
        }),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        note_service.ProviderService,
        "get_all_providers",
        staticmethod(lambda: [
            {"id": "p-openai", "enabled": 1, "api_key": "k1"},
            {"id": "p-ds", "enabled": 1, "api_key": "k2"},
        ]),
    )
    monkeypatch.setattr(
        "app.services.model.ModelService.get_all_models",
        staticmethod(lambda: [
            {"id": 1, "provider_id": "p-openai", "model_name": "gpt-4o-mini"},
            {"id": 2, "provider_id": "p-ds", "model_name": "deepseek-v4.1-flash"},
        ]),
    )

    # 同时验证 agent-clips 模式视觉结果也能自动并入重写 extras
    agent_dir = Path(get_data_dir()) / "vision" / task_id / "agent-clips"
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "result.json").write_text(
        json.dumps({"status": "done", "mode": "agent-clips", "markdown": "## 画面识别\n\n### 00:01–00:03\n\n**画面事实**\n\n- 展示算法复杂度对比表"}),
        encoding="utf-8",
    )

    picked = []
    captured = []

    class StubGPT:
        def summarize(self, source):
            captured.append(source)
            return "## 极简版笔记\n\n- 核心结论"

    monkeypatch.setattr(
        note_service.NoteGenerator,
        "_get_gpt",
        lambda self, model_name, provider_id: (picked.append((provider_id, model_name)), StubGPT())[1],
    )
    monkeypatch.setattr("app.services.vector_store.VectorStoreManager", lambda: Mock(index_task=Mock()))

    res = note_service.rewrite_note_with_style(task_id, style="minimal", include_visual=True)
    assert picked == [("p-ds", "deepseek-v4.1-flash")]
    assert res["style"] == "minimal"
    assert res["markdown"].startswith("> 来源链接：/uploads/abc_local.mp4")
    assert "## 极简版笔记" in res["markdown"]
    assert captured[0].extras is not None and "算法复杂度对比表" in captured[0].extras


def test_batch_rewrite_by_group_folder_and_note_ids(tmp_path, monkeypatch):
    note_dir = tmp_path / "note_results"
    note_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setattr(library_router.library_dao, "NOTE_OUTPUT_DIR", note_dir)
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path / "shizhi_root"))
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(tmp_path / "note_styles.json"))

    # 重置模块级批次状态，确保测试隔离
    library_router._rewrite_batch[:] = []
    library_router._rewrite_batch_meta.update(style="", style_label="", group_id=None, group_name="")

    group_id = "grp_pcb_course"
    tasks_db = {
        "ep-1": {"id": "ep-1", "title": "P1 原理图基础", "status": "SUCCESS", "group_id": group_id, "version_count": 1},
        "ep-2": {"id": "ep-2", "title": "P2 PCB模块化布局", "status": "SUCCESS", "group_id": group_id, "version_count": 1},
        "ep-3": {"id": "ep-3", "title": "P3 正在识别中的分集", "status": "VISUAL_ANALYZING", "group_id": group_id, "version_count": 1},
    }
    for tid in ("ep-1", "ep-2"):
        (note_dir / f"{tid}.json").write_text(
            json.dumps({
                "markdown": f"> 来源链接：https://www.bilibili.com/video/BV1test?p={tid[-1]}\n\n## 原始课程笔记 {tid}",
                "style": "skill",
                "transcript": {"segments": [{"start": 0.0, "end": 4.0, "text": f"{tid} 讲解铺铜与过孔参数。"}]},
                "audio_meta": {"title": tasks_db[tid]["title"]},
            }, ensure_ascii=False),
            encoding="utf-8",
        )

    monkeypatch.setattr(
        library_router.library_dao,
        "list_groups",
        lambda: [{"id": group_id, "name": "嘉立创EDA大师篇", "order": 1, "count": 3}],
    )
    monkeypatch.setattr(
        library_router.library_dao,
        "list_notes",
        lambda q=None, grp=None, status=None, page=1, page_size=50: (
            # 模拟真实 list_notes 按 created_at DESC 返回
            [tasks_db["ep-3"], tasks_db["ep-2"], tasks_db["ep-1"]] if grp == group_id and page == 1 else [],
            3 if grp == group_id else 0,
        ),
    )
    monkeypatch.setattr(
        library_router.library_dao,
        "get_note_metadata",
        lambda tid: tasks_db.get(tid),
    )
    monkeypatch.setattr(
        library_router.library_dao,
        "get_batch_metadata",
        lambda ids: {i: tasks_db[i] for i in ids if i in tasks_db},
    )
    monkeypatch.setattr(
        library_router.library_dao,
        "set_version_count",
        lambda tid, cnt: tasks_db[tid].__setitem__("version_count", cnt),
    )
    monkeypatch.setattr("app.services.vector_store.refresh_index", lambda tid: None)

    llm_calls = []

    class StubBatchGPT:
        def summarize(self, source):
            llm_calls.append((source.title, source.style))
            return f"## [{source.style}] {source.title}\n\n改写后的核心要点。"

    monkeypatch.setattr(
        note_service.NoteGenerator,
        "_get_gpt",
        lambda self, model_name, provider_id: StubBatchGPT(),
    )

    app = FastAPI()
    app.include_router(library_router.router, prefix="/api")
    client = TestClient(app)

    # 1) 非法校验：未知文件夹 404，未知风格 400
    assert client.post("/api/notes/batch-rewrite", json={"style": "academic", "group_id": "no-such-folder"}).json()["code"] == 404
    assert client.post("/api/notes/batch-rewrite", json={"style": "invalid_xyz_style", "group_id": group_id}).json()["code"] == 400

    # 2) 按整个文件夹批量转为 academic：ep-1/ep-2 成功生成新版本，未完成的 ep-3 自动 skipped
    r1 = client.post(
        "/api/notes/batch-rewrite",
        json={"style": "academic", "group_id": group_id, "provider_id": "agy", "model_name": "gemini-4-neon-medium"},
    ).json()
    assert r1["code"] == 0, r1

    st1 = client.get("/api/notes/batch-rewrite").json()["data"]
    assert st1["group_id"] == group_id
    assert st1["group_name"] == "嘉立创EDA大师篇"
    assert st1["style"] == "academic"
    by_id = {it["id"]: it for it in st1["items"]}
    # 顺序已翻转为正序 ep-1 -> ep-2 -> ep-3
    assert [it["id"] for it in st1["items"]] == ["ep-1", "ep-2", "ep-3"]
    assert by_id["ep-1"]["status"] == "done" and by_id["ep-1"]["reused"] is False
    assert by_id["ep-2"]["status"] == "done" and by_id["ep-2"]["reused"] is False
    assert by_id["ep-3"]["status"] == "skipped"
    assert len(llm_calls) == 2
    assert tasks_db["ep-1"]["version_count"] == 2 and tasks_db["ep-2"]["version_count"] == 2

    # 3) 整夹切回已有风格 skill（force_regenerate=False）：0 次大模型调用，全部秒切复用！
    llm_calls.clear()
    r2 = client.post("/api/notes/batch-rewrite", json={"style": "skill", "group_id": group_id}).json()
    assert r2["code"] == 0, r2
    st2 = client.get("/api/notes/batch-rewrite").json()["data"]
    assert all(it["reused"] is True for it in st2["items"] if it["status"] == "done")
    assert llm_calls == []
    ep1_saved = json.loads((note_dir / "ep-1.json").read_text(encoding="utf-8"))
    assert ep1_saved["style"] == "skill"

    # 4) 指定 note_ids + force_regenerate=True：强制重调大模型覆盖已有 academic 版本，版本总数仍为 2
    r3 = client.post(
        "/api/notes/batch-rewrite",
        json={"style": "academic", "note_ids": ["ep-1"], "force_regenerate": True, "provider_id": "agy", "model_name": "gemini-4-neon-medium"},
    ).json()
    assert r3["code"] == 0, r3
    st3 = client.get("/api/notes/batch-rewrite").json()["data"]
    assert len(st3["items"]) == 1 and st3["items"][0]["status"] == "done" and st3["items"][0]["reused"] is False
    assert len(llm_calls) == 1
    assert tasks_db["ep-1"]["version_count"] == 2

    # 5) 批量转换进行中时拒绝重复提交（409）、拒绝删除正在转换的笔记（409），并支持取消 queued 项
    library_router._rewrite_batch[:] = [
        {"id": "ep-1", "title": "P1", "status": "running", "style": "academic"},
        {"id": "ep-2", "title": "P2", "status": "queued", "style": "academic"},
    ]
    assert client.post("/api/notes/batch-rewrite", json={"style": "skill", "note_ids": ["ep-1"]}).json()["code"] == 409
    assert client.delete("/api/notes/ep-1").json()["code"] == 409
    cancel_resp = client.delete("/api/notes/batch-rewrite").json()
    assert cancel_resp["code"] == 0 and cancel_resp["data"]["cancelled"] == 1
    assert library_router._rewrite_batch[1]["status"] == "skipped"
    library_router._rewrite_batch[:] = []
