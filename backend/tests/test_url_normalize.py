"""墨舟笔记多平台 URL 规范化、B 站短链单跳拆包与分集标识绑定单测。"""
from __future__ import annotations

import pytest
import requests

from app.routers.note import VideoRequest as RouterVideoRequest
from app.utils import link_router
from app.utils.url_parser import (
    extract_bilibili_p_number,
    extract_first_url,
    extract_video_id,
    normalize_video_url,
    resolve_bilibili_short_url,
    resolve_video_source,
)
from app.validators.video_url_validator import VideoRequest


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        (
            "https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui"
            "&oid=116294762371214&spm_id_from=333.881.0.0&vd_source=abc",
            "https://www.bilibili.com/video/BV1CPXpBYEui",
        ),
        (
            "https://www.bilibili.com/list/ml123456?bvid=BV1xx411c7mD&oid=987",
            "https://www.bilibili.com/video/BV1xx411c7mD",
        ),
        (
            "https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333.881&vd_source=abc",
            "https://www.bilibili.com/video/BV1xx411c7mD",
        ),
        (
            "https://www.bilibili.com/video/BV1xx411c7mD?p=36&spm_id_from=333.881",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=36",
        ),
        (
            "https://www.bilibili.com/anime/timeline",
            "https://www.bilibili.com/anime/timeline",
        ),
        (
            "https://b23.tv/abc123",
            "https://b23.tv/abc123",
        ),
    ],
)
def test_normalize_bilibili_video_urls(raw_url: str, expected: str) -> None:
    assert normalize_video_url(raw_url) == expected


@pytest.mark.parametrize("short_host", ["b23.tv", "bili2233.cn"])
def test_bilibili_short_share_link_expands_once_to_exact_episode(
    short_host: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    short_link = f"https://{short_host}/AbCd123"
    landed = "https://www.bilibili.com/video/BV1xx411c7mD?p=3&share=abc"

    redirect_resp = requests.Response()
    redirect_resp.status_code = 302
    redirect_resp.headers["Location"] = landed
    redirect_resp.url = short_link
    redirect_resp._content_consumed = True

    def _mock_get(url: str, **kwargs: object) -> requests.Response:
        assert url == short_link
        assert float(kwargs["timeout"]) > 0  # type: ignore[arg-type]
        assert kwargs["allow_redirects"] is False
        return redirect_resp

    monkeypatch.setattr(requests, "get", _mock_get)
    monkeypatch.setattr(requests, "head", lambda *_a, **_kw: pytest.fail("短链展开不应触发 HEAD 请求"))

    share_copy = f"【大学课程-哔哩哔哩】 {short_link}"
    assert extract_first_url(share_copy) == short_link
    assert link_router.resolve_link(share_copy)["platform"] == "bilibili"
    assert VideoRequest(url=share_copy, platform="bilibili").url == short_link
    assert resolve_bilibili_short_url(short_link) == landed
    assert extract_video_id(short_link, "bilibili") == "BV1xx411c7mD"
    assert extract_bilibili_p_number(short_link) == 3

    canonical_url, episode_id = resolve_video_source(short_link, "bilibili")
    assert canonical_url == "https://www.bilibili.com/video/BV1xx411c7mD?p=3"
    assert episode_id == "BV1xx411c7mD_p3"

    # 拒绝跳转到非 B 站域名的伪造短链响应
    redirect_resp.headers["Location"] = "https://example.org/unrelated"
    assert resolve_bilibili_short_url(short_link) is None
    with pytest.raises(ValueError, match="B 站短链"):
        resolve_video_source(short_link, "bilibili")


def test_validator_and_note_router_models_accept_watchlater_and_reject_invalid() -> None:
    valid_req = VideoRequest(
        url="https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui&oid=116294762371214",
        platform="bilibili",
    )
    assert str(valid_req.url) == "https://www.bilibili.com/video/BV1CPXpBYEui"

    with pytest.raises(ValueError):
        VideoRequest(url="https://www.bilibili.com/anime/timeline", platform="bilibili")

    router_req = RouterVideoRequest(
        video_url="https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui&oid=116294762371214&spm_id_from=333.881.0.0",
        platform="bilibili",
        quality="fast",
        model_name="test-model",
        provider_id="test-provider",
    )
    assert router_req.video_url == "https://www.bilibili.com/video/BV1CPXpBYEui"


def test_validator_preserves_youtube_and_unwraps_locale_or_redirect_links() -> None:
    yt = VideoRequest(url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", platform="youtube")
    assert str(yt.url) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    bili_locale = VideoRequest(
        url="https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/?p=2",
        platform="bilibili",
    )
    assert str(bili_locale.url) == "https://www.bilibili.com/video/BV1LpD3YsETa?p=2"

    rednote = VideoRequest(
        url="https://www.rednote.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB1",
        platform="xiaohongshu",
    )
    assert str(rednote.url) == "https://www.xiaohongshu.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB1"

    wrapped_yt = VideoRequest(
        url="https://www.youtube.com/redirect?q=https%3A%2F%2Fyoutu.be%2FdQw4w9WgXcQ",
        platform="youtube",
    )
    assert str(wrapped_yt.url) == "https://youtu.be/dQw4w9WgXcQ"
