"""One person, one face per photo: a person confirmed on a face stops being suggested for another face in the same
photo (a twins tag may repeat), at once, in the photos given and nowhere else.
Runs against the configured database on session-private TEMP tables that shadow `faces` and `tags`, inside a
transaction that is always rolled back, so nothing real is read or kept.

Run directly: python backend/tests/test_face_clash.py
"""
import asyncio
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text

from fernkam.api.routers.faces._helpers import drop_clashing_suggestions
from fernkam.db.session import async_session_factory

ALICE, TWINS, BOB = 1, 2, 3

# name: (photo, status, person)
FACES = {
    "a": (10, "confirmed", ALICE),
    "b": (10, "suggested", ALICE),    # suggested as Alice where she is confirmed: a clash
    "c": (10, "suggested", BOB),      # suggested as someone else: fine
    "d": (11, "suggested", ALICE),    # another photo: fine
    "e": (12, "confirmed", TWINS),
    "f": (12, "suggested", TWINS),    # a twins tag may repeat in a photo
    "g": (13, "confirmed", BOB),
    "h": (13, "suggested", BOB),      # a clash in a photo not asked about
}
F = {n: uuid.uuid4() for n in FACES}


async def main() -> None:
    async with async_session_factory() as db:
        try:
            await db.execute(text("CREATE TEMP TABLE tags (id int PRIMARY KEY, name text)"))
            await db.execute(text("CREATE TEMP TABLE faces (id uuid PRIMARY KEY, photo_id bigint, status text, person_tag_id int)"))
            await db.execute(text("INSERT INTO pg_temp.tags VALUES (1, 'Alice'), (2, 'Mia and Max - TWINS'), (3, 'Bob')"))
            await db.execute(text("INSERT INTO pg_temp.faces VALUES (:id, :photo, :status, :person)"),
                             [{"id": F[n], "photo": ph, "status": st, "person": p} for n, (ph, st, p) in FACES.items()])
            assert await drop_clashing_suggestions(db, [11, 12]) == set(), "nothing clashes there"
            assert await drop_clashing_suggestions(db, [10]) == {F["b"]}, "Alice's suggestion in her own photo goes"
            assert await drop_clashing_suggestions(db, [10]) == set(), "and it is not found again"
            got = {i: (s, p) for i, s, p in (await db.execute(text("SELECT id, status, person_tag_id FROM pg_temp.faces"))).all()}
            assert got[F["b"]] == ("unconfirmed", None)
            assert all(got[F[n]] == FACES[n][1:] for n in FACES if n != "b"), got
        finally:
            await db.rollback()
    print("ok - a confirmed person is not suggested again in the same photo (twins excepted)")


if __name__ == "__main__":
    asyncio.run(main())
