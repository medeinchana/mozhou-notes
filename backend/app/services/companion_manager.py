"""墨舟笔记多端互联配置与局域网安全访问网关（持久化到 config/companion.json，绝不在日志中输出配对令牌）。"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import threading
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from app.utils.qr_svg import render_qr_svg

_LOCK = threading.Lock()

LOOPBACK_ONLY_PREFIXES: Tuple[str, ...] = (
    "/api/companion/config",
    "/api/companion/remote",
    "/api/companion/rotate",
    "/api/obsidian/config",
    "/api/add_provider",
    "/api/update_provider",
    "/api/get_downloader_cookie",
    "/api/update_downloader_cookie",
    "/api/visual_config",
    "/api/agent/",
)

QUERY_TOKEN_ALLOWED_PREFIXES: Tuple[str, ...] = (
    "/media/",
    "/static/",
    "/uploads/",
    "/api/notes/export",
)


def is_loopback_host(host: Optional[str]) -> bool:
    raw = str(host or "").strip().lower()
    if raw in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "testclient"):
        return True
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def is_loopback_only_path(path: str) -> bool:
    normalized = str(path or "").strip()
    return any(normalized.startswith(prefix) for prefix in LOOPBACK_ONLY_PREFIXES)


def is_query_token_allowed_path(path: str) -> bool:
    normalized = str(path or "").strip()
    return any(normalized.startswith(prefix) for prefix in QUERY_TOKEN_ALLOWED_PREFIXES)


def discover_lan_ipv4_addresses() -> List[Tuple[str, str]]:
    """枚举本机可用的局域网 / Tailscale IPv4 地址（排除回环、链路本地及虚拟代理网段）。"""
    seen: set[str] = set()
    candidates: List[Tuple[int, str, str]] = []

    def _consider(ip_str: str) -> None:
        cleaned = str(ip_str or "").strip()
        if not cleaned or cleaned in seen:
            return
        try:
            addr = ipaddress.IPv4Address(cleaned)
        except ipaddress.AddressValueError:
            return
        if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
            return
        # Exclude Benchmark / Clash fake-ip TUN 198.18.0.0/15 & Docker/WSL virtual 172.17-31 if physical 192.168/10 exists
        if addr in ipaddress.IPv4Network("198.18.0.0/15"):
            return
        seen.add(cleaned)
        if addr in ipaddress.IPv4Network("100.64.0.0/10"):
            candidates.append((2, "Tailscale 组网", cleaned))
        elif cleaned.startswith("192.168."):
            candidates.append((0, "局域网 Wi-Fi", cleaned))
        elif cleaned.startswith("10."):
            candidates.append((1, "局域网 (10.x)", cleaned))
        elif addr.is_private:
            candidates.append((3, "内网网卡", cleaned))

    for target in (("192.168.1.1", 80), ("10.255.255.255", 80), ("223.5.5.5", 53)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(target)
                _consider(probe.getsockname()[0])
        except OSError:
            continue

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            _consider(info[4][0])
    except OSError:
        pass

    candidates.sort(key=lambda item: (item[0], item[2]))
    return [(label, ip) for _, label, ip in candidates]


class CompanionManager:
    """管理手机端局域网互联开关与 128-bit 随机配对令牌。"""

    def __init__(self, filepath: str | Path | None = None):
        if filepath is not None:
            self.path = Path(filepath)
        else:
            data_root = os.environ.get("SHIZHI_DATA_ROOT", "").strip()
            base = Path(data_root) if data_root else Path(".")
            self.path = base / "config" / "companion.json"

    def _read_unlocked(self) -> Dict[str, Any]:
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    token = str(raw.get("token") or "").strip()
                    if len(token) >= 24:
                        return {
                            "lan_enabled": bool(raw.get("lan_enabled", False)),
                            "token": token,
                            # 已有设备沿用原来的资料库编号，重置局域网令牌时保留这个编号。
                            "workspace": raw.get("workspace") or hashlib.sha256(("mozhou-pair:" + token).encode()).hexdigest()[:32],
                        }
            except Exception:
                pass
        fresh = {
            "lan_enabled": False,
            "token": secrets.token_hex(16),
            "workspace": secrets.token_hex(16),
        }
        self._write_unlocked(fresh)
        return fresh

    def _write_unlocked(self, payload: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get_config(self) -> Dict[str, Any]:
        with _LOCK:
            return dict(self._read_unlocked())

    def update_config(
        self,
        *,
        lan_enabled: Optional[bool] = None,
        rotate_token: bool = False,
    ) -> Dict[str, Any]:
        with _LOCK:
            cfg = self._read_unlocked()
            if lan_enabled is not None:
                cfg["lan_enabled"] = bool(lan_enabled)
            if rotate_token or not cfg.get("token"):
                cfg["token"] = secrets.token_hex(16)
            self._write_unlocked(cfg)
            return dict(cfg)

    def verify_request(
        self,
        *,
        client_host: Optional[str],
        path: str,
        header_token: Optional[str],
        auth_header: Optional[str] = None,
        query_token: Optional[str] = None,
    ) -> Tuple[bool, str]:
        if is_loopback_host(client_host):
            return True, "ok"

        if is_loopback_only_path(path):
            return False, "该管理接口仅限电脑本机访问"

        cfg = self.get_config()
        if not cfg.get("lan_enabled"):
            return False, "电脑端尚未开启「多端互联」，请在墨舟笔记「设置 → 多端互联」中开启"

        expected = str(cfg.get("token") or "")
        if not expected:
            return False, "配对令牌未就绪"

        provided = str(header_token or "").strip()
        if not provided and auth_header:
            raw_auth = str(auth_header).strip()
            if raw_auth.lower().startswith("bearer "):
                provided = raw_auth[7:].strip()
        if not provided and query_token and is_query_token_allowed_path(path):
            provided = str(query_token).strip()

        if not provided or not hmac.compare_digest(provided, expected):
            return False, "配对令牌无效或已过期，请在电脑端复制最新配对码"

        return True, "ok"

    def build_endpoints_payload(self, port: int) -> Dict[str, Any]:
        cfg = self.get_config()
        token = cfg["token"]
        lan_addrs = discover_lan_ipv4_addresses()
        endpoints: List[Dict[str, str]] = []
        for label, ip in lan_addrs:
            base_url = f"http://{ip}:{port}"
            pair_uri = f"mozhou://pair?url={quote(base_url, safe='')}&token={quote(token, safe='')}"
            endpoints.append(
                {
                    "label": label,
                    "ip": ip,
                    "url": base_url,
                    "pair_uri": pair_uri,
                    "qr_svg": render_qr_svg(pair_uri),
                }
            )
        return {
            "lan_enabled": cfg["lan_enabled"],
            "token": token,
            "port": port,
            "endpoints": endpoints,
            "data_dir": str(Path(os.environ.get("SHIZHI_DATA_ROOT") or ".").resolve()),
        }
