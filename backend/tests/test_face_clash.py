"""One person, one face per photo: a person confirmed on a face is not suggested for another face in the
same photo (a twins tag may repeat), and a face saved under one name is offered to that person only.
Checks drop_clashing_suggestions (faces/_helpers.py) and the Face Review grid's candidates query
(faces/suggestions.py).
Runs against the configured database on session-private TEMP tables that shadow `faces`, `tags` and
`person_centroids` (the statements' unqualified names find the temp tables first), inside a transaction that
is always rolled back, so nothing real is read or kept.

Run directly: python backend/tests/test_face_clash.py
"""
import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text

from fernkam.api.routers.faces._helpers import drop_clashing_suggestions
from fernkam.api.routers.faces.suggestions import person_candidates
from fernkam.db.session import async_session_factory

ALICE, TWINS, BOB = 1, 2, 3

# name: (photo, status, person, embedding). Alice's faces point along x, the twins' along z, Bob's along y.
FACES = {
    "a": (10, "confirmed", ALICE, "[1,0,0]"),
    "b": (10, "unconfirmed", None, "[1,0.1,0]"),    # another copy of her face in the same photo (a collage)
    "c": (10, "suggested", ALICE, "[1,0.2,0]"),     # suggested as Alice where she is confirmed: a clash
    "d": (10, "suggested", BOB, "[0,1,0.05]"),      # suggested as someone else: fine
    "e": (11, "unconfirmed", None, "[1,0.1,0]"),    # Alice-like, in a photo where she is not confirmed
    "f": (11, "suggested", ALICE, "[1,0.2,0]"),     # ... suggested as Alice there: fine
    "g": (12, "confirmed", TWINS, "[0,0,1]"),
    "h": (12, "unconfirmed", None, "[0,0.1,1]"),    # a twins tag may repeat in a photo
    "i": (12, "suggested", TWINS, "[0,0.2,1]"),
    "j": (13, "confirmed", BOB, "[0,1,0]"),         # Bob has no centroid: this face is his reference
    "k": (13, "unconfirmed", None, "[0,1,0.1]"),
    "l": (14, "unconfirmed", None, "[0,1,0.1]"),
    "m": (15, "suggested", BOB, "[0.8,0.6,0]"),     # saved as Bob, though nearer Alice: in Bob's grid only
}
F = {n: uuid.uuid4() for n in FACES}
NAME = {str(v): k for k, v in F.items()}


async def main() -> None:
    async with async_session_factory() as db:
        try:
            await db.execute(text("CREATE TEMP TABLE tags (id int PRIMARY KEY, name text)"))
            await db.execute(text("CREATE TEMP TABLE faces (id uuid PRIMARY KEY, photo_id int, status text, "
                                  "person_tag_id int, embedding_v vector(3), best_match_score numeric(5,4))"))
            await db.execute(text("CREATE TEMP TABLE person_centroids (person_tag_id int, embedding_v vector(3))"))
            await db.execute(text("INSERT INTO pg_temp.tags VALUES (1, 'Alice'), (2, 'Mia and Max - TWINS'), (3, 'Bob')"))
            await db.execute(text("INSERT INTO pg_temp.person_centroids VALUES (1, '[1,0,0]'), (2, '[0,0,1]')"))
            await db.execute(
                text("INSERT INTO pg_temp.faces (id, photo_id, status, person_tag_id, embedding_v) VALUES (:id, :photo, :status, :person, CAST(:v AS vector))"),
                [{"id": F[n], "photo": ph, "status": st, "person": pp, "v": v} for n, (ph, st, pp, v) in FACES.items()])

            async def offered(person: int) -> set:
                got = await person_candidates(db, person_tag_id=person, limit=300, min_score=0.4)
                return {NAME[r["face_id"]] for r in got}

            assert await offered(ALICE) == {"e", "f"}, "no face from a photo where Alice is confirmed, copy or suggestion"
            assert await offered(TWINS) == {"h", "i"}, "a twins tag may repeat in a photo"
            assert await offered(BOB) == {"d", "l", "m"}, "same without a centroid (the confirmed faces are the reference)"

            async def state() -> dict:
                rows = (await db.execute(text("SELECT id, status, person_tag_id FROM pg_temp.faces"))).all()
                return {NAME[str(i)]: (s, p) for i, s, p in rows}

            assert await drop_clashing_suggestions(db, [11, 12]) == set(), "nothing clashes there"
            assert (await state())["c"] == ("suggested", ALICE), "other photos are left alone"
            assert await drop_clashing_suggestions(db, [10]) == {F["c"]}, "Alice's suggestion in her own photo goes"
            assert await drop_clashing_suggestions(db) == set(), "and it is not found again"
            got = await state()
            assert got["c"] == ("unconfirmed", None)
            assert got["d"] == ("suggested", BOB) and got["f"] == ("suggested", ALICE) and got["i"] == ("suggested", TWINS)
        finally:
            await db.rollback()
    print("ok - a confirmed person is not suggested again in the same photo (twins excepted)")


if __name__ == "__main__":
    asyncio.run(main())
