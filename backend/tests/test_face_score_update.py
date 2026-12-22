"""Check the auto-confirm sweep's score write (faces/_helpers.py SCORE_UPDATE_SQL).

It must change only rows whose score differs: writing a face to the same value still makes a new row
version and an entry in every index (the HNSW ones too), and a sweep rewrites the whole table.
Runs against the configured database on a session-private TEMP table that shadows `faces`
(the statement's unqualified `faces` finds the temp table first), inside a transaction that is
always rolled back, so nothing real is read or kept.

Run directly: python backend/tests/test_face_score_update.py
"""
import asyncio
import sys
import uuid
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sqlalchemy import text

from fernkam.api.routers.faces._helpers import SCORE_UPDATE_SQL
from fernkam.db.session import async_session_factory


async def main() -> None:
    stmt = text(SCORE_UPDATE_SQL)

    async def write(db, pairs):
        return (await db.execute(stmt, {"ids": [i for i, _ in pairs], "ss": [s for _, s in pairs]})).rowcount

    async with async_session_factory() as db:
        try:
            await db.execute(text("CREATE TEMP TABLE faces (id uuid PRIMARY KEY, best_match_score numeric(5,4))"))
            ids = [uuid.uuid4() for _ in range(300)]
            kept = [(i, round(0.30 + k * 0.0021, 4)) for k, i in enumerate(ids[:200])]   # floats, as the sweep sends them
            await db.execute(text("INSERT INTO pg_temp.faces VALUES (:i, :s)"), [{"i": i, "s": s} for i, s in kept])
            await db.execute(text("INSERT INTO pg_temp.faces VALUES (:i, NULL)"), [{"i": i} for i in ids[200:]])

            assert await write(db, kept) == 0, "scores equal to the stored ones must not be rewritten"

            changed = [(i, round(min(s + 0.0001, 0.9999), 4)) for i, s in kept[:25]]
            assert await write(db, changed + kept[25:]) == 25, "only the changed rows are written"
            assert await write(db, changed + kept[25:]) == 0, "writing the same values again is a no-op"

            fresh = [(i, round(0.1234 + k * 0.0001, 4)) for k, i in enumerate(ids[200:])]
            assert await write(db, fresh) == 100, "a NULL score becomes a value"
            assert await write(db, fresh) == 0

            got = {r[0]: r[1] for r in (await db.execute(text("SELECT id, best_match_score FROM pg_temp.faces"))).all()}
            assert all(got[i] == Decimal(str(s)).quantize(Decimal("0.0001")) for i, s in changed + kept[25:] + fresh), \
                "the stored value is the score rounded to 4 places"
        finally:
            await db.rollback()
    print("ok - the score write touches only faces whose score changed")


if __name__ == "__main__":
    asyncio.run(main())
