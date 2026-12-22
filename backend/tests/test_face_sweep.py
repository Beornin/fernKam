"""The face matching sweep (faces/_helpers.py _auto_confirm_sweep), with the real centroid rebuild:

- a saved name stays only while it passes: a face below the suggest threshold loses it, a closer person
  replaces it, and a good one stays
- confirming more faces of someone re-matches against them: a face that did not pass is suggested
- what you accept or ignore while a sweep is running is left as you set it
- many accepts in a row share one more relearn, and the grid's answer waits for it

Runs against the configured database on session-private TEMP tables that shadow `faces`, `tags` and
`person_centroids`, inside a transaction that is always rolled back (commits only release a savepoint),
so nothing real is changed.

Run directly: python backend/tests/test_face_sweep.py
"""
import asyncio
import math
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fernkam.api.routers.faces import _helpers
from fernkam.api.routers.faces._helpers import _auto_confirm_sweep, _rebuild_person_centroids
from fernkam.config import get_settings
from fernkam.db.session import get_async_engine

ALICE, BOB, CAROL = 1, 2, 3


def vec(*xyz: float) -> str:
    """A 512-number embedding whose first few are these."""
    return "[" + ",".join(map(str, [*xyz, *[0] * (512 - len(xyz))])) + "]"


def like(alice: float, bob: float = 0.0) -> str:
    """A unit vector with these cosine similarities to Alice (along x) and Bob (along y)."""
    return vec(alice, bob, math.sqrt(1 - alice * alice - bob * bob))


async def queue() -> None:
    runs, gate = [], asyncio.Event()

    async def fake(person, seeds, *, propagate=True):
        await gate.wait()
        runs.append(sorted(seeds))

    real, _helpers._relearn_person_bg = _helpers._relearn_person_bg, fake
    try:
        _helpers.relearn_soon(ALICE, ["a"])
        await asyncio.sleep(0)   # the first run has started
        for face in "bcde":
            _helpers.relearn_soon(ALICE, [face])
        gate.set()
        await _helpers.relearned(ALICE)
    finally:
        _helpers._relearn_person_bg = real
    assert runs == [["a"], ["b", "c", "d", "e"]], runs


async def main() -> None:
    await queue()
    suggest = get_settings().suggest_thresh
    ok, low = suggest + 0.03, suggest - 0.2   # ok passes but is well short of auto-confirm (0.70 or more)
    ids: dict = {}

    async with get_async_engine().connect() as conn:
        outer = await conn.begin()
        try:
            async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint") as db:
                await db.execute(text("CREATE TEMP TABLE tags (id int PRIMARY KEY, name text, is_person bool)"))
                await db.execute(text(
                    "CREATE TEMP TABLE faces (id uuid PRIMARY KEY, photo_id int, status text, person_tag_id int, "
                    "embedding_v vector(512), det_score float, w int, h int, blur_score float, "
                    "best_match_score numeric(5,4), created_at timestamptz, confirmed_by text)"))
                await db.execute(text(
                    "CREATE TEMP TABLE person_centroids (person_tag_id int, label int, embedding_v vector(512), "
                    "face_count int, built_at timestamptz, UNIQUE (person_tag_id, label))"))
                await db.execute(text("INSERT INTO pg_temp.tags VALUES (1, 'Alice', true), (2, 'Bob', true), (3, 'Carol', true)"))

                async def add(name: str, status: str, person, v: str) -> None:
                    ids[name] = uuid.uuid4()
                    await db.execute(
                        text("INSERT INTO pg_temp.faces (id, photo_id, status, person_tag_id, embedding_v, w, h) "
                             "VALUES (:id, :photo, :status, :person, CAST(:v AS vector), 1000, 1000)"),
                        {"id": ids[name], "photo": len(ids), "status": status, "person": person, "v": v})

                async def state() -> dict:
                    rows = (await db.execute(text("SELECT id, status, person_tag_id FROM pg_temp.faces"))).all()
                    by_id = {i: (s, p) for i, s, p in rows}
                    return {n: by_id[i] for n, i in ids.items()}

                # ── saved names ──
                await add("alice", "confirmed", ALICE, vec(1))
                await add("bob", "confirmed", BOB, vec(0, 1))
                await add("good", "suggested", ALICE, like(ok))
                await add("weak", "suggested", ALICE, like(low))
                await add("other", "suggested", BOB, like(ok, 0.1))      # Alice is closer
                await add("weak_other", "suggested", BOB, like(low))
                await add("unnamed", "unconfirmed", None, like(low))
                await _rebuild_person_centroids(db)
                result = await _auto_confirm_sweep(db)
                after = await state()
                assert after["good"] == ("suggested", ALICE), "a name that passes stays"
                assert after["weak"] == ("unconfirmed", None), "one that fell below the threshold comes off"
                assert after["other"] == ("suggested", ALICE), "a closer person replaces the saved name"
                assert after["weak_other"] == ("unconfirmed", None), "no one passes: no name"
                assert after["unnamed"] == ("unconfirmed", None)
                assert result["cleared"] == 2 and result["confirmed"] == 0, result
                assert (await _auto_confirm_sweep(db))["cleared"] == 0 and await state() == after, "a second sweep is a no-op"

                # ── confirm one more of Alice: a face that did not pass before does now ──
                await add("new_look", "unconfirmed", None, vec(0.35, 0, 0.45, 0.8216))
                await _auto_confirm_sweep(db)
                assert (await state())["new_look"] == ("unconfirmed", None), "0.35 alike: not suggested yet"
                await add("alice2", "confirmed", ALICE, vec(0, 0, 1))
                await _rebuild_person_centroids(db, person_ids={ALICE})   # what every accept does
                await _auto_confirm_sweep(db)
                assert (await state())["new_look"] == ("suggested", ALICE), "suggested once Alice has a face like it"

                # ── accept and ignore while a sweep is between reading the faces and writing them ──
                for lean in (0.0, 0.1, 0.2, 0.3):   # four faces: two averages, so the two votes to auto-confirm
                    await add(f"carol {lean}", "confirmed", CAROL, vec(0, 0, 0, 0, 1, lean))
                await _rebuild_person_centroids(db, person_ids={CAROL})
                await add("accepted", "suggested", CAROL, vec(0, 0, 0, 0, 0.6, 0, 0.8))   # it means to suggest
                await add("ignored", "unconfirmed", None, vec(0, 0, 0, 0, 1, 0.15))       # it means to auto-confirm
                real, clicked = db.execute, []

                async def execute(stmt, *args, **kwargs):
                    result = await real(stmt, *args, **kwargs)
                    if "CROSS JOIN LATERAL" in str(stmt) and "FROM person_centroids" in str(stmt):
                        clicked.append(True)   # the sweep has its list of faces: now you click
                        await real(text("UPDATE pg_temp.faces SET status = 'confirmed', person_tag_id = 3, "
                                        "confirmed_by = 'manual' WHERE id = :id"), {"id": ids["accepted"]})
                        await real(text("UPDATE pg_temp.faces SET status = 'ignored' WHERE id = :id"),
                                   {"id": ids["ignored"]})
                    return result

                db.execute = execute
                result = await _auto_confirm_sweep(db)
                db.execute = real
                after = await state()
                assert clicked and result["confirmed"] == 1, ("clicked mid-sweep", clicked, result)
                assert after["accepted"] == ("confirmed", CAROL), f"an accept is not undone: {after['accepted']}"
                assert after["ignored"] == ("ignored", None), f"an ignore is not undone: {after['ignored']}"
        finally:
            await outer.rollback()
    print("ok - the sweep keeps names that pass, learns from new confirms, and leaves your clicks alone; accepts share a relearn")


if __name__ == "__main__":
    asyncio.run(main())
