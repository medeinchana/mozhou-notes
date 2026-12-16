"""墨舟笔记下载与工具链性能调优单测：分片并发、免 MP3 重编码、分辨率限高、动态登录态与 FFmpeg 内存缓存。"""
from __future__ import annotations

from http.cookiejar import CookieJar
import importlib.util
import os
from pathlib import Path
import sys
import types
from unittest.mock import Mock

import pytest

import ffmpeg_helper

BACKEND_ROOT = Path(__file__).resolve().parents[1]
BASE_FILE = BACKEND_ROOT / "app" / "downloaders" / "base.py"
BILI_FILE = BACKEND_ROOT / "app" / "downloaders" / "bilibili_downloader.py"


def _set_stub(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: object) -> None:
    mod = types.ModuleType(name)
    for key, val in attrs.items():
        setattr(mod, key, val)
    monkeypatch.setitem(sys.modules, name, mod)


class _StubAudioResult:
    def __init__(self, **kwargs: object) -> None:
        self.__dict__.update(kwargs)


class _SpyYoutubeDL:
    recorded_opts: list[dict] = []
    write_video_dir: Path | None = None

    def __init__(self, options: dict) -> None:
        self.options = options
        self.cookiejar = CookieJar()
        type(self).recorded_opts.append(options)

    def __enter__(self) -> _SpyYoutubeDL:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def extract_info(self, _url: str, download: bool = True) -> dict:
        _ = download
        if type(self).write_video_dir is not None:
            (type(self).write_video_dir / "vid.mp4").write_bytes(b"mp4")
        return {
            "id": "vid",
            "title": "Mozhou Course",
            "duration": 12,
            "thumbnail": None,
            "ext": "m4a",
        }


def _load_isolated_bilibili(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for pkg in ("app", "app.downloaders", "app.models", "app.services", "app.utils"):
        _set_stub(monkeypatch, pkg)
    _set_stub(
        monkeypatch,
        "app.downloaders.base",
        Downloader=type("Downloader", (), {"__init__": lambda self: setattr(self, "cache_data", str(tmp_path))}),
        DownloadQuality=str,
        YDL_RETRY_OPTS={
            "retries": 3,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "concurrent_fragment_downloads": 4,
        },
        QUALITY_MAP={"fast": "32", "medium": "64", "slow": "128"},
    )
    _set_stub(monkeypatch, "app.downloaders.bilibili_dm_patch", apply_bilibili_dm_img_patch=lambda: True)
    _set_stub(monkeypatch, "app.downloaders.bilibili_subtitle", BilibiliSubtitleFetcher=object)
    _set_stub(monkeypatch, "app.models.notes_model", AudioDownloadResult=_StubAudioResult)
    _set_stub(monkeypatch, "app.models.transcriber_model", TranscriptResult=object, TranscriptSegment=object)
    _set_stub(monkeypatch, "app.utils.path_helper", get_data_dir=lambda: str(tmp_path))
    _set_stub(monkeypatch, "app.utils.url_parser", extract_video_id=lambda _u, _p: "vid")
    _set_stub(
        monkeypatch,
        "app.services.cookie_manager",
        CookieConfigManager=type("CookieConfigManager", (), {"get": lambda self, _p: None}),
    )
    _set_stub(monkeypatch, "yt_dlp", YoutubeDL=_SpyYoutubeDL)

    spec = importlib.util.spec_from_file_location("mozhou_bili_tuning", BILI_FILE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _SpyYoutubeDL.recorded_opts.clear()
    _SpyYoutubeDL.write_video_dir = None
    return mod


def test_base_retry_opts_enable_parallel_fragment_downloads(monkeypatch: pytest.MonkeyPatch) -> None:
    for pkg in ("app", "app.enmus", "app.models"):
        _set_stub(monkeypatch, pkg)
    _set_stub(monkeypatch, "app.enmus.note_enums", DownloadQuality=str)
    _set_stub(monkeypatch, "app.models.notes_model", AudioDownloadResult=object)
    _set_stub(monkeypatch, "app.models.transcriber_model", TranscriptResult=object)

    spec = importlib.util.spec_from_file_location("mozhou_base_tuning", BASE_FILE)
    assert spec is not None and spec.loader is not None
    base_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base_mod)
    assert base_mod.YDL_RETRY_OPTS["concurrent_fragment_downloads"] >= 2


def test_bilibili_audio_skips_mp3_postprocessor_and_uses_8mib_range_chunks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mod = _load_isolated_bilibili(monkeypatch, tmp_path)
    res = mod.BilibiliDownloader().download("https://www.bilibili.com/video/BV1xx", output_dir=str(tmp_path))

    opts = _SpyYoutubeDL.recorded_opts[-1]
    assert "postprocessors" not in opts
    assert opts["concurrent_fragment_downloads"] >= 2
    assert opts["http_chunk_size"] == 8 * 1024 * 1024
    assert res.file_path.endswith(".m4a")


def test_bilibili_video_resolves_exact_part_id_via_ydl_before_cache_reuse(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mod = _load_isolated_bilibili(monkeypatch, tmp_path)
    (tmp_path / "vid.mp4").write_bytes(b"stale-part-1")
    _SpyYoutubeDL.write_video_dir = tmp_path

    mod.BilibiliDownloader().download_video("https://www.bilibili.com/video/BV1xx?p=2", str(tmp_path))
    assert len(_SpyYoutubeDL.recorded_opts) == 1


def test_bilibili_audio_quality_tiers_map_to_abr_selectors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mod = _load_isolated_bilibili(monkeypatch, tmp_path)
    dl = mod.BilibiliDownloader()

    dl.download("https://www.bilibili.com/video/BV1xx", output_dir=str(tmp_path), quality="fast")
    assert "abr<=80" in _SpyYoutubeDL.recorded_opts[-1]["format"]

    dl.download("https://www.bilibili.com/video/BV1xx", output_dir=str(tmp_path), quality="medium")
    assert "abr<=140" in _SpyYoutubeDL.recorded_opts[-1]["format"]


def test_bilibili_metadata_only_mode_sets_skip_and_ignore_no_formats(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mod = _load_isolated_bilibili(monkeypatch, tmp_path)
    mod.BilibiliDownloader().download(
        "https://www.bilibili.com/video/BV1xx",
        output_dir=str(tmp_path),
        skip_download=True,
    )
    opts = _SpyYoutubeDL.recorded_opts[-1]
    assert opts["skip_download"] is True
    assert opts["ignore_no_formats_error"] is True


def test_bilibili_video_height_caps_respect_detail_flag_and_env_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("VIDEO_MAX_HEIGHT", raising=False)
    mod = _load_isolated_bilibili(monkeypatch, tmp_path)
    _SpyYoutubeDL.write_video_dir = tmp_path
    dl = mod.BilibiliDownloader()

    dl.download_video("https://www.bilibili.com/video/BV1xx", output_dir=str(tmp_path))
    first_opts = _SpyYoutubeDL.recorded_opts[-1]
    assert "height<=720" in first_opts["format"]
    assert first_opts["http_chunk_size"] == 8 * 1024 * 1024

    dl.download_video("https://www.bilibili.com/video/BV1xx", output_dir=str(tmp_path), high_detail=True)
    assert "height<=1080" in _SpyYoutubeDL.recorded_opts[-1]["format"]

    monkeypatch.setenv("VIDEO_MAX_HEIGHT", "480")
    dl.download_video("https://www.bilibili.com/video/BV1xx", output_dir=str(tmp_path), high_detail=True)
    assert "height<=480" in _SpyYoutubeDL.recorded_opts[-1]["format"]


def test_bilibili_refreshes_in_memory_cookies_per_request_without_cookiefile(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mod = _load_isolated_bilibili(monkeypatch, tmp_path)
    cookie_store: dict[str, str] = {}
    observed_jars: list[dict[str, str]] = []

    class _CookieInspectingYDL(_SpyYoutubeDL):
        write_video_dir = tmp_path

        def extract_info(self, url: str, download: bool = True) -> dict:
            assert "cookiefile" not in self.options
            observed_jars.append(
                {c.name: c.value for c in self.cookiejar if c.domain == ".bilibili.com"}
            )
            return super().extract_info(url, download)

    monkeypatch.setattr(mod.yt_dlp, "YoutubeDL", _CookieInspectingYDL)
    monkeypatch.setattr(mod.CookieConfigManager, "get", lambda _self, key: cookie_store.get(key))

    dl = mod.BilibiliDownloader()
    target = "https://www.bilibili.com/video/BV1xx"
    dl.download_video(target, str(tmp_path))

    cookie_store["bilibili"] = "sample=one; other=two="
    dl.download_video(target, str(tmp_path))

    cookie_store["bilibili"] = "sample=updated"
    dl.download(target, str(tmp_path), skip_download=True)

    cookie_store.clear()
    dl.download_video(target, str(tmp_path))

    assert observed_jars == [
        {},
        {"sample": "one", "other": "two="},
        {"sample": "updated"},
        {},
    ]


def test_ffmpeg_helper_caches_ffmpeg_and_ffprobe_until_env_changes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ext = ".exe" if os.name == "nt" else ""
    dir_a = tmp_path / "bin_a"
    dir_b = tmp_path / "bin_b"
    dir_a.mkdir()
    dir_b.mkdir()

    ffmpeg_a = dir_a / f"ffmpeg{ext}"
    ffprobe_a = dir_a / f"ffprobe{ext}"
    ffmpeg_b = dir_b / f"ffmpeg{ext}"
    for binary in (ffmpeg_a, ffprobe_a, ffmpeg_b):
        binary.write_bytes(b"fake-bin")
        binary.chmod(0o755)

    ffmpeg_helper.invalidate_ffmpeg_cache()
    probe_runner = Mock()
    monkeypatch.setattr(ffmpeg_helper.subprocess, "run", probe_runner)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(dir_a))

    assert ffmpeg_helper.check_ffmpeg_exists() is True
    assert Path(ffmpeg_helper.get_ffmpeg_bin()).resolve() == ffmpeg_a.resolve()
    assert Path(ffmpeg_helper.get_ffprobe_bin()).resolve() == ffprobe_a.resolve()
    ffmpeg_helper.ensure_ffmpeg_or_raise()
    # 连续多次检查与获取二进制路径仅触发一次 `ffmpeg -version` 子进程探活
    probe_runner.assert_called_once()

    # 切换 FFMPEG_BIN_PATH 后自动失效并重新解析新路径
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(dir_b))
    assert Path(ffmpeg_helper.get_ffmpeg_bin()).resolve() == ffmpeg_b.resolve()
    assert probe_runner.call_count == 2
