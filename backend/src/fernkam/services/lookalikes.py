"""Copies: identical files, and pictures that look the same (another size, name, format or date;
cropped, brightened or screenshotted).

The CLIP vectors already indexed propose each photo's closest few; the thumbnails decide: find
points both pictures share, move and scale one onto the other, compare where they overlap.

Three questions, one per view:
  staging   twice or more inside AA_RAW / AB_TO_SORT / AC_SORTED
  incoming  in those folders, and already filed outside them
  library   twice or more outside them: only the same file, or a re-save or resize of it
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import NamedTuple, Optional

import numpy as np
from sqlalchemy import text

from fernkam.config import BACKEND_DIR, get_settings
from fernkam.media_types import RAW_EXTENSIONS

VIEWS = ("staging", "incoming", "library")
NEIGHBOURS = 10   # measured: every copy found was among a photo's 5 closest
NEAR = 0.8        # CLIP similarity under this has never been a copy
MIN_SCORE = 0.9   # 1.0 is the same. Copies measured 0.97 and up; other pictures don't line up
BURST_SECS = 10   # two shots this close together are frames of a burst, not copies
RESULTS = BACKEND_DIR / "data" / "duplicates.json"

_PREP = "split_part(btrim(album_path, '/'), '/', 1) = ANY(:prep)"


# ── one picture against another ──────────────────────────────────────────────

class Picture(NamedTuple):
    grey: np.ndarray
    points: tuple
    described: Optional[np.ndarray]
    small: np.ndarray    # 32x32 grey of the whole
    colour: np.ndarray   # 64x64 colour of the whole
    pixels: bytes        # fingerprint of the decoded pixels: equal = same picture, whatever the tags


def picture(data: bytes) -> Picture:
    """Blocking: what the comparison needs from one thumbnail."""
    import cv2

    colour = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    grey = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY)
    points, described = cv2.ORB_create(nfeatures=500).detectAndCompute(grey, None)
    return Picture(grey, points, described,
                   cv2.resize(grey, (32, 32), interpolation=cv2.INTER_AREA).astype(np.int16),
                   cv2.resize(colour, (64, 64), interpolation=cv2.INTER_AREA).astype(np.int16),
                   hashlib.sha1(colour.tobytes() + str(colour.shape).encode()).digest())


def _picture_of(photo_id: int, album_path: str, filename: str) -> Optional[Picture]:
    from fernkam.thumbnails import (generate_thumbnail_bytes, photo_disk_path,
                                    read_thumbnail_from_disk, write_thumbnail_to_disk)

    data = read_thumbnail_from_disk(photo_id, "md")
    if not data:
        data = generate_thumbnail_bytes(photo_disk_path(album_path, filename), "md")
        if not data:
            return None
        write_thumbnail_to_disk(photo_id, "md", data)
    return picture(data)


def same_picture(a: Picture, b: Picture) -> tuple[float, bool]:
    """(how alike two pictures are, up to 1.0 and 0 if they don't line up; whether one is just a
    re-save or resize of the other: same framing and nothing moved or changed)."""
    import cv2

    good = []
    if a.described is not None and b.described is not None:
        near = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(b.described, a.described, k=2)
        good = [p[0] for p in near if len(p) == 2 and p[0].distance < 0.8 * p[1].distance]
    move = used = None
    if len(good) >= 15:
        move, used = cv2.estimateAffinePartial2D(
            np.float32([b.points[m.queryIdx].pt for m in good]),
            np.float32([a.points[m.trainIdx].pt for m in good]),
            method=cv2.RANSAC, ransacReprojThreshold=3)
    h, w = a.grey.shape
    if move is None or used.sum() < 15:
        # Too little to line up (fog, sky, a dark frame): the same shape and near-identical whole,
        # and no spot that differs (a small bird somewhere else in a bare sky)
        close = bool(abs(w / h - b.grey.shape[1] / b.grey.shape[0]) < 0.02
                     and np.abs(a.small - b.small).mean() <= 3
                     and np.mean(cv2.absdiff(cv2.GaussianBlur(a.grey, (5, 5), 0),
                                             cv2.GaussianBlur(cv2.resize(b.grey, (w, h)), (5, 5), 0)) > 12) <= 0.0001)
        return (0.99, True) if close else (0.0, False)
    mask = cv2.warpAffine(np.full(b.grey.shape, 255, np.uint8), move, (w, h)) > 254
    if mask.mean() < 0.3:
        return 0.0, False
    x = cv2.GaussianBlur(a.grey, (5, 5), 0)[mask].astype(np.float32)
    y = cv2.GaussianBlur(cv2.warpAffine(b.grey, move, (w, h)), (5, 5), 0)[mask].astype(np.float32)
    x -= x.mean()
    y -= y.mean()
    size = float(np.linalg.norm(x) * np.linalg.norm(y))
    # A plain copy sits exactly on top (measured: 98% of copies, 5% of other frames of a shot):
    # centre within a pixel, no turn, scale that of the two widths, under 1% of pixels off by 12+
    bh, bw = b.grey.shape
    plain = (np.linalg.norm(move @ (bw / 2, bh / 2, 1) - (w / 2, h / 2)) <= 1
             and abs(move[1, 0]) < 0.005 and abs(move[0, 0] * bw / w - 1) < 0.01
             and np.mean(np.abs(x - y) > 12) <= 0.01)
    return (float(x @ y) / size if size else 0.0), bool(plain)


# ── which to keep, and what removing the others would lose ───────────────────

def _ext(p) -> str:
    return Path(p.filename).suffix.lower().replace(".jpeg", ".jpg").replace(".tiff", ".tif")


def _top(p) -> str:
    return p.album_path.strip("/").split("/")[0]


def _folder_rank(p) -> int:
    """Filed albums beat the date archive, which beats AC_SORTED, AB_TO_SORT, then AA_RAW."""
    s = get_settings()
    if _top(p) in s.prep_folders:
        return s.prep_folders.index(_top(p)) - len(s.prep_folders)
    return 1 if _top(p) == s.dedup_archive_folder.strip() else 2


def _size(p) -> int:
    return (p.width or 0) * (p.height or 0)


def keep_first(p) -> tuple:
    """Sort key, the best of a bunch highest: most pixels (within 5%), then the better folder,
    named faces, your own tags, the bigger file, the shorter name ("x.jpg" over "x (1).jpg")."""
    return (round(math.log(_size(p) or 1) * 20), _folder_rank(p), p.faces, p.tagged,
            p.file_size or 0, -len(p.filename), -p.id)


def apart(a, b) -> int:
    """Whole seconds between two capture times, 0 when either is unknown."""
    return int(abs((a.taken_at - b.taken_at).total_seconds())) if a.taken_at and b.taken_at else 0


def burst(a, b) -> bool:
    """Frames shot close together: different pictures, however alike."""
    return 1 <= apart(a, b) <= BURST_SECS


def _number(p) -> Optional[tuple]:
    """A name around its last run of three or more digits: ("_5_i", 8906, "-cr3")."""
    stem = Path(p.filename).stem.lower()
    for run in reversed(list(re.finditer(r"\d{3,}", stem))):
        return stem[:run.start()], int(run[0]), stem[run.end():]
    return None


def frames(a, b) -> bool:
    """Two frames of one camera or scanner run, by their names: _DSC0012 and _DSC0013 at the same
    size. Not "photo (1)" and "photo (2)": that is how copies get named."""
    x, y = _number(a), _number(b)
    return bool(x and y and x[0] == y[0] and x[2] == y[2] and 0 < abs(x[1] - y[1]) < 1000
                and (a.width, a.height) == (b.width, b.height))


def identical(a, b) -> bool:
    return bool(a.sha256 and a.sha256 == b.sha256)


def comparable(a, b) -> bool:
    """Worth comparing as copies: not stacked together on purpose, and not a shot's RAW, TIFF
    and JPEG, which are all wanted side by side."""
    if a.stack_id is not None and a.stack_id == b.stack_id:
        return False
    x, y = ("raw" if _ext(p) in RAW_EXTENSIONS else _ext(p) for p in (a, b))
    return x == y or not {x, y} <= {"raw", ".tif", ".jpg"}


def _span(secs: int) -> str:
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if secs >= size:
            return f"{secs // size} {unit}{'s' if secs >= 2 * size else ''}"
    return f"{secs}s"


def verdict(view: str, keep, extra, plain: bool, pic) -> tuple[str, str]:
    """('identical' | 'same' | 'smaller', '') when removing `extra` loses nothing, else
    ('check', why). pic(id) gives the Picture of a photo."""
    if extra.faces and not keep.faces:
        return "check", "Has named faces the kept one lacks"
    if extra.stack_id is not None:
        return "check", "Part of a stack"
    if view == "library" and _folder_rank(keep) == _folder_rank(extra) == 2 and _top(keep) != _top(extra):
        return "check", f"Also filed in {_top(extra)}"
    if identical(keep, extra):
        return "identical", ""
    a, b = pic(keep.id), pic(extra.id)
    if not a or not b:
        return "check", "Could not read a thumbnail"
    if _ext(keep) == _ext(extra) and a.pixels == b.pixels:
        return "same", ""
    if apart(keep, extra):
        return "check", f"Taken {_span(apart(keep, extra))} apart"
    if abs((a.grey.shape[1] / a.grey.shape[0]) / (b.grey.shape[1] / b.grey.shape[0]) - 1) > 0.015:
        return "check", "Cropped, or another shape"
    if _size(extra) > _size(keep) * 1.05:
        return "check", "Larger than the one kept"
    if _size(extra) >= _size(keep) * 0.95:
        if _ext(keep) != _ext(extra):
            return "check", f"Another format: {_ext(extra)[1:].upper()}"
        return "check", "Same size, not identical: another frame or a re-save"
    if not plain or np.abs(a.colour - b.colour).mean() > 4:
        return "check", "Edited"
    return "smaller", ""


def group(view: str, meta: dict, scores: dict, pic) -> list[dict]:
    """Bunches of copies: each with the one to keep and the others, every other compared with the
    kept one itself (no chains). In `incoming` the kept one is filed and the others are staging.
    scores is {(id, id): same_picture(...)}.

    Other frames of a shot are only worth showing where a dump is being cleared out, and the
    library shows only true repeats: everything else it matched was bursts, numbered slides and
    edits (12,700 of 12,718 on 2026-12-23)."""
    prep = get_settings().prep_folders
    near: dict[int, dict[int, tuple[float, bool]]] = {}
    for (a, b), (score, plain) in scores.items():
        if score < MIN_SCORE or a not in meta or b not in meta:
            continue
        x, y = meta[a], meta[b]
        if not identical(x, y) and (
                (view != "staging" and (burst(x, y) or frames(x, y))) or (view == "library" and not plain)):
            continue
        near.setdefault(a, {})[b] = near.setdefault(b, {})[a] = score, plain

    def offered(keep: int, i: int) -> bool:
        x, y = meta[keep], meta[i]
        if identical(x, y):
            return True
        # On Flickr, or (in the library) stacked, means it's there on purpose. And a library
        # picture larger than the "kept" one is the original of a copy that couldn't be offered
        return not (y.on_flickr or view == "library" and (y.stack_id is not None or _size(y) > _size(x) * 1.05))

    staged = {i for i in near if _top(meta[i]) in prep}
    keepers = staged if view == "staging" else set(near) - staged
    others = set(near) - staged if view == "library" else staged
    ranked = sorted(keepers, key=lambda i: keep_first(meta[i]), reverse=True)
    groups, taken = {}, set()
    for plain_only in (True, False):   # a true copy goes to its original before a look-alike takes it
        for keep in ranked:
            if keep in taken:
                continue
            extras = [i for i in near[keep] if i in others and i not in taken and i not in groups
                      and offered(keep, i) and (near[keep][i][1] or not plain_only)]
            if extras:
                taken.update(extras)
                groups.setdefault(keep, []).extend(extras)
    return [{"keep": keep, "extras": [
        [i, *verdict(view, meta[keep], meta[i], near[keep][i][1], pic), round(near[keep][i][0], 4)]
        for i in sorted(extras, key=lambda i: keep_first(meta[i]), reverse=True)]}
        for keep, extras in groups.items()]


# ── candidates ───────────────────────────────────────────────────────────────

_META = text("""
    SELECT p.id, p.album_path, p.filename, p.media_type, p.sha256, p.width, p.height, p.taken_at,
           p.stack_id, p.file_size,
           (p.rating > 0 OR p.color_label > 0 OR coalesce(p.title, '') <> '' OR EXISTS (
               SELECT 1 FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
               WHERE pt.photo_id = p.id AND NOT t.is_fact)) AS tagged,
           EXISTS (SELECT 1 FROM faces f WHERE f.photo_id = p.id AND f.status = 'confirmed') AS faces,
           EXISTS (SELECT 1 FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
                   WHERE pt.photo_id = p.id AND t.name = ANY(:flickr)) AS on_flickr
    FROM photos p WHERE p.id = ANY(:ids) AND p.status = 1
""")


async def _meta(db, ids: list[int]) -> dict:
    """What deciding needs to know about each photo."""
    s = get_settings()
    flickr = [s.flickr_tag, s.archive_flickr_tag or s.flickr_tag]
    return {r.id: r for r in await db.execute(_META, {"ids": ids, "flickr": flickr})} if ids else {}


# Each photo's closest filed (not staging) pictures, straight from the vector index
_NEAREST_FILED = text(f"""
    SELECT q.id, n.id AS other
    FROM photos q
    CROSS JOIN LATERAL (
        SELECT p.id, p.embedding_v <=> q.embedding_v AS far FROM photos p
        WHERE p.status = 1 AND p.media_type = 'image' AND p.embedding_v IS NOT NULL AND p.id <> q.id
          AND NOT ({_PREP.replace('album_path', 'p.album_path')})
        ORDER BY p.embedding_v <=> q.embedding_v LIMIT :k) n
    WHERE q.id = ANY(:ids) AND q.embedding_v IS NOT NULL AND n.far <= :far
""")


def closest(ids: list[int], vectors: np.ndarray) -> set[tuple[int, int]]:
    """Pairs (smaller id first) of each row's NEIGHBOURS most similar other rows above NEAR."""
    unit = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
    pairs = set()
    for start in range(0, len(ids), 1000):
        alike = unit[start:start + 1000] @ unit.T
        for row, sims in enumerate(alike, start):
            sims[row] = -1
            top = np.argpartition(sims, -NEIGHBOURS)[-NEIGHBOURS:] if len(ids) > NEIGHBOURS else range(len(ids))
            pairs.update(tuple(sorted((ids[row], ids[j]))) for j in top if sims[j] >= NEAR)
    return pairs


async def _candidates(db, what: str, say) -> tuple[set, set, int]:
    """(pairs of identical files, pairs to compare by picture, pictures looked at)."""
    from fernkam.tag_learning import _hnsw_settings

    prep = {"prep": get_settings().prep_folders}
    images = "status = 1 AND media_type = 'image' AND embedding_v IS NOT NULL"
    repeats = set()
    for (ids,) in await db.execute(text(
            "SELECT array_agg(id ORDER BY id) FROM photos WHERE status = 1 AND sha256 IS NOT NULL "
            "GROUP BY sha256 HAVING count(*) > 1")):
        repeats.update(combinations(ids, 2))

    if what == "staging":
        rows = (await db.execute(text(
            f"SELECT id, embedding_v::real[] AS v FROM photos WHERE {images} AND {_PREP} ORDER BY id"), prep)).all()
        mine = [r.id for r in rows]
        looks = await asyncio.to_thread(closest, mine, np.array([r.v for r in rows], np.float32)) if rows else set()
    else:
        mine = list((await db.execute(text(
            f"SELECT id FROM photos WHERE {images} AND NOT ({_PREP}) ORDER BY id"), prep)).scalars())
        looks = set()

    await _hnsw_settings(db, NEIGHBOURS)
    for i in range(0, len(mine), 500):
        await say(f"Finding similar pictures… {i:,} of {len(mine):,}", i, len(mine))
        found = await db.execute(_NEAREST_FILED, {
            "ids": mine[i:i + 500], "k": NEIGHBOURS, "far": 1 - NEAR, **prep})
        looks.update(tuple(sorted((r.id, r.other))) for r in found)
    return repeats, looks - repeats, len(mine)


async def check(sessions, what: str, say, cancelled) -> Optional[dict]:
    """Run one check ("staging" answers both staging views). None if cancelled. say(message,
    done, total) reports progress; sessions() opens a database session."""
    from fernkam import indexing

    async with sessions() as db:
        repeats, looks, checked = await _candidates(db, what, say)
        meta = await _meta(db, list({i for pair in repeats | looks for i in pair}))
    looks = sorted(   # in id order, so neighbours reuse each other's thumbnails
        (a, b) for a, b in looks
        if a in meta and b in meta and comparable(meta[a], meta[b])
        and not (what == "library" and (burst(meta[a], meta[b]) or frames(meta[a], meta[b]))))
    cached = lru_cache(maxsize=2000)(
        lambda i: _picture_of(i, meta[i].album_path, meta[i].filename) if meta[i].media_type == "image" else None)

    def compare(pair: tuple) -> tuple:
        a, b = cached(pair[0]), cached(pair[1])
        return pair, same_picture(a, b) if a and b else (0.0, False)

    async def work(pair: tuple) -> tuple:
        return await asyncio.get_running_loop().run_in_executor(indexing.POOL, compare, pair)

    async def tick(done: int) -> bool:
        await say(f"Comparing… {done:,} of {len(looks):,} pairs", done, len(looks))
        return await cancelled()

    scores = dict(await indexing.run_all(looks, work, tick))
    if await cancelled():
        return None
    scores.update({pair: (1.0, True) for pair in repeats if pair[0] in meta and pair[1] in meta})
    await say("Grouping…", len(looks), len(looks))
    now = datetime.now(timezone.utc).isoformat()
    return {view: {"checked_at": now, "checked": checked,
                   "groups": await asyncio.to_thread(group, view, meta, scores, cached)}
            for view in (("staging", "incoming") if what == "staging" else ("library",))}


def load() -> dict:
    try:
        return json.loads(RESULTS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(results: dict) -> None:
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    tmp = RESULTS.with_suffix(".tmp")
    tmp.write_text(json.dumps({**load(), **results}), encoding="utf-8")
    tmp.replace(RESULTS)
