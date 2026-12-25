"""Matching faces to people (face_match.py) and what Face Review does with it:

- with few named faces, likeness alone decides: a face is suggested, named outright when the app is sure enough, or
  left alone, and a saved name that no longer holds comes off
- confirming more faces of someone counts at once: a face that was no one is suggested, and one that this makes
  sure is confirmed, but only after a one-by-one confirm
- the app's own guesses never carry a name further: only a face like one you named is named outright
- one person, one face per photo (twins may repeat), nobody before they were born, and nobody you said it isn't;
  nor are the faces more like that one than like any of theirs
- a photo tagged with someone who has no face in it yet makes a face that is a little like them likelier
- "Ignored" is matched like a person, several to a photo; a face like someone you named is theirs, not Ignored
- what you click while a sweep is running stays as you set it
- the list beside the grid counts what the grid holds, for everyone; folders and "everyone" hold the same faces
- the ones who keep turning up are grouped, most days first
- with enough named faces the weighing is learned: it finds people that likeness alone misses, and turns strangers away

Runs against the configured database on session-private TEMP tables that shadow the real ones, inside a transaction
that is always rolled back (commits only release a savepoint), so nothing real is read or changed.

Run directly: python backend/tests/test_face_sweep.py
"""
import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fernkam import face_match
from fernkam.api.routers.faces import _helpers, clusters, crud, suggestions
from fernkam.api.routers.faces._helpers import _auto_confirm_sweep, face_scores, save_matches
from fernkam.api.schemas import FaceUpdate
from fernkam.db.session import get_async_engine

ALICE, BOB, TWINS, KID, ERIN = 1, 2, 3, 4, 5
START = datetime(2020, 1, 1, 12, tzinfo=timezone.utc)
rng = np.random.default_rng(1)


def vec(v) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


def someone() -> np.ndarray:
    v = rng.normal(size=512)
    return v / np.linalg.norm(v)


def like(who: np.ndarray, how: float, other: np.ndarray | None = None) -> np.ndarray:
    """A face this alike to `who`, the rest pointing at `other` or nowhere in particular."""
    rest = someone() if other is None else other
    rest = rest - rest @ who * who
    return how * who + np.sqrt(1 - how * how) * rest / np.linalg.norm(rest)


async def main() -> None:
    ids: dict = {}
    face_match._matcher = face_match.Matcher()
    async with get_async_engine().connect() as conn:
        outer = await conn.begin()
        real = _helpers._resolve_person_min_dates, _helpers.relearn_soon, crud.auto_write.queue
        waiting: list = []

        async def born(db):
            return {KID: date(2021, 1, 1)}

        _helpers._resolve_person_min_dates, crud.auto_write.queue = born, lambda ids: None
        crud.relearn_soon = suggestions.relearn_soon = lambda person=None: waiting.append(person)
        try:
            async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                for table in (
                    "tags (LIKE tags INCLUDING DEFAULTS)",
                    "photos (id bigint PRIMARY KEY, album_path text, taken_at timestamptz, file_sync_dirty bool DEFAULT false)",
                    "photo_tags (photo_id bigint, tag_id int)",
                    "app_settings (key text PRIMARY KEY, value text)",
                    "face_clusters (face_id uuid PRIMARY KEY, cluster_id int)",
                    "faces (LIKE faces INCLUDING DEFAULTS)"):
                    await db.execute(text(f"CREATE TEMP TABLE {table}"))
                await db.execute(text("INSERT INTO pg_temp.tags (id, name, path, is_person) VALUES (1, 'Alice', 'P.Alice', true), (2, 'Bob', 'P.Bob', true), "
                                      "(3, 'Mia and Max - TWINS', 'P.Twins', true), (4, 'Kid', 'P.Kid', true), (5, 'Erin', 'P.Erin', true)"))

                async def add(name: str, status: str, person, v, *, photo: int = 0, day: int = 0, album: str = "A", by: str = "manual") -> None:
                    ids[name] = uuid.uuid4()
                    photo = photo or 1000 + len(ids)
                    await db.execute(text("INSERT INTO pg_temp.photos (id, album_path, taken_at) VALUES (:p, :a, :t) ON CONFLICT DO NOTHING"),
                                     {"p": photo, "a": album, "t": START + timedelta(days=day or 2 * len(ids))})
                    await db.execute(
                        text("INSERT INTO pg_temp.faces (id, photo_id, status, person_tag_id, embedding_v, w, h, det_score, blur_score, confirmed_by) "
                             "VALUES (:id, :photo, :status, :person, CAST(:v AS vector), 200, 200, 0.9, 200, :by)"),
                        {"id": ids[name], "photo": photo, "status": status, "person": person, "v": vec(v), "by": by if status == "confirmed" else None})

                async def state() -> dict:
                    rows = (await db.execute(text("SELECT id, status, person_tag_id FROM pg_temp.faces"))).all()
                    by_id = {i: (s, p) for i, s, p in rows}
                    return {n: by_id[i] for n, i in ids.items()}

                async def put(name: str, status: str, person=None) -> None:
                    await db.execute(text("UPDATE pg_temp.faces SET status = CAST(:s AS text), person_tag_id = :p, confirmed_by = CASE WHEN CAST(:s AS text) = 'confirmed' THEN 'manual' END "
                                          "WHERE id = :id"), {"s": status, "p": person, "id": ids[name]})

                alice, bob, mia, kid, erin, stranger = (someone() for _ in range(6))

                # ── likeness alone: suggested, named, left alone; a name that no longer holds comes off ──
                await add("alice", "confirmed", ALICE, alice)
                await add("bob", "confirmed", BOB, bob)
                await add("sure", "unconfirmed", None, like(alice, .75))
                await add("maybe", "unconfirmed", None, like(alice, .52))
                await add("hardly", "suggested", ALICE, like(alice, .2))
                await add("not_bob", "suggested", BOB, like(alice, .55))
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["sure"] == ("confirmed", ALICE) and after["maybe"] == ("suggested", ALICE), after
                assert after["hardly"] == ("unconfirmed", None), "a saved name that does not hold comes off"
                assert after["not_bob"] == ("suggested", ALICE), "the likelier person replaces the saved name"
                saved = (await db.execute(text("SELECT best_match_score, confirmed_by, auto_confirmed_at IS NOT NULL FROM pg_temp.faces WHERE id = :i"), {"i": ids["sure"]})).one()
                assert saved[0] > .95 and saved[1:] == ("auto", True), saved
                assert not (await _auto_confirm_sweep(db))["confirmed"] and await state() == after, "a second sweep changes nothing"

                # ── the app's own guess does not carry the name further ──
                await add("like_the_guess", "unconfirmed", None, like((await prints(db, ids["sure"])), .9, someone()))
                await db.execute(text("UPDATE pg_temp.faces SET embedding_v = CAST(:v AS vector) WHERE id = :i"),
                                 {"v": vec(like(await prints(db, ids["sure"]), .8, -alice)), "i": ids["like_the_guess"]})
                await _auto_confirm_sweep(db)
                assert (await state())["like_the_guess"][0] != "confirmed", "like only a face the app named: yours to say"

                # ── confirming counts at once ──
                other_look = like(alice, .3)
                await add("new_look", "unconfirmed", None, like(other_look, .75))
                await _auto_confirm_sweep(db)
                assert (await state())["new_look"] == ("unconfirmed", None)
                await add("alice_2", "confirmed", ALICE, other_look, photo=9)
                works, face_match.Matcher._evidence = face_match.Matcher._evidence, None
                try:
                    await face_scores(db)
                except TypeError:   # a run that fails half way (out of memory, say) is not built on
                    face_match.Matcher._evidence = works
                level, _helpers.auto_level = _helpers.auto_level, lambda s: .6   # so that new_look is sure enough
                await save_matches(db, await face_scores(db), confirm=set())     # after a bulk accept
                assert (await state())["new_look"] == ("suggested", ALICE), "suggested once she has a face like it"
                await save_matches(db, await face_scores(db), confirm={BOB})
                assert (await state())["new_look"] == ("suggested", ALICE)
                await save_matches(db, await face_scores(db), confirm={ALICE})   # after a one-by-one accept
                _helpers.auto_level = level
                assert (await state())["new_look"] == ("confirmed", ALICE)

                # ── one face per photo, twins may repeat, no one before their birth, no one you ruled out ──
                await add("a1", "unconfirmed", None, like(alice, .8), photo=10)
                await add("a2", "unconfirmed", None, like(alice, .75), photo=10)
                await add("beside_alice_2", "unconfirmed", None, like(alice, .8), photo=9)
                await add("mia", "confirmed", TWINS, mia)
                await add("t1", "unconfirmed", None, like(mia, .8), photo=11)
                await add("t2", "unconfirmed", None, like(mia, .8), photo=11)
                await add("kid", "confirmed", KID, kid, day=500)
                await add("before", "unconfirmed", None, like(kid, .8), day=100)
                await add("later", "unconfirmed", None, like(kid, .8), day=600)
                await add("undated", "unconfirmed", None, like(kid, .8), photo=12)
                await db.execute(text("UPDATE pg_temp.photos SET taken_at = NULL WHERE id = 12"))
                await add("said_no", "suggested", BOB, like(bob, .8))
                await suggestions.not_them(db, face_ids=[ids["said_no"]], person_tag_id=BOB, undo=False)
                assert waiting == [None] and (await state())["said_no"] == ("unconfirmed", None)
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["a1"] == ("confirmed", ALICE) and after["a2"] == ("unconfirmed", None), (after["a1"], after["a2"])
                assert after["beside_alice_2"] == ("unconfirmed", None), "she is confirmed on another face there"
                assert after["t1"] == after["t2"] == ("confirmed", TWINS)
                assert after["before"] == ("unconfirmed", None) and after["later"] == after["undated"] == ("confirmed", KID)
                assert after["said_no"] == ("unconfirmed", None), "never offered again once you said it isn't them"
                await suggestions.not_them(db, face_ids=[ids["said_no"]], person_tag_id=BOB, undo=True)
                await _auto_confirm_sweep(db)
                assert (await state())["said_no"] == ("confirmed", BOB), "undone"
                double = like(bob, .6)   # a stranger who looks like Bob
                extra = [f"double {i}" for i in range(3)] + ["bob_too"]
                for name in extra:
                    await add(name, "unconfirmed", None, like(bob, .6) if name == "bob_too" else like(double, .95))
                for undo, theirs in ((None, extra), (False, ["bob_too"]), (True, extra)):   # not yet said, said of one face, taken back
                    if undo is not None:
                        await suggestions.not_them(db, face_ids=[ids["double 0"]], person_tag_id=BOB, undo=undo)
                    await _auto_confirm_sweep(db)
                    after = await state()
                    assert [n for n in extra if after[n] == ("suggested", BOB)] == theirs, (undo, {n: after[n] for n in extra})
                await db.execute(text("DELETE FROM pg_temp.faces WHERE id = ANY(:i)"), {"i": [ids.pop(n) for n in extra]})
                await suggestions.not_them(db, face_ids=[ids["said_no"]], person_tag_id=BOB, undo=False)
                assert (await state())["said_no"] == ("unconfirmed", None), "takes a name off too"
                assert (await db.execute(text("SELECT file_sync_dirty FROM pg_temp.photos p JOIN pg_temp.faces f ON f.photo_id = p.id WHERE f.id = :i"), {"i": ids["said_no"]})).scalar()
                await crud.batch_assign_faces(db, face_ids=[str(ids["said_no"])], person_tag_id=BOB, status="confirmed", by_app=False)
                assert (await state())["said_no"] == ("confirmed", BOB) and waiting[-1] == BOB, "your word now counts"
                assert (await db.execute(text("SELECT not_person_ids FROM pg_temp.faces WHERE id = :i"), {"i": ids["said_no"]})).scalar() == []

                # taking a name off anywhere in the app says the same; and only a photo whose file holds a name is written again
                async def unsaved() -> set:
                    names = {i: n for n, i in ids.items()}
                    rows = (await db.execute(text("UPDATE pg_temp.photos p SET file_sync_dirty = false FROM pg_temp.faces f WHERE f.photo_id = p.id AND p.file_sync_dirty RETURNING f.id"))).scalars().all()
                    return {names[i] for i in rows}
                await unsaved()
                await add("taken_off", "confirmed", BOB, like(bob, .8), by="auto")
                await add("nobody", "unconfirmed", None, someone())
                await crud.update_face(ids["taken_off"], FaceUpdate(person_tag_id=None, status="unconfirmed"), db)
                await crud.batch_assign_faces(db, face_ids=[str(ids["nobody"])], person_tag_id=None, status="ignored", by_app=False)
                assert await unsaved() == {"taken_off"}, "an unnamed face is not in the file"
                await _auto_confirm_sweep(db)
                assert (await state())["taken_off"] == ("unconfirmed", None), "or the app would name it Bob again"
                await crud.batch_assign_faces(db, face_ids=[str(ids["taken_off"])], person_tag_id=BOB, status="confirmed", by_app=True)
                assert (await db.execute(text("SELECT confirmed_by FROM pg_temp.faces WHERE id = :i"), {"i": ids["taken_off"]})).scalar() == "auto", "undone: the app's name again"
                assert await unsaved() == {"taken_off"}
                await crud.batch_assign_faces(db, face_ids=[str(ids["taken_off"])], person_tag_id=None, status="unconfirmed", by_app=False)
                await _auto_confirm_sweep(db)
                assert (await state())["taken_off"] == ("confirmed", BOB), "an undone click says nothing about who it is"

                # ── a photo tagged with someone who has no face in it yet ──
                await add("in_tagged", "unconfirmed", None, like(alice, .42), photo=40)
                await add("not_tagged", "unconfirmed", None, like(alice, .42), photo=41)
                await add("in_tagged_too", "unconfirmed", None, someone(), photo=42)
                await db.execute(text("INSERT INTO pg_temp.photo_tags VALUES (40, 1), (42, 1)"))
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["in_tagged"] == ("suggested", ALICE) and after["not_tagged"] == ("unconfirmed", None), "the photo says she is in it"
                assert after["in_tagged_too"] == ("unconfirmed", None), "a face nothing like her stays no one"

                # ── "Ignored" ──
                await add("spurned", "ignored", None, stranger)
                await add("like_spurned", "unconfirmed", None, like(stranger, .6), photo=20)
                await add("like_spurned_2", "suggested", ALICE, like(stranger, .6), photo=20)
                await add("same_as_spurned", "unconfirmed", None, like(stranger, .9))
                both = like(stranger, .55, alice)   # 0.83 like Alice
                await add("alice_too", "unconfirmed", None, both)
                await _auto_confirm_sweep(db)
                after = await state()
                assert after["like_spurned"] == after["like_spurned_2"] == ("suggested", None), "suggested as Ignored, two in one photo"
                assert after["same_as_spurned"] == ("suggested", None), "however alike: ignoring is yours to do (and to undo)"
                assert after["alice_too"] == ("confirmed", ALICE), "nearer someone you named: hers"
                await put("spurned", "unconfirmed")
                await _auto_confirm_sweep(db)
                assert (await state())["like_spurned"] == ("unconfirmed", None), "nothing ignored is like it now"
                await put("spurned", "ignored")

                # ── you click while a sweep is between reading and writing ──
                await add("accepted", "unconfirmed", None, like(alice, .55))
                await add("dropped", "unconfirmed", None, like(alice, .9))
                await add("in_her_photo", "unconfirmed", None, like(alice, .9), photo=30)
                await add("yours", "unconfirmed", None, someone(), photo=30)
                s = await face_scores(db)
                await put("accepted", "confirmed", BOB); await put("dropped", "ignored"); await put("yours", "confirmed", ALICE)
                await save_matches(db, s)
                after = await state()
                assert after["accepted"] == ("confirmed", BOB) and after["dropped"] == ("ignored", None), "your clicks stand"
                assert after["in_her_photo"][0] != "confirmed", "she is on another face of that photo by now"

                # ── who keeps turning up is grouped, most days first ──
                regular, visitor = someone(), someone()
                for i in range(4):
                    await add(f"regular {i}", "unconfirmed", None, like(regular, .8), day=700 + i, album="B")
                for i in range(5):
                    await add(f"visitor {i}", "unconfirmed", None, like(visitor, .8), day=800, album="B")
                scanned = someone()
                for i in range(6):
                    await add(f"scanned {i}", "unconfirmed", None, like(scanned, .8), album="B")
                    await db.execute(text("UPDATE pg_temp.photos SET taken_at = NULL WHERE id = (SELECT photo_id FROM pg_temp.faces WHERE id = :i)"), {"i": ids[f"scanned {i}"]})
                await _auto_confirm_sweep(db)
                page = await clusters.list_clusters(db, offset=0, limit=20)
                assert [(c["days"], c["size"]) for c in page["clusters"]] == [(4, 4), (1, 6), (1, 5)] and page["total"] == 3, "undated photos are one day"
                assert all(c["suggested_person"] is None for c in page["clusters"])

                # ── the list counts what the grids hold ──
                await add("unsure", "unconfirmed", None, like(alice, .4), album="B")
                people = await suggestions.suggestions_people_list(db)
                assert {p["person_name"] for p in people} == {"Ignored", "Alice", "Bob", "Mia and Max - TWINS", "Kid", "Erin"}, "everyone, with faces or not"
                assert people[0]["person_id"] == 0 and people[-1]["count"] == 0
                for p in people:
                    grid = await suggestions.faces_to_review(db, person_tag_id=p["person_id"], album=None, auto=False, limit=2000)
                    assert len(grid["tiles"]) == sum(grid["totals"].values()) == p["count"], (p, grid["totals"])
                hers = await suggestions.faces_to_review(db, person_tag_id=ALICE, album=None, auto=False, limit=2000)
                assert [f["block"] for f in hers["tiles"]] == sorted((f["block"] for f in hers["tiles"]), reverse=True), "the suggested first"
                assert next(f for f in hers["tiles"] if f["id"] == str(ids["unsure"]))["block"] == "Less likely"
                assert str(ids["beside_alice_2"]) not in {f["id"] for f in hers["tiles"]}, "she is confirmed on another face there"
                spurned = await suggestions.faces_to_review(db, person_tag_id=0, album=None, auto=False, limit=2000)
                shown = {f["id"] for f in spurned["tiles"]}
                assert str(ids["like_spurned"]) in shown and str(ids["hardly"]) in shown and str(ids["regular 0"]) not in shown

                folders = await suggestions.folders_to_review(db)
                for f in folders:
                    grid = await suggestions.faces_to_review(db, person_tag_id=None, album=f["album"], auto=False, limit=2000)
                    assert len(grid["tiles"]) == f["count"], f
                assert grid["tiles"][-1]["who"] == 0, "the ones like no one go last"
                everyone = await suggestions.faces_to_review(db, person_tag_id=None, album=None, auto=False, limit=2000)
                assert len(everyone["tiles"]) == sum(p["suggested"] for p in people if p["person_id"]) == sum(f["suggested"] for f in folders)
                auto = await suggestions.faces_to_review(db, person_tag_id=None, album=None, auto=True, limit=2000)
                assert {f["id"] for f in auto["tiles"]} >= {str(ids["sure"]), str(ids["a1"])} and str(ids["alice"]) not in {f["id"] for f in auto["tiles"]}

                # ── learned from enough named faces: a crowd of 60 whose likeness to themselves is poor ──
                face_match._matcher = face_match.Matcher()
                await db.execute(text("DELETE FROM pg_temp.faces")); await db.execute(text("DELETE FROM pg_temp.photos"))
                crowd = [someone() for _ in range(90)]
                rows = []
                for n in range(6300):
                    p = n % 90
                    how = rng.uniform(.45, .8)
                    status = "ignored" if p >= 80 else "confirmed" if n % 7 else "unconfirmed"   # 10 are people you ignored...
                    rows.append({"id": uuid.uuid4(), "photo": n, "status": status if p < 60 or p >= 80 else "unconfirmed",   # ...20 you never named
                                 "person": 100 + p if status == "confirmed" and p < 60 else None, "v": vec(like(crowd[p], how)), "who": p})
                await db.execute(text("INSERT INTO pg_temp.tags (id, name, path, is_person) SELECT 100 + n, 'P' || n, text2ltree('P.x' || n), true FROM generate_series(0, 89) n"))
                await db.execute(text("INSERT INTO pg_temp.photos (id, album_path, taken_at) SELECT n, 'C' || n % 50, CAST('2020-01-01' AS timestamptz) + n * interval '6 hours' FROM generate_series(0, 6299) n"))
                await db.execute(text("INSERT INTO pg_temp.faces (id, photo_id, status, person_tag_id, embedding_v, w, h, det_score, blur_score, confirmed_by) "
                                      "VALUES (:id, :photo, CAST(:status AS text), :person, CAST(:v AS vector), 200, 200, 0.9, 200, CASE WHEN CAST(:status AS text) = 'confirmed' THEN 'manual' END)"), rows)
                s = await face_scores(db)
                assert face_match._matcher.model is not None
                truth = {r["id"]: r["who"] for r in rows}
                known = np.array([truth[i] < 60 for i in s.ids]); right = np.array([100 + truth[i] for i in s.ids]) == s.people[s.best]
                plain, face_match._matcher.model = face_match._matcher.model, None
                m = face_match._matcher
                alone = m._ask(m.open, m.evidence, m._ruled_out(m.open), s.ignored).max(1)
                m.model = plain
                found, before = np.mean((s.chance >= .95)[known]), np.mean((alone >= .95)[known])
                assert found > .9 > before, f"learned finds {found:.0%} of them, likeness alone {before:.0%}"
                assert np.mean(right[known & (s.chance >= .5)]) > .995 and np.mean(s.chance[~known] >= .5) < .01, "and strangers stay strangers"
        finally:
            _helpers._resolve_person_min_dates, crud.relearn_soon, crud.auto_write.queue = real
            suggestions.relearn_soon = real[1]
            face_match._matcher = face_match.Matcher()
            await outer.rollback()
    print("ok - faces are suggested, named when sure, or left alone; confirms count at once; one face per photo; your clicks and "
          "your 'not them' stand; Ignored works like a person; the list counts what the grids hold; unknown people are grouped")


async def prints(db, face) -> np.ndarray:
    v = (await db.execute(text("SELECT vector_send(embedding_v) FROM pg_temp.faces WHERE id = :i"), {"i": face})).scalar()
    return face_match.unit([v])[0].astype(float)


async def queue() -> None:
    """Saves that arrive while a match is running share the next one."""
    from contextlib import asynccontextmanager
    from fernkam.db import session
    runs, gate = [], asyncio.Event()

    async def scores(db, learn=False):
        await gate.wait()

    async def save(db, s, confirm=None):
        runs.append(confirm)

    @asynccontextmanager
    async def factory():
        yield None

    real = _helpers.face_scores, _helpers.save_matches, session.async_session_factory
    _helpers.face_scores, _helpers.save_matches, session.async_session_factory = scores, save, factory
    try:
        _helpers.relearn_soon(ALICE)
        await asyncio.sleep(0)   # the first run has started
        for person in (None, BOB, None, ERIN):
            _helpers.relearn_soon(person)
        gate.set()
        await _helpers._matching
    finally:
        _helpers.face_scores, _helpers.save_matches, session.async_session_factory = real
    assert runs == [{ALICE}, {BOB, ERIN}], runs


if __name__ == "__main__":
    async def both() -> None:
        await queue()
        await main()
    asyncio.run(both())
