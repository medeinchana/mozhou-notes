import asyncio
import json
import os
import threading
import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
import httpx
from fastapi import BackgroundTasks, FastAPI, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import ffmpeg_helper
from app.db import library_dao
from app.db.engine import Base
from app.db.init_db import _ensure_video_task_columns
from app.routers import config, library, media
from app.routers import note as note_api
from app.services.task_status import update_status
from app.services import task_recovery
from app.services.transcriber_config_manager import TranscriberConfigManager


def test_media_scan_resolves_roots_once_and_sees_new_files(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.media_folders._tasks", lambda: [])
    roots = [tmp_path / name for name in ("data", "uploads", "screenshots")]
    for root in roots:
        (root / "sub").mkdir(parents=True)
        (root / "sub" / "课件.JPG").write_bytes(b"jpeg")
        (root / "info.json").write_text("{}")
    get_roots = Mock(return_value=roots)
    monkeypatch.setattr(media, "_roots", get_roots)
    monkeypatch.setattr(media, "PROJECT_ROOT", tmp_path)
    first = json.loads(media.list_media().body)["data"]
    assert first["total_size"] == 12
    assert {i["url"] for i in first["items"]} == {
        "/media/sub/课件.JPG", "/uploads/sub/课件.JPG", "/static/screenshots/sub/课件.JPG",
    }
    get_roots.assert_called_once()
    (roots[0] / "new.mp4").write_bytes(b"video")
    (roots[1] / "sub" / "课件.JPG").unlink()
    second = json.loads(media.list_media().body)["data"]
    assert second["count"] == 3 and second["total_size"] == 13


def test_manual_media_delete_only_accepts_scanned_file_types(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(media, "_roots", lambda: [tmp_path])
    manifest = tmp_path / "keep.gallery.json"
    manifest.write_text("{}")
    result = json.loads(media.delete_media(manifest.name).body)
    assert result["code"] == 404 and manifest.exists()


def test_external_media_root_paths_and_manual_cleanup(tmp_path, monkeypatch):
    project = tmp_path / "backend"
    external = tmp_path / "data"
    (external / "课程 01").mkdir(parents=True)
    lecture = external / "课程 01" / "video.mp4"
    lecture.write_bytes(b"test")
    other = external / "课程 01" / "lesson.json"
    other.write_text("{}")
    monkeypatch.setattr(media, "_roots", lambda: [external, project / "uploads", project / "static" / "screenshots"])
    monkeypatch.setattr(media, "PROJECT_ROOT", project)
    entry = media._scan()[0]
    assert entry["path"] == lecture.as_posix()
    assert entry["url"] == "/media/课程 01/video.mp4"
    assert entry["name"] == lecture.name and entry["kind"] == "video"
    result = json.loads(media.clean_all_media().body)["data"]
    assert result == {"deleted": 1, "freed": 4}
    assert other.exists() and not lecture.exists()


def test_ffmpeg_health_probe_reuses_only_unchanged_binary_and_never_grows_path(tmp_path, monkeypatch):
    tool = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    tool.write_bytes(b"v1")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(tmp_path))
    run = Mock()
    monkeypatch.setattr(ffmpeg_helper.subprocess, "run", run)
    assert ffmpeg_helper.check_ffmpeg_exists()
    assert ffmpeg_helper.check_ffmpeg_exists()
    assert os.environ["PATH"] == str(tmp_path)
    run.assert_called_once()
    tool.write_bytes(b"version 2")
    assert ffmpeg_helper.check_ffmpeg_exists()
    assert run.call_count == 2 and run.call_args.kwargs["timeout"] > 0
    tool.unlink()
    assert not ffmpeg_helper.check_ffmpeg_exists()


def test_configured_ffmpeg_is_available_to_subprocesses_once(tmp_path, monkeypatch):
    folder = tmp_path / "ffmpeg-bin"
    folder.mkdir()
    tool = folder / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    tool.write_bytes(b"ffmpeg")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(tool))
    monkeypatch.setattr(ffmpeg_helper.subprocess, "run", Mock())
    assert ffmpeg_helper.check_ffmpeg_exists() and ffmpeg_helper.check_ffmpeg_exists()
    assert os.environ["PATH"].split(os.pathsep) == [str(folder), str(tmp_path)]


@pytest.mark.parametrize("endpoint", [config.sys_health, config.deploy_status])
def test_status_probes_do_not_block_event_loop(endpoint, monkeypatch):
    probes = []
    monkeypatch.setattr(config, "ensure_ffmpeg_or_raise", lambda: probes.append(threading.get_ident()))
    monkeypatch.setattr(config, "get_cuda_info", lambda: dict(
        cuda_available=False, torch_installed=False, cuda_version=None, gpu_name=None))
    monkeypatch.setattr(config.transcriber_config_manager, "get_config", lambda: {"transcriber_type": "bcut"})
    assert json.loads(asyncio.run(endpoint()).body)["code"] == 0
    assert probes and probes[0] != threading.get_ident()


def test_compression_skips_short_polls_range_and_binary():
    from main import WorkbenchGZipMiddleware
    app = FastAPI()
    app.add_middleware(WorkbenchGZipMiddleware, minimum_size=1000, compresslevel=3)

    @app.get("/{path:path}")
    def serve(path: str):
        return Response(b"x" * (30 if path == "ping" else 5000))

    with TestClient(app) as client:
        assert client.get("/notes").headers.get("content-encoding") == "gzip"
        for path in ("/ping", "/media/demo.mp4", "/uploads/img.png", "/api/notes/export"):
            assert "content-encoding" not in client.get(path).headers
        assert "content-encoding" not in client.get("/test", headers={"Range": "bytes=1-2"}).headers


def test_old_database_migration_covers_sorted_queries_without_temp_sort():
    engine = create_engine("sqlite://")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE video_tasks (id INTEGER PRIMARY KEY, task_id TEXT, created_at DATETIME)")
        db.exec_driver_sql("INSERT INTO video_tasks VALUES (1, 'before', CURRENT_TIMESTAMP)")
    _ensure_video_task_columns(engine)
    _ensure_video_task_columns(engine)
    with engine.connect() as db:
        assert db.exec_driver_sql("SELECT task_id FROM video_tasks").scalar() == "before"
        for condition in ("", "WHERE status='SUCCESS'", "WHERE group_id='course'", "WHERE group_id IS NULL"):
            plan = db.exec_driver_sql(
                f"EXPLAIN QUERY PLAN SELECT * FROM video_tasks {condition} ORDER BY created_at DESC, id DESC LIMIT 50"
            ).fetchall()
            assert "TEMP B-TREE" not in str(plan), plan


@pytest.fixture
def library_db(tmp_path, monkeypatch):
    from app.services import vector_store
    engine = create_engine(f"sqlite:///{tmp_path / 'library.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(library_dao, "SessionLocal", sessionmaker(bind=engine))
    monkeypatch.setattr(library_dao, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(vector_store, "VECTOR_DB_DIR", str(tmp_path / "vectors"))
    yield engine
    engine.dispose()


def test_import_export_work_per_batch_and_preserve_duplicate_titles(library_db):
    queries = []
    event.listen(library_db, "before_cursor_execute", lambda *args: queries.append(args[2]))
    notes = [dict(id=f"prefix-{i}", title="课程", markdown=f"第{i}讲") for i in range(24)]
    imported = library.import_notes(library.NoteImportRequest(notes=notes))
    assert json.loads(imported.body)["data"]["imported"] == len(notes)
    assert sum(sql.startswith("SELECT") for sql in queries) <= 2
    assert json.loads(library.list_notes(page=0, page_size=250).body)["data"]["page_size"] == 200
    assert json.loads(library.list_notes(page=0).body)["data"]["page"] == 1
    queries.clear()

    async def collect():
        response = library.export_notes()
        return b"".join([part async for part in response.body_iterator])

    with zipfile.ZipFile(io.BytesIO(asyncio.run(collect()))) as z:
        assert len(set(z.namelist())) == len(notes)
        assert {z.read(k).decode().strip() for k in z.namelist()} == {n["markdown"] for n in notes}
    assert len(queries) <= 5


def test_live_metadata_update_does_not_overwrite_group_or_status(library_db):
    library_dao.upsert_note("n", {"title": "旧标题", "group_id": "g", "status": "SAVING"})
    library_dao.update_note_media("n", {"title": "新标题", "duration": 9, "status": "PENDING", "group_id": None})
    row = library_dao.get_note("n")
    assert (row["title"], row["group_id"], row["status"], row["duration"]) == ("新标题", "g", "SAVING", 9)
    assert not library_dao.set_note_status("missing", "SUCCESS")


def test_same_task_progress_updates_do_not_drop_logs(tmp_path):
    def report(i):
        update_status("same", "TRANSCRIBING", f"分段 {i}", tmp_path)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(report, range(60)))
    logs = json.loads((tmp_path / "same.status.json").read_bytes())["logs"]
    assert {row["message"] for row in logs} == {f"分段 {i}" for i in range(60)}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("content", [None, b'{"markdown":'])
def test_missing_or_invalid_success_result_never_polls_forever(tmp_path, monkeypatch, content):
    monkeypatch.setattr(note_api, "NOTE_OUTPUT_DIR", tmp_path)
    update_status("broken", "SUCCESS", output_dir=tmp_path)
    if content:
        (tmp_path / "broken.json").write_bytes(content)
    data = json.loads(note_api.get_task_status("broken").body)["data"]
    assert data["status"] == "FAILED" and "结果" in data["message"]


def test_metadata_failure_propagates_to_generator(monkeypatch):
    from app.services.note import NoteGenerator
    monkeypatch.setattr(library_dao, "upsert_note", Mock(side_effect=OSError("DB unavailable")))
    with pytest.raises(OSError, match="DB unavailable"):
        NoteGenerator.__new__(NoteGenerator)._save_metadata("task", Mock(), "local")


@pytest.fixture
def queue_env(tmp_path, monkeypatch, library_db):
    monkeypatch.setattr(note_api, "NOTE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(TranscriberConfigManager, "is_model_ready", lambda _: {"ready": True})
    return BackgroundTasks()


def test_invalid_batch_does_not_leave_any_pending_note(queue_env, tmp_path):
    batch = note_api.BatchRequest(
        items=[{"video_url": "https://www.bilibili.com/video/BV1DMxj6wEEN"}, {"video_url": " "}],
        model_name="model", provider_id="provider",
    )
    response = note_api.generate_batch(batch, queue_env)
    assert json.loads(response.body)["code"] == 400
    assert not queue_env.tasks and library_dao.list_notes()[1] == 0
    assert not list(tmp_path.glob("*.json"))


def test_collection_skips_only_completed_or_active_parts(queue_env, tmp_path):
    from app.routers import collection

    bvid = "BV1DMxj6wEEN"
    pages = {"pages": [{"page": n} for n in range(1, 5)]}
    library_dao.upsert_notes([
        ("failed", {"status": "FAILED", "platform": "bilibili", "video_id": f"{bvid}_p1"}),
        ("missing", {"status": "SUCCESS", "platform": "bilibili", "video_id": f"{bvid}_p2"}),
    ])
    (tmp_path / "missing.request.json").write_text("{}")
    batch = note_api.BatchRequest(
        items=[{"video_url": f"https://www.bilibili.com/video/{bvid}?p=3"}],
        model_name="model", provider_id="provider",
    )
    note_api.generate_batch(batch, queue_env)
    items = collection._from_pages(bvid, pages, library_dao.existing_video_ids())
    assert [item["generated"] for item in items] == [False, False, True, False]
    assert [item["generated"] for item in collection._from_pages(bvid, pages, {bvid})] == [True, False, False, False]


def test_task_limits_match_local_configuration(library_db, monkeypatch):
    from app.services.task_serial_executor import ConcurrentTaskExecutor

    executor = ConcurrentTaskExecutor(max_workers=2)
    monkeypatch.setattr(library, "task_serial_executor", executor)
    limits = json.loads(library.list_notes().body)["data"]["task_limits"]
    assert limits == {
        "concurrency": 2,
        "default_concurrency": 2,
        "visual_batch": 200,
        "rewrite_batch": 500,
        "group_name": 20,
    }
    executor.shutdown()


def test_visual_batch_queues_200_without_reading_full_notes(library_db, monkeypatch):
    from app.services import visual_analysis

    ids = [f"lesson-{i}" for i in range(200)]
    library_dao.upsert_notes([(key, {"status": "SUCCESS", "title": key}) for key in ids])
    monkeypatch.setattr(visual_analysis, "configuration", lambda: {"ready": True})
    monkeypatch.setattr(library, "_visual_batch", [])
    monkeypatch.setattr(library_dao, "read_result", Mock(side_effect=AssertionError("提前读取正文")))
    queries = []
    event.listen(library_db, "before_cursor_execute", lambda *args: queries.append(args[2]))
    waiting = BackgroundTasks()
    response = library.start_visual_batch(library.VisualBatchRequest(note_ids=ids), waiting)
    entries = json.loads(response.body)["data"]
    assert len(entries) == 200 and all(item["status"] == "queued" for item in entries)
    assert len(waiting.tasks) == 1 and [item["id"] for item in entries] == ids
    assert len(queries) == 1
    library_dao.read_result.assert_not_called()


def test_long_series_fetches_pages_and_rejects_repeated_results(monkeypatch):
    from app.routers import collection

    def fetch(_, params):
        start = (params["pn"] - 1) * 100
        return {"page": {"total": 203},
                "archives": [{"bvid": f"BV{i}"} for i in range(start, min(start + 100, 203))]}

    monkeypatch.setattr(collection, "_get", fetch)
    items = collection._from_series("1", "2", {"BV202"})
    assert len(items) == 203 and items[-1]["generated"]
    monkeypatch.setattr(collection, "_get", lambda *_: fetch(None, {"pn": 1}))
    with pytest.raises(ValueError, match="不完整"):
        collection._from_series("1", "2", set())


def test_queued_requests_survive_worker_init_failure(queue_env, tmp_path, monkeypatch):
    request = note_api.VideoRequest(
        platform="local", video_url="/uploads/file.mp4", quality="medium",
        model_name="model", provider_id="provider", group_id="group",
        prefetched_transcript={"segments": [{"start": 0, "end": 8, "text": "课堂"}]},
    )
    monkeypatch.setattr(note_api, "NoteGenerator", Mock(side_effect=RuntimeError("初始化失败")))
    task_id = json.loads(note_api.generate_note(request, queue_env).body)["data"]["task_id"]
    saved = json.loads((tmp_path / f"{task_id}.request.json").read_bytes())
    assert saved["group_id"] == "group" and "prefetched_transcript" not in saved
    assert (tmp_path / f"{task_id}_transcript.json").exists()
    assert queue_env.tasks[0].is_async
    asyncio.run(queue_env())
    assert library_dao.get_note_metadata(task_id)["status"] == "FAILED"
    assert json.loads(note_api.get_task_status(task_id).body)["data"]["status"] == "FAILED"


def test_invalid_client_subtitles_never_fall_through_to_paid_audio(queue_env):
    request = note_api.VideoRequest(
        platform="local", video_url="/uploads/file.mp4", quality="medium",
        model_name="model", provider_id="provider", prefetched_transcript={"segments": []},
    )
    assert json.loads(note_api.generate_note(request, queue_env).body)["code"] == 400
    assert not queue_env.tasks and library_dao.list_notes()[1] == 0


def test_missing_success_result_can_retry_same_request(queue_env, tmp_path):
    task_id = "00000000-0000-0000-0000-000000000543"
    request = note_api.VideoRequest(
        task_id=task_id, video_url="/uploads/file.mp4", platform="local", quality="medium",
        model_name="model", provider_id="provider",
    )
    library_dao.upsert_note(task_id, {"status": "SUCCESS"})
    update_status(task_id, "SUCCESS", output_dir=tmp_path)
    (tmp_path / f"{task_id}.request.json").write_text(request.model_dump_json(), encoding="utf-8")
    assert json.loads(note_api.generate_note(request, queue_env).body)["code"] == 0
    assert json.loads(note_api.generate_note(request, queue_env).body)["code"] == 409
    assert len(queue_env.tasks) == 1


def test_restart_preserves_active_workers_and_recovers_only_unfinished(library_db, tmp_path):
    states = {"queue": "PENDING", "download": "DOWNLOADING", "writing": "SUMMARIZING",
              "active": "VISUAL_ANALYZING", "ready": "PREPARED", "done": "SUCCESS", "saved": "SAVING"}
    for key, state in states.items():
        library_dao.upsert_note(key, {"status": state})
        update_status(key, state, output_dir=tmp_path)
    (tmp_path / "saved.json").write_bytes(b'{"markdown":"done","audio_meta":{"title":"saved"}}')
    (tmp_path / "queue.request.json").write_bytes(b'{"style":"exam"}')
    (tmp_path / "writing_transcript.json").write_bytes(b'{"text":"untouched"}')
    with task_recovery.worker_guard(tmp_path, 31234):
        path = tmp_path / "active.status.json"
        data = json.loads(path.read_bytes())
        path.write_text(json.dumps({**data, "worker_pid": 31234}), encoding="utf-8")
        task_recovery.recover_transcriptions()
        assert library_dao.get_note_metadata("active")["status"] == "VISUAL_ANALYZING"
    rows, _ = library_dao.list_notes()
    assert {row["id"]: row["status"] for row in rows} == {
        **states, "queue": "FAILED", "download": "FAILED", "writing": "FAILED", "saved": "SUCCESS",
    }
    assert (tmp_path / "writing_transcript.json").read_bytes() == b'{"text":"untouched"}'
    assert (tmp_path / "queue.request.json").read_bytes() == b'{"style":"exam"}'
    task_recovery.recover_transcriptions()
    assert library_dao.get_note_metadata("active")["status"] == "FAILED"


def test_async_prepare_snapshots_before_queue_and_handles_early_failure(queue_env, monkeypatch, tmp_path):
    from app.services import agent_workflow
    monkeypatch.setattr(agent_workflow, "NOTE_OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(agent_workflow, "prepare_note_materials", Mock(side_effect=ValueError("素材不可用")))
    payload = library.NotePrepareRequest(video_url="https://www.bilibili.com/video/BV1DMxj6wEEN?p=3",
                                         style="exam", section="01:00-05:00", async_mode=True)
    resp = json.loads(library.prepare_note(payload, queue_env).body)
    key = resp["data"]["task_id"]
    req = json.loads((tmp_path / f"{key}.request.json").read_bytes())
    assert req["section"] == payload.section and req["video_url"].endswith("?p=3")
    assert req["style"] == "exam"
    again = library.prepare_note(payload.model_copy(update={"task_id": key}), queue_env)
    assert json.loads(again.body)["code"] == 409
    assert len(queue_env.tasks) == 1
    asyncio.run(queue_env())
    assert library_dao.get_note_metadata(key)["status"] == "FAILED"


def test_bad_or_empty_gallery_keeps_no_partial_uploads(tmp_path, monkeypatch):
    monkeypatch.setattr(note_api, "UPLOAD_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(note_api.router)
    with TestClient(app) as client:
        for invalid in [("b.mp4", b"video"), ("empty.jpg", b"")]:
            result = client.post("/upload_gallery", files=[
                ("files", ("first.jpg", b"first")), ("files", invalid), ("files", ("last.jpg", b"last")),
            ]).json()
            assert result["code"] == 400
            assert not [p for p in tmp_path.rglob("*") if p.is_file()]
        assert client.post("/upload", files={"file": ("zero.mp4", b"")}).json()["code"] == 400
        assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_image_proxy_streams_and_preserves_upstream_status(monkeypatch):
    calls = []

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"chunk-1"
            yield b"chunk-2"

        async def aclose(self):
            calls.append("closed")

    def handler(request):
        assert "cookie" not in request.headers
        calls.append(request.url.path)
        return httpx.Response(404 if request.url.path == "/missing" else 200,
                              headers={"Content-Type": "image/png", "Set-Cookie": "test=1"}, stream=Chunks())

    app = FastAPI()
    app.include_router(note_api.router)
    app.state.image_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(note_api.httpx, "AsyncClient", Mock(side_effect=AssertionError("重复创建客户端")))
    with TestClient(app) as client:
        result = client.get("/image_proxy", params={"url": "https://test.invalid/cover"})
        assert result.status_code == 200 and result.content == b"chunk-1chunk-2"
        assert result.headers["content-type"] == "image/png"
        assert client.get("/image_proxy", params={"url": "https://test.invalid/missing"}).status_code == 404
    asyncio.run(app.state.image_client.aclose())
    assert calls == ["/cover", "closed", "/missing", "closed"]


def test_missing_legacy_result_is_retryable_without_changing_stored_task(queue_env, tmp_path):
    task_id = "00000000-0000-0000-0000-000000000456"
    library_dao.upsert_note(task_id, {"status": "SUCCESS"})
    (tmp_path / f"{task_id}.request.json").write_bytes(b'{"video_url":"/uploads/lecture.mp4"}')
    assert library_dao.list_notes()[0][0]["status"] == "FAILED"
    assert library_dao.list_notes(status="SUCCESS")[1] == 0
    assert library_dao.list_notes(status="FAILED")[1] == 1
    assert library_dao.get_note(task_id)["status"] == "FAILED"
    assert library_dao.get_note_metadata(task_id)["status"] == "SUCCESS"
    state = json.loads(note_api.get_task_status(task_id).body)["data"]
    assert state["status"] == "FAILED" and "缺失" in state["message"]
    (tmp_path / f"{task_id}.json").write_bytes(b'{"markdown":"restored"}')
    assert library_dao.list_notes()[0][0]["status"] == "SUCCESS"
    assert library_dao.get_note(task_id)["markdown"] == "restored"


def test_large_platform_id_is_read_without_rounding(queue_env, tmp_path):
    key = "large-number"
    number = 987654321012345678909876
    library_dao.upsert_note(key, {"status": "SUCCESS"})
    (tmp_path / f"{key}.json").write_text(json.dumps({"markdown": "test", "audio_meta": {"id": number}}))
    assert json.loads(library.get_note(key).body)["data"]["audio_meta"]["id"] == number
    assert json.loads(note_api.get_task_status(key).body)["data"]["result"]["audio_meta"]["id"] == number


def test_http_result_cache_reuses_across_pages_and_refreshes_on_replacement(queue_env, tmp_path, monkeypatch):
    from app.utils import note_helper
    key = "shared"
    path = tmp_path / f"{key}.json"
    library_dao.upsert_note(key, {"status": "SUCCESS", "title": "before"})
    raw = json.dumps({"markdown": "a" * 160000, "transcript": {"full_text": "lesson"}})
    path.write_text(raw, encoding="utf-8")
    original_time = path.stat().st_mtime_ns
    load = Mock(wraps=note_helper.from_json)
    monkeypatch.setattr(note_helper, "from_json", load)
    assert json.loads(library.get_note(key).body)["data"]["title"] == "before"
    assert json.loads(note_api.get_task_status(key).body)["data"]["result"]["markdown"] == "a" * 160000
    assert load.call_count == 1
    # 内部业务代码可编辑返回值，不应改变 HTTP 快照。
    library_dao.get_note(key)["transcript"]["full_text"] = "temporary"
    library_dao.upsert_note(key, {"title": "after"})
    data = json.loads(library.get_note(key).body)["data"]
    assert data["title"] == "after" and data["transcript"]["full_text"] == "lesson"
    path.write_text(raw.replace("a" * 160000, "b" * 160000), encoding="utf-8")
    os.utime(path, ns=(original_time, original_time))
    assert json.loads(library.get_note(key).body)["data"]["markdown"] == "b" * 160000
    assert json.loads(note_api.get_task_status(key).body)["data"]["result"]["markdown"] == "b" * 160000
    assert load.call_count == 2


def test_large_json_compression_cached_by_content_and_keeps_loop_free(monkeypatch):
    import gzip
    from main import WorkbenchGZipMiddleware
    from app.utils.response import ResponseWrapper
    app = FastAPI()
    app.add_middleware(WorkbenchGZipMiddleware, minimum_size=1000, compresslevel=3)
    threads = []
    loop = []
    compressed = gzip.compress

    def compress(*args, **kwargs):
        threads.append(threading.get_ident())
        return compressed(*args, **kwargs)

    monkeypatch.setattr(gzip, "compress", compress)

    @app.get("/api/notes/{task}")
    async def serve(task: str):
        loop.append(threading.get_ident())
        return ResponseWrapper.success({"markdown": task * 200000})

    with TestClient(app) as client:
        for task in ("a", "a", "b"):
            resp = client.get("/api/notes/" + task)
            assert resp.headers["content-encoding"] == "gzip"
            assert resp.json()["data"]["markdown"] == task * 200000
        for headers in ({"Accept-Encoding": "gzip;q=0"}, {"Range": "bytes=1-3"}, {"Accept-Encoding": "identity"}):
            assert not client.get("/api/notes/b", headers=headers).headers.get("content-encoding")
    assert len(threads) == 2 and set(threads).isdisjoint(loop)


def test_legacy_delete_requires_a_unique_completed_task_and_cleans_index(library_db, tmp_path, monkeypatch):
    from app.services import vector_store
    cleanup = Mock()
    monkeypatch.setattr(vector_store, "VectorStoreManager", lambda: Mock(delete_index=cleanup))
    (tmp_path / "vectors").mkdir()
    (tmp_path / "vectors" / "chroma.sqlite3").touch()
    data = note_api.RecordRequest(video_id="sample", platform="local")
    assert json.loads(note_api.delete_task(data).body)["code"] == 404
    library_dao.upsert_note("one", {**data.model_dump(), "status": "DOWNLOADING"})
    assert json.loads(note_api.delete_task(data).body)["code"] == 409
    assert json.loads(library.delete_note("one").body)["code"] == 409
    library_dao.set_note_status("one", "SUCCESS")
    library_dao.upsert_note("two", {**data.model_dump(), "status": "SUCCESS"})
    assert json.loads(note_api.delete_task(data).body)["code"] == 409
    assert library_dao.list_notes()[1] == 2
    library_dao.delete_note("two")
    cleanup.reset_mock()
    (tmp_path / "one.json").write_bytes(b'{"markdown":"one"}')
    (tmp_path / "one.request.json").write_bytes(b"{}")
    (tmp_path / "course.mp4").write_bytes(b"keep shared media")
    assert json.loads(note_api.delete_task(data).body)["code"] == 0
    assert library_dao.get_note_metadata("one") is None
    assert not list(tmp_path.glob("one*.json"))
    cleanup.assert_called_once_with("one")
    assert (tmp_path / "course.mp4").exists()


@pytest.mark.parametrize("status", ["FAILED", "PREPARED", "SUCCESS"])
def test_delete_task_only_cleans_its_own_files(library_db, tmp_path, status):
    for task_id in ("target", "same-source"):
        library_dao.upsert_note(task_id, {"video_id": "shared", "status": status})
        for suffix in (".request.json", ".status.json", "_transcript.json", ".prepared.json", ".json"):
            (tmp_path / f"{task_id}{suffix}").write_bytes(b"{}")
    (tmp_path / "shared.mp4").write_bytes(b"video")
    assert json.loads(library.delete_note("target").body)["code"] == 0
    assert not list(tmp_path.glob("target*"))
    assert len(list(tmp_path.glob("same-source*"))) == 5
    assert (tmp_path / "shared.mp4").read_bytes() == b"video"
    assert [n["id"] for n in library_dao.list_notes()[0]] == ["same-source"]


@pytest.mark.parametrize("status", ["PENDING", "TRANSCRIBING", "SAVING"])
def test_active_task_cannot_be_deleted(library_db, tmp_path, status):
    library_dao.upsert_note("course", {"status": status})
    saved = tmp_path / "course.status.json"
    saved.write_bytes(b"{}")
    assert json.loads(library.delete_note("course").body)["code"] == 409
    assert library_dao.get_note_metadata("course")["status"] == status
    assert saved.exists()


def test_batch_delete_rolls_back_if_any_task_is_busy_missing_or_moved(library_db, tmp_path):
    group = library_dao.create_group("高数")["id"]
    ids = [f"task-{i}" for i in range(401)]
    library_dao.upsert_notes([(key, {"group_id": group}) for key in ids])
    result = tmp_path / "task-0.json"
    result.write_bytes(b"{}")
    library_dao.set_note_status(ids[-1], "PENDING")
    with pytest.raises(ValueError):
        library_dao.delete_notes(ids)
    library_dao.set_note_status(ids[-1], "SUCCESS")
    library_dao.update_note_group(ids[-1], None)
    with pytest.raises(ValueError):
        library_dao.delete_notes([], delete_groups={group: ids})
    with pytest.raises((LookupError, ValueError)):
        library_dao.delete_notes([ids[0], "missing"])
    assert result.exists() and library_dao.list_notes()[1] == 401
    assert library_dao.list_groups()[0]["count"] == 400
    assert library_dao.delete_notes(ids) == 401
    assert not result.exists() and library_dao.list_groups()[0]["count"] == 0
    assert library_dao.delete_notes([], delete_groups={group: []}) == 0
    assert library_dao.list_groups() == []


def test_folder_delete_refuses_active_visual_job_and_preserves_every_folder(library_db, monkeypatch):
    from app.services import visual_analysis
    groups = [library_dao.create_group(name)["id"] for name in ("概论", "实践")]
    for i, gid in enumerate(groups):
        library_dao.upsert_note(f"item{i}", {"group_id": gid})
    data = library.NoteBatchDeleteRequest(task_ids=[], delete_groups={groups[0]: ["item0"], groups[1]: ["item1"]})
    monkeypatch.setattr(library, "_visual_batch", [{"id": "item1", "status": "queued"}])
    assert json.loads(library.batch_delete_notes(data).body)["code"] == 409
    assert json.loads(library.delete_note("item1").body)["code"] == 409
    monkeypatch.setattr(library, "_visual_batch", [])
    with visual_analysis._lock("item0", "agent-clips"):
        assert json.loads(library.batch_delete_notes(data).body)["code"] == 409
        assert json.loads(library.delete_note("item0").body)["code"] == 409
    library_dao.upsert_note("late", {"group_id": groups[1]})
    assert json.loads(library.batch_delete_notes(data).body)["code"] == 409
    assert library_dao.list_notes()[1] == 3
    assert len(library_dao.list_groups()) == 2


def test_retry_in_progress_cannot_lose_its_task_to_delete(queue_env, tmp_path, monkeypatch):
    task_id = "00000000-0000-0000-0000-000000000719"
    request = note_api.VideoRequest(
        task_id=task_id, video_url="/uploads/file.mp4", platform="local", quality="medium",
        model_name="model", provider_id="provider",
    )
    library_dao.upsert_note(task_id, {"status": "FAILED"})
    (tmp_path / f"{task_id}.request.json").write_text(request.model_dump_json(), encoding="utf-8")
    staging, resume = threading.Event(), threading.Event()
    save = note_api._save_request

    def pause(job):
        staging.set()
        assert resume.wait(5)
        save(job)

    monkeypatch.setattr(note_api, "_save_request", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        retry = pool.submit(note_api.generate_note, request, queue_env)
        assert staging.wait(5)
        deletion = pool.submit(library.delete_note, task_id)
        try:
            deletion.result(timeout=0.2)
        except TimeoutError:
            pass
        finally:
            resume.set()
        assert json.loads(retry.result().body)["code"] == 0
        assert json.loads(deletion.result().body)["code"] == 409
    assert library_dao.get_note_metadata(task_id)["status"] == "PENDING"


def test_failed_worker_does_not_strand_later_jobs():
    from app.services.task_serial_executor import ConcurrentTaskExecutor
    executor = ConcurrentTaskExecutor(max_workers=1)
    seen = []

    def process(index):
        seen.append(index)
        if index == 1:
            raise RuntimeError("第一节失败")

    try:
        with pytest.raises(RuntimeError, match="第一节失败"):
            asyncio.run(executor.run_batch(process, [(1,), (2,), (3,)]))
    finally:
        executor.shutdown()
    assert seen == [1, 2, 3]


def test_restart_releases_broken_progress_but_leaves_cache(library_db, tmp_path):
    library_dao.upsert_note("broken", {"status": "DOWNLOADING"})
    (tmp_path / "broken.status.json").write_bytes(b'{"stat')
    (tmp_path / "broken.request.json").write_bytes(b'{"style":"skill"}')
    task_recovery.recover_transcriptions()
    assert library_dao.get_note_metadata("broken")["status"] == "FAILED"
    assert json.loads((tmp_path / "broken.status.json").read_bytes())["status"] == "FAILED"
    assert json.loads((tmp_path / "broken.request.json").read_bytes())["style"] == "skill"
