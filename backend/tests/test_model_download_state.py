"""墨舟笔记本地模型下载状态跟踪与打包态 `Mozhou` 模型目录解析单元测试。"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

from app.transcriber import model_download_state as ds
from app.utils import path_helper


@pytest.fixture(autouse=True)
def _clean_download_registry() -> None:
    ds.reset_all()


def test_untracked_model_key_returns_idle_row() -> None:
    row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
    assert row == {
        "model_size": "seaco-paraformer-zh",
        "downloaded": False,
        "downloading": False,
        "failed": False,
    }
    assert "error" not in row
    assert ds.is_downloading("funasr") is False


def test_mark_downloading_transitions_active_flag() -> None:
    ds.mark_downloading("funasr")
    assert ds.is_downloading("funasr") is True
    row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
    assert row["downloading"] is True
    assert row["failed"] is False


def test_mark_failed_exposes_diagnostic_reason_when_provided() -> None:
    ds.mark_failed("funasr", "ModelScope Connection Timeout")
    row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
    assert row["failed"] is True
    assert row["downloading"] is False
    assert row["error"] == "ModelScope Connection Timeout"
    assert ds.get_error("funasr") == "ModelScope Connection Timeout"


def test_mark_failed_with_empty_reason_omits_error_key() -> None:
    ds.mark_failed("funasr")
    row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
    assert row["failed"] is True
    assert "error" not in row


def test_on_disk_downloaded_flag_masks_stale_failure_state() -> None:
    ds.mark_failed("funasr", "transient network failure")
    row = ds.status_row("seaco-paraformer-zh", downloaded=True, key="funasr")
    assert row["downloaded"] is True
    assert row["failed"] is False
    assert "error" not in row


def test_mark_done_and_restart_downloading_both_purge_previous_error() -> None:
    ds.mark_failed("funasr", "boom")
    ds.mark_done("funasr")
    assert ds.get_error("funasr") is None
    assert ds.status_row("seaco-paraformer-zh", downloaded=True, key="funasr")["failed"] is False

    ds.mark_failed("funasr", "boom-again")
    ds.mark_downloading("funasr")
    assert ds.get_error("funasr") is None
    retrying = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
    assert retrying["downloading"] is True
    assert retrying["failed"] is False
    assert "error" not in retrying


def test_multiple_model_keys_remain_isolated() -> None:
    ds.mark_failed("funasr", "network err")
    ds.mark_downloading("other-model")

    funasr_row = ds.status_row("seaco-paraformer-zh", downloaded=False, key="funasr")
    other_row = ds.status_row("other-model", downloaded=False)
    assert funasr_row["failed"] is True
    assert funasr_row["error"] == "network err"
    assert other_row["downloading"] is True
    assert other_row["failed"] is False


def test_frozen_model_dir_prefers_mozhou_and_falls_back_only_to_existing_legacy_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MOZHOU_DATA_ROOT", raising=False)
    monkeypatch.delenv("SHIZHI_DATA_ROOT", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    # 全新环境默认落入 AppData/Mozhou/models/<subdir>
    fresh_dir = Path(path_helper.get_model_dir("funasr"))
    assert fresh_dir == tmp_path / "Mozhou" / "models" / "funasr"
    assert fresh_dir.is_dir()

    # 若磁盘仅存在旧版 AppData/BiliNote/models，则兼容复用旧目录避免重复下载大权重
    roaming_legacy = tmp_path / "legacy_roaming"
    legacy_models = roaming_legacy / "BiliNote" / "models"
    legacy_models.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(roaming_legacy))
    reused = Path(path_helper.get_model_dir("funasr"))
    assert reused == legacy_models / "funasr"
