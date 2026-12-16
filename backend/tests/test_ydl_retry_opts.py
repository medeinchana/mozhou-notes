"""墨舟笔记下载器共享 `YDL_RETRY_OPTS` 重试预算与 AST 装配完整性校验。"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

import pytest
from yt_dlp.utils import RetryManager

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DOWNLOADER_DIR = BACKEND_ROOT / "app" / "downloaders"
YTDLP_DOWNLOADERS = ("youtube_downloader.py", "bilibili_downloader.py")


def _import_real_downloader_base():
    for mod_name in [k for k in sys.modules if k == "app" or k.startswith("app.")]:
        if getattr(sys.modules[mod_name], "__file__", None) is None:
            del sys.modules[mod_name]
    from app.downloaders import base

    return base


def _collect_ydl_opts_literals(source_file: Path) -> list[ast.Dict]:
    syntax_tree = ast.parse(source_file.read_text(encoding="utf-8"))
    literals: list[ast.Dict] = []
    for node in ast.walk(syntax_tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            if any(isinstance(t, ast.Name) and t.id == "ydl_opts" for t in node.targets):
                literals.append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Dict):
            if isinstance(node.target, ast.Name) and node.target.id == "ydl_opts":
                literals.append(node.value)
    return literals


def test_shared_retry_budget_yields_positive_yt_dlp_attempts() -> None:
    base = _import_real_downloader_base()
    configured_retries = base.YDL_RETRY_OPTS["retries"]
    assert RetryManager(configured_retries, lambda *_a, **_k: None).retries > 0
    assert base.YDL_RETRY_OPTS["fragment_retries"] > 0
    assert base.YDL_RETRY_OPTS["socket_timeout"] > 0


def test_yt_dlp_python_api_defaults_to_zero_retries_when_omitted() -> None:
    assert RetryManager(None, lambda *_a, **_k: None).retries == 0


@pytest.mark.parametrize("filename", YTDLP_DOWNLOADERS)
def test_all_downloader_ydl_opts_literals_unpack_shared_retry_opts(filename: str) -> None:
    dict_nodes = _collect_ydl_opts_literals(DOWNLOADER_DIR / filename)
    assert dict_nodes, f"{filename} 中未检测到 ydl_opts 字典定义"

    for node in dict_nodes:
        spread_names = {
            val.id
            for key, val in zip(node.keys, node.values)
            if key is None and isinstance(val, ast.Name)
        }
        assert "YDL_RETRY_OPTS" in spread_names, (
            f"{filename}:{node.lineno} 构造 ydl_opts 时漏展开 **YDL_RETRY_OPTS"
        )
