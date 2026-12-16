import asyncio
import json
import time
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from app.services import remote_link as link


def _invite(server):
    info = server.make_invite("tailscale", {"state": "ready", "ip": "100.77.1.2"}, 38485)
    assert info["qr_svg"].startswith("<svg") and info["expires_in"] == 300
    pairs = parse_qs(urlsplit(info["uri"]).query)
    return pairs["d"][0].split(".")[0], link.unb64(pairs["k"][0])


def _packet(uid, key, **body):
    return link.seal(key, b"MZ1/q/" + uid.encode(), json.dumps({"ts": int(time.time()), **body}).encode())


async def _pair(server, name):
    uid, key = _invite(server)
    packet = _packet(uid, key, method="PAIR", name=name)
    code, answer = await server.handle(uid, packet, "tailscale")
    assert code == 200 and (await server.handle(uid, packet, "tailscale"))[0] == 403
    info = json.loads(link.unseal(key, b"MZ1/s/" + uid.encode() + packet[:12], answer))
    return info["device"].split(".")[0], link.unb64(info["key"])


def test_remote_codes_prioritize_mobile_relay_without_requiring_tailscale(tmp_path):
    import pytest

    server = link.RemoteLink(None, tmp_path / "remote.json")
    original = "https://work.example.org"
    mobile = "https://phone.example.org"
    server.save(relay=True, tailscale=True, url=original)
    ts = {"state": "ready", "ip": "100.77.1.2"}
    direct = "http://100.77.1.2:38485"

    def endpoints(primary, network=ts):
        uri = server.make_invite(primary, network, 38485)["uri"]
        fields = parse_qs(urlsplit(uri).query)
        assert server.config["secret"] not in uri
        return fields["r"][0], fields.get("a", [""])[0]

    server.state = "online"
    assert endpoints("relay") == (original, direct)
    server.save(mobile_url=mobile + "/")
    server = link.RemoteLink(None, server.path)
    server.state = "online"
    assert endpoints("relay") == (mobile, original)
    assert endpoints("relay", {}) == (mobile, original)
    assert endpoints("tailscale") == (direct, mobile)
    assert server.status()["dual_relay"] and mobile not in str(server.status())
    server.state = "offline"
    assert endpoints("tailscale") == (direct, "")
    with pytest.raises(ValueError):
        endpoints("relay")
    server.state = "online"
    server.save(relay=False)
    with pytest.raises(ValueError):
        endpoints("relay")
    assert endpoints("tailscale") == (direct, "")
    server.save(relay=True, mobile_url="http://127.0.0.1:1234")
    server = link.RemoteLink(None, server.path)
    server.state = "online"
    assert not server.status()["dual_relay"]
    assert endpoints("relay") == (original, direct)


def test_pairing_separates_devices_rejects_forgery_and_survives_restart(tmp_path):
    calls = []

    async def dispatch(message):
        calls.append(message["path"])
        return "仅笔记内容".encode()

    async def exercise():
        server = link.RemoteLink(dispatch, tmp_path / "state.json")
        server.save(tailscale=True)
        user1, key1 = await _pair(server, "phone")
        user2, key2 = await _pair(server, "tablet")
        assert user1 != user2 and key1 != key2
        assert "secret" not in str(server.status()) and link.b64(key1) not in str(server.status())
        packet = _packet(user1, key1, method="GET", path="read")
        assert (await server.handle(user1, packet, "relay"))[0] == 403
        assert (await server.handle(user1, packet[:-1] + bytes([packet[-1] ^ 1]), "tailscale"))[0] == 403
        assert (await server.handle(user2, packet, "tailscale"))[0] == 403
        code, result = await server.handle(user1, packet, "tailscale")
        assert code == 200 and "仅笔记内容".encode() not in result
        assert link.unseal(key1, b"MZ1/s/" + user1.encode() + packet[:12], result).decode() == "仅笔记内容"
        assert (await server.handle(user1, packet, "tailscale"))[0] == 403
        server.revoke(user1)
        server = link.RemoteLink(dispatch, server.path)
        assert (await server.handle(user1, _packet(user1, key1, path="revoked"), "tailscale"))[0] == 403
        assert (await server.handle(user2, _packet(user2, key2, path="ok"), "tailscale"))[0] == 200
        assert calls == ["read", "ok"]
        uid, key = _invite(server)
        server.invite = (uid, key, 0)
        assert (await server.handle(uid, _packet(uid, key, method="PAIR", name="expired"), "tailscale"))[0] == 403

    asyncio.run(exercise())


def test_mutating_packets_cannot_be_replayed_after_restart(tmp_path):
    calls = []

    async def dispatch(message):
        calls.append(message["path"])
        return b"ok"

    async def exercise():
        server = link.RemoteLink(dispatch, tmp_path / "remote.json")
        server.save(tailscale=True)
        uid, key = await _pair(server, "phone")
        packet = _packet(uid, key, method="POST", path="example")
        assert (await server.handle(uid, packet, "tailscale"))[0] == 200
        server = link.RemoteLink(dispatch, server.path)
        assert (await server.handle(uid, packet, "tailscale"))[0] == 403
        assert calls == ["example"]

    asyncio.run(exercise())


def test_tailnet_status_needs_real_tailscale_login(monkeypatch, tmp_path):
    exe = tmp_path / "tailscale.exe"
    exe.touch()
    monkeypatch.setattr(link.shutil, "which", lambda _: str(exe))
    response = Mock()
    monkeypatch.setattr(link.subprocess, "run", lambda *a, **kw: response)
    for state, addr, expected in [("NeedsLogin", "", "login"), ("Stopped", "100.88.0.5", "offline"),
                                  ("Running", "192.168.0.2", "offline"), ("Running", "100.88.0.5", "ready")]:
        response.stdout = json.dumps({"BackendState": state, "TailscaleIPs": [addr]})
        assert link.tailscale_status()["state"] == expected


def test_only_authorized_mobile_operations_are_reachable():
    from app.routers.remote import dispatch

    async def check():
        for path in ("/api/companion/config", "/api/companion/remote", "/api/get_providers",
                     "/api/companion/notes/../config",
                     "/static/../config/remote_link.json", "/media/%2E%2E/config/x.jpg", "/uploads/video.mp4"):
            for method in ("GET", "POST"):
                data = json.loads(await dispatch({"method": method, "path": path}))
                assert data["code"] in (400, 403, 404)
        for method in ("GET", "POST"):
            result = await dispatch({"method": method, "path": "/api/notes/batch-delete", "body": {}})
            assert json.loads(result)["code"] == 403
        for address in ("file:///local", "http://127.0.0.1/test", "https://example.test/test"):
            result = await dispatch({"method": "POST", "path": "/api/companion/submit",
                                     "body": {"video_url": address}})
            assert json.loads(result)["code"] in (400, 403)
    asyncio.run(check())


def test_remote_links_use_the_desktop_parser(monkeypatch):
    import socket
    from fastapi import BackgroundTasks
    from app.routers import companion, remote
    from app.routers.note import VideoRequest

    def receive(item, tasks):
        assert item.model_name is item.provider_id is None
        assert item.style == "feynman" and item.group_id == "course"
        request = VideoRequest(video_url=item.video_url, quality="medium", model_name="m", provider_id="pc")
        return companion.R.success({"platform": request.platform, "url": request.video_url})

    monkeypatch.setattr(companion, "companion_submit", receive)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("93.184.216.34", 443))])
    for raw, platform, expected in (
        ("【硬件课-哔哩哔哩】 https://bili2233.cn/AbCd123", "bilibili", "https://bili2233.cn/AbCd123"),
        ("课堂 https://example.org/课程/笔记?part=2，打开", "generic", "https://example.org/课程/笔记?part=2"),
        ("https://vimeo.com/123456789", "generic", "https://vimeo.com/123456789"),
        ("https://example.org/lesson.", "generic", "https://example.org/lesson"),
        ("https://example.org/mp4", "generic", "https://example.org/mp4"),
        ("https://cdn.example.org:8443/a.mp4?sig=a%2Bb&x=1", "direct", "https://cdn.example.org:8443/a.mp4?sig=a%2Bb&x=1"),
        ("https://cdn.example.org/sound.m4a", "direct", "https://cdn.example.org/sound.m4a"),
        ("https://cdn.example.org/pic.webp", "direct", "https://cdn.example.org/pic.webp"),
        ("https://cdn.example.org/show.m3u8?x=1", "hls", "https://cdn.example.org/show.m3u8?x=1"),
        ("https://vxtwitter.com/demo/status/123", "x", "https://vxtwitter.com/demo/status/123"),
        ("https://www.youtube.com/redirect?q=https%3A%2F%2Fexample.org%2Fguide", "generic", "https://example.org/guide"),
    ):
        body = dict(video_url=raw, provider_id="mobile", model_name="mobile", style="feynman", group_id="course")
        response = json.loads(remote._action({"method": "POST", "path": "/api/companion/submit", "body": body}, BackgroundTasks()))
        assert response["code"] == 0, (raw, response)
        assert response["data"] == {"platform": platform, "url": expected}


def test_remote_submit_checks_destination_before_enqueuing(monkeypatch):
    import socket
    from app.routers import companion, remote

    submit = Mock(return_value=companion.R.success())
    monkeypatch.setattr(companion, "companion_submit", submit)

    def addresses(host, *args, **kw):
        if host == "offline.example.org":
            raise socket.gaierror()
        ips = {"split.example.org": ["93.184.216.34", "192.168.0.1"],
               "proxy.example.org": ["198.18.2.3"]}.get(host, ["93.184.216.34"])
        return [(2, 1, 6, "", (ip, 443)) for ip in ips]

    monkeypatch.setattr(socket, "getaddrinfo", addresses)

    def send(url):
        request = {"method": "POST", "path": "/api/companion/submit", "body": {"video_url": url}}
        return json.loads(asyncio.run(remote.dispatch(request)))

    for address in ("/uploads/sample.mp4", "file:///local", "无链接", "https://localhost/a",
                    "http://127.0.0.1/a", "https://192.168.1.2/path", "http://100.71.1.1/",
                    "http://198.18.2.3/path", "https://user@www.example.org/a",
                    "https://split.example.org/", "https://offline.example.org/",
                    "https://www.youtube.com/redirect?q=http%3A%2F%2F127.0.0.1%2F"):
        assert send(address)["code"] == 400, address
    submit.assert_not_called()
    assert send("https://proxy.example.org/lecture")["code"] == 0
    assert submit.call_count == 1


def test_remote_controls_are_desktop_only_and_pairing_can_be_cancelled(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routers import remote

    app = FastAPI()
    app.include_router(remote.router, prefix="/api")
    server = app.state.remote_link = link.RemoteLink(remote.dispatch, tmp_path / "remote.json")
    probe = Mock(return_value={"state": "ready", "ip": "100.81.1.2"})
    monkeypatch.setattr(remote, "tailscale_status", probe)
    root = "/api/companion/remote"
    desktop = TestClient(app, base_url="http://127.0.0.1:38485", client=("127.0.0.1", 12345))
    peer = TestClient(app, client=("100.77.0.2", 12345))
    assert peer.get(root).json()["code"] == 403
    assert desktop.post(root, json={"tailscale": True}, headers={"Origin": "https://example.org"}).json()["code"] == 403
    assert desktop.post(root, json={"tailscale": True}).json()["data"]["network"]["state"] == "ready"
    code = desktop.post(root + "/invite/tailscale").json()["data"]
    fields = parse_qs(urlsplit(code["uri"]).query)
    calls = probe.call_count
    assert desktop.get(root + "?quick=true").json()["data"]["invite_id"] == code["id"]
    assert probe.call_count == calls
    assert peer.delete(root + "/invite/" + code["id"]).json()["code"] == 403
    headers = {"X-Mozhou-Device": fields["d"][0]}
    packet = _packet(code["id"], link.unb64(fields["k"][0]), method="PAIR", name="Phone")
    path = "/api/companion/link"
    assert desktop.post(path, headers=headers, content=packet).status_code == 403
    assert peer.post(path, headers={"X-Mozhou-Device": "invalid"}, content=packet).status_code == 403
    assert desktop.delete(root + "/invite/" + code["id"]).json()["code"] == 0
    assert peer.post(path, headers=headers, content=packet).status_code == 403
    fresh = desktop.post(root + "/invite/tailscale").json()["data"]
    desktop.delete(root + "/invite/" + code["id"])
    fields = parse_qs(urlsplit(fresh["uri"]).query)
    headers = {"X-Mozhou-Device": fields["d"][0]}
    packet = _packet(fresh["id"], link.unb64(fields["k"][0]), method="PAIR", name="Tablet")
    assert peer.post(path, headers=headers, content=packet).status_code == 200
    state = desktop.get(root).json()["data"]
    assert state["invite_id"] is None and state["devices"][0]["name"] == "Tablet"


def test_cross_route_retry_enqueues_one_task(monkeypatch):
    from fastapi import BackgroundTasks
    from app.routers import companion

    calls = []

    def enqueue(data, tasks, task_id):
        calls.append(task_id)
        return companion.R.success({"task_id": task_id})

    monkeypatch.setattr(companion.mobile_sync, "workspace_id", lambda: "workspace")
    monkeypatch.setattr(companion, "_submit", enqueue)
    monkeypatch.setattr(companion.library_dao, "get_note_metadata", lambda task_id: task_id in calls)
    req = companion.CompanionSubmitRequest(video_url="https://b23.tv/example", request_id=companion.uuid.uuid4())
    first, retry = [json.loads(companion.companion_submit(req, BackgroundTasks()).body)["data"] for _ in range(2)]
    assert retry["duplicate"] and first["task_id"] == retry["task_id"] and calls == [first["task_id"]]
    req.request_id = companion.uuid.uuid4()
    companion.companion_submit(req, BackgroundTasks())
    assert len(set(calls)) == 2


def test_remote_batch_rewrite_pins_desktop_llm_and_supports_status_and_cancel(monkeypatch):
    from app.routers import companion, library, remote

    captured = {}

    def fake_start(data, tasks):
        captured["provider_id"] = data.provider_id
        captured["model_name"] = data.model_name
        captured["style"] = data.style
        captured["group_id"] = data.group_id
        return companion.R.success({"style": data.style, "items": [{"id": "n1", "status": "queued"}]})

    monkeypatch.setattr(companion, "_resolve_default_pc_llm", lambda: ("agy", "gemini-4-neon-high"))
    monkeypatch.setattr(library, "start_rewrite_batch", fake_start)
    monkeypatch.setattr(library, "get_rewrite_batch_status", lambda: companion.R.success({"style": "skill", "items": []}))
    monkeypatch.setattr(library, "cancel_rewrite_batch", lambda: companion.R.success({"cancelled": 2}))

    res_post = json.loads(asyncio.run(remote.dispatch({
        "method": "POST",
        "path": "/api/notes/batch-rewrite",
        "body": {"style": "skill", "group_id": "pcb", "provider_id": "untrusted", "model_name": "untrusted"},
    })))
    assert res_post["code"] == 0
    assert captured == {
        "provider_id": "agy",
        "model_name": "gemini-4-neon-high",
        "style": "skill",
        "group_id": "pcb",
    }

    res_get = json.loads(asyncio.run(remote.dispatch({"method": "GET", "path": "/api/notes/batch-rewrite"})))
    assert res_get["code"] == 0 and res_get["data"]["items"] == []

    res_del = json.loads(asyncio.run(remote.dispatch({"method": "DELETE", "path": "/api/notes/batch-rewrite"})))
    assert res_del["code"] == 0 and res_del["data"]["cancelled"] == 2

    res_styles = json.loads(asyncio.run(remote.dispatch({"method": "GET", "path": "/api/note_styles"})))
    assert res_styles["code"] == 0 and isinstance(res_styles["data"].get("builtin"), list)

