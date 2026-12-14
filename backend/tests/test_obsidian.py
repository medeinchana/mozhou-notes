"""Obsidian 直连导入、图片附件落盘、YAML 属性生成与安全边界测试。"""
from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.services.obsidian_service import ObsidianManager, sanitize_rel_subpath, validate_vault_directory


def test_obsidian_path_sanitization_and_system_guard(tmp_path: Path):
    assert sanitize_rel_subpath("..\\../墨舟笔记/四六级:精讲?/") == "墨舟笔记/四六级 精讲"
    assert sanitize_rel_subpath("/") == ""

    vault_dir = tmp_path / "学习仓库"
    vault_dir.mkdir()
    assert validate_vault_directory(str(vault_dir)) == vault_dir.resolve()

    with pytest.raises(ValueError):
        validate_vault_directory(str(tmp_path / "不存在的仓库"))


def test_obsidian_export_copies_keyframes_frontmatter_and_handles_collisions(tmp_path: Path, monkeypatch):
    vault_dir = tmp_path / "学习仓库"
    (vault_dir / ".obsidian").mkdir(parents=True)

    # 模拟本地 data/vision/<task_id>/frame_01.jpg 关键帧图片
    fake_data_dir = tmp_path / "data_store"
    frame_file = fake_data_dir / "vision" / "task-abc-123" / "frame_01.jpg"
    frame_file.parent.mkdir(parents=True)
    frame_file.write_bytes(b"\xff\xd8\xff\xe0FAKE_JPEG_DATA")

    monkeypatch.setattr("app.services.obsidian_service.get_data_dir", lambda: str(fake_data_dir))

    fake_notes = {
        "task-abc-123": {
            "id": "task-abc-123",
            "video_id": "BV1xx411c7mD",
            "platform": "bilibili",
            "title": "《四级翻译：生词破局策略》",
            "duration": 625,
            "group_id": "grp-cet4",
            "created_at": "2026-12-13T10:20:00",
            "audio_meta": {"raw_info": {"uploader": "英语名师"}},
            "markdown": (
                "---\ntitle: 旧属性\n---\n"
                "> 来源链接：https://www.bilibili.com/video/BV1xx411c7mD\n\n"
                "## 一、核心策略\n\n"
                "![02:14 评分标准板书](/media/vision/task-abc-123/frame_01.jpg)\n\n"
                "遇到超纲词用同义描述替代。"
            ),
            "transcript": {"segments": [{"start": 134, "text": "遇到不会的词千万不要留空"}]},
        },
        "task-xyz-999": {
            "id": "task-xyz-999",
            "video_id": "BV2yy",
            "platform": "douyin",
            "title": "四级翻译：生词破局策略",
            "duration": 180,
            "group_id": "grp-cet4",
            "created_at": "2026-12-13T11:00:00",
            "markdown": "## 另一篇同名不同源视频\n\n正文内容 B。",
        },
    }

    monkeypatch.setattr("app.db.library_dao.get_note", lambda nid: fake_notes.get(nid))
    monkeypatch.setattr(
        "app.db.library_dao.list_groups",
        lambda: [{"id": "grp-cet4", "name": "四六级英语", "order": 1, "count": 2}],
    )
    monkeypatch.setattr(
        "app.db.library_dao.list_notes",
        lambda q, gid, st, page, ps: (list(fake_notes.values()), len(fake_notes)),
    )

    cfg_file = tmp_path / "config" / "obsidian.json"
    mgr = ObsidianManager(filepath=cfg_file)

    fake_discover = lambda: [
        {
            "id": "v1",
            "name": "学习仓库",
            "path": str(vault_dir),
            "open": True,
            "ts": 100,
            "exists": True,
            "is_obsidian_vault": True,
        }
    ]

    # 1. 未显式配置时自动识别已打开的本机 Obsidian 仓库
    initial = mgr.get_config_payload(discover_fn=fake_discover)
    assert initial["auto_detected"] is True
    assert initial["vault_ready"] is True
    assert initial["vault_name"] == "学习仓库"

    # 2. 开启逐字稿折叠块 + 导出单篇含关键帧与思维导图 SVG 的笔记
    mgr.update_config({"vault_path": str(vault_dir), "include_transcript": True}, discover_fn=fake_discover)
    res = mgr.export_to_vault(
        note_id="task-abc-123",
        mindmap_svg="<svg xmlns='http://www.w3.org/2000/svg'><text>导图</text></svg>",
        discover_fn=fake_discover,
    )
    assert res["exported_count"] == 1
    assert res["image_count"] == 2  # 1 张关键帧 + 1 张思维导图 SVG
    assert res["obsidian_uri"].startswith("obsidian://open?vault=")

    md_file = vault_dir / "墨舟笔记" / "四六级英语" / "四级翻译：生词破局策略.md"
    assert md_file.is_file()
    written_text = md_file.read_text(encoding="utf-8")

    # 旧 frontmatter 已被清理，只保留唯一标准 YAML Properties
    assert written_text.count("\n---\n") == 1
    assert 'source: "https://www.bilibili.com/video/BV1xx411c7mD"' in written_text
    assert 'author: "英语名师"' in written_text
    assert 'mozhou_id: "task-abc-123"' in written_text
    assert "![02:14 评分标准板书](assets/task-abc/frame_01.jpg)" in written_text
    assert "> [!quote]- 原始时间戳逐字稿" in written_text

    copied_jpg = vault_dir / "墨舟笔记" / "四六级英语" / "assets" / "task-abc" / "frame_01.jpg"
    assert copied_jpg.is_file()
    assert copied_jpg.read_bytes() == b"\xff\xd8\xff\xe0FAKE_JPEG_DATA"

    # 3. 批量导出时，不同 mozhou_id 的同名笔记自动追加短 ID 防误覆盖，相同 mozhou_id 则原地更新
    batch_res = mgr.export_to_vault(note_ids=["task-abc-123", "task-xyz-999"], discover_fn=fake_discover)
    assert batch_res["exported_count"] == 2
    second_md = vault_dir / "墨舟笔记" / "四六级英语" / "四级翻译：生词破局策略-task-xyz.md"
    assert second_md.is_file()

    # 4. Wikilink 双链语法切换与便携 ZIP 包构建验证
    mgr.update_config({"link_style": "wikilink"}, discover_fn=fake_discover)
    zip_buf, zip_name = mgr.build_obsidian_bundle_zip(note_id="task-abc-123")
    assert zip_name.endswith("-Obsidian包.zip")
    with zipfile.ZipFile(zip_buf, "r") as zf:
        names = zf.namelist()
        assert any(n.endswith("frame_01.jpg") for n in names)
        md_entry = next(n for n in names if n.endswith(".md"))
        md_in_zip = zf.read(md_entry).decode("utf-8")
        assert "![[墨舟笔记/四六级英语/assets/task-abc/frame_01.jpg|02:14 评分标准板书]]" in md_in_zip


def test_obsidian_versions_keep_distinct_files_and_assets(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NOTE_STYLES_CONFIG_PATH", str(tmp_path / "styles.json"))
    monkeypatch.setattr("app.services.obsidian_service.get_data_dir", lambda: str(tmp_path))
    frame = tmp_path / "vision" / "frame.jpg"
    frame.parent.mkdir()
    frame.write_bytes(b"first")
    image = "![板书](/media/vision/frame.jpg)"
    note = dict(id="task", title="函数", markdown=f"原课\n\n{image}", style="skill",
                active_version_id="original", version_count=2, revision="first")
    monkeypatch.setattr("app.db.library_dao.get_note", lambda nid: note)
    monkeypatch.setattr("app.db.library_dao.list_groups", lambda: [])
    mgr = ObsidianManager(tmp_path / "obsidian.json")
    mgr.update_config({"vault_path": str(tmp_path)}, discover_fn=lambda: [])

    initial = mgr.export_to_vault(note_id="task", revision="first", discover_fn=lambda: [])
    assert initial["first_relative_path"] == "墨舟笔记/函数.md"
    note.update(active_version_id="123", style="minimal", markdown=f"速览\n\n{image}", revision="second")
    frame.write_bytes(b"second")
    short = mgr.export_to_vault(note_id="task", revision="second", discover_fn=lambda: [])
    path = short["first_relative_path"]
    assert "极简速览卡片" in path and "原课" in (tmp_path / initial["first_relative_path"]).read_text("utf-8")
    assert "速览" in (tmp_path / path).read_text("utf-8")
    assert {p.read_bytes() for p in (tmp_path / "墨舟笔记").rglob("frame.jpg")} == {b"first", b"second"}

    note.update(version_count=1, revision="third")
    batch = mgr.export_to_vault(note_ids=["task"], discover_fn=lambda: [])
    assert batch["first_relative_path"] == path
    buf, filename = mgr.build_obsidian_bundle_zip(note_id="task", revision="third", plain_only=True)
    assert filename == f"{Path(path).stem}-Obsidian包.zip"
    with zipfile.ZipFile(buf) as archive:
        assert archive.namelist() == [path]
        assert archive.read(path).decode("utf-8").endswith("速览\n")


def test_obsidian_rejects_stale_version_before_export(tmp_path: Path, monkeypatch):
    from app.routers import obsidian
    from starlette.requests import Request

    monkeypatch.setattr("app.services.obsidian_service._obsidian_registry_candidates", lambda: [])
    mgr = ObsidianManager(tmp_path / "obsidian.json")
    mgr.update_config({"vault_path": str(tmp_path)})
    monkeypatch.setattr(obsidian, "ObsidianManager", lambda: mgr)
    monkeypatch.setattr("app.db.library_dao.get_note", lambda nid: {"revision": "new", "markdown": "新稿"})
    data = obsidian.ObsidianExportRequest(note_id="task", revision="old", plain_only=True)
    for response in (obsidian.export_to_obsidian(data, Request({"type": "http"})),
                     obsidian.download_obsidian_bundle(data)):
        body = json.loads(response.body)
        assert body["code"] != 0 and "刷新" in body["msg"]
    assert not (tmp_path / "墨舟笔记").exists()


def test_obsidian_router_loopback_config_isolation(tmp_path: Path, monkeypatch):
    import main as main_module
    from app.services.companion_manager import CompanionManager

    comp_file = tmp_path / "companion.json"
    obs_file = tmp_path / "obsidian.json"
    comp_mgr = CompanionManager(filepath=comp_file)
    comp_cfg = comp_mgr.update_config(lan_enabled=True)
    token = comp_cfg["token"]

    obs_mgr = ObsidianManager(filepath=obs_file)
    monkeypatch.setattr(main_module, "CompanionManager", lambda: CompanionManager(filepath=comp_file))
    monkeypatch.setattr("app.routers.obsidian.ObsidianManager", lambda: obs_mgr)

    local_client = TestClient(main_module.app)

    # 本机 (loopback) 可读取 /api/obsidian/config
    r_local = local_client.get("/api/obsidian/config")
    assert r_local.status_code == 200
    assert r_local.json()["code"] == 0

    # 真实局域网 IP (192.168.1.50) 即使携带有效配对 token，也严禁读取或修改电脑本机 Obsidian 磁盘路径配置
    lan_client = TestClient(main_module.app, client=("192.168.1.50", 51234))
    r_lan_cfg = lan_client.get("/api/obsidian/config", headers={"X-Mozhou-Token": token})
    assert r_lan_cfg.status_code == 403
    r_lan_post = lan_client.post("/api/obsidian/config", json={"subfolder": "hack"}, headers={"X-Mozhou-Token": token})
    assert r_lan_post.status_code == 403

    # 但已配对手机端允许查询安全的 /api/obsidian/status（不含本机磁盘路径）
    r_lan_status = lan_client.get("/api/obsidian/status", headers={"X-Mozhou-Token": token})
    assert r_lan_status.status_code == 200
    assert "vault_path" not in r_lan_status.json()["data"]
