import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import BackgroundTasks
from pydantic import ValidationError

from app.routers import library, note
from app.services.task_serial_executor import ConcurrentTaskExecutor
from app.services.transcriber_config_manager import TranscriberConfigManager


def test_batch_limits(monkeypatch):
    args = dict(items=[], model_name='model', provider_id='provider')
    assert note.BatchRequest(**args).batch_concurrency == 4
    assert note.BatchRequest(**args, batch_concurrency=8).batch_concurrency == 8
    for invalid in (0, 9):
        with pytest.raises(ValidationError):
            note.BatchRequest(**args, batch_concurrency=invalid)
    assert len(library.VisualBatchRequest(note_ids=list(map(str, range(200)))).note_ids) == 200
    with pytest.raises(ValidationError):
        library.VisualBatchRequest(note_ids=list(map(str, range(201))))
    for configured, limit in [('2', 2), ('40', 8), ('0', 1)]:
        monkeypatch.setenv('TASK_MAX_WORKERS', configured)
        executor = ConcurrentTaskExecutor()
        assert executor.max_workers == limit
        executor.shutdown()


@pytest.mark.parametrize('global_limit, batch_limit, expected_peak', [(8, 8, 8), (8, 4, 5), (8, 1, 2), (3, 8, 3)])
def test_single_and_batch_share_slots(monkeypatch, tmp_path, global_limit, batch_limit, expected_peak):
    monkeypatch.setenv('TASK_MAX_WORKERS', str(global_limit))
    executor = ConcurrentTaskExecutor()
    monkeypatch.setattr(note, 'task_serial_executor', executor)
    monkeypatch.setattr(note, 'NOTE_OUTPUT_DIR', str(tmp_path))
    monkeypatch.setattr(note, 'update_status', lambda *args: None)
    monkeypatch.setattr(note, 'upsert_notes', lambda *args: None)
    monkeypatch.setattr(TranscriberConfigManager, 'is_model_ready', lambda _: {'ready': True})

    lock = threading.Condition()
    release = threading.Event()
    seen = []

    class FakeGenerator:
        def generate(self, **kwargs):
            with lock:
                seen.append(kwargs['task_id'])
                lock.notify_all()
            release.wait(timeout=5)

    monkeypatch.setattr(note, 'NoteGenerator', FakeGenerator)
    url = 'https://www.bilibili.com/video/BV1DMxj6wEEN'
    batch = note.BatchRequest(
        items=[{'video_url': f'{url}?p={n}'} for n in range(1, 87)],
        model_name='model', provider_id='provider', batch_concurrency=batch_limit,
    )
    queue = BackgroundTasks()
    response = note.generate_batch(batch, queue)
    result = json.loads(response.body)['data']
    assert result['count'] == 86
    assert result['concurrency'] == min(global_limit, batch_limit)
    assert len(list(tmp_path.glob("*.request.json"))) == 86
    with ThreadPoolExecutor(max_workers=2) as callers:
        try:
            single = callers.submit(note.run_note_task, 'single', url, 'bilibili', 'medium',
                                    model_name='model', provider_id='provider')
            with lock:
                assert lock.wait_for(lambda: len(seen) == 1, timeout=2)
            jobs = callers.submit(asyncio.run, queue())
            with lock:
                assert lock.wait_for(lambda: len(seen) >= expected_peak, timeout=2)
                assert not lock.wait_for(lambda: len(seen) > expected_peak, timeout=.3)
        finally:
            release.set()
        single.result()
        jobs.result()
    executor.shutdown()
    assert len(seen) == len(set(seen)) == 87


def test_visual_batch_uses_free_slots_only(monkeypatch):
    from app.services import visual_analysis

    executor = ConcurrentTaskExecutor(max_workers=3)
    monkeypatch.setattr(library, 'task_serial_executor', executor)
    monkeypatch.setattr(library, '_visual_batch', [])
    monkeypatch.setattr(library, '_reindex_task_safe', lambda _: None)
    monkeypatch.setattr(library.library_dao, 'get_batch_metadata', lambda ids: {k: {'status': 'SUCCESS'} for k in ids})
    monkeypatch.setattr(library.library_dao, 'get_note', lambda key: {
        'status': 'SUCCESS', 'markdown': f'/media/vision/{key}/frame.png', 'style': 'skill',
    })
    monkeypatch.setattr(visual_analysis, 'configuration', lambda: {'ready': True})
    monkeypatch.setattr(visual_analysis, 'find_video', lambda _: 'test.mp4')
    release = threading.Event()
    started = threading.Barrier(3)

    def analyze(_video, key, *_, course_detail=False):
        assert course_detail is True
        if key in ('a', 'b'):
            started.wait(timeout=3)
        release.wait(timeout=5)

    monkeypatch.setattr(visual_analysis, 'analyze', analyze)
    queue = BackgroundTasks()
    library.start_visual_batch(library.VisualBatchRequest(note_ids=list('abcd')), queue)
    # 已有一项工作占用共享池，配图只能同时启动两项。
    executor.submit(release.wait, 5)
    with ThreadPoolExecutor(max_workers=1) as caller:
        jobs = caller.submit(asyncio.run, queue())
        try:
            started.wait(timeout=3)
            assert [item['status'] for item in library._visual_batch] == ['running', 'running', 'queued', 'queued']
        finally:
            release.set()
        jobs.result()
    executor.shutdown()
    assert all(item['status'] == 'done' for item in library._visual_batch)
