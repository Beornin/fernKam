"""Maintenance › Rebuild: redo the chosen kinds of data for one folder or the whole
library. One task runs the existing jobs one after another, each with redo on, and
waits for each to finish; Cancel stops the job that is running and the rest."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body, HTTPException
from sqlalchemy import func, select

from fernkam import indexing
from fernkam.background import spawn
from fernkam.api.deps import DB
from fernkam.db.models.photos import Photo
from fernkam.services.photo_query import in_album, rel_album

router = APIRouter()

# Run order: files first (new photos join in), metadata before what reads it (GPS for
# places, file names for stacks), search vectors before the tag models that learn from them.
STEPS = {
    "files": "Files",
    "metadata": "Metadata",
    "hashes": "Fingerprints",
    "thumbnails": "Thumbnails",
    "vectors": "Search vectors",
    "faces": "Faces",
    "crops": "Face crops",
    "matching": "Face matching",
    "tags": "Tag models",
    "places": "Place names",
    "durations": "Video lengths",
    "stacks": "Stacks",
}


async def _start(step: str, db, folder: str, redo_faces: bool = False) -> tuple[str | None, str]:
    """Start one step's job: (its task id, or None when it had nothing to do or ran here; message)."""
    from . import admin, library, metadata

    if step == "files":
        return await library.start_library_scan(folder or None), ""
    if step == "metadata":
        r = await metadata.refresh_metadata_from_files(db, album_path=folder or None, photo_ids=None)
    elif step == "hashes":
        from fernkam.api.routers.dedup import compute_missing_hashes
        r = await compute_missing_hashes(limit=0, album_path=folder, redo=True)
    elif step == "thumbnails":
        r = await admin.backfill_thumbnails(db, album_path=folder, redo=True)
    elif step == "vectors":
        from fernkam.api.routers.semantic import embed_photos
        r = await embed_photos(db, album_path=folder or None, redo=True)
    elif step == "faces":   # photos not scanned yet; a second look at the scanned ones finds next to nothing
        r = await library.scan_faces(db, library.ScanFacesRequest(album_path=folder or None, redo=redo_faces))
    elif step == "crops":
        r = await admin.backfill_crops(db, album_path=folder, redo=True)
    elif step == "matching":
        from fernkam.api.routers.faces._helpers import _rebuild_person_centroids
        from fernkam.api.routers.faces.suggestions import auto_confirm_all_faces
        await _rebuild_person_centroids(db)
        r = await auto_confirm_all_faces(since=None)
    elif step == "tags":
        from fernkam.api.routers.tag_review import train_all
        r = await train_all(db, check=False)
    elif step == "places":
        from fernkam.api.routers.geocode import run_geocoding
        r = await run_geocoding(limit=0, force=True, album_path=folder)
    elif step == "durations":
        r = await library.backfill_video_duration(db, album_path=folder, redo=True)
    else:  # stacks: a few seconds, no task of its own
        from fernkam.services.stacks import detect_stacks
        s = await detect_stacks(db, album_path=folder or None)
        return None, (f"{s['stacks_created']} new, {s['stacks_updated']} updated, "
                      f"{s['stacks_removed']} removed")
    return r.get("task_id"), r.get("message", "")


@router.get("/indexing-threads")
async def get_indexing_threads() -> dict:
    """How many photos indexing works on at once, and the most this computer has threads for."""
    return {"threads": indexing.limit(), "max": indexing.CPUS}


@router.post("/indexing-threads")
async def set_indexing_threads(db: DB, threads: int = Body(..., embed=True, ge=1)) -> dict:
    """Saved, and applied at once to every job running."""
    return {"threads": await indexing.save(db, threads), "max": indexing.CPUS}


@router.post("/rebuild")
async def rebuild(db: DB, steps: list[str] = Body(...), album_path: str = Body(""),
                  redo_faces: bool = Body(False)) -> dict:
    from fernkam.task_manager import task_manager

    todo = [s for s in STEPS if s in steps]
    if not todo:
        raise HTTPException(400, "Tick at least one thing to rebuild")
    folder = rel_album(album_path)
    if album_path.strip() and not folder:   # the library root typed in: no hours-long job unconfirmed
        raise HTTPException(400, "That is the whole library: leave the folder blank to rebuild everything")
    if folder and not (await db.execute(select(func.count()).select_from(Photo).where(
            Photo.status == 1, in_album(Photo.album_path, folder)))).scalar():
        raise HTTPException(400, f"No photos in {folder}")
    where = folder or "the whole library"
    task_id = await task_manager.create_task("rebuild", f"Rebuild of {where}: starting…")

    async def run() -> None:
        from fernkam.db.session import async_session_factory

        results, step = [], todo[0]
        try:
            for i, step in enumerate(todo, 1):
                if (t := await task_manager.get_task(task_id)) and t.status == "cancelled":
                    return
                await task_manager.update_task(
                    task_id, message=f"Rebuild of {where}: {i} of {len(todo)}, {STEPS[step]}…",
                    progress={"done": i - 1, "total": len(todo)})
                async with async_session_factory() as sdb:
                    sub, msg = await _start(step, sdb, folder, redo_faces)
                while sub:   # wait for the job, handing a Cancel on to it
                    await asyncio.sleep(2)
                    if (t := await task_manager.get_task(task_id)) and t.status == "cancelled":
                        await task_manager.cancel_task(sub)
                        return
                    s = await task_manager.get_task(sub)
                    if not s or s.status not in ("running", "pending"):
                        msg = s.message if s else msg
                        break
                results.append(f"{STEPS[step]}: {msg}")
            await task_manager.update_task(task_id, status="completed",
                                           message=f"Rebuilt {where}. " + " · ".join(results),
                                           progress={"done": len(todo), "total": len(todo)})
        except Exception as exc:  # noqa: BLE001 — a job that couldn't start (another one running)
            await task_manager.update_task(task_id, status="failed",
                                           message=f"Rebuild stopped at {STEPS[step]}: {exc}")

    spawn(run(), name=f"fernkam-rebuild-{task_id}")
    return {"task_id": task_id, "steps": todo}
