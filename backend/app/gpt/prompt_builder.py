from app.gpt.prompt import BASE_PROMPT
from app.gpt.style_prompts import BUILTIN_STYLE_CATALOG, load_note_skill
from app.services.note_style_manager import NoteStyleConfigManager

note_formats = [
    {"label": "目录", "value": "toc"},
    {"label": "原片跳转", "value": "link"},
    {"label": "原片截图", "value": "screenshot"},
    {"label": "AI总结", "value": "summary"},
]

note_styles = [
    {"label": item["label"], "value": item["value"]}
    for item in BUILTIN_STYLE_CATALOG
]

_FORMAT_ALIASES = {
    "toc": "toc",
    "目录": "toc",
    "link": "link",
    "原片跳转": "link",
    "screenshot": "screenshot",
    "原片截图": "screenshot",
    "summary": "summary",
    "ai总结": "summary",
    "ai 总结": "summary",
}


def _normalize_format_type(format_type) -> str:
    if not isinstance(format_type, str):
        return ""
    key = format_type.strip().lower()
    return _FORMAT_ALIASES.get(key, "")


# 生成 BASE_PROMPT 函数
def generate_base_prompt(title, segment_text, tags, _format=None, style=None, extras=None):
    # 生成 Base Prompt 开头部分
    prompt = BASE_PROMPT.format(
        video_title=title,
        segment_text=segment_text,
        tags=tags,
    )

    # 添加用户选择的格式（支持英文规范值与历史中文别名，并自动去重）
    if _format:
        seen_formats: set[str] = set()
        format_chunks: list[str] = []
        for raw_fmt in _format:
            canonical = _normalize_format_type(raw_fmt)
            if not canonical or canonical in seen_formats:
                continue
            seen_formats.add(canonical)
            chunk = get_format_function(canonical)
            if chunk:
                format_chunks.append(chunk)
        if format_chunks:
            prompt += "\n" + "\n".join(format_chunks)

    # 根据用户选择的笔记风格添加描述（先查内置风格，再查用户自定义风格）
    if style:
        style_prompt = get_style_format(style)
        if style_prompt:
            prompt += "\n" + style_prompt

    # 添加额外内容
    if extras:
        prompt += f"\n{extras}"
    return prompt


# 获取格式函数
def get_format_function(format_type):
    canonical = _normalize_format_type(format_type)
    format_map = {
        "toc": get_toc_format,
        "link": get_link_format,
        "screenshot": get_screenshot_format,
        "summary": get_summary_format,
    }
    fn = format_map.get(canonical)
    return fn() if fn else ""


# 风格描述的处理
def get_style_format(style):
    if not isinstance(style, str):
        return ""
    cleaned = style.strip()
    if not cleaned:
        return ""
    return NoteStyleConfigManager().resolve_style_prompt(cleaned)


# 格式化输出内容
def get_toc_format():
    return '''
    9. **目录**: 在笔记开头自动生成一个基于 `##` 级标题的简洁 Markdown 目录；目录项中不需要插入原片跳转标记。
    '''


def get_link_format():
    return '''
    10. **原片跳转**: 为每个主要章节添加时间戳，使用格式 `*Content-[mm:ss]`。
    重要：**始终**在章节标题后附加 `*Content-[mm:ss]` 标记，例如：`## AI 的发展史 *Content-[01:23]`。一定是标题在前、插入标记在后。
    '''


def get_screenshot_format():
    return '''
11. **原片截图**: 你收到的截图一般是一个网格，网格的每张图片就是一个时间点，左上角会包含时间 mm:ss 的格式。请你认真分析每个图片和对应的转写文案，在最有助于理解的位置插入截图标记；请一定严格按照以下格式返回，否则系统无法解析：
- 格式：`*Screenshot-[mm:ss]`
    '''


def get_summary_format():
    return '''
    12. **AI总结**: 在笔记末尾加入简短高密度的 AI 生成总结，并且二级标题严格写作 `## AI 总结`（3~5 句直击主旨与核心收获，禁止套话）。
    '''
