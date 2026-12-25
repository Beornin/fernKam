"""Guessing the species of a photo (species_match.py), and what Wildlife Review does with it:

- with too few approved photos it stays out of the way (each tag learns alone, tag_learning)
- photos of shoots it never saw get their species, nearly sure; photos of no species get none
- an approved photo that looks like another species is doubted, unless its file is named after the approved one
- nothing changed: nothing is done; a new photo, an approval, a rejection: the guesses follow
- "not this species" is never offered again, "not wildlife" is left alone altogether, and what looks like that photo is
  less sure to be it; what was found by a tag's name stays
- the list beside the grid counts what the grid holds; a shot's NEF and JPG are one tile, and get the tag together
- a photo you say is another species than its folder's keeps that when its folder is read again, until it is moved
  to that species' folder in the same tree

Runs against the configured database on session-private TEMP tables that shadow the real ones, inside a transaction
that is always rolled back (commits only release a savepoint), so nothing real is read or changed.

Run directly: python backend/tests/test_species_match.py
"""
import asyncio
import sys
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fernkam import species_match
from fernkam.api.routers import cull, wildlife
from fernkam.db.session import get_async_engine
from fernkam.workflows import export_web, portfolio_keywords

START = datetime(2020, 1, 1, 12, tzinfo=timezone.utc)
KINDS = 12
L2 = "Old/Level 2"
rng = np.random.default_rng(3)


def direction() -> np.ndarray:
    v = rng.normal(size=48)
    return v / np.linalg.norm(v)


LOOKS = [direction() for _ in range(KINDS)]
PEOPLE = direction()


def latin(k: int) -> str:
    return f"Bird {chr(65 + k)} (Avis {'abcdefghijkl'[k] * 5})"


def tag_of(k: int) -> int:
    return 10 + k


async def main() -> None:
    species_match._matcher = None
    async with get_async_engine().connect() as conn:
        outer = await conn.begin()
        real = species_match.refresh_soon, cull.auto_write.queue, cull.spawn, cull.get_settings, export_web._match_key, cull._log_move
        soon: list = []

        async def no_gbif(name, taxa):
            return None

        def no_spawn(coro, name=""):
            coro.close()

        species_match.refresh_soon, cull.auto_write.queue, cull.spawn, export_web._match_key, cull._log_move = (
            lambda: soon.append(1), lambda ids: None, no_spawn, no_gbif, lambda a, b: None)
        try:
            async with AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                for table in ("tags (LIKE tags INCLUDING DEFAULTS)", "photos (id bigint PRIMARY KEY, album_path text, filename text, media_type text DEFAULT 'image', status int DEFAULT 1, "
                              "taken_at timestamptz, camera_id int, stack_id int, file_sync_dirty bool DEFAULT false)", "cameras (LIKE cameras)",
                              "photo_embeddings (LIKE photo_embeddings INCLUDING DEFAULTS)", "photo_tags (LIKE photo_tags INCLUDING ALL)",
                              "tag_suggestions (LIKE tag_suggestions INCLUDING ALL)", "tag_rejections (LIKE tag_rejections INCLUDING ALL)",
                              "tag_models (LIKE tag_models)", "tag_species (LIKE tag_species)", "outside_changes (LIKE outside_changes)",
                              "photo_stacks (LIKE photo_stacks)", "app_settings (LIKE app_settings INCLUDING ALL)"):
                    await db.execute(text(f"CREATE TEMP TABLE {table}"))
                await db.execute(text("""INSERT INTO pg_temp.tags (id, name, path, parent_id, is_person, is_fact) VALUES
                    (1, 'Wildlife', 'Wildlife', NULL, false, false), (2, 'Birds', 'Wildlife.Birds', 1, false, false)"""))
                await db.execute(text("INSERT INTO pg_temp.tags (id, name, path, parent_id, is_person, is_fact) VALUES (:i, :n, CAST(:p AS ltree), 2, false, false)"),
                                 [{"i": tag_of(k), "n": latin(k), "p": f"Wildlife.Birds.k{k}"} for k in range(KINDS)]
                                 + [{"i": 99, "n": "Bird Z (Avis zzzzz)", "p": "Wildlife.Birds.z"}])
                n = 0

                async def shoot(kind: int | None, day: int, many: int, *, approved: int | None = None, album: str = "", name: str = "{n}.jpg") -> list[int]:
                    """`many` photos of one day: of a species, or of people with one on their shirt; `approved` as this species."""
                    nonlocal n
                    light = direction()
                    out = []
                    for _ in range(many):
                        n += 1
                        look = LOOKS[kind] if kind is not None else PEOPLE + .8 * LOOKS[n % KINDS]
                        v = 1.0 * look + .5 * light + .9 * direction() + (0 if kind is not None else .8 * direction())
                        await db.execute(text("""INSERT INTO pg_temp.photos (id, album_path, filename, taken_at) VALUES (:i, :a, :f, :t)"""),
                                         {"i": n, "a": album or ("Family/2020" if kind is None else f"Birds/{day}"), "f": name.format(n=n), "t": START + timedelta(days=day, seconds=n)})
                        await db.execute(text("INSERT INTO pg_temp.photo_embeddings (photo_id, model, v, created_at) VALUES (:i, 'bioclip2', CAST(:v AS vector), clock_timestamp())"),
                                         {"i": n, "v": "[" + ",".join(f"{x:.5f}" for x in v) + "]"})
                        if approved is not None:
                            await approve(n, approved)
                        out.append(n)
                    return out

                async def approve(photo: int, kind: int) -> None:
                    await db.execute(text("INSERT INTO pg_temp.photo_tags (photo_id, tag_id, verified_at) VALUES (:p, :t, clock_timestamp())"), {"p": photo, "t": tag_of(kind)})

                async def rows(source: str = "model") -> dict:
                    out: dict = {}
                    for p, t, s in (await db.execute(text("SELECT photo_id, tag_id, score FROM pg_temp.tag_suggestions WHERE source = :s ORDER BY score DESC"), {"s": source})).all():
                        out.setdefault(p, []).append((t - 10, float(s)))
                    return out

                # ── too few to learn from ──
                for k in range(KINDS):
                    await shoot(k, k, 4, approved=k)
                assert not await species_match.refresh(db) and not await rows() and not await species_match.answers_for(db, tag_of(0))

                # ── enough: shoots never seen, people, and a slip ──
                for d in range(4):
                    for k in range(KINDS):
                        await shoot(k, 20 + d * KINDS + k, 14, approved=k)
                people = await shoot(None, 200, 150) + await shoot(None, 201, 150)
                new = {k: await shoot(k, 300 + k, 10) for k in range(KINDS)}
                wrong = await shoot(3, 400, 6, approved=5, album=f"{L2}/Birds/{latin(5)}")   # filed as 5, shows 3
                named = await shoot(3, 400, 1, approved=5, album=f"{L2}/Birds/{latin(5)}", name="Bird F's {n}.jpg")
                await db.execute(text("INSERT INTO pg_temp.tag_suggestions (photo_id, tag_id, score, source) VALUES (:p, 99, .3, 'name')"), {"p": people[0]})
                assert await species_match.refresh(db) and await species_match.answers_for(db, tag_of(0)) and not await species_match.answers_for(db, 2)
                found = await rows()
                right = [found.get(p, [(None, 0)])[0] for k in new for p in new[k]]
                assert sum(r[0] == k for r, k in zip(right, [k for k in new for _ in new[k]])) >= .95 * len(right), Counter(right)
                assert sum(r[1] >= .9 for r in right) >= .8 * len(right), sorted(right, key=lambda r: r[1])[:20]
                assert sum(found.get(p, [(0, 0)])[0][1] >= .5 for p in people) <= 2, "people are no species"
                doubted = await rows("doubt")
                slips = {p for p in doubted if doubted[p][0][0] == 3}
                assert slips <= set(wrong + named) and named[0] in slips and len(slips) >= len(wrong) and len(doubted) <= len(slips) + 4, doubted
                wrong = [p for p in wrong if p in slips]
                assert (await rows("name")) == {people[0]: [(89, float(np.float32(.3)))]}, "found by the tag's name: not ours to clear"

                # ── nothing changed, nothing done; a new photo is judged without learning afresh ──
                guess, species_match.Matcher.guess = species_match.Matcher.guess, None
                assert await species_match.refresh(db) and not await species_match.catch_up(db)
                species_match.Matcher.guess = guess
                learn, species_match.Matcher._learn = species_match.Matcher._learn, None
                late = await shoot(7, 500, 3)
                assert not await species_match.catch_up(db)
                found = await rows()
                assert all(found[p][0][0] == 7 for p in late)

                # ── a deleted photo: nobody waits for that ──
                refresh, species_match.refresh = species_match.refresh, None
                await db.execute(text("UPDATE pg_temp.photos SET status = 3 WHERE id = :p"), {"p": late[0]})
                assert await species_match.catch_up(db) and soon.pop() and not soon
                species_match.refresh = refresh
                assert await species_match.refresh(db) and not await species_match.catch_up(db) and late[0] not in await rows()

                # ── the review: the list counts what the grid holds ──
                async def review(**which) -> dict:
                    return await wildlife.photos_to_review(db, **{"tag_id": None, "album": None, "doubts": False, "limit": 5000, **which})

                async def agrees() -> dict:
                    lists = await wildlife.species_to_review(db)
                    for s in lists["species"]:
                        grid = await review(tag_id=s["id"])
                        assert len(grid["tiles"]) == s["count"] and grid["totals"].get("Suggested", 0) == s["suggested"], s
                    for f in await wildlife.folders_to_review(db):
                        assert len((await review(album=f["album"]))["tiles"]) == f["count"], f
                    assert len((await review())["tiles"]) == lists["likely"] == await wildlife.count_likely(db)
                    assert len((await review(doubts=True))["tiles"]) == lists["doubts"]
                    return lists

                await agrees()
                assert set(wrong) <= {t["photo_id"] for t in (await review(doubts=True))["tiles"]} <= set(doubted) - set(named)
                grid = await review()
                assert set(grid["examples"]) == {t["who"] for t in grid["tiles"]} and all(1 <= len(e) <= wildlife.EXAMPLES for e in grid["examples"].values())

                # ── a shot's NEF and JPG are one tile, and get the tag together ──
                nef, = await shoot(8, 510, 1, album="AA/One/RAW", name="_DSC1.NEF")
                jpg, = await shoot(8, 510, 1, album="AA/One", name="_DSC1.jpg")
                await species_match.catch_up(db)
                assert {t["photo_id"] for t in (await review(album="AA/One"))["tiles"]} == {jpg}
                await cull.set_tag(db, [jpg], tag_of(8), True)
                assert (await db.execute(text("SELECT count(*) FROM pg_temp.photo_tags WHERE photo_id IN (:a, :b)"), {"a": nef, "b": jpg})).scalar() == 2
                assert await species_match.catch_up(db) and soon, "better guesses are on their way"

                # ── a species that came with the file waits in Tag Review, not here ──
                c = new[1][0]
                await db.execute(text("INSERT INTO pg_temp.photo_tags (photo_id, tag_id) VALUES (:p, :t)"), {"p": c, "t": tag_of(1)})
                assert c not in {t["photo_id"] for t in (await review())["tiles"]}

                # ── not this one, not wildlife: gone at once, and after the next run ──
                a, b = new[0][:2]
                picks = lambda photos, who=None, was=None: [wildlife.Pick(photo_id=p, who=who, was=was) for p in photos]
                await wildlife.not_species(db, picks([a], tag_of(0)) + picks([b]), False)
                for _ in range(2):
                    assert {t["who"] for t in (await review(tag_id=tag_of(0)))["tiles"]} == {tag_of(0)}
                    shown = {(t["photo_id"], t["who"]) for t in (await review(album="Birds/300"))["tiles"]}
                    assert (a, tag_of(0)) not in shown and b not in {p for p, _ in shown}
                    await species_match.refresh(db)
                assert b not in await rows()
                await wildlife.not_species(db, picks([a], tag_of(0)), True)
                await species_match.refresh(db)
                assert (await rows())[a][0][0] == 0, "taken back: offered again"

                # ── and what looks like it is less sure to be it ──
                twins = await shoot(4, 600, 10)
                await db.execute(text("""UPDATE pg_temp.photo_embeddings e SET v = x.v FROM unnest(CAST(:a AS bigint[]), CAST(:b AS bigint[])) AS u(a, b)
                    JOIN pg_temp.photo_embeddings x ON x.photo_id = u.b WHERE e.photo_id = u.a"""), {"a": twins, "b": new[4]})
                sure = lambda found, p: dict(found.get(p, [])).get(4, 0)
                for i, who in ((0, tag_of(4)), (1, None)):
                    await species_match.refresh(db)
                    was = await rows()
                    await wildlife.not_species(db, picks([new[4][i]], who), False)
                    await species_match.refresh(db)
                    assert sure(await rows(), twins[i]) < sure(was, twins[i]) / 2 > .3, (was[twins[i]], (await rows()).get(twins[i]))

                # ── a doubt: right as it is, or the other one, which waits to be moved ──
                await wildlife.not_species(db, picks(wrong[:2], tag_of(3)), False)
                assert {t["photo_id"] for t in (await review(doubts=True))["tiles"]} >= set(wrong[2:]) and not {t["photo_id"] for t in (await review(doubts=True))["tiles"]} & set(wrong[:2])
                moved = wrong[2:]
                await wildlife.approve(db, picks(moved, tag_of(3), tag_of(5)), False)
                await wildlife.approve(db, picks(moved, tag_of(3), tag_of(5)), True)
                assert await species(db, moved) == {(p, tag_of(5)) for p in moved} and (await agrees())["moves"] == 0, "undone"

                # ── approved and undone at once: guessed again, though the approvals are as they were ──
                await species_match.refresh(db)
                await wildlife.approve(db, picks([c := new[2][0]], tag_of(2)), False)
                assert not (await cull.photo_info(c, db))["suggestions"], "Cull: no second species for Enter to add"
                await wildlife.approve(db, picks([c], tag_of(2)), True)
                assert c not in await rows() and await species_match.catch_up(db) and await species_match.refresh(db)
                assert (await rows())[c][0][0] == 2 and (await cull.photo_info(c, db))["suggestions"][0]["id"] == tag_of(2)
                await wildlife.approve(db, picks(moved, tag_of(3), tag_of(5)), False)
                assert (await agrees())["moves"] == len(moved)
                await portfolio_keywords._folder_tags(db, [L2], {}, False)
                assert await species(db, moved) == {(p, tag_of(3)) for p in moved} and await species(db, wrong[:2]) == {(p, tag_of(5)) for p in wrong[:2]}, \
                    "its folder does not put the old species back"

                with tempfile.TemporaryDirectory() as t:
                    lib = Path(t)
                    cull.get_settings = lambda: SimpleNamespace(library_root=str(lib), portfolio_folder="Portfolio")
                    old, other = f"{L2}/Birds/{latin(5)}", f"{L2}/Birds/Owls/{latin(3)}"
                    for d in (old, other, f"Portfolio/Birds/{latin(3)}"):
                        (lib / d).mkdir(parents=True)
                    for p in wrong:
                        (lib / old / f"{p}.jpg").write_bytes(b"x")
                    await shoot(3, 520, 1, approved=3, album=other)
                    await shoot(3, 521, 9, approved=3, album=f"Portfolio/Birds/{latin(3)}")
                    plan = await wildlife.moves(db)
                    assert plan["photo_ids"] == moved and plan["folders"] == {other: len(moved)} and not plan["skipped"], plan
                    assert len(list((lib / old).iterdir())) == len(wrong), "a look moves nothing"
                    done = await cull.file_to_species(db, plan["photo_ids"], False, True)
                    assert sorted(done["filed"]) == moved and not done["errors"]
                    assert {p.name for p in (lib / other).iterdir()} == {f"{p}.jpg" for p in moved} and {p.name for p in (lib / old).iterdir()} == {f"{p}.jpg" for p in wrong[:2]}
                    assert not (await wildlife.moves(db))["photo_ids"] and (await agrees())["moves"] == 0
                    # without same_tree, filing is into the Portfolio, as before
                    assert (await cull.file_to_species(db, moved, True, False))["folders"] == {f"Portfolio/Birds/{latin(3)}": len(moved)}
                species_match.Matcher._learn = learn

                # ── a run that fails half way (out of memory, say) is not built on ──
                more = await shoot(6, 700, 3)
                works, species_match.unit = species_match.unit, None
                try:
                    await species_match.refresh(db)
                except TypeError:
                    species_match.unit = works
                assert await species_match.refresh(db)
                found = await rows()
                assert all(found[p][0][0] == 6 for p in more)
        finally:
            species_match.refresh_soon, cull.auto_write.queue, cull.spawn, cull.get_settings, export_web._match_key, cull._log_move = real
            species_match._matcher = None
            await outer.rollback()
    assert cull.tree_of("Archive/L2/Birds/Owls/Barn Owl (Tyto alba)", ["Birds", "Snakes"]) == "Archive/L2"
    assert cull.tree_of("Portfolio/Snake/Corn Snake (Pantherophis guttatus)", ["Birds", "Snakes"]) == "Portfolio"
    assert cull.tree_of("Trip/New Zealand/Kea (Nestor notabilis)", ["Birds"]) is None
    print("ok - species are found on shoots never seen, slips are doubted, reviews and corrections count and stay")


async def species(db, photos: list[int]) -> set:
    return {tuple(r) for r in (await db.execute(text("SELECT photo_id, tag_id FROM pg_temp.photo_tags WHERE photo_id = ANY(:p)"), {"p": photos})).all()}


if __name__ == "__main__":
    asyncio.run(main())
