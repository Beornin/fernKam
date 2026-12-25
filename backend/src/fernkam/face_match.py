"""Who is this? One learned answer for every unreviewed face, used by the sweep and by Face Review.

For a face and a person it weighs how alike the face is to theirs from other days (the closest one, and their
average) and from the same day, how near in time and how often in the same folder they were photographed, how big,
sharp and clear the face is, and how like a face you ignored, or said isn't them. What each is worth is learned from the
faces you have named and ignored. A named face is learned from twice, the second time with its own person hidden, so
the answer can also be "no one you know".

Measured on 16,000 named faces from days it had not seen: at 95% sure it names 98.6% of them, 3 wrongly, and gives 1
stranger in 2,000 a name. The nearest faces and averages it replaced named 69%. One "not them" also halves that
stranger's other suggestions: with 20 people hidden, four times, 16 of them took 169 down to 80, and 2 of 3,956 right ones.

`scores` keeps the face prints and the evidence in memory (about 250 MB for 82,000 faces) and catches up with the
database each time: a confirm works out that person's column again, not everyone's.
"""
from __future__ import annotations

import asyncio
from datetime import date
from typing import NamedTuple

import numpy as np
from sqlalchemy import text

OPEN, NAMED, AUTO, IGNORED, GONE = range(5)   # unreviewed; confirmed by you or the import; by the app; ignored; left
NEAR, AVG, SAME, GAP, MONTH, YEAR, FOLDER = range(7)   # the evidence for a (face, person), see _evidence
WEIGHED = 3            # people weighed per face: the right one is among the 3 most alike for every one of 55,129 named faces
LEARN_FROM = 12_000    # named faces learned from, picked at random: more of them gained nothing
ENOUGH = 2_000         # with fewer named faces than this there is no learning: likeness alone, on a fixed curve
TAGGED = 100           # how much likelier someone is when the photo is tagged with them and no face there is theirs yet
ALIKE = .4             # faces this alike on average are one unknown person (groups)
UNDATED = -10_000_000  # day of a photo with no date (less its id): a day of its own

_STATE = text("""
    SELECT id, CASE WHEN status IN ('unconfirmed', 'suggested') THEN 0
                    WHEN status = 'confirmed' AND person_tag_id IS NOT NULL THEN CASE WHEN confirmed_by = 'auto' THEN 2 ELSE 1 END
                    WHEN status = 'ignored' THEN 3 ELSE 4 END,
           coalesce(person_tag_id, 0), status = 'suggested', coalesce(best_match_score, 0)::float8, not_person_ids
    FROM faces WHERE embedding_v IS NOT NULL""")
_DETAILS = """
    SELECT f.id, f.photo_id, p.album_path, p.taken_at::date - DATE '1970-01-01', extract(epoch FROM p.taken_at)::float8 / 86400,
           coalesce(least(f.w, f.h), 0)::float8, n.faces, coalesce(n.biggest, 0)::float8,
           coalesce(f.det_score, 1)::float8, coalesce(f.blur_score, 0)::float8, vector_send(f.embedding_v)
    FROM faces f JOIN photos p ON p.id = f.photo_id
    JOIN (SELECT photo_id, count(*) AS faces, max(least(w, h)) AS biggest FROM faces GROUP BY photo_id) n ON n.photo_id = p.id
    WHERE f.embedding_v IS NOT NULL"""
_TAGS = text("SELECT pt.photo_id, pt.tag_id FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id WHERE t.is_person")


class Scores(NamedTuple):
    """Every unreviewed face, and how sure we are that it is each person."""
    ids: list             # face ids; everything below is in this order
    photo: np.ndarray
    size: np.ndarray      # its shorter side, in pixels
    people: np.ndarray    # person tag ids, the columns of `sure` (negative: filler)
    sure: np.ndarray      # (faces, people) 0..1
    best: np.ndarray      # the likeliest person's column
    chance: np.ndarray    # and how sure
    like_named: np.ndarray   # how alike the most alike face is that you (not the app) named as that person
    ignored: np.ndarray   # how alike the most alike ignored face is
    name: np.ndarray      # as saved: the person (0: none), whether suggested, the score
    suggested: np.ndarray
    score: np.ndarray


def unit(blobs: list) -> np.ndarray:
    """vector_send bytes (a 4-byte header, then big-endian float32) → a matrix of unit vectors."""
    a = np.frombuffer(b"".join(b[4:] for b in blobs), dtype=">f4").reshape(len(blobs), -1).astype(np.float32)
    return a / np.maximum(np.linalg.norm(a, axis=1, keepdims=True), 1e-9)


async def scores(db, twins: set, born: dict, *, learn: bool = False) -> Scores:
    """Up to date with the database. `twins`: people who may be named twice in one photo; `born`: {person: date}, no one
    is suggested before that; `learn`: from everything named so far (15 s; meanwhile what was learned before answers)."""
    global _matcher
    m = Matcher() if learn and _matcher.answer else _matcher
    answer = await m.scores(db, twins, born)
    if learn:
        _matcher = m
    return answer


async def groups(ids: list) -> list[list]:
    """These faces (of the last scores), those of one person together. Faces like no other are left out."""
    return await asyncio.get_running_loop().run_in_executor(None, _matcher.groups, ids)


class Matcher:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self._forget()

    def _forget(self) -> None:
        self.row: dict = {}                      # face id → its place in the arrays below
        self.ids: list = []
        self.albums: dict = {}
        self.photo = self.album = self.day = np.zeros(0, int)
        self.t = np.zeros(0)
        self.face = np.zeros((0, 5), np.float32)   # size, faces in the photo, size against the biggest there, clearness, sharpness
        self.vec = np.zeros((0, 0), np.float32)
        self.kind, self.who = np.zeros(0, int), np.zeros(0, int)
        self.open = np.zeros(0, int)             # rows of the unreviewed faces
        self.people = np.zeros(0, int)
        self.evidence = np.zeros((0, 0, 7), np.float32)   # (open faces, people, 7)
        self.model = None
        self.now: list | None = None
        self.answer: Scores | None = None

    async def scores(self, db, twins: set, born: dict) -> Scores:
        async with self.lock:
            now = (await db.execute(_STATE)).all()
            if now != self.now or self.answer is None:
                new = [r[0] for r in now if r[0] not in self.row]
                only = " AND f.id = ANY(CAST(:ids AS uuid[]))" if self.row else ""
                details = (await db.execute(text(_DETAILS + only), {"ids": [str(i) for i in new]} if only else {})).all() if new else []
                tags = (await db.execute(_TAGS)).all()
                try:
                    self.answer = await asyncio.get_running_loop().run_in_executor(None, self._update, now, details, tags, twins, born)
                except Exception:   # out of memory, say: half changed, it would put wrong names on faces from here on
                    self._forget()
                    raise
                self.now = now
            return self.answer

    # ── everything below is numpy, run off the event loop ──

    def _add(self, details: list) -> None:
        ids, photo, album, day, t, size, faces, biggest, det, blur, vec = zip(*details)
        for i in ids:
            self.row[i] = len(self.ids)
            self.ids.append(i)
        photo = np.array(photo)
        self.photo = np.append(self.photo, photo)
        self.album = np.append(self.album, [self.albums.setdefault(a, len(self.albums)) for a in album])
        self.day = np.append(self.day, [UNDATED - p if d is None else d for d, p in zip(day, photo)])
        self.t = np.append(self.t, [np.nan if x is None else x for x in t])
        size = np.array(size)
        face = np.stack([np.log1p(size), np.log1p(faces), size / np.maximum(biggest, 1), det, np.log1p(blur)], 1).astype(np.float32)
        self.face = np.concatenate([self.face, face])
        vec = unit(vec)
        self.vec = np.concatenate([self.vec, vec]) if len(self.vec) else vec

    def _update(self, now: list, details: list, tags: list, twins: set, born: dict) -> Scores:
        if details:
            self._add(details)
        n = len(self.ids)
        ids, kinds, whos, suggested, score, nots = zip(*now) if now else ((),) * 6
        at = np.fromiter((self.row.get(i, -1) for i in ids), int, len(ids))
        ok = at >= 0
        kind, who = np.full(n, GONE), np.zeros(n, int)
        kind[at[ok]], who[at[ok]] = np.array(kinds, int)[ok], np.array(whos, int)[ok]
        old_kind = np.append(self.kind, np.full(n - len(self.kind), GONE))
        old_who = np.append(self.who, np.zeros(n - len(self.who), int))
        is_theirs = lambda k: (k == NAMED) | (k == AUTO)
        moved = (kind != old_kind) | (who != old_who)
        changed = np.union1d(who[moved & is_theirs(kind)], old_who[moved & is_theirs(old_kind)])
        self.kind, self.who = kind, who

        # what still holds is kept; the rest (new faces, people whose confirmed faces changed) is worked out again
        people = np.concatenate([[-3, -2, -1], np.unique(who[is_theirs(kind)])]).astype(int)   # three fillers, so 3 can always be weighed
        rows = np.flatnonzero(kind == OPEN)
        evidence = np.empty((len(rows), len(people), 7), np.float32)
        a, b = np.isin(rows, self.open), np.isin(people, self.people) & ~np.isin(people, changed)
        evidence[np.ix_(a, b)] = self.evidence[np.ix_(np.searchsorted(self.open, rows[a]), np.searchsorted(self.people, people[b]))]
        for j, p in enumerate(people):
            todo = np.flatnonzero(~a) if b[j] else np.arange(len(rows))
            if len(todo):
                evidence[todo, j] = self._evidence(rows[todo], p)
        self.open, self.people, self.evidence = rows, people, evidence

        photos, self.photo_no = np.unique(self.photo, return_inverse=True)
        self.count = np.bincount(np.searchsorted(people, who[is_theirs(kind)]), minlength=len(people))
        self.twins = np.isin(people, list(twins))
        self.born = {int(np.searchsorted(people, p)): (d - date(1970, 1, 1)).days for p, d in born.items() if p in people}
        self.here = np.zeros((len(photos), len(people)), bool)      # confirmed in that photo
        self.here[self.photo_no[is_theirs(kind)], np.searchsorted(people, who[is_theirs(kind)])] = True
        tagged = np.zeros_like(self.here)
        if tags:
            ph, pp = np.array(tags).T
            i, j = np.minimum(np.searchsorted(photos, ph), len(photos) - 1), np.minimum(np.searchsorted(people, pp), len(people) - 1)
            k = (photos[i] == ph) & (people[j] == pp) if len(photos) else np.zeros(len(ph), bool)
            tagged[i[k], j[k]] = True
        if self.model is None and is_theirs(kind).sum() >= ENOUGH:
            self._learn()

        place = np.full(n, -1)
        place[rows] = np.arange(len(rows))
        state = np.empty(len(rows), int)                # for each open face, its place in `now`
        state[place[at[ok]][place[at[ok]] >= 0]] = np.flatnonzero(ok)[place[at[ok]] >= 0]
        out = self._ruled_out(rows)
        for i, s in enumerate(state):
            if nots[s]:                                 # you said it isn't them
                out[i] |= np.isin(people, nots[s])
        said: dict = {}
        for r, no in zip(at, nots):
            for p in no or () if r >= 0 else ():
                said.setdefault(p, []).append(r)
        others = np.full(out.shape, -1, np.float32)     # nor are the faces like it, then: how alike the most alike one is
        for j in np.flatnonzero(np.isin(people, list(said))):
            no = np.array(said[people[j]])
            alike = self.vec[rows] @ self.vec[no].T - .12 * (self.day[rows][:, None] == self.day[no])
            alike[rows[:, None] == no] = -1
            others[:, j] = alike.max(1)
        ignored = self._like_ignored(rows)
        sure = self._ask(rows, evidence, out, ignored, tagged[self.photo_no[rows]] & ~out, others)
        pick = lambda column, dtype: np.array(column, dtype)[state] if len(rows) else np.zeros(0, dtype)
        best, chance = sure.argmax(1), sure.max(1)
        return Scores([self.ids[r] for r in rows], self.photo[rows], np.expm1(self.face[rows, 0]), people, sure, best, chance,
                      self._like_named(rows, people[best], chance), ignored, who[rows], pick(suggested, bool), pick(score, float))

    def _evidence(self, rows: np.ndarray, person: int) -> np.ndarray:
        """How each face compares with this person's confirmed ones, leaving its own photo out: the most alike from other
        days, their average without its own day, the most alike from its own day; days to the nearest photo of them,
        photos of them within a month, within a year, and in the same folder."""
        out = np.zeros((len(rows), 7), np.float32)
        out[:, [NEAR, AVG, SAME]], out[:, GAP] = -1, 9999
        mine = np.flatnonzero(((self.kind == NAMED) | (self.kind == AUTO)) & (self.who == person))
        if not len(mine):
            return out
        mine = mine[np.argsort(self.day[mine], kind="stable")]
        x, v = self.vec[rows], self.vec[mine]
        days, first = np.unique(self.day[mine], return_index=True)
        total = v.sum(0)
        rest = total - np.add.reduceat(v, first)          # by day: the sum of all but that day's
        size = np.linalg.norm(rest, axis=1)
        out[:, AVG] = x @ (total / max(np.linalg.norm(total), 1e-3))
        d = np.minimum(np.searchsorted(days, self.day[rows]), len(days) - 1)
        that_day = np.flatnonzero(days[d] == self.day[rows])
        d = d[that_day]
        out[that_day, AVG] = np.where(size[d] > 1e-3, np.einsum("ij,ij->i", x[that_day], rest[d]) / np.maximum(size[d], 1e-3), -1)
        lo, hi = first[d], np.append(first, len(mine))[d + 1]
        photo, theirs = self.photo[rows], self.photo[mine]
        step = max(1, 40_000_000 // len(mine))
        for a in range(0, len(rows), step):
            s = x[a:a + step] @ v.T
            for k in range(*np.searchsorted(that_day, [a, a + step])):
                i, day = that_day[k], slice(lo[k], hi[k])
                out[i, SAME] = s[i - a, day][theirs[day] != photo[i]].max(initial=-1)
                s[i - a, day] = -1
            out[a:a + step, NEAR] = s.max(1)

        seen, k = np.unique(theirs, return_index=True)    # their photos, one by one
        own = np.isin(photo, seen)
        out[:, FOLDER] = np.bincount(self.album[mine][k], minlength=len(self.albums))[self.album[rows]] - own
        when = np.sort(self.t[mine][k])
        when = when[~np.isnan(when)]
        dated = np.flatnonzero(~np.isnan(self.t[rows]))
        if len(when) and len(dated):
            t, own = self.t[rows][dated], own[dated]
            left, right = np.searchsorted(when, t), np.searchsorted(when, t, "right")
            before = np.where(left > 0, t - when[np.maximum(left - 1, 0)], 9999)
            after = np.where(right < len(when), when[np.minimum(right, len(when) - 1)] - t, 9999)
            out[dated, GAP] = np.where(right - left - own > 0, 0, np.minimum(before, after))
            for column, span in ((MONTH, 30), (YEAR, 365)):
                out[dated, column] = np.searchsorted(when, t + span, "right") - np.searchsorted(when, t - span) - own
        return out

    def _ruled_out(self, rows: np.ndarray) -> np.ndarray:
        """Who a face can't be: someone confirmed in its photo (twins may repeat), or born after it was taken."""
        out = self.here[self.photo_no[rows]] & ~self.twins
        for j, day in self.born.items():
            out[:, j] |= (self.day[rows] > UNDATED) & (self.day[rows] < day)
        return out

    def _like_ignored(self, rows: np.ndarray) -> np.ndarray:
        """How alike the most alike ignored face from another photo is."""
        ignored = np.flatnonzero(self.kind == IGNORED)
        ignored = ignored[np.argsort(self.photo[ignored], kind="stable")]
        if not len(ignored) or not len(rows):
            return np.full(len(rows), -1, np.float32)
        s = self.vec[rows] @ self.vec[ignored].T
        lo, hi = np.searchsorted(self.photo[ignored], self.photo[rows]), np.searchsorted(self.photo[ignored], self.photo[rows], "right")
        for i in np.flatnonzero(hi > lo):
            s[i, lo[i]:hi[i]] = -1
        return s.max(1)

    def _like_named(self, rows: np.ndarray, person: np.ndarray, chance: np.ndarray) -> np.ndarray:
        """How alike the most alike face is that you named as the likeliest person. Only for faces near being named by the app."""
        out = np.full(len(rows), -1, np.float32)
        near = chance > .9
        for p in np.unique(person[near]):
            these, mine = near & (person == p), (self.kind == NAMED) & (self.who == p)
            if mine.any():
                out[these] = (self.vec[rows[these]] @ self.vec[mine].T).max(1)
        return out

    def _weigh(self, rows, evidence, out, ignored, tagged=None, others=None, hide=None):
        """The people weighed for each face: their columns, how alike overall, and the numbers the model sees."""
        near, avg, same = evidence[..., NEAR], evidence[..., AVG], evidence[..., SAME]
        like = np.maximum((avg + near) / 2, same - .12)   # the same day flatters: same light, same clothes
        like[out] = -1
        if hide is not None:
            like[np.arange(len(rows)), hide] = -1
        top = np.argsort(-(like if tagged is None else like + .2 * tagged), axis=1, kind="stable")[:, :WEIGHED]
        q = np.arange(len(rows))[:, None]
        mine, ranked = like[q, top], -np.sort(-like, axis=1)[:, :2]
        rival = np.where(mine >= ranked[:, :1], ranked[:, 1:], ranked[:, :1])
        if others is not None:                            # a face you said isn't them is someone else's
            rival = np.maximum(rival, others[q, top])
        e = evidence[q, top]
        x = np.concatenate([e[..., [AVG, NEAR, SAME]], np.log1p(np.maximum(e[..., GAP:], 0)),
                            np.stack([mine - rival, np.log1p(self.count[top]), np.repeat(ignored[:, None], WEIGHED, 1)], 2),
                            np.repeat(self.face[rows][:, None], WEIGHED, 1)], axis=2).astype(np.float32)
        return top, mine, x

    def _learn(self, rows: np.ndarray | None = None) -> None:
        """Learn what the evidence is worth, from faces you named and faces you ignored (`rows`: only from these)."""
        from sklearn.ensemble import HistGradientBoostingClassifier

        rng = np.random.default_rng(0)
        rows = np.arange(len(self.ids)) if rows is None else rows
        known = rows[(self.kind[rows] == NAMED) | (self.kind[rows] == AUTO)]
        ignored = rows[self.kind[rows] == IGNORED]
        known = rng.choice(known, min(LEARN_FROM, len(known)), replace=False)
        rows = np.concatenate([known, rng.choice(ignored, min(LEARN_FROM // 2, len(ignored)), replace=False)])
        n = len(known)
        evidence = np.stack([self._evidence(rows, p) for p in self.people], 1)
        who = np.full(len(rows), -1)
        who[:n] = np.searchsorted(self.people, self.who[known])
        out = self._ruled_out(rows)
        out[np.arange(n), who[:n]] = False
        like = self._like_ignored(rows)
        top, alike, x = self._weigh(rows, evidence, out, like)
        _, alike2, x2 = self._weigh(known, evidence[:n], out[:n], like[:n], hide=who[:n])   # their own person hidden
        # the easy ones teach little: count those that aren't close to anyone for more, strangers most
        hard = lambda x: np.where((x[:, 0, 0] < .55) & (x[:, 0, 1] < .65), 4.0, .5)
        weight = np.concatenate([hard(x[:n]), np.ones(len(rows) - n), 1.5 * hard(x2)])
        self.model = HistGradientBoostingClassifier(
            max_iter=100, max_leaf_nodes=15, min_samples_leaf=40, l2_regularization=2.0, early_stopping=False, random_state=0,
        ).fit(np.concatenate([x, x2]).reshape(-1, x.shape[2]),
              np.concatenate([(top == who[:, None]) & (alike > -1), np.zeros_like(alike2, bool)]).reshape(-1),
              sample_weight=np.repeat(weight, WEIGHED))

    def _ask(self, rows, evidence, out, ignored, tagged=None, others=None) -> np.ndarray:
        """(faces, people): how sure we are that it is them."""
        sure = np.zeros(out.shape, np.float32)
        if not len(rows):
            return sure
        top, alike, x = self._weigh(rows, evidence, out, ignored, tagged, others)
        if self.model is None:
            p = 1 / (1 + np.exp(-20 * (alike - .48)))
            if others is not None:
                p[others[np.arange(len(rows))[:, None], top] > alike] = 0
        else:
            p = self.model.predict_proba(x.reshape(-1, x.shape[2]))[:, 1].reshape(top.shape)
        p = np.where(alike > -1, p, 0)
        q = np.arange(len(rows))[:, None]
        if tagged is not None:   # the photo says they are in it: likelier, the fewer unnamed faces there are; never enough by itself
            photo = self.photo_no[rows]
            odds = p / np.maximum(1 - p, 1e-6) * (1 + TAGGED / np.bincount(photo)[photo][:, None] * tagged[q, top])
            p = np.maximum(p, np.minimum(odds / (1 + odds), .9))
        p = (p / np.maximum(p.sum(1, keepdims=True), 1)).astype(np.float32)   # as `best` holds it: compared below
        # one person, one face per photo: the surest one, and the others are them only if it isn't
        best = np.zeros(self.here.shape, np.float32)
        where = self.photo_no[rows][:, None], top
        np.maximum.at(best, where, p)
        sure[q, top] = np.where((p < best[where]) & ~self.twins[top], p * (1 - best[where]), p)
        return sure

    def groups(self, ids: list) -> list[list]:
        """Blurry, small and doubtful faces are left out: their prints all look alike. Measured with named faces mixed
        in: 1 group in 142 held two people, and 71% of one person's faces came together (linking faces at 0.82: 6%)."""
        from scipy.cluster.hierarchy import fcluster, linkage

        rows = np.array([self.row[i] for i in ids], int)
        size, _, _, det, blur = self.face[rows].T
        rows = rows[(size >= np.log1p(60)) & (det >= .65) & (blur >= np.log1p(60))]
        rows = rows[np.argsort(-self.face[rows, 0], kind="stable")][:10_000]   # ponytail: every pair is compared, 800 MB at 10,000; the rest get their turn as these are reviewed
        if len(rows) < 2:
            return []
        far = 1 - self.vec[rows] @ self.vec[rows].T
        labels = fcluster(linkage(far[np.triu_indices(len(rows), 1)], "average"), 1 - ALIKE, "distance")
        order = np.argsort(labels, kind="stable")
        parts = np.split(rows[order], np.flatnonzero(np.diff(labels[order])) + 1)
        return [[self.ids[r] for r in part] for part in parts if len(part) > 1]


_matcher = Matcher()
