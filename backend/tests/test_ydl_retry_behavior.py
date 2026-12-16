"""墨舟笔记下载器在 `yt-dlp` 调用边界的重试与超时参数注入校验。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
YT_DOWNLOADER_FILE = BACKEND_ROOT / "app" / "downloaders" / "youtube_downloader.py"


def _bind_stub(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: object) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


class _RecordingYDL:
    captured_options: dict | None = None

    def __init__(self, options: dict) -> None:
        type(self).captured_options = options

    def __enter__(self) -> _RecordingYDL:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def extract_info(self, _url: str, download: bool = True) -> dict:
        _ = download
        return {
            "id": "video-id",
            "title": "Mozhou Boundary Check",
            "duration": 10,
            "thumbnail": None,
            "ext": "m4a",
            "tags": [],
        }


def test_youtube_audio_download_passes_positive_retry_and_timeout_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for pkg in ("app", "app.downloaders", "app.models", "app.services", "app.utils"):
        _bind_stub(monkeypatch, pkg)
    _bind_stub(
        monkeypatch,
        "app.downloaders.base",
        Downloader=type("Downloader", (), {"__init__": lambda self: setattr(self, "cache_data", str(tmp_path))}),
        DownloadQuality=str,
        YDL_RETRY_OPTS={"retries": 3, "fragment_retries": 3, "socket_timeout": 30},
    )
    _bind_stub(monkeypatch, "app.downloaders.youtube_subtitle", YouTubeSubtitleFetcher=object)
    _bind_stub(
        monkeypatch,
        "app.models.notes_model",
        AudioDownloadResult=type("AudioDownloadResult", (), {"__init__": lambda self, **kw: self.__dict__.update(kw)}),
    )
    _bind_stub(monkeypatch, "app.models.transcriber_model", TranscriptResult=object)
    _bind_stub(
        monkeypatch,
        "app.services.proxy_config_manager",
        ProxyConfigManager=type("ProxyConfigManager", (), {"get_proxy_url": lambda self: None}),
    )
    _bind_stub(monkeypatch, "app.utils.path_helper", get_data_dir=lambda: str(tmp_path))
    _bind_stub(monkeypatch, "app.utils.url_parser", extract_video_id=lambda _u, _p: "video-id")

    spec = importlib.util.spec_from_file_location("mozhou_ydl_boundary", YT_DOWNLOADER_FILE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    monkeypatch.setattr(mod.yt_dlp, "YoutubeDL", _RecordingYDL)
    _RecordingYDL.captured_options = None

    mod.YoutubeDownloader().download("https://youtu.be/dQw4w9WgXcQ", str(tmp_path))

    opts = _RecordingYDL.captured_options
    assert opts is not None
    assert opts["retries"] > 0
    assert opts["fragment_retries"] > 0
    assert opts["socket_timeout"] > 0
