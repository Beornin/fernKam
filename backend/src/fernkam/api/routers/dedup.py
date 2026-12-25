"""Duplicate detection: identical files (sha256), and pictures that only look the same (another
size, name, format or date; cropped, brightened or screenshotted: services/lookalikes.py)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, text, update as sa_update

from fernkam.background import spawn
from fernkam.sql_util import in_ids
from fernkam.api.deps import DB
from fernkam.config import get_settings
from fernkam.db.models.photos import Photo
from fernkam.services.photo_query import in_album

logger = logging.getLogger(__name__)
router = APIRouter()


# ── helpers ──────────────────────────────────────────────────────────────────

def _sha256_file(path: str) -> Optional[str]:
    """Compute SHA-256 of a file; return None on any error."""
    from fernkam import indexing
    try:
        h = hashlib.sha256()
        with indexing.disk(path), open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception as exc:
        logger.debug("sha256 failed for %s: %s", path, exc)
        return None


def _dedup_tier(album_path: str) -> int:
    """Folder-priority tier for auto-clean: 0 = staging (delete first),
    1 = the default chronological archive, 2 = any manually-organized
    (special-event) folder — always outranks the other two."""
    settings = get_settings()
    ap = (album_path or "").lstrip("/")
    staging = [s.strip() for s in settings.dedup_staging_folders.split(",") if s.strip()]
    for prefix in staging:
        if ap == prefix or ap.startswith(prefix + "/"):
            return 0
    archive = settings.dedup_archive_folder.strip()
    if archive and (ap == archive or ap.startswith(archive + "/")):
        return 1
    return 2


# ── background hash computation ───────────────────────────────────────────────

def _changed(root: str, rows: list) -> list:
    """Of these rows, the ones whose file has no fingerprint, or no longer has the modified time
    fernKam recorded when it last read it. The rest are current: the scan and the metadata
    refresh hash a file when its modified time moves, and so does a write-back."""
    from fernkam.importers.filesystem import MTIME_SLACK_SECONDS

    out = []
    for r in rows:
        try:
            same = bool(r.sha256 and r.file_modified_at_sync and abs(
                os.stat(Path(root) / r.album_path.lstrip("/") / r.filename).st_mtime
                - r.file_modified_at_sync.timestamp()) <= MTIME_SLACK_SECONDS)
        except OSError:
            same = False
        if not same:
            out.append(r)
    return out


@router.post("/compute-hashes", response_model=dict)
async def compute_missing_hashes(
    limit: int = Query(0, ge=0, description="Max photos to hash (0 = all)"),
    album_path: str = Query("", description="Only this folder and the folders in it"),
    redo: bool = Query(False, description="Hash photos that already have one again, if their file changed"),
) -> dict:
    """Background task: compute sha256 for photos where it is NULL (with redo, also those whose
    file changed since fernKam last read it).

    Returns a task_id immediately; poll /api/sync/tasks/<task_id> for progress.
    Typical throughput: 300–1000 files/s on SSD depending on file size.
    """
    import time

    from fernkam import indexing
    from fernkam.task_manager import task_manager
    from fernkam.db.session import async_session_factory as _factory

    task_id = await task_manager.create_task(
        "compute_hashes",
        "Computing sha256 hashes for unprocessed photos…",
    )

    async def _run() -> None:
        done = 0
        errors = 0
        skipped = 0
        try:
            async with _factory() as bg_db:
                q = (
                    select(Photo.id, Photo.album_path, Photo.filename, Photo.sha256, Photo.file_modified_at_sync)
                    .where(Photo.status == 1)
                    .where(in_album(Photo.album_path, album_path))
                    .order_by(Photo.id)
                )
                if not redo:
                    q = q.where(Photo.sha256.is_(None))
                if limit:
                    q = q.limit(limit)
                rows = (await bg_db.execute(q)).fetchall()
                lib_root = get_settings().library_root
                loop = asyncio.get_running_loop()

                async def cancelled() -> bool:
                    return bool((t := await task_manager.get_task(task_id)) and t.status == "cancelled")

                if redo:   # reading every byte again is hours; a stat per file says which need it
                    everything = len(rows)

                    async def check(chunk: list) -> list:
                        return await loop.run_in_executor(indexing.POOL, _changed, lib_root, chunk)

                    async def checked(n: int) -> bool:
                        await task_manager.update_task(
                            task_id, message=f"Checking which of {everything:,} files changed… {n * 500:,}")
                        return await cancelled()

                    parts = await indexing.run_all([rows[i:i + 500] for i in range(0, everything, 500)], check, checked)
                    if await cancelled():
                        return
                    rows = sorted((r for part in parts for r in part), key=lambda r: r.id)
                    skipped = everything - len(rows)
                total = len(rows)

                last = time.monotonic()
                for r in rows:
                    full = str(Path(lib_root) / r.album_path.lstrip("/") / r.filename)
                    digest = await loop.run_in_executor(indexing.POOL, _sha256_file, full)
                    if digest:
                        await bg_db.execute(
                            text("UPDATE photos SET sha256 = :h WHERE id = :id"),
                            {"h": digest, "id": r.id},
                        )
                        done += 1
                    else:
                        errors += 1

                    if time.monotonic() - last >= 2:   # a few big videos can take minutes
                        last = time.monotonic()
                        await bg_db.commit()
                        await task_manager.update_task(
                            task_id,
                            message=f"Hashed {done}/{total} ({errors} errors)…",
                            progress={"done": done, "errors": errors, "total": total},
                        )
                        if await cancelled():
                            break

                await bg_db.commit()
                await task_manager.update_task(
                    task_id,
                    status="completed",
                    message=f"Done: {done} hashed, {errors} errors (of {total} total)"
                            + (f"; {skipped:,} unchanged kept" if skipped else ""),
                    progress={"done": done, "errors": errors, "total": total, "skipped": skipped},
                )
        except Exception as exc:
            await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started"}


# ── duplicate listing ─────────────────────────────────────────────────────────

@router.get("/groups", response_model=dict)
async def list_duplicate_groups(
    db: DB,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    min_count: int = Query(2, ge=2),
) -> dict:
    """Return groups of photos that share the same sha256 (exact duplicates).

    Each group contains all Photo ids with that hash, sorted by imported_at so
    the "original" (oldest import) is first.
    """
    offset = (page - 1) * page_size

    # Single GROUP BY pass instead of two — the previous version scanned/grouped
    # the whole photos table twice per request (once for the total group count,
    # once more for the page of rows). COUNT(*) OVER() gets both from one scan.
    page_result = (await db.execute(text("""
        WITH dup_groups AS (
            SELECT sha256, COUNT(*) AS cnt
            FROM photos
            WHERE sha256 IS NOT NULL AND status = 1
            GROUP BY sha256
            HAVING COUNT(*) >= :min_count
        )
        SELECT sha256, cnt, COUNT(*) OVER() AS total_groups
        FROM dup_groups
        ORDER BY cnt DESC, sha256
        LIMIT :lim OFFSET :off
    """), {"min_count": min_count, "lim": page_size, "off": offset})).fetchall()

    groups_rows = [(r.sha256, r.cnt) for r in page_result]
    total_groups = page_result[0].total_groups if page_result else 0
    # COUNT(*) OVER() reflects only this page's window when the page is empty
    # (e.g. requesting an offset past the end) — fall back to a real count.
    if not page_result and offset > 0:
        total_groups = (await db.execute(text("""
            SELECT COUNT(*) FROM (
                SELECT sha256 FROM photos
                WHERE sha256 IS NOT NULL AND status = 1
                GROUP BY sha256 HAVING COUNT(*) >= :min_count
            ) g
        """), {"min_count": min_count})).scalar_one()

    # Single batched fetch for every group on this page instead of one SELECT
    # per group (was up to `page_size` round-trips per request).
    shas = [sha for sha, _cnt in groups_rows]
    by_sha: dict[str, list] = {}
    if shas:
        photo_rows = (await db.execute(
            select(Photo.sha256, Photo.id, Photo.filename, Photo.album_path,
                   Photo.taken_at, Photo.file_size, Photo.media_type)
            .where(in_ids(Photo.sha256, shas))
            .where(Photo.status == 1)
            .order_by(Photo.sha256, Photo.imported_at.asc())
        )).fetchall()
        for r in photo_rows:
            by_sha.setdefault(r.sha256, []).append(r)

    groups = []
    for sha, cnt in groups_rows:
        # Highest folder-priority tier first (matches the auto-clean "keep"
        # choice). Python's sort is stable, and the SQL query above already
        # ordered by imported_at ascending, so that stays the tie-break
        # within a tier — the "keep" marker in the manual list now agrees
        # with what Auto-Clean would actually do.
        photos_sorted = sorted(by_sha.get(sha, []), key=lambda r: -_dedup_tier(r.album_path))
        groups.append({
            "sha256": sha,
            "count": cnt,
            "photos": [
                {
                    "id": r.id,
                    "filename": r.filename,
                    "album_path": r.album_path,
                    "taken_at": r.taken_at.isoformat() if r.taken_at else None,
                    "file_size": r.file_size,
                    "media_type": r.media_type,
                    "tier": _dedup_tier(r.album_path),
                }
                for r in photos_sorted
            ],
        })

    return {
        "total_groups": total_groups,
        "page": page,
        "page_size": page_size,
        "groups": groups,
    }


@router.get("/stats", response_model=dict)
async def dedup_stats(db: DB) -> dict:
    """Summary: how many photos have sha256, how many duplicates exist."""
    row = (await db.execute(text("""
        SELECT
            COUNT(*) FILTER (WHERE sha256 IS NOT NULL) AS hashed,
            COUNT(*) FILTER (WHERE sha256 IS NULL)     AS unhashed,
            COUNT(*) AS total
        FROM photos WHERE status = 1
    """))).fetchone()

    dup_row = (await db.execute(text("""
        SELECT COUNT(*) FROM (
            SELECT sha256 FROM photos WHERE sha256 IS NOT NULL AND status = 1
            GROUP BY sha256 HAVING COUNT(*) > 1
        ) g
    """))).scalar_one()

    wasted_row = (await db.execute(text("""
        SELECT COALESCE(SUM(extra_size), 0) FROM (
            SELECT sha256, (COUNT(*) - 1) * MAX(file_size) AS extra_size
            FROM photos WHERE sha256 IS NOT NULL AND status = 1
            GROUP BY sha256 HAVING COUNT(*) > 1
        ) g
    """))).scalar_one()

    return {
        "hashed": row.hashed,
        "unhashed": row.unhashed,
        "total": row.total,
        "duplicate_groups": dup_row,
        "wasted_bytes": int(wasted_row or 0),
        "staging_folders": get_settings().prep_folders,
    }


# ── pictures that only look the same ────────────────────────────────────────
# services/lookalikes.py does the comparing. Here: the task, what each view shows, and the bin.

View = Literal["staging", "incoming", "library"]


def _side(view: str, kept: bool, album_path: str) -> bool:
    """Does a photo in this folder belong in this view, as the one kept or as a copy?"""
    staged = get_settings().is_prep(album_path)
    if view == "incoming":
        return staged != kept   # the one kept is filed, the copies are in staging
    return staged == (view == "staging")


async def _scan_staging(say, cancelled) -> bool:
    """Catalogue what was just dropped into the staging folders. False if cancelled."""
    from fernkam.api.routers.sync.library import start_library_scan
    from fernkam.task_manager import TaskConflict, task_manager

    for folder in get_settings().prep_folders:
        if not (Path(get_settings().library_root) / folder).is_dir():
            continue
        await say(f"Reading {folder} for new files…", 0, 0)
        while True:
            try:
                scan_id = await start_library_scan(folder, f"Scanning {folder} before looking for copies")
                break
            except TaskConflict:   # another job is changing files: wait for it
                if await cancelled():
                    return False
                await asyncio.sleep(3)
        while (scan := await task_manager.get_task(scan_id)) and scan.status == "running":
            if await cancelled():
                return False
            await asyncio.sleep(1)
        if scan and scan.status != "completed":   # carrying on would call unread files "no copies"
            raise RuntimeError(f"Reading {folder} didn't finish ({scan.status}). Try again.")
    return True


@router.post("/visual/check", response_model=dict)
async def visual_check(what: Literal["staging", "library"] = Query(...)) -> dict:
    """Background task. "staging" reads the staging folders for new files, then looks for copies
    inside them and against everything else; "library" looks for copies among everything else."""
    from fernkam.db.session import async_session_factory as _factory
    from fernkam.services import lookalikes
    from fernkam.task_manager import task_manager

    if any(t.task_type == "visual_duplicates" for t in await task_manager.get_running_tasks()):
        raise HTTPException(409, "A check for copies is already running.")
    task_id = await task_manager.create_task("visual_duplicates", "Looking for copies…")

    async def cancelled() -> bool:
        return bool((t := await task_manager.get_task(task_id)) and t.status == "cancelled")

    async def say(message: str, done: int, total: int) -> None:
        await task_manager.update_task(task_id, message=message, progress={"done": done, "total": total})

    async def _run() -> None:
        try:
            if what == "staging" and not await _scan_staging(say, cancelled):
                return
            found = await lookalikes.check(_factory, what, say, cancelled)
            if found is None:
                return
            lookalikes.save(found)
            await task_manager.update_task(
                task_id, status="completed",
                message="Copies found: " + ", ".join(
                    f"{sum(len(g['extras']) for g in v['groups']):,} ({name})" for name, v in found.items()))
        except Exception as exc:
            logger.exception("looking for copies failed")
            await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started"}


@router.get("/visual", response_model=dict)
async def visual_results(db: DB, view: View = Query(...)) -> dict:
    """The last check's groups for one view, without what has since been binned or moved away."""
    from fernkam.services import lookalikes

    data = lookalikes.load().get(view)
    if not data:
        return {"view": view, "checked_at": None, "checked": 0, "groups": []}
    ids = [i for g in data["groups"] for i in (g["keep"], *(e[0] for e in g["extras"]))]
    rows = {r.id: {"id": r.id, "filename": r.filename, "album_path": r.album_path,
                   "taken_at": r.taken_at.isoformat() if r.taken_at else None,
                   "file_size": r.file_size, "width": r.width, "height": r.height,
                   "media_type": r.media_type}
            for r in await db.execute(
                select(Photo.id, Photo.filename, Photo.album_path, Photo.taken_at,
                       Photo.file_size, Photo.width, Photo.height, Photo.media_type)
                .where(in_ids(Photo.id, ids), Photo.status == 1))}
    groups = []
    for g in data["groups"]:
        keep = rows.get(g["keep"])
        extras = [{**rows[i], "kind": kind, "why": why, "score": score}
                  for i, kind, why, score in g["extras"]
                  if i in rows and _side(view, False, rows[i]["album_path"])]
        if keep and extras and _side(view, True, keep["album_path"]):
            groups.append({"keep": keep, "extras": extras})
    # groups with a sure copy first, then by where the kept one is
    groups.sort(key=lambda g: (all(e["kind"] == "check" for e in g["extras"]),
                               g["keep"]["album_path"], g["keep"]["filename"]))
    return {"view": view, "checked_at": data["checked_at"], "checked": data["checked"], "groups": groups}


class Copies(BaseModel):
    view: View
    ids: list[int] = Field(min_length=1)


@router.post("/visual/trash", response_model=dict)
async def visual_trash(req: Copies, db: DB) -> dict:
    """Move chosen copies from the last check to the Recycle Bin, as a background task. Every group
    keeps at least one, `incoming` only ever removes staging copies, and ratings and tags move to
    what stays."""
    from fernkam.db.session import async_session_factory as _factory
    from fernkam.services import lookalikes
    from fernkam.task_manager import task_manager
    from fernkam.thumbnails import photo_disk_path

    if not Path(get_settings().library_root).is_dir():
        raise HTTPException(409, "The library folder isn't available. Is its drive connected?")
    wanted = set(req.ids)
    found = (lookalikes.load().get(req.view) or {}).get("groups", [])
    touched = [m for g in found
               if wanted.intersection(m := [g["keep"], *(e[0] for e in g["extras"])])]
    ids = [i for members in touched for i in members]
    if wanted - set(ids):
        raise HTTPException(400, "Those aren't copies from the last check. Check again.")
    rows = {r.id: r for r in await db.execute(
        select(Photo.id, Photo.album_path, Photo.filename, Photo.rating, Photo.color_label,
               Photo.title, Photo.caption).where(in_ids(Photo.id, ids), Photo.status == 1))}
    if not all(i in rows and _side(req.view, False, rows[i].album_path) for i in wanted):
        raise HTTPException(400, "Some of those have moved or gone since the check. Check again.")
    tags = await _tags_of(db, ids)
    groups = []
    for members in touched:
        keeper = rows.get(members[0])
        if not keeper or not _side(req.view, True, keeper.album_path):
            raise HTTPException(400, "A picture that was to be kept has moved or gone. Check again.")
        stays = [rows[i] for i in members if i in rows and i not in wanted
                 and photo_disk_path(rows[i].album_path, rows[i].filename).exists()]
        if not stays:
            raise HTTPException(400, "Keep at least one picture of every group.")
        if stays[0].id == keeper.id:
            stays = [keeper]   # ratings and tags go to the one kept
        doomed = [rows[i] for i in members if i in wanted]
        groups.append({"keep": [{"id": p.id} for p in stays], "delete": [{"id": p.id} for p in doomed],
                       "merge": _merged(stays, doomed, tags)})

    task_id = await task_manager.create_task(
        "dedup_trash", f"Moving {len(wanted):,} copies to the Recycle Bin…")

    async def _run() -> None:
        try:
            async with _factory() as bg_db:
                await _bin_copies(bg_db, groups, task_id)
        except Exception as exc:
            logger.exception("moving copies to the Recycle Bin failed")
            await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started"}


# ── removing copies (shared with auto-clean) ────────────────────────────────

async def _tags_of(db, ids: list[int]) -> dict[int, dict[int, str]]:
    """{photo id: {tag id: tag name}}"""
    tags: dict[int, dict[int, str]] = {}
    if ids:
        for r in await db.execute(text(
                "SELECT pt.photo_id, t.id, t.name FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id "
                "WHERE pt.photo_id = ANY(:ids)"), {"ids": ids}):
            tags.setdefault(r.photo_id, {})[r.id] = r.name
    return tags


def _merged(keepers: list, doomed: list, tags: dict[int, dict[int, str]]) -> dict:
    """Metadata to put on every surviving copy before deleting — never silently lose a
    rating/label/tag because it landed on the copy that goes."""
    everyone = keepers + doomed
    theirs = {tag: name for p in everyone for tag, name in tags.get(p.id, {}).items()}
    return {
        "rating": max(p.rating for p in everyone),
        "color_label": next((p.color_label for p in everyone if p.color_label), None),
        "title": next((p.title for p in everyone if p.title), None),
        "caption": next((p.caption for p in everyone if p.caption), None),
        "tags": sorted(theirs.values()),
        "tag_ids": sorted(theirs),
    }


async def _bin_copies(bg_db, groups: list[dict], task_id: str) -> None:
    """Merge each group's metadata onto what stays, then move the rest to the Recycle Bin and
    finish the task. A group is {"keep": [{"id"}], "delete": [{"id"}], "merge": _merged(...)}."""
    from fernkam.task_manager import task_manager
    from fernkam.thumbnails import photo_disk_path

    total = sum(len(g["delete"]) for g in groups)
    deleted = merged_photos = errors = freed_bytes = 0

    # ── Phase 1: merge metadata onto survivors (batched) ──
    for group in groups:
        keep_ids = [k["id"] for k in group["keep"]]
        if not keep_ids:
            continue
        merge = group["merge"]
        upd: dict = {}
        if merge["rating"] is not None:
            upd["rating"] = merge["rating"]
        if merge["color_label"]:
            upd["color_label"] = merge["color_label"]
        if merge["title"]:
            upd["title"] = merge["title"]
        if merge["caption"]:
            upd["caption"] = merge["caption"]
        if upd:
            await bg_db.execute(
                sa_update(Photo).where(in_ids(Photo.id, keep_ids)).values(**upd)
            )
            merged_photos += len(keep_ids)

    tag_pairs = [{"pid": k["id"], "tid": tag}
                 for g in groups for k in g["keep"] for tag in g["merge"]["tag_ids"]]
    if tag_pairs:
        await bg_db.execute(text(
            "INSERT INTO photo_tags (photo_id, tag_id) VALUES (:pid, :tid) ON CONFLICT DO NOTHING"
        ), tag_pairs)
    await bg_db.commit()

    # ── Phase 2: trash each redundant copy ──
    loop = asyncio.get_event_loop()
    touched_stacks: set[int] = set()
    for group in groups:
        for cand in group["delete"]:
            row = (await bg_db.execute(
                select(Photo).where(Photo.id == cand["id"])
            )).scalar_one_or_none()
            if not row:
                continue
            src = photo_disk_path(row.album_path, row.filename)
            try:
                if src.exists():
                    from send2trash import send2trash
                    await loop.run_in_executor(None, send2trash, str(src))
                await bg_db.execute(
                    sa_update(Photo).where(Photo.id == row.id).values(status=0)
                )
                await bg_db.commit()
                deleted += 1
                freed_bytes += row.file_size or 0
                if row.stack_id:
                    touched_stacks.add(row.stack_id)
            except Exception as exc:
                logger.warning("trash failed for %s: %s", src, exc)
                errors += 1

            if (deleted + errors) % 25 == 0:
                await task_manager.update_task(
                    task_id,
                    message=f"Cleaned {deleted}/{total} ({errors} errors)…",
                    progress={"done": deleted + errors, "total": total},
                )

    if touched_stacks:
        from fernkam.services.stacks import refresh_stacks
        await refresh_stacks(bg_db, list(touched_stacks))

    await task_manager.update_task(
        task_id, status="completed",
        message=(
            f"Done: {deleted} duplicate file(s) trashed, "
            f"{merged_photos} kept-copy update(s) applied, "
            f"{errors} errors ({freed_bytes:,} bytes freed)."
        ),
        progress={"done": deleted + errors, "total": total,
                  "deleted": deleted, "errors": errors, "freed_bytes": freed_bytes},
    )
    if deleted:
        from fernkam.api.routers.sync.library import bump_library_version
        bump_library_version()


# ── folder-priority auto-clean ──────────────────────────────────────────────
#
# A duplicate group only gets an auto-clean decision when its copies span
# *different* folder-priority tiers (see _dedup_tier). Within a group, every
# copy sitting in a lower tier than the group's highest tier present is a
# delete candidate — unless it's part of a photo stack, or it has confirmed
# face tags the surviving (kept) copies don't, in which case it's pulled out
# and surfaced as "skipped" for manual review instead. Groups where every
# copy shares the same tier are left alone entirely (no unambiguous winner).

async def _compute_auto_clean_plan(db) -> dict:
    """Read-only: derive the full auto-clean plan. Shared by the preview and
    apply endpoints so the two can never drift apart — apply re-derives this
    from scratch rather than trusting a client-supplied id list, so it can't
    go stale between when you reviewed it and when you confirmed it."""
    group_rows = (await db.execute(text("""
        SELECT sha256 FROM photos
        WHERE sha256 IS NOT NULL AND status = 1
        GROUP BY sha256 HAVING COUNT(*) >= 2
    """))).fetchall()
    shas = [r.sha256 for r in group_rows]
    if not shas:
        return {"groups": [], "skipped": [], "total_delete_count": 0, "total_reclaim_bytes": 0}

    photo_rows = (await db.execute(
        select(
            Photo.id, Photo.sha256, Photo.album_path, Photo.filename,
            Photo.file_size, Photo.media_type, Photo.rating, Photo.color_label,
            Photo.title, Photo.caption, Photo.stack_id,
        )
        .where(in_ids(Photo.sha256, shas))
        .where(Photo.status == 1)
        .order_by(Photo.sha256, Photo.imported_at.asc())
    )).fetchall()
    all_ids = [r.id for r in photo_rows]

    confirmed_face_counts: dict[int, int] = {}
    if all_ids:
        rows = (await db.execute(text("""
            SELECT photo_id, COUNT(*) FILTER (WHERE status = 'confirmed') AS confirmed_count
            FROM faces WHERE photo_id = ANY(:ids) GROUP BY photo_id
        """), {"ids": all_ids})).fetchall()
        confirmed_face_counts = {r.photo_id: r.confirmed_count for r in rows}

    tags = await _tags_of(db, all_ids)

    by_sha: dict[str, list] = {}
    for r in photo_rows:
        by_sha.setdefault(r.sha256, []).append(r)

    groups_out: list[dict] = []
    skipped_out: list[dict] = []
    total_delete = 0
    total_bytes = 0

    for sha, photos in by_sha.items():
        tiers = {p.id: _dedup_tier(p.album_path) for p in photos}
        max_tier = max(tiers.values())
        keepers = [p for p in photos if tiers[p.id] == max_tier]
        candidates = [p for p in photos if tiers[p.id] < max_tier]
        if not candidates:
            continue  # every copy is in the same tier — no unambiguous winner

        keeper_has_confirmed = any(confirmed_face_counts.get(k.id, 0) > 0 for k in keepers)

        delete_list = []
        for c in candidates:
            if c.stack_id is not None:
                skipped_out.append({
                    "id": c.id, "sha256": sha, "filename": c.filename,
                    "album_path": c.album_path, "media_type": c.media_type,
                    "reason": "part of a photo stack",
                })
                continue
            if confirmed_face_counts.get(c.id, 0) > 0 and not keeper_has_confirmed:
                skipped_out.append({
                    "id": c.id, "sha256": sha, "filename": c.filename,
                    "album_path": c.album_path, "media_type": c.media_type,
                    "reason": "has confirmed face tags the kept copy doesn't",
                })
                continue
            delete_list.append(c)

        if not delete_list:
            continue

        total_delete += len(delete_list)
        total_bytes += sum((c.file_size or 0) for c in delete_list)

        groups_out.append({
            "sha256": sha,
            "keep": [
                {"id": k.id, "filename": k.filename, "album_path": k.album_path,
                 "file_size": k.file_size, "media_type": k.media_type, "tier": max_tier}
                for k in keepers
            ],
            "delete": [
                {"id": c.id, "filename": c.filename, "album_path": c.album_path,
                 "file_size": c.file_size, "media_type": c.media_type, "tier": tiers[c.id]}
                for c in delete_list
            ],
            "merge": _merged(keepers, delete_list, tags),
        })

    return {
        "groups": groups_out,
        "skipped": skipped_out,
        "total_delete_count": total_delete,
        "total_reclaim_bytes": total_bytes,
    }


@router.get("/auto-clean/preview", response_model=dict)
async def auto_clean_preview(db: DB) -> dict:
    """Read-only preview of the folder-priority auto-clean plan — nothing is
    changed. Review this before calling /auto-clean/apply."""
    return await _compute_auto_clean_plan(db)


@router.post("/auto-clean/apply", response_model=dict)
async def auto_clean_apply() -> dict:
    """Re-derive the auto-clean plan and execute it: merge metadata onto
    surviving copies, then move every redundant copy to the Recycle Bin
    (same recoverable trash as the manual duplicate list).

    Runs as a background task — poll /api/sync/tasks/<task_id> for progress.
    """
    from fernkam.task_manager import task_manager
    from fernkam.db.session import async_session_factory as _factory

    task_id = await task_manager.create_task(
        "dedup_auto_clean", "Computing duplicate auto-clean plan…"
    )

    async def _run() -> None:
        try:
            async with _factory() as bg_db:
                plan = await _compute_auto_clean_plan(bg_db)
                if plan["total_delete_count"]:
                    await _bin_copies(bg_db, plan["groups"], task_id)
                else:
                    await task_manager.update_task(
                        task_id, status="completed",
                        message="Nothing to clean — no duplicate group currently matches the folder-priority rule.",
                        progress={"done": 0, "total": 0},
                    )
        except Exception as exc:
            logger.exception("auto-clean task failed")
            await task_manager.update_task(task_id, status="failed", message=str(exc))

    spawn(_run())
    return {"task_id": task_id, "status": "started"}
