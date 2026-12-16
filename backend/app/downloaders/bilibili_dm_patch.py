"""墨舟笔记 B 站 `wbi/playurl` 接口风控指纹参数补丁。

针对 B 站播放网关对缺失 `dm_img_*` / `web_location` 参数返回 HTTP 412 的限制，
在 `yt-dlp` 执行 WBI 签名前幂等注入合规浏览器视口参数，且调用方显式传入的查询参数始终优先。
"""
from __future__ import annotations

import base64
import functools
import logging
import secrets
import string
from typing import Any

logger = logging.getLogger(__name__)

_SENTINEL_ATTR = "_mozhou_bili_dm_patched"
_WEB_LOCATION_CODE = 1550101
_DM_INTER_PAYLOAD = '{"ds":[],"wh":[6093,6631,31],"of":[430,760,380]}'
_ALPHABET = string.ascii_letters + string.digits + " -_."


def _encode_gl_fingerprint(min_len: int, max_len: int) -> str:
    span = max_len - min_len + 1
    length = min_len + (secrets.randbelow(span) if span > 1 else 0)
    sample = "".join(_ALPHABET[b % len(_ALPHABET)] for b in secrets.token_bytes(length))
    encoded = base64.b64encode(sample.encode("ascii")).decode("ascii")
    return encoded[:-2] if len(encoded) > 2 else encoded


def build_dm_img_params() -> dict[str, int | str]:
    """生成符合 B 站 Web 播放器 WBI 校验特征的 `dm_img_*` 与 `web_location` 字典。"""
    return {
        "web_location": _WEB_LOCATION_CODE,
        "dm_img_list": "[]",
        "dm_img_str": _encode_gl_fingerprint(16, 64),
        "dm_cover_img_str": _encode_gl_fingerprint(32, 128),
        "dm_img_inter": _DM_INTER_PAYLOAD,
    }


def apply_bilibili_dm_img_patch() -> bool:
    """幂等包装 `BilibiliBaseIE._download_playinfo`，在 WBI 签名前补齐 `dm_img_*` 参数。"""
    try:
        from yt_dlp.extractor.bilibili import BilibiliBaseIE
    except Exception as exc:
        logger.warning("跳过 B 站 playurl 风控补丁（无法导入 yt_dlp 提取器）: %s", exc)
        return False

    target_fn = getattr(BilibiliBaseIE, "_download_playinfo", None)
    if target_fn is None:
        logger.warning("跳过 B 站 playurl 风控补丁（未找到 _download_playinfo）")
        return False

    if getattr(target_fn, _SENTINEL_ATTR, False):
        return True

    @functools.wraps(target_fn)
    def _playinfo_with_dm_fingerprint(
        self: Any,
        bvid: str,
        cid: Any,
        headers: dict[str, str] | None = None,
        query: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        enriched_query = {**build_dm_img_params(), **(query or {})}
        return target_fn(self, bvid, cid, headers=headers, query=enriched_query, **kwargs)

    setattr(_playinfo_with_dm_fingerprint, _SENTINEL_ATTR, True)
    BilibiliBaseIE._download_playinfo = _playinfo_with_dm_fingerprint
    logger.info("已启用 B 站 wbi/playurl 风控指纹补丁")
    return True


__all__ = ["apply_bilibili_dm_img_patch", "build_dm_img_params"]
