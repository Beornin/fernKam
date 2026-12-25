"""Face suggestion, auto-confirm, and review-queue endpoints."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Query
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from fernkam.background import spawn
from fernkam.api.deps import DB
from fernkam.db.models.photos import Face, Tag

from ._helpers import (
    FACE_SENSITIVITY_KEY,
    _auto_confirm_sweep,
    _make_face_out,
    _rebuild_person_centroids,
    _resolve_person_min_dates,
    _resolve_sensitivity,
    _sensitivity_to_thresholds,
    possible_faces,
    relearned,
    IGNORED,
    POSSIBLE,
)

router = APIRouter()


@router.get("/sensitivity")
async def get_sensitivity(db: DB) -> dict:
    """The single auto-confirm aggressiveness knob (0=cautious, 1=aggressive),
    shared by the background sweep and every bulk-confirm UI so there's one
    consistent notion of 'confidence' instead of several disconnected sliders."""
    sensitivity = await _resolve_sensitivity(db)
    thresh, margin, floor = _sensitivity_to_thresholds(sensitivity)
    return {"sensitivity": sensitivity, "auto_confirm_thresh": thresh, "knn_margin": margin, "adaptive_floor": floor}


@router.put("/sensitivity")
async def set_sensitivity(db: DB, sensitivity: float = Body(..., embed=True, ge=0.0, le=1.0)) -> dict:
    from fernkam.db.app_settings import set_setting
    await set_setting(db, FACE_SENSITIVITY_KEY, str(sensitivity))
    thresh, margin, floor = _sensitivity_to_thresholds(sensitivity)
    return {"sensitivity": sensitivity, "auto_confirm_thresh": thresh, "knn_margin": margin, "adaptive_floor": floor}


@router.get("/recent-auto")
async def recent_auto_confirmed(
    db: DB,
    limit: int = Query(100, le=500),
    offset: int = Query(0, ge=0),
) -> list[dict]:
    """Faces the automation confirmed without a human looking at them, least-
    confident-first — the audit queue for an aggressive auto-confirm sweep.
    'Send back to review' just PATCHes status back to unconfirmed (crud.py),
    which also clears confirmed_by."""
    q = (
        select(Face)
        .options(selectinload(Face.person_tag))
        .where(Face.status == "confirmed")
        .where(Face.confirmed_by == "auto")
        .order_by(Face.best_match_score.asc().nulls_first())
        .offset(offset)
        .limit(limit)
    )
    faces = (await db.execute(q)).scalars().all()
    return [_make_face_out(f).model_dump() for f in faces]


@router.get("/recent-auto/count")
async def recent_auto_confirmed_count(db: DB) -> dict:
    from sqlalchemy import func
    n = (await db.execute(
        select(func.count()).select_from(Face)
        .where(Face.status == "confirmed")
        .where(Face.confirmed_by == "auto")
    )).scalar_one()
    return {"count": n}


@router.get("/unassigned/count")
async def unassigned_count(db: DB) -> dict:
    """Count of faces needing review (excludes confirmed and ignored)."""
    from sqlalchemy import func
    n = (await db.execute(
        select(func.count()).select_from(Face)
        .where(Face.status.not_in(["confirmed", "ignored"]))
    )).scalar_one()
    return {"count": n}


@router.get("/ignored/count")
async def ignored_count(db: DB) -> dict:
    """Count of ignored faces — the People page badge used to fetch up to 500
    full face rows just to read len(), which also silently capped the count
    at 500 for libraries with more ignored faces than that."""
    from sqlalchemy import func
    n = (await db.execute(
        select(func.count()).select_from(Face)
        .where(Face.status == "ignored")
    )).scalar_one()
    return {"count": n}


@router.get("/suggestions/people")
async def suggestions_people_list(db: DB) -> list[dict]:
    """Everyone, those with the most to review first: `count` faces could be them (all of them in their
    grid), `suggested` of those with their name already saved. People with none are listed too, so whoever
    is missing photos shows. "Ignored" goes first, like a person."""
    from sqlalchemy import func

    possible = await possible_faces(db)
    names = (await db.execute(select(Tag.id, Tag.name).where(Tag.is_person | Tag.id.in_(possible)))).all()
    people = sorted(
        ({"person_id": i, "person_name": n, "count": len(possible.get(i, ())),
          "suggested": sum(status == "suggested" for _, _, status, _ in possible.get(i, ()))} for i, n in names),
        key=lambda p: (-p["count"], p["person_name"].lower()))
    ignored = (await db.execute(
        select(func.count(Face.id)).where(Face.status == "suggested", Face.person_tag_id.is_(None))
    )).scalar_one()
    if ignored:
        people.insert(0, {"person_id": IGNORED, "person_name": "Ignored", "count": ignored, "suggested": ignored})
    return people


@router.get("/candidates")
async def person_candidates(
    db: DB,
    person_tag_id: int = Query(...),
    limit: int = Query(300, le=2000),
    min_score: float = Query(POSSIBLE, ge=0, le=1),
) -> list[dict]:
    """One person's grid in Face Review: every unreviewed face that could be them (possible_faces). Faces just
    confirmed are learned from first, so the scores count them."""
    from sqlalchemy import text as _sql

    await relearned(person_tag_id)
    if person_tag_id == IGNORED:   # no one likeness to score against: the saved suggestions are the grid
        faces = (await db.execute(_sql(
            "SELECT id, photo_id, status, coalesce(best_match_score, 0) FROM faces "
            "WHERE status = 'suggested' AND person_tag_id IS NULL "
            "ORDER BY best_match_score DESC NULLS LAST, id LIMIT :limit"), {"limit": limit})).all()
    else:
        faces = (await possible_faces(db, person_tag_id, min_score)).get(person_tag_id, [])[:limit]
    return [{"face_id": str(f), "photo_id": p, "status": s, "score": round(float(c), 2)} for f, p, s, c in faces]


# /suggestions and /unassigned (top-3-ranked-suggestions-per-face endpoints) were
# removed here — confirmed dead by cross-referencing every frontend call site.
# The live UX uses /candidates (person-first) and /clusters (cluster-first) instead.


@router.post("/build-centroids", response_model=dict)
async def build_person_centroids(
    db: DB,
    n_clusters: int = Query(3, ge=1, le=10, description="Max sub-centroids per person (k-means). Falls back to 1 for small pools."),
) -> dict:
    """Recompute per-person centroid embeddings using k-means sub-clustering.
    """
    return await _rebuild_person_centroids(db, n_clusters=n_clusters)


@router.post("/auto-confirm-all", response_model=dict)
async def auto_confirm_all_faces(
    since: Optional[str] = Query(
        None,
        description="ISO-8601 datetime — only process faces created after this timestamp (incremental mode)",
    ),
) -> dict:
    """Kick off auto-confirm sweep as a background task. Returns immediately with a task_id.

    Pass `since=<ISO datetime>` to run an incremental sweep covering only faces
    added after that point (e.g. after a fresh scan batch).
    """
    from datetime import datetime
    from fernkam.task_manager import task_manager
    from fernkam.db.session import async_session_factory as _session_factory

    since_dt = None
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
        except ValueError:
            pass

    mode = f"since {since_dt.isoformat()}" if since_dt else "full"
    task_id = await task_manager.create_task("auto_confirm", f"Auto-confirm sweep ({mode}) running…")

    async def _run() -> None:
        async with _session_factory() as bg_db:
            try:
                pass_num = 0
                totals = {"confirmed": 0, "ignored": 0, "suggested": 0, "cleared": 0, "scored": 0}
                rebuild_person_ids: set = set()
                while True:
                    pass_num += 1
                    if rebuild_person_ids:
                        await _rebuild_person_centroids(bg_db, person_ids=rebuild_person_ids)
                    r = await _auto_confirm_sweep(bg_db, since_dt=since_dt)
                    rebuild_person_ids = set(r.get("confirmed_person_ids") or [])
                    for k in totals:   # each pass re-makes every suggestion: the last count stands
                        totals[k] = r.get(k, 0) + (0 if k == "suggested" else totals[k])
                    await task_manager.update_task(
                        task_id,
                        message=(
                            f"Pass {pass_num}: +{r['confirmed']} confirmed, "
                            f"+{r['ignored']} ignored, +{r['suggested']} queued"
                        ),
                        progress={
                            "pass": pass_num,
                            "confirmed": totals["confirmed"],
                            "ignored": totals["ignored"],
                            "suggested": totals["suggested"],
                            "scored": totals["scored"],
                            "last_confirmed": r["confirmed"],
                        },
                    )
                    if r["confirmed"] == 0:
                        break
                await task_manager.update_task(
                    task_id,
                    status="completed",
                    message=(
                        f"Done ({pass_num} pass{'es' if pass_num > 1 else ''}): "
                        f"{totals['confirmed']} confirmed, {totals['ignored']} ignored, "
                        f"{totals['suggested']} queued for review, {totals['cleared']} old names removed"
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started"}


@router.post("/drop-pre-birth-suggestions")
async def drop_pre_birth_suggestions(db: DB) -> dict:
    """Reset suggested faces that violate person birth-date constraints.

    For each person in PERSON_MIN_DATES, any face with status='suggested'
    pointing to that person on a photo whose taken_at is BEFORE the birth date is
    reset to status='unconfirmed' with person_tag_id cleared.
    """
    from sqlalchemy import text as _sql

    person_min_dates = await _resolve_person_min_dates(db)
    if not person_min_dates:
        return {"cleared": 0, "reason": "No person_min_dates configured"}

    total_cleared = 0
    for ptid, min_date in person_min_dates.items():
        result = await db.execute(_sql(
            "UPDATE faces SET status = 'unconfirmed', person_tag_id = NULL, best_match_score = NULL "
            "FROM photos "
            "WHERE faces.photo_id = photos.id "
            "  AND faces.status = 'suggested' "
            "  AND faces.person_tag_id = :ptid "
            "  AND photos.taken_at IS NOT NULL "
            "  AND photos.taken_at::date < :min_date"
        ), {"ptid": ptid, "min_date": min_date})
        total_cleared += result.rowcount

    await db.commit()
    return {"cleared": total_cleared}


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
        from sqlalchemy import or_
        clauses.append(or_(Face.w < s.min_face_px, Face.h < s.min_face_px))
    if s.min_blur_score and s.min_blur_score > 0:
        clauses.append(
            (Face.blur_score.is_not(None)) & (Face.blur_score < s.min_blur_score)
        )

    if not clauses:
        return {"archived": 0, "reason": "No quality gates configured"}

    from sqlalchemy import or_ as _or
    combined = clauses[0]
    for c in clauses[1:]:
        combined = _or(combined, c)

    result = await db.execute(
        update(Face)
        .where(Face.status.in_(["unconfirmed", "suggested"]))
        .where(combined)
        .values(status="ignored", person_tag_id=None)
    )
    await db.commit()
    return {
        "archived": result.rowcount,
        "min_det_score": s.min_det_score,
        "min_face_px": s.min_face_px,
    }


@router.post("/auto-confirm-incremental")
async def auto_confirm_incremental(db: DB) -> dict:
    """Kick off an incremental auto-confirm sweep using the last completed sweep's start time.

    Looks up the most recent completed 'auto_confirm' task to find the cutoff,
    then only processes faces created after that timestamp. Falls back to a full
    sweep if no prior run exists.
    """
    from datetime import datetime
    from sqlalchemy import text as _sql
    from fernkam.task_manager import task_manager
    from fernkam.db.session import async_session_factory as _session_factory

    last_row = (await db.execute(_sql(
        "SELECT completed_at FROM tasks WHERE task_type = 'auto_confirm' AND status = 'completed' "
        "ORDER BY completed_at DESC LIMIT 1"
    ))).fetchone()
    since_dt: Optional[datetime] = last_row[0] if last_row else None

    mode = f"since {since_dt.isoformat()}" if since_dt else "full (no prior run)"
    task_id = await task_manager.create_task("auto_confirm", f"Incremental sweep ({mode})…")

    async def _run() -> None:
        async with _session_factory() as bg_db:
            try:
                pass_num = 0
                totals = {"confirmed": 0, "ignored": 0, "suggested": 0, "scored": 0}
                while True:
                    pass_num += 1
                    r = await _auto_confirm_sweep(bg_db, since_dt=since_dt)
                    for k in totals:
                        totals[k] = r.get(k, 0) + (0 if k == "suggested" else totals[k])
                    await task_manager.update_task(
                        task_id,
                        message=f"Pass {pass_num}: +{r['confirmed']} confirmed, +{r['ignored']} ignored",
                        progress={"pass": pass_num, **totals},
                    )
                    if r["confirmed"] == 0:
                        break
                await task_manager.update_task(
                    task_id, status="completed",
                    message=(
                        f"Done ({pass_num} pass{'es' if pass_num > 1 else ''}): "
                        f"{totals['confirmed']} confirmed, {totals['suggested']} queued"
                    ),
                )
            except Exception as exc:
                await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started", "since": since_dt.isoformat() if since_dt else None}


