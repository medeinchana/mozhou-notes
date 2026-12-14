import pytest

from app.utils.url_parser import normalize_video_url
from app.validators.video_url_validator import VideoRequest


def test_watchlater_url():
    url = ("https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui"
           "&oid=116294762371214&spm_id_from=333.881.0.0&vd_source=abc")
    assert normalize_video_url(url) == "https://www.bilibili.com/video/BV1CPXpBYEui"


def test_favlist_url():
    url = "https://www.bilibili.com/list/ml123456?bvid=BV1xx411c7mD&oid=987"
    assert normalize_video_url(url) == "https://www.bilibili.com/video/BV1xx411c7mD"


def test_tracking_params_stripped():
    url = "https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333.881&vd_source=abc"
    assert normalize_video_url(url) == "https://www.bilibili.com/video/BV1xx411c7mD"


def test_p_number_preserved():
    url = "https://www.bilibili.com/video/BV1xx411c7mD?p=36&spm_id_from=333.881"
    assert normalize_video_url(url) == "https://www.bilibili.com/video/BV1xx411c7mD?p=36"


def test_no_bv_returned_unchanged():
    url = "https://www.bilibili.com/anime/timeline"
    assert normalize_video_url(url) == url


def test_b23_short_url_unchanged():
    url = "https://b23.tv/abc123"
    assert normalize_video_url(url) == url


@pytest.mark.parametrize("domain", ["b23.tv", "bili2233.cn"])
def test_bilibili_share_link_reaches_the_correct_part(domain, monkeypatch):
    import requests
    from app.utils import link_router
    from app.utils.url_parser import extract_bilibili_p_number, extract_video_id, resolve_bilibili_short_url, resolve_video_source

    short = f"https://{domain}/AbCd123"
    dest = "https://www.bilibili.com/video/BV1xx411c7mD?p=3&share=abc"
    response = requests.Response()
    response.status_code = 302
    response.headers["Location"] = dest
    response.url = short
    response._content_consumed = True

    def fetch(url, **kwargs):
        assert url == short and kwargs["timeout"] > 0
        assert kwargs["allow_redirects"] is False
        return response

    monkeypatch.setattr(requests, "get", fetch)
    monkeypatch.setattr(requests, "head", lambda *a, **kw: pytest.fail("请复用带超时的短链解析"))
    raw = f"【大学课程-哔哩哔哩】 {short}"
    assert link_router.resolve_link(raw)["platform"] == "bilibili"
    assert VideoRequest(url=raw, platform="bilibili").url == short
    assert resolve_bilibili_short_url(short) == dest
    assert extract_video_id(short, "bilibili") == "BV1xx411c7mD"
    assert extract_bilibili_p_number(short) == 3
    url, video_id = resolve_video_source(short, "bilibili")
    assert url == "https://www.bilibili.com/video/BV1xx411c7mD?p=3"
    assert video_id == "BV1xx411c7mD_p3"
    response.headers["Location"] = "https://example.org/unrelated"
    assert resolve_bilibili_short_url(short) is None
    with pytest.raises(ValueError, match="B 站短链"):
        resolve_video_source(short, "bilibili")


def test_video_request_accepts_watchlater():
    req = VideoRequest(
        url="https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui&oid=116294762371214",
        platform="bilibili",
    )
    assert str(req.url) == "https://www.bilibili.com/video/BV1CPXpBYEui"


def test_video_request_rejects_no_bv():
    with pytest.raises(ValueError):
        VideoRequest(url="https://www.bilibili.com/anime/timeline", platform="bilibili")


def test_note_router_request_accepts_watchlater():
    # note.py 里的 VideoRequest 才是 /generate_note 实际使用的请求模型
    from app.routers.note import VideoRequest as NoteVideoRequest

    req = NoteVideoRequest(
        video_url="https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui&oid=116294762371214&spm_id_from=333.881.0.0",
        platform="bilibili",
        quality="fast",
        model_name="test-model",
        provider_id="test-provider",
    )
    assert req.video_url == "https://www.bilibili.com/video/BV1CPXpBYEui"


def test_video_request_youtube_unaffected():
    req = VideoRequest(url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", platform="youtube")
    assert str(req.url) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_video_request_canonicalizes_locale_and_wrappers():
    req_bili = VideoRequest(
        url="https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/?p=2",
        platform="bilibili",
    )
    assert str(req_bili.url) == "https://www.bilibili.com/video/BV1LpD3YsETa?p=2"

    req_xhs = VideoRequest(
        url="https://www.rednote.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB1",
        platform="xiaohongshu",
    )
    assert str(req_xhs.url) == "https://www.xiaohongshu.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB1"

    req_redirect = VideoRequest(
        url="https://www.youtube.com/redirect?q=https%3A%2F%2Fyoutu.be%2FdQw4w9WgXcQ",
        platform="youtube",
    )
    assert str(req_redirect.url) == "https://youtu.be/dQw4w9WgXcQ"
