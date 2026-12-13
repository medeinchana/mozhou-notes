import os
from concurrent.futures import ThreadPoolExecutor, Future
from typing import Any, Callable

MAX_TASK_WORKERS = 3


class ConcurrentTaskExecutor:
    """使用线程池并发执行任务，替代原来的串行锁。"""

    def __init__(self, max_workers: int | None = None):
        configured = max_workers if max_workers is not None else int(os.getenv("TASK_MAX_WORKERS", "3"))
        self._max_workers = max(1, min(configured, MAX_TASK_WORKERS))
        self._pool = ThreadPoolExecutor(max_workers=self._max_workers)

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
        return self._pool.submit(fn, *args, **kwargs)

    def run(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return self.submit(fn, *args, **kwargs).result()

    def shutdown(self, wait: bool = True):
        self._pool.shutdown(wait=wait)


# 保持向后兼容的导出名
SerialTaskExecutor = ConcurrentTaskExecutor
task_serial_executor = ConcurrentTaskExecutor()
