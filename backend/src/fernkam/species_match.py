"""Which species is this? One answer for every photo without one, for Wildlife Review, Cull and File shoots.

A photo's BioCLIP vector is held against every species at once: each one's average picture, with whatever varies
between photos of one species (light, pose, background) counted less (linear discriminant analysis). The likeliest few
are then weighed by the closest approved photo of each, the closest photo that is not it (of no species, or one you said
isn't), how many it has, and what the photos like this one from the same shoot look like. What each clue is worth is
learned from the photos whose species you approved, every shoot judged without its own photos, from some of them again
as if you had no photo of their species yet, and from photos of no species: so the answer is a true chance, and can be
"none of these".

Measured on 39,473 photos of shoots it had not seen: 89% right, against 64% for the 40 nearest photos it replaced, and
99% of the 53% it is at least 95% sure of. Place, season, GBIF's records and how well a species' name fits the picture
added nothing to that. Of 15,322 photos of species it had no photo of, 18% got a wrong one it was 80% sure of.

The guesses are rows of tag_suggestions, so everything else just reads them: for a photo without a species, each one
at 5% or more (source 'model'); for a photo with an approved species, another one if the model, not having learned from
that photo, is 90% sure of it: it might be tagged wrong (source 'doubt'). `refresh` catches up with the database:
nothing if nothing changed, else 8 seconds, and about 30 the first time after a start. It keeps the vectors in
memory (190 MB for 125,000 photos).
"""
from __future__ import annotations

import asyncio
import logging

import numpy as np
from sqlalchemy import text

from fernkam.background import spawn
from fernkam.db.app_settings import get_setting, set_setting
from fernkam.face_match import unit

logger = logging.getLogger(__name__)

MODEL = "bioclip2"
# A species tag: Wildlife.<group>.<species ...>, not a fact tag, and not a sub-group such as
# Woodpeckers or Rattlesnakes (a tag with species under it).
# ponytail: "no children" is the test; a species given subspecies tags would stop counting as one.
SPECIES = ("t.path <@ 'Wildlife' AND nlevel(t.path) >= 3 AND NOT t.is_fact "
           "AND NOT EXISTS (SELECT 1 FROM tags c WHERE c.parent_id = t.id)")
WEIGHED = 8          # species weighed per photo: the right one is among the 8 likeliest for 97% of photos
ENOUGH = 200         # approved photos (of WEIGHED + 2 species, on 10 shoots) before this works; until then each tag learns alone
STRANGERS = 8000     # photos of no species learned from
LISTED, LIKELY, DOUBT = .05, .5, .9   # a guess worth keeping; more likely than not; sure enough to dispute an approved species

_PHOTOS = """
    SELECT p.id, p.album_path, coalesce(floor(extract(epoch FROM p.taken_at) / 86400), 0)::int, coalesce(c.model ILIKE '%scan%', false),
           vector_send(e.v)
    FROM photos p JOIN photo_embeddings e ON e.photo_id = p.id AND e.model = 'bioclip2' LEFT JOIN cameras c ON c.id = p.camera_id
    WHERE p.status = 1{} ORDER BY p.id"""
_LIVE = text(f"""SELECT p.id, e.created_at FROM photos p JOIN photo_embeddings e ON e.photo_id = p.id AND e.model = '{MODEL}'
    WHERE p.status = 1""")
_NAMED = f"FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id WHERE pt.verified_at IS NOT NULL AND {SPECIES}"
_BARRED = text(f"""SELECT r.photo_id, t.id FROM tag_rejections r JOIN tags up ON up.id = r.tag_id JOIN tags t ON t.path <@ up.path
    WHERE nlevel(up.path) > 1 AND {SPECIES}""")
_NOT_WILDLIFE = text("SELECT r.photo_id FROM tag_rejections r JOIN tags t ON t.id = r.tag_id WHERE t.path = 'Wildlife'")
_IN_WILDLIFE = text("SELECT DISTINCT pt.photo_id FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id WHERE t.path <@ 'Wildlife' AND NOT t.is_fact")
# What the guesses depend on, and how many there are (approving takes one away, undoing that does not bring it back):
# if this is as it was when they were saved, they still hold.
_STATE = text(f"""SELECT (SELECT count(*) || ' ' || coalesce(max(pt.verified_at)::text, '') {_NAMED}),
    (SELECT count(*) || ' ' || coalesce(max(rejected_at)::text, '') FROM tag_rejections),
    (SELECT count(*)::text FROM tag_suggestions s JOIN tags t ON t.id = s.tag_id WHERE s.source = 'model' AND {SPECIES}),
    (SELECT count(*) || ' ' || coalesce(max(e.created_at)::text, '') FROM photo_embeddings e JOIN photos p ON p.id = e.photo_id
     WHERE e.model = '{MODEL}' AND p.status = 1)""")

_lock = asyncio.Lock()
_matcher: Matcher | None = None
_soon: asyncio.Task | None = None   # a run that has yet to begin


async def _states(db) -> tuple[list[str], list[str]]:
    """_STATE now, and as it was when the guesses were saved ([""]: never)."""
    return list((await db.execute(_STATE)).one()), (await get_setting(db, "species_state") or "").split(" | ")


async def refresh(db, learn: bool = False) -> bool:
    """Bring the guesses up to date with the photos you have and what you approved and rejected; `learn`: also learn
    afresh what each clue is worth. False if there are too few approved photos for this. Commits."""
    global _matcher
    async with _lock:
        state, saved = await _states(db)
        if state == saved and not learn:
            return True
        named = (await db.execute(text(f"SELECT pt.photo_id, pt.tag_id {_NAMED} ORDER BY 1, 2"))).all()
        if len(named) < ENOUGH:
            return False
        m, _matcher = _matcher or Matcher(), None   # put back when it is done: one that fails half way is not used again
        live = (await db.execute(_LIVE)).all()
        new = [i for i, made in live if i not in m.row or made > m.seen]   # or turned, say: its vector was made again
        if new:
            m.add((await db.execute(text(_PHOTOS.format(" AND p.id = ANY(:ids)" if m.row else "")), {"ids": new} if m.row else {})).all())
            m.seen = max(made for _, made in live)
        barred = (await db.execute(_BARRED)).all()
        not_wild = (await db.execute(_NOT_WILDLIFE)).scalars().all()
        in_wild = (await db.execute(_IN_WILDLIFE)).scalars().all() if learn or m.model is None else None
        got = await asyncio.get_running_loop().run_in_executor(None, m.guess, [i for i, _ in live], named, barred, not_wild, in_wild)
        _matcher = m
        if got is None:
            return False
        await _save(db, *got)
        state[2] = (await _states(db))[0][2]
        await set_setting(db, "species_state", " | ".join(state))
        await db.commit()
        return True


async def catch_up(db) -> bool:
    """Guess photos that came since the last run, if any. Whatever else changed (what you approved or rejected, a photo
    you deleted) is not waited for: True while better guesses are on their way from that."""
    state, saved = await _states(db)
    if state[-1].partition(" ")[2] > saved[-1].partition(" ")[2]:   # a newer vector
        await refresh(db)
        return False
    if state != saved:
        refresh_soon()
    return state != saved


def refresh_soon() -> None:
    """After a save, in the background: what you save in the next seconds shares the run."""
    global _soon
    if _soon is None:
        _soon = spawn(_run_soon(), name="fernkam-species")


async def _run_soon() -> None:
    global _soon
    from fernkam.db.session import async_session_factory
    await asyncio.sleep(2)
    _soon = None   # a save from here on starts another
    try:
        async with async_session_factory() as db:
            await refresh(db)
    except Exception as exc:  # noqa: BLE001 — the next save, scan or visit catches up
        logger.warning("guessing species after a save failed: %s", exc)


async def in_use(db) -> bool:
    return await get_setting(db, "species_state") is not None


async def answers_for(db, tag_id: int) -> bool:
    """Whether this tag is a species whose photos are found here, not by a model of its own (tag_learning)."""
    return await in_use(db) and bool((await db.execute(text(f"SELECT {SPECIES} FROM tags t WHERE t.id = :t"), {"t": tag_id})).scalar())


async def _save(db, guesses: list, doubts: list, own: list) -> None:
    """guesses, doubts: (photo, species, sure); own: (photo, species, how sure it is of the species approved there)."""
    cols = lambda rows: dict(zip("pts", (list(c) for c in zip(*rows)))) if rows else {"p": [], "t": [], "s": []}
    rows = "unnest(CAST(:p AS bigint[]), CAST(:t AS int[]), CAST(:s AS real[])) AS n(photo_id, tag_id, score)"
    for source, found in (("model", guesses), ("doubt", doubts)):
        await db.execute(text(f"""
            DELETE FROM tag_suggestions s USING tags t WHERE t.id = s.tag_id AND s.source = '{source}' AND {SPECIES}
              AND NOT EXISTS (SELECT 1 FROM {rows} WHERE n.photo_id = s.photo_id AND n.tag_id = s.tag_id)"""), cols(found))
        await db.execute(text(f"""
            INSERT INTO tag_suggestions AS s (photo_id, tag_id, score, source) SELECT n.*, '{source}' FROM {rows}
            ON CONFLICT (photo_id, tag_id) DO UPDATE SET score = EXCLUDED.score, source = EXCLUDED.source
            WHERE s.source <> EXCLUDED.source OR abs(s.score - EXCLUDED.score) > .004"""), cols(found))
    # Tag Review's "most doubtful first", for tags that came with the files and wait for your approval
    await db.execute(text(f"""UPDATE photo_tags pt SET model_score = s.score FROM tag_suggestions s JOIN tags t ON t.id = s.tag_id
        WHERE {SPECIES} AND pt.photo_id = s.photo_id AND pt.tag_id = s.tag_id AND pt.verified_at IS NULL
          AND pt.model_score IS DISTINCT FROM s.score"""))
    if own:   # and for approved ones; what each species learned alone is no longer used
        await db.execute(text(f"""UPDATE photo_tags pt SET model_score = n.score FROM {rows}
            WHERE pt.photo_id = n.photo_id AND pt.tag_id = n.tag_id AND abs(coalesce(pt.model_score, 9) - n.score) > .05"""), cols(own))
        await db.execute(text(f"DELETE FROM tag_models m USING tags t WHERE t.id = m.tag_id AND {SPECIES}"))


class Matcher:
    def __init__(self) -> None:
        self.row: dict = {}                  # photo id → its place in the arrays below
        self.seen = None                     # when the newest vector was made
        self.ids = self.shoot = np.zeros(0, int)
        self.top: list = []                  # its top folder
        self.vec = np.zeros((0, 0), np.float16)
        self.shoots: dict = {}
        self.strangers = np.zeros(0, int)    # photos of no species, and how like the closest one (of another shoot) each photo is
        self.plain = np.zeros(0, np.float32)
        self.never = np.zeros(0, int)        # photos you said are no wildlife, and by species the ones you said aren't it
        self.nots: dict = {}
        self.model = None
        self.doubts: list = []               # approved photos that look like another species: (photo, species, other, how sure)
        self.own: list = []                  # and how sure we are of each approved species, when just learned

    def add(self, rows: list) -> None:
        for i, *_, vec in rows:
            if i in self.row:
                self.vec[self.row[i]] = unit([vec])[0]
        rows = [r for r in rows if r[0] not in self.row]
        if not rows:
            return
        ids, album, day, scan, vec = zip(*rows)
        self.row.update(zip(ids, range(len(self.row), len(self.row) + len(ids))))
        self.ids = np.append(self.ids, ids)
        # A shoot is a day; a slide scan and an undated photo carry the day they were scanned, or 1970: folder and day.
        self.shoot = np.append(self.shoot, [self.shoots.setdefault(d if d > 1 and not s else (a, d), len(self.shoots))
                                            for a, d, s in zip(album, day, scan)])
        self.top += [a.split("/")[0] for a in album]
        vec = unit(vec).astype(np.float16)
        self.vec = np.concatenate([self.vec, vec]) if len(self.vec) else vec

    def guess(self, live: list, named: list, barred: list, not_wild: list, in_wild: list | None):
        """What _save wants, or None: too few shoots or species. `in_wild` (the photos with any wildlife tag) is given when
        there is learning to do."""
        at = self.row.get
        named = np.array([(at(p), t) for p, t in named if p in self.row])
        have = np.unique(named[:, 0])
        if len(np.unique(named[:, 1])) < WEIGHED + 2 or len(np.unique(self.shoot[have])) < 10:
            return None
        live = np.array([at(p) for p in live])
        never = np.array([at(p) for p in not_wild if p in self.row], int)
        no = {(at(p), t) for p, t in barred if p in self.row}
        self.never, self.nots, self.own = np.setdiff1d(never, have), {}, []
        for p, t in no:
            self.nots.setdefault(t, []).append(p)
        if in_wild is not None:
            self._learn(live, named, have, np.array([at(p) for p in in_wild if p in self.row], int))
        todo = np.setdiff1d(np.setdiff1d(live, have), never)
        clue, who = self._weigh(named, todo)
        sure = _sure(self.model, clue)
        r, c = np.nonzero(sure >= LISTED)
        found = [(todo[i], int(who[i, j]), float(sure[i, j])) for i, j in zip(r, c)]
        right, alive = set(map(tuple, named.tolist())), set(live.tolist())
        doubts = [(p, t, s) for p, was, t, s in self.doubts if p in alive and (p, was) in right and (p, t) not in right]
        by_id = lambda rows: [(int(self.ids[p]), t, s) for p, t, s in rows if (p, t) not in no]
        return by_id(found), by_id(doubts), by_id(self.own)

    def _learn(self, live, named, have, in_wild) -> None:
        """Learn what the clues are worth, from every approved photo against the species as they look without its shoot.
        Photos of no species: from the top folders where hardly any photo has one. Then a second look at the approved
        species, by what the other half of the shoots taught: how sure we are of each, and where we would say another."""
        from sklearn.ensemble import HistGradientBoostingClassifier

        top = np.unique(np.array(self.top), return_inverse=True)[1]
        some = np.bincount(top[have], minlength=top.max() + 1) / np.maximum(np.bincount(top[live], minlength=top.max() + 1), 1)
        none = np.setdiff1d(live[some[top[live]] < .05], in_wild)
        self.strangers, self.plain = np.random.default_rng(0).permutation(none)[:STRANGERS], np.zeros(0, np.float32)
        q = np.concatenate([have, np.union1d(self.strangers, self.never)])
        clue, who = self._weigh(named, q, apart=True)
        right = _is_in(q, who, named)
        new = have[self.shoot[have] % 9 == 0]   # one shoot in nine once more, as if its species were not among yours yet
        q, clue, who = map(np.concatenate, zip((q, clue, who), (new, *self._weigh(named, new, apart=True, hide=True))))
        right = np.concatenate([right, np.zeros((len(new), WEIGHED), bool)])

        def fit(some):
            x = clue[some]; use = x[:, :, 0] >= 0
            return HistGradientBoostingClassifier(max_iter=250, learning_rate=.06, max_leaf_nodes=15, min_samples_leaf=60,
                                                  l2_regularization=2, random_state=0).fit(x[use], right[some][use])

        sure = np.zeros(who.shape, np.float32); odd = self.shoot[q] % 2 == 1
        for half in odd, ~odd:
            sure[half] = _sure(fit(~half), clue[half])
        mine = (sure * right).max(1)[:len(have)]; best = sure.max(1)[:len(have)]; other = who[np.arange(len(q)), sure.argmax(1)]
        self.own = [(p, t, float(mine[i])) for i, (p, t) in zip(np.searchsorted(have, named[:, 0]), named.tolist())]
        species = dict(named.tolist())
        self.doubts = [(int(have[i]), species[int(have[i])], int(other[i]), float(best[i]))
                       for i in np.flatnonzero((best >= DOUBT) & (mine < LISTED))]
        self.model = fit(slice(None))

    def _weigh(self, named: np.ndarray, q: np.ndarray, apart: bool = False, hide: bool = False):
        """The photos `q` against the species of these approved (photo, species) pairs: the clues for the likeliest
        species of each, (len(q), WEIGHED, 12), and those species. A first clue of -1: not worth weighing.
        `apart`: against the species as they look without the photo's own shoot; `hide`: against all but its own species."""
        order = np.lexsort((self.shoot[named[:, 0]], named[:, 1]))
        ref, (species, c) = named[order, 0], np.unique(named[order, 1], return_inverse=True)
        first = np.searchsorted(c, np.arange(len(species) + 1)); count = np.diff(first)
        x = self.vec[ref].astype(np.float32)
        total = np.add.reduceat(x, first[:-1], axis=0); mean = total / count[:, None]
        spread = x - mean[c]; spread = spread.T @ spread / len(x); d = len(spread)
        spread = np.linalg.inv(.9 * spread + .1 * np.trace(spread) / d * np.eye(d)).astype(np.float32)
        w = mean @ spread; bias = .5 * (w * mean).sum(1)
        alike = np.linalg.norm(mean, axis=1)   # low for a species with scenery and the like among its photos
        if apart:   # every species without each of its shoots
            pair, start, size = np.unique(c * len(self.shoots) + self.shoot[ref], return_index=True, return_counts=True)
            kind, shoot = np.divmod(pair, len(self.shoots)); rest = count[kind] - size
            m = (total[kind] - np.add.reduceat(x, start, axis=0)) / np.maximum(rest, 1)[:, None]; m_w = m @ spread
            m_bias = np.where(rest > 0, .5 * (m_w * m).sum(1), 1e9); m_alike = np.linalg.norm(m, axis=1)
            pair_of = np.repeat(np.arange(len(pair)), size); rng = np.random.default_rng(0)

        top = np.zeros((len(q), WEIGHED), int); clue = np.zeros((len(q), WEIGHED, 12), np.float32)
        by_shoot = np.argsort(self.shoot[q], kind="stable")
        shoots = np.split(by_shoot, np.flatnonzero(np.diff(self.shoot[q][by_shoot])) + 1)
        batch, n = [], 0
        for piece in [s[a:a + 2000] for s in shoots for a in range(0, len(s), 2000)] + [None]:
            if piece is not None:
                batch.append(piece); n += len(piece)
                if n < 2000:
                    continue
            if not n:
                break
            r = np.concatenate(batch); v = self.vec[q[r]].astype(np.float32)
            look = v @ w.T - bias
            many, near = np.tile(count, (len(v), 1)), np.tile(alike, (len(v), 1)); a = 0
            if apart:   # the other species lack a shoot too, any: or lacking photos would tell which is the right one
                g = pair_of[first[:-1] + (rng.random(look.shape) * count).astype(int)]
                many, near = np.where(rest[g] > 0, rest[g], many), np.where(rest[g] > 0, m_alike[g], near)
                for b in batch:
                    z = slice(a, a + len(b)); a += len(b); g = np.flatnonzero(shoot == self.shoot[q[b[0]]])
                    look[z, kind[g]] = v[z] @ m_w[g].T - m_bias[g]
                    many[z, kind[g]], near[z, kind[g]] = np.maximum(rest[g], 1), m_alike[g]
            if hide:
                look[_is_in(q[r], np.broadcast_to(species, look.shape), named)] = -1e9
            t = np.argpartition(-look, WEIGHED, 1)[:, :WEIGHED]
            chance = np.exp(look - look.max(1, keepdims=True)); chance /= chance.sum(1, keepdims=True)
            mates = np.zeros_like(chance); a = 0
            for b in batch:   # what the other photos like it from the shoot look like
                z = slice(a, a + len(b)); a += len(b)
                if len(b) > 1:
                    like = np.clip(v[z] @ v[z].T - .6, 0, None) ** 2; np.fill_diagonal(like, 0)
                    mates[z] = like @ chance[z] / np.maximum(like.sum(1, keepdims=True), 1e-6)
            get = lambda m: np.take_along_axis(m, t, 1)
            top[r] = t
            clue[r, :, :8] = np.stack([get(chance), get(look), _lead(get(look)), get(mates), _lead(get(mates)), np.log(get(many)),
                                       np.repeat(look.max(1)[:, None], WEIGHED, 1), get(near)], 2)
            batch, n = [], 0
        clue[(clue[:, :, 0] < .01) & (clue[:, :, 3] < .01), 0] = -1
        # the closest approved photo of each species still in it, and the closest one that is not it: one of no species,
        # or one you said isn't it
        each = np.arange(len(self.ids))
        self.plain = np.append(self.plain, self._closest(each[len(self.plain):], self.strangers, self.shoot))   # also of new photos
        plain = np.maximum(self.plain[q], self._closest(q, self.never, each))
        i, j = np.nonzero(clue[:, :, 0] >= 0); o = np.argsort(top[i, j], kind="stable"); i, j = i[o], j[o]
        at = np.searchsorted(top[i, j], np.arange(len(species) + 1))
        for s in np.flatnonzero(np.diff(at)):
            k = slice(at[s], at[s + 1]); r, k = i[k], j[k]
            clue[r, k, 8] = self._closest(q[r], ref[first[s]:first[s + 1]], self.shoot if apart else each)
            clue[r, k, 10] = np.maximum(plain[r], self._closest(q[r], self.nots.get(int(species[s]), []), each))
        clue[:, :, 9] = _lead(clue[:, :, 8])
        clue[:, :, 11] = clue[:, :, 8] - clue[:, :, 10]
        return clue, species[top]

    def _closest(self, q: np.ndarray, ref, same: np.ndarray) -> np.ndarray:
        """How alike the most alike photo among `ref` is, for each of the photos `q`. Not one with the same `same`."""
        out = np.zeros(len(q), np.float32); ref = np.asarray(ref, int); v = self.vec[ref].astype(np.float32).T
        for a in range(0, len(q) if len(ref) else 0, 4000):
            r = q[a:a + 4000]; alike = self.vec[r].astype(np.float32) @ v
            alike[same[r][:, None] == same[ref]] = 0
            out[a:a + 4000] = alike.max(1)
        return out


def _sure(model, clue: np.ndarray) -> np.ndarray:
    use = clue[:, :, 0] >= 0
    out = np.zeros(use.shape, np.float32)
    out[use] = model.predict_proba(clue[use])[:, 1]
    return out / np.maximum(out.sum(1, keepdims=True), 1)


def _lead(v: np.ndarray) -> np.ndarray:
    """Each value over the best of the others in its row."""
    two = np.partition(v, -2, 1)[:, -2:]
    return v - np.where(v >= two[:, 1:], two[:, :1], two[:, 1:])


def _is_in(q: np.ndarray, who: np.ndarray, named: np.ndarray) -> np.ndarray:
    """Whether each photo's (row's) species there are approved ones of it."""
    big = max(int(named[:, 1].max()), int(who.max())) + 1
    return np.isin(q[:, None] * big + who, named[:, 0] * big + named[:, 1])
