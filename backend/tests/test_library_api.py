"""笔记库/分组 API 回归测试（独立临时 SQLite）。"""
import os
import pathlib
import subprocess
import sys
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_groups_and_notes_roundtrip(tmp_path):
    script = textwrap.dedent(
        """
        import os, sys
        sys.path.insert(0, os.environ["BACKEND_ROOT"])
        from app.db.init_db import init_db
        init_db()
        from app import create_app
        from fastapi.testclient import TestClient

        client = TestClient(create_app(lifespan=None))

        group = client.post("/api/groups", json={"name": "考研数学"}).json()
        assert group["code"] == 0, group
        gid = group["data"]["id"]

        imported = client.post(
            "/api/notes/import",
            json={"notes": [{
                "task_id": "t1",
                "title": "线性代数第 12 讲",
                "duration": 2538,
                "status": "SUCCESS",
                "group_id": gid,
                "markdown": "## 一、测试",
            }]},
        ).json()
        assert imported["code"] == 0, imported

        notes = client.get("/api/notes").json()["data"]
        assert notes["total"] == 1
        assert notes["items"][0]["group_id"] == gid

        detail = client.get("/api/notes/t1").json()["data"]
        assert detail["markdown"] == "## 一、测试"

        moved = client.patch("/api/notes/t1", json={"group_id": None}).json()["data"]
        assert moved["group_id"] is None

        assert client.delete(f"/api/groups/{gid}").json()["code"] == 0
        visual_loaded = "app.services.visual_analysis" in sys.modules
        assert client.delete("/api/notes/t1").json()["code"] == 0
        assert client.get("/api/notes").json()["data"]["total"] == 0
        assert client.get("/api/notes/t1").json()["code"] == 404
        assert client.delete("/api/notes/t1").json()["code"] == 404

        folder = client.post("/api/groups", json={"name": "课程"}).json()["data"]["id"]
        lessons = [{"id": f"lesson-{i}", "group_id": folder, "markdown": "片段"} for i in range(53)]
        assert client.post("/api/notes/import", json={"notes": lessons}).json()["code"] == 0
        remove = "/api/notes/batch-delete"
        partial = {"task_ids": [], "delete_groups": {folder: ["lesson-0", "lesson-1"]}}
        assert client.post(remove, json=partial).json()["code"] == 409
        assert client.get("/api/notes").json()["data"]["total"] == 53
        assert client.post(remove, json={"task_ids": ["lesson-1", "lesson-1"]}).json()["data"]["deleted"] == 1
        assert client.get("/api/groups").json()["data"][0]["count"] == 52
        all_ids = [item["id"] for item in lessons if item["id"] != "lesson-1"]
        second = client.post("/api/groups", json={"name": "实操"}).json()["data"]["id"]
        extra = [{"id": "lab", "group_id": second}, {"id": "loose"}]
        assert client.post("/api/notes/import", json={"notes": extra}).json()["code"] == 0
        targets = {"task_ids": ["loose"], "delete_groups": {folder: all_ids, second: ["lab"]}}
        result = client.post(remove, json=targets).json()
        assert result["data"]["deleted"] == 54, result
        assert ("app.services.visual_analysis" in sys.modules) == visual_loaded
        assert client.get("/api/groups").json()["data"] == []
        assert client.get("/api/notes").json()["data"]["total"] == 0
        """
    )
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["BACKEND_ROOT"] = str(ROOT)
    env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'test.db'}"
    env["NOTE_OUTPUT_DIR"] = str(tmp_path / "results")
    env["VECTOR_DB_DIR"] = str(tmp_path / "vectors")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH")]))

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stdout + result.stderr
