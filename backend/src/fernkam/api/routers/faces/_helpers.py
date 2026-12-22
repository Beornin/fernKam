"""Shared internal helpers for the faces router package.

None of these are route handlers — they are pure business-logic helpers used
by the sub-modules (suggestions, clusters, crud).
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from datetime import datetime
from typing import Optional

from sqlalchemy import exists, select, update
from sqlalchemy.orm import aliased

from fernkam.background import spawn
from fernkam.sql_util import in_ids
from fernkam.api.schemas import FaceOut
from fernkam.db.models.photos import Face, Tag

logger = logging.getLogger(__name__)

# One chunk of best_match_score writes, touching only rows whose score changed. The numeric(5,4) cast
# matters: a float like 0.1235 is 0.12349999... in binary, and compared at that length every row
# would look changed (tests/test_face_score_update.py).
SCORE_UPDATE_SQL = (
    "UPDATE faces f SET best_match_score = u.s "
    "FROM unnest(CAST(:ids AS uuid[]), CAST(:ss AS numeric(5,4)[])) AS u(id, s) "
    "WHERE f.id = u.id AND f.best_match_score IS DISTINCT FROM u.s"
)

# The matching passes list their faces, then write up to minutes later. Every such write carries this,
# so a face you accepted or ignored in between stays as you set it.
STILL_UNREVIEWED = Face.status.in_(("unconfirmed", "suggested"))


# ─────────────────────────── tiny helpers ─────────────────────────────────────

_TWINS = re.compile(r"\btwins\b", re.I)
TWINS_SQL = Tag.name.op("~*")(r"\mtwins\M")   # the same test in SQL


def is_twins(name: Optional[str]) -> bool:
    """A person tag for a pair ("Twins", the older "… - TWINS") may name two faces in one photo;
    every other person is one face per photo. One test for every check, by the word."""
    return bool(name and _TWINS.search(name))


async def _already_confirmed_in_photo(
    db, photo_id: int, person_tag_id: int, exclude_face_id=None
) -> bool:
    """Return True if *another* confirmed face for person_tag_id exists in photo_id.
    Always returns False for TWINS persons (multiple tagging allowed)."""
    tag = (await db.execute(select(Tag.name).where(Tag.id == person_tag_id))).scalar_one_or_none()
    if is_twins(tag):
        return False
    q = select(Face.id).where(
        Face.photo_id == photo_id,
        Face.person_tag_id == person_tag_id,
        Face.status == "confirmed",
    )
    if exclude_face_id is not None:
        q = q.where(Face.id != exclude_face_id)
    return (await db.execute(q)).first() is not None


async def drop_clashing_suggestions(db, photo_ids=None) -> set:
    """One person, one face per photo (a twins tag may repeat): a person confirmed on a face is
    not suggested for another face in the same photo. Resets those suggestions, in the given
    photos or everywhere, and returns the faces reset. The caller commits."""
    other = aliased(Face)
    q = (
        update(Face)
        .where(
            Face.status == "suggested",
            exists().where(other.photo_id == Face.photo_id, other.status == "confirmed",
                           other.person_tag_id == Face.person_tag_id),
            ~exists().where(Tag.id == Face.person_tag_id, TWINS_SQL),
        )
        .values(status="unconfirmed", person_tag_id=None)
        .returning(Face.id)
        .execution_options(synchronize_session=False)
    )
    if photo_ids is not None:
        q = q.where(in_ids(Face.photo_id, photo_ids))
    return {r[0] for r in await db.execute(q)}


# Single 0-1 "sensitivity" knob the UI exposes, replacing what used to be two
# disconnected, differently-scaled confidence sliders. Persisted in app_settings
# so it survives restarts without an env-var edit; the sweep, similarity
# propagation, and cluster auto-assign all read the same value. 1.0 = maximally
# aggressive auto-confirm; the margin/vote checks stay the real guardrail
# against false positives, so leaning aggressive here is meant to be safe to
# undo (see the "recently auto-confirmed" audit queue) rather than risky.
FACE_SENSITIVITY_KEY = "face_sensitivity"
DEFAULT_SENSITIVITY = 0.65


async def _resolve_sensitivity(db) -> float:
    from fernkam.db.app_settings import get_setting
    raw = await get_setting(db, FACE_SENSITIVITY_KEY)
    if raw is None:
        return DEFAULT_SENSITIVITY
    try:
        return max(0.0, min(1.0, float(raw)))
    except (TypeError, ValueError):
        return DEFAULT_SENSITIVITY


def _sensitivity_to_thresholds(sensitivity: float) -> tuple[float, float, float]:
    """Map 0-1 sensitivity to (auto_confirm_thresh, knn_margin, adaptive_floor)."""
    sensitivity = max(0.0, min(1.0, sensitivity))
    thresh = 0.90 - 0.20 * sensitivity   # 0.90 (cautious) .. 0.70 (aggressive)
    margin = 0.08 - 0.05 * sensitivity   # 0.08 .. 0.03
    floor = 0.85 - 0.20 * sensitivity    # 0.85 .. 0.65
    return round(thresh, 4), round(margin, 4), round(floor, 4)


async def _thresholds(db):
    from fernkam.config import get_settings
    s = get_settings()
    sensitivity = await _resolve_sensitivity(db)
    auto_thresh, margin, floor = _sensitivity_to_thresholds(sensitivity)
    return (
        auto_thresh, s.suggest_thresh,
        s.knn_k, s.knn_min_votes, margin, s.min_ref_score,
        s.min_det_score, s.min_face_px, s.min_blur_score,
        floor,
    )


def _adaptive_auto_confirm_thresh(base: float, face_count: int, floor: float = 0.80) -> float:
    """Loosen auto-confirm score for people with many confirmed examples.

    A person with only a few confirmed faces keeps the strict base threshold,
    while someone with hundreds of examples can auto-confirm at a lower score
    because their centroid is well-anchored.  The margin/vote checks are the
    real guardrails against false positives.
    """
    if face_count < 20:
        return base
    # linearly relax down to `floor` as the pool grows from 20 to ~300 faces
    ratio = min(1.0, (face_count - 20) / 280.0)
    return max(floor, base - (base - floor) * ratio)


async def _resolve_person_min_dates(db) -> "dict[int, object]":
    """Return {person_tag_id: datetime.date} from PERSON_MIN_DATES config.

    Looks up person names in the Tag table so callers work with integer IDs.
    Returns an empty dict if the config is unset or unparseable.
    """
    import json
    from datetime import date as _date
    from fernkam.config import get_settings
    try:
        raw: dict = json.loads(get_settings().person_min_dates or "{}")
        if not raw:
            return {}
        name_rows = (await db.execute(
            select(Tag.id, Tag.name).where(Tag.name.in_(list(raw.keys())))
        )).fetchall()
        return {
            int(tid): _date.fromisoformat(raw[name])
            for tid, name in name_rows
            if name in raw
        }
    except Exception as exc:
        logger.warning("[BIRTH-DATE] config parse error: %s", exc)
        return {}


def _make_face_out(f: Face) -> FaceOut:
    return FaceOut(
        id=f.id,
        photo_id=f.photo_id,
        person_tag_id=f.person_tag_id,
        person_name=f.person_tag.name if f.person_tag else None,
        x=f.x,
        y=f.y,
        w=f.w,
        h=f.h,
        status=f.status,
        region_name=f.region_name,
        score=float(f.best_match_score) if f.best_match_score is not None else None,
    )


# ──────────────────────────── auto-confirm sweep ──────────────────────────────

async def _auto_confirm_sweep(db, since_dt: Optional[datetime] = None) -> dict:
    """k-NN voting + margin test sweep against confirmed/ignored pools.

    For each unconfirmed/suggested face:
    1. Find the nearest K confirmed faces via HNSW LATERAL.
    2. Aggregate per-person: vote count + best cosine score.
    3. Auto-confirm if: best_score >= adaptive_thresh AND votes >= min_votes AND
       (best_score - 2nd_place_score) >= margin.
    4. Promote to 'suggested' if best_score >= suggest_thresh (review queue).
    5. A face that passes neither loses the name a scan or an earlier sweep saved on it.

    since_dt: if provided, only process faces created after this timestamp
              (incremental sweep — skip already-scored faces from prior runs).
    Returns count of auto-confirmed faces in this pass.
    """
    from sqlalchemy import text as _sql

    auto_thresh, suggest_thresh, knn_k, min_votes, margin, min_ref_score, min_det, min_px, min_blur, adaptive_floor = await _thresholds(db)

    since_filter = "AND created_at > :since_dt" if since_dt else ""
    since_params: dict = {"since_dt": since_dt} if since_dt else {}
    quality_filter = ""
    if min_det and min_det > 0:
        quality_filter += " AND (det_score IS NULL OR det_score >= :min_det)"
    if min_px and min_px > 0:
        quality_filter += " AND w >= :min_px AND h >= :min_px"
    if min_blur and min_blur > 0:
        quality_filter += " AND (blur_score IS NULL OR blur_score >= :min_blur)"
    quality_params: dict = {"min_det": min_det or 0.0, "min_px": min_px or 0, "min_blur": min_blur or 0.0}

    # ── 1. Ignored pool: nearest ignored face >= auto_thresh → auto-ignore ──
    ignored_q = _sql(f"""
        WITH unc AS (
            SELECT id, embedding_v
            FROM faces
            WHERE status IN ('unconfirmed', 'suggested')
              AND embedding_v IS NOT NULL
              {since_filter}
              {quality_filter}
        )
        SELECT u.id,
               1 - (u.embedding_v <=> i.embedding_v) AS score
        FROM unc u
        CROSS JOIN LATERAL (
            SELECT embedding_v
            FROM faces
            WHERE status = 'ignored' AND embedding_v IS NOT NULL
            ORDER BY embedding_v <=> u.embedding_v
            LIMIT 1
        ) i
        WHERE 1 - (u.embedding_v <=> i.embedding_v) >= :thresh
    """)
    auto_ignore: list = []
    try:
        rows = (await db.execute(ignored_q, {"thresh": auto_thresh - 0.005, **since_params, **quality_params})).fetchall()
        auto_ignore = [r[0] for r in rows]
    except Exception as e:
        logger.warning("[AUTO-CONFIRM] ignored pool query skipped: %s", e)

    # ── 2. Confirmed pool: prefer person_centroids (multi-centroid, faster) ──
    centroid_count = (await db.execute(_sql(
        "SELECT count(*) FROM person_centroids WHERE embedding_v IS NOT NULL"
    ))).scalar_one()

    if centroid_count > 0:
        confirmed_q = _sql(f"""
            WITH unc AS (
                SELECT id, person_tag_id, embedding_v
                FROM faces
                WHERE status IN ('unconfirmed', 'suggested')
                  AND embedding_v IS NOT NULL
                  AND ( :exclude_count = 0 OR id <> ALL(CAST(:exclude_ids AS uuid[])) )
                  {since_filter}
                  {quality_filter}
            )
            SELECT u.id          AS face_id,
                   u.person_tag_id AS unc_ptid,
                   c.person_tag_id AS nbr_ptid,
                   1 - (u.embedding_v <=> c.embedding_v) AS score
            FROM unc u
            CROSS JOIN LATERAL (
                SELECT person_tag_id, embedding_v
                FROM person_centroids
                WHERE embedding_v IS NOT NULL
                ORDER BY embedding_v <=> u.embedding_v
                LIMIT :k
            ) c
        """)
    else:
        confirmed_q = _sql(f"""
            WITH unc AS (
                SELECT id, person_tag_id, embedding_v
                FROM faces
                WHERE status IN ('unconfirmed', 'suggested')
                  AND embedding_v IS NOT NULL
                  AND ( :exclude_count = 0 OR id <> ALL(CAST(:exclude_ids AS uuid[])) )
                  {since_filter}
                  {quality_filter}
            )
            SELECT u.id          AS face_id,
                   u.person_tag_id AS unc_ptid,
                   c.person_tag_id AS nbr_ptid,
                   1 - (u.embedding_v <=> c.embedding_v) AS score
            FROM unc u
            CROSS JOIN LATERAL (
                SELECT person_tag_id, embedding_v
                FROM faces
                WHERE status = 'confirmed'
                  AND person_tag_id IS NOT NULL
                  AND embedding_v IS NOT NULL
                  AND (best_match_score IS NULL OR best_match_score >= :ref_min)
                ORDER BY embedding_v <=> u.embedding_v
                LIMIT :k
            ) c
        """)
    try:
        params = {
            "exclude_count": len(auto_ignore),
            "exclude_ids": [str(x) for x in auto_ignore],
            "k": knn_k,
            "ref_min": min_ref_score,
            **since_params,
            **quality_params,
        }
        rows = (await db.execute(confirmed_q, params)).fetchall()
    except Exception as e:
        logger.warning("[AUTO-CONFIRM] confirmed pool query skipped: %s", e)
        rows = []

    # ── 3. Aggregate k-NN votes per person per face ──
    face_votes: dict = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
    face_unc_ptid: dict = {}

    # Confidence scaling: how many confirmed examples each person has
    fc_rows = (await db.execute(_sql(
        "SELECT person_tag_id, count(*) FROM faces "
        "WHERE status = 'confirmed' AND person_tag_id IS NOT NULL "
        "GROUP BY person_tag_id"
    ))).fetchall()
    person_face_counts = {int(ptid): int(cnt) for ptid, cnt in fc_rows}

    # ── 3.5 Resolve person birth dates for assignment filtering ──
    person_min_dates: dict = await _resolve_person_min_dates(db)
    face_photo_dates: dict = {}  # face_id -> datetime.date | None  (populated after vote loop)

    for face_id, unc_ptid, nbr_ptid, score in rows:
        if nbr_ptid is None:
            continue
        s = float(score)
        entry = face_votes[face_id][nbr_ptid]
        entry[0] += 1
        if s > entry[1]:
            entry[1] = s
        face_unc_ptid[face_id] = unc_ptid

    if person_min_dates and face_votes:
        ph_date_rows = (await db.execute(_sql(
            "SELECT f.id, p.taken_at FROM faces f "
            "JOIN photos p ON p.id = f.photo_id "
            "WHERE f.id = ANY(CAST(:fids AS uuid[]))"
        ), {"fids": [str(f) for f in face_votes.keys()]})).fetchall()
        for fid, taken in ph_date_rows:
            face_photo_dates[fid] = taken.date() if taken else None

    # ── 4. Apply decision rules ──
    pending: dict = {}
    suggest_updates: list = []
    score_updates: list = []
    stale: list = []   # faces whose saved name passes neither rule

    for face_id, person_scores in face_votes.items():
        unc_ptid = face_unc_ptid.get(face_id)
        candidates = sorted(
            [(ptid, data[0], data[1]) for ptid, data in person_scores.items()],
            key=lambda x: -x[2],
        )
        if not candidates:
            continue

        p1_ptid, p1_votes, p1_score = candidates[0]
        p2_score = candidates[1][2] if len(candidates) > 1 else 0.0

        s = round(p1_score, 4)
        score_updates.append({"id": face_id, "s": s})

        target = unc_ptid if (unc_ptid is not None and unc_ptid == p1_ptid) else p1_ptid

        # Birth-date guard: nullify target if photo predates person's birth
        if target is not None and person_min_dates:
            min_date = person_min_dates.get(int(target))
            if min_date:
                photo_date = face_photo_dates.get(face_id)
                if photo_date is not None and photo_date < min_date:
                    target = None

        margin_ok = (p1_score - p2_score) >= margin
        votes_ok = p1_votes >= min_votes
        effective_thresh = _adaptive_auto_confirm_thresh(
            auto_thresh, person_face_counts.get(int(target), 0) if target is not None else 0,
            floor=adaptive_floor,
        )
        score_ok = round(p1_score, 2) >= effective_thresh

        if score_ok and votes_ok and margin_ok and target is not None:
            pending[face_id] = target
        elif p1_score >= suggest_thresh and target is not None:
            suggest_updates.append({"id": face_id, "ptid": target})
        elif unc_ptid is not None:
            stale.append(face_id)

    logger.info(
        "[AUTO-CONFIRM] %d auto-ignore, %d auto-confirm, %d suggest, %d names removed, %d scored",
        len(auto_ignore), len(pending), len(suggest_updates), len(stale), len(score_updates),
    )

    # ── 5. Persist: ignored ──
    if auto_ignore:
        await db.execute(
            update(Face).where(in_ids(Face.id, auto_ignore), STILL_UNREVIEWED)
            .values(status="ignored", person_tag_id=None)
        )

    # ── 6. Persist: bulk score update ──
    # One UPDATE per chunk of 5,000 with two array parameters (no SQL built from strings), touching
    # only rows whose score changed: every rewrite leaves a dead row and adds an entry to each
    # index on faces. 5,000 unchanged scores cost 12 ms; one statement per face cost about 3 s.
    if score_updates:
        stmt = _sql(SCORE_UPDATE_SQL)
        CHUNK = 5000
        for i in range(0, len(score_updates), CHUNK):
            part = score_updates[i:i + CHUNK]
            await db.execute(stmt, {"ids": [u["id"] for u in part], "ss": [u["s"] for u in part]})

    # ── 7. Persist: auto-confirm (with duplicate guard, TWINS-aware) ──
    clean: dict = {}
    if pending:
        pending_ids = list(pending.keys())
        ph_rows = (await db.execute(
            select(Face.id, Face.photo_id).where(Face.id.in_(pending_ids))
        )).fetchall()
        photo_map = {fid: phid for fid, phid in ph_rows}

        all_ptids = set(pending.values())
        twins_ptids: set = set()
        if all_ptids:
            twins_rows = (await db.execute(
                select(Tag.id).where(Tag.id.in_(all_ptids)).where(TWINS_SQL)
            )).fetchall()
            twins_ptids = {r[0] for r in twins_rows}

        affected_photos = list(set(photo_map.values()))
        existing_pairs: set = set()
        if affected_photos:
            ex_rows = (await db.execute(
                select(Face.photo_id, Face.person_tag_id)
                .where(in_ids(Face.photo_id, affected_photos))
                .where(Face.status == "confirmed")
                .where(Face.person_tag_id.is_not(None))
                .where(Face.person_tag_id.not_in(twins_ptids) if twins_ptids else True)
            )).fetchall()
            existing_pairs = {(r[0], r[1]) for r in ex_rows}

        reset_ids: list = []
        for fid, ptid in pending.items():
            pair = (photo_map.get(fid), ptid)
            if ptid not in twins_ptids and pair[0] is not None and pair in existing_pairs:
                reset_ids.append(fid)
            else:
                clean[fid] = ptid
                if pair[0] is not None and ptid not in twins_ptids:
                    existing_pairs.add(pair)

        if reset_ids:
            await db.execute(
                update(Face).where(in_ids(Face.id, reset_ids), STILL_UNREVIEWED)
                .values(status="unconfirmed", person_tag_id=None)
            )

        for ptid in set(clean.values()):
            ids = [fid for fid, p in clean.items() if p == ptid]
            await db.execute(
                update(Face).where(in_ids(Face.id, ids), STILL_UNREVIEWED)
                .values(person_tag_id=ptid, status="confirmed", confirmed_by="auto")
            )

    # ── 8. Persist: promote uncertain faces to suggested ──
    to_suggest: list = []
    if suggest_updates:
        pending_ids_set = set(pending.keys())
        to_suggest = [u for u in suggest_updates if u["id"] not in pending_ids_set]
        for ptid in {u["ptid"] for u in to_suggest}:
            ids = [u["id"] for u in to_suggest if u["ptid"] == ptid]
            await db.execute(
                update(Face).where(in_ids(Face.id, ids), STILL_UNREVIEWED)
                .values(person_tag_id=ptid, status="suggested")
            )

    cleared = 0
    if stale:
        cleared = (await db.execute(
            update(Face).where(in_ids(Face.id, stale), Face.status == "suggested")
            .values(status="unconfirmed", person_tag_id=None)
        )).rowcount

    # Nobody is suggested for a face when they are confirmed on another in that photo: these, and older
    # ones (from a scan or an earlier sweep), go back to unconfirmed.
    dropped = await drop_clashing_suggestions(db)
    to_suggest = [u for u in to_suggest if u["id"] not in dropped]

    # ── 9. Build per-pass stats dict ──
    await db.commit()
    return {
        "confirmed": len(clean),
        "ignored": len(auto_ignore),
        "suggested": len(to_suggest),
        "cleared": cleared,
        "scored": len(score_updates),
        "confirmed_person_ids": sorted(set(clean.values())),
    }


async def _rebuild_person_centroids(
    db, n_clusters: int = 3, person_ids: "Optional[set[int]]" = None
) -> dict:
    """Recompute per-person centroid embeddings using k-means sub-clustering.

    Mirrors the /build-centroids endpoint but usable as a helper from the sweep
    loop so newly-confirmed faces can immediately influence the next pass.

    person_ids: if provided, only rebuild centroids for these person_tag_ids
                (e.g. the people confirmed in the previous sweep pass) instead
                of recomputing k-means for every person — keeps interleaved
                rebuilds cheap during a multi-pass sweep.
    """
    from sqlalchemy import text as _sql

    if person_ids:
        rows = (await db.execute(_sql("""
            SELECT person_tag_id, embedding_v::text AS emb_text
            FROM   faces
            WHERE  status = 'confirmed'
              AND  person_tag_id = ANY(:pids)
              AND  embedding_v   IS NOT NULL
        """), {"pids": list(person_ids)})).fetchall()
    else:
        rows = (await db.execute(_sql("""
            SELECT person_tag_id, embedding_v::text AS emb_text
            FROM   faces
            WHERE  status = 'confirmed'
              AND  person_tag_id IS NOT NULL
              AND  embedding_v   IS NOT NULL
        """))).fetchall()

    if not rows:
        return {"updated": 0, "n_clusters": n_clusters}

    # Parsing every embedding (pure-Python float() per dimension, ~20M calls
    # over the full confirmed pool) and the k-means passes are CPU-bound with
    # no DB access — run off the event loop so this doesn't stall the server
    # for its whole duration. It's awaited directly from two request handlers
    # (POST /build-centroids and POST /people/{id}/merge).
    import asyncio
    loop = asyncio.get_event_loop()
    person_centroids = await loop.run_in_executor(None, _compute_person_centroids, rows, n_clusters)

    total_updated = 0
    for ptid, label_data in person_centroids.items():
        for label, lit, face_cnt in label_data:
            await db.execute(_sql(f"""
                INSERT INTO person_centroids (person_tag_id, label, embedding_v, face_count, built_at)
                VALUES ({ptid}, {label}, '{lit}'::vector(512), {face_cnt}, now())
                ON CONFLICT (person_tag_id, label)
                DO UPDATE SET embedding_v = EXCLUDED.embedding_v,
                              face_count  = EXCLUDED.face_count,
                              built_at    = EXCLUDED.built_at
            """))

        await db.execute(_sql(f"""
            DELETE FROM person_centroids
            WHERE person_tag_id = {ptid} AND label >= {len(label_data)}
        """))

        total_updated += 1

    await db.commit()
    return {"updated": total_updated, "n_clusters": n_clusters}


def _compute_person_centroids(rows, n_clusters: int) -> dict:
    """Blocking: parse embeddings and run k-means per person. Call via run_in_executor.

    Returns {person_tag_id: [(label, pgvector_literal, face_count), ...]}.
    """
    import numpy as np
    from fernkam.face_processor import _pgvector_literal

    person_embs: dict = defaultdict(list)
    for ptid, emb_text in rows:
        arr = np.array([float(x) for x in emb_text.strip("[]").split(",")], dtype=np.float32)
        person_embs[int(ptid)].append(arr)

    result: dict = {}
    for ptid, embs in person_embs.items():
        mat = np.array(embs, dtype=np.float32)
        k = max(1, min(n_clusters, len(embs) // 2))
        centers, assignments = _kmeans_np(mat, k)

        labels_out = []
        for label in range(len(centers)):
            c = centers[label]
            norm = float(np.linalg.norm(c))
            if norm > 0:
                c = c / norm
            lit = _pgvector_literal(c)
            face_cnt = int((assignments == label).sum())
            labels_out.append((label, lit, face_cnt))
        result[ptid] = labels_out

    return result


def _kmeans_np(X, k: int, n_iter: int = 25):
    """Minimal Lloyd's k-means++ on a numpy float32 matrix.

    Returns (centroids_array shape [k, d], assignments array shape [n]).
    Falls back to single centroid when k >= len(X).
    """
    import numpy as np

    n = len(X)
    if k >= n:
        return X.mean(axis=0, keepdims=True), np.zeros(n, dtype=int)

    rng = np.random.default_rng(42)
    idxs = [int(rng.integers(n))]
    for _ in range(k - 1):
        dists = np.min(np.sum((X[:, None, :] - X[idxs, :][None, :, :]) ** 2, axis=2), axis=1)
        probs = dists / dists.sum()
        idxs.append(int(rng.choice(n, p=probs)))
    centers = X[idxs].copy()

    assignments = np.full(n, -1)   # not zeros: with k=1 that looks settled before any averaging
    for _ in range(n_iter):
        dists = np.sum((X[:, None, :] - centers[None, :, :]) ** 2, axis=2)
        new_asgn = np.argmin(dists, axis=1)
        if np.array_equal(new_asgn, assignments):
            break
        assignments = new_asgn
        for j in range(k):
            mask = assignments == j
            if mask.any():
                centers[j] = X[mask].mean(axis=0)
    return centers, assignments


async def _auto_confirm_similar(db, person_tag_id: int, seed_face_ids: list) -> None:
    """Auto-confirm any unconfirmed/suggested faces whose nearest seed scores
    >= AUTO_CONFIRM_THRESH. Single indexed pgvector LATERAL query."""
    from sqlalchemy import text as _sql

    seed_str = [str(x) for x in seed_face_ids]
    if not seed_str:
        return

    q = _sql(
        """
        WITH unc AS (
            SELECT id, embedding_v
            FROM faces
            WHERE status IN ('unconfirmed', 'suggested')
              AND embedding_v IS NOT NULL
        )
        SELECT u.id
        FROM unc u
        CROSS JOIN LATERAL (
            SELECT embedding_v
            FROM faces
            WHERE id = ANY(CAST(:seeds AS uuid[]))
              AND embedding_v IS NOT NULL
              AND (best_match_score IS NULL OR best_match_score >= :ref_min)
            ORDER BY embedding_v <=> u.embedding_v
            LIMIT 1
        ) s
        WHERE 1 - (u.embedding_v <=> s.embedding_v) >= :thresh
        """
    )
    thresholds = await _thresholds(db)
    auto_thresh, min_ref_score = thresholds[0], thresholds[5]
    rows = (await db.execute(q, {"seeds": seed_str, "thresh": auto_thresh - 0.005, "ref_min": min_ref_score})).fetchall()
    auto_ids = [r[0] for r in rows]
    if not auto_ids:
        return

    tag_name = (await db.execute(select(Tag.name).where(Tag.id == person_tag_id))).scalar_one_or_none()
    if not is_twins(tag_name):
        ph_rows = (await db.execute(
            select(Face.id, Face.photo_id).where(Face.id.in_(auto_ids))
        )).fetchall()
        photo_map = {fid: phid for fid, phid in ph_rows}
        affected_photos = list(set(photo_map.values()))
        taken: set = set()
        if affected_photos:
            ex_rows = (await db.execute(
                select(Face.photo_id)
                .where(in_ids(Face.photo_id, affected_photos))
                .where(Face.status == "confirmed")
                .where(Face.person_tag_id == person_tag_id)
                .where(Face.id.not_in(auto_ids))
            )).fetchall()
            taken = {r[0] for r in ex_rows}
        seen: set = set()
        safe: list = []
        for fid in auto_ids:
            phid = photo_map.get(fid)
            if phid not in taken and phid not in seen:
                safe.append(fid)
                if phid is not None:
                    seen.add(phid)
        auto_ids = safe

    if auto_ids:
        await db.execute(
            update(Face).where(in_ids(Face.id, auto_ids), STILL_UNREVIEWED)
            .values(person_tag_id=person_tag_id, status="confirmed", confirmed_by="auto")
        )
        await db.commit()


# ──────────────────────── learn-from-manual-confirm ───────────────────────────

async def _relearn_person_bg(
    person_tag_id: int, seed_face_ids: list, *, propagate: bool = True
) -> None:
    """Background job to run after a human confirms faces for one person.

    Two halves, and they are not redundant:

    * `_auto_confirm_similar` searches every unreviewed face against the newly
      confirmed ones used directly as seeds, so it takes effect immediately.
    * `_rebuild_person_centroids` refreshes the averaged embedding that drives
      *ranked suggestions*. That used to happen only inside a full auto-confirm
      sweep, so suggestions kept scoring against a centroid which had never seen
      the faces just confirmed by hand.

    `propagate=False` skips the seed search for large bulk assigns (which would
    hammer the DB) while still refreshing the centroid, which is cheap and is
    exactly what a freshly labelled cluster needs.
    """
    from fernkam.db.session import async_session_factory
    try:
        async with async_session_factory() as bg_db:
            if propagate:
                await _auto_confirm_similar(bg_db, person_tag_id, seed_face_ids)
            await _rebuild_person_centroids(bg_db, person_ids={person_tag_id})
    except Exception as exc:  # noqa: BLE001
        logger.warning("relearn person %s failed: %s", person_tag_id, exc)


_relearn_seeds: dict[int, set] = {}            # person → faces confirmed since their last run began
_relearn_tasks: dict[int, asyncio.Task] = {}


def relearn_soon(person_tag_id: int, face_ids: list, *, propagate: bool = True) -> None:
    """Learn from a confirm in the background. One run per person at a time: confirms that arrive
    while it runs share the next one, instead of each starting its own over the same faces (5 s for
    16,000 of them)."""
    _relearn_seeds.setdefault(person_tag_id, set()).update(face_ids if propagate else ())
    task = _relearn_tasks.get(person_tag_id)
    if task is None or task.done():
        _relearn_tasks[person_tag_id] = spawn(_relearn_queued(person_tag_id), name="fernkam-relearn-person")


async def _relearn_queued(person_tag_id: int) -> None:
    while person_tag_id in _relearn_seeds:
        seeds = _relearn_seeds.pop(person_tag_id)
        await _relearn_person_bg(person_tag_id, list(seeds), propagate=bool(seeds))


async def relearned(person_tag_id: int) -> None:
    """Return once what has been confirmed for this person so far is learned."""
    if task := _relearn_tasks.get(person_tag_id):
        await asyncio.wait({task})


# ─────────────────────────── cluster helper ───────────────────────────────────

async def _rebuild_face_clusters(
    db, *, cluster_thresh: float, k: int, min_size: int, min_blur: float = 60.0,
    min_det: float = 0.65,
) -> int:
    """Build same-person clusters of unreviewed faces and persist to face_clusters.

    Uses the HNSW pgvector index to find each face's k nearest unreviewed
    neighbours, keeps edges with cosine similarity >= cluster_thresh, then
    union-finds the edge list into connected components. Singletons (no edge
    above threshold) are dropped. Returns the number of clusters written.

    Quality gates (`min_blur`, `min_det`, `min_size`) matter as much as the
    threshold. An out-of-focus face's embedding collapses toward a generic mean,
    so every blurry face resembles every other one regardless of identity:
    without the blur gate one component absorbed 1,440 faces drawn from 1,434
    *different* photos spanning 2006-2026 across every album (avg blur_score
    94.9, against 169.9 for real clusters).

    But the gates alone do not prevent union-find chaining. Measured over the
    live pool with all gates on (blur>=60, det>=0.65, w/h>=60, k=10), the
    largest component by threshold:

        thresh   clusters   faces in   largest   <=20 faces
         0.65      1,138      4,374     1,236       1,136
         0.72        858      2,665       645         856
         0.78        602      1,656       287         601
         0.82        452      1,131       112         451
         0.86        315        716        12         315

    At every setting only one or two components are oversized and the rest are
    already small, so the threshold is really choosing how much chaining to
    tolerate in the single worst cluster. 0.82 is the default: the largest
    component is small enough to plausibly be one real person, and 451 of 452
    clusters are <= 20 faces.

    Note when re-measuring this: `LIMIT :k` is a bind parameter, so Postgres
    plans for an unknown limit and does an EXACT nearest-neighbour scan rather
    than using the HNSW index. Reproducing this query with a *literal* LIMIT
    silently switches to approximate search, under-retrieves neighbours, and
    reports far smaller components than production actually builds (6,390 edges
    vs 14,263 at thresh 0.65). Keep the bind parameter, or the numbers lie.

    ponytail: no cluster cohesion check. The largest surviving component is
    still a chain rather than one person (mean internal similarity 0.343 at 0.65
    against 0.6+ for a real person). Split low-cohesion components with k-means
    (scikit-learn is already a dependency, and _compute_person_centroids already
    uses it that way) only if the oversized cluster starts costing real review
    time -- today it costs one "skip" click.
    """
    from collections import defaultdict
    from sqlalchemy import text as _sql

    # Boost ef_search so the HNSW index scans enough candidates when
    # filtering to unreviewed faces (a subset of all indexed faces).
    await db.execute(_sql("SET LOCAL hnsw.ef_search = 300"))

    # 'suggested' faces were previously excluded, silently dropping 4,810 faces
    # from every rebuild — they are exactly as unreviewed as 'unconfirmed' ones.
    edges_q = _sql("""
        WITH unc AS (
            SELECT id, embedding_v
            FROM faces
            WHERE status IN ('unconfirmed', 'suggested') AND embedding_v IS NOT NULL
              AND (:min_blur = 0 OR blur_score >= :min_blur)
              AND (:min_det = 0 OR det_score >= :min_det)
              AND (:min_size = 0 OR (w >= :min_size AND h >= :min_size))
        )
        SELECT u.id AS a, nb.id AS b
        FROM unc u
        CROSS JOIN LATERAL (
            SELECT o.id, 1 - (o.embedding_v <=> u.embedding_v) AS score
            FROM faces o
            WHERE o.status IN ('unconfirmed', 'suggested') AND o.embedding_v IS NOT NULL
              AND o.id <> u.id
              AND (:min_blur = 0 OR o.blur_score >= :min_blur)
              AND (:min_det = 0 OR o.det_score >= :min_det)
              AND (:min_size = 0 OR (o.w >= :min_size AND o.h >= :min_size))
            ORDER BY o.embedding_v <=> u.embedding_v
            LIMIT :k
        ) nb
        WHERE nb.score >= :thresh
    """)
    rows = (await db.execute(
        edges_q,
        {"min_size": min_size, "k": k, "thresh": cluster_thresh,
         "min_blur": min_blur, "min_det": min_det},
    )).fetchall()

    # ── Union-find over the edge list ──
    parent: dict = {}

    def find(x):
        root = x
        while parent.get(root, root) != root:
            root = parent[root]
        while parent.get(x, x) != root:
            parent[x], x = root, parent.get(x, x)
        return root

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for a, b in rows:
        if a not in parent:
            parent[a] = a
        if b not in parent:
            parent[b] = b
        union(a, b)

    # ── Group faces by root; assign sequential cluster ids ──
    groups: dict = defaultdict(list)
    for node in parent:
        groups[find(node)].append(node)

    cluster_rows: list = []
    cid = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        for fid in members:
            cluster_rows.append({"fid": str(fid), "cid": cid})
        cid += 1

    # ── Persist: truncate + bulk insert ──
    # Chunked, parameterized executemany instead of one INSERT built by string
    # concatenation over every clustered face (can be tens of thousands of
    # rows for a full unconfirmed-pool rebuild).
    await db.execute(_sql("TRUNCATE TABLE face_clusters"))
    if cluster_rows:
        ins = _sql("INSERT INTO face_clusters (face_id, cluster_id) VALUES (:fid, :cid)")
        CHUNK = 5000
        for i in range(0, len(cluster_rows), CHUNK):
            await db.execute(ins, cluster_rows[i:i + CHUNK])
    await db.commit()
    return cid
