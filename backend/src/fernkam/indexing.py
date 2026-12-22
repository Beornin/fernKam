"""How hard indexing works: one thread count for every job (Maintenance › Indexing threads).

The count is saved in app_settings and read live, so a run left going overnight can be slowed down
when a game starts, and sped up again, without a restart. Every job takes a turn at `gate` for each
photo it works on, and does its CPU work on POOL, whose threads run at below-normal priority: a
game (or fernKam's own window) wins any core they both want.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

KEY = "index_threads"
CPUS = os.cpu_count() or 4
_limit = CPUS


def limit() -> int:
    return _limit


def set_limit(n: int) -> int:
    """Take effect at once: jobs waiting at the gate start when there is room."""
    global _limit
    _limit = max(1, min(int(n), CPUS))
    gate.wake()
    return _limit


class _Gate:
    """`async with gate:` lets limit() holders in at a time; the rest wait their turn."""

    def __init__(self) -> None:
        self.active = 0
        self._waiting: deque[asyncio.Future] = deque()

    def wake(self) -> None:
        room = _limit - self.active
        while room > 0 and self._waiting:
            fut = self._waiting.popleft()
            if not fut.done():
                fut.set_result(None)
                room -= 1

    async def __aenter__(self) -> None:
        while self.active >= _limit:
            fut = asyncio.get_running_loop().create_future()
            self._waiting.append(fut)
            try:
                await fut
            except asyncio.CancelledError:
                self.wake()   # a turn given to a waiter that is gone goes to the next
                raise
        self.active += 1

    async def __aexit__(self, *exc) -> None:
        self.active -= 1
        self.wake()


gate = _Gate()


def lower_priority() -> None:
    """Below-normal priority for the calling thread (Windows)."""
    if sys.platform == "win32":
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        k.SetThreadPriority(k.GetCurrentThread(), -1)   # THREAD_PRIORITY_BELOW_NORMAL


# The CPU-bound part of indexing (decoding, resizing, WebP, hashing) runs here, not on asyncio's
# default executor that serves every request.
POOL = ThreadPoolExecutor(max_workers=CPUS, thread_name_prefix="fernkam-index", initializer=lower_priority)

_END = object()
_big = threading.Semaphore(1)
BIG_FILE = 48 << 20


@contextlib.contextmanager
def disk(path):
    """Read a file for decoding. One big file at a time: a hard drive that serves several streams
    seeks between them (measured on this library's D: drive: 4 readers 25 MB/s, 1 reader 88 MB/s)."""
    try:
        big = os.path.getsize(path) > BIG_FILE
    except OSError:
        big = False
    if big:
        with _big:
            yield
    else:
        yield


async def _gated(work, item):
    async with gate:
        return await work(item)


async def run_all(items, work, tick=None) -> list:
    """`await work(item)` for every item, a few at a time, and the results as they finish. Each one
    waits its turn at the gate, so only limit() work at once, however the limit changes meanwhile.
    tick(done), about once a second, returns True to start no more (Cancel)."""
    it, running, results, last = iter(items), set(), [], time.monotonic()
    stop = False
    try:
        while True:
            while not stop and len(running) < CPUS and (item := next(it, _END)) is not _END:
                running.add(asyncio.ensure_future(_gated(work, item)))
            if not running:
                return results
            finished, running = await asyncio.wait(running, timeout=1, return_when=asyncio.FIRST_COMPLETED)
            if bad := [e for f in finished if (e := f.exception()) is not None]:
                raise bad[0]
            results.extend(f.result() for f in finished)
            if tick and time.monotonic() - last >= 1:
                last = time.monotonic()
                stop = await tick(len(results))
    finally:
        for f in running:
            f.cancel()


async def prefetch(items, fn, ahead: int = 4):
    """Yield (item, fn(item)) in order, with fn (blocking) run on POOL for the next `ahead` items
    while the caller works on this one: decoding the next photos while the GPU runs this batch."""
    loop = asyncio.get_running_loop()
    it, queue = iter(items), deque()

    async def job(item):
        async with gate:
            return await loop.run_in_executor(POOL, fn, item)

    def fill() -> None:
        while len(queue) < ahead and (item := next(it, _END)) is not _END:
            queue.append((item, asyncio.ensure_future(job(item))))

    fill()
    try:
        while queue:
            item, fut = queue.popleft()
            result = await fut
            fill()
            yield item, result
    finally:
        for _, fut in queue:
            fut.cancel()


async def load() -> None:
    """Startup: take the saved thread count."""
    from fernkam.db.app_settings import get_setting
    from fernkam.db.session import async_session_factory
    async with async_session_factory() as db:
        raw = await get_setting(db, KEY)
    if raw and raw.isdigit():
        set_limit(int(raw))


async def save(db, n: int) -> int:
    from fernkam.db.app_settings import set_setting
    n = set_limit(n)
    await set_setting(db, KEY, str(n))
    return n
