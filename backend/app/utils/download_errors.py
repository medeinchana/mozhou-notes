"""15 类下载错误诊断：将 yt-dlp / HTTP / FFmpeg / 磁盘报错转为结构化中文提示。"""
from __future__ import annotations

import errno
import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

ERROR_CODES = (
    "need_login",
    "need_verify",
    "drm",
    "geo",
    "blocked",
    "unavailable",
    "unsupported",
    "no_media",
    "live_upcoming",
    "live",
    "rate_limited",
    "network",
    "disk",
    "tool",
    "unknown",
)

_ACTION_MAP: Dict[str, str] = {
    "need_login": "login",
    "need_verify": "verify",
    "drm": "none",
    "geo": "retry",
    "blocked": "retry",
    "unavailable": "none",
    "unsupported": "use_extension",
    "no_media": "none",
    "live_upcoming": "wait_live",
    "live": "record_live",
    "rate_limited": "auto_retry",
    "network": "retry",
    "disk": "change_dir",
    "tool": "repair",
    "unknown": "copy_error",
}

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_HTTP_STATUS_RE = re.compile(
    r"(?:http error |status[= ]|status code |返回 |http |server returned |response status: )(\d{3})\b"
)
_COOKIE_REDACT_RE = re.compile(
    r"(?i)(cookie\s*[:=]\s*|sessdata=|ttwid=|web_session=|a1=)([^\s;,'\"]{6,})"
)

_SITE_DOMAINS: Tuple[Tuple[str, str, str], ...] = (
    ("bilibili.com", "哔哩哔哩", "B站设置"),
    ("b23.tv", "哔哩哔哩", "B站设置"),
    ("bili2233.cn", "哔哩哔哩", "B站设置"),
    ("douyin.com", "抖音", "抖音设置"),
    ("iesdouyin.com", "抖音", "抖音设置"),
    ("xiaohongshu.com", "小红书", "小红书设置"),
    ("xhslink.com", "小红书", "小红书设置"),
    ("rednote.com", "小红书", "小红书设置"),
    ("youtube.com", "YouTube", ""),
    ("youtu.be", "YouTube", ""),
    ("kuaishou.com", "快手", ""),
    ("x.com", "X", ""),
    ("twitter.com", "X", ""),
    ("tiktok.com", "TikTok", ""),
    ("instagram.com", "Instagram", ""),
    ("vimeo.com", "Vimeo", ""),
    ("weibo.com", "微博", ""),
    ("weibo.cn", "微博", ""),
    ("twitch.tv", "Twitch", ""),
)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _redact_secrets(text: str) -> str:
    return _COOKIE_REDACT_RE.sub(r"\1***", text)


def _tail_raw(text: str, max_lines: int = 12, max_chars: int = 4000) -> str:
    cleaned = _redact_secrets(_strip_ansi(text))
    lines = [line.rstrip() for line in cleaned.splitlines() if line.strip()]
    tail = "\n".join(lines[-max_lines:])
    if len(tail) > max_chars:
        tail = tail[-max_chars:]
    return tail


def _clean_last_line(text: str) -> str:
    cleaned = _strip_ansi(text)
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    picked = ""
    for line in reversed(lines):
        if "error" in line.lower():
            picked = line
            break
    if not picked and lines:
        picked = lines[-1]

    for prefix in ("ERROR:", "Error:", "error:"):
        if picked.startswith(prefix):
            picked = picked[len(prefix):].strip()

    if picked.startswith("[") and "] " in picked:
        rest = picked.split("] ", 1)[1]
        if ": " in rest:
            left, right = rest.split(": ", 1)
            if " " not in left and len(left) < 64:
                rest = right
        picked = rest

    for marker in ("; please report this issue", " please report this issue"):
        if marker in picked:
            picked = picked.split(marker, 1)[0]
    picked = picked.rstrip(";, ").strip()
    return _redact_secrets(picked[:200]) or "下载失败"


def _focus_error_text(text: str) -> str:
    cleaned = _strip_ansi(text)
    err_lines = []
    continuing = False
    for line in cleaned.splitlines():
        if "ERROR" in line or "errorCode=" in line or "Exception:" in line:
            err_lines.append(line)
            continuing = "ERROR" in line
        elif (
            continuing
            and line.strip()
            and "WARNING" not in line
            and not line.lstrip().startswith("[")
        ):
            err_lines.append(line)
        else:
            continuing = False
    target = "\n".join(err_lines) if err_lines else cleaned
    return target.lower().replace("\u2019", "'").replace("\u2018", "'")


def _detect_site(url: str) -> Tuple[Optional[str], str]:
    if not url:
        return None, ""
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return None, ""
    if host.startswith("www."):
        host = host[4:]
    for domain, label, settings_tab in _SITE_DOMAINS:
        if host == domain or host.endswith(f".{domain}"):
            return label, settings_tab
    return None, ""


def _http_status(lower_text: str) -> Optional[int]:
    match = _HTTP_STATUS_RE.search(lower_text)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _has_any(text: str, keywords: Tuple[str, ...]) -> bool:
    return any(key in text for key in keywords)


def _is_geo_error(lower_err: str) -> bool:
    if _has_any(
        lower_err,
        (
            "not available from your location",
            "available in your country",
            "available in your region",
            "not available in your area",
            "geo restriction",
            "geo-restriction",
            "geo restricted",
            "geo-restricted",
            "geoblock",
            "geo blocked",
            "geolocation",
            "use a vpn or a proxy server",
        ),
    ):
        return True
    idx = 0
    marker = "only available in "
    while True:
        pos = lower_err.find(marker, idx)
        if pos == -1:
            return False
        after = lower_err[pos + len(marker):]
        if not after.startswith("the app") and not after.startswith("app"):
            return True
        idx = pos + len(marker)


def _cookie_hint(site: Optional[str], settings_tab: str, verify: bool = False) -> str:
    if settings_tab:
        if verify:
            return f"请在浏览器中打开该{site}页面完成验证后，前往「设置 → {settings_tab}」更新浏览器 Cookie 再重试。"
        return f"请在「设置 → {settings_tab}」保存有效的浏览器 Cookie 后重试；如已保存请重新复制更新。"
    if site:
        if verify:
            return f"请先在浏览器打开该 {site} 页面通过人机验证，或检查代理/节点后重试。"
        return f"该内容需要登录 {site} 账号或补充有效 Cookie 后访问。"
    if verify:
        return "请先在浏览器中打开目标页面完成人机验证，或更换网络节点后重试。"
    return "请确认账号登录状态或配置对应站点 Cookie 后重试。"


def _build_result(
    code: str,
    message: str,
    hint: str,
    raw: str,
    site: Optional[str],
) -> Dict[str, Any]:
    return {
        "code": code,
        "message": message,
        "hint": hint,
        "action": _ACTION_MAP.get(code, "copy_error"),
        "raw": _tail_raw(raw),
        "site": site,
    }


def _classify_code(exc: Any, raw_text: str, url: str) -> Tuple[str, Optional[str]]:
    # 先根据 Python 异常类型识别磁盘与超时错误
    if isinstance(exc, PermissionError):
        return "disk", "没有权限写入下载目录"
    if isinstance(exc, OSError):
        err_no = getattr(exc, "errno", None)
        if err_no in (errno.ENOSPC, getattr(errno, "EDQUOT", 122)):
            return "disk", "保存位置的磁盘空间已满"
        if err_no in (errno.EACCES, errno.EPERM, errno.EROFS):
            return "disk", "没有权限写入保存位置（目录只读或权限不足）"
    if isinstance(exc, TimeoutError):
        return "network", "网络连接超时"

    all_lower = _strip_ansi(raw_text).lower().replace("\u2019", "'").replace("\u2018", "'")
    err_lower = _focus_error_text(raw_text)
    status = _http_status(err_lower) or _http_status(all_lower)
    site, _ = _detect_site(url)

    # 1. 组件缺失或损坏 (tool)
    if (
        _has_any(
            err_lower,
            (
                "ffmpeg not found",
                "ffprobe not found",
                "ffprobe and ffmpeg not found",
                "ffmpeg is not installed",
                "--ffmpeg-location",
                "unknown encoder",
                "encoder not found",
                "no such option:",
                "没有找到 ffmpeg",
                "没有找到 yt-dlp",
                "未检测到 ffmpeg",
            ),
        )
        or _has_any(
            all_lower,
            (
                "modulenotfounderror",
                "importerror:",
                "exec format error",
                "no such option:",
            ),
        )
        or (
            _has_any(
                all_lower,
                (
                    "no supported javascript runtime",
                    "javascript runtime could be found",
                    "challenge solving failed",
                ),
            )
            and _has_any(
                err_lower,
                (
                    "this video is not available",
                    "requested format is not available",
                    "no video formats found",
                ),
            )
        )
    ):
        return "tool", None

    # 2. 直播未开始 (live_upcoming)
    if _has_any(
        err_lower,
        (
            "live event will begin",
            "premieres in",
            "premiere will begin",
            "is not currently live",
            "stream has not started",
            "live event has not started",
            "waiting for scheduled stream",
            "has not yet started",
            "channel offline",
            "直播还没开始",
            "首映还没开始",
        ),
    ):
        return "live_upcoming", None

    # 3. 正在直播 (live)
    if _has_any(
        err_lower,
        (
            "is currently live",
            "this is a live stream",
            "正在进行的直播",
            "暂不支持直播",
        ),
    ):
        return "live", None

    # 4. DRM 版权保护 (drm)
    if _has_any(
        err_lower,
        (
            "drm protected",
            "drm protection",
            "known to use drm",
            "widevine",
            "fairplay",
            "playready",
            "sample-aes",
            "drm 保护",
        ),
    ):
        return "drm", None

    # 5. 人机验证 / 风控 (need_verify) —— 必须在 need_login 之前（YouTube bot 提示含 Sign in）
    if _has_any(
        err_lower,
        (
            "not a bot",
            "captcha",
            "cloudflare anti-bot",
            "anti-bot challenge",
            "fresh cookies",
            "not necessarily logged in",
            "verify you are human",
            "unusual traffic",
            "are you a robot",
            "bot detection",
            "client challenge",
            "argussecurityplugin",
            "人机验证",
            "滑块验证",
        ),
    ):
        return "need_verify", None

    # 6. 地区限制 (geo)
    if _is_geo_error(err_lower) or status == 451:
        return "geo", None

    # 7. 需要登录 / 会员 / 私密 / 密码 / 401 (need_login)
    if (
        _has_any(
            err_lower,
            (
                "confirm your age",
                "age-restricted",
                "age restricted",
                "inappropriate for some users",
                "private video",
                "video is private",
                "set to private",
                "members-only",
                "members only",
                "join this channel",
                "only available for registered users",
                "requires authentication",
                "login required",
                "login to",
                "log in to",
                "sign in",
                "account credentials",
                "use --cookies",
                "--cookies-from-browser",
                "--video-password",
                "password protected",
                "protected by a password",
                "premium members",
                "requires a subscription",
                "authorization failed",
                "unauthorized",
                "need login",
                "需要登录",
                "请先登录",
                "有效的访问 cookie",
            ),
        )
        or status == 401
    ):
        return "need_login", None

    # 8. 频率限制 / 429 (rate_limited)
    if (
        _has_any(
            err_lower,
            (
                "too many requests",
                "rate-limit",
                "rate limit",
                "rate-limited",
                "ratelimit",
                "try again later",
                "slow down",
                "请求过于频繁",
            ),
        )
        or status == 429
    ):
        return "rate_limited", None

    # 9. 网络拦截 / 证书错误 / 418 (blocked)
    if (
        _has_any(
            err_lower,
            (
                "certificate verify failed",
                "certificate_verify_failed",
                "hostname mismatch",
                "self signed certificate",
                "self-signed certificate",
                "unable to get local issuer certificate",
                "ssl certificate problem",
                "certificate has expired",
                "certificate revoked",
                "ssl/tls handshake failure",
                "tlsv1 alert",
                "wrong_version_number",
                "wrong version number",
                "ip address is blocked",
                "your ip is blocked",
                "access from your ip",
            ),
        )
        or status == 418
    ):
        return "blocked", None

    # 10. 磁盘错误 (disk)
    if _has_any(
        err_lower,
        (
            "no space left",
            "errno 28",
            "disk full",
            "not enough disk space",
            "read-only file system",
            "errno 30",
            "permission denied",
            "errno 13",
            "operation not permitted",
            "unable to open for writing",
            "unable to write data",
            "unable to create directory",
            "disk quota exceeded",
            "file name too long",
            "磁盘满",
            "磁盘空间不足",
            "没有权限写入",
        ),
    ):
        return "disk", None

    # 11. 不支持或提取器过旧 (unsupported) —— 先于 unavailable 避免破损提取器误报
    if _has_any(
        all_lower,
        ("has been marked as broken",),
    ) or _has_any(
        err_lower,
        (
            "unsupported url",
            "no suitable extractor",
            "is not a valid url",
            "not a video",
            "does not contain a video",
            "there is no video in this post",
            "an extractor error has occurred",
            "unable to extract",
            "图文笔记",
            "图片帖",
        ),
    ):
        return "unsupported", None

    # 12. 内容不存在 / 已删除 / 404 / 410 (unavailable)
    if (
        _has_any(
            err_lower,
            (
                "video unavailable",
                "has been removed",
                "no longer available",
                "does not exist",
                "doesn't exist",
                "has been deleted",
                "was deleted",
                "been terminated",
                "this video is not available",
                "this tweet is unavailable",
                "post is unavailable",
                "post isn't available",
                "content is not available",
                "video is unavailable",
                "incomplete youtube id",
                "looks truncated",
                "resource not found",
                "video not found",
                "page not found",
                "file not found",
                "error_code=300031",
                "作品已失效",
                "暂不可访问",
            ),
        )
        or status in (404, 410)
    ):
        return "unavailable", None

    # 13. 页面无媒体 / 无可用格式 (no_media)
    if _has_any(
        err_lower,
        (
            "no video formats found",
            "no video could be found",
            "there is no video",
            "there's no video",
            "does not contain any media",
            "no media found",
            "no formats found",
            "requested format is not available",
            "playlist does not have any entries",
            "invalid data found when processing input",
            "不是有效的媒体文件",
            "没有找到视频",
        ),
    ):
        return "no_media", None

    # 14. HTTP 403 -> 人机验证 / Cookie 拦截 (非 YouTube 媒体段 403 也可能是地区限制)
    if status == 403 or _has_any(err_lower, ("403 forbidden", "forbidden")):
        if _has_any(err_lower, ("unable to download video data", "server returned 403")) and site not in ("YouTube", "抖音", "小红书", "哔哩哔哩"):
            return "geo", "网站拒绝了媒体分片下载（HTTP 403），可能存在地区限制"
        return "need_verify", None

    # 15. 网络连接 / 5xx / 超时 / DNS (network)
    if (
        (status is not None and 500 <= status <= 599)
        or _has_any(
            err_lower,
            (
                "timed out",
                "timeout",
                "connection reset",
                "connection refused",
                "connection aborted",
                "network is unreachable",
                "no route to host",
                "temporary failure in name resolution",
                "name or service not known",
                "could not resolve",
                "failed to resolve",
                "getaddrinfo",
                "dns error",
                "name resolution",
                "remote end closed",
                "incompleteread",
                "incomplete read",
                "eof occurred in violation of protocol",
                "connection broken",
                "broken pipe",
                "failed to establish connection",
                "unable to download webpage",
                "unable to download api page",
                "unable to download json",
                "unable to download video data",
                "ffmpeg exited with code 8",
                "连接超时",
                "网络不稳定",
            ),
        )
    ):
        return "network", None

    return "unknown", None


def classify_download_error(exc: Any, url: str = "") -> Dict[str, Any]:
    """将下载异常或原始错误文本归类为 15 类结构化诊断字典。

    返回：{code, message, hint, action, raw, site}
    """
    raw_text = str(exc) if exc is not None else ""
    site, settings_tab = _detect_site(url)
    site_prefix = site or "目标网站"
    code, custom_msg = _classify_code(exc, raw_text, url)
    lower = _strip_ansi(raw_text).lower()
    status = _http_status(lower)

    if code == "need_login":
        if any(k in lower for k in ("age-restricted", "age restricted", "confirm your age")):
            message = f"该视频存在年龄限制，需要登录 {site_prefix} 账号后才能访问。"
        elif any(k in lower for k in ("private video", "video is private", "set to private")):
            message = f"这是私密视频，仅授权登录的 {site_prefix} 账号可访问。"
        elif any(k in lower for k in ("members-only", "members only", "join this channel", "premium")):
            message = f"这是会员/付费专属内容，需要登录对应权限的 {site_prefix} 账号。"
        elif any(k in lower for k in ("password",)):
            message = "该视频设置了访问密码，暂无法直接下载。"
        else:
            message = f"{site_prefix}要求登录后才能访问该视频。"
        hint = _cookie_hint(site, settings_tab, verify=False)

    elif code == "need_verify":
        if site == "YouTube":
            message = "YouTube 触发了人机验证（Bot 检测），当前请求被拦截。"
        elif site == "抖音":
            message = "抖音触发了风控验证或要求有效的访问 Cookie。"
        elif site == "小红书":
            message = "小红书触发了风控验证，需要更新浏览器登录态。"
        else:
            message = f"{site_prefix}拒绝了当前请求（触发风控或人机验证）。"
        hint = _cookie_hint(site, settings_tab, verify=True)

    elif code == "drm":
        message = "该视频受 DRM 版权加密保护，无法直接下载。"
        hint = "受版权保护的流媒体无法解密下载，请更换公开视频链接。"

    elif code == "geo":
        message = custom_msg or f"该视频受地区限制，当前网络区域无法访问 {site_prefix} 内容。"
        hint = "请在「设置 → 全局代理」切换可用节点或网络环境后重试。"

    elif code == "blocked":
        if any(k in lower for k in ("certificate", "ssl", "tls")):
            message = "HTTPS 证书校验失败或 TLS 握手被中间网络拦截。"
        else:
            message = f"当前网络出口被 {site_prefix} 拦截（访问被拒）。"
        hint = "请检查「设置 → 全局代理」配置、系统时间或防火墙/抓包工具设置后重试。"

    elif code == "unavailable":
        message = f"该{site or ''}视频不存在、已被删除或分享链接已失效。"
        hint = "请先在浏览器中确认原链接可正常播放；若为小红书/抖音请重新从 App 复制完整分享链接。"

    elif code == "unsupported":
        if any(k in lower for k in ("图文", "图片帖", "not a video", "does not contain a video", "no video in this post")):
            message = "该链接为图文/图片帖，不含可下载的视频流。"
            hint = "如需整理成笔记，请直接在首页点击「生成笔记」进入图文解析流程。"
        else:
            message = f"当前下载引擎暂不支持该链接格式或 {site_prefix} 页面已改版。"
            hint = "请确认粘贴的是公开可访问的视频、图文或专栏文章链接；若平台要求登录或外网访问，请在「设置」配置对应 Cookie 或代理后重试。"

    elif code == "no_media":
        message = "页面中未找到可下载的音视频流或图文正文。"
        hint = "请检查链接是否指向具体的视频、图文帖或专栏文章页面（而非站点首页或登录拦截页）。"

    elif code == "live_upcoming":
        message = "该直播或首映尚未开始，暂时无法下载。"
        hint = "请等待直播开播或结束后（生成回放）再试。"

    elif code == "live":
        message = "该链接是正在进行的直播流，暂不支持直接按点播下载。"
        hint = "请等待直播结束生成回放视频后再下载或生成笔记。"

    elif code == "rate_limited":
        message = f"{site_prefix}提示请求过于频繁（触发限流 / HTTP 429）。"
        hint = "请稍等 1~3 分钟后再重试，避免短时间内高频连续提交。"

    elif code == "network":
        if status and 500 <= status <= 599:
            message = f"{site_prefix}服务器暂时异常（HTTP {status}）。"
        elif any(k in lower for k in ("timeout", "timed out", "超时")):
            message = f"连接 {site_prefix} 超时，网络波动导致下载中断。"
        else:
            message = custom_msg or f"网络连接不稳定，无法正常拉取 {site_prefix} 媒体数据。"
        hint = "请检查网络连接或「设置 → 全局代理」后稍后重试（系统会自动重试临时网络故障）。"

    elif code == "disk":
        message = custom_msg or "本地磁盘空间不足或目标目录没有写入权限。"
        hint = "请前往「视频区」清理旧缓存释放磁盘空间，或检查数据目录写入权限。"

    elif code == "tool":
        if "ffmpeg" in lower or "ffprobe" in lower:
            message = "本地音视频处理组件（FFmpeg/FFprobe）缺失或执行异常。"
            hint = "请检查环境变量 FFMPEG_BIN_PATH 或重新安装 FFmpeg 后重试。"
        elif "javascript runtime" in lower or "challenge solving" in lower:
            message = "下载组件缺少 JS 运行时或 yt-dlp 版本过旧，无法解算平台挑战。"
            hint = "请升级 yt-dlp 并确保 Node.js / Deno 运行时可用。"
        else:
            message = "下载引擎组件异常或参数不兼容。"
            hint = "请检查后端运行环境中的 yt-dlp 与 FFmpeg 依赖。"

    else:
        detail = _clean_last_line(raw_text)
        message = f"下载失败：{detail}"
        hint = "请确认链接在浏览器中可正常播放后重试，或查看原始日志定位原因。"

    return _build_result(code, message, hint, raw_text, site)


def format_download_error(exc: Any, url: str = "") -> str:
    """将下载异常格式化为清晰可读的中文错误消息（含下一步建议）。"""
    diag = classify_download_error(exc, url=url)
    msg = diag["message"]
    hint = diag["hint"]
    if hint and hint not in msg:
        return f"{msg} {hint}"
    return msg
