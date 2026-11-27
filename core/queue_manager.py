import asyncio
import logging
import os
import shutil
from typing import Any, Callable, Coroutine, Optional

from config import MAX_CONCURRENT_JOBS

logger = logging.getLogger("BatchManagerQueue")


class TaskQueueManager:
    """Controlled concurrency queue with duplicate task prevention and fault isolation."""

    def __init__(self, max_concurrency: int = MAX_CONCURRENT_JOBS):
        self._sem = asyncio.Semaphore(max(1, max_concurrency))
        self._active_keys: set[tuple[int, str]] = set()
        self._lock = asyncio.Lock()

    async def submit(
        self,
        user_id: int,
        task_key: str,
        coro_factory: Callable[[], Coroutine[Any, Any, None]],
        on_duplicate: Optional[Callable[[], Coroutine[Any, Any, None]]] = None,
    ) -> bool:
        dedup_key = (user_id, task_key)
        async with self._lock:
            if dedup_key in self._active_keys:
                if on_duplicate:
                    await on_duplicate()
                return False
            self._active_keys.add(dedup_key)

        asyncio.create_task(self._runner(dedup_key, coro_factory))
        return True

    async def _runner(self, dedup_key: tuple[int, str], coro_factory: Callable[[], Coroutine[Any, Any, None]]) -> None:
        try:
            async with self._sem:
                await coro_factory()
        except Exception as exc:
            logger.exception("Unhandled error in queued task %s: %s", dedup_key, exc)
        finally:
            async with self._lock:
                self._active_keys.discard(dedup_key)


def cleanup_dir(path: str) -> None:
    if path and os.path.exists(path):
        shutil.rmtree(path, ignore_errors=True)
