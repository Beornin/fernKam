"""Check adding a species from File shoots (cull.add_species): the tag a new species gets, what is refused,
and the Portfolio folder it would file into.

Runs against the configured database inside a transaction that is always rolled back (create_tag's commit
is turned into a flush), with GBIF stubbed, so nothing is kept and nothing leaves the machine.

Run directly: python backend/tests/test_add_species.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi import HTTPException
from sqlalchemy import text

from fernkam.api.routers import cull
from fernkam.db.session import async_session_factory


async def main() -> None:
    gbif: dict = {"key": 1, "spelled": None}

    async def match(latin, taxa):   # GBIF's answer, as the test sets it
        if gbif["spelled"]:
            taxa[("spelled", latin)] = gbif["spelled"]
        return gbif["key"]

    cull._match_key = match

    async with async_session_factory() as db:
        db.commit = db.flush   # create_tag commits: keep it inside this transaction
        try:
            group = (await db.execute(text(
                "SELECT id, name FROM tags WHERE path <@ 'Wildlife' AND nlevel(path) = 2 AND NOT is_fact ORDER BY id LIMIT 1"))).first()
            leaf = (await db.execute(text(f"SELECT t.id FROM tags t WHERE {cull._SPECIES} LIMIT 1"))).first()
            root = (await db.execute(text("SELECT id FROM tags WHERE path = 'Wildlife'"))).first()
            assert group and leaf and root, "needs the library's Wildlife tags"
            count = lambda: db.scalar(text("SELECT count(*) FROM tags WHERE name LIKE '%Zzzzus%'"))

            async def refuses(**kw):
                try:
                    await cull.add_species(db, **kw)
                except HTTPException as e:
                    assert e.status_code == 422, e.status_code
                    return
                raise AssertionError(f"accepted {kw}")

            # A new species: "Common (Latin)" (spaces tidied), under the group, counted as a species, GBIF fine.
            r = await cull.add_species(db, common="  Zzz   Test Crayfish ", latin="Zzzzus  testus", parent_id=group.id)
            assert r["created"] and r["name"] == "Zzz Test Crayfish (Zzzzus testus)" and r["note"] is None, r
            row = (await db.execute(text("SELECT parent_id, path <@ 'Wildlife' AS wild FROM tags WHERE id = :i"), {"i": r["id"]})).first()
            assert row.parent_id == group.id and row.wild
            assert (await db.execute(text(f"SELECT 1 FROM tags t WHERE {cull._SPECIES} AND t.id = :i"), {"i": r["id"]})).first(), \
                "Cull and File shoots must see it as a species"

            # Its Portfolio folder is named like the tag, in the group's folder, and is not there yet.
            d = await cull._dest(db, r["id"])
            assert d["group"] == group.name and d["dest"].endswith("/" + r["name"]) and not d["exists"], d

            # The same Latin name again (another common name) is the species already there, not a second tag.
            again = await cull.add_species(db, common="Other Name", latin="zzzzus testus".capitalize(), parent_id=group.id)
            assert not again["created"] and again["id"] == r["id"] and await count() == 1, again

            before = await count()
            await refuses(common="", latin="Zzzzus emptyi", parent_id=group.id)
            await refuses(common="Zzz Crayfish", latin="zzzzus lowercase", parent_id=group.id)       # genus capitalised
            await refuses(common="Zzz Crayfish", latin="Zzzzus (bracketed)", parent_id=group.id)
            await refuses(common="Zzz / Crayfish", latin="Zzzzus slashii", parent_id=group.id)        # not a folder name
            await refuses(common="Zzz Crayfish", latin="Zzzzus leafii", parent_id=leaf.id)            # a species is no group
            await refuses(common="Zzz Crayfish", latin="Zzzzus rootii", parent_id=root.id)            # nor is Wildlife itself
            await refuses(common="Zzz Crayfish", latin="Zzzzus nobodyi", parent_id=0)
            assert await count() == before, "a refused species must not leave a tag"

            # GBIF's answer comes back as a note: unknown (typo or offline), or spelled another way.
            gbif.update(key=None)
            unknown = await cull.add_species(db, common="Zzz Two", latin="Zzzzus duo", parent_id=group.id)
            assert unknown["created"] and "does not know" in unknown["note"] and "Zzzzus duo" in unknown["note"], unknown
            gbif.update(key=5, spelled="Zzzzus tria")
            spelt = await cull.add_species(db, common="Zzz Three", latin="Zzzzus trio", parent_id=group.id)
            assert spelt["created"] and '"Zzzzus tria"' in spelt["note"], spelt
        finally:
            await db.rollback()
    print("ok - a new species gets its tag in a group, repeats are caught, bad names refused, GBIF noted")


if __name__ == "__main__":
    asyncio.run(main())
