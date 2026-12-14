"""笔记风格提示词与内置风格目录（单一真相）。

保留原版 BiliNote 全部 10 个经典风格 key 及关键前缀兼容性，并新增 3 套高价值内置风格：
- `feynman`（费曼通俗讲解）
- `exam_sprint`（考试冲刺 · 考点速记）
- `viral_breakdown`（爆款拆解 · 运营复盘）

`skill` 为可选的墨舟课程笔记风格，生成、分段合并与对话助手共用墨舟课程规则。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List


_STYLE_DIR = Path(__file__).resolve().parents[2] / "skills" / "note_styles"
_SHARED_RULES = (_STYLE_DIR / "shared.md").read_text(encoding="utf-8").strip()


def _load_style_prompt(key: str) -> str:
    rules = (_STYLE_DIR / f"{key}.md").read_text(encoding="utf-8").strip()
    return f"{rules}\n\n{_SHARED_RULES}"


BUILTIN_STYLE_CATALOG: List[Dict[str, str]] = [
    {
        "value": "detailed",
        "label": "深度精读（推荐）",
        "description": "按问题串起概念、推导和案例。适合课后复习，弄懂每一步为什么成立。",
        "category": "学习",
        "prompt": _load_style_prompt("detailed"),
    },
    {
        "value": "minimal",
        "label": "极简速览卡片",
        "description": "30 秒看懂结论、关键依据和适用条件，适合预习或课间回看。",
        "category": "效率",
        "prompt": _load_style_prompt("minimal"),
    },
    {
        "value": "skill",
        "label": "墨舟课程笔记",
        "description": "从本节问题讲到能独立重做，结合板书、公式与代码，最后用一道练习检验理解。",
        "category": "学习",
        "prompt": (
            "墨舟课程笔记面向各专业大学生。从具体问题讲清推导依据或操作方法，把画面独有的公式、代码、参数和结果放回对应步骤。"
            "分清讲解、画面和补充推导，疑点标真实回看位置。结尾给出能用本节内容完成的练习与简答。"
        ),
    },
    {
        "value": "tutorial",
        "label": "实操教程手册",
        "description": "照着屏幕一步步操作，核对代码、参数、运行结果和报错。适合编程、PCB 与实验课。",
        "category": "效率",
        "prompt": _load_style_prompt("tutorial"),
    },
    {
        "value": "academic",
        "label": "学术精读 · 论文拆解",
        "description": "从研究问题追到证据，核对假设、图表和实验口径，说明结论能推广到哪里。",
        "category": "学习",
        "prompt": _load_style_prompt("academic"),
    },
    {
        "value": "feynman",
        "label": "费曼通俗讲解",
        "description": "用熟悉的例子讲清难点，再换一个条件，请你预测结果、核对理由。",
        "category": "学习",
        "prompt": _load_style_prompt("feynman"),
    },
    {
        "value": "exam_sprint",
        "label": "考试冲刺 · 考点速记",
        "description": "从题干找线索，选方法、查条件、练易错点。区分老师划的重点和自拟练习。",
        "category": "学习",
        "prompt": _load_style_prompt("exam_sprint"),
    },
    {
        "value": "viral_breakdown",
        "label": "爆款拆解 · 运营复盘",
        "description": "沿画面和台词找出转折，分析观众为什么可能继续看，再写一个可测试的新开头。",
        "category": "创作",
        "prompt": _load_style_prompt("viral_breakdown"),
    },
    {
        "value": "xiaohongshu",
        "label": "小红书干货笔记",
        "description": "把一个具体问题写成适合手机阅读的分享，附短标题、实用细节和相关话题。",
        "category": "创作",
        "prompt": _load_style_prompt("xiaohongshu"),
    },
    {
        "value": "task_oriented",
        "label": "行动清单 · 执行落地",
        "description": "把要交的成果拆成有先后顺序的待办，每项都能检查是否完成。",
        "category": "效率",
        "prompt": _load_style_prompt("task_oriented"),
    },
    {
        "value": "business",
        "label": "商业分析 · 洞察简报",
        "description": "围绕一项经营决策，核对用户需求、收入成本与数据口径，列出风险和验证办法。",
        "category": "效率",
        "prompt": _load_style_prompt("business"),
    },
    {
        "value": "meeting_minutes",
        "label": "会议 / 访谈纪要",
        "description": "会议分清决定、提议和待办。访谈按问题保留受访者的观点、依据和分歧。",
        "category": "效率",
        "prompt": _load_style_prompt("meeting_minutes"),
    },
    {
        "value": "life_journal",
        "label": "随笔感悟 · 读书摘录",
        "description": "从一处原话或画面写起，保留上下文，展开一段短札记和一个值得回想的问题。",
        "category": "创作",
        "prompt": _load_style_prompt("life_journal"),
    },
]


STYLE_PROMPTS: Dict[str, str] = {
    item["value"]: item["prompt"] for item in BUILTIN_STYLE_CATALOG
}
NON_COURSE_STYLES = STYLE_PROMPTS.keys() - {"skill"}


SKILL_PATH = Path(
    os.getenv(
        "NOTE_SKILL_PATH",
        Path(__file__).resolve().parents[2] / "skills" / "note_generation" / "SKILL.md",
    )
)


def load_note_skill() -> str:
    """加载视频笔记生成 Skill；文件不存在时保持原有 prompt 行为。"""
    try:
        if SKILL_PATH.exists():
            return SKILL_PATH.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        pass
    return ""


def builtin_style_prompt(style: str) -> str:
    prompt = STYLE_PROMPTS.get(style, "")
    if style == "skill":
        rules = load_note_skill()
        if rules:
            return prompt + "\n\n【墨舟视频笔记生成 Skill（优先级高于上文冲突部分）】\n" + rules
    return prompt


def resolve_style_name(requested: str, styles: list[dict]) -> str:
    """优先匹配实际的风格名，兼容历史课程笔记选项。"""
    key = requested.strip()
    for item in styles:
        value = str(item.get("value") or item.get("id") or "")
        label = str(item.get("label") or item.get("name") or "")
        if key.lower() in (value.lower(), label.lower()):
            return value
    return "skill" if key in ("课程笔记", "课程笔记（Skill）", "墨舟课程笔记") else key
