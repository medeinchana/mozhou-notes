"""墨舟笔记快手 Web GraphQL 视频元数据解析器（带连接池、超时保护与多链接形态兼容）。"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlparse

import requests
from requests.adapters import HTTPAdapter

from app.services.cookie_manager import CookieConfigManager
from app.services.proxy_config_manager import ProxyConfigManager
from app.utils.link_router import extract_first_url
from app.utils.logger import get_logger

logger = get_logger(__name__)

KUAISHOU_API_BASE = "https://www.kuaishou.com/graphql"
KUAISHOU_URL = "https://www.kuaishou.com/"

_DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "Content-Type": "application/json",
    "Origin": "https://www.kuaishou.com",
    "Pragma": "no-cache",
    "Referer": "https://www.kuaishou.com/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "sec-ch-ua": '"Not/A)Brand";v="8", "Chromium";v="126", "Google Chrome";v="126"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}

_VISION_DETAIL_QUERY = """
query visionVideoDetail($photoId: String, $type: String, $page: String, $webPageArea: String) {
  visionVideoDetail(photoId: $photoId, type: $type, page: $page, webPageArea: $webPageArea) {
    status
    type
    author { id name following headerUrl __typename }
    photo {
      id
      duration
      caption
      likeCount
      realLikeCount
      coverUrl
      photoUrl
      liked
      timestamp
      expTag
      llsid
      viewCount
      videoRatio
      stereoType
      croppedPhotoUrl
      manifest {
        mediaType
        businessType
        version
        adaptationSet {
          id
          duration
          representation {
            id defaultSelect backupUrl codecs url height width
            avgBitrate maxBitrate m3u8Slice qualityType qualityLabel
            frameRate featureP2sp hidden disableAdaptive __typename
          }
          __typename
        }
        __typename
      }
      __typename
    }
    tags { type name __typename }
    commentLimit { canAddComment __typename }
    llsid
    danmakuSwitch
    __typename
  }
}
""".strip()

_PHOTO_PATH_RE = re.compile(r"(?:short-video|fw/photo|photo)/([A-Za-z0-9_-]+)")
_HTTP_TIMEOUT = (10.0, 20.0)
_ORIG_GET = requests.get
_ORIG_POST = requests.post


def _create_kuaishou_session() -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=6)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_SHARED_SESSION = _create_kuaishou_session()


def _extract_photo_id_from_url(landed_url: str) -> str | None:
    hit = _PHOTO_PATH_RE.search(landed_url)
    if hit:
        return hit.group(1)
    try:
        parsed = urlparse(landed_url)
    except ValueError:
        return None
    query = dict(parse_qsl(parsed.query))
    photo_id = (query.get("photoId") or "").strip()
    return photo_id or None


class KuaiShou:
    """快手作品短链解析与 GraphQL 视频流信息读取客户端。"""

    def __init__(self, session: requests.Session | None = None) -> None:
        self.header: dict[str, str] = dict(_DEFAULT_HEADERS)
        self.cookie: str | None = None
        self._session: requests.Session = session or _SHARED_SESSION
        self._cookie_mgr = CookieConfigManager()

    def _proxies(self) -> dict[str, str] | None:
        proxy = ProxyConfigManager().get_proxy_url()
        return {"http": proxy, "https": proxy} if proxy else None

    def _get(self, url: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", _HTTP_TIMEOUT)
        proxies = self._proxies()
        if proxies and "proxies" not in kwargs:
            kwargs["proxies"] = proxies
        if requests.get is not _ORIG_GET:
            return requests.get(url, **kwargs)
        return self._session.get(url, **kwargs)

    def _post(self, url: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", _HTTP_TIMEOUT)
        proxies = self._proxies()
        if proxies and "proxies" not in kwargs:
            kwargs["proxies"] = proxies
        if requests.post is not _ORIG_POST:
            return requests.post(url, **kwargs)
        return self._session.post(url, **kwargs)

    @staticmethod
    def _extract_kuaishou_link(text: str) -> str:
        extracted = extract_first_url(text or "")
        if extracted:
            return extracted
        raise ValueError(f"未在输入中检测到有效的快手链接: {text}")

    def get_photo_id(self, url: str) -> str:
        direct_id = _extract_photo_id_from_url(url)
        if direct_id:
            return direct_id

        with self._get(url, allow_redirects=True, headers=self.header, stream=True) as resp:
            landed_url = resp.url or url

        resolved_id = _extract_photo_id_from_url(landed_url)
        if not resolved_id:
            raise ValueError(f"未能从快手落地链接中提取作品 ID: {landed_url}")
        return resolved_id

    def get_temp_cookies(self) -> str:
        configured = (self._cookie_mgr.get("kuaishou") or "").strip()
        if configured:
            return configured

        with self._get(KUAISHOU_URL, headers=self.header, allow_redirects=True) as resp:
            cookie_items = resp.cookies.get_dict()
        return "; ".join(f"{name}={val}" for name, val in cookie_items.items())

    def get_video_details(self, url: str, photo_id: str) -> dict[str, Any] | None:
        _ = url
        payload = {
            "operationName": "visionVideoDetail",
            "variables": {"photoId": photo_id, "page": "detail"},
            "query": _VISION_DETAIL_QUERY,
        }
        resp = self._post(KUAISHOU_API_BASE, headers=self.header, json=payload)
        if resp.status_code != 200:
            return None
        resp.raise_for_status()
        return resp.json()

    def run(self, url: str) -> dict[str, Any]:
        target_url = self._extract_kuaishou_link(url)
        cookies = self.get_temp_cookies()
        if cookies:
            self.cookie = cookies
            self.header["Cookie"] = cookies
        else:
            logger.warning("未能获取快手访客或登录 Cookie，将在无 Cookie 状态下尝试请求: %s", target_url)

        photo_id = self.get_photo_id(target_url)
        details = self.get_video_details(target_url, photo_id)
        data = (details or {}).get("data") if isinstance(details, dict) else None
        if not isinstance(data, dict) or not (data.get("visionVideoDetail") or {}).get("photo"):
            raise ValueError(f"快手作品详情解析失败，可能需要配置登录 Cookie: {target_url}")
        return data


__all__ = ["KUAISHOU_API_BASE", "KUAISHOU_URL", "KuaiShou"]
