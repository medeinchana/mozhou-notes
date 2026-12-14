import asyncio
import json
import re
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image, ImageDraw
import pytest
from fastapi import BackgroundTasks

from app.routers import library as library_router
from app.routers import note as note_router
from app.services import note as note_service
from app.services import vector_store
from app.services import visual_analysis as visual
from app.services import visual_scout
from app.services.visual_config_manager import VisualConfigManager


def _make_image(path: Path, *, kind: str, seed: int = 0) -> Path:
    """生成用于本地视觉管线单元测试的真实图像文件。"""
    w, h = 640, 360
    if kind == "blank":
        arr = np.full((h, w, 3), 5, dtype=np.uint8)
        im = Image.fromarray(arr)
    elif kind == "blur":
        x = np.linspace(0, 255, w, dtype=np.float32)
        grad = np.tile(x, (h, 1))
        arr = np.stack([grad, grad * 0.8, grad * 0.6], axis=-1).astype(np.uint8)
        im = Image.fromarray(arr)
    elif kind == "slide":
        # 高对比度 PPT/代码式密集文字与网格线
        im = Image.new("RGB", (w, h), (245, 248, 252))
        draw = ImageDraw.Draw(im)
        offset = (seed % 5) * 18
        for y in range(20 + offset, h - 20, 22):
            draw.rectangle([28, y, w - 28, y + 6], fill=(20 + (seed * 25) % 80, 30, 50))
            for x in range(40, w - 40, 28):
                draw.line([(x, y), (x + 12, y + 10)], fill=(15, 20, 30), width=2)
    elif kind == "talking_head":
        # 典型纯口播帧：柔和深色背景（非人脸区几乎无文字边缘）+ 中心清晰人脸特征（避免被误判为模糊或空白帧）
        im = Image.new("RGB", (w, h), (38, 44, 54))
        draw = ImageDraw.Draw(im)
        draw.ellipse([235, 90, 405, 270], fill=(225, 185, 160), outline=(90, 65, 50), width=3)
        # 仅在人脸框内部绘制清晰五官边缘，使整帧清晰但非人脸区域边缘密度极低
        draw.ellipse([272, 145, 302, 165], fill=(25, 25, 30))
        draw.ellipse([338, 145, 368, 165], fill=(25, 25, 30))
        draw.line([(295, 220), (345, 220)], fill=(120, 40, 45), width=4)
        for dy in range(105, 255, 10):
            draw.line([(260, dy), (380, dy)], fill=(180, 140, 120), width=1)
    else:
        rng = np.random.default_rng(seed + 42)
        arr = rng.integers(0, 255, size=(h, w, 3), dtype=np.uint8)
        im = Image.fromarray(arr)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="JPEG", quality=92)
    return path


def _fake_chat_response(text: str):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


@pytest.fixture
def environment(monkeypatch, tmp_path):
    monkeypatch.setattr(visual, "get_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(vector_store, "get_data_dir", lambda: str(tmp_path))

    cfg_path = tmp_path / "visual.json"
    monkeypatch.setattr(
        visual,
        "VisualConfigManager",
        lambda: VisualConfigManager(filepath=cfg_path),
    )
    monkeypatch.setattr(
        VisualConfigManager,
        "resolve_vision_endpoint",
        lambda self: {
            "provider_id": "deepseek",
            "model_name": "deepseek-v4.1-flash",
            "api_key": "private-test-key",
            "base_url": "https://api.example.invalid/v1",
            "provider_name": "DeepSeek",
            "provider_type": "custom",
            "source": "auto",
        },
    )
    monkeypatch.setattr(
        VisualConfigManager,
        "get_longcat_api_key",
        lambda self: ("private-longcat-key", "config"),
    )
    monkeypatch.setattr(visual_scout, "find_media_tool", lambda name: f"/usr/bin/{name}")

    video = tmp_path / "video.mp4"
    video.write_bytes(b"video-bytes-v1")

    def fake_scout(video_path: Path, output_dir: Path, **kwargs):
        frames_dir = output_dir / "frames"
        sheets_dir = output_dir / "sheets"
        frames_dir.mkdir(parents=True, exist_ok=True)
        sheets_dir.mkdir(parents=True, exist_ok=True)
        frame1 = _make_image(frames_dir / "kf-0001-000001000.jpg", kind="slide", seed=1)
        frame2 = _make_image(frames_dir / "kf-0002-000015000.jpg", kind="slide", seed=2)
        frames = [
            {
                "id": "kf-0001",
                "index": 1,
                "timestamp_ms": 1000,
                "timestamp_seconds": 1.0,
                "timestamp_label": "00:01",
                "path": str(frame1),
                "rel_path": "frames/kf-0001-000001000.jpg",
                "sharpness": 500.0,
                "face_area_ratio": 0.0,
                "non_face_edge_density": 0.25,
                "is_talking_head": False,
                "priority_score": 4.2,
            },
            {
                "id": "kf-0002",
                "index": 2,
                "timestamp_ms": 15000,
                "timestamp_seconds": 15.0,
                "timestamp_label": "00:15",
                "path": str(frame2),
                "rel_path": "frames/kf-0002-000015000.jpg",
                "sharpness": 520.0,
                "face_area_ratio": 0.0,
                "non_face_edge_density": 0.28,
                "is_talking_head": False,
                "priority_score": 4.5,
            },
        ]
        sheets = visual_scout.build_contact_sheets(frames, sheets_dir, output_dir)
        return {
            "duration_seconds": 30.0,
            "candidate_count": 6,
            "selected_count": 2,
            "sheet_count": len(sheets),
            "max_frames": 12,
            "yunet_used": False,
            "cv2_used": False,
            "stats": {
                "blank_dropped": 1,
                "blur_dropped": 1,
                "static_dropped": 2,
                "talking_head_downweighted": 0,
            },
            "frames": frames,
            "sheets": sheets,
        }

    scout_mock = Mock(side_effect=fake_scout)
    monkeypatch.setattr(visual_scout, "scout_video", scout_mock)

    captured_calls = []

    def fake_create_chat(client, **params):
        captured_calls.append(params)
        payload = {
            "notes": [
                {
                    "index": 1,
                    "timestamp_ms": 1000,
                    "visible_facts": ["屏幕显示电路图"],
                    "screen_text": ["电阻 R = U / I"],
                    "actions": ["光标指向串联支路"],
                    "shot_notes": ["PPT 全屏展示"],
                    "inferences": [],
                },
                {
                    "index": 2,
                    "timestamp_ms": 15000,
                    "visible_facts": ["代码编辑器展示 Python 函数"],
                    "screen_text": ["def solve(x): return x ** 2"],
                    "actions": ["运行单元测试"],
                    "shot_notes": ["IDE 界面"],
                    "inferences": [],
                },
            ]
        }
        return _fake_chat_response(json.dumps(payload, ensure_ascii=False))

    chat_mock = Mock(side_effect=fake_create_chat)
    monkeypatch.setattr(visual, "build_openai_client", lambda **kw: SimpleNamespace(kw=kw))
    monkeypatch.setattr(visual, "create_chat_completion", chat_mock)
    return video, scout_mock, chat_mock, captured_calls


# ---------------------------------------------------------------------------
# 1. VisualConfigManager 与 configuration() 契约测试
# ---------------------------------------------------------------------------

def test_visual_config_manager_prefers_deepseek_flash_and_key_priority(monkeypatch, tmp_path):
    from app.services import model as model_svc
    from app.services import provider as provider_svc

    monkeypatch.setattr(
        provider_svc.ProviderService,
        "get_all_providers",
        staticmethod(
            lambda: [
                {"id": "p1", "name": "OpenAI", "enabled": 1, "api_key": "k-openai", "base_url": "https://api.openai.com/v1", "type": "built-in"},
                {"id": "p2", "name": "DeepSeek", "enabled": 1, "api_key": "k-ds", "base_url": "https://api.deepseek.com/v1", "type": "built-in"},
            ]
        ),
    )
    monkeypatch.setattr(
        model_svc.ModelService,
        "get_all_models",
        staticmethod(
            lambda: [
                {"id": 1, "provider_id": "p1", "model_name": "gpt-4o-mini"},
                {"id": 2, "provider_id": "p2", "model_name": "deepseek-v4.1-flash"},
            ]
        ),
    )
    monkeypatch.delenv("LONGCAT_API_KEY", raising=False)
    monkeypatch.setattr("app.services.visual_config_manager._read_windows_hkcu_env", lambda _: "")

    mgr = VisualConfigManager(filepath=tmp_path / "visual.json")
    endpoint = mgr.resolve_vision_endpoint()
    assert endpoint["provider_id"] == "p2"
    assert endpoint["model_name"] == "deepseek-v4.1-flash"
    assert mgr.get_longcat_api_key() == ("", "none")

    # 环境变量回退
    monkeypatch.setenv("LONGCAT_API_KEY", "env-lc-secret")
    assert mgr.get_longcat_api_key() == ("env-lc-secret", "env")

    # config/visual.json 优先于环境变量，且公开配置绝不泄露原始 Key
    public_cfg = mgr.update_config(longcat_api_key="cfg-lc-secret")
    assert mgr.get_longcat_api_key() == ("cfg-lc-secret", "config")
    assert public_cfg["longcat_configured"] is True
    assert public_cfg["longcat_source"] == "config"
    assert "cfg-lc-secret" not in json.dumps(public_cfg)

    # 清除配置 Key 后退回环境变量
    cleared = mgr.update_config(clear_longcat_key=True)
    assert mgr.get_longcat_api_key() == ("env-lc-secret", "env")
    assert cleared["longcat_source"] == "env"

    # 若无 deepseek-v4.1-flash 则回退到首个启用模型
    monkeypatch.setattr(
        model_svc.ModelService,
        "get_all_models",
        staticmethod(lambda: [{"id": 1, "provider_id": "p1", "model_name": "gpt-4o-mini"}]),
    )
    fallback = mgr.resolve_vision_endpoint()
    assert fallback["provider_id"] == "p1"
    assert fallback["model_name"] == "gpt-4o-mini"


def test_configuration_keyframes_ready_without_longcat_or_external_skill(monkeypatch, tmp_path):
    monkeypatch.setattr(visual_scout, "find_media_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        VisualConfigManager,
        "resolve_vision_endpoint",
        lambda self: {
            "provider_id": "p2",
            "model_name": "deepseek-v4.1-flash",
            "api_key": "k-ds",
            "base_url": "https://api.deepseek.com/v1",
            "provider_name": "DeepSeek",
            "provider_type": "built-in",
            "source": "auto",
        },
    )
    monkeypatch.setattr(VisualConfigManager, "get_longcat_api_key", lambda self: ("", "none"))

    cfg = visual.configuration()
    assert cfg["ready"] is True
    assert cfg["mode_ready"] == {"keyframes": True, "agent-clips": False}
    assert cfg["mode_missing"]["keyframes"] == []
    assert "LONGCAT_API_KEY" in cfg["mode_missing"]["agent-clips"]
    assert cfg["model"] == "deepseek-v4.1-flash"
    assert cfg["max_frames"] == 40
    assert cfg["engine"] == "builtin-scout"
    assert "k-ds" not in json.dumps(cfg)


# ---------------------------------------------------------------------------
# 2. visual_scout 本地去重/去糊/YuNet 人脸降权与 2×2 拼图测试
# ---------------------------------------------------------------------------

def test_screen_edits_survive_static_deduplication():
    # 同一页只多了一行代码或改动了一个小参数框，全图平均差值远小于静帧阈值。
    editor = np.full((360, 640, 3), 30, dtype=np.uint8)
    editor[40:230:16, 35:410:3] = 190
    code = editor.copy()
    code[232:241:2, 58:165:3] = 220
    parameter = code.copy()
    parameter[64:70:2, 457:463:2] = 230
    # 单个数字的变化可能只有两行各改变三个以上像素，其余笔画更细。
    digit = parameter.copy()
    digit[110:116, 500:502] = 210
    digit[110:112, 502:504] = 210
    cursor = digit.copy()
    cursor[232:243, 168] = 255
    candidates = [
        {"timestamp_ms": i * 1000, "metrics": visual_scout.compute_frame_metrics(pixels)}
        for i, pixels in enumerate([editor, editor, code, parameter, digit, cursor])
    ]
    selected, stats = visual_scout.filter_and_select_candidates(candidates, target_frames=5)
    assert [c["timestamp_ms"] for c in selected] == [0, 2000, 3000, 4000]
    assert stats["static_dropped"] == 2


def test_course_candidates_cover_short_demo_without_speech():
    segments = [{"start": 0, "end": 100}, {"start": 108, "end": 3600}]
    times, target = visual_scout.compute_candidate_timestamps(3600, course_detail=True, segments=segments)
    assert any(100 < t < 108 for t in times)
    assert times == sorted(set(times))
    assert len(times) <= 200 and target == 40


def test_focus_keeps_pauses_and_before_after_samples_within_budget():
    segments = [{"start": 0, "end": 100}, {"start": 108, "end": 3600}]
    changes = [0.1, 60.4, 3512.0]
    times, target = visual_scout.compute_candidate_timestamps(
        3600, course_detail=True, segments=segments, changes=changes,
    )
    assert any(100 < t < 108 for t in times)
    assert any(60 <= t < 60.4 for t in times) and 60.4 in times
    assert times == sorted(set(times)) and 0 <= times[0] <= .5 and 3599 <= times[-1] < 3600
    assert len(times) <= 200 and target == 40
    busy, _ = visual_scout.compute_candidate_timestamps(600, changes=list(range(1, 600)))
    baseline, _ = visual_scout.compute_candidate_timestamps(600)
    assert len(busy) <= len(baseline)
    assert (busy[0], busy[-1]) == (baseline[0], baseline[-1])


def test_long_video_scan_filters_before_decoding_and_reports_timeout(monkeypatch, tmp_path):
    monkeypatch.setattr(visual_scout, "find_media_tool", lambda _: "ffmpeg")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=""))
    monkeypatch.setattr(visual_scout.subprocess, "run", run)
    assert visual_scout.detect_scene_timestamps(tmp_path / "long.mp4", duration=1366) == []
    args = run.call_args.args[0]
    assert args[args.index("-discard"):args.index("-i")] == ["-discard", "nokey"]
    assert visual_scout.detect_scene_timestamps(tmp_path / "short.mp4", duration=30) == []
    assert "-discard" not in run.call_args.args[0]
    run.side_effect = subprocess.TimeoutExpired("ffmpeg", 45)
    assert visual_scout.detect_scene_timestamps(tmp_path / "long.mp4", duration=1366) is None


def test_silent_short_edit_between_samples_keeps_source_resolution(tmp_path):
    ffmpeg = visual_scout.find_media_tool("ffmpeg")
    if not ffmpeg or not visual_scout.find_media_tool("ffprobe"):
        pytest.skip("需要 FFmpeg 和 ffprobe")
    video = tmp_path / "silent.mp4"
    # At 2.5–3.5 s a field changes, then reverts before the next regular sample.
    times, _ = visual_scout.compute_candidate_timestamps(48, course_detail=True)
    assert not any(2.5 <= t < 3.5 for t in times)
    subprocess.run([
        ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i",
        "color=0x183443:s=1920x1080:r=4:d=48,drawgrid=width=160:height=90:t=2:c=gray,"
        "drawbox=x=420:y=217:w=41:h=22:c=white:t=fill:enable='gte(t,2.5)*lt(t,3.5)'",
        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", str(video),
    ], check=True, timeout=30)
    scout = visual_scout.scout_video(video, tmp_path / "scout", course_detail=True)
    highlighted = [f for f in scout["frames"] if 2500 <= f["timestamp_ms"] < 3500]
    assert highlighted and highlighted[0]["detail_reason"]
    with Image.open(highlighted[0]["path"]) as image:
        assert image.size == (1920, 1080)
        assert min(image.getpixel((430, 225))) > 230
    assert any(f["timestamp_ms"] >= 3500 for f in scout["frames"])
    assert scout["candidate_count"] <= len(times)
    assert scout["stats"]["change_points"] >= 2


def test_later_sheet_does_not_use_frames_from_an_earlier_batch():
    first, ninth, tenth = [
        {"id": f"kf-{i}", "index": i, "rel_path": f"{i}.jpg", "timestamp_ms": i * 1000}
        for i in (1, 9, 10)
    ]
    raw = {"notes": [{"index": 1, "timestamp_ms": 9900, "screen_text": ["final = 3"]}]}
    notes = visual._parse_sheet_notes(json.dumps(raw), [ninth, tenth], [first, ninth, tenth], "mock")
    assert notes[0]["frame_id"] == "kf-10" and notes[0]["timestamp_ms"] == 10000


def test_visual_scout_filtering_and_2x2_contact_sheet(tmp_path):
    # 自适应帧数缩放与上限
    times_short, max_short = visual_scout.compute_candidate_timestamps(4.0)
    assert 3 <= len(times_short) <= 10 and max_short <= 10
    times_med, max_med = visual_scout.compute_candidate_timestamps(900.0)
    assert 24 <= len(times_med) <= 90 and max_med == 32
    times_long, max_long = visual_scout.compute_candidate_timestamps(7200.0)
    assert len(times_long) <= 90 and max_long == 40

    # 构造 5 帧：黑屏、模糊渐变、PPT 帧 A、与 A 完全重复的静态帧、纯人像口播帧、PPT 帧 B
    p_blank = _make_image(tmp_path / "blank.jpg", kind="blank")
    p_blur = _make_image(tmp_path / "blur.jpg", kind="blur")
    p_slide_a = _make_image(tmp_path / "slide_a.jpg", kind="slide", seed=1)
    p_slide_dup = _make_image(tmp_path / "slide_dup.jpg", kind="slide", seed=1)
    p_face = _make_image(tmp_path / "face.jpg", kind="talking_head")
    p_slide_b = _make_image(tmp_path / "slide_b.jpg", kind="slide", seed=4)

    def _cand(ts_ms: int, path: Path, faces=None):
        arr = np.asarray(Image.open(path).convert("RGB"), dtype=np.uint8)
        return {
            "timestamp_ms": ts_ms,
            "timestamp_seconds": ts_ms / 1000.0,
            "temp_path": path,
            "metrics": visual_scout.compute_frame_metrics(arr, face_boxes=faces or []),
        }

    candidates = [
        _cand(1000, p_blank),
        _cand(5000, p_blur),
        _cand(10000, p_slide_a),
        _cand(15000, p_slide_dup),
        # 大面积人脸框 + 低非人脸边缘密度 -> 判定为纯人像口播并降权
        _cand(20000, p_face, faces=[(220, 80, 200, 200, 0.95)]),
        _cand(25000, p_slide_b),
    ]

    # 预算=2：PPT A 与 PPT B 应胜出，黑屏/模糊/静态重复被剔除，纯口播被降权
    selected, stats = visual_scout.filter_and_select_candidates(candidates, target_frames=2)
    assert stats["blank_dropped"] == 1
    assert stats["blur_dropped"] == 1
    assert stats["static_dropped"] == 1
    assert stats["talking_head_downweighted"] == 1
    assert [c["timestamp_ms"] for c in selected] == [10000, 25000]

    # 验证 2×2 高清时间戳拼图生成尺寸为 1280×720
    frames_meta = [
        {
            "id": f"kf-{idx:04d}",
            "index": idx,
            "timestamp_ms": c["timestamp_ms"],
            "timestamp_label": visual_scout.format_timestamp_label(c["timestamp_ms"]),
            "path": str(c["temp_path"]),
        }
        for idx, c in enumerate(selected, start=1)
    ]
    sheets = visual_scout.build_contact_sheets(frames_meta, tmp_path / "sheets", tmp_path)
    assert len(sheets) == 1
    with Image.open(sheets[0]["path"]) as sheet_im:
        assert sheet_im.size == (1280, 720)


def test_course_sheet_keeps_small_text_outside_timestamp_badge(tmp_path):
    frame = Image.new("RGB", (1280, 720), "black")
    ImageDraw.Draw(frame).rectangle((16, 14, 106, 28), fill="white")
    frame.save(tmp_path / "editor.png")
    sheets = visual_scout.build_contact_sheets(
        [{"path": tmp_path / "editor.png", "index": 1, "timestamp_label": "01:12"}],
        tmp_path / "sheets", tmp_path, course_detail=True,
    )
    with Image.open(sheets[0]["path"]) as sheet:
        assert sheet.width == 2 * frame.width
        header = sheet.height // 2 - frame.height
        assert header > 28
        assert min(sheet.getpixel((60, header + 21))) > 240


# ---------------------------------------------------------------------------
# 3. 内置智能拼图 keyframes 模式、缓存、锁与密钥脱敏测试
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["keyframes", "agent-clips"])
def test_screen_only_code_keeps_indentation_and_source_time(environment, mode):
    lines = ["for row in rows:", "    if row[0] != 0:", "        print(row[0])"]
    if mode == "keyframes":
        frame = {"id": "kf-0009", "index": 9, "timestamp_ms": 72000, "rel_path": "frames/f.jpg"}
        raw = {"notes": [{"index": 9, "timestamp_ms": 68000, "screen_text": lines}]}
        notes = visual._parse_sheet_notes(json.dumps(raw), [frame], [frame], "test")
    else:
        clip = {"id": "clip1", "start_ms": 70000, "end_ms": 80000}
        raw = {"time_base": "relative", "segments": [
            {"start_ms": 2000, "end_ms": 4000, "screen_text": lines}
        ]}
        notes = visual._parse_clip_video_notes(json.dumps(raw), clip)
    assert notes[0]["screen_text"] == lines
    assert notes[0]["timestamp_ms"] == 72000
    markdown = visual._render(notes, visual._directory("demo", mode), "demo", mode)
    extras = note_service._build_illustrated_visual_extras(markdown)
    assert "01:12" in extras
    assert "\n".join(lines) in extras


def test_contact_sheet_analysis_uses_inline_base64_and_reuses_cache(environment):
    video, scout_mock, chat_mock, captured = environment
    first = visual.analyze(video, "local-cache-test")
    assert first["status"] == "done"
    assert first["engine"] == "builtin-scout"
    assert first["model"] == "deepseek-v4.1-flash"
    assert "屏幕显示电路图" in first["markdown"]
    assert "def solve(x): return x ** 2" in first["markdown"]
    assert "/media/vision/local-cache-test/frames/kf-0001-000001000.jpg" in first["markdown"]
    assert "/media/vision/local-cache-test/frames/kf-0002-000015000.jpg" in first["markdown"]

    # 确认图片是通过 data:image/jpeg;base64 内联发送（不走公网图床）
    user_content = captured[0]["messages"][0]["content"]
    img_blocks = [b for b in user_content if isinstance(b, dict) and b.get("type") == "image_url"]
    assert len(img_blocks) == 1
    assert img_blocks[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")

    # 命中缓存不再重复抽帧或调模型
    assert visual.analyze(video, "local-cache-test") == first
    assert scout_mock.call_count == 1
    assert chat_mock.call_count == 1

    # 视频文件变更后缓存失效重新识别
    video.write_bytes(b"changed-video-bytes-v2")
    visual.analyze(video, "local-cache-test")
    assert scout_mock.call_count == 2
    assert chat_mock.call_count == 2


def test_shared_keyframe_observations_follow_source_and_model(environment, monkeypatch, tmp_path):
    video, scout_mock, chat, _ = environment
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "notes"))
    scout = scout_mock.side_effect

    def cached_frames(*args, **kwargs):
        data = scout(*args, **kwargs)
        data["cache_key"] = "same-frame-content"
        return data

    scout_mock.side_effect = cached_frames
    first = visual.analyze(video, "first")
    second = visual.analyze(video, "second")
    assert chat.call_count == 1
    assert second["markdown"] == first["markdown"].replace("/vision/first/", "/vision/second/")
    assert all("/vision/second/" in item["url"] for item in second["frames"])
    original = VisualConfigManager.resolve_vision_endpoint
    monkeypatch.setattr(VisualConfigManager, "resolve_vision_endpoint",
                        lambda self: {**original(self), "model_name": "different-vision"})
    visual.analyze(video, "third")
    assert chat.call_count == 2


def test_smart_review_pairs_hd_frames_without_mixing_versions(environment, monkeypatch):
    video, scout_mock, chat, _ = environment
    upload = Mock(side_effect=AssertionError("未授权视频托管"))
    monkeypatch.setattr(visual, "_upload_to_uguu", upload)
    scout = scout_mock.side_effect

    def changed(*args, **kwargs):
        data = scout(*args, **kwargs)
        data["frames"][1]["detail_reason"] = "局部变化"
        return data

    scout_mock.side_effect = changed
    chat.side_effect = [
        _fake_chat_response(json.dumps({"notes": [
            {"index": 1, "screen_text": ["条件模糊"], "needs_detail": True},
            {"index": 2, "screen_text": ["旧的误读"]},
        ]})),
        _fake_chat_response(json.dumps({"notes": [
            {"index": 2, "screen_text": ["if w < 0.25:\n    print(w)"]},
            {"index": 1, "screen_text": ["if w <= 0.25:\n    print(w)"]},
        ]})),
    ]
    result = visual.analyze(video, "screen-detail")
    assert result["scout_stats"]["detail_reviewed"] == 2
    assert result["frame_count"] == 2
    assert result["markdown"].index("if w <=") < result["markdown"].index("if w < 0.25")
    assert "旧的误读" not in result["markdown"] and "\n    print(w)" in result["markdown"]
    detail = chat.call_args.kwargs["messages"][0]["content"]
    frames = result["frames"]
    assert len(detail) == 3
    for image, frame in zip(detail[1:], frames):
        path = visual._directory("screen-detail") / "frames" / Path(frame["url"]).name
        assert image["image_url"]["url"] == visual._data_url(path)
    assert visual.analyze(video, "screen-detail") == result
    assert chat.call_count == 2
    upload.assert_not_called()


def test_detail_batches_overlap_and_keep_partial_results_in_order(monkeypatch, tmp_path):
    frames = [
        {"id": str(i), "index": i, "timestamp_ms": i * 1000, "path": str(i),
         "rel_path": str(i), "detail_reason": "密集图文"}
        for i in range(1, 9)
    ]
    notes = [{"frame_id": f["id"], "screen_text": ["初读"]} for f in frames]
    scout = {"frames": frames, "stats": {}}
    progress, calls = [], []
    third_started = threading.Event()
    monkeypatch.setattr(visual, "_data_url", str)
    monkeypatch.setattr(visual, "_write", lambda _, state: progress.append(state["message"]))

    def review(client, model, content):
        pair = [int(image["image_url"]["url"]) for image in content[1:]]
        calls.append(pair)
        if pair[0] == 1:
            if not third_started.wait(2):
                raise RuntimeError("第一批阻塞了后续批次")
        elif pair[0] == 3:
            raise RuntimeError("单批失败")
        elif pair[0] == 5:
            third_started.set()
        return json.dumps({"notes": [{"index": i, "screen_text": [str(i)]} for i in reversed(pair)]})

    monkeypatch.setattr(visual, "_call_vision_chat", review)
    result = visual._review_details(scout, notes, tmp_path, "model", object)
    assert sorted(calls) == [[1, 2], [3, 4], [5, 6], [7, 8]]
    assert scout["stats"] == {"detail_requested": 8, "detail_reviewed": 6}
    assert [n["screen_text"][0] for n in result] == ["1", "2", "初读", "初读", "5", "6", "7", "8"]
    assert [n["frame_id"] for n in result if n.get("needs_detail")] == ["3", "4"]
    assert [int(re.search(r"(\d+)/8", msg)[1]) for msg in progress] == [0, 2, 4, 6, 8]


def test_task_status_shows_only_active_visual_progress(environment, monkeypatch, tmp_path):
    video, _, chat, _ = environment
    monkeypatch.setattr(note_router, "NOTE_OUTPUT_DIR", str(tmp_path))
    task_id = "visual-progress"
    note_router.update_status(task_id, "VISUAL_ANALYZING", "开始识别", output_dir=tmp_path)

    def message():
        return json.loads(note_router.get_task_status(task_id).body)["data"]["message"]

    seen = []

    def reply(*args, **kwargs):
        seen.append(message())
        return _fake_chat_response('{"notes":[{"index":1,"needs_detail":true,"screen_text":["文字"]}]}')

    chat.side_effect = reply
    visual.analyze(video, task_id)
    assert "0/1" in seen[0] and "拼图" in seen[0]
    assert "0/1" in seen[1] and "高清" in seen[1]
    assert message() == "开始识别"
    visual._write(visual._directory(task_id) / "state.json", {"status": "running", "message": "过期进度"})
    assert message() == "开始识别"
    note_router.update_status(task_id, "SUMMARIZING", "正在写笔记", output_dir=tmp_path)
    with visual._lock(task_id):
        assert message() == "正在写笔记"


def test_failed_detail_pass_preserves_first_pass_and_marks_uncertainty(environment):
    video, _, chat, _ = environment
    chat.side_effect = [
        _fake_chat_response('{"notes":[{"index":1,"needs_detail":true,"visible_facts":["板书含积分"]}]}'),
        RuntimeError("private-test-key"),
    ]
    result = visual.analyze(video, "unclear")
    assert chat.call_count == 2 and result["status"] == "done"
    assert "板书含积分" in result["markdown"] and "待核对" in result["markdown"]
    assert "private-test-key" not in json.dumps(result)
    assert result["scout_stats"]["detail_reviewed"] == 0


def test_detail_budget_prioritizes_uncertain_frames_and_spans_video():
    frames = [{"id": str(i), "timestamp_ms": i*1000, "detail_reason": "密集图文"} for i in range(40)]
    picked = visual._detail_frames(frames, [{"frame_id": "7", "needs_detail": True}])
    assert len(picked) == len({f["id"] for f in picked}) == 8
    assert frames[7] in picked and picked[0] == frames[0] and picked[-1] == frames[-1]


def test_inconsistent_review_never_overwrites_first_pass(environment):
    video, _, chat, _ = environment
    chat.side_effect = [
        _fake_chat_response('{"notes":[{"index":1,"needs_detail":true,"screen_text":["0.15 mm"]}]}'),
        _fake_chat_response('{"notes":[{"index":2,"screen_text":["0.25 mm"]},'
                            '{"index":1,"timestamp_ms":15000,"screen_text":["0.30 mm"]},'
                            '{"index":1.5,"screen_text":["0.40 mm"]}]}'),
    ]
    result = visual.analyze(video, "wrong-revision")
    assert "0.15 mm" in result["markdown"] and "待核对" in result["markdown"]
    assert result["scout_stats"]["detail_reviewed"] == 0


def test_detail_request_without_any_observation_cannot_be_cached_as_success(environment):
    video, _, chat, _ = environment
    chat.side_effect = [_fake_chat_response('{"notes":[{"index":1,"needs_detail":true}]}'), RuntimeError()]
    with pytest.raises(ValueError, match="有效的画面观察"):
        visual.analyze(video, "empty-observation")
    assert not (visual._directory("empty-observation") / "result.json").exists()


def test_truncated_course_batch_is_recovered_one_sheet_at_a_time(environment):
    video, scout_mock, chat, _ = environment
    scout = scout_mock.side_effect

    def two_sheets(*args, **kwargs):
        data = scout(*args, **kwargs)
        sheet = data["sheets"][0]
        data["sheets"] = [dict(sheet, frames=[frame]) for frame in data["frames"]]
        data["sheet_count"] = 2
        return data

    scout_mock.side_effect = two_sheets
    partial = _fake_chat_response('{"notes":[{"index":1,"screen_text":["错误的半截内容"]}]}')
    partial.choices[0].finish_reason = "length"
    chat.side_effect = [
        partial,
        _fake_chat_response('{"notes":[{"index":1,"screen_text":["if x <= 3:"]}]}'),
        _fake_chat_response('{"notes":[{"index":2,"screen_text":["if x < 3:"]}]}'),
    ]
    result = visual.analyze(video, "split-course", course_detail=True)
    assert chat.call_count == 3
    assert result["frame_count"] == 2
    assert "半截" not in result["markdown"]
    assert "if x <= 3:" in result["markdown"] and "if x < 3:" in result["markdown"]
    assert visual.analyze(video, "split-course", course_detail=True) == result
    assert chat.call_count == 3


def test_truncated_single_sheet_cannot_be_cached_as_success(environment):
    video, _, chat, _ = environment
    reply = _fake_chat_response('{"notes":[{"index":1,"screen_text":["半截代码"]}]}')
    reply.choices[0].finish_reason = "length"
    chat.side_effect = [reply]
    with pytest.raises(ValueError, match="截断"):
        visual.analyze(video, "truncated-course", course_detail=True)
    assert chat.call_count == 1
    assert not (visual._directory("truncated-course") / "result.json").exists()


def test_duplicate_submission_is_locked(environment):
    video, _, _, _ = environment
    assert visual.reserve("lock-test")
    assert not visual.reserve("lock-test")
    assert visual.status("lock-test")["status"] == "running"
    visual.run_reserved(video, "lock-test")
    assert visual.status("lock-test")["status"] == "done"


def test_failed_vision_call_not_marked_done_and_redacts_secrets(environment, monkeypatch):
    video, _, _, _ = environment
    monkeypatch.setattr(
        visual,
        "create_chat_completion",
        Mock(side_effect=RuntimeError("Upstream failed with Authorization: Bearer private-test-key")),
    )
    with pytest.raises(ValueError, match="REDACTED"):
        visual.analyze(video, "failure-test")
    state = visual.status("failure-test")
    assert state["status"] == "failed"
    assert "private-test-key" not in json.dumps(state)
    assert not (visual._directory("failure-test") / "result.json").exists()
    # 锁必须已释放，允许重新发起
    assert visual.reserve("failure-test")
    visual._lock("failure-test").release()


def test_video_lookup_only_accepts_cached_media(environment):
    video, _, _, _ = environment
    assert visual.find_video({"file_path": str(video.with_suffix(".mp3"))}) == video
    assert visual.find_video({"video_path": __file__}) is None
    with pytest.raises(ValueError):
        visual.status("../outside")


# ---------------------------------------------------------------------------
# 4. 内置 agent-clips 模式测试（零外部 skill 依赖）
# ---------------------------------------------------------------------------

def test_selected_clips_requires_consent_and_timestamped_transcript(environment, monkeypatch):
    video, scout_mock, chat_mock, _ = environment
    note = {"status": "SUCCESS", "audio_meta": {"video_path": str(video)}, "transcript": {}}
    monkeypatch.setattr(library_router.library_dao, "get_note", lambda _: note)
    queue = BackgroundTasks()
    request = library_router.VisualAnalysisRequest(mode="agent-clips")
    assert json.loads(library_router.analyze_note_video("selected-no-consent", queue, request).body)["code"] == 400
    request.public_upload_consent = True
    response = json.loads(library_router.analyze_note_video("selected-no-transcript", queue, request).body)
    assert response["code"] == 400 and "时间戳" in response["msg"]
    assert not queue.tasks
    scout_mock.assert_not_called()
    chat_mock.assert_not_called()
    with pytest.raises(ValueError, match="同意"):
        visual.analyze(video, "selected-service-guard", mode="agent-clips")


def test_builtin_agent_clips_reuses_transcript_and_separates_caches(environment, monkeypatch):
    video, _, _, _ = environment
    keyframes = visual.analyze(video, "two-modes-test")
    transcript = {"segments": [{"start": 1.25, "end": 5.5, "text": "核心演示步骤"}]}

    monkeypatch.setattr(visual_scout, "probe_duration", lambda _: 60.0)
    monkeypatch.setattr(visual_scout, "detect_scene_timestamps", lambda *_a, **_kw: [1.0, 12.5])

    def fake_cut(video_path, output_dir, clips):
        clips_dir = Path(output_dir) / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)
        out = []
        for c in clips:
            fp = clips_dir / f"{c['id']}.mp4"
            fp.write_bytes(b"mp4-clip-data")
            out.append({**c, "path": str(fp), "rel_path": f"clips/{fp.name}", "media_probe": {"duration_seconds": 5.0, "size_bytes": 13, "has_audio": True}})
        return out

    monkeypatch.setattr(visual_scout, "cut_video_clips", fake_cut)

    def capture_frame(tool, source, sec, dest):
        assert source == video and 1 <= sec < 2.5
        _make_image(dest, kind="slide")
        return True

    monkeypatch.setattr(visual_scout, "extract_hd_frame", capture_frame)
    upload_mock = Mock(return_value="https://uguu.example.invalid/clip-001.mp4")
    monkeypatch.setattr(visual, "_upload_to_uguu", upload_mock)

    call_count = {"n": 0}

    def fake_longcat_chat(*, api_key, model, content, **kwargs):
        call_count["n"] += 1
        assert api_key == "private-longcat-key"
        has_video = any(isinstance(b, dict) and b.get("type") == "video_url" for b in content)
        if not has_video:
            assert "12.50s" in content[0]["text"] and transcript["segments"][0]["text"] in content[0]["text"]
            assert "自动选段" in content[0]["text"]
            return json.dumps(
                {"clips": [{"start_ms": 1000, "end_ms": 5000, "reason": "演示操作", "evidence": "核心演示步骤", "priority": 9}]},
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "time_base": "relative",
                "segments": [
                    {"start_ms": 1000, "end_ms": 2500, "visible_facts": ["可见代码演示"], "screen_text": ["pytest -q"], "actions": ["点击运行"], "shot_notes": [], "inferences": []}
                ],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(visual, "_longcat_chat", fake_longcat_chat)

    result = visual.analyze(
        video,
        "two-modes-test",
        mode="agent-clips",
        transcript=transcript,
        caption="课程",
        public_upload_consent=True,
    )
    assert result["status"] == "done"
    assert result["clip_count"] == 1
    assert result["frame_count"] == 1
    assert result["frames"][0]["url"] in result["markdown"]
    assert "/agent-clips/frames/" in result["frames"][0]["url"]
    assert 1000 <= result["frames"][0]["timestamp_ms"] < 2500
    assert result["clips"][0]["url"].endswith("/agent-clips/clips/clip-001.mp4")
    assert "可见代码演示" in result["markdown"]
    assert visual.status("two-modes-test") == keyframes
    assert upload_mock.call_count == 1
    assert call_count["n"] == 2

    # 缓存命中：不重复上传或调用 LongCat
    visual.analyze(
        video,
        "two-modes-test",
        mode="agent-clips",
        transcript=transcript,
        caption="课程",
        public_upload_consent=True,
    )
    assert upload_mock.call_count == 1
    assert call_count["n"] == 2

    # 转写变化后缓存失效
    transcript["segments"][0]["text"] = "更新后的转写"
    visual.analyze(
        video,
        "two-modes-test",
        mode="agent-clips",
        transcript=transcript,
        caption="课程",
        public_upload_consent=True,
    )
    assert upload_mock.call_count == 2
    assert visual.status("two-modes-test")["status"] == "done"


def test_auto_clip_budget_keeps_high_priority_steps_when_ranges_overlap():
    # 相邻片段连成超长区间时，不能从开头截断，把最重要的演示结果丢掉。
    ranges = [
        {"start_ms": 0, "end_ms": 85000, "priority": 2},
        {"start_ms": 82000, "end_ms": 142000, "priority": 10},
        *[{"start_ms": t, "end_ms": t + 20000} for t in range(180000, 500000, 50000)],
    ]
    chosen, _ = visual._normalize_clip_ranges(ranges, duration_seconds=500)
    assert len(chosen) == 4
    assert chosen[0]["start_ms"] <= 82000 and chosen[0]["end_ms"] >= 142000
    assert sum(c["duration_ms"] for c in chosen) <= 180000
    assert all(0 <= c["start_ms"] < c["end_ms"] <= 500000 and c["duration_ms"] <= 90000 for c in chosen)
    assert all(a["end_ms"] < b["start_ms"] for a, b in zip(chosen, chosen[1:]))


def test_selected_mode_rejects_unknown_modes_and_invalid_timestamps(environment):
    with pytest.raises(ValueError):
        library_router.VisualAnalysisRequest(mode="arbitrary-mode")
    with pytest.raises(ValueError, match="时间戳"):
        visual.selection_segments(
            {"segments": [{"start": 2, "end": 1, "text": "bad"}, {"start": float("nan"), "end": 3, "text": "bad"}]}
        )
    with pytest.raises(ValueError):
        visual.status("safe-task-id", "../outside")
    with pytest.raises(RuntimeError, match="timestamps"):
        visual._parse_clip_video_notes(
            '{"time_base":"relative","segments":[{"start_ms":1100,"end_ms":1200,"screen_text":["x"]}]}',
            {"id":"clip-001", "start_ms":3000, "end_ms":4000},
        )


# ---------------------------------------------------------------------------
# 5. ChromaDB 视觉分块索引 + API 自动刷新索引测试
# ---------------------------------------------------------------------------

def test_chromadb_indexes_and_queries_vision_chunks(environment, monkeypatch, tmp_path):
    video, _, _, _ = environment
    task_id = "vision-rag-task-1"
    visual.analyze(video, task_id)

    notes_dir = tmp_path / "note_results"
    notes_dir.mkdir(parents=True, exist_ok=True)
    (notes_dir / f"{task_id}.json").write_text(
        json.dumps(
            {
                "markdown": "## 第一章 欧姆定律\n\n本节介绍电路中电压电流和电阻的基本线性关系与工程应用场景。\n",
                "transcript": {"segments": [{"start": 0.0, "end": 10.0, "text": "今天我们来看电路原理和代码验证。"}]},
                "audio_meta": {"title": "电路与编程基础", "duration": 30, "platform": "bilibili", "raw_info": {}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(vector_store, "NOTE_OUTPUT_DIR", str(notes_dir))
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", str(tmp_path / "vector_db"))

    chunks = vector_store._chunk_vision(task_id)
    assert len(chunks) == 2
    assert all(c["metadata"]["source_type"] == "vision" for c in chunks)
    assert "![" not in chunks[0]["text"]
    assert "电阻 R = U / I" in chunks[0]["text"]

    mgr = vector_store.VectorStoreManager()
    mgr.index_task(task_id)
    results = mgr.query(task_id, "电阻公式和 Python 函数")
    source_types = {item["metadata"].get("source_type") for item in results}
    assert "vision" in source_types
    assert "meta" in source_types
    assert "markdown" in source_types
    assert "transcript" in source_types
    vision_hits = [item for item in results if item["metadata"].get("source_type") == "vision"]
    assert 1 <= len(vision_hits) <= 2


def test_existing_note_analysis_triggers_reindex_and_blocks_duplicate(environment, monkeypatch):
    video, _, _, _ = environment
    monkeypatch.setattr(
        library_router.library_dao,
        "get_note",
        lambda _: {"status": "SUCCESS", "audio_meta": {"video_path": str(video)}},
    )
    reindex_mock = Mock()
    monkeypatch.setattr(library_router, "_reindex_task_safe", reindex_mock)

    queue = BackgroundTasks()
    assert json.loads(library_router.analyze_note_video("existing-test", queue).body)["code"] == 0
    assert visual.status("existing-test")["status"] == "queued"
    assert len(queue.tasks) == 1
    assert json.loads(library_router.analyze_note_video("existing-test", BackgroundTasks()).body)["code"] == 409
    asyncio.run(queue())
    assert visual.status("existing-test")["status"] == "done"
    reindex_mock.assert_called_once_with("existing-test")


def test_course_visual_merge_is_indexed_only_once(environment, monkeypatch):
    video, _, _, _ = environment
    note = {"status": "SUCCESS", "style": "skill", "audio_meta": {"video_path": str(video)}}
    monkeypatch.setattr(library_router.library_dao, "get_note", lambda _: note)
    run = Mock()
    monkeypatch.setattr(visual, "run_reserved", run)
    monkeypatch.setattr(visual, "reserve", lambda *a, **kw: True)
    merge, reindex = Mock(), Mock()
    monkeypatch.setattr(note_service, "merge_visual_into_note", merge)
    monkeypatch.setattr(library_router, "_reindex_task_safe", reindex)
    queue = BackgroundTasks()
    library_router.analyze_note_video("existing-course", queue)
    asyncio.run(queue())
    assert run.call_args.kwargs["course_detail"] is True
    merge.assert_called_once()
    reindex.assert_not_called()


def test_existing_note_without_video_does_not_start_work(environment, monkeypatch):
    monkeypatch.setattr(library_router.library_dao, "get_note", lambda _: {"status": "SUCCESS", "audio_meta": {}})
    queue = BackgroundTasks()
    response = json.loads(library_router.analyze_note_video("missing-video-test", queue).body)
    assert response["code"] == 400
    assert "没有" in response["msg"]
    assert not queue.tasks


# ---------------------------------------------------------------------------
# 6. 一键融合进主笔记测试（Service + API）
# ---------------------------------------------------------------------------

def test_merge_visual_into_note_persists_and_reindexes(environment, monkeypatch, tmp_path):
    video, _, _, _ = environment
    task_id = "merge-note-task-1"
    visual.analyze(video, task_id)

    notes_dir = tmp_path / "note_results"
    notes_dir.mkdir(parents=True, exist_ok=True)
    note_json = notes_dir / f"{task_id}.json"
    note_json.write_text(
        json.dumps(
            {
                "markdown": "> 原视频：https://www.bilibili.com/video/BV1test\n\n## 原笔记\n\n仅语音版内容。",
                "transcript": {"segments": [{"start": 1.0, "end": 5.0, "text": "看屏幕上的欧姆定律公式"}]},
                "audio_meta": {"title": "欧姆定律详解"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", notes_dir)

    fake_gpt = SimpleNamespace(
        model="deepseek-v4.1-flash",
        _chat_completion_create=Mock(
            return_value=_fake_chat_response(
                "```markdown\n> 原视频：https://www.bilibili.com/video/BV1test\n\n## 融合后笔记\n\n公式：$R = U / I$\n\n![电路图](/media/vision/merge-note-task-1/frames/kf-0001-000001000.jpg)\n```"
            )
        ),
    )
    monkeypatch.setattr(note_service.NoteGenerator, "_get_gpt", lambda self, m, p: fake_gpt)

    reindex_mock = Mock()
    monkeypatch.setattr(vector_store.VectorStoreManager, "__init__", lambda self: None)
    monkeypatch.setattr(vector_store.VectorStoreManager, "index_task", lambda self, tid: reindex_mock(tid))

    # 通过 API 路由测试
    monkeypatch.setattr(
        library_router.library_dao,
        "get_note",
        lambda tid: {"id": tid, "status": "SUCCESS"} if tid == task_id else None,
    )
    resp = json.loads(
        library_router.merge_note_visual(
            task_id,
            library_router.VisualMergeRequest(mode="keyframes", provider_id="deepseek", model_name="deepseek-v4.1-flash"),
        ).body
    )
    assert resp["code"] == 0
    merged_md = resp["data"]["markdown"]
    assert not merged_md.startswith("```")
    assert "$R = U / I$" in merged_md
    assert "/media/vision/merge-note-task-1/frames/kf-0001-000001000.jpg" in merged_md

    # 持久化检查（.json 和 _markdown.md）与自动刷新索引
    persisted = json.loads(note_json.read_text(encoding="utf-8"))
    assert persisted["markdown"] == merged_md
    assert (notes_dir / f"{task_id}_markdown.md").read_text(encoding="utf-8") == merged_md
    reindex_mock.assert_called_once_with(task_id)


# ---------------------------------------------------------------------------
# 7. note.py & routers/note.py 编排测试（section、link_router、必剪限流）
# ---------------------------------------------------------------------------

def test_retry_snapshot_preserves_visual_opt_in_and_section(monkeypatch, tmp_path):
    monkeypatch.setattr(note_router, "NOTE_OUTPUT_DIR", str(tmp_path))
    note_router.run_note_task(
        "snapshot-test",
        "https://www.douyin.com/video/123",
        "douyin",
        "medium",
        model_name="deepseek-v4.1-flash",
        provider_id="deepseek",
        executor=Mock(run=Mock(return_value=None)),
        image_recognition=True,
        visual_mode="agent-clips",
        visual_public_upload_consent=True,
        section="01:00-05:30",
    )
    saved = json.loads((tmp_path / "snapshot-test.request.json").read_text(encoding="utf-8"))
    assert saved["image_recognition"] is True
    assert saved["visual_mode"] == "agent-clips"
    assert saved["visual_public_upload_consent"] is True
    assert saved["section"] == "01:00-05:30"
    assert "api_key" not in saved


def test_video_request_resolves_share_text_and_infers_platform():
    req = note_router.VideoRequest(
        video_url="【课程】快来看看 https://www.bilibili.com/zh-Hans/video/BV1DMxj6wEEN?p=22&spm_id_from=333",
        platform="",
        quality="medium",
        model_name="deepseek-v4.1-flash",
        provider_id="deepseek",
        section="10:00-25:00",
    )
    assert req.platform == "bilibili"
    assert req.video_url == "https://www.bilibili.com/video/BV1DMxj6wEEN?p=22"
    assert req.image_recognition is False
    assert req.section == "10:00-25:00"


@pytest.mark.parametrize("enabled", [False, True])
def test_note_generation_visual_opt_in_and_section_forwarding(environment, monkeypatch, tmp_path, enabled):
    from app.models.audio_model import AudioDownloadResult
    from app.models.transcriber_model import TranscriptResult, TranscriptSegment

    video, _, _, _ = environment
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", tmp_path)
    analyze_mock = Mock(
        return_value={
            "markdown": "画面事实：电路图",
            "frames": [{"timestamp_label": "00:01", "url": "/media/vision/generate-test/frames/kf-0001.jpg"}],
        }
    )
    monkeypatch.setattr(visual, "analyze", analyze_mock)

    generator = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
    generator.video_img_urls = []
    generator.video_path = None
    generator._update_status = Mock()
    generator._save_metadata = Mock()
    generator._get_gpt = Mock()

    received_sections = []

    class FakeDownloader:
        def download_subtitles(self, url):
            return None

        def download_video(self, url, section=None):
            received_sections.append(("video", section))
            return str(video)

        def download(self, video_url, quality=None, output_dir=None, need_video=False, skip_download=False, section=None):
            received_sections.append(("audio", section))
            return AudioDownloadResult(str(video.with_suffix(".mp3")), "test", 1, None, "douyin", "video", {}, str(video))

    generator._get_downloader = Mock(return_value=FakeDownloader())
    generator._get_transcript = Mock(return_value=TranscriptResult("zh", "语音", [TranscriptSegment(0, 1, "语音")]))
    generator._summarize_text = Mock(return_value="# 笔记")

    result = generator.generate(
        "https://www.douyin.com/video/123",
        "douyin",
        task_id="generate-test",
        style="skill",
        image_recognition=enabled,
        section="00:10-02:00",
    )
    assert result is not None
    assert ("audio", "00:10-02:00") in received_sections
    assert analyze_mock.call_count == int(enabled)
    if enabled:
        assert analyze_mock.call_args.kwargs["course_detail"] is True
        extras = generator._summarize_text.call_args.kwargs["extras"]
        assert "画面事实：电路图" in extras
        assert "/media/vision/generate-test/frames/kf-0001.jpg" in extras


def test_visual_config_api_roundtrip_and_no_secret_leak(monkeypatch, tmp_path):
    cfg_path = tmp_path / "visual.json"
    monkeypatch.setattr(
        "app.services.visual_config_manager.VisualConfigManager",
        lambda: VisualConfigManager(filepath=cfg_path),
    )
    monkeypatch.setattr(
        visual,
        "VisualConfigManager",
        lambda: VisualConfigManager(filepath=cfg_path),
    )
    monkeypatch.setattr(visual_scout, "find_media_tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.delenv("LONGCAT_API_KEY", raising=False)
    monkeypatch.setattr("app.services.visual_config_manager._read_windows_hkcu_env", lambda _: "")

    saved = json.loads(
        library_router.update_visual_config(
            library_router.VisualConfigUpdateRequest(
                provider_id="longcat",
                model_name="LongCat-2.5",
                longcat_api_key="super-secret-lc-token",
            )
        ).body
    )
    assert saved["code"] == 0
    assert saved["data"]["longcat_configured"] is True
    assert saved["data"]["longcat_source"] == "config"
    assert saved["data"]["mode_ready"]["agent-clips"] is True
    assert "super-secret-lc-token" not in json.dumps(saved)

    fetched = json.loads(library_router.visual_config().body)
    assert fetched["code"] == 0
    assert fetched["data"]["model"] == "LongCat-2.5"
    assert "super-secret-lc-token" not in json.dumps(fetched)

    cleared = json.loads(
        library_router.update_visual_config(
            library_router.VisualConfigUpdateRequest(clear_longcat_key=True)
        ).body
    )
    assert cleared["code"] == 0
    assert cleared["data"]["longcat_configured"] is False
    assert cleared["data"]["mode_ready"]["agent-clips"] is False


def test_bcut_blocked_never_falls_back_without_consent(monkeypatch, tmp_path):
    from app.transcriber.bcut import BcutQueryBlocked
    from app.enmus.task_status_enums import TaskStatus

    generator = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
    generator._update_status = Mock()
    generator._handle_exception = Mock()
    generator.transcriber_type = "bcut"
    generator.fallback_type = ""
    generator.transcriber = Mock()
    generator.transcriber.transcript.side_effect = BcutQueryBlocked("rate limited")

    get_transcriber_mock = Mock()
    monkeypatch.setattr(note_service, "get_transcriber", get_transcriber_mock)

    cache = tmp_path / "bcut-fallback_transcript.json"
    with pytest.raises(BcutQueryBlocked):
        generator._transcribe_audio("audio.m4a", cache, TaskStatus.TRANSCRIBING)
    get_transcriber_mock.assert_not_called()
    assert not cache.exists()
