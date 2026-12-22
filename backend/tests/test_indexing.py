"""Indexing threads: the live limit, the gate every job passes, jobs that run a few photos at a
time, decoding ahead of the GPU, one big file at a time, below-normal priority, and the
fingerprint step skipping files that have not changed. No database.

Run directly: python backend/tests/test_indexing.py
"""
import asyncio
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fernkam import indexing  # noqa: E402


class Watch:
    """How many of something ran at once."""
    def __init__(self):
        self.now = self.peak = 0

    async def hold(self, seconds: float = 0.05):
        self.now += 1
        self.peak = max(self.peak, self.now)
        await asyncio.sleep(seconds)
        self.now -= 1


def fresh_gate():
    indexing.gate = indexing._Gate()   # one gate per event loop in these tests
    indexing.set_limit(indexing.CPUS)


def test_limit_is_kept_between_one_and_the_cpu_count() -> None:
    fresh_gate()
    assert indexing.set_limit(0) == 1
    assert indexing.set_limit(10_000) == indexing.CPUS
    assert indexing.set_limit(3) == 3 and indexing.limit() == 3


async def _gate_follows_the_limit() -> None:
    fresh_gate()
    indexing.set_limit(2)
    w = Watch()

    async def job():
        async with indexing.gate:
            await w.hold()

    await asyncio.gather(*[job() for _ in range(8)])
    assert w.peak == 2, w.peak
    # Lowered while jobs wait: the next ones go one at a time.
    w2 = Watch()

    async def job2():
        async with indexing.gate:
            await w2.hold(0.1)

    tasks = [asyncio.ensure_future(job2()) for _ in range(6)]
    await asyncio.sleep(0.02)
    indexing.set_limit(1)
    await asyncio.gather(*tasks)
    assert w2.peak == 2, w2.peak   # the two that had begun
    assert indexing.gate.active == 0
    # Raised while jobs wait: they start at once, not when somebody finishes.
    indexing.set_limit(1)
    w3 = Watch()
    tasks = [asyncio.ensure_future(job3(w3)) for _ in range(4)]
    await asyncio.sleep(0.02)
    indexing.set_limit(4)
    await asyncio.sleep(0.05)
    assert w3.now == 4, f"{w3.now} running after the limit was raised"
    await asyncio.gather(*tasks)


async def job3(w):
    async with indexing.gate:
        await w.hold(0.3)


def test_gate_follows_the_limit() -> None:
    asyncio.run(_gate_follows_the_limit())


async def _run_all_returns_everything_and_stops_on_cancel() -> None:
    fresh_gate()
    indexing.set_limit(3)
    w = Watch()

    async def work(i):
        await w.hold(0.02)
        return i * 2

    out = await indexing.run_all(range(20), work)
    assert sorted(out) == [i * 2 for i in range(20)] and w.peak == 3, (w.peak, out)

    started = []

    async def slow(i):
        started.append(i)
        await asyncio.sleep(0.4)

    async def tick(done):
        return True   # Cancel, at the first look

    await indexing.run_all(range(200), slow, tick)
    assert 0 < len(started) < 200, len(started)   # the ones begun finished; no more were begun

    async def boom(i):
        raise ValueError("bad photo")

    try:
        await indexing.run_all(range(3), boom)
    except ValueError:
        pass
    else:
        raise AssertionError("a job's error was swallowed")


def test_run_all() -> None:
    asyncio.run(_run_all_returns_everything_and_stops_on_cancel())


async def _prefetch_overlaps_the_consumer() -> None:
    fresh_gate()
    seen = []

    def decode(i):
        time.sleep(0.05)
        return i * 10

    t0 = time.perf_counter()
    async for item, result in indexing.prefetch(range(8), decode, ahead=3):
        await asyncio.sleep(0.05)   # the GPU
        seen.append((item, result))
    took = time.perf_counter() - t0
    assert seen == [(i, i * 10) for i in range(8)], seen   # in order
    assert took < 0.05 * 8 * 2 * 0.75, f"no overlap: {took:.2f}s for 8 x (0.05 decode + 0.05 GPU)"

    # Stopping early leaves nothing running.
    gen = indexing.prefetch(range(100), decode, ahead=3)
    async for item, _ in gen:
        break
    await gen.aclose()


def test_prefetch_overlaps_the_consumer() -> None:
    asyncio.run(_prefetch_overlaps_the_consumer())


def test_one_big_file_at_a_time() -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    saved = indexing.BIG_FILE
    indexing.BIG_FILE = 10
    try:
        with tempfile.TemporaryDirectory() as td:
            big, small = Path(td) / "big.tif", Path(td) / "small.jpg"
            big.write_bytes(b"x" * 100)
            small.write_bytes(b"x")
            now = peak = 0
            lock = threading.Lock()

            def read(path):
                nonlocal now, peak
                with indexing.disk(path):
                    with lock:
                        now += 1
                        peak = max(peak, now) if path == big else peak
                    time.sleep(0.05)
                    with lock:
                        now -= 1

            with ThreadPoolExecutor(6) as ex:
                list(ex.map(read, [big] * 6))
            assert peak == 1, f"{peak} big files read at once"
            t0 = time.perf_counter()
            with ThreadPoolExecutor(6) as ex:
                list(ex.map(read, [small] * 6))
            assert time.perf_counter() - t0 < 0.2, "small files were made to wait in line"
            with indexing.disk(Path(td) / "missing.jpg"):   # a file that is gone is the caller's error to report
                pass
    finally:
        indexing.BIG_FILE = saved


def test_pool_threads_run_below_normal() -> None:
    if sys.platform != "win32":
        return
    import ctypes
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentThread.restype = ctypes.c_void_p
    k.GetThreadPriority.argtypes = [ctypes.c_void_p]
    assert k.GetThreadPriority(k.GetCurrentThread()) == 0
    assert indexing.POOL.submit(lambda: k.GetThreadPriority(k.GetCurrentThread())).result() == -1


def test_fingerprints_skip_files_that_have_not_changed() -> None:
    from fernkam.api.routers.dedup import _changed

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for name in ("same.jpg", "touched.jpg", "unhashed.jpg", "never_read.jpg", "jitter.jpg"):
            (root / name).write_bytes(b"x")

        def row(name, sha="abc", hours=0.0, seconds=0.0, synced=True):
            mt = datetime.fromtimestamp((root / name).stat().st_mtime, tz=timezone.utc) if (root / name).exists() \
                else datetime.now(timezone.utc)
            return SimpleNamespace(
                id=name, album_path="/", filename=name, sha256=sha,
                file_modified_at_sync=mt + timedelta(hours=hours, seconds=seconds) if synced else None)

        rows = [row("same.jpg"),
                row("touched.jpg", hours=-1),               # modified since fernKam read it
                row("unhashed.jpg", sha=None),              # never fingerprinted
                row("never_read.jpg", synced=False),        # no recorded modified time
                row("jitter.jpg", seconds=0.5),             # filesystem rounding is not a change
                row("gone.jpg")]                            # the file is missing: hashing reports it
        names = [r.id for r in _changed(str(root), rows)]
        assert names == ["touched.jpg", "unhashed.jpg", "never_read.jpg", "gone.jpg"], names


def test_threads_endpoint_saves_and_applies() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from fernkam.api.deps import get_db
    from fernkam.api.routers.sync import rebuild

    class FakeDB:
        def __init__(self):
            self.saved = []

        async def execute(self, stmt, params=None):
            self.saved.append(params)

        async def commit(self):
            pass

    db, app = FakeDB(), FastAPI()
    app.include_router(rebuild.router)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        assert c.get("/indexing-threads").json() == {"threads": indexing.limit(), "max": indexing.CPUS}
        r = c.post("/indexing-threads", json={"threads": 3})
        assert r.json() == {"threads": 3, "max": indexing.CPUS} and indexing.limit() == 3, r.text
        assert db.saved == [{"key": "index_threads", "value": "3"}], db.saved
        assert c.post("/indexing-threads", json={"threads": 10_000}).json()["threads"] == indexing.CPUS
        assert c.post("/indexing-threads", json={"threads": 0}).status_code == 422
        assert c.post("/indexing-threads", json={}).status_code == 422
        assert indexing.limit() == indexing.CPUS   # a refused request changes nothing


if __name__ == "__main__":
    test_threads_endpoint_saves_and_applies()
    test_limit_is_kept_between_one_and_the_cpu_count()
    test_gate_follows_the_limit()
    test_run_all()
    test_prefetch_overlaps_the_consumer()
    test_one_big_file_at_a_time()
    test_pool_threads_run_below_normal()
    test_fingerprints_skip_files_that_have_not_changed()
    print("ok - indexing threads")
