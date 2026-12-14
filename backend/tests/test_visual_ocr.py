"""省钱识别采用离线文字识别，按每次任务限制发送给视觉模型的原帧。"""
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.services import visual_analysis as vision, visual_ocr
from app.services.visual_config_manager import VisualConfigManager


def frames(tmp_path, count):
    result = []
    for index in range(1, count + 1):
        name = f"kf-{index}.jpg"
        Image.new("RGB", (48, 24), (index, 2, 3)).save(tmp_path / name)
        result.append(dict(index=index, id=f"kf-{index}", rel_path=name, path=str(tmp_path / name),
                           timestamp_ms=index * 1000, is_talking_head=False, non_face_edge_density=0.13))
    return result


def row(text, score=0.99):
    return [text, score]


def scout_for(tmp_path, count):
    return {"frames": frames(tmp_path, count), "sheets": [], "stats": {}}


def endpoint():
    return dict(keyframe_strategy="budget", api_key="unused", model_name="LongCat-2.5", provider_id="longcat")


def test_clear_slides_need_no_paid_calls(monkeypatch, tmp_path):
    scout = scout_for(tmp_path, 3)
    local = [[row("线性回归"), row("Linear regression"), row(f"准确率 {n}%")] for n in range(3)]
    monkeypatch.setattr(visual_ocr, "recognize", lambda frames: ("cpu", local))
    monkeypatch.setattr(vision, "build_openai_client", lambda **kw: pytest.fail("清晰课件无需发送给模型"))
    notes = vision._read_frames(scout, tmp_path, endpoint(), True)
    assert [note["timestamp_ms"] for note in notes] == [1000, 2000, 3000]
    assert "Linear regression" in notes[0]["screen_text"]
    assert "准确率 2%" in notes[-1]["screen_text"]
    assert scout["stats"]["ocr_frames"] == 3
    assert scout["stats"]["review_requests"] == 0


@pytest.mark.parametrize("failure", ["timeout", "length", "temperature", "success"])
def test_budget_caps_model_and_does_not_discard_ocr(monkeypatch, tmp_path, failure):
    scout = scout_for(tmp_path, 14)
    monkeypatch.setattr(visual_ocr, "recognize", lambda frames: (
        "cuda", [[row("Python"), row(f"if x <= {n}:", 0.71)] for n in range(len(frames))]))
    calls = []
    def send(**kwargs):
        assert kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
        blocks = kwargs["messages"][0]["content"]
        assert len(blocks) <= 3
        assert all(b["image_url"]["url"].startswith("data:image/jpeg;base64,") for b in blocks[1:])
        calls.append(blocks)
        if failure == "timeout":
            raise TimeoutError("connection timeout")
        if failure == "temperature":
            raise ValueError("temperature unsupported")
        import re
        indices = [int(n) for n in re.findall(r"index=(\d+)", blocks[0]["text"])]
        msg = {"notes": [dict(index=i, timestamp_ms=i * 1000, screen_text=["checked"]) for i in indices]}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason=failure, message=SimpleNamespace(content=json.dumps(msg)))])
    def make_client(**kw):
        assert kw["max_retries"] == 0
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=send)))
    monkeypatch.setattr(vision, "build_openai_client", make_client)
    notes = vision._read_frames(scout, tmp_path, endpoint(), True)
    assert len(calls) == scout["stats"]["review_requests"] == 2
    assert scout["stats"]["detail_requested"] == 4
    assert scout["stats"]["detail_reviewed"] == (4 if failure == "success" else 0)
    assert len(notes) == 14
    for i, note in enumerate(notes):
        assert note["frame_id"] == f"kf-{i+1}"
        assert note["screen_text"] == ["checked"] or ("Python" in note["screen_text"] and note["needs_detail"])


def test_missing_ocr_never_falls_back_to_sending_all_frames(monkeypatch, tmp_path):
    def unavailable(frames):
        raise ValueError("本机 OCR 未安装")
    monkeypatch.setattr(visual_ocr, "recognize", unavailable)
    monkeypatch.setattr(vision, "build_openai_client", lambda **kw: pytest.fail("不能静默切换到完整识别"))
    with pytest.raises(ValueError, match="OCR"):
        vision._read_frames(scout_for(tmp_path, 3), tmp_path, endpoint(), True)


def test_no_model_keeps_text_and_unverified_symbols(monkeypatch, tmp_path):
    monkeypatch.setattr(visual_ocr, "recognize", lambda frames: ("cpu", [[row("x ≥ 2", 0.78)], []]))
    monkeypatch.setattr(vision, "build_openai_client", lambda **kw: pytest.fail("未配置模型"))
    scout = scout_for(tmp_path, 2)
    notes = vision._read_frames(scout, tmp_path, dict(endpoint(), model_name="", api_key=""), True)
    assert notes[0]["needs_detail"] and notes[0]["screen_text"] == ["x ≥ 2"]
    assert scout["stats"]["review_requests"] == 0
    monkeypatch.setattr(visual_ocr, "recognize", lambda frames: ("cpu", [[], []]))
    with pytest.raises(ValueError, match="有效"):
        vision._read_frames(scout, tmp_path, dict(endpoint(), model_name="", api_key=""), False)


def test_ocr_config_preserves_longcat(tmp_path):
    mgr = VisualConfigManager(tmp_path / "visual.json")
    mgr.update_config(provider_id="longcat", model_name="LongCat-2.5", longcat_api_key="test-only")
    assert mgr.keyframe_strategy() == "full"
    cfg = mgr.update_config(keyframe_strategy="budget")
    assert cfg["keyframe_strategy"] == "budget"
    assert "test-only" not in str(cfg)
    assert mgr.resolve_vision_endpoint()["api_key"] == "test-only"
    assert mgr.resolve_vision_endpoint()["model_name"] == "LongCat-2.5"
    with pytest.raises(ValueError):
        mgr.update_config(keyframe_strategy="unsupported")
    assert mgr.keyframe_strategy() == "budget"


def test_math_and_fast_code_edits_take_priority_over_duplicate_captions(monkeypatch, tmp_path):
    frameset = scout_for(tmp_path, 6)
    pages = [
        [row("Installation guide"), row("Ooooooo", 0.79), row("Tools for Python developers")],
        [row("if x <= 1:"), row("print(x)")],
        [row("if x < 1:"), row("print(x)")],
        [row("if x < 1:"), row("print(x)"), row("another caption")],
        [row("∫ x² dx = 1"), row("3")],
        [row("∂L / ∂w = (y − )x")],
    ]
    monkeypatch.setattr(visual_ocr, "recognize", lambda frames: ("cpu", pages))
    notes, selected = visual_ocr.observations(frameset)
    assert not notes[0]["needs_detail"]
    assert [pages[f["index"] - 1][0][0] for f in selected] == [
        "if x <= 1:", "if x < 1:", "∫ x² dx = 1", "∂L / ∂w = (y − )x",
    ]
    assert all(n["needs_detail"] for n in notes[1:])


def test_empty_ocr_is_reviewed_and_normal_text_is_not(monkeypatch, tmp_path):
    frameset = scout_for(tmp_path, 3)
    pages = [[], [row("连续函数的定义"), row("Continuous functions")], [row("疑似符号", 0.56)]]
    monkeypatch.setattr(visual_ocr, "recognize", lambda frames: ("cpu", pages))
    notes, selected = visual_ocr.observations(frameset)
    assert [f["index"] for f in selected] == [1, 3]
    assert not notes[1]["needs_detail"]
    assert not notes[2]["screen_text"]


def test_longcat_4k_image_fits_without_replacing_source(tmp_path):
    import base64
    from io import BytesIO

    path = tmp_path / "4k.jpg"
    Image.new("RGB", (3840, 2160)).save(path)
    original = path.read_bytes()
    url = vision._data_url(path, "LongCat-2.5")
    with Image.open(BytesIO(base64.b64decode(url.split(",")[1]))) as converted:
        assert converted.width * converted.height <= 5_242_880
        assert abs(converted.width / converted.height - 16 / 9) < 0.01
    assert path.read_bytes() == original
    assert vision._data_url(path, "other") == vision._data_url(path)


def test_budget_only_uses_longcat_and_reuses_same_video(monkeypatch, tmp_path):
    local = tmp_path / "data"
    monkeypatch.setattr(vision, "get_data_dir", lambda: str(local))
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "results"))
    monkeypatch.setattr(vision.visual_scout, "find_media_tool", lambda _: "test")
    mgr = VisualConfigManager(tmp_path / "visual.json")
    monkeypatch.setattr(vision, "VisualConfigManager", lambda: mgr)
    monkeypatch.setattr(mgr, "resolve_vision_endpoint", lambda: {
        "provider_id": "other", "model_name": "expensive", "api_key": "unused", "source": "configured",
    })
    mgr.update_config(keyframe_strategy="budget", longcat_api_key="testing-key")
    monkeypatch.setattr(visual_ocr, "available", lambda: True)
    monkeypatch.setattr(visual_ocr, "recognize", lambda f: ("cuda", [[row("Python programming")], []]))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"test")
    captured = []

    def mock_scout(video, directory, **kw):
        assert not kw["make_sheets"]
        scout = scout_for(directory, 2)
        for f in scout["frames"]:
            f["timestamp_label"] = "00:01"
        return dict(scout, cache_key="same-frames", selected_count=2, sheet_count=0)

    def send(**kwargs):
        captured.append(kwargs)
        assert kwargs["model"] == "LongCat-2.5"
        assert "不根据点或色块推断" in kwargs["messages"][0]["content"][0]["text"]
        assert len(kwargs["messages"][0]["content"]) == 2
        message = SimpleNamespace(content=json.dumps({"notes": [{"index": 2, "screen_text": ["x²"]}]}))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    def make_client(**kw):
        assert kw["api_key"] == "testing-key"
        assert kw["base_url"] == "https://api.longcat.chat/openai/v1"
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=send)))

    monkeypatch.setattr(vision.visual_scout, "scout_video", mock_scout)
    monkeypatch.setattr(vision, "build_openai_client", make_client)
    result = vision.analyze(video, "video1")
    assert result["scout_stats"]["detail_reviewed"] == 1
    assert "testing-key" not in str(result) and "x²" in result["markdown"]
    assert vision.analyze(video, "video1") == result
    assert "x²" in vision.analyze(video, "video2")["markdown"]
    assert len(captured) == 1
    mgr.update_config(keyframe_strategy="full")

    def full_scout(*a, **kw):
        assert kw["make_sheets"]
        raise ValueError("full mode selected")

    monkeypatch.setattr(vision.visual_scout, "scout_video", full_scout)
    with pytest.raises(ValueError, match="full mode selected"):
        vision.analyze(video, "video1")
