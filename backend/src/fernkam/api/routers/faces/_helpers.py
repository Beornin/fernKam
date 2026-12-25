"""Shared internal helpers for the faces router package.

None of these are route handlers — they are pure business-logic helpers used
by the sub-modules (suggestions, clusters, crud).
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Container
from typing import Optional

import numpy as np
from sqlalchemy import exists, select, text, update
from sqlalchemy.orm import aliased

from fernkam import face_match
from fernkam.background import spawn
from fernkam.sql_util import in_ids
from fernkam.api.schemas import FaceOut
from fernkam.db.models.photos import Face, Tag

logger = logging.getLogger(__name__)

# "Ignored" is listed and suggested like a person with very many faces. It has no tag (ignored faces
# have no person_tag_id), so 0 stands for it; a face suggested as Ignored is 'suggested' with no person.
IGNORED = 0
# How sure face_match has to be (0-1) before a face is listed as maybe someone, and before their name goes on it.
# On days it had not seen, 99.9% of people's own faces reach the first and 99.6% the second.
POSSIBLE = 0.05
SUGGEST = 0.5
# Likeness of two faces (cosine), not sureness. This like an ignored face: suggested as Ignored. And the app names a face
# by itself only if it is this like one you named: its own guesses never carry a name further.
LIKE_IGNORED = 0.5
LIKE_NAMED = 0.4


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


async def drop_clashing_suggestions(db, photo_ids: list) -> set:
    """One person, one face per photo (a twins tag may repeat): a person confirmed on a face is
    not suggested for another face in the same photo. Resets those suggestions in the given
    photos and returns the faces reset. The caller commits."""
    other = aliased(Face)
    q = (
        update(Face)
        .where(
            in_ids(Face.photo_id, photo_ids),
            Face.status == "suggested",
            exists().where(other.photo_id == Face.photo_id, other.status == "confirmed",
                           other.person_tag_id == Face.person_tag_id),
            ~exists().where(Tag.id == Face.person_tag_id, TWINS_SQL),
        )
        .values(status="unconfirmed", person_tag_id=None)
        .returning(Face.id)
        .execution_options(synchronize_session=False)
    )
    return {r[0] for r in await db.execute(q)}


# The one 0-1 "sensitivity" knob (Settings), kept in app_settings: how sure the app has to be to name a
# face by itself, 0 = 99.9%, 1 = 95%. Its names are listed under "Recently auto-confirmed".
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


def auto_level(sensitivity: float) -> float:
    return round(0.999 - 0.049 * sensitivity, 3)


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


# ──────────────────────────── matching (face_match.py) ────────────────────────

async def _twins(db) -> set:
    return set((await db.execute(select(Tag.id).where(TWINS_SQL))).scalars())


async def face_scores(db, *, learn: bool = False) -> face_match.Scores:
    """Who every unreviewed face could be, and how sure, counting everything you have named or ignored so far."""
    return await face_match.scores(db, await _twins(db), await _resolve_person_min_dates(db), learn=learn)


def like_no_one(s: face_match.Scores) -> np.ndarray:
    """The faces suggested as Ignored: like one you ignored, and likelier no one than someone."""
    return (s.ignored >= LIKE_IGNORED) & (s.chance < SUGGEST)


async def save_matches(db, s: face_match.Scores, confirm: Optional[Container] = None) -> dict:
    """Put on every unreviewed face what `s` says it is: a person outright (`confirm`: only these people; None:
    anyone), suggested as a person or as Ignored, or nothing. Only what changed is written, and a face you have saved
    since `s` was worked out stays as you set it."""
    done = Counter(confirmed=0, suggested=0)
    if not s.ids:
        return done
    likely = s.chance >= SUGGEST
    sure = likely & (s.chance >= auto_level(await _resolve_sensitivity(db))) & (s.like_named >= LIKE_NAMED)
    if confirm is not None:
        sure &= [p in confirm for p in s.people[s.best]]
    spurned = like_no_one(s)
    status = np.select([sure, likely | spurned], ["confirmed", "suggested"], "unconfirmed")
    person = np.where(likely, s.people[s.best], 0)
    score = np.select([likely, spurned], [s.chance, 1 - s.chance], 0).round(4)
    new = np.flatnonzero((status != np.where(s.suggested, "suggested", "unconfirmed")) | (person != s.name)
                         | (np.abs(score - s.score) > 5e-5))
    twins = list(await _twins(db))
    for i in range(0, len(new), 5000):
        part = new[i:i + 5000]
        wrote = await db.execute(text("""
            UPDATE faces f SET status = u.status, person_tag_id = nullif(u.person, 0), best_match_score = nullif(u.score, 0),
                confirmed_by = CASE WHEN u.status = 'confirmed' THEN 'auto' END,
                auto_confirmed_at = CASE WHEN u.status = 'confirmed' THEN now() END
            FROM unnest(CAST(:ids AS uuid[]), CAST(:statuses AS text[]), CAST(:people AS int[]), CAST(:scores AS numeric(5,4)[]))
                AS u(id, status, person, score)
            WHERE f.id = u.id AND f.status IN ('unconfirmed', 'suggested')
              AND (u.status <> 'confirmed' OR u.person = ANY(CAST(:twins AS int[]))   -- one person, one face per photo
                   OR NOT EXISTS (SELECT 1 FROM faces o WHERE o.photo_id = f.photo_id AND o.person_tag_id = u.person AND o.status = 'confirmed'))
            RETURNING f.status"""), {
                "ids": [str(s.ids[k]) for k in part], "statuses": status[part].tolist(), "people": person[part].tolist(),
                "scores": score[part].tolist(), "twins": twins})
        done["confirmed"] += sum(r[0] == "confirmed" for r in wrote)
    await db.commit()
    done["suggested"] = int((status == "suggested").sum())
    return done


async def _auto_confirm_sweep(db, *, learn: bool = False) -> dict:
    """Decide every unreviewed face again (save_matches). What a round confirms is evidence for the next, so it goes on
    until one confirms nothing: with a quarter of the days and 15 whole people hidden, 13,140 names came out, 1 wrong.
    `learn`: weigh the evidence afresh first, from everything named so far."""
    total = Counter()
    await face_scores(db, learn=learn)   # may take seconds; asked again below, so what you click meanwhile counts
    for _ in range(5):
        done = await save_matches(db, await face_scores(db))
        total["confirmed"] += done["confirmed"]
        total["suggested"] = done["suggested"]
        if not done["confirmed"]:
            break
    await group_unknown(db)
    logger.info("[AUTO-CONFIRM] %s", dict(total))
    return total


async def possible_faces(db) -> dict[int, list]:
    """Person → every unreviewed face that could be them, as (id, photo_id, how sure), surest first: what Face Review's
    list counts and its grid shows. A face that is likelier someone than not is theirs only. Under Ignored: those like a
    face you ignored, then those like no one you know, but not the ones in a group of their own (Unknown faces)."""
    s = await face_scores(db)
    if not s.ids:
        return {}
    grouped = set((await db.execute(text("SELECT face_id FROM face_clusters"))).scalars())
    fits = (s.sure >= POSSIBLE) & ((s.chance < SUGGEST)[:, None] | (np.arange(len(s.people)) == s.best[:, None]))
    found = {}
    for j in np.flatnonzero(fits.any(0)):
        rows = np.flatnonzero(fits[:, j])
        found[int(s.people[j])] = [(s.ids[i], int(s.photo[i]), float(s.sure[i, j]))
                                   for i in rows[np.argsort(-s.sure[rows, j], kind="stable")]]
    spurned = like_no_one(s)
    no_one = [i for i in np.flatnonzero(spurned | (s.chance < POSSIBLE)) if spurned[i] or s.ids[i] not in grouped]
    # the surest first, and of those the smallest: a stranger's face in the background before one that fills the picture
    no_one.sort(key=lambda i: (not spurned[i], round(float(s.chance[i]), 2), s.size[i]))
    if no_one:
        found[IGNORED] = [(s.ids[i], int(s.photo[i]), 1 - float(s.chance[i])) for i in no_one]
    return found


# ──────────────────────── after you save something ────────────────────────────

_one_by_one: Optional[set] = None   # people confirmed one face at a time since the last run began; None: nothing waiting
_matching: Optional[asyncio.Task] = None


def relearn_soon(person_tag_id: Optional[int] = None) -> None:
    """Match the unreviewed faces again in the background, counting what was just saved. One run at a time: saves that
    arrive meanwhile share the next one. `person_tag_id`: confirmed one by one, so faces this makes sure are theirs are
    confirmed too. After a bulk accept they are only suggested: nobody looked at each face."""
    global _one_by_one, _matching
    _one_by_one = (_one_by_one or set()) | ({person_tag_id} if person_tag_id else set())
    if _matching is None or _matching.done():
        _matching = spawn(_match_queued(), name="fernkam-match-faces")


async def _match_queued() -> None:
    global _one_by_one
    from fernkam.db.session import async_session_factory
    while _one_by_one is not None:
        people, _one_by_one = _one_by_one, None
        try:
            async with async_session_factory() as db:
                await save_matches(db, await face_scores(db), confirm=people)
        except Exception as exc:  # noqa: BLE001 — the next save or sweep catches up
            logger.warning("matching after a save failed: %s", exc)


# ──────────────────────────── unknown people ──────────────────────────────────

async def group_unknown(db) -> int:
    """Put the faces that are no one you know into groups of one person each (face_clusters), those photographed on the
    most days first (photos without a date count as one day): whoever keeps turning up is worth a name. Returns how many groups."""
    s = await face_scores(db)
    unknown = [s.ids[i] for i in np.flatnonzero((s.chance < SUGGEST) & ~like_no_one(s))] if s.ids else []
    groups = await face_match.groups(unknown) if unknown else []
    taken = dict((await db.execute(text(
        "SELECT f.id, p.taken_at::date FROM faces f JOIN photos p ON p.id = f.photo_id "
        "WHERE f.id = ANY(CAST(:ids AS uuid[]))"), {"ids": [str(i) for g in groups for i in g]})).all())
    groups.sort(key=lambda g: (-len({taken.get(i) for i in g}), -len(g)))
    await db.execute(text("DELETE FROM face_clusters"))
    await db.execute(text(
        "INSERT INTO face_clusters (face_id, cluster_id) SELECT u.id, u.n "
        "FROM unnest(CAST(:ids AS uuid[]), CAST(:ns AS int[])) AS u(id, n) JOIN faces f ON f.id = u.id"), {
            "ids": [str(i) for g in groups for i in g], "ns": [n for n, g in enumerate(groups) for _ in g]})
    await db.commit()
    return len(groups)
