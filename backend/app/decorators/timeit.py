"""函数耗时诊断装饰器。"""
from __future__ import annotations

from collections.abc import Callable
import functools
import time
from typing import ParamSpec, TypeVar

from app.utils.logger import get_logger

P = ParamSpec("P")
R = TypeVar("R")

logger = get_logger(__name__)


def timeit(func: Callable[P, R]) -> Callable[P, R]:
    """记录同步调用耗时并返回原始执行结果。"""

    @functools.wraps(func)
    def _timed(*args: P.args, **kwargs: P.kwargs) -> R:
        started = time.perf_counter()
        try:
            return func(*args, **kwargs)
        finally:
            elapsed = time.perf_counter() - started
            logger.info("%s completed in %.4fs", func.__qualname__, elapsed)

    return _timed
