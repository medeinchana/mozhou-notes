"""Pair and administer on this computer only. No generic API forwarding."""
from __future__ import annotations

import asyncio
import hmac
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote

from fastapi import APIRouter, BackgroundTasks, Request, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.routers import chat, companion, config as config_router, library
from app.services.companion_manager import is_loopback_host
from app.services.mobile_sync import SyncNote
from app.services.remote_link import MAX_REQUEST, RemoteLink, is_ts_address, tailscale_status, ticket
from app.utils.path_helper import get_data_dir
from app.utils.response import ResponseWrapper as R
from app.validators.video_url_validator import remote_submission_url

router = APIRouter()
_background = set()


def _image(path: str) -> bytes:
    kind, name = path[1:].split("/", 1)
    root = Path(get_data_dir() if kind == "media" else kind).resolve()
    source = (root / name).resolve()
    if (not source.is_relative_to(root) or source.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".gif")
            or not source.is_file() or source.stat().st_size > 7 * 1024 * 1024):
        raise ValueError
    return source.read_bytes()


def _action(message: dict, tasks: BackgroundTasks) -> bytes:
    path = message.get("path", "")
    if not isinstance(path, str) or len(path) > 4096 or not path.startswith("/") or path.startswith("//"):
        raise ValueError
    path, _, query = path.partition("?")
    path = unquote(path)
    if any(part in path for part in ("..", "\\", ":", "\x00", "//")):
        raise ValueError
    args = parse_qs(query, max_num_fields=8)
    if message.get("method") == "GET":
        if path == "/api/companion/ping":
            return companion.companion_ping(args.get("known", [None])[0]).body
        if path == "/api/note_styles":
            return config_router.get_note_styles().body
        if path == "/api/notes":
            page = int(args.get("page", ["1"])[0])
            size = int(args.get("page_size", ["200"])[0])
            if not 1 <= page <= 100000:
                raise ValueError
            return library.list_notes(page=page, page_size=size, mobile=True).body
        if path == "/api/notes/batch-rewrite":
            return library.get_rewrite_batch_status().body
        match = re.fullmatch(r"/api/(?:companion/)?notes/([\w-]{1,128})", path)
        if match and match[1] not in ("batch-delete", "batch-rewrite"):
            return companion.companion_note(match[1]).body
        if path.startswith(("/static/", "/media/", "/uploads/")):
            return _image(path)
    if message.get("method") == "DELETE":
        if path == "/api/notes/batch-rewrite":
            return library.cancel_rewrite_batch().body
    if message.get("method") == "POST":
        body = message.get("body")
        if not isinstance(body, dict):
            raise ValueError
        if path == "/api/companion/sync":
            return companion.companion_sync(SyncNote.model_validate(body), tasks).body
        if path == "/api/companion/submit":
            item = companion.CompanionSubmitRequest.model_validate(body)
            try:
                item.video_url = remote_submission_url(item.video_url)
            except ValueError as exc:
                return R.error(str(exc), code=400).body

            item.provider_id = item.model_name = None
            return companion.companion_submit(item, tasks).body
        if path == "/api/chat/ask":
            pid, model = companion._resolve_default_pc_chat_llm()
            item = chat.AskRequest.model_validate({**body, "provider_id": pid, "model_name": model})
            if (not re.fullmatch(r"[\w-]{1,128}", item.task_id) or len(item.question) > 8000
                    or any(row.role not in ("user", "assistant") for row in item.history)):
                raise ValueError
            return chat.ask_question(item).body
        if path == "/api/notes/batch-rewrite":
            pid, model = companion._resolve_default_pc_llm()
            item = library.NoteBatchRewriteRequest.model_validate({**body, "provider_id": pid, "model_name": model})
            return library.start_rewrite_batch(item, tasks).body
    return R.error("这项操作仅在电脑或局域网中可用。", code=403).body


async def dispatch(message: dict) -> bytes:
    tasks = BackgroundTasks()
    try:
        result = await run_in_threadpool(_action, message, tasks)
    except (ValueError, TypeError, FileNotFoundError):
        return R.error("请求无效，或配图已不可用。", code=400).body
    except Exception:
        return R.error("电脑未能完成请求，请在工作台查看状态。", code=500).body
    if tasks.tasks:
        task = asyncio.create_task(tasks())
        _background.add(task)
        task.add_done_callback(_background.discard)
    return result


def _admin(request: Request) -> bool:
    if not request.client or not is_loopback_host(request.client.host):
        return False
    if not is_loopback_host(request.url.hostname) and request.url.hostname != "testserver":
        return False
    origin = request.headers.get("origin")
    if not origin or origin in ("tauri://localhost", "dsh-app://app", "https://tauri.localhost"):
        return True
    return origin in (f"http://{request.headers['host']}", f"https://{request.headers['host']}")


class Change(BaseModel):
    tailscale: bool | None = None
    relay: bool | None = None


@router.get("/companion/remote")
async def status(request: Request, quick: bool = False):
    if not _admin(request):
        return R.error("请在电脑本机管理设备", code=403)
    link = request.app.state.remote_link
    if not quick or not link.network:
        link.network = await asyncio.to_thread(tailscale_status)
    return R.success({**link.status(), "network": link.network})


@router.post("/companion/remote")
async def change(request: Request, data: Change):
    if not _admin(request):
        return R.error("请在电脑本机管理设备", code=403)
    link = request.app.state.remote_link
    if data.relay and not link.config["url"]:
        return R.error("请先配置自己的墨舟中继。", code=400)
    try:
        link.save(**data.model_dump(exclude_none=True))
    except (ValueError, OSError):
        return R.error("无法保存远程设置，原配置已保留。", code=409)
    link.invite = None
    if link.config["relay"]:
        link.start()
    else:
        await link.stop()
    return await status(request)


@router.post("/companion/remote/invite/{primary}")
async def invite(request: Request, primary: str):
    if not _admin(request):
        return R.error("请在电脑本机管理设备", code=403)
    link = request.app.state.remote_link
    try:
        link.network = await asyncio.to_thread(tailscale_status)
        return R.success(link.make_invite(primary, link.network, companion._resolve_active_port(request)))
    except ValueError as exc:
        return R.error(str(exc), code=400)


@router.delete("/companion/remote/invite/{uid}")
async def cancel_invite(request: Request, uid: str):
    if not _admin(request):
        return R.error("请在电脑本机管理设备", code=403)
    link = request.app.state.remote_link
    if link.invite and link.invite[0] == uid:
        link.invite = None
    return R.success()


@router.delete("/companion/remote/devices/{uid}")
async def revoke(request: Request, uid: str):
    if not _admin(request):
        return R.error("请在电脑本机管理设备", code=403)
    try:
        request.app.state.remote_link.revoke(uid)
        return R.success()
    except (ValueError, OSError):
        return R.error("移除失败，请刷新设备列表。", code=409)


@router.post("/companion/link")
async def direct(request: Request):
    link: RemoteLink = request.app.state.remote_link
    tag = request.headers.get("x-mozhou-device", "")
    uid = tag[:22]
    if (not link.config["tailscale"] or not request.client or not is_ts_address(request.client.host)
            or not re.fullmatch(r"[\w-]{22}\.[\w-]{22}", tag, re.ASCII)
            or not hmac.compare_digest(ticket(link.config["secret"], uid), tag)):
        return Response(status_code=403)
    size = request.headers.get("content-length", "")
    if not size.isdecimal() or len(size) > 9 or not 28 <= int(size) <= MAX_REQUEST:
        return Response(status_code=413)
    code, body = await link.handle(uid, await request.body(), "tailscale")
    return Response(body, status_code=code, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})
