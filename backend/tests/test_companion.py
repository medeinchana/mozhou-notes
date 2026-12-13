"""Unit tests for Mozhou Notes multi-device companion gateway and QR SVG generator."""
from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.db import engine as db_engine, library_dao
from app.services.companion_manager import CompanionManager, is_loopback_host
from app.utils.qr_svg import build_qr_matrix, render_qr_svg
import main as main_module


def test_qr_svg_renders_valid_finder_patterns():
    uri = "mozhou://pair?url=http%3A%2F%2F192.168.1.8%3A38484&token=0123456789abcdef0123456789abcdef"
    matrix = build_qr_matrix(uri)
    assert len(matrix) >= 29
    assert len(matrix) == len(matrix[0])
    # Top-left 7x7 finder outer corners & center must be dark
    assert matrix[0][0] is True
    assert matrix[0][6] is True
    assert matrix[6][0] is True
    assert matrix[3][3] is True
    assert matrix[1][1] is False
    svg = render_qr_svg(uri)
    assert svg.startswith("<svg ")
    assert "<path " in svg


def test_companion_manager_lan_gate_and_loopback_admin_isolation(tmp_path: Path):
    cfg_file = tmp_path / "companion.json"
    mgr = CompanionManager(cfg_file)
    initial = mgr.get_config()
    assert initial["lan_enabled"] is False
    assert len(initial["token"]) == 32
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("192.168.1.50") is False

    # Non-loopback blocked when lan_enabled is False even with valid token
    ok, _ = mgr.verify_request(
        client_host="192.168.1.50",
        path="/api/notes",
        header_token=initial["token"],
    )
    assert ok is False

    # Enable LAN
    updated = mgr.update_config(lan_enabled=True)
    assert updated["lan_enabled"] is True

    # Non-loopback without token blocked
    ok, _ = mgr.verify_request(
        client_host="192.168.1.50",
        path="/api/notes",
        header_token="",
    )
    assert ok is False

    # Non-loopback with valid token allowed for notes & media query token
    ok, _ = mgr.verify_request(
        client_host="192.168.1.50",
        path="/api/notes",
        header_token=updated["token"],
    )
    assert ok is True

    ok_media, _ = mgr.verify_request(
        client_host="192.168.1.50",
        path="/media/vision/abc/frames/kf-0001.jpg",
        header_token=None,
        query_token=updated["token"],
    )
    assert ok_media is True

    # Admin/provider/cookie paths remain strictly blocked from LAN even with valid token
    for restricted in ("/api/companion/config", "/api/update_provider", "/api/get_downloader_cookie"):
        ok_admin, _ = mgr.verify_request(
            client_host="192.168.1.50",
            path=restricted,
            header_token=updated["token"],
        )
        assert ok_admin is False


def test_companion_endpoints_via_testclient(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SHIZHI_DATA_ROOT", str(tmp_path))
    engine = create_engine(f"sqlite:///{tmp_path / 'companion.db'}", poolclass=NullPool)
    db_engine.Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(db_engine, "SessionLocal", sessions)
    monkeypatch.setattr(library_dao, "SessionLocal", sessions)
    client = TestClient(main_module.app)

    res = client.get("/api/companion/config")
    assert res.status_code == 200
    body = res.json()
    assert body["code"] == 0
    assert body["data"]["lan_enabled"] is False
    assert body["data"]["note_count"] == 0
    old_token = body["data"]["token"]
    assert len(old_token) == 32

    res2 = client.post("/api/companion/config", json={"lan_enabled": True, "rotate_token": True})
    assert res2.status_code == 200
    body2 = res2.json()
    assert body2["data"]["lan_enabled"] is True
    assert body2["data"]["token"] != old_token

    ping = client.get("/api/companion/ping")
    assert ping.status_code == 200
    p_data = ping.json()["data"]
    assert p_data["app"] == "墨舟笔记"
