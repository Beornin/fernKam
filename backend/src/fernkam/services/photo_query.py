"""Shared photo query builder.

Single source of truth for filtering/searching the `photos` table. Used by the
/photos list endpoint, the /search endpoint, and (later) smart albums, so that
new filters only need to be implemented once.

Search (`text`) matches across:
  - filename + title + caption   (weighted full-text via search_tsv GIN index)
  - filename substring           (trigram ILIKE — catches partial/non-word hits)
  - tag names                    (any tag attached to the photo)
  - camera / lens make+model

Date filters are sargable (range comparison on taken_at, no func.date()).
"""
from __future__ import annotations

import base64
import dataclasses
import json
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from pathlib import PurePath

from sqlalchemy import Select, and_, bindparam, case, exists, func, or_, select, text, true, tuple_, union
from sqlalchemy.ext.asyncio import AsyncSession

from fernkam.db.models.photos import Camera, Face, Lens, Photo, PhotoTag, Tag
from fernkam.media_types import PICTURE_EXTENSIONS, RAW_EXTENSIONS, VIDEO_EXTENSIONS

# ── Count cache: short-TTL in-process cache keyed by filter signature ──
_COUNT_CACHE: dict[str, tuple[int, float]] = {}
_COUNT_TTL = 30.0  # seconds


def _cache_key(filters: "PhotoFilters") -> str:
    return json.dumps(dataclasses.asdict(filters), default=str, sort_keys=True)


def _evict_expired_count_cache() -> None:
    """Drop expired entries — every distinct filter combination ever queried
    got its own permanent key otherwise, since expiry was only checked on
    read, never swept, so entries for filters nobody re-queries just pile up
    for the life of the process."""
    now = _time.monotonic()
    for key in [k for k, (_n, exp) in _COUNT_CACHE.items() if now >= exp]:
        del _COUNT_CACHE[key]


async def count_photos(filters: "PhotoFilters", db: AsyncSession, base_q=None) -> int:
    """Return total matching photo count, using a 30-second in-process TTL cache.

    Pass `base_q` (already-built query) to avoid calling build_photo_query twice.
    """
    _evict_expired_count_cache()
    key = _cache_key(filters)
    cached = _COUNT_CACHE.get(key)
    if cached and _time.monotonic() < cached[1]:
        return cached[0]
    if base_q is None:
        base_q = await build_photo_query(filters, db)
    n = (await db.execute(select(func.count()).select_from(base_q.subquery()))).scalar_one()
    _COUNT_CACHE[key] = (n, _time.monotonic() + _COUNT_TTL)
    return n


@dataclass
class PhotoFilters:
    """All supported photo filters. Unset (None/empty) fields are ignored."""
    album_path: Optional[str] = None
    tag_id: Optional[int] = None
    person_tag_id: Optional[int] = None
    rating_min: Optional[int] = None
    color_label: Optional[int] = None
    media_type: Optional[str] = None
    camera_id: Optional[int] = None
    lens_id: Optional[int] = None
    has_gps: Optional[bool] = None
    has_faces: Optional[bool] = None
    unnamed_faces: Optional[bool] = None
    no_date: Optional[bool] = None
    search: Optional[str] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    country_code: Optional[str] = None
    hide_types: Optional[str] = None   # comma list of TYPE_GROUPS keys, e.g. "raw,video"


# Whitelisted sort expressions (keyed by the API `sort` string).
#
# Every sort ends in an `id` tiebreaker running the same direction as the
# keyset predicates in apply_cursor(). Without it, rows that tie on the sort
# key (burst shots sharing a second, undated photos, the ~all rating-0 rows,
# IMG_0001.jpg in many folders) come back in arbitrary order, so both OFFSET
# and cursor pages skip or repeat photos — measured on 3,000 rows, the
# rating_desc cursor missed 2,074 of them. It also lets taken_at_desc use the
# (taken_at DESC NULLS LAST, id DESC) index built for exactly this.
# File types the grid can hide (the photos toolbar's Show checkboxes).
TYPE_GROUPS = {
    "jpg": frozenset({".jpg", ".jpeg"}),
    "raw": RAW_EXTENSIONS,
    "tiff": frozenset({".tif", ".tiff"}),
    "other": PICTURE_EXTENSIONS - {".jpg", ".jpeg", ".tif", ".tiff"},
    "video": VIDEO_EXTENSIONS,
}
_EXT_SQL = func.lower(func.substring(Photo.filename, r"(\.[^.]+)$"))

SORT_OPTIONS = {
    "taken_at_desc": (Photo.taken_at.desc().nulls_last(), Photo.id.desc()),
    "taken_at_asc": (Photo.taken_at.asc().nulls_last(), Photo.id.asc()),
    "rating_desc": (Photo.rating.desc(), Photo.id.desc()),
    "filename_asc": (Photo.filename.asc(), Photo.id.asc()),
    "imported_at_desc": (Photo.imported_at.desc().nulls_last(), Photo.id.desc()),
    "size_desc": (Photo.file_size.desc().nulls_last(), Photo.id.desc()),
}
DEFAULT_SORT = SORT_OPTIONS["taken_at_desc"]


def _tag_subtree(tag_id: int):
    """The tag and every tag below it, as a subquery: Postgres joins it, so a tag with tens of
    thousands of descendants (Reference has 41,000) isn't sent as that many query parameters,
    which asyncpg refuses past 32,767."""
    return select(Tag.id).where(text("tags.path <@ (SELECT t0.path FROM tags t0 WHERE t0.id = :subtree_id)")
                                .bindparams(bindparam("subtree_id", tag_id)))


def _search_clause(search: str):
    """Build the OR'd search predicate across text/tags/camera/lens."""
    like = f"%{search}%"
    # websearch_to_tsquery tolerates arbitrary user input (quotes, operators)
    # without raising, unlike to_tsquery.
    tsq = func.websearch_to_tsquery("english", search)

    via_tags = (
        select(PhotoTag.photo_id)
        .join(Tag, Tag.id == PhotoTag.tag_id)
        .where(Tag.name.ilike(like))
    )
    via_camera = select(Camera.id).where(
        or_(Camera.make.ilike(like), Camera.model.ilike(like))
    )
    via_lens = select(Lens.id).where(
        or_(Lens.make.ilike(like), Lens.model.ilike(like))
    )

    return or_(
        Photo.search_tsv.op("@@")(tsq),
        Photo.filename.ilike(like),
        Photo.id.in_(via_tags),
        Photo.camera_id.in_(via_camera),
        Photo.lens_id.in_(via_lens),
    )


def rel_album(path: str) -> str:
    """A folder as fernKam stores it ("Portfolio/Birds"), also from a pasted disk path
    ("<library root>\\Portfolio\\Birds"). The library root itself is ""."""
    from fernkam.config import get_settings
    p = (path or "").strip().replace("\\", "/").strip("/")
    root = get_settings().library_root.replace("\\", "/").rstrip("/")
    if p.lower() == root.lower():
        return ""
    return p[len(root) + 1:] if p.lower().startswith(root.lower() + "/") else p


def in_album(column, album_path: str):
    """Rows in a folder and the folders inside it. Not a sibling whose name merely starts the
    same: "People/Sam" is not "People/Sam at Beach". "" or "/" is the whole library."""
    p = rel_album(album_path)
    return or_(column == p, column.startswith(p + "/", autoescape=True)) if p else true()


async def build_photo_query(f: PhotoFilters, db: AsyncSession) -> Select:
    """Build a SELECT(Photo) with all active filters applied (no sort/limit)."""
    q = select(Photo).where(Photo.status == 1)

    if f.album_path:
        q = q.where(in_album(Photo.album_path, f.album_path))

    if f.tag_id is not None:
        subtree = _tag_subtree(f.tag_id)
        via_tags = select(PhotoTag.photo_id).where(PhotoTag.tag_id.in_(subtree))
        via_faces = select(Face.photo_id).where(
            Face.person_tag_id.in_(_tag_subtree(f.tag_id)),
            Face.status.in_(["confirmed", "suggested"]),
        )
        q = q.where(Photo.id.in_(union(via_tags, via_faces)))

    if f.person_tag_id is not None:
        via_faces = select(Face.photo_id).where(
            Face.person_tag_id.in_(_tag_subtree(f.person_tag_id)),
            Face.status.in_(["confirmed", "suggested"]),
        )
        q = q.where(Photo.id.in_(via_faces))

    if f.rating_min is not None:
        q = q.where(Photo.rating >= f.rating_min)
    if f.color_label is not None:
        q = q.where(Photo.color_label == f.color_label)
    if f.media_type:
        q = q.where(Photo.media_type == f.media_type)
    if f.camera_id is not None:
        q = q.where(Photo.camera_id == f.camera_id)
    if f.lens_id is not None:
        q = q.where(Photo.lens_id == f.lens_id)

    if f.has_gps is True:
        q = q.where(Photo.latitude.is_not(None), Photo.longitude.is_not(None))
    elif f.has_gps is False:
        q = q.where(or_(Photo.latitude.is_(None), Photo.longitude.is_(None)))

    # EXISTS (correlated, index-seekable, short-circuits on first match) instead
    # of IN/NOT IN (materializes the whole subquery result set before comparing).
    has_face_row = exists(select(Face.photo_id).where(Face.photo_id == Photo.id))
    if f.has_faces is True:
        q = q.where(has_face_row)
    elif f.has_faces is False:
        q = q.where(~has_face_row)

    # Photos where a face was detected but nobody has been named yet — the
    # people who are missing from the catalogue, as opposed to has_faces which
    # also matches photos that are already fully tagged.
    if f.unnamed_faces is True:
        q = q.where(has_face_row).where(
            ~exists(
                select(Face.photo_id).where(
                    Face.photo_id == Photo.id, Face.person_tag_id.isnot(None)
                )
            )
        )

    if f.no_date is True:
        q = q.where(Photo.taken_at.is_(None))
    if f.country_code:
        q = q.where(Photo.country_code == f.country_code)

    if f.search:
        q = q.where(_search_clause(f.search.strip()))

    hidden = set().union(*(TYPE_GROUPS.get(g.strip(), ()) for g in (f.hide_types or "").split(",")))
    if hidden:
        q = q.where(or_(_EXT_SQL.is_(None), _EXT_SQL.not_in(sorted(hidden))))

    # Sargable date range: taken_at >= start, taken_at < end_exclusive.
    if f.date_from:
        start = datetime.combine(f.date_from, time.min, tzinfo=timezone.utc)
        q = q.where(Photo.taken_at >= start)
    if f.date_to:
        end_excl = datetime.combine(f.date_to + timedelta(days=1), time.min, tzinfo=timezone.utc)
        q = q.where(Photo.taken_at < end_excl)

    return q


def apply_sort(q: Select, sort: str) -> Select:
    """Apply a whitelisted ORDER BY to the query."""
    return q.order_by(*SORT_OPTIONS.get(sort, DEFAULT_SORT))


# ── Keyset (seek) cursor helpers ─────────────────────────────────────────────

def encode_cursor(photo: Photo, sort: str) -> str:
    """Encode the last photo in a page as an opaque keyset cursor."""
    ta = photo.taken_at.isoformat() if photo.taken_at else None
    ia = photo.imported_at.isoformat() if photo.imported_at else None
    data: dict = {"s": sort, "id": photo.id, "ta": ta, "ia": ia,
                  "r": photo.rating, "fn": photo.filename, "sz": photo.file_size}
    return base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).decode()


def decode_cursor(cursor: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(cursor.encode()))


def apply_cursor(q: Select, cursor: str) -> Select:
    """Add a keyset WHERE clause so no OFFSET seek is needed for load-more."""
    try:
        d = decode_cursor(cursor)
    except Exception:
        return q  # corrupt cursor → fall through to OFFSET

    sort = d.get("s", "taken_at_desc")
    cid: int = d["id"]

    if sort in ("taken_at_desc", "taken_at_asc"):
        ta_str = d.get("ta")
        if sort == "taken_at_desc":
            if ta_str:
                ta = datetime.fromisoformat(ta_str)
                return q.where(
                    or_(
                        Photo.taken_at < ta,
                        and_(Photo.taken_at == ta, Photo.id < cid),
                        Photo.taken_at.is_(None),
                    )
                )
            else:
                return q.where(Photo.taken_at.is_(None), Photo.id < cid)
        else:  # taken_at_asc — NULLs last
            if ta_str:
                ta = datetime.fromisoformat(ta_str)
                return q.where(
                    or_(
                        and_(Photo.taken_at.is_not(None), Photo.taken_at > ta),
                        and_(Photo.taken_at == ta, Photo.id > cid),
                        Photo.taken_at.is_(None),
                    )
                )
            else:
                return q.where(Photo.taken_at.is_(None), Photo.id > cid)

    elif sort == "imported_at_desc":  # NULLs last, like taken_at_desc
        ia_str = d.get("ia")
        if ia_str:
            ia = datetime.fromisoformat(ia_str)
            return q.where(or_(
                Photo.imported_at < ia,
                and_(Photo.imported_at == ia, Photo.id < cid),
                Photo.imported_at.is_(None),
            ))
        return q.where(Photo.imported_at.is_(None), Photo.id < cid)

    elif sort == "rating_desc":
        r: int = d.get("r", 0)
        return q.where(or_(
            Photo.rating < r,
            and_(Photo.rating == r, Photo.id < cid),
        ))

    elif sort == "filename_asc":
        fn: str = d.get("fn", "")
        return q.where(or_(
            Photo.filename > fn,
            and_(Photo.filename == fn, Photo.id > cid),
        ))

    elif sort == "size_desc":  # NULLs last
        sz = d.get("sz")
        if sz is not None:
            return q.where(or_(
                Photo.file_size < sz,
                and_(Photo.file_size == sz, Photo.id < cid),
                Photo.file_size.is_(None),
            ))
        return q.where(Photo.file_size.is_(None), Photo.id < cid)

    return q
