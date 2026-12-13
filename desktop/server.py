import mimetypes
import os
import socket
from pathlib import Path

import uvicorn
from fastapi.staticfiles import StaticFiles
from starlette.responses import PlainTextResponse

from app.services.companion_manager import is_loopback_host
from main import app

REQUESTED_PORT = int(os.environ.get("SHIZHI_DESKTOP_PORT", "38484"))

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    listener.bind(("0.0.0.0", REQUESTED_PORT))
except OSError:
    listener.bind(("0.0.0.0", 0))

ACTUAL_PORT = int(listener.getsockname()[1])
os.environ["SHIZHI_DESKTOP_PORT"] = str(ACTUAL_PORT)
ALLOWED_LOCAL_ORIGINS = {
    f"http://127.0.0.1:{ACTUAL_PORT}",
    f"http://localhost:{ACTUAL_PORT}",
    "https://appassets.androidplatform.net",
}


@app.middleware("http")
async def check_desktop_origin(request, call_next):
    client_host = request.client.host if request.client else None
    if is_loopback_host(client_host):
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site") == "cross-site" or (
            origin and origin not in ALLOWED_LOCAL_ORIGINS
        ):
            return PlainTextResponse("Forbidden", status_code=403)
    # 非回环（局域网手机）请求由 main.py 中的 companion_lan_guard 严格校验配对令牌
    return await call_next(request)


mimetypes.init()
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/webp", ".webp")
app.mount("/", StaticFiles(directory=Path(__file__).with_name("web"), html=True))

with listener:
    print(f"DESKTOP_PORT={ACTUAL_PORT}", flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[listener])
