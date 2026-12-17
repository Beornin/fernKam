"""Semantic search, tag propagation and visual near-duplicates (Roadmap phase 2).

All four features ride on one column — `photos.embedding_v`, the 512-d CLIP
vector — and one HNSW index. The text tower projects into the same space, so
"otter in snow" is just another vector to compare against.

Tag propagation deliberately *suggests* rather than writes: the library already
has 1,415 hand-curated tags across 55k photos, and that curation is the thing
worth protecting. It only learns from tags the user has approved on the Tag
Review page, the same rule as the per-tag models in tag_learning.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Body, HTTPException, Query
from sqlalchemy import text as _sql

from fernkam.background import spawn
from fernkam.api.deps import DB
from fernkam.services.photo_query import rel_album

logger = logging.getLogger(__name__)
router = APIRouter()

# Embedding reads the cached 480px thumbnail, not the original: CLIP crops to
# 224px anyway, so decoding a 100 MB RAW to feed it would be pure waste.
_THUMB_SIZE = "md"
_BATCH = 64


def load_photo_image(pid: int, album: str, fname: str, size: str = _THUMB_SIZE):
    """The picture an image model sees: the cached thumbnail, or one generated
    now for photos the thumbnail backfill never reached. A PIL image or None.
    Shared by CLIP and the extra Tag Review models (embed_index)."""
    import io
    from PIL import Image
    from fernkam.thumbnails import generate_thumbnail_bytes, photo_disk_path, read_thumbnail_from_disk

    data = read_thumbnail_from_disk(pid, size)
    if data is None:
        data = generate_thumbnail_bytes(photo_disk_path(album, fname), size)
    if not data:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img
    except Exception:
        return None


async def embed_rows(bdb, rows, on_progress=None, is_cancelled=None) -> tuple[int, int]:
    """CLIP-embed (id, album_path, filename) rows into photos.embedding_v.

    Shared by the Discover indexer and the end of each library scan (new and
    re-edited photos). Returns (embedded, skipped as unreadable). Commits per
    batch.
    """
    from fernkam import clip_embed as ce

    loop = asyncio.get_event_loop()
    ok = skipped = 0

    for start in range(0, len(rows), _BATCH):
        if is_cancelled and await is_cancelled():
            break
        chunk = rows[start:start + _BATCH]
        imgs = await loop.run_in_executor(None, lambda c=chunk: [load_photo_image(r[0], r[1], r[2]) for r in c])
        idx = [i for i, im in enumerate(imgs) if im is not None]
        skipped += len(chunk) - len(idx)
        if idx:
            vecs = await loop.run_in_executor(None, ce.embed_images, [imgs[i] for i in idx])
            params = [
                {"pid": chunk[i][0], "v": ce.to_pgvector(v)}
                for i, v in zip(idx, vecs) if v is not None
            ]
            if params:
                await bdb.execute(_sql(
                    "UPDATE photos SET embedding_v = CAST(:v AS vector),"
                    " embedded_at = now() WHERE id = :pid"
                ), params)
                await bdb.commit()
                ok += len(params)
        if on_progress:
            await on_progress(min(start + _BATCH, len(rows)), ok, skipped)
    return ok, skipped


# Discover's text search. Measured 2026-12-16 on 15 searches with known answers (scene
# folders, approved species): right photos in the top 100 went from 250 to 314 on scenes and
# 600 to 692 on wildlife against CLIP. Merging CLIP's or BioCLIP 2's ranking in lowered both.
SEARCH_MODEL = "siglip2_512"


async def _in_use(db, key: str) -> bool:
    """A model has vectors in the library, so the user indexed with it."""
    return bool((await db.execute(_sql(
        f"SELECT EXISTS (SELECT 1 FROM photo_embeddings WHERE model = '{key}')"))).scalar())


async def _search_key(db) -> str:
    """SigLIP 2 when it has its text part and vectors, else CLIP."""
    from fernkam import embed_models as em
    if em.text_installed(SEARCH_MODEL) and await _in_use(db, SEARCH_MODEL):
        return SEARCH_MODEL
    return "clip"


async def _index_keys(db) -> list[str]:
    """What an indexing run fills in: CLIP (downloaded on first use, as Tag Review's Models
    panel has always done through this endpoint), and every model the user has indexed with.
    Installing a new model is that panel's job."""
    from fernkam import embed_models as em
    return ["clip"] + [k for k in em.MODELS if em.installed(k) and await _in_use(db, k)]


def _label(key: str) -> str:
    from fernkam import embed_models as em
    return "CLIP" if key == "clip" else em.MODELS[key].label


@router.get("/status")
async def embed_status(db: DB) -> dict:
    """Photos indexed per model. The top-level numbers are for the model Discover searches with."""
    from fernkam import embed_index
    total = int((await db.execute(_sql(
        "SELECT count(*) FROM photos WHERE status = 1 AND media_type IN ('image', 'video')"))).scalar_one())
    counts = await embed_index.indexed_counts(db)
    keys = await _index_keys(db)
    models = [{"key": k, "label": _label(k), "indexed": counts.get(k, 0),
               "missing": max(0, total - counts.get(k, 0))} for k in keys]
    search = await _search_key(db)
    done = counts.get(search, 0)
    return {"embedded": done, "total": total, "remaining": max(0, total - done),
            "search_model": _label(search), "models": models}


@router.post("/embed")
async def embed_photos(
    db: DB,
    album_path: Optional[str] = Query(None, description="Only this folder and the folders in it"),
    redo: bool = Query(False, description="Index photos that already have vectors again"),
) -> dict:
    """Index photos for Discover and Tag Review with every model in use, in one task.
    Photos without vectors only, or with redo all of them (the scan already redoes photos
    whose picture changed). One cancellable task, one model after another."""
    from fernkam import embed_index, embed_models as em
    from fernkam.task_manager import fmt_eta, task_manager

    scope, params = "p.status = 1 AND p.media_type IN ('image', 'video')", {}
    if album_path:
        folder = album_path = rel_album(album_path)
        if not folder:   # the library root typed in: no hours-long job unconfirmed
            raise HTTPException(400, "That is the whole library: use Re-index everything")
        like = folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        scope += " AND (p.album_path = :ap OR p.album_path LIKE :ap_like)"
        params = {"ap": folder, "ap_like": like + "/%"}
    jobs = []
    for key in await _index_keys(db):
        missing = "" if redo else (
            " AND p.embedding_v IS NULL" if key == "clip" else
            f" AND NOT EXISTS (SELECT 1 FROM photo_embeddings e WHERE e.photo_id = p.id AND e.model = '{key}')")
        rows = [tuple(r) for r in (await db.execute(_sql(
            f"SELECT p.id, p.album_path, p.filename FROM photos p WHERE {scope}{missing} ORDER BY p.id"),
            params)).all()]
        if rows:
            jobs.append((key, rows))
    if not jobs:
        where = f" in {album_path.strip('/')}: no photos there, or" if album_path else ":"
        return {"task_id": None, "queued": 0, "message": f"Nothing to index{where} every photo has its vectors"}

    queued = sum(len(r) for _, r in jobs)
    task_id = await task_manager.create_task(
        "embed_photos", f"Queued {queued:,} photo indexings ({', '.join(_label(k) for k, _ in jobs)})…")

    async def _run() -> None:
        import time
        from fernkam.db.session import async_session_factory

        async def is_cancelled() -> bool:
            task = await task_manager.get_task(task_id)
            return bool(task and task.status == "cancelled")

        done_by, unreadable = [], 0
        try:
            async with async_session_factory() as bdb:
                for n, (key, rows) in enumerate(jobs, 1):
                    t0, total, label = time.time(), len(rows), _label(key)

                    async def on_progress(done: int, ok: int, skipped: int) -> None:
                        rate = done / max(time.time() - t0, 0.001)
                        await task_manager.update_task(
                            task_id,
                            message=f"Indexing with {label} ({n} of {len(jobs)})… {done:,}/{total:,} "
                                    f"· {rate:.0f}/s · ETA {fmt_eta(int((total - done) / max(rate, 0.001)))}",
                            progress={"done": done, "total": total, "ok": ok, "skipped": skipped})

                    if key == "clip":
                        ok, skipped = await embed_rows(bdb, rows, on_progress, is_cancelled)
                    else:
                        try:
                            ok, skipped = await embed_index.embed_photo_rows(bdb, key, rows, on_progress, is_cancelled)
                        finally:
                            em.release(key)   # give the GPU back, e.g. to the vision double-check
                    done_by.append(f"{label} {ok:,}")
                    unreadable = max(unreadable, skipped)
                    if await is_cancelled():
                        return
            await task_manager.update_task(
                task_id, status="completed",
                message=f"Indexed: {', '.join(done_by)}" + (f" ({unreadable} unreadable)" if unreadable else ""))
        except Exception as exc:  # noqa: BLE001
            logger.exception("embed task failed")
            await task_manager.update_task(task_id, status="failed", message=str(exc)[:500])

    spawn(_run(), name=f"fernkam-embed-{task_id}")
    return {"task_id": task_id, "queued": queued, "message": "running"}


@router.get("/search")
async def semantic_search(
    db: DB,
    q: str = Query(..., min_length=1),
    limit: int = Query(1000, ge=1, le=2000),
    min_score: float = Query(0.20, ge=0.0, le=1.0),
) -> dict:
    """Free-text -> photos, by what is in them, so it finds untagged photos too."""
    from fernkam import clip_embed as ce, embed_index, embed_models as em

    loop = asyncio.get_event_loop()
    key = await _search_key(db)
    if key == "clip":
        v = ce.to_pgvector(await loop.run_in_executor(None, ce.embed_text, q))
        col, src, typ, has = "p.embedding_v", "photos p", "vector", "p.embedding_v IS NOT NULL"
    else:
        v = embed_index.pgvec((await loop.run_in_executor(None, em.embed_text, key, [q]))[0])
        d = em.MODELS[key].dim
        col, typ = f"e.v::vector({d})", f"vector({d})"
        src = "photo_embeddings e JOIN photos p ON p.id = e.photo_id"
        has = f"e.model = '{key}'"   # in WHERE: the cast fails on another model's length
        # SigLIP 2's scores sit near 0.1 and don't compare across searches (nonsense text
        # scores like "wedding"), so it returns its best `limit` with no cut-off.
        min_score = -1.0
    # Every photo, not the HNSW index: the index returns at most hnsw.ef_search rows (40 by
    # default) and misses some true nearest. "kids with pumpkins" asked for 200, got 40, and the
    # photo wanted was 52nd (2026-12-16). A full pass over 125k vectors: 0.43 s CLIP, 0.55 s SigLIP 2.
    # ponytail: past ~1 s a search, go back to the index with tag_learning._hnsw_settings.
    await db.execute(_sql("SET LOCAL enable_indexscan = off"))
    rows = (await db.execute(_sql(f"""
        SELECT p.id, p.filename, p.album_path, p.taken_at, p.media_type, p.rating,
               1 - ({col} <=> CAST(:v AS {typ})) AS score
        FROM {src}
        WHERE {has} AND p.status = 1
        ORDER BY {col} <=> CAST(:v AS {typ})
        LIMIT :lim
    """), {"v": v, "lim": limit})).fetchall()
    out = [
        {"id": r[0], "filename": r[1], "album_path": r[2],
         "taken_at": r[3].isoformat() if r[3] else None,
         "media_type": r[4], "rating": r[5], "score": round(float(r[6]), 4)}
        for r in rows if float(r[6]) >= min_score
    ]
    return {"query": q, "count": len(out), "results": out, "model": _label(key)}


@router.get("/similar/{photo_id}")
async def similar_photos(
    db: DB,
    photo_id: int,
    limit: int = Query(50, ge=1, le=200),
    min_score: float = Query(0.80, ge=0.0, le=1.0),
) -> dict:
    """Visually similar photos — near-duplicates that sha256 cannot catch
    (re-exports, crops, different JPEG quality, resized copies)."""
    rows = (await db.execute(_sql("""
        WITH src AS (SELECT embedding_v FROM photos WHERE id = :pid AND embedding_v IS NOT NULL)
        SELECT p.id, p.filename, p.album_path, p.file_size, p.taken_at,
               1 - (p.embedding_v <=> src.embedding_v) AS score
        FROM photos p CROSS JOIN src
        WHERE p.embedding_v IS NOT NULL AND p.status = 1 AND p.id <> :pid
        ORDER BY p.embedding_v <=> src.embedding_v
        LIMIT :lim
    """), {"pid": photo_id, "lim": limit})).fetchall()
    if not rows:
        exists = (await db.execute(_sql(
            "SELECT embedding_v IS NOT NULL FROM photos WHERE id = :pid"
        ), {"pid": photo_id})).scalar()
        if exists is None:
            raise HTTPException(404, "Photo not found")
        if not exists:
            raise HTTPException(409, "Photo has no embedding yet — run /semantic/embed")
    return {
        "photo_id": photo_id,
        "results": [
            {"id": r[0], "filename": r[1], "album_path": r[2], "file_size": r[3],
             "taken_at": r[4].isoformat() if r[4] else None, "score": round(float(r[5]), 4)}
            for r in rows if float(r[5]) >= min_score
        ],
    }


@router.get("/suggest-tags/{photo_id}")
async def suggest_tags_for_photo(
    db: DB,
    photo_id: int,
    k: int = Query(20, ge=3, le=100),
    min_score: float = Query(0.75, ge=0.0, le=1.0),
    limit: int = Query(8, ge=1, le=30),
) -> dict:
    """Propose tags for one photo from its nearest already-tagged neighbours.

    This is the "actually smart" half of phase 2: it learns the existing
    taxonomy instead of imposing a generic label set. No second model — just a
    kNN query against the index built in 2.1, weighted by similarity so a very
    close neighbour outvotes several distant ones.
    """
    rows = (await db.execute(_sql("""
        WITH src AS (SELECT embedding_v FROM photos WHERE id = :pid AND embedding_v IS NOT NULL),
        nb AS (
            SELECT p.id, 1 - (p.embedding_v <=> src.embedding_v) AS score
            FROM photos p CROSS JOIN src
            WHERE p.embedding_v IS NOT NULL AND p.status = 1 AND p.id <> :pid
              AND EXISTS (SELECT 1 FROM photo_tags pt
                          WHERE pt.photo_id = p.id AND pt.verified_at IS NOT NULL)
            ORDER BY p.embedding_v <=> src.embedding_v
            LIMIT :k
        )
        SELECT t.id, t.name, t.path::text, SUM(nb.score) AS weight, COUNT(*) AS votes
        FROM nb
        JOIN photo_tags pt ON pt.photo_id = nb.id AND pt.verified_at IS NOT NULL
        JOIN tags t ON t.id = pt.tag_id AND NOT t.is_fact   -- who took it isn't what it shows
        WHERE nb.score >= :min_score
          AND NOT EXISTS (SELECT 1 FROM photo_tags mine
                          WHERE mine.photo_id = :pid AND mine.tag_id = t.id)
          AND NOT EXISTS (SELECT 1 FROM tag_rejections r
                          WHERE r.photo_id = :pid AND r.tag_id = t.id)
        GROUP BY t.id, t.name, t.path
        ORDER BY weight DESC
        LIMIT :lim
    """), {"pid": photo_id, "k": k, "min_score": min_score, "lim": limit})).fetchall()
    return {
        "photo_id": photo_id,
        "suggestions": [
            {"tag_id": r[0], "name": r[1], "path": r[2],
             "weight": round(float(r[3]), 3), "votes": int(r[4])}
            for r in rows
        ],
    }


@router.post("/apply-tags")
async def apply_suggested_tags(
    db: DB,
    photo_ids: list[int] = Body(...),
    tag_ids: list[int] = Body(...),
) -> dict:
    """Attach the accepted tags. Explicit, because suggestions stay suggestions
    until a human says otherwise; accepting one approves it (Tag Review)."""
    if not photo_ids or not tag_ids:
        return {"linked": 0}
    res = await db.execute(_sql("""
        INSERT INTO photo_tags (photo_id, tag_id, verified_at)
        SELECT p, t, now() FROM unnest(CAST(:pids AS int[])) p
        CROSS JOIN unnest(CAST(:tids AS int[])) t
        ON CONFLICT (photo_id, tag_id)
            DO UPDATE SET verified_at = COALESCE(photo_tags.verified_at, now())
    """), {"pids": photo_ids, "tids": tag_ids})
    for table in ("tag_suggestions", "tag_rejections"):
        await db.execute(_sql(
            f"DELETE FROM {table} WHERE photo_id = ANY(CAST(:pids AS int[])) "
            "AND tag_id = ANY(CAST(:tids AS int[]))"
        ), {"pids": photo_ids, "tids": tag_ids})
    await db.execute(_sql(
        "UPDATE photos SET file_sync_dirty = true WHERE id = ANY(CAST(:pids AS int[]))"
    ), {"pids": photo_ids})
    await db.commit()
    from fernkam import auto_write
    auto_write.queue(photo_ids)
    return {"linked": res.rowcount or 0}


@router.get("/suggest-tags-bulk")
async def suggest_tags_bulk(
    db: DB,
    album_path: str = Query(..., min_length=1),
    k: int = Query(20, ge=3, le=100),
    min_score: float = Query(0.75, ge=0.0, le=1.0),
    per_photo: int = Query(5, ge=1, le=20),
    limit: int = Query(300, ge=1, le=2000),
    untagged_only: bool = Query(True),
) -> dict:
    """Tag suggestions for a whole folder — Roadmap 3.3.

    Same kNN as /suggest-tags, run across every photo in a folder in one query
    instead of one round-trip per photo. Intended for freshly imported wildlife
    folders: the curated portfolio is the densest tagged region of the library,
    so new imports land near it and inherit its vocabulary.

    Returns per-photo suggestions plus a folder-level rollup, so an obvious
    subject for the whole shoot can be accepted in a single action.
    """
    tag_filter = (
        "AND NOT EXISTS (SELECT 1 FROM photo_tags pt WHERE pt.photo_id = p.id)"
        if untagged_only else ""
    )
    from fernkam.tag_learning import _hnsw_settings
    await _hnsw_settings(db, k)   # keep scanning past untagged neighbours: 41 votes, not 24, on a 2026-12 folder
    rows = (await db.execute(_sql(f"""
        WITH src AS (
            SELECT p.id, p.filename, p.embedding_v
            FROM photos p
            WHERE p.status = 1 AND p.embedding_v IS NOT NULL
              AND p.album_path LIKE :ap {tag_filter}
            ORDER BY p.id
            LIMIT :lim
        ),
        nb AS (
            SELECT s.id AS src_id, s.filename, n.id AS nb_id,
                   1 - (n.embedding_v <=> s.embedding_v) AS score
            FROM src s
            CROSS JOIN LATERAL (
                SELECT o.id, o.embedding_v FROM photos o
                WHERE o.embedding_v IS NOT NULL AND o.status = 1 AND o.id <> s.id
                  AND EXISTS (SELECT 1 FROM photo_tags pt
                              WHERE pt.photo_id = o.id AND pt.verified_at IS NOT NULL)
                ORDER BY o.embedding_v <=> s.embedding_v
                LIMIT :k
            ) n
        ),
        scored AS (
            SELECT nb.src_id, nb.filename, t.id AS tag_id, t.name, t.path::text AS path,
                   SUM(nb.score) AS weight, COUNT(*) AS votes,
                   ROW_NUMBER() OVER (PARTITION BY nb.src_id ORDER BY SUM(nb.score) DESC) AS rn
            FROM nb
            JOIN photo_tags pt ON pt.photo_id = nb.nb_id AND pt.verified_at IS NOT NULL
            JOIN tags t ON t.id = pt.tag_id AND NOT t.is_fact
            WHERE nb.score >= :min_score
              AND NOT EXISTS (SELECT 1 FROM tag_rejections r
                              WHERE r.photo_id = nb.src_id AND r.tag_id = t.id)
            GROUP BY nb.src_id, nb.filename, t.id, t.name, t.path
        )
        SELECT src_id, filename, tag_id, name, path, weight, votes
        FROM scored WHERE rn <= :per ORDER BY src_id, weight DESC
    """), {"ap": f"{album_path}%", "k": k, "min_score": min_score,
           "per": per_photo, "lim": limit})).fetchall()

    photos: dict = {}
    rollup: dict = {}
    for src_id, filename, tag_id, name, path, weight, votes in rows:
        photos.setdefault(src_id, {"photo_id": src_id, "filename": filename, "suggestions": []})
        photos[src_id]["suggestions"].append({
            "tag_id": tag_id, "name": name, "path": path,
            "weight": round(float(weight), 3), "votes": int(votes),
        })
        agg = rollup.setdefault(tag_id, {"tag_id": tag_id, "name": name, "path": path,
                                         "photos": 0, "weight": 0.0})
        agg["photos"] += 1
        agg["weight"] += float(weight)

    top = sorted(rollup.values(), key=lambda r: r["photos"], reverse=True)[:15]
    for r in top:
        r["weight"] = round(r["weight"], 2)
    return {
        "album_path": album_path,
        "photos_with_suggestions": len(photos),
        "folder_rollup": top,
        "photos": list(photos.values()),
    }
