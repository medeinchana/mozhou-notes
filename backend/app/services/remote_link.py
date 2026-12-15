"""Desktop end of the encrypted companion link. The relay only sees routing tickets."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time
from urllib.parse import urlencode, urlsplit

from Cryptodome.Cipher import AES

from app.services.companion_manager import CompanionManager
from app.utils.atomic_file import atomic_json
from app.utils.qr_svg import render_qr_svg

MAX_REQUEST = 2 * 1024 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
TS_NET = ipaddress.ip_network("100.64.0.0/10")


def is_ts_address(host: str) -> bool:
    try:
        return ipaddress.ip_address(host) in TS_NET
    except ValueError:
        return False


def tailscale_status() -> dict:
    exe = shutil.which("tailscale") or str(Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Tailscale/tailscale.exe")
    if not Path(exe).is_file():
        return {"state": "missing"}
    try:
        payload = subprocess.run(
            [exe, "status", "--json"], capture_output=True, timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        info = json.loads(payload.stdout)
        state = info.get("BackendState")
        if state in ("NeedsLogin", "NeedsMachineAuth"):
            return {"state": "login"}
        addr = next((ip for ip in info.get("TailscaleIPs") or [] if is_ts_address(ip)), "")
        if state == "Running" and addr:
            return {"state": "ready", "ip": addr}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    return {"state": "offline"}


def b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def ticket(master: str, identity: str) -> str:
    mac = hmac.digest(master.encode(), identity.encode(), hashlib.sha256)
    return identity + "." + b64(mac[:16])


def seal(key: bytes, aad: bytes, data: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    cipher.update(aad)
    body, tag = cipher.encrypt_and_digest(data)
    return nonce + body + tag


def unseal(key: bytes, aad: bytes, data: bytes) -> bytes:
    if len(data) < 28:
        raise ValueError("invalid packet")
    cipher = AES.new(key, AES.MODE_GCM, nonce=data[:12])
    cipher.update(aad)
    return cipher.decrypt_and_verify(data[12:-16], data[-16:])


def relay_origin(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]{1,120}", parsed.netloc)
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("请填写已部署的 HTTPS 中继根地址")
    return "https://" + parsed.netloc


class RemoteLink:
    def __init__(self, dispatch, path: Path | None = None):
        self.path = path or CompanionManager().path.with_name("remote_link.json")
        self.config = {"tailscale": False, "relay": False, "url": "", "devices": {}}
        self.invalid = False
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_bytes())
                if loaded.get("url"):
                    relay_origin(loaded["url"])
                if not re.fullmatch(r"[\w-]{43}", loaded["secret"]) or not isinstance(loaded["devices"], dict):
                    raise ValueError
                self.config.update(loaded)
            except (OSError, TypeError, AttributeError, KeyError, ValueError):
                self.invalid = True
        self.mobile_url = ""
        if self.config.get("mobile_url"):
            try:
                mobile = relay_origin(self.config["mobile_url"])
                if mobile != self.config["url"].rstrip("/"):
                    self.mobile_url = mobile
            except (TypeError, ValueError, AttributeError):
                pass  # 可选手机入口无效时保留原中继及已配对设备。
        self.dispatch = dispatch
        self.invite = None
        self.network = None
        self.seen = {}
        self.last_seen = {}
        self.link_task = None
        self.state = "off"
        self.inflight = set()

    def save(self, **changes):
        if self.invalid:
            raise ValueError("远程配置文件不可读，未覆盖原有设备")
        updated = {**self.config, **changes}
        updated.setdefault("secret", secrets.token_urlsafe(32))
        atomic_json(self.path, updated)
        self.config = updated

    def status(self):
        if self.invite and time.monotonic() >= self.invite[2]:
            self.invite = None
        devices = [{"id": uid, "name": row["name"], "paired": row["paired"],
                    "last_seen": self.last_seen.get(uid)} for uid, row in self.config["devices"].items()]
        return {"tailscale": self.config["tailscale"], "relay": self.config["relay"],
                "configured": bool(self.config["url"]), "dual_relay": bool(self.mobile_url),
                "state": "invalid" if self.invalid else self.state,
                "devices": devices, "invite_id": self.invite[0] if self.invite else None}

    def make_invite(self, primary: str, ts: dict, port: int):
        direct = f"http://{ts['ip']}:{port}" if self.config["tailscale"] and ts.get("state") == "ready" else ""
        relay = self.config["url"] if self.config["relay"] and self.state == "online" else ""
        mobile = self.mobile_url if relay else ""
        if primary == "relay" and relay:
            first, alternate = (mobile, relay) if mobile else (relay, direct)
        elif primary == "tailscale" and direct:
            first, alternate = direct, mobile or relay
        else:
            raise ValueError("该连接方式尚未就绪，请刷新状态后再试")
        if len(self.config["devices"]) >= 16:
            raise ValueError("已配对 16 台设备，请先移除不再使用的设备")
        uid, key = secrets.token_urlsafe(16), secrets.token_bytes(32)
        fields = {"r": first, "d": ticket(self.config["secret"], uid), "k": b64(key)}
        if alternate:
            fields["a"] = alternate
        uri = "mozhou://pair?" + urlencode(fields, safe=":/")
        svg = render_qr_svg(uri, border=4)
        self.invite = (uid, key, time.monotonic() + 300)
        return {"id": uid, "uri": uri, "qr_svg": svg, "expires_in": 300}

    def revoke(self, uid: str):
        devices = dict(self.config["devices"])
        if not devices.pop(uid, None):
            raise ValueError("设备已经移除")
        self.save(devices=devices)
        self.last_seen.pop(uid, None)

    def _accept(self, name: str) -> bytes:
        self.invite = None
        uid = secrets.token_urlsafe(16)
        key = secrets.token_urlsafe(32)
        row = {"name": name.strip()[:48] or "Android", "key": key, "paired": int(time.time())}
        self.save(devices={**self.config["devices"], uid: row})
        return json.dumps({"device": ticket(self.config["secret"], uid), "key": key}).encode()

    async def handle(self, uid: str, packet: bytes, route: str) -> tuple[int, bytes]:
        if not self.config.get(route) or not 28 <= len(packet) <= MAX_REQUEST:
            return 403, b""
        device = self.config["devices"].get(uid)
        if device:
            key = unb64(device["key"])
        elif self.invite and uid == self.invite[0] and time.monotonic() < self.invite[2]:
            key = self.invite[1]
        else:
            return 403, b""
        try:
            request = json.loads(unseal(key, b"MZ1/q/" + uid.encode(), packet))
            now = int(time.time())
            if not isinstance(request, dict) or type(request.get("ts")) is not int or abs(now - request["ts"]) > 120:
                return 403, b""
            marker = (uid, packet[:12])
            if marker in self.seen:
                return 403, b""
            if len(self.seen) >= 4096:
                self.seen = {k: v for k, v in self.seen.items() if v >= now}
                if len(self.seen) >= 4096:
                    return 429, b""
            self.seen[marker] = request["ts"] + 120
        except (ValueError, TypeError, RecursionError):
            return 403, b""
        if not device:
            if request.get("method") != "PAIR" or not isinstance(request.get("name"), str):
                return 403, b""
            body = self._accept(request["name"])
        else:
            if request.get("method") in ("POST", "DELETE"):
                # 仅在写操作前持久化短期防重放标记。轮询和阅读不写文件。
                writes = {k: v for k, v in self.config.get("writes", {}).items() if v >= now}
                digest = b64(hashlib.sha256(uid.encode() + packet[:12]).digest())
                if digest in writes:
                    return 403, b""
                if len(writes) >= 4096:
                    return 429, b""
                writes[digest] = request["ts"] + 120
                try:
                    self.save(writes=writes)
                except (ValueError, OSError):
                    return 503, b""
            self.last_seen[uid] = now
            body = await self.dispatch(request)
            if uid not in self.config["devices"] or not self.config.get(route):
                return 403, b""
        if len(body) > MAX_RESPONSE - 28:
            return 413, b""
        return 200, seal(key, b"MZ1/s/" + uid.encode() + packet[:12], body)

    async def _respond(self, ws, frame):
        try:
            code, data = await self.handle(frame[16:38].decode("ascii"), frame[38:], "relay")
        except Exception:
            code, data = 503, b""
        try:
            await ws.send(frame[:16] + code.to_bytes(2, "big") + data)
        except Exception:
            pass  # 旧连接断开后不在新会话上补发回复。

    async def _connect(self):
        from websockets.asyncio.client import connect

        delay = 1
        target = "wss://" + urlsplit(self.config["url"]).netloc + "/host"
        headers = {"Authorization": "Bearer " + self.config["secret"]}
        while True:
            try:
                self.state = "connecting"
                async with connect(target, additional_headers=headers, open_timeout=12, close_timeout=2,
                                   max_size=MAX_REQUEST + 38, ping_interval=25,
                                   compression=None) as ws:
                    self.state = "online"
                    delay = 1
                    async for frame in ws:
                        if not isinstance(frame, bytes) or len(frame) < 66:
                            continue
                        if len(self.inflight) >= 12:
                            await ws.send(frame[:16] + (429).to_bytes(2, "big"))
                            continue
                        task = asyncio.create_task(self._respond(ws, frame))
                        self.inflight.add(task)
                        task.add_done_callback(self.inflight.discard)
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", 0)
                self.state = "denied" if status in (401, 403) else "offline"
            else:
                self.state = "offline"
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)

    def start(self):
        if self.config["relay"] and self.config["url"] and not self.link_task:
            self.state = "connecting"
            self.link_task = asyncio.create_task(self._connect())

    async def stop(self):
        if self.link_task:
            self.link_task.cancel()
            await asyncio.gather(self.link_task, return_exceptions=True)
            self.link_task = None
        self.state = "off"
