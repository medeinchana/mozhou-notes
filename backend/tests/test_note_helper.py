"""墨舟笔记 `note_helper` 时间锚点链接替换、代码块豁免与来源头幂等注入单测。"""
from __future__ import annotations

import pytest

from app.utils import note_helper


def test_content_markers_skip_fenced_code_blocks_and_out_of_range_seconds() -> None:
    fenced = '```python\nprint("Content-01:05:12")\n```'
    rendered = note_helper.replace_content_markers(
        f"{fenced}\nContent-01:05:12 Content-02:99",
        "BVtest",
    )
    assert rendered == (
        f"{fenced}\n[原片 @ 01:05:12](https://www.bilibili.com/video/BVtest?t=3912) Content-02:99"
    )


@pytest.mark.parametrize(
    ("platform", "video_id", "expected_url"),
    [
        ("bilibili", "BVtest_p3", "https://www.bilibili.com/video/BVtest?p=3&t=6306"),
        ("bilibili", "BVtest", "https://www.bilibili.com/video/BVtest?t=6306"),
        ("youtube", "abc123", "https://www.youtube.com/watch?v=abc123&t=6306s"),
    ],
)
def test_cumulative_minute_markers_preserve_episode_and_platform_time_query(
    platform: str,
    video_id: str,
    expected_url: str,
) -> None:
    rendered = note_helper.replace_content_markers("## 例题 *Content-[105:06]", video_id, platform)
    assert rendered == f"## 例题 [原片 @ 105:06]({expected_url})"


def test_prepend_source_link_inserts_banner_and_updates_in_place_without_duplication() -> None:
    bili_src = "https://www.bilibili.com/video/BV1xx411c7mD"
    body = "## 标题\n\n内容"

    with_banner = note_helper.prepend_source_link(body, bili_src)
    assert with_banner is not None
    assert with_banner.startswith(f"> 来源链接：{bili_src}\n\n")
    assert "## 标题" in with_banner

    yt_src = "https://www.youtube.com/watch?v=abc123"
    existing = f"> 来源链接：{yt_src}\n\n## 标题\n\n内容"
    assert note_helper.prepend_source_link(existing, yt_src) == existing
