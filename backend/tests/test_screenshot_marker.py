"""墨舟笔记 `screenshot_marker` 截图时间标记解析与代码块跳过单测。"""
from __future__ import annotations

from app.utils.screenshot_marker import extract_screenshot_timestamps


def test_extract_ignores_fenced_code_and_invalid_sixty_second_clock() -> None:
    doc = "```py\nScreenshot-00:01\n```\nScreenshot-[01:05:12] Screenshot-01:60"
    assert extract_screenshot_timestamps(doc) == [("Screenshot-[01:05:12]", 3912)]


def test_extract_supports_cumulative_minutes_over_one_hour() -> None:
    assert extract_screenshot_timestamps("*Screenshot-[105:06]") == [("*Screenshot-[105:06]", 6306)]


def test_extract_supports_starred_bracket_syntax() -> None:
    assert extract_screenshot_timestamps("A\n*Screenshot-[01:02]\nB") == [("*Screenshot-[01:02]", 62)]


def test_extract_supports_inline_legacy_marker_variants() -> None:
    doc = "*Screenshot-03:04 and Screenshot-[05:06]"
    assert extract_screenshot_timestamps(doc) == [
        ("*Screenshot-03:04", 184),
        ("Screenshot-[05:06]", 306),
    ]
