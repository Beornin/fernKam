"""Wildlife Review: every photo without a species under the one it looks like (species_match), to approve many at a time,
and the approved ones that look like another species.

A shot is one tile, whichever of its versions are catalogued (NEF, JPG, DNG), and what you decide goes for all of them.
A photo with a species tag that came with its file, not approved yet, is Tag Review's. One you say is another species
than its folder's gets that tag and waits (`moves`) to be moved to that species' folder in the same tree, by Cull's
filing (POST /api/cull/file).
"""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from pathlib import PurePosixPath
from typing import NamedTuple, Optional

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel
from sqlalchemy import text

from fernkam import species_match
from fernkam.api.deps import DB
from fernkam.api.routers import cull, tag_review
from fernkam.species_match import LIKELY, SPECIES
from fernkam.workflows.export_web import folder_species
from fernkam.workflows.portfolio_keywords import same_line

router = APIRouter()

EXAMPLES = 4   # approved photos shown beside the ones to judge


class Guess(NamedTuple):
    photo: int
    species: int
    name: str
    sure: float
    album: str
    file: str
    was: Optional[int]        # the species it is approved as, if any: it might be wrong
    was_name: Optional[str]


def _latin(name: str) -> str:
    return ((folder_species(name) or {}).get("latin") or name).lower()


@lru_cache(maxsize=200_000)
def _shot(album: str, filename: str) -> tuple[str, str]:
    return cull.base_dir(PurePosixPath(album)).as_posix(), cull.file_key(filename)


@lru_cache(maxsize=200_000)
def _words(name: str) -> str:
    """" gray treefrog " for "Grey Treefrogs"."""
    return f" {' '.join(w.removesuffix('s') for w in re.findall('[a-z]+', name.lower().replace(chr(39), '').replace('grey', 'gray')))} "


def _says(filename: str, species: str) -> bool:
    """Whether the file is named after this species: whoever named it saw the animal. Where a file's name gives a species
    it is the approved one 998 times in 1000, and that was so for 7 of 10 photos the model took for another."""
    d = folder_species(species) or {"common": species, "latin": None}
    return any(_words(n) in _words(filename) for n in (d["common"], d["latin"]) if n)


async def guesses(db) -> list[Guess]:
    """Every guess to review, the surest first, one per shot and species. An approved species is not in doubt if the file
    is named after it, or for looking like its own genus."""
    rows = (await db.execute(text(f"""
        SELECT s.photo_id, s.tag_id, s.score, t.name, p.album_path, p.filename, was.id AS was, was.name AS was_name
        FROM tag_suggestions s JOIN tags t ON t.id = s.tag_id JOIN photos p ON p.id = s.photo_id
        LEFT JOIN LATERAL (SELECT t.id, t.name, pt.verified_at FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
            WHERE pt.photo_id = p.id AND {SPECIES} ORDER BY pt.verified_at LIMIT 1) was ON true   -- an approved one first
        WHERE p.status = 1 AND {SPECIES} AND CASE WHEN was.id IS NULL THEN s.source = 'model' ELSE s.source = 'doubt' AND was.verified_at IS NOT NULL END
          AND NOT EXISTS (SELECT 1 FROM tag_rejections r JOIN tags up ON up.id = r.tag_id WHERE r.photo_id = p.id AND t.path <@ up.path)
        ORDER BY s.score DESC, p.id"""))).all()
    rows = [r for r in rows if not r.was or not (same_line(_latin(r.was_name), _latin(r.name)) or _says(r.filename, r.was_name))]
    face: dict = {}   # the version shown for a shot: a JPG if it has one
    for r in rows:
        k = _shot(r.album_path, r.filename)
        if k not in face or (r.filename.lower().endswith((".jpg", ".jpeg")) and not face[k][1].lower().endswith((".jpg", ".jpeg"))):
            face[k] = (r.photo_id, r.filename)
    out, seen = [], set()
    for r in rows:
        k = _shot(r.album_path, r.filename)
        if (k, r.tag_id) not in seen:
            seen.add((k, r.tag_id))
            out.append(Guess(face[k][0], r.tag_id, r.name, float(r.score), k[0], face[k][1], r.was, r.was_name))
    return out


def likeliest(found: list[Guess]) -> list[Guess]:
    """Each photo's first guess (they come the surest first)."""
    first: dict[int, Guess] = {}
    for g in found:
        first.setdefault(g.photo, g)
    return list(first.values())


async def count_likely(db) -> int:
    return sum(g.sure >= LIKELY for g in likeliest([g for g in await guesses(db) if g.was is None]))


@router.get("/species")
async def species_to_review(db: DB) -> dict:
    """Every species with photos: how many without a species could be it (5% or more) and how many of those likely are.
    `likely`: the photos with a likely species; `doubts`: approved ones that look like another; `moves`: the ones you
    corrected that wait to be moved."""
    await species_match.catch_up(db)
    found = await guesses(db)
    new = [g for g in found if g.was is None]
    could, likely = Counter(g.species for g in new), Counter(g.species for g in new if g.sure >= LIKELY)
    rows = (await db.execute(text(f"""
        SELECT t.id, t.name, g.name AS grp, (SELECT count(*) FROM photo_tags pt WHERE pt.tag_id = t.id AND pt.verified_at IS NOT NULL) AS approved
        FROM tags t JOIN tags g ON g.path = subpath(t.path, 0, 2) WHERE {SPECIES}"""))).all()
    return {
        "species": sorted(({"id": r.id, "name": r.name, "group": r.grp, "approved": r.approved, "count": could[r.id], "suggested": likely[r.id]}
                           for r in rows if r.approved or could[r.id]), key=lambda s: (-s["count"], s["name"])),
        "likely": sum(g.sure >= LIKELY for g in likeliest(new)),
        "doubts": len(likeliest([g for g in found if g.was])),
        "moves": len(await _misfiled(db)),
    }


@router.get("/folders")
async def folders_to_review(db: DB) -> list[dict]:
    """Every folder with photos that could be a species, most first: `count` of them, `suggested` of those likely."""
    await species_match.catch_up(db)
    first = likeliest([g for g in await guesses(db) if g.was is None])
    count, likely = Counter(g.album for g in first), Counter(g.album for g in first if g.sure >= LIKELY)
    return [{"album": a, "count": n, "suggested": likely[a]} for a, n in sorted(count.items(), key=lambda x: (-x[1], x[0]))]


@router.get("/review")
async def photos_to_review(
    db: DB,
    tag_id: Optional[int] = Query(None, description="every photo that could be this species"),
    album: Optional[str] = Query(None, description="this folder's photos"),
    doubts: bool = Query(False, description="approved photos that look like another species"),
    limit: int = Query(500, ge=1, le=100_000),
) -> dict:
    """The grid, as Face Review's (GET /api/faces/review): each photo with the heading it goes under (`block`), the
    species an approval there gives it (`who`), how sure that is, and what else it could be (`also`). With no species,
    folder or `doubts`: every photo that likely is some species, by species. `examples`: approved photos of the
    species in the headings. `behind`: better guesses are being made from what you just saved."""
    behind = await species_match.catch_up(db)
    found = await guesses(db)
    if doubts:
        rows = [(f"{g.was_name} → {g.name}", g) for g in likeliest([g for g in found if g.was])]
    elif tag_id is not None:
        rows = [("Suggested" if g.sure >= LIKELY else "Less likely", g) for g in found if g.was is None and g.species == tag_id]
    else:
        rows = [(g.name, g) for g in likeliest([g for g in found if g.was is None])
                if (g.album == album if album is not None else g.sure >= LIKELY)]
    totals = Counter(b for b, _ in rows)
    if tag_id is None:
        rows.sort(key=lambda r: (-totals[r[0]], r[0]))   # stable: the surest first under each
    rows = rows[:limit]
    shown = {g.photo for _, g in rows}
    also: dict[int, list] = {}
    for g in found:
        if g.photo in shown:
            also.setdefault(g.photo, []).append({"id": g.species, "name": g.name, "sure": round(g.sure, 3)})
    return {
        "tiles": [{"id": str(g.photo), "photo_id": g.photo, "who": g.species, "was": g.was, "block": b, "score": round(g.sure, 3),
                   "file": f"{g.album}/{g.file}", "also": [a for a in also[g.photo] if a["id"] != g.species]} for b, g in rows],
        "totals": totals,
        "examples": await _examples(db, {i for _, g in rows for i in (g.species, g.was) if i}),
        "behind": behind,
    }


async def _examples(db, tag_ids: set[int]) -> dict[int, list[int]]:
    """A few approved photos of each species, the most typical (surest without having learned from them), each of another
    day. None that might be wrong itself."""
    rows = (await db.execute(text("""
        SELECT tag_id, photo_id FROM (
            SELECT *, row_number() OVER (PARTITION BY tag_id ORDER BY sure DESC, photo_id) AS n FROM (
                SELECT DISTINCT ON (pt.tag_id, p.taken_at::date) pt.tag_id, pt.photo_id, coalesce(pt.model_score, 0) AS sure
                FROM photo_tags pt JOIN photos p ON p.id = pt.photo_id AND p.status = 1 AND p.media_type = 'image'
                WHERE pt.tag_id = ANY(:t) AND pt.verified_at IS NOT NULL
                  AND NOT EXISTS (SELECT 1 FROM tag_suggestions s WHERE s.photo_id = pt.photo_id AND s.source = 'doubt')
                ORDER BY pt.tag_id, p.taken_at::date, pt.model_score DESC NULLS LAST) one_a_day) best
        WHERE n <= :n ORDER BY tag_id, n"""), {"t": list(tag_ids), "n": EXAMPLES})).all()
    out: dict[int, list[int]] = {}
    for tag, photo in rows:
        out.setdefault(tag, []).append(photo)
    return out


class Pick(BaseModel):
    photo_id: int
    who: Optional[int] = None   # the species; none: any wildlife at all
    was: Optional[int] = None   # the approved species it takes the place of


def _by(picks: list[Pick], which: str) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for p in picks:
        if (tag := getattr(p, which)) is not None:
            out.setdefault(tag, []).append(p.photo_id)
    return out


@router.post("/approve", status_code=204)
async def approve(db: DB, picks: list[Pick] = Body(...), undo: bool = Body(False)) -> None:
    """These shots show these species. One approved as another (`was`) is not that one, then: its folder does not
    put it back (portfolio_keywords), and it waits to be moved."""
    if not undo:
        for tag, photos in _by(picks, "was").items():
            await tag_review.decide(tag, db, [], await cull.shot_ids(db, photos))
    for tag, photos in _by(picks, "who").items():
        await cull.set_tag(db, photos, tag, not undo)
    if undo:
        for tag, photos in _by(picks, "was").items():
            await cull.set_tag(db, photos, tag, True)


@router.post("/not", status_code=204)
async def not_species(db: DB, picks: list[Pick] = Body(...), undo: bool = Body(False)) -> None:
    """These shots are not these species, or (no `who`) show no wildlife at all: never offered again, unless you
    approve it yourself."""
    root = (await db.execute(text("SELECT id FROM tags WHERE path = 'Wildlife'"))).scalar_one()
    for tag, photos in _by([p if p.who else p.model_copy(update={"who": root}) for p in picks], "who").items():
        ids = await cull.shot_ids(db, photos)
        if undo:
            await db.execute(text("DELETE FROM tag_rejections WHERE tag_id = :t AND photo_id = ANY(:ids)"), {"t": tag, "ids": ids})
            await db.commit()
        else:
            await tag_review.decide(tag, db, [], ids)
    species_match.refresh_soon()


async def _misfiled(db) -> list[int]:
    """Photos you said are another species than their folder's: approved as that one, the folder's rejected."""
    rows = (await db.execute(text(f"""
        SELECT p.id, p.album_path, t.name FROM tag_rejections r JOIN tags t ON t.id = r.tag_id
        JOIN photos p ON p.id = r.photo_id AND p.status = 1
        WHERE {SPECIES} AND EXISTS (SELECT 1 FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
            WHERE pt.photo_id = p.id AND pt.verified_at IS NOT NULL AND {SPECIES})"""))).all()
    return sorted({r.id for r in rows if (f := cull.species_folder_of(r.album_path)) and _latin(f.rsplit("/", 1)[-1]) == _latin(r.name)})


@router.get("/moves")
async def moves(db: DB) -> dict:
    """The photos you corrected that wait to be moved, and where they would go (POST /api/cull/file with same_tree)."""
    ids = await _misfiled(db)
    return {"photo_ids": ids, **await cull.file_to_species(db, ids, True, True)}
