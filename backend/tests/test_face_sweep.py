"""The face matching sweep (faces/_helpers.py _auto_confirm_sweep), with the real centroid rebuild:

- a saved name stays only while it passes: a face below the suggest threshold loses it, a closer person
  replaces it, and a good one stays
- confirming more faces of someone re-matches against them: a face that did not pass is suggested
- what you accept or ignore while a sweep is running is left as you set it
- many accepts in a row share one more relearn, and the grid's answer waits for it
- "Ignored" is matched like a person: a face nearer an ignored one than anyone is suggested as Ignored
  (very alike: ignored outright), several to a photo, and ignoring a face suggests its look-alikes
- a face that looks like someone you named is never ignored for you, even if an ignored copy is closer
- one very alike face of someone counts, not only their average; auto-confirmed faces alone never confirm
- every face you confirm teaches, whatever it had scored: at once its look-alikes are suggested, and the very
  alike ones confirmed (not from a bulk accept)
- Face Review lists everyone, and the number beside a name is what that person's grid holds

Runs against the configured database on session-private TEMP tables that shadow `faces`, `tags` and
`person_centroids`, inside a transaction that is always rolled back (commits only release a savepoint),
so nothing real is changed.

Run directly: python backend/tests/test_face_sweep.py
"""
import asyncio
import math
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fernkam.api.routers.faces import _helpers
from fernkam.api.routers.faces._helpers import _auto_confirm_sweep, _rebuild_person_centroids
from fernkam.api.routers.faces.suggestions import person_candidates, suggestions_people_list
from fernkam.config import get_settings
from fernkam.db.session import get_async_engine

ALICE, BOB, CAROL, ERIN = 1, 2, 3, 4


def vec(*xyz: float) -> str:
    """A 512-number embedding whose first few are these."""
    return "[" + ",".join(map(str, [*xyz, *[0] * (512 - len(xyz))])) + "]"


def like(alice: float, bob: float = 0.0) -> str:
    """A unit vector with these cosine similarities to Alice (along x) and Bob (along y)."""
    return vec(alice, bob, math.sqrt(1 - alice * alice - bob * bob))


async def queue() -> None:
    runs, gate = [], asyncio.Event()

    async def fake(person, seeds):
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

                async def add(name: str, status: str, person, v: str, photo: int = 0) -> None:
                    ids[name] = uuid.uuid4()
                    await db.execute(
                        text("INSERT INTO pg_temp.faces (id, photo_id, status, person_tag_id, embedding_v, w, h) "
                             "VALUES (:id, :photo, :status, :person, CAST(:v AS vector), 1000, 1000)"),
                        {"id": ids[name], "photo": photo or len(ids), "status": status, "person": person, "v": v})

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

                # ── "Ignored" is matched like a person ──
                spare = iter(range(10, 40))

                def stranger(s: float, alice: float = 0.0) -> str:
                    """A unit vector this alike to the ignored stranger and to Alice, unlike anything else."""
                    v = [alice, 0, 0, 0, 0, 0, 0, s] + [0.0] * 40
                    v[next(spare)] = math.sqrt(max(0.0, 1 - s * s - alice * alice))
                    return vec(*v)

                async def set_status(status: str, *names: str) -> None:
                    await db.execute(text("UPDATE pg_temp.faces SET status = :s WHERE id = ANY(:ids)"),
                                     {"s": status, "ids": [ids[n] for n in names]})

                await add("stranger", "ignored", None, stranger(1))
                await add("like", "unconfirmed", None, stranger(ok), photo=900)
                await add("like_too", "suggested", ALICE, stranger(ok, low), photo=900)   # a name that doesn't pass
                await add("same", "unconfirmed", None, stranger(0.9))
                await add("nearer_alice", "unconfirmed", None, stranger(ok, 0.72))
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["like"] == after["like_too"] == ("suggested", None), "suggested as Ignored, two in one photo"
                assert after["same"] == ("ignored", None), "very alike: ignored outright"
                assert after["nearer_alice"] == ("suggested", ALICE), "nearer a person than the ignored face: them"
                await _auto_confirm_sweep(db)
                assert await state() == after, "a second sweep changes nothing"
                await _auto_confirm_sweep(db, since_dt=datetime.now(timezone.utc))   # no face is newer than this
                assert await state() == after, "an incremental sweep leaves older suggestions alone"

                await set_status("unconfirmed", "stranger", "same")
                await _auto_confirm_sweep(db)
                assert (await state())["like"] == ("unconfirmed", None), "nothing ignored is like it now"

                await add("near_alice_too", "unconfirmed", None, stranger(ok, 0.72))
                await set_status("ignored", "stranger")
                await _helpers._suggest_like_ignored(db, [ids["stranger"]])   # what every ignore does
                after = await state()
                assert after["like"] == after["like_too"] == after["same"] == ("suggested", None)
                assert after["near_alice_too"] == ("unconfirmed", None), "nearer Alice: not offered as Ignored"

                people = await suggestions_people_list(db)
                assert people[0] == {"person_id": 0, "person_name": "Ignored", "count": 3, "suggested": 3}, people
                assert {p["person_name"] for p in people} == {"Ignored", "Alice", "Bob", "Carol"}, "everyone, with faces or not"
                assert [p["count"] for p in people[1:]] == sorted((p["count"] for p in people[1:]), reverse=True)
                assert people[-1]["count"] == 0 < people[1]["count"], people
                for p in people:
                    grid = await person_candidates(db, person_tag_id=p["person_id"], limit=2000, min_score=_helpers.POSSIBLE)
                    assert (len(grid), sum(g["status"] == "suggested" for g in grid)) == (p["count"], p["suggested"]), (p, grid)
                grid = await person_candidates(db, person_tag_id=0, limit=500, min_score=0.35)
                assert grid[0]["face_id"] == str(ids["same"]) and grid[0]["score"] == 0.9, grid
                assert {g["face_id"] for g in grid} == {str(ids[n]) for n in ("same", "like", "like_too")}
                theirs = await person_candidates(db, person_tag_id=ALICE, limit=500, min_score=0.0)
                assert not {g["face_id"] for g in grid} & {g["face_id"] for g in theirs}, "not in a person's grid too"

                # ── one very alike face counts, not only the average ──
                fresh = iter(range(48, 90))

                def mix(parts: dict) -> str:
                    """A unit vector with `parts` on their axes, what is left over on an axis nothing else uses."""
                    v = [0.0] * 90
                    for axis, value in parts.items():
                        v[axis] = value
                    v[next(fresh)] = math.sqrt(max(0.0, 1 - sum(x * x for x in parts.values())))
                    return vec(*v)

                await db.execute(text("INSERT INTO pg_temp.tags VALUES (4, 'Erin Test', true)"))
                for n, axis in (("erin_a", 40), ("erin_b", 41), ("erin_auto", 42)):
                    await add(n, "confirmed", ERIN, mix({axis: 1}))
                await db.execute(text("UPDATE pg_temp.faces SET confirmed_by = 'auto' WHERE id = :id"), {"id": ids["erin_auto"]})
                await _rebuild_person_centroids(db, person_ids={ERIN})
                await add("close", "unconfirmed", None, mix({40: 0.65}))          # under 0.4 like her average
                await add("very_close", "unconfirmed", None, mix({41: 0.8}))
                await add("like_auto_one", "unconfirmed", None, mix({42: 0.8}))
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["close"] == ("suggested", ERIN), "offered for being like one of her faces"
                assert after["very_close"] == ("confirmed", ERIN), "very like a face you named: confirmed"
                assert after["like_auto_one"] == ("suggested", ERIN), "like only an auto-confirmed face: yours to say"
                hers = await person_candidates(db, person_tag_id=ERIN, limit=500, min_score=0.4)
                assert next(g["score"] for g in hers if g["face_id"] == str(ids["close"])) == 0.65, hers

                # ── a face that scored low when you confirmed it teaches like any other ──
                await add("erin_hard", "confirmed", ERIN, mix({43: 1}))
                await db.execute(text("UPDATE pg_temp.faces SET best_match_score = 0.2, confirmed_by = 'manual' WHERE id = :id"),
                                 {"id": ids["erin_hard"]})
                await add("like_hard", "unconfirmed", None, mix({43: 0.65}))
                await _auto_confirm_sweep(db)
                assert (await state())["like_hard"] == ("suggested", ERIN), "offered for being like a hard one"

                # ── and at once, without a sweep ──
                await add("erin_new", "confirmed", ERIN, mix({44: 1}), photo=950)
                await add("same_photo", "unconfirmed", None, mix({44: 0.7}), photo=950)
                await add("like_new", "unconfirmed", None, mix({44: 0.65}))
                await add("same_new", "unconfirmed", None, mix({44: 0.9}))
                await add("not_new", "unconfirmed", None, mix({44: 0.55}))
                await add("bobs_farther", "suggested", BOB, mix({44: 0.65}))
                await add("bobs_nearer", "suggested", BOB, mix({44: 0.65}))
                await db.execute(text("UPDATE pg_temp.faces SET best_match_score = CASE id WHEN :a THEN 0.6 ELSE 0.7 END WHERE id IN (:a, :b)"),
                                 {"a": ids["bobs_farther"], "b": ids["bobs_nearer"]})
                await _helpers._learn_from(db, ERIN, {ids["erin_new"]: False})   # accepted in bulk
                after = await state()
                assert after["like_new"] == after["same_new"] == ("suggested", ERIN), "look-alikes offered, none confirmed for you"
                assert after["not_new"] == after["same_photo"] == ("unconfirmed", None), "not alike enough; she is in that photo already"
                assert after["bobs_farther"] == ("suggested", ERIN) and after["bobs_nearer"] == ("suggested", BOB), "the nearer name stays"
                await _helpers._learn_from(db, ERIN, {ids["erin_new"]: True})    # accepted by itself
                after = await state()
                assert after["same_new"] == ("confirmed", ERIN) and after["like_new"] == ("suggested", ERIN), after

                # ── one ignored photo of someone does not swallow the next ──
                await add("alice_ignored", "ignored", None, mix({0: 0.6, 45: 0.8}))
                await add("next_alice", "unconfirmed", None, mix({0: 0.75, 45: 0.6}))   # 0.93 like the ignored one
                await add("maybe", "unconfirmed", None, mix({0: 0.55, 7: 0.8}))         # 0.8 like the stranger
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["next_alice"] == ("confirmed", ALICE), "looks like Alice: hers, not Ignored"
                assert after["maybe"] == ("suggested", None), "a little like Alice: shown as Ignored, not dropped unseen"
                await add("next_alice_2", "unconfirmed", None, mix({0: 0.75, 45: 0.6}))
                await _helpers._suggest_like_ignored(db, [ids["alice_ignored"]])
                assert (await state())["next_alice_2"] == ("unconfirmed", None), "nor offered as Ignored"
        finally:
            await outer.rollback()
    print("ok - the sweep keeps names that pass, learns from new confirms, counts single look-alike faces, never ignores "
          "a face that looks like someone named, leaves your clicks alone; accepts share a relearn")


if __name__ == "__main__":
    asyncio.run(main())
