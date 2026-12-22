"""Maintenance › Rebuild calls each existing job directly, not through FastAPI, so every
Query()/Body() parameter must get a real value: a default left in place would arrive as a
FastAPI object and break the job. Each job is swapped for a stand-in that checks its
arguments, and every step is started once. No database.

Run directly: python backend/tests/test_rebuild.py
"""
import asyncio
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fernkam.api.routers import dedup, geocode, semantic, tag_review
from fernkam.api.routers.faces import _helpers as faces_helpers, suggestions
from fernkam.api.routers.sync import admin, library, metadata, rebuild
from fernkam.services import stacks

JOBS = [(library, "start_library_scan"), (metadata, "refresh_metadata_from_files"),
        (dedup, "compute_missing_hashes"), (admin, "backfill_thumbnails"),
        (semantic, "embed_photos"), (library, "scan_faces"), (admin, "backfill_crops"),
        (faces_helpers, "_rebuild_person_centroids"), (suggestions, "auto_confirm_all_faces"),
        (tag_review, "train_all"), (geocode, "run_geocoding"),
        (library, "backfill_video_duration"), (stacks, "detect_stacks")]


def test_every_step_passes_real_values() -> None:
    called = []

    def stand_in(name, real):
        sig = inspect.signature(real)

        async def job(*a, **k):
            b = sig.bind(*a, **k)
            b.apply_defaults()
            left = [n for n, v in b.arguments.items() if type(v).__module__.startswith("fastapi")]
            assert not left, f"{name}: {left} left at the FastAPI default"
            called.append(name)
            if name == "detect_stacks":
                return {"stacks_created": 0, "stacks_updated": 0, "stacks_removed": 0}
            return "task" if name == "start_library_scan" else {"task_id": None, "message": ""}
        return job

    saved = [(m, n, getattr(m, n)) for m, n in JOBS]
    try:
        for m, n, real in saved:
            setattr(m, n, stand_in(n, real))
        for step in rebuild.STEPS:
            asyncio.run(rebuild._start(step, object(), "Some/Folder"))
    finally:
        for m, n, real in saved:
            setattr(m, n, real)
    assert sorted(called) == sorted(n for _, n in JOBS), called


def test_faces_scan_new_photos_unless_asked() -> None:
    """Rebuild's Faces step looks at photos not scanned yet; "scan again" is the user's tick."""
    seen = []

    async def scan(db, req):
        seen.append(req.redo)
        return {"task_id": None, "message": ""}

    real = library.scan_faces
    library.scan_faces = scan
    try:
        asyncio.run(rebuild._start("faces", object(), "Some/Folder"))
        asyncio.run(rebuild._start("faces", object(), "Some/Folder", True))
    finally:
        library.scan_faces = real
    assert seen == [False, True], seen
    assert inspect.signature(rebuild.rebuild).parameters["redo_faces"].default.default is False


def test_pasted_disk_path_is_a_folder() -> None:
    from fernkam.config import get_settings
    from fernkam.services.photo_query import rel_album
    root = get_settings().library_root.replace("/", "\\")
    assert rel_album(root + "\\Portfolio\\Birds\\") == "Portfolio/Birds"
    assert rel_album(root.lower() + "\\Portfolio") == "Portfolio"
    assert rel_album("/Portfolio/Birds/") == "Portfolio/Birds"
    assert rel_album(root) == ""


if __name__ == "__main__":
    test_every_step_passes_real_values()
    test_faces_scan_new_photos_unless_asked()
    test_pasted_disk_path_is_a_folder()
    print("ok")
