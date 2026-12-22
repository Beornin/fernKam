"""scan_faces works through the photos a few at a time (Maintenance › Indexing threads), counts what it
finds, reports progress, stops when cancelled, and picks only photos not scanned yet unless asked to
scan again. The face model and the database are stand-ins.

Run directly: python backend/tests/test_scan_faces.py
"""
import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fernkam import indexing  # noqa: E402
from fernkam.api.routers import photos  # noqa: E402
from fernkam.api.routers import faces  # noqa: E402
from fernkam.api.routers.sync import library  # noqa: E402
from fernkam.db import session  # noqa: E402
from fernkam.task_manager import task_manager  # noqa: E402


class FakeDB:
    def __init__(self, n):
        self.ids, self.sql = list(range(1, n + 1)), []

    async def execute(self, q):
        self.sql.append(str(q))
        return SimpleNamespace(fetchall=lambda: [(i,) for i in self.ids])


async def run(n=24, redo=False, cancel_after=None, limit=3):
    indexing.gate = indexing._Gate()
    library.indexing.gate = indexing.gate
    indexing.set_limit(limit)
    log = SimpleNamespace(seen=[], now=0, peak=0, msgs=[], swept=0, state=None)
    finished = asyncio.Event()

    async def detect(pid, db):
        log.now += 1
        log.peak = max(log.peak, log.now)
        await asyncio.sleep(0.05)
        log.now -= 1
        log.seen.append(pid)
        return [object()] * (1 if pid % 2 else 0), None   # odd photos have one face

    async def sweep(db):
        log.swept += 1
        return {"confirmed": 1}

    @asynccontextmanager
    async def factory():
        yield object()

    async def create_task(*a, **k): return "t1"

    async def get_task(tid):
        stop = cancel_after is not None and len(log.seen) >= cancel_after
        return SimpleNamespace(status="cancelled" if stop else "running")

    async def update_task(tid, status=None, message=None, progress=None):
        log.msgs.append(message)
        if status:
            log.state = status
            finished.set()

    saved = (photos._detect_and_suggest, faces._auto_confirm_sweep, session.async_session_factory,
             task_manager.create_task, task_manager.get_task, task_manager.update_task)
    photos._detect_and_suggest, faces._auto_confirm_sweep, session.async_session_factory = detect, sweep, factory
    task_manager.create_task, task_manager.get_task, task_manager.update_task = create_task, get_task, update_task
    try:
        db = FakeDB(n)
        r = await library.scan_faces(db, library.ScanFacesRequest(redo=redo))
        try:
            await asyncio.wait_for(finished.wait(), 1.0 if cancel_after is None else 3.0)
        except asyncio.TimeoutError:
            pass   # a cancelled job ends without a final status
        await asyncio.sleep(0.2)
        return r, db, log
    finally:
        (photos._detect_and_suggest, faces._auto_confirm_sweep, session.async_session_factory,
         task_manager.create_task, task_manager.get_task, task_manager.update_task) = saved


async def main() -> None:
    r, db, log = await run()
    assert r["queued"] == 24 and sorted(log.seen) == list(range(1, 25)), (r, log.seen)
    assert log.peak == 3, f"{log.peak} photos at once with the limit at 3"
    assert log.state == "completed" and "12 faces in 24 photos" in log.msgs[-1], log.msgs[-1]
    assert log.swept == 1 and "faces_scanned_at IS NULL" in db.sql[0], (log.swept, db.sql[0])

    r, db, log = await run(n=6, redo=True, limit=12)
    assert "faces_scanned_at IS NULL" not in db.sql[0], "redo still limited to photos never scanned"
    assert log.peak == 6

    r, db, log = await run(n=300, cancel_after=6)   # 300 x 0.05 s / 3 at a time: 5 s, the check is at 1 s
    assert log.state is None and log.swept == 0, "a cancelled scan went on to the sweep"
    assert 6 <= len(log.seen) < 300, len(log.seen)   # the ones begun finished; no more were begun

    print("ok - face scan (a few at a time, progress, cancel, new photos unless redo)")


if __name__ == "__main__":
    asyncio.run(main())
