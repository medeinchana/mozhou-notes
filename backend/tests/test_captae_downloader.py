"""Captae 风格多平台与时间段视频下载引擎综合单元测试（全网络 Mock）。"""
from __future__ import annotations

import errno
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from yt_dlp.utils import DownloadError

from app.downloaders import bilibili_downloader as bili_mod
from app.downloaders import douyin_downloader as douyin_mod
from app.downloaders import kuaishou_downloader as ks_mod
from app.downloaders import universal_downloader as univ_mod
from app.downloaders import youtube_downloader as yt_mod
from app.models.audio_model import AudioDownloadResult
from app.routers import media as media_router_mod
from app.services.constant import SUPPORT_PLATFORM_MAP
from app.utils import download_errors as err_mod
from app.utils import link_router as lr


# ======================================================================
# 1. link_router: 分享文案提取 / URL 规范化 / 短链拆包 / 平台路由 / 时间段解析
# ======================================================================


class TestLinkRouter:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (
                "3.85 复制打开抖音，看看【某某的作品】大兔子 # 开放电影 https://v.douyin.com/iRNBho6u/ 07/18 a@B.gO kcN:/ ",
                "https://v.douyin.com/iRNBho6u/",
            ),
            (
                "40 某某发布了一篇小红书笔记，快来看吧！😆 http://xhslink.com/a/AbCdEf，复制本条信息打开【小红书】",
                "http://xhslink.com/a/AbCdEf",
            ),
            (
                "【开放电影幕后-哔哩哔哩】 https://b23.tv/AbC12xy",
                "https://b23.tv/AbC12xy",
            ),
            (
                "https://v.kuaishou.com/AbcDe 某某的作品 复制此消息打开快手！",
                "https://v.kuaishou.com/AbcDe",
            ),
            (
                "Watch this: https://www.youtube.com/watch?v=aqz-KE-bpKQ.",
                "https://www.youtube.com/watch?v=aqz-KE-bpKQ",
            ),
            (
                "(see https://en.wikipedia.org/wiki/Sintel_(film))",
                "https://en.wikipedia.org/wiki/Sintel_(film)",
            ),
            (
                "HTTPS://X.COM/openai/status/1823456789012345678 看看这条",
                "HTTPS://X.COM/openai/status/1823456789012345678",
            ),
            (
                " https://zh.wikipedia.org/wiki/兔子 ",
                "https://zh.wikipedia.org/wiki/兔子",
            ),
            ("纯文本没有任何网址", ""),
            ("https://localhost/internal 不算公开网址", ""),
            ("", ""),
        ],
    )
    def test_extract_first_url(self, raw, expected):
        assert lr.extract_first_url(raw) == expected

    @pytest.mark.parametrize(
        ("src", "expected"),
        [
            (
                "https://www.youtube.com/redirect?q=https%3A%2F%2Fwww.bilibili.com%2Fvideo%2FBV1jT421a72z",
                "https://www.bilibili.com/video/BV1jT421a72z",
            ),
            (
                "https://www.google.com/url?sa=t&url=https%3A%2F%2Fyoutu.be%2FmC73amqYFpQ&ved=1",
                "https://youtu.be/mC73amqYFpQ",
            ),
            (
                "https://www.google.co.jp/url?q=https://vimeo.com/1084537",
                "https://vimeo.com/1084537",
            ),
            (
                "https://l.facebook.com/l.php?u=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DmC73amqYFpQ&h=AT0",
                "https://www.youtube.com/watch?v=mC73amqYFpQ",
            ),
            (
                "https://l.instagram.com/?u=https%3A%2F%2Fyoutu.be%2FmC73amqYFpQ&e=AT1",
                "https://youtu.be/mC73amqYFpQ",
            ),
            (
                "https://out.reddit.com/t3_abc?url=https%3A%2F%2Fv.redd.it%2Fxyz&token=1",
                "https://v.redd.it/xyz",
            ),
            (
                "https://www.youtube.com/redirect?q=javascript:alert(1)",
                "https://www.youtube.com/redirect?q=javascript:alert(1)",
            ),
            (
                "https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/",
                "https://www.bilibili.com/video/BV1LpD3YsETa/",
            ),
            (
                "https://www.bilibili.com/en/video/BV1LpD3YsETa/?p=2",
                "https://www.bilibili.com/video/BV1LpD3YsETa/?p=2",
            ),
            (
                "https://www.bilibili.com/zh-Hant/bangumi/play/ep123",
                "https://www.bilibili.com/bangumi/play/ep123",
            ),
            (
                "https://www.bilibili.com/list/watchlater/?bvid=BV1CPXpBYEui&oid=116294762371214",
                "https://www.bilibili.com/video/BV1CPXpBYEui",
            ),
            (
                "https://www.rednote.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB1&xsec_source=pc_feed",
                "https://www.xiaohongshu.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB1&xsec_source=pc_feed",
            ),
            (
                "https://rednote.com/discovery/item/6b0336bd000000001b01ff7f",
                "https://www.xiaohongshu.com/discovery/item/6b0336bd000000001b01ff7f",
            ),
            (
                "https://www.dropbox.com/scl/fi/r2kd2skcy5ylbbta5y1pz/demo.mp4?dl=0&rlkey=abc",
                "https://www.dropbox.com/scl/fi/r2kd2skcy5ylbbta5y1pz/demo.mp4?dl=1&rlkey=abc",
            ),
            (
                "https://www.dropbox.com/s/nelirfsxnmcfbfh/a.mp4",
                "https://www.dropbox.com/s/nelirfsxnmcfbfh/a.mp4?dl=1",
            ),
            (
                "https://www.dropbox.com/scl/fo/abc/def?dl=0",
                "https://www.dropbox.com/scl/fo/abc/def?dl=0",
            ),
        ],
    )
    def test_canonicalize_url(self, src, expected):
        assert lr.canonicalize_url(src) == expected

    def test_unwrap_short_url_xhs_login_redirect_path(self, monkeypatch):
        landed = (
            "https://www.rednote.com/login?"
            "redirectPath=http%3A%2F%2Fwww.rednote.com%2Fdiscovery%2Fitem%2F6ae4810f000000002501c4bb"
            "%3Fxsec_token%3DAB1%26exSource%3Dnull"
        )
        resp = Mock(url=landed)
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(lr.requests, "get", Mock(return_value=resp))

        result = lr.unwrap_short_url("http://xhslink.com/a/AbCdEf")
        assert result == "https://www.xiaohongshu.com/discovery/item/6ae4810f000000002501c4bb?xsec_token=AB1"

    def test_unwrap_short_url_b23_and_douyin(self, monkeypatch):
        resp_b23 = Mock(url="https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/?p=2")
        resp_b23.__enter__ = Mock(return_value=resp_b23)
        resp_b23.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(lr.requests, "get", Mock(return_value=resp_b23))
        assert lr.unwrap_short_url("https://b23.tv/abc123") == "https://www.bilibili.com/video/BV1LpD3YsETa/?p=2"

        resp_dy = Mock(url="https://www.douyin.com/video/7693510493986868901")
        resp_dy.__enter__ = Mock(return_value=resp_dy)
        resp_dy.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(lr.requests, "get", Mock(return_value=resp_dy))
        assert lr.unwrap_short_url("https://v.douyin.com/iRNBho6u/") == "https://www.douyin.com/video/7693510493986868901"

    @pytest.mark.parametrize(
        ("raw", "platform", "kind", "video_id"),
        [
            ("https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/", "bilibili", "page", "BV1LpD3YsETa"),
            ("3.85 打开抖音 https://v.douyin.com/iRNBho6u/", "douyin", "page", None),
            ("https://www.douyin.com/video/7693510493986868901", "douyin", "page", "7693510493986868901"),
            ("https://www.rednote.com/explore/6b0336bd000000001b01ff7f?xsec_token=AB", "xiaohongshu", "page", "6b0336bd000000001b01ff7f"),
            ("https://youtu.be/dQw4w9WgXcQ", "youtube", "page", "dQw4w9WgXcQ"),
            ("https://www.kuaishou.com/short-video/3xabcd1234", "kuaishou", "page", "3xabcd1234"),
            ("https://x.com/user/status/1823456789012345678", "x", "page", "1823456789012345678"),
            ("https://www.tiktok.com/@creator/video/7693510493986868901", "tiktok", "page", "7693510493986868901"),
            ("https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8", "hls", "hls", "x36xhzz"),
            ("https://cdn.example.com/courses/lesson01.mp4", "direct", "file", "lesson01"),
            ("https://vimeo.com/1084537", "generic", "page", None),
        ],
    )
    def test_resolve_link_all_platforms(self, raw, platform, kind, video_id):
        info = lr.resolve_link(raw)
        assert set(info.keys()) == {"url", "canonical_url", "platform", "kind", "label", "video_id"}
        assert info["platform"] == platform
        assert info["kind"] == kind
        assert info["video_id"] == video_id
        assert info["label"]

    def test_resolve_link_rejects_invalid(self):
        with pytest.raises(ValueError):
            lr.resolve_link("没有链接的文本")
        with pytest.raises(ValueError):
            lr.resolve_link("file:///C:/Windows/win.ini")

    @pytest.mark.parametrize(
        ("section", "expected"),
        [
            (None, None),
            ("", None),
            ("   ", None),
            ("10:00-25:00", (600.0, 1500.0)),
            ("1:02:30-1:15:00", (3750.0, 4500.0)),
            ("60-180", (60.0, 180.0)),
            ("10:00-", (600.0, None)),
            ("*0:12.5-0:45.5", (12.5, 45.5)),
            ("0:00-1:00", (0.0, 60.0)),
        ],
    )
    def test_parse_section_valid(self, section, expected):
        assert lr.parse_section(section) == expected

    @pytest.mark.parametrize(
        "bad",
        [
            "-10-20",
            "25:00-10:00",
            "10:00-10:00",
            "10:99-20:00",
            "1:70:00-2:00:00",
            "abc-def",
            "10-20-30",
            "600",
        ],
    )
    def test_parse_section_invalid(self, bad):
        with pytest.raises(ValueError):
            lr.parse_section(bad)

    def test_ytdlp_download_ranges(self):
        assert lr.ytdlp_download_ranges(None) is None
        fn = lr.ytdlp_download_ranges("10:00-25:00")
        assert callable(fn)
        assert list(fn({}, None)) == [{"start_time": 600.0, "end_time": 1500.0}]

        open_fn = lr.ytdlp_download_ranges("10:00-")
        assert list(open_fn({}, None)) == [{"start_time": 600.0, "end_time": float("inf")}]


# ======================================================================
# 2. download_errors: 15 类结构化错误诊断
# ======================================================================


class TestDownloadErrors:
    @pytest.mark.parametrize(
        ("exc", "url", "expected_code"),
        [
            (RuntimeError("Sign in to confirm your age"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "need_login"),
            (RuntimeError("ERROR: [youtube] Sign in to confirm you're not a bot"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "need_verify"),
            (RuntimeError("This video is DRM protected (Widevine)"), "https://example.com/v", "drm"),
            (RuntimeError("Video is not available in your country (geo-restricted)"), "https://www.bilibili.com/video/BV1xx", "geo"),
            (RuntimeError("SSL: CERTIFICATE_VERIFY_FAILED self-signed certificate"), "https://example.com/v", "blocked"),
            (RuntimeError("ERROR: HTTP Error 404: Not Found"), "https://www.bilibili.com/video/BV1xx", "unavailable"),
            (RuntimeError("ERROR: Unsupported URL: https://unknown.example/abc"), "https://unknown.example/abc", "unsupported"),
            (RuntimeError("ERROR: No video formats found"), "https://example.com/page", "no_media"),
            (RuntimeError("This live event will begin in 2 hours"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "live_upcoming"),
            (RuntimeError("This is a live stream and is currently live"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "live"),
            (RuntimeError("ERROR: HTTP Error 429: Too Many Requests"), "https://www.bilibili.com/video/BV1xx", "rate_limited"),
            (RuntimeError("Read timed out while downloading webpage"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "network"),
            (OSError(errno.ENOSPC, "No space left on device"), "https://example.com/a.mp4", "disk"),
            (RuntimeError("ffprobe and ffmpeg not found. Please install one."), "https://example.com/a.mp4", "tool"),
            (RuntimeError("some totally unprecedented opaque glitch"), "https://example.com/v", "unknown"),
        ],
    )
    def test_all_15_error_codes(self, exc, url, expected_code):
        diag = err_mod.classify_download_error(exc, url=url)
        assert diag["code"] == expected_code
        assert diag["message"]
        assert diag["hint"]
        assert diag["action"]
        assert "raw" in diag
        formatted = err_mod.format_download_error(exc, url=url)
        assert diag["message"] in formatted

    def test_cookie_redaction_and_permission_error(self):
        raw_exc = RuntimeError("HTTP Error 401 SESSDATA=secret_token_1234567890")
        diag = err_mod.classify_download_error(raw_exc, "https://www.bilibili.com/video/BV1xx")
        assert diag["code"] == "need_login"
        assert "secret_token_1234567890" not in diag["raw"]
        assert "设置 → B站设置" in diag["hint"]

        perm_diag = err_mod.classify_download_error(PermissionError("denied"), "")
        assert perm_diag["code"] == "disk"


# ======================================================================
# 3. 各平台下载器升级（Bilibili / YouTube / Kuaishou / Universal）
# ======================================================================


class TestBilibiliUpgrades:
    def test_locale_canonicalized_chunk_size_and_section(self, monkeypatch, tmp_path):
        captured = []

        class FakeYDL:
            def __init__(self, opts):
                captured.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                captured[-1]["_called_url"] = url
                target = tmp_path / "BV1LpD3YsETa_sec_60_120.m4a"
                target.write_bytes(b"audio")
                return {
                    "id": "BV1LpD3YsETa",
                    "title": "B站测试",
                    "duration": 60,
                    "thumbnail": None,
                    "ext": "m4a",
                    "requested_downloads": [{"filepath": str(target)}],
                }

        monkeypatch.setattr(bili_mod.CookieConfigManager, "get", lambda self, p: None)
        monkeypatch.setattr(bili_mod.yt_dlp, "YoutubeDL", FakeYDL)

        dl = bili_mod.BilibiliDownloader()
        res = dl.download(
            "https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/?p=1",
            output_dir=str(tmp_path),
            section="1:00-2:00",
        )
        opts = captured[-1]
        assert opts["_called_url"] == "https://www.bilibili.com/video/BV1LpD3YsETa/?p=1"
        assert opts["http_chunk_size"] == 8388608
        assert callable(opts["download_ranges"])
        assert list(opts["download_ranges"]({}, None)) == [{"start_time": 60.0, "end_time": 120.0}]
        assert res.file_path.endswith("BV1LpD3YsETa_sec_60_120.m4a")


class TestYoutubeOEmbedFallback:
    def test_oembed_public_triggers_alt_player_client_retry(self, monkeypatch, tmp_path):
        calls = []

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                if len(calls) == 1:
                    raise DownloadError("ERROR: [youtube] dQw4w9WgXcQ: HTTP Error 403: Forbidden")
                return {
                    "id": "dQw4w9WgXcQ",
                    "title": "Public Video",
                    "duration": 212,
                    "thumbnail": None,
                    "ext": "m4a",
                    "tags": [],
                }

        monkeypatch.setattr(yt_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(yt_mod.yt_dlp, "YoutubeDL", FakeYDL)
        monkeypatch.setattr(yt_mod.requests, "get", Mock(return_value=Mock(status_code=200)))

        res = yt_mod.YoutubeDownloader().download(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            output_dir=str(tmp_path),
            section="0:10-0:30",
        )
        assert len(calls) == 2
        assert calls[1]["extractor_args"]["youtube"]["player_client"] == ["tv_simply", "web_embedded"]
        assert callable(calls[1]["download_ranges"])
        assert res.video_id == "dQw4w9WgXcQ"
        assert "sec_10_30" in res.file_path

    def test_oembed_not_public_does_not_retry_and_diagnoses(self, monkeypatch, tmp_path):
        calls = []

        class FakeYDL:
            def __init__(self, opts):
                calls.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                raise DownloadError("ERROR: [youtube] dQw4w9WgXcQ: Video unavailable")

        monkeypatch.setattr(yt_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(yt_mod.yt_dlp, "YoutubeDL", FakeYDL)
        monkeypatch.setattr(yt_mod.requests, "get", Mock(return_value=Mock(status_code=404)))

        with pytest.raises(ValueError, match="不存在|删除"):
            yt_mod.YoutubeDownloader().download("https://www.youtube.com/watch?v=dQw4w9WgXcQ", output_dir=str(tmp_path))
        assert len(calls) == 1


class TestKuaishouSection:
    def test_kuaishou_download_with_section_trims_via_ffmpeg(self, monkeypatch, tmp_path):
        fake_raw = {
            "visionVideoDetail": {
                "photo": {
                    "id": "ks12345",
                    "caption": "快手测试视频",
                    "duration": 90,
                    "coverUrl": "https://cdn.example/c.jpg",
                    "photoUrl": "https://cdn.example/v.mp4",
                }
            },
            "tags": [{"name": "教程"}],
        }
        monkeypatch.setattr(ks_mod.KuaiShou, "run", lambda self, url: fake_raw)
        fake_resp = Mock(status_code=200, iter_content=lambda chunk_size: [b"mp4bytes"])
        monkeypatch.setattr(ks_mod.requests, "get", Mock(return_value=fake_resp))

        ffmpeg_cmds = []

        def fake_run(cmd, **kwargs):
            ffmpeg_cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"out-bytes")
            return Mock(returncode=0)

        monkeypatch.setattr(ks_mod.subprocess, "run", fake_run)

        res = ks_mod.KuaiShouDownloader().download(
            "https://v.kuaishou.com/AbcDe 复制打开快手",
            output_dir=str(tmp_path),
            section="0:10-0:25",
        )
        assert res.platform == "kuaishou"
        assert "sec_10_25" in res.file_path
        assert any("-ss" in cmd and "10.0" in cmd and "-t" in cmd and "15.0" in cmd for cmd in ffmpeg_cmds)


class TestUniversalDownloader:
    def test_parse_xhs_initial_state_handles_undefined(self):
        html = (
            '<script>if (window.__INITIAL_STATE__ === undefined) {}</script>'
            '<script>window.__INITIAL_STATE__ = {"a": undefined, "b": "undefined 不变", '
            '"c": [1, undefined], "undefinedKey": 2};</script>'
        )
        parsed = univ_mod.parse_xhs_initial_state(html)
        assert parsed == {"a": None, "b": "undefined 不变", "c": [1, None], "undefinedKey": 2}

    def test_xiaohongshu_short_link_html_stream_extraction(self, monkeypatch, tmp_path):
        note_id = "6b0336bd000000001b01ff7f"
        state = {
            "note": {
                "noteDetailMap": {
                    note_id: {
                        "note": {
                            "noteId": note_id,
                            "type": "video",
                            "title": "小红书硬核干货",
                            "user": {"nickname": "创作者A"},
                            "imageList": [{"urlDefault": "https://sns-img-qc.xhscdn.com/cover.jpg"}],
                            "video": {
                                "capa": {"duration": 95},
                                "media": {
                                    "stream": {
                                        "h264": [{"masterUrl": "https://sns-video-bd.xhscdn.com/stream/demo.mp4"}]
                                    }
                                },
                            },
                        }
                    }
                }
            }
        }
        html = f"<script>window.__INITIAL_STATE__={json.dumps(state).replace('null', 'undefined')}</script>"

        monkeypatch.setattr(
            univ_mod,
            "unwrap_short_url",
            lambda u: f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token=AB1",
        )
        monkeypatch.setattr(univ_mod.CookieConfigManager, "get", lambda self, p: "web_session=fake_xhs_cookie")
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)

        seen_requests = []

        def fake_get(url, **kwargs):
            seen_requests.append((url, kwargs))
            if "xiaohongshu.com" in url:
                return Mock(status_code=200, url=url, text=html, headers={"Content-Type": "text/html"})
            resp = Mock(
                status_code=200,
                headers={"Content-Type": "video/mp4", "Content-Length": "12"},
                iter_content=lambda chunk_size=0: [b"fake-mp4-bin"],
            )
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        monkeypatch.setattr(univ_mod.requests, "get", fake_get)

        def fake_subprocess(cmd, **kwargs):
            if cmd and "ffprobe" in str(cmd[0]).lower():
                return Mock(returncode=0, stdout="95.0\n", stderr="")
            Path(cmd[-1]).write_bytes(b"fake-audio-mp3")
            return Mock(returncode=0, stdout=b"", stderr=b"")

        monkeypatch.setattr(univ_mod.subprocess, "run", fake_subprocess)

        res = univ_mod.UniversalDownloader().download(
            "40 小红书分享 http://xhslink.com/a/AbCdEf，复制打开小红书",
            output_dir=str(tmp_path),
            need_video=True,
        )
        assert res.platform == "xiaohongshu"
        assert res.title == "小红书硬核干货"
        assert res.video_id == note_id
        assert res.file_path.endswith(".mp3")
        assert res.video_path and res.video_path.endswith(".mp4")
        assert seen_requests[0][1]["headers"]["Cookie"] == "web_session=fake_xhs_cookie"

    def test_xiaohongshu_fallback_to_ytdlp_when_no_state(self, monkeypatch, tmp_path):
        captured = []

        class FakeYDL:
            def __init__(self, opts):
                captured.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                out = tmp_path / "6b0336bd000000001b01ff7f.m4a"
                out.write_bytes(b"xhs-audio")
                return {
                    "id": "6b0336bd000000001b01ff7f",
                    "title": "Fallback Note",
                    "duration": 30,
                    "ext": "m4a",
                    "requested_downloads": [{"filepath": str(out)}],
                }

        monkeypatch.setattr(univ_mod.CookieConfigManager, "get", lambda self, p: "a1=abc")
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: "http://127.0.0.1:7890")
        monkeypatch.setattr(univ_mod.requests, "get", Mock(return_value=Mock(status_code=200, url="https://www.xiaohongshu.com/explore/6b0336bd000000001b01ff7f", text="<html>no state</html>")))
        monkeypatch.setattr(univ_mod.yt_dlp, "YoutubeDL", FakeYDL)

        res = univ_mod.UniversalDownloader().download(
            "https://www.xiaohongshu.com/explore/6b0336bd000000001b01ff7f",
            output_dir=str(tmp_path),
        )
        assert res.title == "Fallback Note"
        assert captured[0]["proxy"] == "http://127.0.0.1:7890"
        assert captured[0]["concurrent_fragment_downloads"] == 8

    def test_x_tiktok_generic_ytdlp_with_8_fragments_and_section(self, monkeypatch, tmp_path):
        captured = []

        class FakeYDL:
            def __init__(self, opts):
                captured.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                out = tmp_path / "1823456789_sec_5_15.mp4"
                out.write_bytes(b"video-data")
                return {
                    "id": "1823456789",
                    "title": "X Clip",
                    "duration": 10,
                    "ext": "mp4",
                    "requested_downloads": [{"filepath": str(out)}],
                }

        monkeypatch.setattr(univ_mod.CookieConfigManager, "get", lambda self, p: None)
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(univ_mod.yt_dlp, "YoutubeDL", FakeYDL)

        video_path = univ_mod.UniversalDownloader().download_video(
            "https://x.com/user/status/1823456789",
            output_dir=str(tmp_path),
            section="5-15",
        )
        assert video_path.endswith("1823456789_sec_5_15.mp4")
        assert captured[0]["concurrent_fragment_downloads"] == 8
        assert callable(captured[0]["download_ranges"])

    def test_hls_falls_back_to_ffmpeg_with_section(self, monkeypatch, tmp_path):
        class FailingYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                raise DownloadError("ERROR: Unsupported HLS variant")

        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(univ_mod.CookieConfigManager, "get", lambda self, p: None)
        monkeypatch.setattr(univ_mod.yt_dlp, "YoutubeDL", FailingYDL)

        cmds = []

        def fake_run(cmd, **kwargs):
            cmds.append(cmd)
            if "ffprobe" in str(cmd[0]).lower():
                return Mock(returncode=0, stdout="120.0\n", stderr="")
            Path(cmd[-1]).write_bytes(b"hls-mp4-data")
            return Mock(returncode=0, stdout=b"", stderr=b"")

        monkeypatch.setattr(univ_mod.subprocess, "run", fake_run)

        video_path = univ_mod.UniversalDownloader().download_video(
            "https://cdn.example.com/live/master.m3u8",
            output_dir=str(tmp_path),
            section="1:00-3:00",
        )
        assert Path(video_path).is_file()
        assert any("-ss" in c and "60.0" in c and "-t" in c and "120.0" in c for c in cmds)

    def test_direct_mp4_streaming_and_audio_extract_with_section(self, monkeypatch, tmp_path):
        resp = Mock(
            status_code=200,
            headers={"Content-Type": "video/mp4", "Content-Length": "16"},
            iter_content=lambda chunk_size=0: [b"01234567", b"89abcdef"],
        )
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(univ_mod.requests, "get", Mock(return_value=resp))
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)

        ffmpeg_cmds = []

        def fake_run(cmd, **kwargs):
            ffmpeg_cmds.append(cmd)
            if "ffprobe" in str(cmd[0]).lower():
                return Mock(returncode=0, stdout="20.0\n", stderr="")
            Path(cmd[-1]).write_bytes(b"extracted-mp3")
            return Mock(returncode=0, stdout=b"", stderr=b"")

        monkeypatch.setattr(univ_mod.subprocess, "run", fake_run)

        res = univ_mod.UniversalDownloader().download(
            "https://cdn.example.com/lectures/chapter1.mp4",
            output_dir=str(tmp_path),
            quality="medium",
            section="0:10-0:30",
        )
        assert res.platform == "direct"
        assert res.file_path.endswith(".mp3")
        assert Path(res.file_path).is_file()
        assert any("-vn" in c and "-ss" in c and "10.0" in c and "-t" in c and "20.0" in c for c in ffmpeg_cmds)

    def test_direct_m4a_skips_transcode_and_html_rejected(self, monkeypatch, tmp_path):
        resp_audio = Mock(
            status_code=200,
            headers={"Content-Type": "audio/mp4", "Content-Length": "8"},
            iter_content=lambda chunk_size=0: [b"m4abytes"],
        )
        resp_audio.__enter__ = Mock(return_value=resp_audio)
        resp_audio.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(univ_mod.requests, "get", Mock(return_value=resp_audio))
        monkeypatch.setattr(univ_mod.ProxyConfigManager, "get_proxy_url", lambda self: None)
        monkeypatch.setattr(univ_mod, "_probe_duration", lambda p: 45.0)

        res = univ_mod.UniversalDownloader().download(
            "https://cdn.example.com/podcast/ep1.m4a",
            output_dir=str(tmp_path),
        )
        assert res.file_path.endswith(".m4a")
        assert res.duration == 45.0

        resp_html = Mock(
            status_code=200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            iter_content=lambda chunk_size=0: [b"<html>404</html>"],
        )
        resp_html.__enter__ = Mock(return_value=resp_html)
        resp_html.__exit__ = Mock(return_value=False)
        monkeypatch.setattr(univ_mod.requests, "get", Mock(return_value=resp_html))

        with pytest.raises(ValueError, match="未找到可下载"):
            univ_mod.UniversalDownloader().download(
                "https://cdn.example.com/fake/ep2.mp4",
                output_dir=str(tmp_path),
            )


# ======================================================================
# 4. SUPPORT_PLATFORM_MAP 与 /api/media/download API 端到端测试
# ======================================================================


def test_support_platform_map_covers_all_required_platforms():
    expected = {
        "bilibili",
        "douyin",
        "youtube",
        "kuaishou",
        "xiaohongshu",
        "x",
        "tiktok",
        "hls",
        "direct",
        "generic",
        "local",
    }
    assert expected.issubset(set(SUPPORT_PLATFORM_MAP.keys()))


class TestMediaDownloadAPI:
    def _make_client(self, monkeypatch, tmp_path, fake_downloader):
        data_dir = tmp_path / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(media_router_mod, "get_data_dir", lambda: str(data_dir))
        monkeypatch.setattr(univ_mod, "get_data_dir", lambda: str(data_dir))
        manager = univ_mod.MediaDownloadManager(
            max_workers=1,
            output_dir=data_dir / "downloads",
            downloader_resolver=lambda _platform: fake_downloader,
        )
        monkeypatch.setattr(media_router_mod, "media_download_manager", manager)

        app = FastAPI()
        app.include_router(media_router_mod.router, prefix="/api")
        return TestClient(app), manager, data_dir

    def test_download_video_and_list_in_media_zone(self, monkeypatch, tmp_path):
        class FakeDownloader:
            def download_video(self, video_url, output_dir=None, section=None):
                out = Path(output_dir) / "BV1LpD3YsETa.mp4"
                out.write_bytes(b"fake-video-payload")
                return str(out)

            def download(self, video_url, output_dir=None, quality="medium", need_video=False, skip_download=False, section=None):
                out = Path(output_dir) / "BV1LpD3YsETa.mp3"
                out.write_bytes(b"fake-audio-payload")
                return AudioDownloadResult(
                    file_path=str(out),
                    title="音频标题",
                    duration=12,
                    cover_url=None,
                    platform="bilibili",
                    video_id="BV1LpD3YsETa",
                    raw_info={},
                )

        client, manager, _ = self._make_client(monkeypatch, tmp_path, FakeDownloader())

        # 启动独立视频下载（支持分享文案 + section）
        resp = client.post(
            "/api/media/download",
            json={
                "url": "【测试视频】 https://www.bilibili.com/zh-Hans/video/BV1LpD3YsETa/",
                "audio_only": False,
                "quality": "medium",
                "section": "0:10-0:30",
            },
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["code"] == 0
        start_data = payload["data"]
        assert start_data["platform"] == "bilibili"
        assert start_data["label"] == "哔哩哔哩视频"
        assert start_data["url"] == "https://www.bilibili.com/video/BV1LpD3YsETa/"
        job_id = start_data["job_id"]

        manager.wait(job_id, timeout=5.0)

        # 查询单任务状态
        single = client.get(f"/api/media/download/{job_id}").json()
        assert single["code"] == 0
        job = single["data"]
        assert job["status"] == "done"
        assert job["progress"] == 100
        assert job["media_url"] == "/media/downloads/BV1LpD3YsETa.mp4"
        assert job["section"] == "0:10-0:30"

        # 查询任务列表
        listing = client.get("/api/media/downloads").json()
        assert listing["code"] == 0
        assert len(listing["data"]) == 1
        assert listing["data"][0]["job_id"] == job_id

        # 验证已下载文件自动出现在「视频区」GET /api/media
        media_list = client.get("/api/media").json()
        assert media_list["code"] == 0
        names = [item["name"] for item in media_list["data"]["items"]]
        assert "BV1LpD3YsETa.mp4" in names

    def test_download_audio_only_and_error_cases(self, monkeypatch, tmp_path):
        class FailingThenAudioDownloader:
            def download_video(self, video_url, output_dir=None, section=None):
                raise RuntimeError("ERROR: HTTP Error 429: Too Many Requests")

            def download(self, video_url, output_dir=None, quality="medium", need_video=False, skip_download=False, section=None):
                out = Path(output_dir) / "audio_only.mp3"
                out.write_bytes(b"mp3-bytes")
                return AudioDownloadResult(
                    file_path=str(out),
                    title="纯音频课程",
                    duration=30,
                    cover_url=None,
                    platform="youtube",
                    video_id="dQw4w9WgXcQ",
                    raw_info={},
                )

        client, manager, _ = self._make_client(monkeypatch, tmp_path, FailingThenAudioDownloader())

        # 无效链接 -> 400
        bad_url = client.post("/api/media/download", json={"url": "not a link"}).json()
        assert bad_url["code"] == 400

        # 无效时间段 -> 400
        bad_sec = client.post(
            "/api/media/download",
            json={"url": "https://youtu.be/dQw4w9WgXcQ", "section": "20:00-10:00"},
        ).json()
        assert bad_sec["code"] == 400

        # 不存在的 job_id -> 404
        missing = client.get("/api/media/download/nonexistent").json()
        assert missing["code"] == 404

        # 纯音频下载成功
        ok_resp = client.post(
            "/api/media/download",
            json={"url": "https://youtu.be/dQw4w9WgXcQ", "audio_only": True},
        ).json()
        job_id = ok_resp["data"]["job_id"]
        manager.wait(job_id, timeout=5.0)
        job = client.get(f"/api/media/download/{job_id}").json()["data"]
        assert job["status"] == "done"
        assert job["audio_only"] is True
        assert job["title"] == "纯音频课程"
        assert job["media_url"] == "/media/downloads/audio_only.mp3"

        # 下载失败时记录结构化中文错误与建议
        fail_resp = client.post(
            "/api/media/download",
            json={"url": "https://youtu.be/dQw4w9WgXcQ", "audio_only": False},
        ).json()
        fail_id = fail_resp["data"]["job_id"]
        manager.wait(fail_id, timeout=5.0)
        failed_job = client.get(f"/api/media/download/{fail_id}").json()["data"]
        assert failed_job["status"] == "failed"
        assert "频繁" in failed_job["message"] or "429" in failed_job["message"]
        assert failed_job["hint"]
