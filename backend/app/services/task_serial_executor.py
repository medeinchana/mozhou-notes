import asyncio
import os
from concurrent.futures import ThreadPoolExecutor, Future
from typing import Any, Callable, Iterable

MAX_TASK_WORKERS = 8
DEFAULT_BATCH_CONCURRENCY = 4


class ConcurrentTaskExecutor:
    """使用线程池并发执行任务，替代原来的串行锁。"""

    def __init__(self, max_workers: int | None = None):
        configured = max_workers if max_workers is not None else int(os.getenv("TASK_MAX_WORKERS", str(MAX_TASK_WORKERS)))
        self._max_workers = max(1, min(configured, MAX_TASK_WORKERS))
        self._pool = ThreadPoolExecutor(max_workers=self._max_workers)

    @property
    def max_workers(self) -> int:
        return self._max_workers

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        return self._pool.submit(fn, *args, **kwargs)

    def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return self.submit(fn, *args, **kwargs).result()

    async def run_async(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        # 后台长任务等待全局线程池时，不占用 FastAPI 的请求线程。
        return await asyncio.shield(asyncio.wrap_future(self.submit(fn, *args, **kwargs)))

    async def run_batch(self, fn: Callable[..., Any], jobs: Iterable[tuple], limit: int = DEFAULT_BATCH_CONCURRENCY) -> None:
        """按空位补充本批任务，避免整批占满全局等待队列。"""
        remaining = iter(jobs)
        limit = max(1, min(limit, self._max_workers))
        first_error = None

        async def consume():
            nonlocal first_error
            for args in remaining:
                try:
                    await self.run_async(fn, *args)
                except Exception as exc:
                    # 单节意外失败也要继续取下一节，不能让其余任务永久停在排队状态。
                    if first_error is None:
                        first_error = exc

        await asyncio.gather(*(consume() for _ in range(limit)))
        if first_error is not None:
            raise first_error

    def shutdown(self, wait: bool = True):
        self._pool.shutdown(wait=wait)


# 保持向后兼容的导出名
SerialTaskExecutor = ConcurrentTaskExecutor
task_serial_executor = ConcurrentTaskExecutor()
