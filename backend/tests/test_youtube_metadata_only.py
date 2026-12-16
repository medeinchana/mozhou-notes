"""墨舟笔记 YouTube 仅元信息探测模式（`skip_download=True`）回归单测。"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
YT_MODULE_FILE = BACKEND_ROOT / "app" / "downloaders" / "youtube_downloader.py"


def _register_stub(monkeypatch: pytest.MonkeyPatch, module_name: str, **exports: object) -> None:
    mod = types.ModuleType(module_name)
    for attr, val in exports.items():
        setattr(mod, attr, val)
    monkeypatch.setitem(sys.modules, module_name, mod)


class _StubBaseDownloader:
    def __init__(self) -> None:
        self.cache_data = "/tmp"


class _StubAudioResult:
    def __init__(self, **fields: object) -> None:
        self.__dict__.update(fields)


class _MetadataOnlyYDL:
    """捕获传入 `YoutubeDL` 的配置字典，并模拟仅元信息模式下 `ext=None` 的返回载荷。"""

    last_opts: dict | None = None

    def __init__(self, opts: dict) -> None:
        type(self).last_opts = opts

    def __enter__(self) -> _MetadataOnlyYDL:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def extract_info(self, _url: str, download: bool = True) -> dict:
        _ = download
        return {
            "id": "CJ4ndXv3CkY",
            "title": "Mozhou Lecture",
            "duration": 2231,
            "thumbnail": "https://img.example.invalid/cover.jpg",
            "ext": None,
            "tags": [],
        }


@pytest.fixture
def isolated_yt_module(monkeypatch: pytest.MonkeyPatch):
    for pkg in ("app", "app.downloaders", "app.models", "app.services", "app.utils"):
        _register_stub(monkeypatch, pkg)
    _register_stub(
        monkeypatch,
        "app.downloaders.base",
        Downloader=_StubBaseDownloader,
        DownloadQuality=str,
        YDL_RETRY_OPTS={"retries": 3, "fragment_retries": 3, "socket_timeout": 30},
    )
    _register_stub(monkeypatch, "app.downloaders.youtube_subtitle", YouTubeSubtitleFetcher=object)
    _register_stub(monkeypatch, "app.models.notes_model", AudioDownloadResult=_StubAudioResult)
    _register_stub(monkeypatch, "app.models.transcriber_model", TranscriptResult=object)
    _register_stub(
        monkeypatch,
        "app.services.proxy_config_manager",
        ProxyConfigManager=type("ProxyConfigManager", (), {"get_proxy_url": lambda self: None}),
    )
    _register_stub(monkeypatch, "app.utils.path_helper", get_data_dir=lambda: "/tmp")
    _register_stub(monkeypatch, "app.utils.url_parser", extract_video_id=lambda _u, _p: "CJ4ndXv3CkY")

    spec = importlib.util.spec_from_file_location("mozhou_yt_meta_test", YT_MODULE_FILE)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.yt_dlp, "YoutubeDL", _MetadataOnlyYDL)
    _MetadataOnlyYDL.last_opts = None
    return mod


def test_skip_download_enables_ignore_no_formats_error(isolated_yt_module, tmp_path: Path) -> None:
    isolated_yt_module.YoutubeDownloader().download(
        "https://www.youtube.com/watch?v=CJ4ndXv3CkY",
        output_dir=str(tmp_path),
        skip_download=True,
    )
    assert _MetadataOnlyYDL.last_opts is not None
    assert _MetadataOnlyYDL.last_opts.get("ignore_no_formats_error") is True


def test_null_ext_during_metadata_probe_defaults_to_m4a(isolated_yt_module, tmp_path: Path) -> None:
    res = isolated_yt_module.YoutubeDownloader().download(
        "https://www.youtube.com/watch?v=CJ4ndXv3CkY",
        output_dir=str(tmp_path),
        skip_download=True,
    )
    assert res.file_path.endswith(".m4a")
    assert "None" not in res.file_path


def test_regular_audio_download_keeps_strict_bestaudio_selector(isolated_yt_module, tmp_path: Path) -> None:
    isolated_yt_module.YoutubeDownloader().download(
        "https://www.youtube.com/watch?v=CJ4ndXv3CkY",
        output_dir=str(tmp_path),
    )
    opts = _MetadataOnlyYDL.last_opts or {}
    assert "bestaudio" in opts.get("format", "")
    assert "ignore_no_formats_error" not in opts
