"""笔记生成 Skill、内置风格库、格式别名与自定义风格 API 测试。"""
import re
import pytest
from fastapi.testclient import TestClient

from app import create_app
from app.gpt.prompt import BASE_PROMPT, MERGE_PROMPT
from app.gpt.prompt_builder import (
    generate_base_prompt,
    get_format_function,
    get_style_format,
    load_note_skill,
    note_styles,
)
from app.gpt.style_prompts import BUILTIN_STYLE_CATALOG, STYLE_PROMPTS
from app.gpt.universal_gpt import UniversalGPT
from app.models.gpt_model import GPTSource
from app.models.transcriber_model import TranscriptSegment
from app.services import agent_workflow, note as note_service
from app.services.agent_workflow import _resolve_style_and_prompt
from app.services.note_style_manager import (
    DEFAULT_STYLE_ID,
    MAX_CUSTOM_STYLES,
    MAX_NAME_LENGTH,
    MAX_PROMPT_LENGTH,
    NoteStyleConfigManager,
)


def test_course_style_matches_catalog_agent_and_writer(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(tmp_path / "styles.json"))
    skill = load_note_skill()
    course = next(s for s in NoteStyleConfigManager().list_all()["builtin"] if s["value"] == "skill")
    assert course["label"] == "墨舟课程笔记"
    assert "哔站拾课" not in skill and "拾知小屋" not in skill
    assert "/media/vision/" in skill and "合上视频练一遍" in skill
    assert course["prompt"].count(skill) == 1
    assert _resolve_style_and_prompt(course["label"]) == ("skill", course["prompt"])
    assert _resolve_style_and_prompt("课程笔记（Skill）") == ("skill", course["prompt"])
    assert get_style_format("skill") == course["prompt"]


def test_course_rules_reach_merge_and_invalidate_previous_checkpoint(tmp_path, monkeypatch):
    from app.gpt import style_prompts

    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    rules = tmp_path / "SKILL.md"
    rules.write_text("自定义课程规则 v1", encoding="utf8")
    monkeypatch.setattr(style_prompts, "SKILL_PATH", rules)
    source = GPTSource(segment=[], title="课堂", tags="", style="skill", checkpoint_key="course")
    gpt = UniversalGPT(None, model="offline")
    signature = gpt._build_source_signature(source)
    gpt._save_checkpoint("course", signature, ["推导", "课堂代码"], "merge")
    monkeypatch.setattr(gpt, "_completion_text", lambda messages: messages[0]["content"])
    merged = gpt.summarize(source)
    assert merged.count("自定义课程规则 v1") == 1
    rules.write_text("自定义课程规则 v2", encoding="utf8")
    assert gpt._build_source_signature(source) != signature
    assert "自定义课程规则 v2" in get_style_format("skill")
    assert "自定义课程规则" not in get_style_format("feynman")


def test_note_skill_is_injected_only_when_selected():
    prompt = generate_base_prompt(
        title="测试课程",
        segment_text="00:00 这是转写内容",
        tags=["测试"],
        style="skill",
    )
    assert "视频笔记生成 Skill" in prompt
    assert prompt.count(load_note_skill()) == 1
    assert "公式必须用 LaTeX" in prompt


def test_note_skill_is_not_default():
    prompt = generate_base_prompt(
        title="测试课程",
        segment_text="00:00 这是转写内容",
        tags=["测试"],
        style="detailed",
    )
    assert "视频笔记生成 Skill" not in prompt


def test_original_bilinote_style_mapping_is_restored():
    expected = {
        "minimal",
        "detailed",
        "academic",
        "tutorial",
        "xiaohongshu",
        "life_journal",
        "task_oriented",
        "business",
        "meeting_minutes",
        "skill",
    }
    assert expected.issubset(STYLE_PROMPTS.keys())
    assert STYLE_PROMPTS["minimal"].startswith("1. **精简信息**")
    assert STYLE_PROMPTS["detailed"].startswith("2. **详细记录**")
    assert STYLE_PROMPTS["academic"].startswith("3. **学术风格**")
    assert STYLE_PROMPTS["tutorial"].startswith("9.**教程笔记**")
    assert "墨舟课程笔记" in STYLE_PROMPTS["skill"]


def test_builtin_style_catalog_has_all_13_distinct_modern_styles():
    expected_keys = {
        "detailed",
        "minimal",
        "skill",
        "tutorial",
        "academic",
        "feynman",
        "exam_sprint",
        "viral_breakdown",
        "xiaohongshu",
        "task_oriented",
        "business",
        "meeting_minutes",
        "life_journal",
    }
    catalog_keys = [item["value"] for item in BUILTIN_STYLE_CATALOG]
    assert len(BUILTIN_STYLE_CATALOG) == 13
    assert set(catalog_keys) == expected_keys
    assert set(STYLE_PROMPTS.keys()) == expected_keys
    assert {item["value"] for item in note_styles} == expected_keys

    # 每套内置风格元数据完整、分类合法、提示词内容丰富且互不重复
    valid_categories = {"学习", "效率", "创作"}
    seen_prompts = set()
    for item in BUILTIN_STYLE_CATALOG:
        assert item["label"].strip()
        assert item["description"].strip()
        assert item["category"] in valid_categories
        assert item["prompt"] == STYLE_PROMPTS[item["value"]]
        assert len(item["prompt"]) >= 80
        assert item["prompt"] not in seen_prompts
        seen_prompts.add(item["prompt"])

    # business 与 meeting_minutes 必须彻底区分
    assert STYLE_PROMPTS["business"] != STYLE_PROMPTS["meeting_minutes"]
    assert "商业模式" in STYLE_PROMPTS["business"]
    assert "待办事项" in STYLE_PROMPTS["meeting_minutes"]

    # xiaohongshu 必须移除过时烂梗和错别字
    xhs = STYLE_PROMPTS["xiaohongshu"]
    for forbidden in ("2023", "绝绝子", "狠狠搞钱", "无敌者", "离离原上谱", "笑不活了", "YYDS"):
        assert forbidden not in xhs


@pytest.mark.parametrize(
    "item", [item for item in BUILTIN_STYLE_CATALOG if item["value"] != "skill"],
    ids=lambda item: item["value"],
)
def test_builtin_style_reaches_agent_and_every_stage_of_long_notes(item, tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(tmp_path / "styles.json"))
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    key, prompt = item["value"], item["prompt"]
    assert _resolve_style_and_prompt(item["label"]) == (key, prompt)
    assert prompt.count("## 核对材料与交稿") == 1
    assert len(prompt) <= MAX_PROMPT_LENGTH

    gpt = UniversalGPT(None, model="offline")
    source = GPTSource(
        segment=[TranscriptSegment(0, 4, "观察输出。" * 80), TranscriptSegment(4, 8, "改动条件。" * 80)],
        title="边界值", tags="", style=key, extras="画面中 <= 改为 <，终端仍显示上一次结果。",
    )
    # 限制到每次只能放下一段转写，走真实的分段和合并逻辑。
    first = gpt.create_messages(source.segment[:1], title=source.title, tags="", style=key, extras=source.extras)
    gpt.max_request_bytes = gpt._estimate_messages_bytes(first)
    requests = []

    def record(messages):
        assert gpt._estimate_messages_bytes(messages) <= gpt.max_request_bytes
        requests.append(messages[0]["content"])
        return f"片段{len(requests)}"

    monkeypatch.setattr(gpt, "_completion_text", record)
    gpt.summarize(source)
    assert len(requests) == 3
    assert "片段1" in requests[-1] and "片段2" in requests[-1]
    assert all(text.count(prompt) == 1 for text in requests)
    assert all("视频笔记生成 Skill" not in text for text in requests)


def test_illustrations_follow_style_without_turning_cards_into_long_notes():
    frames = [{"url": f"/media/vision/example/{i}.jpg", "timestamp_ms": i * 3000} for i in range(1, 8)]
    gallery = note_service._build_gallery_visual_extras("原图文字", frames, style="minimal")
    guide = agent_workflow._build_illustration_guide("example", "minimal", True, 2, 7, is_image_post=True)
    video = note_service._build_illustrated_visual_extras("原帧文字", frames, style="minimal")
    assert "深度图文笔记" not in gallery + guide
    assert "4–10" not in video
    assert "原图文字" in gallery and "原帧文字" in video
    assert all(f["url"] in video and f["url"] in gallery for f in frames)
    card = note_service._ensure_illustrated_markdown_has_images(
        "## 验证结果\n\n还未重跑。", "example", {"frames": frames}, style="minimal",
    )
    assert card.count("/media/vision/") == 1


def test_course_keeps_original_illustration_rules():
    frames = [{"url": "/media/vision/example/1.jpg"}]
    assert "## 核对材料与交稿" not in get_style_format("skill")
    assert "深度图文笔记" in note_service._build_gallery_visual_extras("原图", frames, style="skill")
    assert "4–10" in note_service._build_illustrated_visual_extras("原帧", frames, style="skill")


def test_resume_merge_uses_selected_template_and_rejects_stale_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    gpt = UniversalGPT(None, model="offline")
    source = GPTSource(segment=[], title="演示", tags="", style="tutorial", checkpoint_key="lecture")
    signature = gpt._build_source_signature(source)
    gpt._save_checkpoint("lecture", signature, ["操作", "结果"], "merge")
    monkeypatch.setattr(gpt, "_completion_text", lambda messages: messages[0]["content"])
    assert STYLE_PROMPTS["tutorial"] in gpt.summarize(source)
    monkeypatch.setitem(STYLE_PROMPTS, "tutorial", "修订后的教程模板")
    assert gpt._build_source_signature(source) != signature


def test_base_and_merge_prompt_craft_and_fusion_rules():
    rendered = BASE_PROMPT.format(
        video_title="Transformer 原理精讲",
        segment_text="00:00 注意力机制的定义",
        tags=["AI", "NLP"],
    )
    assert "Transformer 原理精讲" in rendered
    assert "总而言之" in rendered
    assert "KaTeX" in rendered
    assert "/media/vision/" in rendered
    assert "*Content-[mm:ss]" in rendered
    assert "*Screenshot-[mm:ss]" in rendered

    assert "*Content-[mm:ss]" in MERGE_PROMPT
    assert "*Screenshot-[mm:ss]" in MERGE_PROMPT
    assert "/media/vision/" in MERGE_PROMPT
    assert "KaTeX" in MERGE_PROMPT


def test_format_function_accepts_english_and_chinese_aliases():
    assert get_format_function("toc") == get_format_function("目录")
    assert get_format_function("link") == get_format_function("原片跳转")
    assert get_format_function("screenshot") == get_format_function("原片截图")
    assert get_format_function("summary") == get_format_function("AI总结")
    assert get_format_function("summary") == get_format_function("AI 总结")
    assert get_format_function("unknown") == ""

    prompt = generate_base_prompt(
        title="格式测试",
        segment_text="00:00 示例内容",
        tags=["测试"],
        _format=["toc", "目录", "summary", "AI 总结", "link", "screenshot"],
        style="detailed",
    )
    assert prompt.count("**目录**") == 1
    assert prompt.count("**AI总结**") == 1
    assert "*Content-[mm:ss]" in prompt
    assert "*Screenshot-[mm:ss]" in prompt


def test_note_style_manager_crud_default_and_prompt_resolution(tmp_path, monkeypatch):
    cfg_file = tmp_path / "note_styles.json"
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(cfg_file))

    mgr = NoteStyleConfigManager(cfg_file)
    assert mgr.get_default_style() == DEFAULT_STYLE_ID
    listing = mgr.list_all()
    assert listing["default_style"] == "detailed"
    assert len(listing["builtin"]) == 13
    assert listing["custom"] == []
    assert len(listing["all"]) == 13

    created = mgr.create_custom_style(
        name="嵌入式电路速记",
        description="按原理图、时序和排坑整理硬件视频",
        prompt="请按【硬件架构 -> 关键引脚/时序 -> 常见踩坑】输出 Markdown 笔记。",
    )
    assert re.match(r"^custom_[0-9a-f]{8}$", created["id"])
    assert created["value"] == created["id"]
    assert created["label"] == "嵌入式电路速记"
    assert created["builtin"] is False
    assert created["updated_at"]

    # 持久化与 prompt_builder 端到端串联
    mgr_reloaded = NoteStyleConfigManager(cfg_file)
    assert mgr_reloaded.resolve_style_prompt(created["id"]) == created["prompt"]
    assert get_style_format(created["id"]) == created["prompt"]
    built = generate_base_prompt(
        title="STM32 IIC 教程",
        segment_text="00:00 开漏输出配置",
        tags=["嵌入式"],
        style=created["id"],
    )
    assert "硬件架构 -> 关键引脚/时序 -> 常见踩坑" in built
    assert "视频笔记生成 Skill" not in built

    # 设为默认并更新
    assert mgr_reloaded.set_default_style(created["id"]) == created["id"]
    assert NoteStyleConfigManager(cfg_file).get_default_style() == created["id"]

    updated = mgr_reloaded.update_custom_style(
        created["id"],
        name="嵌入式电路卡",
        prompt="更新后的电路笔记规则。",
    )
    assert updated["name"] == "嵌入式电路卡"
    assert updated["description"] == "按原理图、时序和排坑整理硬件视频"
    assert updated["prompt"] == "更新后的电路笔记规则。"

    # 删除当前默认自定义风格时自动回退为 detailed
    assert mgr_reloaded.delete_custom_style(created["id"]) is True
    assert mgr_reloaded.get_default_style() == "detailed"
    assert mgr_reloaded.resolve_style_prompt(created["id"]) == ""


def test_note_style_manager_validation_limits(tmp_path):
    mgr = NoteStyleConfigManager(tmp_path / "note_styles.json")

    with pytest.raises(ValueError):
        mgr.create_custom_style(name="   ", prompt="有效提示词")
    with pytest.raises(ValueError):
        mgr.create_custom_style(name="a" * (MAX_NAME_LENGTH + 1), prompt="有效提示词")
    with pytest.raises(ValueError):
        mgr.create_custom_style(name="有效名", prompt="   ")
    with pytest.raises(ValueError):
        mgr.create_custom_style(name="有效名", prompt="x" * (MAX_PROMPT_LENGTH + 1))
    with pytest.raises(ValueError):
        mgr.set_default_style("not_exist_style")
    with pytest.raises(KeyError):
        mgr.update_custom_style("custom_00000000", name="不存在")
    with pytest.raises(KeyError):
        mgr.delete_custom_style("custom_00000000")

    for i in range(MAX_CUSTOM_STYLES):
        mgr.create_custom_style(name=f"风格{i}", prompt=f"提示词 {i}")
    with pytest.raises(ValueError):
        mgr.create_custom_style(name="超限风格", prompt="应当被拒绝")


def test_note_styles_rest_endpoints_roundtrip(tmp_path, monkeypatch):
    cfg_file = tmp_path / "note_styles.json"
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(cfg_file))

    client = TestClient(create_app(lifespan=None))

    # 1. GET /api/note_styles
    res = client.get("/api/note_styles").json()
    assert res["code"] == 0, res
    data = res["data"]
    assert data["default_style"] == "detailed"
    assert len(data["builtin"]) == 13
    assert all(item["builtin"] is True for item in data["builtin"])
    assert data["custom"] == []
    assert len(data["all"]) == 13

    # 2. POST /api/note_styles/custom
    created_res = client.post(
        "/api/note_styles/custom",
        json={
            "name": "测试电路速记",
            "description": "面向模电数电复习",
            "prompt": "按核心公式、波形分析、典型题型整理。",
        },
    ).json()
    assert created_res["code"] == 0, created_res
    item = created_res["data"]["item"]
    style_id = item["id"]
    assert item["builtin"] is False
    assert item["value"] == style_id
    assert item["label"] == "测试电路速记"
    assert len(created_res["data"]["custom"]) == 1
    assert len(created_res["data"]["all"]) == 14

    # 3. POST /api/note_styles/default (custom + builtin + invalid)
    set_custom = client.post("/api/note_styles/default", json={"style": style_id}).json()
    assert set_custom["code"] == 0
    assert set_custom["data"] == {"default_style": style_id}

    bad_default = client.post("/api/note_styles/default", json={"style": "no_such_style"}).json()
    assert bad_default["code"] == 400

    # 4. PUT /api/note_styles/custom/{style_id}
    updated_res = client.put(
        f"/api/note_styles/custom/{style_id}",
        json={"name": "测试电路速记Pro", "prompt": "按原理解析与易错点整理。"},
    ).json()
    assert updated_res["code"] == 0, updated_res
    assert updated_res["data"]["item"]["name"] == "测试电路速记Pro"
    assert updated_res["data"]["custom"][0]["label"] == "测试电路速记Pro"

    missing_put = client.put("/api/note_styles/custom/custom_deadbeef", json={"name": "x"}).json()
    assert missing_put["code"] == 404

    # 5. DELETE /api/note_styles/custom/{style_id} -> 默认风格回退 detailed
    del_res = client.delete(f"/api/note_styles/custom/{style_id}").json()
    assert del_res["code"] == 0, del_res
    assert del_res["data"]["default_style"] == "detailed"
    assert del_res["data"]["custom"] == []
    assert len(del_res["data"]["all"]) == 13

    missing_del = client.delete(f"/api/note_styles/custom/{style_id}").json()
    assert missing_del["code"] == 404

    # 6. 校验非法入参返回 400
    invalid_create = client.post(
        "/api/note_styles/custom",
        json={"name": "", "prompt": "abc"},
    ).json()
    assert invalid_create["code"] == 400
