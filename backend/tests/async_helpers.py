import asyncio
from collections.abc import Coroutine
from typing import Any

from app.core.platform import compatible_loop_factory


def run_async[T](coro: Coroutine[Any, Any, T]) -> T:
    loop_factory = compatible_loop_factory()
    if loop_factory is None:
        return asyncio.run(coro)
    return asyncio.run(coro, loop_factory=loop_factory)
