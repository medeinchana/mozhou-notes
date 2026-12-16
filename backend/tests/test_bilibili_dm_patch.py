"""墨舟笔记 B 站 `wbi/playurl` 风控指纹参数补丁单元测试。"""
from __future__ import annotations

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.extractor.bilibili import BilibiliBaseIE

from app.downloaders import bilibili_dm_patch as dm_patch

EXPECTED_DM_FIELDS = frozenset(
    {
        "web_location",
        "dm_img_list",
        "dm_img_str",
        "dm_cover_img_str",
        "dm_img_inter",
    }
)


def test_dm_img_params_provide_complete_fingerprint_schema() -> None:
    generated = dm_patch.build_dm_img_params()
    assert EXPECTED_DM_FIELDS.issubset(generated.keys())
    assert generated["web_location"] == 1550101
    assert generated["dm_img_list"] == "[]"
    assert isinstance(generated["dm_img_str"], str) and len(generated["dm_img_str"]) > 0
    assert isinstance(generated["dm_cover_img_str"], str) and len(generated["dm_cover_img_str"]) > 0


def test_apply_patch_is_strictly_idempotent() -> None:
    assert dm_patch.apply_bilibili_dm_img_patch() is True
    wrapped_once = BilibiliBaseIE._download_playinfo
    assert dm_patch.apply_bilibili_dm_img_patch() is True
    assert BilibiliBaseIE._download_playinfo is wrapped_once


def test_injected_params_enter_wbi_signing_without_clobbering_caller_query() -> None:
    dm_patch.apply_bilibili_dm_img_patch()
    signed_payload: dict[str, object] = {}

    def _capture_wbi(params: dict[str, object], _video_id: str) -> dict[str, object]:
        signed_payload.update(params)
        return params

    extractor = BilibiliBaseIE(YoutubeDL({"quiet": True}))
    extractor._sign_wbi = _capture_wbi
    extractor._download_json = lambda *_a, **_kw: {"code": 0, "data": {"ok": True}}

    extractor._download_playinfo("BV1X9L16oEgB", 4242, headers={}, query={"qn": 64})

    assert EXPECTED_DM_FIELDS.issubset(signed_payload.keys())
    assert signed_payload["web_location"] == 1550101
    assert signed_payload["qn"] == 64
    assert signed_payload["bvid"] == "BV1X9L16oEgB"


def test_patched_method_transparently_forwards_extra_yt_dlp_kwargs() -> None:
    dm_patch.apply_bilibili_dm_img_patch()
    captured: dict[str, object] = {}

    extractor = BilibiliBaseIE(YoutubeDL({"quiet": True}))
    extractor._sign_wbi = lambda params, _vid: captured.update(params) or params
    extractor._download_json = lambda *_a, **_kw: {"code": 0, "data": {"ok": True}}

    # yt-dlp >= 2026.x 会向 _download_playinfo 传入 fatal=False 等新增关键字参数
    extractor._download_playinfo("BV1X9L16oEgB", 4242, headers={}, query={}, fatal=False)
    assert EXPECTED_DM_FIELDS.issubset(captured.keys())
