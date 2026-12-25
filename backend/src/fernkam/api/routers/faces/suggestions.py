"""Face suggestion, auto-confirm, and review-queue endpoints."""
from __future__ import annotations

from collections import Counter
from typing import Optional
from uuid import UUID

import numpy as np
from fastapi import APIRouter, Body, Query
from sqlalchemy import func, or_, select, text, update

from fernkam.background import spawn
from fernkam.sql_util import in_ids
from fernkam.api.deps import DB
from fernkam.db.models.photos import Face, Photo, Tag

from ._helpers import (
    FACE_SENSITIVITY_KEY,
    IGNORED,
    LIKE_IGNORED,
    POSSIBLE,
    SUGGEST,
    _auto_confirm_sweep,
    _resolve_sensitivity,
    auto_level,
    face_scores,
    possible_faces,
    relearn_soon,
)

router = APIRouter()


@router.get("/sensitivity")
async def get_sensitivity(db: DB) -> dict:
    """The single auto-confirm aggressiveness knob (0=cautious, 1=aggressive), and how sure
    that makes the app before it names a face by itself."""
    sensitivity = await _resolve_sensitivity(db)
    return {"sensitivity": sensitivity, "auto_confirm_thresh": auto_level(sensitivity)}


@router.put("/sensitivity")
async def set_sensitivity(db: DB, sensitivity: float = Body(..., embed=True, ge=0.0, le=1.0)) -> dict:
    from fernkam.db.app_settings import set_setting
    await set_setting(db, FACE_SENSITIVITY_KEY, str(sensitivity))
    return {"sensitivity": sensitivity, "auto_confirm_thresh": auto_level(sensitivity)}


@router.get("/recent-auto/count")
async def recent_auto_confirmed_count(db: DB) -> dict:
    n = (await db.execute(
        select(func.count()).select_from(Face)
        .where(Face.status == "confirmed")
        .where(Face.confirmed_by == "auto")
    )).scalar_one()
    return {"count": n}


@router.get("/unassigned/count")
async def unassigned_count(db: DB) -> dict:
    """How many faces wait for a review."""
    n = (await db.execute(
        select(func.count()).select_from(Face)
        .where(Face.status.in_(["unconfirmed", "suggested"]), Face.embedding_v.is_not(None))
    )).scalar_one()
    return {"count": n}


@router.get("/ignored/count")
async def ignored_count(db: DB) -> dict:
    """Count of ignored faces — the People page badge used to fetch up to 500
    full face rows just to read len(), which also silently capped the count
    at 500 for libraries with more ignored faces than that."""
    n = (await db.execute(
        select(func.count()).select_from(Face)
        .where(Face.status == "ignored")
    )).scalar_one()
    return {"count": n}


@router.get("/suggestions/people")
async def suggestions_people_list(db: DB) -> list[dict]:
    """Everyone, those with the most to review first: `count` faces could be them (all of them in their
    grid), `suggested` of those more likely than not. People with none are listed too, so whoever
    is missing photos shows. "Ignored" goes first, like a person."""
    possible = await possible_faces(db)
    names = (await db.execute(select(Tag.id, Tag.name).where(Tag.is_person | Tag.id.in_(possible)))).all()
    people = [{"person_id": i, "person_name": n, "count": len(possible.get(i, ())),
               "suggested": sum(sure >= SUGGEST for _, _, sure in possible.get(i, ()))} for i, n in names]
    people.sort(key=lambda p: (-p["count"], p["person_name"].lower()))
    if n := len(possible.get(IGNORED, ())):
        people.insert(0, {"person_id": IGNORED, "person_name": "Ignored", "count": n, "suggested": n})
    return people


@router.get("/folders")
async def folders_to_review(db: DB) -> list[dict]:
    """Every folder with faces to review, most first: `count` of them, `suggested` of those with a likely name."""
    s = await face_scores(db)
    where = dict((await db.execute(select(Photo.id, Photo.album_path).where(in_ids(Photo.id, set(s.photo.tolist()))))).all())
    faces = Counter(where[p] for p in s.photo.tolist())
    likely = Counter(where[p] for p in s.photo[s.chance >= SUGGEST].tolist())
    return [{"album": a, "count": n, "suggested": likely[a]} for a, n in sorted(faces.items(), key=lambda x: (-x[1], x[0]))]


@router.get("/review")
async def faces_to_review(
    db: DB,
    person_tag_id: Optional[int] = Query(None, description="everyone's faces that could be this person (0: Ignored)"),
    album: Optional[str] = Query(None, description="this folder's faces"),
    auto: bool = Query(False, description="faces the app confirmed, the newest day's first, the least sure first"),
    limit: int = Query(500, ge=1, le=100_000),
) -> dict:
    """Face Review's grid. `tiles`: the faces in the order shown, each with the heading it goes under (`block`), who a confirm
    would make it (`who`, 0: Ignored) and how sure that is. `totals`: how many are under each heading, shown or
    not. With no person, folder or `auto`: every face that is likely someone, by person."""
    rows = []   # (block, person, face, photo, how sure)
    totals: Counter = Counter()
    if auto:
        found = (await db.execute(text("""
            SELECT t.name, t.id, f.id, f.photo_id, coalesce(f.best_match_score, 0)::float8
            FROM faces f JOIN tags t ON t.id = f.person_tag_id WHERE f.status = 'confirmed' AND f.confirmed_by = 'auto'
            ORDER BY f.auto_confirmed_at::date DESC NULLS LAST, f.best_match_score NULLS FIRST, f.id LIMIT :limit"""),
            {"limit": limit})).all()
        many = Counter(r[0] for r in found)
        rows = sorted(found, key=lambda r: (-many[r[0]], r[0]))
        totals.update(dict((await db.execute(
            select(Tag.name, func.count()).join(Face, Face.person_tag_id == Tag.id)
            .where(Face.status == "confirmed", Face.confirmed_by == "auto", Tag.name.in_(many)).group_by(Tag.name))).all()))
    elif person_tag_id is not None:
        s = await face_scores(db)
        theirs = (await possible_faces(db)).get(person_tag_id, [])
        if person_tag_id == IGNORED:
            like = {s.ids[i] for i in np.flatnonzero(s.ignored >= LIKE_IGNORED)}
            block = lambda face, sure: "Like faces you ignored" if face in like else "Like no one you know"
        else:
            block = lambda face, sure: "Suggested" if sure >= SUGGEST else "Less likely"
        rows = [(block(f, sure), person_tag_id, f, p, sure) for f, p, sure in theirs]
    else:
        s = await face_scores(db)
        chosen = s.chance >= SUGGEST
        if album is not None:
            chosen = np.isin(s.photo, (await db.execute(select(Photo.id).where(Photo.album_path == album))).scalars().all())
        who = np.where(s.chance >= POSSIBLE, s.people[s.best], IGNORED) if s.ids else s.best
        names = dict((await db.execute(select(Tag.id, Tag.name).where(Tag.id.in_(set(who[chosen].tolist()))))).all())
        rows = [(names.get(int(who[i]), "No one you know"), int(who[i]), s.ids[i], int(s.photo[i]),
                 float(s.chance[i] if who[i] else 1 - s.chance[i])) for i in np.flatnonzero(chosen)]
        many = Counter(r[0] for r in rows)
        rows.sort(key=lambda r: (r[1] == IGNORED, -many[r[0]], r[0], -r[4]))
    totals = totals or Counter(r[0] for r in rows)
    return {"tiles": [{"id": str(f), "photo_id": p, "who": who, "block": block, "score": round(float(sure), 3)}
                      for block, who, f, p, sure in rows[:limit]], "totals": totals}


@router.post("/not-them", status_code=204)
async def not_them(
    db: DB,
    face_ids: list[UUID] = Body(...),
    person_tag_id: int = Body(...),
    undo: bool = Body(False),
) -> None:
    """These faces are not this person: they are never offered for them again, until you name one so yourself.
    One that already has the name (the app's guess, or a slip) goes back to be reviewed."""
    ids = {"ids": [str(i) for i in face_ids], "p": person_tag_id}
    if undo:
        await db.execute(text("UPDATE faces SET not_person_ids = array_remove(not_person_ids, :p) WHERE id = ANY(CAST(:ids AS uuid[]))"), ids)
    else:
        await db.execute(text(   # a confirmed name may be in the file already
            "UPDATE photos SET file_sync_dirty = true WHERE id IN (SELECT photo_id FROM faces WHERE id = ANY(CAST(:ids AS uuid[])) "
            "AND status = 'confirmed' AND person_tag_id = :p)"), ids)
        await db.execute(text(
            "UPDATE faces SET not_person_ids = array_append(array_remove(not_person_ids, :p), :p) WHERE id = ANY(CAST(:ids AS uuid[]))"), ids)
        await db.execute(text(
            "UPDATE faces SET status = 'unconfirmed', person_tag_id = NULL, confirmed_by = NULL, best_match_score = NULL "
            "WHERE id = ANY(CAST(:ids AS uuid[])) AND person_tag_id = :p"), ids)
    await db.commit()
    relearn_soon()


@router.post("/auto-confirm-all", response_model=dict)
async def auto_confirm_all_faces() -> dict:
    """Learn afresh from everything you have named, then decide every unreviewed face again. A task: returns its id."""
    from fernkam.task_manager import task_manager
    from fernkam.db.session import async_session_factory as _session_factory

    task_id = await task_manager.create_task("auto_confirm", "Learning from the faces you have named…")

    async def _run() -> None:
        try:
            async with _session_factory() as bg_db:
                r = await _auto_confirm_sweep(bg_db, learn=True)
            await task_manager.update_task(task_id, status="completed", message=(
                f"Done: {r['confirmed']} confirmed, {r['suggested']} suggested"))
        except Exception as exc:  # noqa: BLE001
            await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started"}


@router.post("/archive-low-quality")
async def archive_low_quality_faces(db: DB) -> dict:
    """Mark unconfirmed/suggested faces that fail quality gates as 'ignored'.

    Quality gates (from config):
    - det_score < min_det_score
    - bbox width or height < min_face_px

    These faces are silently moved to 'ignored' — they never appear in the review
    queue and are excluded from future sweep passes.
    """
    from fernkam.config import get_settings

    s = get_settings()
    clauses = []
    if s.min_det_score and s.min_det_score > 0:
        clauses.append(
            (Face.det_score.is_not(None)) & (Face.det_score < s.min_det_score)
        )
    if s.min_face_px and s.min_face_px > 0:
        clauses.append(or_(Face.w < s.min_face_px, Face.h < s.min_face_px))
    if s.min_blur_score and s.min_blur_score > 0:
        clauses.append(
            (Face.blur_score.is_not(None)) & (Face.blur_score < s.min_blur_score)
        )

    if not clauses:
        return {"archived": 0, "reason": "No quality gates configured"}

    result = await db.execute(
        update(Face)
        .where(Face.status.in_(["unconfirmed", "suggested"]))
        .where(or_(*clauses))
        .values(status="ignored", person_tag_id=None)
    )
    await db.commit()
    return {
        "archived": result.rowcount,
        "min_det_score": s.min_det_score,
        "min_face_px": s.min_face_px,
    }
