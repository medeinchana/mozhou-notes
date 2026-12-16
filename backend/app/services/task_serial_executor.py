"""受控并发后台任务执行器：支持异步桥接与有界批量滑动窗口调度。"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
import os
from typing import Any

MAX_TASK_WORKERS = 8
DEFAULT_BATCH_CONCURRENCY = 4


class ConcurrentTaskExecutor:
    """使用有界线程池执行耗时音视频下载、转写与总结任务，避免阻塞 FastAPI 事件循环。"""

    def __init__(self, max_workers: int | None = None) -> None:
        raw_workers = (
            max_workers
            if max_workers is not None
            else int(os.getenv("TASK_MAX_WORKERS", str(MAX_TASK_WORKERS)))
        )
        self._max_workers = max(1, min(raw_workers, MAX_TASK_WORKERS))
        self._pool = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="mozhou-task",
        )

    @property
    def max_workers(self) -> int:
        return self._max_workers

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
        return self._pool.submit(fn, *args, **kwargs)

    def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return self.submit(fn, *args, **kwargs).result()

    async def run_async(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return await asyncio.shield(asyncio.wrap_future(self.submit(fn, *args, **kwargs)))

    async def run_batch(
        self,
        fn: Callable[..., Any],
        jobs: Iterable[tuple[Any, ...]],
        limit: int = DEFAULT_BATCH_CONCURRENCY,
    ) -> None:
        """以固定并发槽位流式拉取批次任务；单项异常记录后继续排空队列，防止后续分集滞留。"""
        pending = iter(jobs)
        concurrency = max(1, min(limit, self._max_workers))
        first_error: Exception | None = None

        async def _worker() -> None:
            nonlocal first_error
            for job_args in pending:
                try:
                    await self.run_async(fn, *job_args)
                except Exception as exc:
                    if first_error is None:
                        first_error = exc

        await asyncio.gather(*(_worker() for _ in range(concurrency)))
        if first_error is not None:
            raise first_error

    def shutdown(self, wait: bool = True) -> None:
        self._pool.shutdown(wait=wait)


SerialTaskExecutor = ConcurrentTaskExecutor
task_serial_executor = ConcurrentTaskExecutor()
