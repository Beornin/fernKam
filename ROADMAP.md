# fernKam Roadmap

**Thesis:** digiKam is a file browser that remembers things. fernKam is a search
engine that happens to hold files.

digiKam cannot follow us here, and not for lack of effort — it is
architecturally unable to use this hardware:

- `grep -rl "faiss|hnsw|ivfflat|ANN" core/` over the full digiKam source →
  **zero hits.** No approximate nearest-neighbour anywhere. Face matching is a
  linear scan that degrades as the library grows.
- CUDA appears in exactly one path (OpenCL via OpenCV DNN, face extraction).
  Thumbnails, RAW decode, and scanning are all CPU-bound.

fernKam already runs Postgres + pgvector with working HNSW indexes over 79k face
vectors, on a 24 GB GPU. That is the whole advantage. Everything below compounds
on it.

---

## Where it is at today

Measured against the live catalogue, not estimated.

| | | |
|---|---|---|
| photos catalogued | 116,232 | |
| photos with **zero tags** | **60,755 (52%)** | invisible except by folder/date |
| photos with title or caption | 3,825 (3%) | full-text search covers 3% of the library |
| photos rated > 0 | **73 (0.06%)** | the cull loop effectively does not exist |
| folders hand-maintained | 3,870 | |
| faces detected | 79,263 across 42,576 photos | |
| face embeddings | 79,261 | matched in memory since 2026-12-25, no index needed |
| people known | 78 | |
| faces **awaiting review** | **23,628** | 52% have a same-person peer — untagged people, see Phase 1 |
| photos with a face but nobody named | **5,883** | browsable via the `unnamed_faces` filter (Phase 1) |
| photo-level embeddings | **CLIP 512-d + HNSW** | powers semantic search, tag propagation, near-dupes (Phase 2) |
| database size | **34 GB -> 1,775 MB** | thumbnails moved to disk (Phase 0.2) |
| no-op rescan | **7,632 s -> 11.8 s** | 647x, skips unchanged files (Phase 0.1) |

Legend: DONE / PARTIAL / TODO

---

## Phase 0 — Delete · DONE

No new features. Pure removal, largest speed win in the plan.

| # | Change | Effect | Status |
|---|---|---|---|
| 0.1 | Skip unchanged files during scan | **7,632 s → 11.8 s (647x)** | DONE |
| 0.2 | Move `photo_thumbnails` out of Postgres to disk | **34 GB DB → 2.2 GB** | DONE |
| 0.3 | Drop `people` table (0 rows) and `audit_log` (0 rows) | dead schema | DONE |
| 0.4 | Drop `ix_photos_exif_gin` (25 MB, 0 scans) + 4 other unused indexes | write overhead | DONE |

**0.1 root cause.** In `importers/filesystem.py`, every known file was appended
to `existing_to_update` unconditionally. The stat'd `mtime` was captured and then
never compared against the stored `file_modified_at_sync`, so exiftool re-read
all 122k files on every scan. That column was already populated on
**116,232 / 116,232** rows, so no backfill was needed.

Measured after the change, dry-running the real walk over the live library:

```
preload 116,232 rows: 0.3s
walk 6,601 dirs:     11.5s
  NEW (import)              1
  CHANGED (re-read)         0
  UNCHANGED (SKIPPED) 116,184   <- previously all re-read via exiftool
```

Forcing a full metadata re-read is still available separately via
`/sync/metadata` (`refresh_metadata_from_files`), so nothing was lost.
Covered by `backend/tests/test_scan_skip.py`.

**0.2 — where thumbnails go, and why it stays snappy.**

Destination is already defined: `thumb_cache_path()` computes
`data/thumbnails/{id % 1000}/{id}_{size}.webp`, and `THUMB_CACHE_DIR` is already
configured. 431,495 files across 1000 buckets is ~432 per directory. Nothing new
to design — `get_or_create_thumbnail()` writes files today, the path just is not
wired into the media router, which reads from the DB instead.

Measured, 300 reads per size on this machine:

| size | Postgres | disk | avg bytes |
|---|---|---|---|
| sm | 0.48 ms | **0.082 ms** | 8 KB |
| md | 0.66 ms | **0.075 ms** | 26 KB |
| lg | 0.69 ms | **0.081 ms** | 80 KB |
| xl | 0.82 ms | **0.090 ms** | 152 KB |

Disk is 7–9x faster and flat across size; Postgres scales with TOAST chunk count
(an xl thumbnail is 152,236 bytes = **76 chunks per read**). But both are fast in
absolute terms, so **latency is not the reason to move.** The reasons are:

1. **Connection pool — this is the one that is actually felt.** Pool is 20 + 30
   overflow. All four sizes are in real use (xl to inspect detail without opening,
   sm to scan for something specific), so changing size re-requests every visible
   tile at a new URL. Simulating one slider move to xl — 42 tiles at once, with the
   grid's own catalogue query racing them:

   | | catalogue query | burst total |
   |---|---|---|
   | idle pool | 0.67 ms | — |
   | **42 xl in flight via Postgres** | **19.19 ms** | 19 ms |
   | 42 xl in flight from disk | 2.55 ms | 5 ms |

   **29x slower.** The query populating the grid queues behind 42 thumbnail reads
   for the same 50 connections. On disk, reads go through the executor threadpool
   and never take a connection.
2. **Backups.** `backup.py` runs plain `pg_dump` with no table exclusion, so
   every backup dumps all 31 GB of TOAST. Thumbnails are regenerable cache.
3. **`shared_buffers` is 2 GB** and 31 GB of thumbnail TOAST churns through it,
   evicting real catalogue pages.

Browsing is already cached client-side (`Cache-Control: public, max-age=86400`),
so re-scrolling never hits the server for 24 h. The difference only shows on cold
first paint.

**Cost of the move, as built:** the FK was `ON DELETE CASCADE`, so photo deletion
used to clean up thumbnails for free. In practice this mattered less than
expected — `dedup.py` and `photos.py` both *soft*-delete (`status = 0`), so the
cascade never fired for them. Only the scanner's removed-file cleanup hard-deletes
rows, so that is the single site calling `delete_thumbnails_from_disk()`.
`reset-db` also clears the cache directory, which its `TRUNCATE` would otherwise
orphan.

Writes go to a unique temp name and `os.replace()` into place, so a concurrent
reader never sees a half-written file.

**Deleted with this item:** `get_thumbnail_from_db`, `store_thumbnail_to_db`, and
`get_or_create_thumbnail` (48 lines, zero callers). `thumbnails.py` is net −71
lines despite gaining the three disk functions.

**Result, verified.** 431,495 thumbnails copied out in 557 s (28.3 GB), then
checked before dropping anything: all 431,495 rows had a matching file, and a
500-row random sample was byte-identical. Migration `0024` then dropped the
table.

```
database size:  34 GB  ->  1,775 MB
largest table:  photo_thumbnails 32 GB  ->  faces 1,488 MB
```

Served over HTTP, all four cached sizes return in 2.6-4.3 ms and decode as valid
WebP at the right dimensions (240x162 / 480x324 / 960x648 / 1440x973). The miss
path was exercised with an `xxl` that had never been generated: 1.36 s to build
and it correctly wrote `<id>_xxl.webp` into the cache.

**Two one-line wins that do not require the move:**
`ALTER TABLE photo_thumbnails ALTER COLUMN data SET STORAGE EXTERNAL` (storage is
currently `x`/EXTENDED, so Postgres attempts pglz compression on every write of
already-compressed WebP and gains nothing; new rows only), and
`pg_dump --exclude-table=photo_thumbnails` to strip 31 GB from every backup.
Both became moot once the table was dropped outright (migration `0024`).

**0.3 / 0.4 — what was removed** (migration `0023`).

`people` held 0 rows and `faces.person_id` 0 non-null values; the people feature
runs entirely on `tags.is_person` + `faces.person_tag_id`, so the table and its
FK column were never written by any code path. `audit_log` held 0 rows. Both ORM
models, the `Face.person` relationship, and the `people`/`audit_log` entries in
`reset-db` went with them.

Indexes dropped, all reporting 0 scans in `pg_stat_user_indexes`:
`ix_photos_exif_gin` (25 MB), `ix_photos_imported_at` (8.4 MB), `ix_photos_city`,
`ix_photos_country_code`, `ix_photos_duration_secs`.

Verified after migrating: `people`/`audit_log`/`faces.person_id` gone, all five
indexes gone, and `ix_photos_search_tsv`, `ix_faces_embedding_v_hnsw`,
`ix_photos_sha256`, `ix_photo_tags_tag_id` still present with 79,263 faces and
116,232 photos readable.

**One bug introduced and caught here:** 0.1 changed `existing_photos` values from
a bare id to an `(id, mtime)` tuple, which silently broke the scanner's
removed-file cleanup where it unpacked the value as `photo_id`. Fixed, and the
per-row deletes were batched into one `IN (...)` while open.

**One pre-existing bug found here.** Verifying 0.2 needed the server running, and
it died on startup with no usable error. Cause: `api/app.py` prints U+2713/U+2717
marks in its startup banner, which a cp1252 Windows console cannot encode — and
two of those prints sit in `except` blocks, so a real failure raised
`UnicodeEncodeError` *while reporting itself* and killed the worker with the
actual cause hidden. Fixed once at the stream rather than six times at the call
sites: `sys.stdout`/`sys.stderr` are reconfigured to UTF-8 with
`errors="replace"` at import, so they can never raise on encoding again.
Verified by starting under a forced `PYTHONIOENCODING=cp1252`.

---

## Catalogue integrity — duplicate photo rows (migration 0026)

A photo that would not open no matter how often the library was rescanned. The
row pointed at `AA_RAW/…/jpg/_DSC2575.jpg`, the file had since been moved to the
portfolio, and rescanning never cleared it.

**Cause.** `scan_library` builds `existing_photos` as a dict keyed by
`(album_path, filename)`. A dict collapses duplicates, so a second row for the
same file is invisible to every phase of the scan — never matched against disk,
never refreshed, never deleted. It accumulates permanently.

Two scans running at once is all it takes; each sees the file as new and
inserts it. The scan history showed exactly that: runs two minutes apart
importing +2,952 and +2,852.

```
before   121,253 rows   2,833 duplicated (album_path, filename) groups
after    118,420 rows           0
AA_RAW/20260919_00028/jpg:  824 rows -> 412, against 412 files on disk
```

Cost of the cleanup, measured: 1 face record (re-detectable), 0 tags, 0
embeddings, 0 ratings — the duplicate copies were empty because the real work
had attached to the first row.

**Fix.** A unique index on `(album_path, filename)`. Fixing the importer would
mean trusting every future caller; the index cannot be bypassed. Verified that a
duplicate insert is now rejected, and covered by
`backend/tests/test_no_duplicate_photos.py`.

**Concurrency guard (follow-up).** The unique index makes the *corruption*
impossible, but two scans at once is still wasted work and a scan racing a
file-move can delete rows for files that merely moved. Rather than a queue —
persistence, ordering, a worker loop, starvation, all for one person who
occasionally clicks twice — only the four tasks that touch the filesystem now
exclude each other:

```
scan_library · workflow_sorting · workflow_remove_nonkeep_raw · workflow_move_raws
```

Everything else keeps running alongside. Serialising the whole app would mean
not being able to search during a 20-minute embed, which is a worse app for no
safety gain — embedding, search, face work and geocoding only *read* files.

The check lives inside `create_task`, not at each call site, so an endpoint
written later cannot forget it; `TaskConflict` maps to HTTP 409 via one handler
in `api/app.py`. `cancel_stale_tasks()` already clears "running" rows at
startup, so a crash cannot leave the guard stuck on.

Verified live: a second scan returns 409 naming the running task, a *different*
file workflow also returns 409, and semantic search, embed status and the photo
grid all return 200 throughout. Covered by
`backend/tests/test_task_conflict.py`.

**Also fixed:** the scan's completion message reported only imports, refreshes
and faces, so a scan that removed 400 stale rows read identically to one that
did nothing — which is why rescanning never appeared to help. It now reports
removals and unchanged counts.

---

## Phase 1 — Find and tag the people who are not tagged yet · DONE

> **Rewritten twice, both times because a measurement was wrong.** The first
> draft proposed bulk-archiving 96% of the review queue, based on similarity to
> known-person *centroids* — which answers "is this someone already tagged?",
> not "is this a person who appears repeatedly?" Measured face-to-face, 52% of
> the queue has a same-person peer at >= 0.60, so that would have discarded
> ~11,800 real faces. Dropped. The second draft recommended clustering at
> threshold 0.65 on the strength of a "largest cluster 221" measurement that
> turned out to be an artifact — see **The measurement trap** below.

**Nothing here removed anything that worked.** Face scanning, rescanning,
manual tagging, and the confirm-then-rematch loop are all intact.

### What already worked (verified, not rebuilt)

Confirming a face spawns `_auto_confirm_similar(person_tag_id, [face_id])`,
which searches every unreviewed face against the newly confirmed one **used
directly as a seed**, with a TWINS carve-out and a one-person-per-photo guard.
The "new face feeds back into finding others" behaviour was already wired.

Labelling a whole cluster also already existed in the review UI
(`assignClusterTo()`, with per-face deselection plus ignore/delete). Item 1.4
needed no code.

### The measurement trap

`_rebuild_face_clusters` uses `LIMIT :k` as a **bind parameter**. Postgres
cannot plan for an unknown limit, so it performs an **exact** nearest-neighbour
scan rather than using the HNSW index. Reproducing the query offline with a
*literal* `LIMIT 10` silently switches to approximate search, under-retrieves
neighbours, and reports far smaller components than production actually builds:
**6,390 edges vs 14,263** at the same threshold and gates.

Every "largest cluster" figure in the first analysis came from that approximate
path and was optimistic by roughly 5x. Re-measured with exact search:

| thresh | clusters | faces in | largest | <= 20 faces |
|---|---|---|---|---|
| 0.65 | 1,138 | 4,374 | **1,236** | 1,136 |
| 0.72 | 858 | 2,665 | 645 | 856 |
| 0.78 | 602 | 1,656 | 287 | 601 |
| **0.82** | **452** | **1,131** | **112** | **451** |
| 0.86 | 315 | 716 | 12 | 315 |

At every setting only one or two components are oversized and the rest are
already small, so the threshold really chooses how much chaining to tolerate in
the single worst cluster. 0.82 is the default: 0.86 is cleaner but gives up 40%
of the clusters for it.

### Why one cluster held 1,440 faces

Sharpness, not the threshold. That component spanned **1,434 distinct photos
from 2006 to 2026 across every album**:

| | blob | other clusters |
|---|---|---|
| avg width | 564 px | 344 px |
| avg det_score | 0.75 | 0.81 |
| **avg blur_score** | **94.9** | **169.9** |

Large faces, half as sharp. An out-of-focus face's embedding collapses toward a
generic mean, so every blurry face resembles every other one regardless of
identity. `blur_score` was already computed on every face and never used as a
clustering gate.

### Items

| # | Change | Result | Status |
|---|---|---|---|
| 1.1 | `blur_score` + `det_score` gates in `_rebuild_face_clusters` | blur gate added; `min_det` had been measured with but never wired | DONE |
| 1.2 | Cluster `suggested` faces, not just `unconfirmed` | 255 previously-ineligible faces now cluster | DONE |
| 1.3 | Rebuild clusters (stale since 2026-07-29) | 452 clusters, largest cohesion **0.629** (was 0.343) | DONE |
| 1.4 | Label a whole cluster at once | already existed — no code written | DONE |
| 1.5 | Refresh the person centroid on manual confirm | both confirm paths unified | DONE |
| 1.6 | Find photos with a face but nobody named | `unnamed_faces` filter — **5,883 photos**, exact match to ground truth | DONE |

**1.5 found a second bug.** There were *two* manual-confirm paths, and the batch
one skipped its background job entirely for more than 5 faces — so **labelling a
cluster never refreshed that person's centroid**. Both now route through one
`_relearn_person_bg`, which always refreshes the centroid and skips only the
seed propagation for large batches (that part would hammer the DB).

**1.6 reuses the photo grid** rather than adding a page: one `unnamed_faces`
filter in `PhotoFilters` plus one option in the existing Faces dropdown, so
those photos are browsable with every tool that already exists.

### Result

```
before (7 weeks stale):  3,883 faces  1,267 clusters  largest 1,041 (cohesion junk)
after:                   1,131 faces    452 clusters  largest   112 (cohesion 0.629)
                         sizes: [112, 8, 7, 6, 6, 6, 5, 5, 5, 5]
```

Fewer faces clustered, but the old count was mostly one garbage component. Every
cluster now holds faces that genuinely belong together — the largest at 0.629
and second at 0.829 internal similarity are both plausibly single people.

Faces that never cluster stay reachable through manual tagging and the existing
per-face suggestion flow. Clustering is an accelerator, not the only path.

The pre-rebuild mapping is preserved in `face_clusters_backup_pre_phase1`; drop
it once the new clusters have proven themselves in review.

---

## Phase 2 — Smart auto-tagging · DONE

The flagship, and the part digiKam structurally cannot follow (zero ANN code in
its entire source). All four features ride on **one** column — `photos.embedding_v`,
a 512-d CLIP vector — and one HNSW index.

### Model choice: no new ML stack

CLIP ViT-B/32 runs through **onnxruntime, already a dependency** (the face
pipeline uses it), so nothing heavyweight was added. Both ONNX towers emit the
*projected* 512-d vectors, so image and text embeddings share one space and
compare directly with pgvector cosine distance — no separate projection step.

Only one new dependency: `tokenizers` (small Rust wheel) for CLIP's BPE.
Hand-rolling that is ~150 lines of bug farm.

The 606 MB of model files download on first use into `data/models/clip`,
mirroring how InsightFace caches `buffalo_l`. They are deliberately **not**
bundled into the PyInstaller build, which would add 606 MB to the exe.

Measured on the 3090: **~215 img/s** raw inference, ~92/s end-to-end including
image load. Embeddings are computed from the cached 480px thumbnails rather than
the originals — CLIP crops to 224px anyway, so decoding a 100 MB RAW to feed it
would be pure waste. Phase 0.2 putting thumbnails on disk is what makes this cheap.

### Items

| # | Change | Result | Status |
|---|---|---|---|
| 2.1 | CLIP embeddings → `photos.embedding_v` + HNSW | migration `0025`; ~92 photos/s | DONE |
| 2.2 | **Tag propagation by kNN** | suggests from your own taxonomy | DONE |
| 2.3 | Text → image search | works on untagged photos | DONE |
| 2.4 | Visual near-duplicate detection | catches what sha256 misses | DONE |
| 2.5 | Accept/reject suggested tags in bulk | `/discover` page | DONE |

### Verified on the live library

Semantic search, with only ~10% of the library indexed at the time:

```
"a dog playing outside"      -> 0.316  Outings/Dog park
"birthday cake with candles" -> 0.317  Birthdays/Party
"sunset over water"          -> 0.302  Anniversaries (evening shots)
```

Tag propagation on a photo with **zero** tags, from its nearest tagged
neighbours — note it proposes the existing hierarchical tags, not generic labels:

```
w=10.91  votes=15  People.<person A>
w= 6.54  votes= 9  People.<person B>
w= 5.11  votes= 7  People.<person C>
```

Visual near-duplicates on the same photo: 0.985 / 0.984 / 0.979 against other
frames from that session — the re-export/crop/resize case that sha256-exact
dedup cannot see.

`apply-tags` was round-tripped against the live DB and is idempotent
(`ON CONFLICT DO NOTHING`); the test write was reverted.

### Design note: suggestions stay suggestions

`/semantic/suggest-tags` never writes. The library holds 1,415 hand-curated tags
across 55k photos and that curation is the asset worth protecting, so applying
tags is a separate explicit call. The `/discover` panel applies accepted tags to
the whole current selection, so one confirmed suggestion can still cover a batch.

`/discover` reuses `PhotoGrid` and `PhotoLightbox` rather than reimplementing a
results view.

---

## Phase 3 — Portfolio and RAW/SORTING as the front door · DONE

The workflows digiKam could not handle. They existed as 390 lines of solid
scripts behind a generic page; this makes them visible, safe, and connected to
Phase 2.

### Items

| # | Change | Result | Status |
|---|---|---|---|
| 3.1 | Pipeline stage view with live counts | intake -> staging -> archive -> portfolio | DONE |
| 3.2 | Dry-run preview on every workflow | all four, defaulting to preview | DONE |
| 3.3 | Auto-suggest subject tags for a folder via Phase 2 kNN | `/semantic/suggest-tags-bulk` | DONE |
| 3.4 | RAW/JPEG pair health check | **1,063 orphan RAWs found** | DONE |
| 3.5 | Promote to portfolio: rate + tag + move + keep stacks intact | `/workflows/promote-to-portfolio` | DONE, later removed (2026-10-19): Cull mode's *File into species folders* replaced it |

### 3.2 — dry run is the default, not a flag you remember

All four workflows took `run(...)` and did the work immediately. Two of them
delete or relocate originals. Every one now takes `dry_run: bool = True`, so the
destructive path has to be asked for. The UI splits this into **Preview** and
**Apply**, and Apply confirms first.

**A bug this surfaced:** the Preview button was wired for all four cards before
`sync_stack_tags` had a `dry_run` parameter. Pydantic silently ignores unknown
fields by default, so "Preview" on that card would have written XMP to every
stack member for real. Fixed by giving it a real dry-run *and* setting
`extra="forbid"` on all four request models — an unknown field is now a 422
instead of a silent full-speed run.

Verified against the live library:

```
Found 485 RAW files. 45 have no matching picture.
DRY RUN — nothing was deleted. These would be moved to Trash:
DRY RUN complete: 45 file(s), 2.63 GB would be freed.
```

File count before and after: 941 and 941.

### 3.1 / 3.4 — what the pipeline actually looks like

Counts come from the catalogue, so the view is instant on 116k photos. On-disk
counts are walked only for the small staging folders, where drift is worth
seeing:

```
INTAKE     AA_RAW                0
STAGING    AB_TO_SORT          988   (941 on disk — drift flagged)
STAGING    AC_SORTED             0
ARCHIVE    Ordered by Dates 42,805   1.5 TB
PORTFOLIO  Portfolio         4,527   201 GB
```

RAW health, previously discoverable only by hand:

```
2,516  RAW files
1,063  orphan RAW — derivative already culled
   44  unstacked RAW+JPEG pairs
    0  pictures in RAW/ with no RAW
```

### 3.3 — new imports inherit the portfolio's vocabulary

`/semantic/suggest-tags-bulk` runs the Phase 2 kNN across a whole folder in one
query and adds a folder-level rollup, so an obvious subject for a whole shoot
can be accepted at once. On untagged photos in the staging folder it proposed
the existing hierarchical tags, not generic labels:

```
32 photos  <collection root>
13 photos  <collection root>.Snakes
 9 photos  <collection root>.Snakes.Tantilla
 7 photos  <collection root>.Geckos
 5 photos  Wildlife.Amphibians.Narrow_mouthed_Toads__Microhylidae_
 4 photos  Wildlife.Arthropods.Jumping_Spiders__Salticidae_
```

This is where Phases 2 and 3 meet: 4,523 curated tagged portfolio photos are the
densest labelled region in the library, so new wildlife imports land near them.

### 3.5 — promoting a keeper carries its whole stack

Selecting a JPEG moves every member of its stack, because moving a derivative
without its RAW silently breaks the pair. `photo_stacks.album_path` is rewritten
too — it is half of a unique key with `stem_key`, so leaving it stale would make
the next stack rebuild create a duplicate at the old location.

**A bug caught before it ran:** the first version flattened everything into the
destination root, which would have dumped RAWs out of the `<album>/RAW/`
convention that `move_raws_to_folders` exists to enforce. A file from a RAW
subfolder now lands in one. That rule is `promote_destination()` and is covered
by `backend/tests/test_promote_destination.py`.

Dry run on a real stacked photo:

```
PICKED  _DSC5630.jpg -> Portfolio/Snakes/_DSC5630.jpg
CARRIED _DSC5630.NEF -> Portfolio/Snakes/RAW/_DSC5630.NEF
```

---

## Phase 4 — Make the cull loop exist · DONE

73 rated out of 116,232 was a broken path, not a preference: rating required
opening a photo and clicking. digiKam's loop is arrow through, press 1-5,
press X.

| # | Change | Status |
|---|---|---|
| 4.1 | `1`-`5` rate, `0` clear, `X` reject, `U` clear label, `Ctrl+A`, `Esc` deselect | DONE |
| 4.2 | Shift-click range select in grid | DONE |
| 4.3 | Remove the 250 ms artificial click delay | DONE — 33 ms selection latency |

Shortcuts act on the whole selection and update the grid optimistically before
the write lands, so holding a rating key down the page feels instant. They are
suppressed inside inputs, in review mode, on the map, and while the lightbox is
open, so they never eat typing.

fernKam has no pick-label column, so `X` sets the red colour label — already the
first label everywhere else in the UI — rather than inventing a column for it.

Verified end to end in the browser: selecting a tile and pressing `3` posted to
`/api/photos/batch-edit` and the rated count went 73 -> 74 in the database.
(Test write reverted.)

**Follow-up fix — Review Mode stuck on "Decoding…".** The loading state trusted
the `<img>` load event alone, and that event does not always arrive: a cached
image can already be `complete` before the listener runs, and a failed image
fires `error` instead. Both left the banner up forever with the verdict keys
disabled — and because it is the *fast* files that get cached, the symptom
showed up on JPEGs rather than the slow RAWs the banner was built for. The
state now also reads `el.complete && el.naturalWidth > 0` after each src
change, and a failed image gets a visible "Could not display <file>" with the
controls left usable so the photo can be rated or skipped.

Verified: 6 forward + 6 back over cached JPEGs and 25 rapid-fire navigations,
zero stuck; a dispatched `error` shows the failure state with stars enabled.

Deleting was the most reliable way to trigger it, and the reason is the index
clamp: removing the last photo steps `reviewIdx` *backwards* onto a photo
already viewed, so every delete at the end of a list lands on a cached image.
Re-verified after the fix with 8 deletes at the end of a 64-photo list (trash
endpoint stubbed, no files touched): zero stuck, clamp correct each time.

**Continuous zoom (follow-up).** Review Mode offered only fit or 1:1, and the
lightbox's wheel zoom was gated behind ctrl/cmd — the container is
`overflow-hidden`, so an unmodified wheel had nothing to scroll and the zoom was
simply undiscoverable. Culling wildlife needs the range between those two
presets: 1:1 on an 8256px frame shows a corner, fit shows a thumbnail, and
feather or eye detail lives in between.

Plain wheel now zooms in both. Review Mode sizes the image to
`naturalWidth * zoom` so the existing scroll container keeps working as the pan
surface, and adjusts `scrollLeft/Top` on each step to keep the pixel under the
cursor fixed — without that, every step anchors top-left and throws away
whatever you were looking at. Zoom resets per photo, since carrying 400% onto
the next frame means landing on a corner of a photo you have not seen.

Verified: 100% -> 201% on five wheel steps (1.15^5), down to 28%, reset to 100%
on navigate; lightbox scale(1) -> 2.44 -> 0.41 on plain wheel.

Drag-panning used to be disabled whenever fit mode was on; it now depends on
whether the image actually overflows, which is what decides if there is
anything to pan. A `0` binding for zoom-reset was written and then deleted —
`0` is already "clear rating" and the new branch ran first, so it would have
silently stolen it.

**A second bug that search turned up.** `fetch` rejects only on network
failure, so `fetch(...).then(r => r.json())` treated an HTTP 500 as success and
handed back the error body typed as the success shape. `reviewTrash`'s
try/catch therefore never fired on a failed delete: the photo was dropped from
the review list while still present in the library, with nothing reported. The
destructive calls (photo trash, tag delete, tag-from-photos, face delete, face
batch-delete, photo-tag delete) now go through a shared `okJson`/`okVoid` that
throws on non-2xx. Verified against a stubbed 500: the photo is kept, the count
does not move, and "Failed to trash: simulated server failure" is shown.

---

## Phase 5 — Polish · DONE

| # | Change | Result | Status |
|---|---|---|---|
| 5.1 | Replace every `alert()`/`confirm()` with an in-app dialog | **39 calls across 13 files, 0 left** | DONE |
| 5.2 | Right-click context menus | grid menu with rate/reject/reveal/similar | DONE |
| 5.3 | Reveal in File Explorer | `POST /photos/{id}/reveal` | DONE |
| 5.4 | Visible error states on silent `try/finally` sites | **20 catch blocks added** | DONE |

### 5.1 — the loudest "this is a web page" tell

digiKam ships 833 modal dialogs, so modals were never the problem; boxes titled
`localhost:5173 says:` were. `lib/dialog.svelte.ts` exports `notify()` and
`ask()`, shaped to swap one-for-one with the natives, rendered by a single
`<AppDialog />` mounted in the root layout. `ask()` is async because a real
dialog cannot block the event loop the way `window.confirm` does — every call
site was already inside an async function, which the typechecker confirmed.

`notify()` collapses duplicate messages. When the backend is down every page's
loader fails at once, and eleven identical dialogs stacked behind one another is
worse than no error at all. Confirmations are never collapsed — each one is a
distinct decision.

### 5.2 / 5.3 — right-click, the idiom fernKam was missing

digiKam uses a context menu in 35 files; fernKam had none. Right-clicking a tile
outside the current selection selects just that photo first, matching every file
manager. The menu offers Open, Find visually similar (straight into the Phase 2
index), the 1-5 ratings, Reject, and Reveal in File Explorer.

Reveal shells out per platform. `explorer /select,` returns exit code 1 even on
success, so its return code is deliberately not checked.

### 5.4 — failures that used to be invisible

20 sites ran `try { ... } finally { loading = false }` with no `catch`: on
failure the spinner stopped and nothing said why. Each now surfaces the error.
One of them, `loadPeople()`, returns its last-known list from the catch so
callers still receive a defined array — without that the added catch changed the
return type and broke two call sites, which the typechecker caught.

---

## Setup from scratch, and a correctness pass · DONE

The library had only ever been built incrementally on one machine, so a fresh install had never
actually been tried. Trying it found three separate blockers, each fatal on its own:

1. `alembic upgrade head` ignored `backend/.env` and used a password hardcoded in
   `alembic.ini`. `alembic/env.py` only read `os.environ`, never the `.env` file.
2. Migration `0016` created `ix_photos_exif_gin` without `IF NOT EXISTS`, and `0001`/`0011`
   had already created it. **The migration chain had never run on an empty database.**
3. `scripts/init-db.sql` left `CREATE EXTENSION vector` commented out. pgvector is not a
   trusted extension, so migration `0025`, running as `fernkam_user`, died with
   `permission denied`.

Now: `docker compose up -d` (PostgreSQL 17 + pgvector 0.8.6, extensions created on first
start) or a native server, then `uv run fernkam setup-db [--docker]`. That creates the role,
database and extensions, writes `.env`, and migrates. Verified from nothing on both paths, plus
the server's own startup auto-migration on an empty database. Backups gained a
`PG_DOCKER_CONTAINER` mode, so the Docker path needs no host `pg_dump`. Native restores no
longer fail on superuser-owned extensions.

Bugs found and fixed along the way, each reproduced first:

| | Effect | Measured |
|---|---|---|
| Photo sorts had no `id` tiebreaker, though the keyset cursor assumed one | pages skipped/repeated photos | 3,000 rows, `rating_desc` cursor: **2,074 missing, 601 repeated → 0 / 0** |
| XMP write-back didn't record the file's new mtime | next scan re-read every written file and **reverted in-app edits** made since | rating 5 set after a write-back came back as 3 → stays 5 |
| Scan deleted rows for folders it could not read, or for an unplugged drive | tags/faces/ratings lost | empty root: 54 rows kept, reason shown |
| Task guard check-then-insert wasn't atomic; Cancel released it while work continued | two file jobs at once | double-click → exactly one 409 |
| Library scan ignored Cancel | — | stops between batches, nothing removed |
| *Sync stack tags* used the server's pooled engine from another event loop | workflow failed, even in Preview | `got Future attached to a different loop` → runs |
| Workflow output capture swapped the process-wide `sys.stdout` | other prints leaked in; overlap could silence the server | captured per thread |
| Face detection held a DB connection through decode + GPU queue | pool pressure during scans | peak idle-in-transaction on 4 cores: 4 → 2 (scales with CPU count) |
| Every video was fully transcoded with libx264, even browser-playable MP4 | a CPU core per view, no seeking | H.264 MP4 served directly with Range (47 ms) |
| API bound to `0.0.0.0` with `allow_origins=["*"]` and no auth | any web page could POST `/api/sync/reset-db` | cross-site and DNS-rebinding writes → 403 |

---

## Files as the shared truth · DONE

fernKam is the main place to tag and organise, but other programs still touch the same files.
Before this, a file changed elsewhere kept its old thumbnail and search entry, and a rescan
could silently overwrite in-app edits that had not been written back yet.

| | Now |
|---|---|
| Outside edits while fernKam is closed | a scan on startup reads them in (`SCAN_ON_STARTUP`) |
| Outside edits while it runs | a folder watcher scans the changed folder a few seconds later (`WATCH_LIBRARY`) |
| File and fernKam both changed a field | three-way merge against the last-synced snapshot; the file wins, the replaced value is kept for **Restore** on the *Changed outside fernKam* page |
| Pixels edited | thumbnail rebuilt, faces and the CLIP embedding reset |
| File moved or renamed | same row kept (matched by sha256), tags/faces/ratings survive |
| Write-back | checks for outside edits first; per-file results, so only files that failed are retried |
| Import from a folder outside the library | refused; scans stay inside `LIBRARY_ROOT` |
| Selected photos | right-click → *Reread metadata from file* / *Write metadata to file* |

Metadata goes into the files themselves (embedded XMP/EXIF). No sidecar files are written.

Found while building it: the watcher's AnyIO worker threads are non-daemon, which kept the
server process from exiting on shutdown. It now runs in its own daemon thread.

---

## Tag Review: tags learn like faces · DONE (first stage)

Phase 2's suggestions learned from every tag in the library, including the ones nobody had
checked. Tags from files and digiKam are mostly right, but "mostly" is what a model amplifies.
Now tags work like faces:

| | |
|---|---|
| Every existing tag | starts **unverified** (`photo_tags.verified_at IS NULL`) |
| Tag Review page | per tag: *To verify*, *Suggestions*, *Approved*, *Rejected*; click the wrong ones, Enter approves the rest |
| Rejecting | removes the tag from the photo (and the file, at the next write-back) and keeps it as a negative example |
| Learning | one logistic regression per tag on the CLIP embedding, from approved tags and rejections only; starts at 8 approved photos, retrains every 10 decisions |
| Accuracy | cross-validated recall and agreement with your decisions, plus the live share of suggestions you accepted |
| Discover kNN | approved neighbours only |

Three things the first version got wrong, each caught by the end-to-end test before shipping:

1. **Under-confident small tags.** With 10 approved photos the model ranked correctly but
   scored almost nothing above 0.5: 10% recall, no suggestions. Fixed by calibrating on the
   cross-validation output (Platt scaling).
2. **The weak-negative sample hides positives.** An untagged heron that lands in the random
   "probably not a heron" sample is learned as a negative, so the model can no longer find the
   photos most worth suggesting. Those photos are now scored by the fold that never saw them.
3. **Balanced odds flood a big library.** Calibrated as if half of all photos had the tag, the
   0.5 bar let through about 4% of everything: thousands of wrong suggestions at 116k photos.
   Library-wide scores now add the tag's prevalence (Bayes prior shift).

On synthetic embeddings (a 312-photo test library: 40 tagged herons, 5 wrong tags, 20 untagged
herons), after approving 10 and rejecting 2: the 3 remaining wrong tags sort first under *Most
doubtful*, and 16 suggestions are 16 real herons. After the rest of the decisions, all 20 are
found with no wrong suggestions. In the unit test, 20 rejections of a look-alike class cut its
false acceptance from 92% to 4%.

### Stage 2: several models, a species specialist, a second opinion · DONE

| | |
|---|---|
| SigLIP 2 (so400m / base) | downloaded as ONNX from onnx-community, indexed into `photo_embeddings` |
| BioCLIP 2 | exported once from the official weights (`uv run --with open-clip-torch fernkam export-model bioclip2`), checked against PyTorch before it is kept |
| Per-tag ensemble | one expert per model, non-negative stacking per tag and per combination of available models |
| Local vision model | Ollama (or any OpenAI-compatible server) answers yes/no per suggestion; shown, sortable, measured against your decisions, never a label |
| Find by name | text towers rank photos for a tag before it has approved photos |

The export path was checked for real with open_clip's ViT-B/16 and ViT-L/14 (BioCLIP 2's
architecture), with random weights since this environment cannot download checkpoints: onnxruntime
reproduced PyTorch exactly (cosine 1.000 on images and text), and fernKam's own preprocessing
matched open_clip's after aligning torchvision's resize and crop rounding.

On synthetic vectors where egrets look like herons to the general model:

| | general model alone | with the species model |
|---|---|---|
| egrets accepted as herons (unit test, new photos) | 20% | **0%** |
| weight the ensemble gives it, per tag | | species 0.50 vs general 0.13; noise model 0.00 |
| end to end, 312-photo library, round 1 | | 16/20 untagged herons suggested, 0 egrets |
| end to end, after 40 approvals | | 18/20, 0 egrets |

Two more fixes found by testing:
- Photos without a species vector at first scored low, because "missing" counted as a
  neutral vote. Now there is one stacker per combination of models, so they are judged by the
  models they have.
- On a small library the random negative sample held most untagged herons, and recall of
  them stalled at 65%. A second training pass that keeps only reliable negatives brought it
  to 94% in simulation, with look-alikes still kept out.

### Stage 3: where and when · DONE

| | |
|---|---|
| Place expert | closeness to the library's photo clusters (30 km and 300 km scales), learned per tag |
| Season expert | day of year (two harmonics) and time of day |
| Range expert (GBIF) | a linked species' share of its class's records around each place, per month; red *not here* / amber *rare* badges |

On synthetic data where herons (Florida, winter) and egrets (Maine, summer) look the same
to the image model: egrets accepted as herons 61% → **0%** with place and season, herons
still found at 99%. End to end with a fake GBIF: all five "heron in Norway in January" photos
flagged *not here* and sorted first under *Most doubtful*; 20/20 untagged herons suggested,
0 egrets.

Found by the end-to-end test: the reliable-negative pass (stage 2) let context decide which
random photos were hidden positives, so ordinary photos at the heron's place in season
dropped out of the negatives and were suggested (8 of them; 1–7.5% in simulation). That call
is now made on appearance alone (0–0.5%), with a unit test that fails under the old rule.

For a 24 GB GPU the recommended set is SigLIP 2 at 512 px (small, distant subjects), BioCLIP 2,
and `qwen3-vl:32b` in Ollama for the double-check (`qwen3-vl:8b` when speed matters).

Not built yet: using SigLIP 2 for Discover's text search.

### Installed on the real machine (RTX 3090)

Merged into main after the live upgrade: migrations 0027–0031 applied, then the startup
refresh ran over 118,265 files: 118,263 unchanged, **2 moves matched by SHA-256** (tags kept),
5 really gone, 0 errors. The cross-site guard returned 403 for foreign and `null` origins
and 404 (passed) for localhost, and the LAN could not connect.

| Model | State |
|---|---|
| SigLIP 2 512 px + text tower | downloaded |
| BioCLIP 2 | exported. onnxruntime matched PyTorch (cos ≥ 0.999) |
| `qwen3-vl:32b` | pulled (20 GB), auto-picked over the older vision models |

**Found on first index: batch 32 at 512 px does not fit in 24 GB.** SigLIP's attention at
1,024 tokens is ~2 GB per layer at that batch. VRAM filled (23.9 of 24.5 GB), Windows spilled
to system RAM, and indexing fell to **1 photo/s (a 26-hour ETA)**. Batch size is now per
model: 8 at 512 px and 16 at 384 px, keeping batch × tokens² about constant.
`FERNKAM_EMBED_BATCH` overrides it for smaller cards. Measured after the change: **7.5 photos/s**
at first (32 → 704 in 90 s). **That didn't last.** After 1,856 photos VRAM was full again
(24.1 of 24.5 GB) and the speed was back to 1 photo/s. A smaller batch only postponed the
problem. Two causes, both fixed:

- **Every new batch size cost memory for the rest of the run.** Unreadable photos are dropped
  from a chunk before inference, so batch sizes varied. onnxruntime keeps a buffer plan (and
  cuDNN a benchmarked workspace) for each input shape it sees. Batches are now padded to one
  fixed shape. The test counts the shapes the session receives: 4 before, 1 after.
- **Cancelling never gave the GPU back.** The release sat on the success path only, so a
  cancelled or failed index kept ~20 GB until fernKam closed. Anything run next, BioCLIP 2 or
  a vision check, would have crawled too. It is released in a `finally` now.

With both fixes the exe ran at **10 photos/s**, but the worker still grew in 2 and 4 GB steps
(15.3 → 17.3 → 21.4 GB in 25 minutes). A third cause, found by measuring on the real model:

- **Every thread that calls `run()` gets its own GPU memory pool, kept forever.** asyncio's
  default executor hands successive batches to up to 16 threads. SigLIP 2 at 512 px on one
  thread held flat at 6,390 MB. Each new thread added **+2,056 MB**, so 6 threads reached
  18,738 MB. All CLIP and Tag Review model inference now runs on one dedicated thread
  (`clip_embed.run_session`). The same test with a new thread per call stayed flat at
  **6,414 MB** and went from 7.5 to 9.1 img/s. `test_embed_models` fails if inference ever runs
  on more than one thread.

Separately, the GPU was only ~47% busy even at full speed, because decoding and inference take
turns. Running them in parallel is the next ~2×. 93% of the `lg` thumbnails it reads were
already cached.

In the full run with that fix, SigLIP 2 finished at 10–11 photos/s with the worker flat at
7,004 MB. BioCLIP 2 ran at 46–47 photos/s and reached 102,080 of 118,265 before fernKam was
closed for other GPU work. "Index the rest" resumes it.

### Living with it

- **Closing no longer flashes the log.** On X, the launcher's watchdog saw the backend it had
  just killed, took it for a crash, and loaded the error page with the log tail while the
  window was closing. It now stands down when the launcher is the one closing. The window waits
  until the server's port is closed, so the UI closes last: port closed at 1,575 ms, window at
  1,577 ms, no processes left.
- **Maintenance → Reindex now rebuilds every index.** It used a hand-kept list of three,
  and one had been dropped in 0023, so every run said "Reindexed 2/3". It also missed the
  largest search indexes. The list now comes from the database on each run, smallest first,
  with `CONCURRENTLY` so fernKam stays usable, progress in the status bar, and any failed
  rebuild's leftover dropped. Measured: **71/71 in 300 s**. The 66 regular indexes take about
  1 s each; the face vector indexes 25 s and 54 s; photo search 63 s; BioCLIP 63 s; SigLIP 2
  at 512 px 83 s.
- **Schema review (migration 0033).** Every column's null fraction and distinct count came
  from `pg_stats`, confirmed with exact counts. Index usage came from counters never reset
  since the database was created.
  - **Dropped columns never written by any code:** `photos.color_depth`/`color_model`
    (digiKam), `photos.country` (the geocoder fills `country_code`: 36,129 rows),
    `faces.file_synced_at`, `tags.icon`/`color`, and `app_logs.context`. That last one was fed by
    a `log_context()` that nothing used; the mechanism is gone too.
  - **Dropped `photo_stacks.has_raw`** (always true) and the Phase 1 cluster backup table.
  - **Dropped unused indexes:** `ix_faces_best_match_score` (2 scans), `ix_faces_created_at`
    (6), `ix_person_centroids_ptid` (duplicate of the unique index's first column), and two on
    12- and 140-row tables. The two startup helpers no longer recreate them. The face list still
    answers in 101 ms and recent auto-matches in 68 ms.
  - **Added `ix_photo_stacks_cover_photo`.** That foreign key had no index, so every deleted
    photo scanned all stacks (28,051 full scans, 54M rows). The check is now an index-only scan.
  - **Kept, and why:**
    - `photos.status`: always 1, but 59 query lines filter on it.
    - Tag Review's columns and its 1.5 GB of model indexes: the feature isn't used yet.
    - `meta_synced_at`, `synced_meta`, `region_name`: legitimately sparse.
    - The rarely hit `search_tsv` and filename-trigram indexes: they back the search box.
- **digiKam and MariaDB are gone, and so is the import code.** The user uninstalled digiKam.
  Removed: the MariaDB importer, `import-digikam`, `verify`, `preflight --digikam`,
  `MYSQL_URL`, the `pymysql` dependency, and a digiKam-era face-region stripping script.
  Migration 0032 drops the four digiKam ID columns, which were empty on the live catalogue.
  Metadata writing is unchanged: ratings, labels, captions, `HierarchicalSubject` tags and
  MWG face regions still go into the files in the format digiKam and Lightroom read.
  `fernkam preflight` also crashed on its first ✓ in a legacy-code-page console, and now
  prints in UTF-8 like the server.
- **The app's Shutdown button now closes the same way the X does.** It used to call
  `/api/shutdown`, which killed the backend worker. Granian then exited with code 1, the same
  as a crash, so the launcher showed "Backend stopped" and the window stayed up. The button now
  calls the launcher through pywebview's bridge (`window.pywebview.api.quit`), which stops the
  backend, waits for its port to close, then closes the window. Tested in the exe by clicking
  Shutdown → Confirm: port closed at 2,193 ms, window at 2,194 ms, nothing left running.
- **Culling zoom:** every photo in Review opens at fit. Double-click goes to 75% at that spot,
  a click goes on to 100%, and double-clicking a zoomed photo returns to fit. A click that ends
  a drag-to-pan doesn't count. The point under the cursor stays put: on an 8256×5504 frame the
  cursor pixel went 5602,2202 → 5602,2199 → 5602,2199. The anchoring now waits for Svelte's
  `tick()` instead of `requestAnimationFrame`, which never fires while the window is covered.
- **No more leaked exiftool.** Each session's `exiftool -stay_open` outlived the forced stop
  (5 orphans after three days). It now runs in a Windows job that dies with the backend.
  Checked: 0 exiftool processes after closing.
- **The watcher scans every 10 minutes, not seconds after a change.** Copying a card into
  AA_RAW had started a scan after every quiet moment of the copy. Changes still collect as
  they happen, but they're scanned at most once per interval, counted from the first unscanned
  change. It's set in Settings (0 = off) and saved in `app_settings`.

---

## The shoot pipeline, automated

The real flow after a Nikon shoot:

1. Nikon Transfer 2 copies to `AA_RAW/<shoot>`.
2. DxO PureRAW makes a JPG per NEF in `jpg/`.
3. Cull by deleting JPGs.
4. Remove non-keep RAW.
5. Move by hand to SORT ME, then Portfolio or Sorting to `AC_SORTED`, then by hand to `Ordered by Dates`, then by hand to event folders.

Phones join at SORT ME. Measured on the library: the two latest shoots were 277 frames but only
129 moments (148 frames came within 1 s of the previous one), even without the 20 fps bird
bursts. There are 24,608 photos in event folders against 43,311 left in `Ordered by Dates`.

### Done · Remove non-keep RAW no longer threatens Portfolio

It looked for a RAW's picture only in the RAW's own folder and its `jpg/`. Portfolio keeps
RAWs in `Album/RAW/` beside `Album/x.jpg`. A dry run on Portfolio listed **3,236 of 3,239 RAWs
(181 GB)** for the Recycle Bin. Now it lists 173 (5 GB) that truly have no picture.

### Done · Develop with DxO PureRAW, no window, no clicks

PureRAW has no documented command line. Its Lightroom plugin has one, found in the plugin's
compiled Lua and verified live:
`PureRAWv6.exe --as-lightroom-last-settings-plugin --lr-version=14.5 --batch-file <list>`.

- It processes with plugin mode's own last settings, set once with
  `--as-lightroom-preview-plugin`, deletes the list, and exits.
- It needs `--lr-version`; without it, a "Sorry!" dialog.
- It ignores the subfolder setting, so fernKam moves each JPG into `jpg/`.
- **One 46 MP NEF: 27–31 s end to end**, including PureRAW starting.

What the workflow adds:

- **Blank folder means fresh shoots only.** A fresh shoot has no JPGs yet and nothing copied in
  for 2 minutes. A shoot mid-cull is skipped, so deleted JPGs never come back.
- **Every output is checked.** Anything that isn't `<RAW name>.jpg` stops the run with a
  report, since it means PureRAW's profile changed.
- **It's both a file job and a GPU job.** Remove non-keep RAW can't run mid-develop and bin
  NEFs whose JPG isn't written yet, and indexing takes turns with it.
- **After each scan, fresh shoots can be developed automatically** (Settings). Each shoot is
  tried once per session.

**First real run, 2026-09-26: auto-develop is now off by default.** On an 845-NEF shoot, plugin
mode's "last settings" had reverted to PureRAW's default preset: *DeepPRIME 3 – DNG, renamed*.
Yesterday's test runs had used the JPG profile. The log points the plugin at a
`Preferences.ini` that doesn't exist, so those settings aren't reliably stored. The drift check
only ran once PureRAW exited. The stall watchdog, counting only JPGs as progress, killed it
after 15 min and **209 DNGs (38.6 GB)**, which were then binned. The run now stops at the first
file that isn't `<RAW name>.jpg`. The user runs PureRAW by hand for now, with the button kept
for later.

### Done · Finish shoot, Sorting into Ordered by Dates, bursts

- **Finish shoot** replaces "delete JPGs, run Remove, move to SORT ME, move again":
  - Deleted or rejected (red) means the RAW+JPG pair goes to the Recycle Bin.
  - Keepers go to the shoot's destination. In Review Mode, **P** (green) sends a photo to
    Portfolio and **L** (blue) to the client folder instead.
  - The client folder is outside the library. The JPG leaves the catalogue and the RAW is filed
    by date.
  - Moves are atomic per keeper and never overwrite. The scan afterwards matches moved files
    to their rows by content, so tags follow.
  - Dry run on the two live shoots: 163 and 114 pairs filed, 5 videos left for Sorting.
  - **Suggest** uses CLIP neighbours of up to 40 of the shoot's JPGs. For the frog shoot:
    Portfolio, 82% of neighbours, `Portfolio/Toads/Eastern Narrow-Mouthed Toad`, 0.2 s. For
    the product shoot: 0% Portfolio.
- **Sorting** now *moves* straight into `Ordered by Dates/YYYY/MM`, dated by exiftool
  (videos included). A file with no camera date stays in SORT ME and is listed. That replaces
  AC_SORTED's check, so AC_SORTED is no longer used. On the live folders: 5 camera videos, all
  dated.
- **Bursts:**
  - Frames within 1 s in one folder are a moment. `SubSecTimeOriginal` separates frames within
    the same second.
  - They're ranked by the sharpest tile's Laplacian variance. In the test, a sharp subject on a
    smooth sky scored 6,309× the same frame slightly blurred.
  - Live: 163 frames became 65 moments (largest bursts 23 and 16) in 1.1 s; 114 became 64 in 0.7 s.
  - `FocusShiftShooting` is read from the NEF, because PureRAW's JPGs drop it. Those frames stay
    together, unranked.

### Done · Workflows in the order they're run; Develop and Finish shoot removed

The user culls by hand in PureRAW's JPGs and then runs two workflows, so the page now lists
them in that order: **Remove non-keep RAW**, then **Sort by Date**.

- **Develop with DxO PureRAW is gone**: the workflow, the auto-develop setting and `PURERAW_EXE`.
  Plugin mode's settings never persisted reliably (see above), and the user runs PureRAW by hand.
- **Finish shoot is gone**, with its Suggest, `CLIENT_FOLDER`, and Review Mode's **P**/**L** keys
  that fed it. Remove non-keep RAW and Sort by Date cover the same ground.
- **Sort by Date pulls all of AA_RAW**, not just its videos, into SORT ME, then sorts SORT ME
  into `AC_SORTED` again (the user wants that check stage back). First version put every file
  in `YYYY/MM`, which merged the three live shoots (847 files) into one `2026/09` although they
  go to different places. They were moved back by the catalogue's record. Now **a shoot moves
  whole** to `AC_SORTED/YYYY/MM/<shoot>/`, `jpg/` and all, dated by its most common month (so one
  frame with a reset clock doesn't drag it to 2000). Loose files go to `YYYY/MM/` by their own
  date. Undated loose files, and shoots with no date at all, wait in SORT ME; emptied shoot
  folders are removed. Live preview: 3 shoots → `2026/09/<shoot>`, nothing undated, no renames.
  Checked in `test_sorting.py`.
- Burst ranking stays: it's Review Mode, not Finish shoot.

### Done · No face detection in the prep folders

`AA_RAW`, `AB_TO_SORT` and `AC_SORTED` only hold photos on their way to being filed. Live: all
839 pictures there had been face-scanned, which found **1 face**. Now the scan, the pixel-change
re-detect and "scan unscanned photos" skip them (`Settings.prep_folders`, the intake folder plus
the dedup staging folders). A photo the scan sees moved out of them, still unscanned, is
detected then. Detecting faces on one photo still works anywhere. Checked in
`test_prep_folders.py`.

### Done · Short videos get a thumbnail, so the image models index them

Every image model stuck at 118,811 of 118,932: 121 videos were "unreadable" on every run. Video
thumbnails grab a frame 1 s in; 115 of them are phone clips of 0.1–0.9 s, where ffmpeg exits 0
having written nothing. The pre-created temp file hid that. Now it falls back to the first
frame, and all 115 give a picture. The other 6 are broken files (four empty Pixel MP4s, a
14 KB MOV, a 28 KB GoPro chapter) and stay unindexed. Checked in `test_video_thumb.py`.
The Models panel was already live (it re-reads the counts every 4 s while open).

### Done · One subject tree, fact tags, and Merge

The library had three parallel species vocabularies: a relative's archive grouped by common
name under his own name (1,127 tags, 28,557 photos), the user's family-based `Wildlife` tree
(130 tags) and a flat `Scientific_Names` list (73). 40 species were in two of them, so Tag Review
would learn and suggest each twice. And since a parent learns from its children's approvals,
the archive's root tag was learning "looks like his photos", which the folder already says.

- **Fact tags** (`tags.is_fact`, migration 0034): who took it, where it's posted, needs review.
  Tag Review doesn't learn, suggest or queue them. Pin toggle in the Tags sidebar.
- **Merge into…** (`POST /api/tags/{id}/merge`): photos, approvals and rejections move to the
  target, same-named children merge recursively, the rest move under it. Checked in
  `test_tag_merge.py` (runs in a rolled-back transaction).
- **The regroup itself** was a one-off script, previewed in a rolled-back transaction and applied
  after a backup: his groups became the shared `Wildlife` tree, 44 of the user's species merged
  into his entries, 48 family groups folded into his groups, each Latin tag merged into its
  species (renamed "Common (Latin)", 72), and his name became one flat fact tag on every file of
  his folder (41,105). Tags 1,336 → 1,164, no duplicate species left. Great Egret, for
  example, now learns from 650 photos (414 his, 236 the user's) instead of two separate tags.
  Tag Review's queue drops by 44,447 fact links.
- The files get the new keywords on the next Maintenance → Write metadata (39,880 photos).

### Done · The status bar shows actions, and species tags carry Latin names

- **Status bar.** It only showed server tasks, so approving tags in Tag Review (a request that
  also relearns the tag) left it on "No active process". Every request that changes something
  now shows there while it runs, with a label for the slow ones; one done within 300 ms never
  flashes.
- **Latin names reach BioCLIP.** Find-by-name built its text prompts from the tag's path label,
  so a tag renamed "Great Egret (Ardea alba)" was still searched as "Great Egret". Models trained
  on taxonomic names (`scientific_names`, BioCLIP 2) now get the Latin name first. The archive's
  folders are named "Common (Latin)", which named 1,026 species tags (29 after fixing folder
  typos and "aka" names); 1,097 of 1,114 species tags now have one. Three folders name a different
  species than their tag and were left for the user.
- **GBIF ranges were not fetched in bulk:** they only help photos with GPS, and 56 of the
  archive's 41,105 have it; linking all species would cost about 38,000 GBIF requests. The Link
  species dialog now searches by the Latin name, so linking a species with GPS photos is one
  click.

### Done · Two fixes found while writing the user guide

A screen-by-screen guide (kept outside the repo, since it shows the library) meant clicking
every control. Two didn't hold up:
- **Tag Review's tag search** matched only the path label, so "Great Egret" found nothing
  (the label is `Great_Egret`). It matches the name and the path now.
- **Discover's suggested tags** (neighbour votes) offered fact tags: a heron photo was
  suggested the archive's attribution tag. Fact tags are excluded, as in Tag Review.

Open, from the same pass: the People page's merge/split UI has no button to open it; People
isn't in the rail or Tools; promote-to-portfolio has no UI; `BatchEditBar` is unused; the
Tasks page is light-themed with no Cancel; Move → Root does nothing.

### Done · Trusted folders as approvals, models as second eyes, species status from GBIF

- **Folders the user trusts count as approvals.** The archive's scans and the Portfolio are
  filed in species folders named "Common (Latin)". A wildlife tag whose Latin name appears in
  the photo's folders or file name (subspecies and folder typos accepted: *Ardea alba egretta*,
  *Egreta Thula*; similar species score 0.58–0.76 and are not) was approved: 61,310 links
  (58,740 archive, 2,570 Portfolio). Tags able to learn: 2 → 606. 14 real disagreements (Marsh vs
  Swamp Rabbit) and 2,275 with nothing to compare stay for review. One-off, with an undo list.
- **Second pair of eyes on approvals.** Training already scored every approved photo with the
  fold models that never saw it; those scores are now kept in `photo_tags.model_score`, and the
  Approved tab sorts *Most doubtful first* and can be Double-checked by the vision model. In the
  test, an egret filed as a heron is the approval doubted most.
- **Scan dates aren't photo dates.** 22,695 archive photos come from a film scanner (Nikon Super
  Coolscan): their date is the scan day (570 slides on 22 July 2015). The place/season/range
  experts now treat a scanner's photos, and 1969-12-31 placeholders, as undated.
- **Species status from GBIF** (`species_status.py`, migration 0035): each species tag's IUCN
  category and whether GRIIS lists it as introduced to the contiguous US, as fact tags under
  *Status* on every photo carrying the species, kept in step at each Learn all tags. 1,097 species
  in 95 s: 19 CR, 27 EN, 43 VU, 50 NT, 1 EX; 24 introduced (Burmese Python, Cane Toad, Cuban Tree
  Frog…). Least Concern and "native" aren't tagged. GRIIS lists the domestic dog under *Canis
  lupus* and the native Eastern Hercules beetle; the first is excluded by exact matching, the
  second corrected by hand. Only species names go to GBIF.
- **Range prior without clicks; Link species removed.** The same lookup links the tag to its GBIF
  taxon, once, when the tag is first seen (Unlink sticks; renaming the Latin name looks it up
  again). A tag fetches its range for new places whenever it learns (and before Find by name), so
  the Link / Update / Change buttons, their dialog and three endpoints are gone. Ray-finned fish
  have no class in GBIF's backbone, so their order corrects for effort; a genus-only tag ("Boa",
  "Hibiscus sp.") links to the genus. 1,064 tags linked; 34 Latin names GBIF can't place (typos,
  outdated names, genus homonyms) wait for a rename.
- **GBIF rate limit.** GBIF answers 429 under load (no published rate). A 429 had stopped every
  range fetch after a few places, which is why no range data had ever been saved. All GBIF calls
  now wait it out (Retry-After, else backoff) and one failed place no longer ends the fetch.
  Re-checking all 1,097 status lookups changed nothing. Great Egret end to end: 34 of 34 places,
  Range (GBIF) weight 4%, learn 16 s. First Learn all: ~560 species × 34 places, roughly an hour,
  then cached.
- **The scan says when it is matching moved files.** After the walk, a scan hashes every new file
  to find ones moved outside fernKam; 6,860 moved archive scans were 466 GB, about 3.5 hours at
  38 MB/s on the D: hard drive, while the status bar still showed the walk's last folder. It now
  reads "Matching moved or renamed files by content… n of N new files read", and Cancel stops
  the queued hashes (it used to wait for all of them).
- **Models panel names what can't be indexed.** "Index the rest" kept showing for the last 6 of
  119,246 photos and every click indexed 0: they are videos no model can read (four 0-byte
  clips, two damaged ones). The panel now lists them (when 20 or fewer are left) and
  the button reads "Try the 6 again".
- **File metadata: rights, credit and usage permissions, written into the file.** Photos
  right-click → "Edit file metadata (rights, usage)…": Creator, Copyright, Credit line, Source,
  Rights web page and Instructions (standard XMP/EXIF fields Lightroom, digiKam and Photoshop
  read), plus usage notes ("date — who: use") appended under XMP Rights Usage Terms, and a fact
  tag Usage › who to find them. Only changed, non-empty fields are written; nothing is cleared.
  Title, caption, rating and tags stay fernKam's (edited in the app, written at write-back). The
  photo viewer has "Show all file metadata": every tag exiftool reads, by group, with a filter.
  Line breaks travel through exiftool's session as &#xa; (-E): it reads one argument per line,
  and its plain output turns a line break into ".", so values are read back as JSON.
- **Tag Review: right-click → "It's actually another tag…".** A search over every subject tag;
  picking one approves it on the photo and rejects the tag being reviewed (not on the Rejected
  tab, where it already is), so both tags learn from the one correction (e.g. a Dusky Seaside
  Sparrow suggested as a Savannah Sparrow). Two calls to the existing decide endpoint; no
  backend change.
- **Rotate and flip from the right-click menu** (Photos grid; the selection or the photo clicked).
  Lossless: images get the EXIF Orientation tag (JPEG, TIFF, RAW alike), videos the QuickTime
  Rotation tag (no flips). The new value is found by turning a 3×2 probe with Pillow's own reading
  of each value, so it can't disagree with the thumbnails; a test writes every turn with exiftool
  and checks Pillow shows it. Hash, size and sync time are updated so the next scan doesn't call
  it an outside edit; the thumbnail is redrawn at once, faces and image-model vectors in the
  background. Finding photos that need turning automatically is not in yet: a CLIP or SigLIP
  probe on the stored vectors was right 55–61% of the time (its most confident picks are real
  upside-down scans, the rest isn't good enough).
- **The vision check works with qwen3-vl:32b, twelve times faster.** Two bugs. Ollama's 32k
  default context put a quarter of the model on the CPU (29 GB on a 24 GB card): 3.5 photos a
  minute. One photo and one question need 1,114 tokens, so it now asks for 4k: 100% GPU,
  ~40 a minute. And qwen3-vl thinks even with `think: false`, so the 4-token answer was
  "<think>\nSo," and every verdict came back unsure. The verdict now comes from the yes/no odds
  at the first token when the word is missing: on 100 look-alike Level 2 pairs it was right 79%
  of the time (letting it reason: 78%, at 6.8 s a photo instead of 1.4 s).
- **The vision check after Learn all tags crawled at 1 photo a minute**, with fernKam open. Its
  own image and face models (0.45 GB) and a browser (0.5 GB) left no room, and Windows pushed
  0.89 GB of the 21 GB vision model into shared memory: reading one photo took 115 s instead
  of ~1 s. The check now releases fernKam's image and face models first (both reload when next
  needed) and asks for a 2k context (a photo and question measure 1,113 tokens), which halves
  the cache again. It checks each tag's best 10 suggestions, not 30 (7,007 photos queued
  became 2,941); Tag Review checks more on request. Tasks has a **Cancel** button on running
  jobs (the backend could cancel, nothing showed it), and the vision step now stops within a
  photo instead of at the end of a tag.
- **The size slider scales every photo grid**: Tag Review (was 150 px, `md`) and the four Face
  Review grids (110–140 px) now follow it like Photos, Stacks, Smart albums and People.

### Done · Export for web, and Camera tags

- **Workflows › Export for web (Flickr).** Point it at a picture or folder; it writes 2048 px
  JPEG copies outside the library with title, caption, research keywords (common/Latin/current
  name, genus, family, order, group, status, state), camera, model and lens, rights and "data
  mining prohibited", and a `Ref:` line back to the original. Edited copies borrow their
  original's tags. Keywords are flat names; people and excluded tags stay off. First run: an
  edited Z9 macro of a juvenile Wingtail Crayfish, 2048×1310, 537 kB, 11 keywords, in 5.6 s.
- **Camera fact tags** (Camera › Nikon › Z9, Camera › Canon › 40D) from each photo's EXIF:
  96 camera records → 81 tags, 106,141 photos tagged. Kept in step at Learn all tags. Not
  flagged for write-back (the file already records its camera; flagging would rewrite every
  original).

### Done · Research keywords in the files (2026-10-12)

- **Export for web keywords grew** (one builder for web copies, Flickr and files): class, plain
  words (reptile, amphibian, herps), Flickr machine tags, plain threat words, state / county /
  country only where written, older Latin names from captions, cave, "film" for scans, and a GBIF
  lookup by Latin name for species tags not yet linked (19 tags, e.g. Florida Longbeak Crayfish).
  Flickr draft: 3,395 of 3,397 photos gain tags, about 10 each, at most 28 in all.
- **Workflows › Portfolio keywords and tags** (one pass to keep wildlife folders in step): species
  folders → approved species tags (merged names found through GBIF, no duplicates made), GBIF links +
  IUCN / introduced Status + Camera tags (as Learn all), and research words + Darwin Core stored in
  `photos.research` (migration 0036) for DB → Files to write into the flat keywords and `XMP-dwc`.
  GBIF's respelt names are accepted (*Heterodon platirhinos*). Preview on Portfolio + his Level 2:
  1,257 species folders, 4 pictures to tag; 72 tags to check with GBIF. No "USA" keyword (states and
  counties only).
- **Other names in a folder** (2026-12-14): "Santa Fe Cave Crayfish (aka Red-eyed Cave Crayfish)
  (Procambarus erythrops)" is read as a species folder; the aka name is kept as a keyword. Its 37
  pictures: tag renamed to Santa Fe, research words and Darwin Core rewritten and written to the
  files (37 of 37, 0 failed).
- **Backup** timeout 5 min → 1 h (the dump outgrew it; two cut-off dumps had been listed as
  backups); a failed dump is deleted; restore has no timeout (a killed `--clean` restore leaves a
  half-dropped database).

### Done · Reference tags: a licensing Ref that survives renames (2026-10-14)

- **Reference fact tags** (`reference_tags.py`): `Reference › ARC-<n>` for the archive's photos
  (`ARCHIVE_FOLDER`), `REF-<n>` for the user's (both prefixes set in `.env`). `<n>` starts as the photo's id, but the tag is the record: it is written into
  the file (DB → Files), never recomputed, and a new Ref skips numbers already taken (a rebuilt
  database). The NEF, TIF and JPG of one image may share a Ref.
- **Export for web** puts the Ref in the `Ref:` line instead of the folder path. A preview shows an
  existing Ref or `REF-(new)`, and a real export gives one. The Reference branch stays out of keywords.
- Given to all of Portfolio and his Level 2: 45,280 pictures, 41,654 Refs (the 3,387 on Flickr keep
  their own id). A RAW and its JPG share a Ref: stacks first (1,832 new Portfolio stacks, 1,798 pairs
  merged), then 44 same-name JPG/TIF pairs outside stacks. 2 stacks keep two Refs, because both edits
  are on Flickr. All Refs are flagged for write-back. On Flickr, all 3,398 `Ref:` lines now show the
  Ref instead of a path (2026-10-15). They were checked by reading every photo back.
- **Portfolio keywords and tags** step 4 keeps this up: stack, then give Refs to new pictures.
- **`/api/tags`** leaves the Ref tags out of the full list (1,461 tags listed, not 43k); search finds them.
- **DB → Files uses 1 worker, not 4.** The test: copies of his 68 MB TIF scans on the library hard
  drive. One worker took 0.77 s a file (88 MB/s); four took 2.78 s (25 MB/s), because parallel full-file
  rewrites fight over the disk head. Staging through the SSD (0.81 s) gained nothing. Pixels stay
  byte-identical; files grow by about 500 bytes. That's 54k files and 3.5 TB queued: about 11 h instead
  of about 40 h.

### Done · Cull mode: species first, then file, edit and export (2026-10-18)

The species tag now decides the folder, so a shoot can be culled and tagged while it is still in
AA_RAW, and filed in one step (`api/routers/cull.py`). Before, Export for Web only knew the species
once a photo had been sorted by hand into its folder, and edits saved loose in AA_RAW lost their tags.

- **Review is now Cull.** New keys: **T** To do (fact tag), **S** species search, **A** last species
  again, **E** edit. A species panel shows what the photo looks like: the species of its 40 nearest
  approved photos by BioCLIP 2 (else CLIP). On a 13 Oct crayfish shoot it names the Florida
  Longbeak at 100%; about 1 s a photo (5 s for the first). Browse Wildlife's groups or search by name;
  a pick applies to the photo, its burst or every kept photo, and to every version of the shot (NEF,
  PureRAW `jpg/`, `dng/`, `edited_`).
- **File into species folders** (Cull button, right-click): preview, then move each shot with its
  versions and sidecars to `Portfolio/<group>/<Common (Latin)>/`, RAWs in `RAW/`, DNGs in `dng/`. The
  folder already holding most of the species wins; a new one is named after the tag ("Snakes" files into
  the existing `Snake`). It replaces *Promote to portfolio*, which had no UI; that endpoint,
  `promote_destination()` and `test_promote_destination.py` are removed (2026-10-19).
- **Right-click › Edit in Affinity Photo** opens exactly the file clicked (the Store app's
  `AffinityPhoto2.exe` alias; `EDITOR_EXE` overrides). The first version looked for a DNG first; the user
  wanted no hidden swaps.
- **Right-click › Export for Flickr** makes the Export for Web copy of exactly the pictures clicked
  (JPEG, TIFF or PNG; a NEF or DNG is skipped) in the export folder, to upload by hand. The user chose
  no automatic upload; the first version's upload code (`flickr.py`) was removed the same day.
- **PureRAW's DNGs leave the library** (2026-10-19): 1,623 DNGs (271 GB) under Portfolio, only 502 of
  them catalogued, moved to another drive with the same folder structure. They were working files:
  each a second copy of its NEF for thumbnails, model vectors and DB → Files to rewrite. Editing them
  happens in Affinity, outside fernKam.
- **His captions vs his Level 2 folders, rerun** (2026-10-20): of 35,902 photos, 3,351 carry typed text
  that names a species; 18 named another one, 4 of them real (the rest typos or older names). Fixes it
  turned up, in the shared code:
  - A caption's Latin becomes an "older name" keyword only when GBIF says it is the photo's own species
    (`same_species`): *Bufo terrestris* stays, *Calocitta formosa* on a Black-throated Magpie-Jay goes.
    On Flickr, 25 of his photos carried such a tag; 2 wrong ones removed, 2 wait on the user, the rest
    are a second species in the frame or an older lumped name.
  - GBIF's English name is capitalised per word, not by `.title()` ("Davy's Naked-backed Bat").
  - Portfolio keywords and tags: a new species folder's tag is found (or filed) among species tags
    only; a group tag ("Birds") on its pictures had been taken for the folder's species. Run on one
    new folder, it now asks the catalogue for neighbouring species to file the new tag beside (the
    new Eastern Whip-poor-will landed under Birds, linked to GBIF, IUCN Near Threatened).
  - The rerun on his Level 2 took 38 min: 2,229 of 35,924 pictures got corrected research words.
  - The user's calls settled the whole review list (0 rows left): 5 photos moved to the right species
    folder, 2 folders and tags renamed, 14 isopods and 12 treefrogs refiled, a hybrid given both tags,
    and 8 Flickr copies retitled or retagged, each backed up first and checked after. Then the moved
    files took their folder's name (14 isopods, 23 treefrogs) and Cope Gray became Cope's Gray
    Treefrog (folder, tag and files); his own non-numbered filenames were left as he named them.
- **Albums tree right-click** (2026-10-19): *Refresh this album* scans just that folder and its
  subfolders (102 files checked for a shoot, against 121,333 for the whole library); *Reread metadata
  from files*, *Write metadata to files* (changes not yet written only) and *Show in File Explorer*.
- **A folder filter no longer takes look-alike siblings** (`in_album`, 9 call sites: grid, map, stacks,
  write-back, reread, face scan). It matched by name prefix, so a `People/<name>` folder showed 25
  photos, including `<name> at Beach` and seven more folders; now 16. `Holidays/2022/New Years` 50 → 45.
- **Remove non-keep RAW** leaves folders with no pictures at all alone: with culling on NEFs, a shoot
  without PureRAW JPGs would otherwise have been binned whole.
- **Vertical RAWs open upright** (2026-10-21): the full view re-encoded a NEF/CR3's embedded preview
  and dropped its rotation flag, so the 210 vertical NEFs and 105 CR3s showed sideways while their
  thumbnails were right. The shared RAW reader now returns upright pixels.
- **Sort by File type**: JPG first, then TIFF, other pictures, RAW and video, by filename within a
  type; keyset paging checked across the type boundaries (119 photos in pages of 7 = one page).
- **Right-click: Add / Remove Flickr tag** (2026-10-22): the user's or the archive's
  Flickr fact tag on exactly the clicked pictures; the archive folder and both tag names now come
  from `.env` (`ARCHIVE_FOLDER`, `FLICKR_TAG`, `ARCHIVE_FLICKR_TAG`), which also sets the Ref prefix.
  Backfill: 4 of the 6 uploads since the last Flickr map matched by their Ref line and are tagged.
  Export for Flickr now marks what it exports too (the user uploads what they export).
- **Right-click: Smaller copy for sharing**: full-resolution JPEG at quality 85 in the export
  folder's `Share/`; a 130-photo PureRAW shoot went 1.88 GB → 0.74 GB.
- **DB → Files no longer sticks on a cut-off write**: 5 of his TIFFs had a `_exiftool_tmp` left
  from writes interrupted on Oct 13–14, and exiftool refused them every pass. The write-back now
  removes such a leftover (10+ min old, original intact) first. 3 more TIFFs had a damaged EXIF
  block from an old Windows tool; rebuilt with exiftool (pixels identical). All 8 then written.
- **Maintenance's "Write N pending" counts only what DB → Files writes** (live still images): it
  showed 48 when all 48 were tagged videos, which the write-back never touches, and the run said
  "No photos to process". One shared filter now (`WRITABLE`); the count reads 0.
- **Hand edits write themselves** (`auto_write.py`, 2026-10-24), like digiKam without "lazy
  synchronization", but only for edits to a photo you're working on: written ~8 s after the photo
  was last touched, one file at a time, through the same code as DB → Files (`write_photos`).
  Bulk jobs and edits over 50 photos stay batch. Measured on the hard drives: 0.3 s for a 6 MB JPG,
  0.5 s for a 114 MB TIFF per write. End to end on a real photo: the tag reached the file 9 s after
  the edit, the database recorded the write, and the viewer's new File row went from "Writing in a
  few seconds…" to "Up to date".
- **File shoots** (2026-12-12). A Tools page that lists every shoot waiting in `AA_RAW`
  and groups its look-alike shots (BioCLIP cosine ≥ 0.9 to a group's first shot). It guesses
  each group's species once, the way Cull's species panel does, and shows the Portfolio folder
  each species would go to (existing or new). You approve rows, fix them with Change… or by
  picking tiles, and File then tags each shot's versions and moves them with Cull's own filing.
  A shot already approved as a species keeps it. On the 8 waiting shoots (622 shots) this made
  84 groups in 65 s, against 11.4 min guessing shot by shot. The largest shoot (305 shots,
  27 species) takes about 35 s. Every filing move, from Cull too, is now appended to
  `backend/data/file_moves.csv`. Fixed along the way: sub-group tags (Woodpeckers, Warblers,
  Rattlesnakes and 8 more) counted as species, so Cull could suggest "Woodpeckers", and filing
  would have skipped as "more than one species" any of the 3,778 photos tagged with both a
  sub-group and its species.
  Species now means a Wildlife tag with nothing under it.
  **Same day, second pass.** Look-alike groups are gone. Each tile is now one shot (its NEF and
  JPG move together) with its own guess, so one wrong guess can't carry a whole burst into the
  wrong folder. That was affordable because Cull's guess (`photo_info`) got 25× faster. Before,
  it searched for neighbours with "has an approved species" inside the vector search, which
  checked tags candidate by candidate: 0.5 s a photo. Now it takes the 400 nearest of all photos
  and keeps the 40 nearest identified ones: about 20 ms a photo. On a sample of 22 shots it picked
  the same top species as the old search every time. The 4 waiting shoots (121 shots) are guessed
  in 2.3 s. Tiles follow the status bar's size slider. **Re-guess** guesses a shoot again, and
  approvals made since then count at once (guesses come straight from approved photos; there is
  no model to retrain). Filing, from this page or from Cull, now runs Portfolio keywords and tags
  on the destination folders: GBIF and Status tags, camera tags, research words, Darwin Core,
  stacks and Refs. It then writes what changed into those folders' files, as DB → Files would,
  and both runs show in Tasks.
  **Adding a species here** (2026-12-18). Change… and Another species… end in a **+ New species…**
  button when the species isn't a tag yet (it used to say "add it in Tags first"). You give a
  common and a Latin name (a pasted "Common (Latin)" fills both), a Wildlife group and optionally a
  sub-group; `POST /api/cull/species` makes the tag "Common (Latin)", the picked shots move to a row for it (approved, like Approve on a suggested row) and that row
  shows its Portfolio folder as new. Filing makes the folder, and the after-filing pass links GBIF
  and adds the Status tags, as for any species. A Latin name that is already a tag is used instead
  of making a second one, and GBIF's spelling is checked at once: a typo or an unknown name shows
  as a warning and the tag is still made. Refused: no common name, a Latin name that isn't
  "Genus species", characters a folder can't hold, a parent that isn't a group.
  `tests/test_add_species.py` runs these on a rolled-back transaction with GBIF stubbed (it caught
  an empty common name being accepted). Not tried against the live library: pressing Add and
  filing a real shoot. Choosing a species by hand (Change… or Another species…, existing or new)
  now approves those shots as it, the same as Approve on a suggested row; before, a pick still
  needed its own Approve click. Checked in the browser on the live shoots with the create call
  faked and nothing filed: both routes gave an approved row that "File approved" counted.
  Cull's species panel doesn't have it yet.
- **Feels like it's live** (2026-12-12). The "library changed" signal, which makes open views
  reload, used to come only from scans. Now filing, every workflow and the duplicate clean-up send
  it too, so Photos, the album tree and File shoots follow without a refresh. File shoots also
  re-guesses a shoot whose shot count changed elsewhere. A reload no longer swaps the grid for
  "Loading…" and throws you back to the top. The grid stays, dims while a new list loads, and
  keeps your place unless the list is a different one (a different first photo). A background
  task that ends now shows a toast that fades on its own: "<what ran>: <how it ended> (<time>)",
  with failures in amber, kept up longer. That works even for tasks too quick to be seen running,
  because the status-bar poll asks for tasks ended since its last poll (`ended_since`) and never
  fetches the full 547 KB task list. `toast()` sits beside `notify()`/`ask()`. File shoots uses it
  for a clean filing and keeps the dialog for anything skipped or failed.
- **No manual write after keywords** (2026-12-12). A real run of Portfolio keywords and tags from
  the Workflows page marked what it changed and then waited for Maintenance › DB → Files. That's
  how 9,210 Portfolio pictures ended up with research words and Refs only in the database. Now
  `keywords_then_write` writes everything still unwritten under the folders it ran on, as DB →
  Files does (a second task in Tasks). Filing uses the same helper. Small edits (50 photos or
  fewer) were already written about 8 s later by auto-write; bulk tag edits still wait for
  DB → Files. Catch-up run the same night on both portfolio roots (46,275 pictures, 1,280
  species folders): keywords took 27 m 31 s (162 got their folder's tag, 338 new research words,
  183 Refs, 23 Status links), then 7,594 pictures written with 0 failures. That left 2 unwritten
  pictures in the whole library, both outside the portfolio roots.
- **Scientific and GBIF section** (2026-12-13). The research words and Darwin Core fields that
  Portfolio keywords and tags writes into the files had shown only on the right panel's Info tab,
  and not in the viewer at all. A "Scientific and GBIF" section now sits under the tags in both
  the full-size viewer and the right panel's Tags tab, wherever a photo has that data. It shows
  each species tag's GBIF link (opens gbif.org) and its IUCN and Introduced to the US status, the
  Darwin Core fields, and the keywords in the file. The photo detail endpoint returns the GBIF
  facts from `species_status` and `tag_species`.
- **One continuous grid** (2026-12-13). The grid had pages of 500 with Previous/Next buttons. Now
  it's one list that loads the next 500 as you near the end, using the keyset cursor the list
  endpoint already had, as digiKam and Lightroom do. Checked on All Photos (125,644): five
  scrolls to the bottom loaded 500 each, to 3,000; the rows on screen matched the same list
  fetched by offset, in order. The viewer loads more as it steps past the last loaded photo. A
  reload after a library change loads as far as you had scrolled, so you keep your place. Ctrl+A
  selects what's loaded so far and says so. The scrollbar only covers what's loaded so far.
- **Show file types instead of sorting by them** (2026-12-13). The "File type (JPG first)" sort is
  gone. The photos toolbar now has Show checkboxes (JPG, RAW, TIFF, Other, Video), and unticking
  RAW shows only the finished pictures. The choice is kept across albums and restarts, and the
  list endpoint takes `hide_types`. The sorts are newest, oldest, highest rated, filename A–Z,
  the new "Largest first" (with its own cursor) and recently imported. An old link's unknown sort
  now falls back to the default together with its cursor; before, it could repeat the first page
  forever. Checked on a 447-item month folder: hiding RAW left 408, all JPG and MP4. Largest
  first came back in size order, and stayed in order across a cursor page.
- **New logo** (2026-12-12). A fern frond in autofocus brackets, its tip still uncurling like a
  fiddlehead, green on a near-black green tile. It replaces the camera icon in the favicon, the
  nav rail (it was the letters "fK") and `assets/fernkam.ico`. `scripts/generate_icon.py` draws
  the .ico from the same 64-unit shapes as the SVG. The exe was rebuilt with it the same night:
  its embedded icon was checked, and it started cleanly and shut down fully when its window closed.
- **Color profiles** (2026-12-12). Settings › Appearance has 20 named profiles (Classic, Darkroom,
  Golden Hour, Blue Hour, Fern, Lightbox, Sepia, Field Guide…). Each pairs one of 10 background
  tints with one of the 10 accents, and either can be changed after. A tint is 11 CSS variables
  over Tailwind's zinc-* scale (`[data-surface]` in app.css), the same trick the accents use for
  amber-*, so no component changed. The two light tints (Paper, Cream) run the scale backwards.
  Each profile card previews in its own colors. The page background and scrollbars, hard-coded
  before, now follow the tint. Known rough edge: the light tints keep a few fixed violet and
  emerald tints that were picked for dark backgrounds.
- **Misfiled pictures moved by hand lose the wrong species** (2026-12-12). Portfolio keywords
  and tags gave a picture its folder's species but left the old one. It said so once ("worth a
  look"), then never again, so the wrong Latin name stayed in the research words, Darwin Core
  and Status tags written into the file. Now a picture that the scan saw moved out of one species
  folder into another loses the old folder's species tag. Steps 2–3 then drop its Status tags
  and research words, and DB → Files rewrites the file's keywords. A species above or below the
  folder's (a species tag in a subspecies folder, a genus tag) is left alone. So is another
  species the picture wasn't moved out of (two in frame), which is now listed on every run.
  Preview on Portfolio: 4 pictures to fix (2 Little Blue Herons out of Tricolored Heron, 2 Wood
  Storks out of American White Ibis). Across both portfolio folders, 394 pictures carried a
  second species: 358 were Great Egret species tags in a subspecies folder (left alone), and the
  rest were mostly subspecies or genus pairs.
- **Discover shows 1,000 results, and the right ones** (2026-12-16). A search for "kids with
  pumpkins" missed the photo it was for. The photo had its CLIP vector (125,635 of 125,644 are
  embedded); the search didn't reach it. Discover asked for 200 results and got 40, because the
  vector index stops at `hnsw.ef_search` rows (40 by default), and the photo ranked 52nd. Of
  the true top 100, the index returned 40. Text search now compares against every photo:
  0.43–0.47 s for the top 1,000, which the grid scrolls through. The index set to 1,000 rows was
  no faster and missed 1–2.5% of the top 1,000. Suggesting tags for a folder used the same
  index filtered to tagged photos and ran short too: it now keeps scanning (41 neighbour votes
  instead of 24 on a 2026-10 phone folder, +0.1 s). Similar photos and one photo's suggested
  tags already compared against every photo (measured: same results either way).
- **Discover searches with SigLIP 2** (2026-12-16). 15 searches with known answers: everyday
  scenes scored by the photos in folders named for them (Halloween, Christmas, weddings,
  birthdays, beach, graduation, pumpkins), wildlife by approved species tags. Right photos in the
  top 100: CLIP 250 scenes / 600 wildlife, **SigLIP 2 314 / 692**, BioCLIP 2 264 / 718, CLIP and
  SigLIP 2 merged 291 / 665, all three 279 / 698. So it is SigLIP 2 alone, not a mix; CLIP is
  the fallback while SigLIP 2 isn't installed with its text part. 0.55–0.63 s a search (4 s for
  the first, loading the text part). SigLIP 2's scores sit near 0.1 and don't compare across
  searches (nonsense text scores like "wedding"), so it returns its best 1,000 with no cut-off.
  Similar photos and suggested tags still use CLIP (not measured). A SigLIP-sized cast in the
  query failed on BioCLIP 2's rows (same table) until the model filter moved into WHERE.
- **One place to index: Maintenance › Search index** (2026-12-16). Indexing lived in three places
  (Discover's "Index N more" for CLIP, Tag Review's Models panel per model, every scan for new and
  changed photos). The card lists each model's indexed and missing photos and runs one task:
  index the missing photos, re-index a folder (and the folders in it), or re-index everything,
  with every model in use. Discover's button and the Models panel's CLIP button use the same job.
  Measured: a 3-photo folder rewrote 3 vectors per model; the library's 9 missing are unreadable
  by every model (8 HEIC phone photos, whose reader isn't installed, and one video). Installing
  a new model stays in the Models panel. Maintenance's task watcher also stops on a cancelled
  task now (it only knew completed and failed).
- **Workflows' pipeline refreshes** (2026-12-16). The Pipeline and RAW health numbers loaded once,
  so they showed what was there before a run. They reload when a workflow finishes and when the
  library changes (a scan, another page's moves). Checked in the browser: one load on open, one
  after a run.
- **Newer vision models tried for the double-check; qwen3-vl:32b stays** (2026-12-16). 50 photos
  with an approved species, each asked about its own species (yes) and a look-alike from the
  same group (no), the way the check asks, on a 24 GB card with the desktop's apps using 4.7 GB:
  qwen3-vl:32b 84/100 (39 yes, 45 no) at 0.89 s a question; **gemma4:31b 87/100** (40, 47) at
  3.0 s; qwen3.8:27b 82/100 (46, 36) at 0.96 s. Three points on 100 questions is within chance,
  Gemma 4 is 3.4× slower, and Qwen3.8 says yes to 14 of 50 look-alikes, the mistake a
  double-check is there to catch. Not changed: Ollama 0.40 reports which models see, so a newer
  model is found without adding its name to the list. Both removed from Ollama afterwards (37 GB),
  and the five unused older ones too (llama3.1:8b, llava:13b, minicpm-v, llama3.2-vision:11b,
  moondream; 28 GB): only qwen3-vl:32b is left.
- **iPhone HEIC photos open** (2026-12-16). The library's 8 HEIC photos had no thumbnail and no
  search vectors: Pillow can't read HEIC by itself. `pillow-heif` is now a dependency, registered
  once in `fernkam/__init__.py` so every place that opens a picture reads HEIC (thumbnails,
  search indexing, faces, Cull, export), and the viewer turns HEIC into JPEG as it already did
  for TIFF, since browsers can't show it. All 8 now have a thumbnail (0.3–0.5 s each) and CLIP,
  SigLIP 2 and BioCLIP 2 vectors. Face crops now decode the way face detection does (cv2 could
  not read HEIC): the 36 faces in their folder got crops in 5 s. Their face boxes read from the
  iPhone files' own face tags were off on sideways photos: fixed in the next entry.
- **Face regions in files turn with Orientation** (2026-12-16). A file's MWG face regions sit on
  the image as stored, before EXIF Orientation turns it; fernKam's face boxes sit on the picture
  as shown (detection, crops, viewer). iPhones write them so: AppliedToDimensions 5712×4284 on an
  orientation-6 photo, face roll 270, boxes square only in that frame. fernKam ignored
  Orientation both ways. Reading: `region_to_box` turns each region (a region whose
  AppliedToDimensions is the shown size is taken as shown), and Focus/Pet regions are no longer
  imported as faces (iPhones add a Focus region over each face). Writing: `box_to_region` turns
  boxes back, so digiKam, Lightroom and Photos read them in place. The unused
  `write_file_metadata` (same old math) is gone. Measured: of 39 faces ever imported from files,
  22 on sideways iPhone photos (JPEG and HEIC) move onto the faces (14 checked by eye), 8 were
  already right, 6 are Focus regions, 3 have no region left in the file. fernKam's own write-back
  had put regions with the old math into ~5,050 rotated photos (3,919 orientation 6, 786
  orientation 8, 345 orientation 3; 12 of 12 sampled files match it). Applied: the 22 faces moved
  (crops re-cut), the 6 Focus regions removed, and all 5,050 files rewritten through
  `write_photos` (the DB → Files path) in 28 min, 0 failed; 30 random files read back to the
  database's boxes. `tests/test_face_regions.py` checks all 8 orientations against Pillow's
  exif_transpose and the round trip. `tests/test_heic.py` makes a HEIC and checks
  a thumbnail comes out.
- **Maintenance › Rebuild: digiKam-style "redo these" for a folder or the library** (2026-12-16).
  Tick any of Files, Metadata, Fingerprints, Thumbnails, Search vectors, Faces, Face crops, Face
  matching, Tag models, Place names, Video lengths, Stacks; hover says what each does. One
  `rebuild` task runs the existing jobs one after another in that order, each with a new `redo`
  and folder option (thumbnails, crops, hashes, video lengths, faces, places gained them; metadata
  and search vectors had them), waits for each, and hands a Cancel on to the running one. Face
  matching and Tag models are library-wide. A folder with no photos is refused up front; a job
  that can't start (a scan already running) stops the rebuild with that reason. Measured on a
  3-photo folder with the 9 folder steps: all ran in order. The face scan's library-wide
  auto-confirm sweep took ~2.5 min there for no new faces; it now runs only when faces were
  found (4 s). The hash job now honours Cancel. `tests/test_rebuild.py` starts every step against
  stand-ins and checks no FastAPI default leaks into a direct call. A pasted disk path
  (`D:\…\Portfolio`) gave "No photos in …": every folder filter now takes one (`rel_album` in
  `in_album`), so it finds Portfolio's 10,168; the library root typed in is refused rather than
  starting an unconfirmed whole-library job (Rebuild and Re-index folder).
- **Audit pass 2: face score writes, task polling, dead code** (2026-12-18, 125,644 photos;
  migration 0040; database statement counters since their reset on 2026-11-10):
  - *Face scores.* The auto-confirm sweep wrote each face's `best_match_score` in its own UPDATE:
    961,380 of them, 599 s of database time, 2.47 GB of WAL. The score was a key of a partial index
    (`ix_faces_confirmed_by_score`), and a column in any index stops an UPDATE from being HOT, so
    every write also added an entry to each of `faces`' indexes, the HNSW ones too. The sweep now
    sends one `unnest` UPDATE per 5,000 faces and touches only the rows whose score changed (5,000
    unchanged scores: 12.6 ms and nothing written; one UPDATE each is ~3 s). Migration 0040
    replaces that index with `(confirmed_by) WHERE status = 'confirmed'`, the only part the audit
    queue (`/recent-auto`) reads: a page of 100 takes 4.4 ms on a copy, 9.2 ms with the old index.
    On a 10,000-row copy, without the score in the index 5,481 of the first pass's updates were
    HOT (none with it), at 13 µs a row against 31. `tests/test_face_score_update.py` checks that
    unchanged scores are not rewritten (without the `numeric(5,4)` cast, 199 of 200 equal scores
    looked changed). Applied at the first start after the change.
  - *Task polling.* About ten pages watched one background task by fetching `GET /api/sync/tasks`
    (the 200 newest) and picking theirs out: 81,306 calls, 239 s of database time. They now ask
    `GET /api/sync/tasks/{id}`, answered from the in-memory task cache first (404 for an unknown
    id). The Tasks page still reads the list.
  - *Deleted* (about 340 lines net). 12 backend functions nothing called (`list_countries`,
    `set_cover`, `batch_detect_all_faces`, `find_similar_numpy`, `mime_for` and others), 5 client
    methods, `BatchEditBar.svelte` (163 lines, never imported), 3 scripts nothing referenced
    (`check_db.py` queried a `people` table that no longer exists), `lucide-svelte` (the
    duplicate of `@lucide/svelte`) and `structlog`, `cryptography` and `python-multipart`, which
    only `pyproject.toml` named (the lock lost them and `cffi` and `pycparser`: 143 lines).
    `/api/summary` takes its Faces and Changed-outside counts from
    the endpoints that own them instead of a second copy of their SQL: 26 ms warm, 96 ms cold, called
    in-process (the 0.46 s in the rail table above was measured before this).
  - *Smaller.* Cull's key A (last species) works right after a restart, because it reads the saved
    recents; Discover follows Ctrl+K's `?q=` when you are already on it and has its size slider
    back; the palette's look-alike search stops when the palette closes. The filmstrip's To do dot
    read a plain Map, so it did not appear when a photo's info loaded or after Mark To do: it
    follows a reactive set now (checked in the built app: opening a To-do photo lights its dot).
    Tag review's heading shows the tag's name with its Latin name in italics (it wrapped a path,
    which never has brackets). `people.py` says `pattern=`, where FastAPI deprecated `regex=`.
  - *Left on purpose.* Search's one OR over filename, caption, tags and camera. As a UNION it takes
    0.6 ms instead of 193-213 ms for a word nothing matches ("zzzqq", "d500") and 2.1 ms instead of
    133 for "Great Blue", but 124 ms instead of 0.9 for a word that matches many ("nikon"). The
    server's own settings (`shared_buffers` 2 GB is under the 2.1 GB of HNSW indexes; WAL
    compression is off). `suggest_tags_bulk` has no screen but is 3.3's. Next by database time:
    the sweep's nearest-neighbour join (28 s a run), embeddings read back as text (6.3 million
    rows, 398 s) and parsed in Python, Tag review's per-tag scans (93 ms x 2,049 calls) and
    `embed_status` (three scans, 256 ms a call).
- **Face review opens the photo again** (2026-12-19). The redesign (`bc9fd09`) had dropped
  double-click-to-open; only the Unknown cluster kept a hover eye button. Double-clicking a face
  now opens the photo viewer from Unknown (clusters), Recently auto-confirmed and a person's
  Candidates. On Confirmed a click still opens the face close-up, and double-clicking the close-up's
  face opens the photo (the close-up closes first). The viewer now takes the keys on every view:
  before, only Unknown ignored them, so A, Enter, I or D pressed in the viewer would have confirmed,
  ignored or deleted the focused candidate behind it. Checked in the browser on the live library
  with writes blocked: each view opened the photo; over Candidates, ArrowRight, A, Enter and D moved
  nothing and sent nothing (ArrowRight moves focus once the viewer is closed); an Unknown cluster
  still read 20 / 20 included after a double-click, since its two clicks toggle a face out and back
  in. On a Confirmed tile the first click opens the close-up, so a double-click reaches the photo
  only when the second click lands on the close-up's face.
- **Indexing: fewer reads, a thread count, a GPU kept busy** (2026-12-20). Rebuild of a big
  folder was estimated at 19–20 hours, mostly reading the same files again from the D: hard drive
  (7 JPEGs/s with one reader, 15/s with twelve). Five changes; every speed below is measured on
  the real library unless it says estimated, and none wrote to the library or the database.
  - *Maintenance › Indexing threads* (1 to the machine's 12): saved in `app_settings`, applied at
    once to a run in progress (`indexing.gate` counts the photos being worked on and is checked
    again whenever the number changes: lowering it lets the ones started finish, raising it starts
    waiting ones at once). Scan, thumbnails, fingerprints, faces and search vectors all go through
    it, and their CPU work runs on 12 threads of `indexing.POOL` at below-normal priority (a pool
    thread reads priority −1 where the main thread reads 0), so a game or fernKam's own window wins
    a core they both want. One file over 48 MB is read at a time (`indexing.disk`): on that drive
    four readers of big files gave 25 MB/s and one gave 88 MB/s. Replaces the env settings
    `FERNKAM_FACE_CONCURRENCY` and `FERNKAM_THUMB_CONCURRENCY`. `tests/test_indexing.py`.
  - *Fingerprints skip unchanged files.* Rebuild's step used to read every byte of every file.
    It now hashes a file only if it has no fingerprint, no recorded read time, or its modified time
    is more than the scan's 2 s slack away from the one fernKam recorded when it last read it (the
    rule the scan and the metadata refresh already use; the file size is not used, it goes stale
    when metadata is written into a file). Over all 125,612 files the check took **5.5 s on 4
    threads, 7.6 s on 12**, and **0 files** needed a new fingerprint. Not covered: a file
    changed with its modified time put back.
  - *Thumbnails decode once.* The four sizes were made by four separate opens of the original,
    one photo at a time. Now one decode feeds all four, 12 photos at once. The output is
    **byte-identical** (704 of 704 files over one real folder; the test compares synthetic
    JPEG-with-EXIF-turn, 16-bit TIFF, palette PNG and unreadable files with a verbatim copy of the
    old code), because Thumbnail refresh compares a regenerated thumbnail with the cached one and
    treats a difference over 1.5 as an edited photo, forgetting its faces and vectors: JPEG
    `draft` decoding and chained sizes (1.9) and WebP encoder method 2 (2.0) both exceeded it, so
    neither is used. The real backfill job on `Ordered by Dates/2019/05` (176 JPEGs, 725 MB, files
    in the page cache): **2.2–2.3 photos/s before, 8.0–8.3 on 12 threads** (4.9 on 4, 1.6 on 1). The
    drive reads that folder cold at 40 MB/s (17.9 s), about 9.8 photos/s, so the job is close to
    the drive's own limit. Per photo on one thread: JPEG 810 → 682 ms, TIFF 1,159 → 812, NEF
    1,371 → 913. Not applied: WebP method 2 encodes the xl size 2.8x faster (87 ms against 240;
    sm 3 against 11, md 11 against 30, lg 41 against 112) for 2.4–2.7% more bytes and 0.3 dB lower
    PSNR (xl 38.58 against 38.90), but its md differs from method 4's by 2.03 on average, so the
    refresh's comparison would first have to tolerate that.
  - *Faces: new photos only, two models.* The Faces step scans photos with no scan yet, 2,919
    images today, unless "scan photos again that were already scanned" is ticked (it used to redo
    all of them). InsightFace now loads detection and recognition only; the age/sex and two
    landmark models ran for every photo and nothing reads them: 25.9 → 15.5 ms per photo on the GPU
    thread (90 random JPEGs; same faces, same boxes and scores, embeddings differing by 0.000000).
    The scan runs a few at a time through the gate with no batch of 50 to wait for. Not measured
    end to end: reading from the drive limits it to about 7–15 photos/s, under the GPU's 64.
    `tests/test_scan_faces.py`.
  - *Vectors: decode ahead of the GPU.* Each chunk's thumbnails are read and preprocessed on the
    pool while the GPU runs the previous chunk, and its rows are written while it runs the next
    (`embed_index.embed_chunks`; one inference thread and one input shape per model, as before).
    On 320 random photos each, no writes: **CLIP 139 → 267–287 photos/s (2.06x), SigLIP 2 11.5 →
    15.5 (1.34x), BioCLIP 2 65 → 103 (1.56x)**, vectors identical (largest difference 0.000000).
    SigLIP 2 is now bound by the GPU itself (64 ms a photo). Not done: decoding each photo once
    for all three models (decode is no longer what the GPU waits for).
    **Videos were the hidden cost.** 9,234 of that folder's 43,119 files are videos, which get
    only an "md" poster at import (0 of 300 sampled had "lg"), so SigLIP 2, which reads "lg",
    ran ffmpeg for each of them, one after another inside a chunk, on every run: 0.40 s each
    (12 sampled), ≈62 min of the 2 h 22 that Rebuild's vector step took. The poster is now made on a pool thread
    ahead of the GPU and kept on disk (`load_photo_image`; a file change already deletes every
    cached size of that photo). A sample a quarter videos, SigLIP 2, no writes: **5.3–5.5 → 14.2
    photos/s (2.6x)**, the same vectors. Database writes were not the cost: 0.90 ms a row for
    CLIP and 1.50 ms for the others, from `pg_stat_statements`, about 3 min for the folder.
    `tests/test_embed_pipeline.py` (order, unreadable photos, cancel, a failing GPU call leaves
    no write running, overlap, a made thumbnail is kept).
  - The real run of 2026-12-20 on the 43,119-file folder, old code: scan 48 s, metadata 51 min,
    fingerprints **3 h 08**, thumbnails **8 h 56** (33,885 photos, 1.05 a second), vectors
    **2 h 22**, then the face redo cancelled at 5,400 of 33,885 photos after 10.5 min (8.6 a
    second) having found 17 faces. From the measurements above, a repeat should take:
    fingerprints seconds; thumbnails 1.1–1.5 h (estimated: 6.5–8.2 photos a second from the warm
    12-thread job and the single-thread JPEG, TIFF and RAW times; the drive reads a sample folder
    cold at 40 MB/s, which caps JPEGs near 10 a second); vectors about 1 h (SigLIP 2 at the mixed
    14.2 a second = 51 min, CLIP and BioCLIP 2 about 10 more, estimated); faces only the 2,919
    never scanned. A full repeat is not run: these are not measured end to end.
- **Face review stops offering a person already confirmed in the photo** (2026-12-20). One person
  is one face per photo (a twins tag may repeat), but they were offered again three ways: the sweep
  promoted a face to "suggested" without looking at the photo's other faces (only auto-confirm had
  that guard), the person-by-person grid listed such faces with a warning triangle, and confirming
  a face left its photo's other suggestions of that person standing. Measured read-only on the live
  library: 59 of 4,194 suggested faces (48 photos, 11 people) named a person already confirmed in
  their photo, and the grid held 168 flagged tiles of 8,928 at 35% and over (72 of 2,597 at 50% and
  over), concentrated in a few people: one had 27 of its 47 tiles at 50% and over flagged, another
  7 of 8. Now `/candidates` leaves out every face from a photo where that person is confirmed (in
  SQL, so they no longer use up the 500 the page asks for), the sweep resets such suggestions before
  it commits, and confirming a face, one or a batch, resets that photo's (`drop_clashing_suggestions`).
  The review page drops the triangle and, once a face is confirmed, the rest of that photo's tiles.
  Checked on the real library: 59 suggestions would be reset and a second pass finds none; for the
  six people with the most flagged tiles the grid offers 223 of 262, 16 of 31, 358 of 365, 72 of 78,
  0 of 4 and 60 of 64, none from a photo with them confirmed; over HTTP the response has no
  `conflict` field and the counts match. In the browser (1400x900, the page's silent pre-birth
  clean-up call answered locally so nothing was written): 500 tiles, no triangles, no console
  errors. The 59 clear at the next sweep (Auto Sweep, or after a face scan); the grid is right as
  soon as the backend restarts. `tests/test_face_clash.py` (both queries, a twins tag, a person with
  no centroid, one photo's suggestion left alone while another is cleaned). Left as it was:
  approving a whole cluster marks the extra copies in one photo as ignored.
- **Smart albums removed; one search box** (2026-12-21). The 12 saved entries were one tag each, 8
  of them pointing at tags deleted in a tag reorganization and so empty. Page, side-bar entry,
  "Save as Smart Album", `/api/saved-searches` and the table (migration 0041, applied at the next
  start) are gone; the entries are kept in `backend/data/backups/smart_albums_removed_2026-12-21.json`.
  **Find anything** (Ctrl+K) is now the one way into search: Discover left the side bar and is named
  **Picture search**, the page behind the box. The box heads its two photo searches "What the
  picture shows" (10 previews, from 3 letters) and "Words on the photo", pictures first so Enter on
  a description reaches them, words first when the text has a number (a file name, a camera).
  Checked: 0041 run on the live database inside a transaction and rolled back (12 rows, dropped,
  recreated empty, 12 again), 47 of 47 test files, svelte-check 0 errors, and in the browser at
  1400x900: previews and 1,000 results for a description, a file name led with the words search,
  `/smart-albums` 404s, no console errors.
- **A new person can be named even when other names match** (2026-12-21). The naming box offered
  "Create" only when nothing matched, so one name containing "ed" hid it for "Ed". It is now under
  the list whenever no person has exactly that name (the server's own rule), exact names and names
  starting with the typed text come first, and Enter no longer takes a mid-word match. One
  component, so every naming spot has it. Checked in the browser with writes blocked: "Ed" shows
  Create and Enter assigns nothing, a full existing name shows no Create, Enter still picks the
  start of a name.
- **Face Review and the photo viewer name the same person** (2026-12-21). A person's grid listed
  every unreviewed face at least 35% like them, so a tile could open to a box naming someone else
  (1,222 of 3,044 tiles). The grid now leaves a face saved under another name to that person, and
  the sweep takes a saved name off when no one passes the suggest threshold (a closer match still
  replaces it, as before). The sweep also runs at the end of a scan, not only from Auto Sweep.
  Rehearsed on the live library and rolled back: 4,129 saved names to 2,407 (1,722 removed) in
  41 s, none left that is not the closest match at 50% or more, nothing newly confirmed; searches
  by person, which count saved names, go from 56,498 matches to 54,781. 48 of 48 test files; in the
  app, 399 tiles across the 14 people listed opened to the same name or none.
- **Face Review selects several faces at once** (2026-12-21). Click a face, press and drag across a
  run, Shift-click to extend, Ctrl+A, Esc; a bar at the bottom then confirms them, gives them to
  someone else, skips, ignores or deletes. A confirm sends one face per photo and leaves the other
  alone (Confirm all used to mark it ignored). The same drag leaves faces out of an Unknown faces
  group, where Ctrl+A now takes them all (it acted as A and confirmed the group). Checked at
  1400x900 with saving blocked: drags, Shift-click, Ctrl+A over 371 faces, one face sent for two
  on one photo, the database unchanged. Not on the Confirmed or Recently auto-confirmed lists.
- **Face Review's numbers match** (2026-12-22). The number beside a name counts the faces saved
  as suggested; the grid showed every look-alike at 35% or more (383 against 233 for one person,
  a capped 500 against 1,825 for another). The grid now lists the suggested faces first under a
  heading with that number, then the other look-alikes. The number refreshes after a ✓, Ignore or
  Delete too (only a bulk confirm did), and an emptied grid fetches the next ones. Checked against
  the live library: the first block matches the number for all 13 people listed.
- **Accepting a face sticks, and the grid learns from it** (2026-12-22). A matching sweep (32-123 s)
  lists its faces at the start and wrote over whatever was accepted or ignored since: 190 hand
  confirms sat as "suggested" again. Every such write now touches only faces still unreviewed. After
  a ✓, a bulk confirm or closing the viewer, each tile's % is asked for again once the person is
  relearned (5 s for 15,971 confirmed faces, grid 0.6 s); confirms made meanwhile share one more run,
  and tiles stay where they are (new ones join at the end; skipped ones stay away). With 2 or 3
  confirmed faces a person was matched on one of them (5 people): the averaging stopped before it
  averaged. The Confirmed tab reloads each time it is opened and the menu count follows a save.
  `test_face_sweep.py`; 48 of 48 test files; at 1400x900 with saves stubbed, one ✓ updated 490 of
  490 tiles and a bulk confirm 487, none moved.
- **"Ignored" is suggested like a person** (2026-12-22). Face Review lists it above the names: unnamed
  faces at 50% or more like an ignored face, and nearer to it than to any confirmed face. ✓ or
  "Ignore all" ignores them (any number per photo), "Someone else" names them, and ignoring a face
  finds its look-alikes. When a face is ignored without asking: see the next entry. On the
  live library (read-only) 18,861 unnamed faces gave 4,828 suggestions and 46 outright; the sweep's
  ignored step takes 28 s (16 s before). Finding look-alikes after an ignore takes 1.2 s for one
  face, 4.3 s for 500 (128 s in SQL, so the comparing is done in numpy). Skip lasts one visit: nothing
  records "not this one". Also: Esc on the viewer in Face Review closed it without refreshing the
  grid. `test_face_sweep.py`; 48 of 48 test files; page checked at 1400x900 with saves stubbed.
- **Clear faces were going to Ignored** (2026-12-23). A face 70% like any ignored face was ignored,
  at scan time and by the sweep, without asking whether it was more clearly someone named, and each
  ignored copy then caught the next. Six sharp faces from one day, 80-91% like their person, traced
  through 9-11 copies to one ignored photo. In the library 339 ignored faces are 70%+ like a named
  person: 182 copied from an older ignored one, 116 a second copy in a photo where that person is
  confirmed, 41 others. Separately, the sweep compared only with each person's three averages (since
  late July, when it began building them), which misses people photographed over many years.
  Now: a face 70%+ like a confirmed one is never ignored or offered as Ignored, and is ignored without
  asking only if under 50% like anyone. The sweep also compares with the closest confirmed faces
  (offered at 60%, auto-named at 75%, and only from faces a person or the import named); if the two
  ways name different people, you decide. The grid shows at least the % a face was suggested at.
  Measured on 3,000 hand-named faces with same-day shots hidden: no name offered 15.6% → 12.3%,
  auto-named right 24.5% → 27.5%, auto-named wrong none before or after; with the person hidden
  altogether, a name offered 2.4% → 3.5%, none auto-named. A sweep pass takes about 20 s longer.
  Detection is sound: stored embeddings equal a fresh run, and nothing on that day was missed or
  filtered. 279 wrongly ignored faces were put back to unconfirmed the same day (ignored 7,832 →
  7,553; undo list in `backend/data/`); a read-only run of the next sweep auto-names 397 faces.
  `test_face_sweep.py`; 48 of 48 test files.
- **Whole photo in Face Review** (2026-12-23). A "Whole photo" button swaps every face tile for its
  photo with a box on the face, and is remembered. Tiles are then 1.5× the thumbnail size: three
  across at 1400x900, two at 900x600. The backend draws the box on the cached 960 px preview
  (`/media/face/{id}/context`), 80-300 ms a tile. `test_face_context.py` (upright and sideways
  photos); page checked with saves blocked.
- **Rename a person in the Library** (2026-12-23). People rows show a pencil on hover, like Tags
  (the existing `PATCH /api/people/{id}`: one person per name, the tag path follows, photos are
  flagged for the next DB → Files). Both rename boxes now take the cursor on opening: `autofocus` is
  ignored while the pencil has focus, so keys typed reached the Library's shortcuts, which rate or
  label selected photos. Birth dates (`PERSON_MIN_DATES`) are matched by name, so renaming one of
  those people means renaming them there too. Both boxes checked with saves blocked; the rename
  itself run on the live database and rolled back.
- **Duplicates missed copies that weren't the same file** (2026-12-23). The page compared SHA-256
  only: none of To sort's 127 photos had an identical twin, yet 73 were already in the library.
  Three new tabs compare by picture: inside the staging folders (`AA_RAW`, `AB_TO_SORT`,
  `AC_SORTED`), staging against the library, and inside the library. "Check staging" scans those
  folders first, so a fresh dump is indexed. The CLIP index proposes each photo's 10 closest and
  the thumbnails decide (shared points, one picture moved and scaled onto the other; too plain to
  line up means compared whole). Measured: every copy was among CLIP's 5 closest.
  Each group keeps the best (pixels, folder, named faces, your tags) and the ticked copies go to
  the Recycle Bin in one step, their ratings and tags moving to what stays; one of every group
  always stays. Pre-ticked: identical files, the same picture, and (staging only) a smaller
  re-save. Never offered: a shot's RAW, TIFF and JPEG, and anything tagged as on Flickr.
  Staging: 276 groups, 400 copies (260 are other frames of a shot, unticked). Against the
  library: 189 groups, 215 copies, 107 pre-ticked (662 MB). Both take 45 s.
  The library's own repeats are stricter. The first run flagged 12,718, almost all burst frames,
  numbered camera files and numbered film scans; a copy there now has to sit exactly on the kept
  one (within a pixel, no turn, same scale, under 1% of pixels changed: true of 98% of copies and
  5% of other frames), and numbered neighbours and stacks are skipped. Now 122 groups, 125 copies
  from 110,980 pictures in 11 min; the sampled ones are the same shot filed twice. Results are
  kept in `data/duplicates.json`; videos match only as identical files. `test_visual_copies.py`; page
  checked with saves blocked at 1400x900 and 900x600. Auto-clean now moves tags by id (two tags
  of one name no longer break it).
- **Face Review lists everyone, and every confirm teaches** (2026-12-24). The left list showed only
  people with a saved suggestion: 7 of 85. It now shows all of them, and the number is every
  unreviewed face that could be them: the suggestions, and any face 35% or more like their average.
  One function answers both the list and the grid (`possible_faces`, 0.5 s for 19,100 faces), so
  they agree. Held out by day, 97% of people's own faces reach 35%, and about 1 stranger in 500;
  30% finds 1-2% more and lets in up to twice the strangers.
  Faces confirmed after scoring under 55% were never compared with one to one (`MIN_REF_SCORE`,
  now gone): 8,775 of 55,129, nearly all of them named by hand or by the import. As examples they
  are as good as the rest (right person 99.8-100% of the time at 60% and up), and 380 unreviewed
  faces match one of them and nothing else. A confirm, one or many, now suggests its look-alikes
  at once instead of at the next sweep; only one-by-one confirms may confirm others.
  `test_face_sweep.py`, `test_face_clash.py`.
- **Who is it: faces are matched by everything known about them** (2026-12-25, migration 0042,
  `face_match.py`). A name used to depend on the few nearest faces and the person's average. Now each
  face is weighed against each person by likeness (their other days, and the same day apart: same light
  and clothes flatter), how near in time and how often in that folder they were photographed, how big,
  sharp and clear the face is, and how like an ignored face it is. What each is worth is learned from
  the 55,136 confirmed and the ignored faces, a second time with the face's own person hidden, so the
  answer can be "no one you know".
  - *Measured* on 16,000 named faces from days it had not seen: at 95% sure it names 98.6% of them, 3
    wrongly (the old rule named 69%), and gives 1 stranger in 2,000 a name. Dry run on the 19,108
    waiting faces: 2,425 named by itself, 5,468 suggested. Only 5 confirmed faces look like someone else.
  - *Every answer teaches.* A confirm counts within seconds. "Not them" is new: never offered again, and
    the faces like it count as someone else's too: with 20 people hidden, 16 such clicks took
    the strangers' other suggestions from 169 to 80, and 2 of 3,956 right ones.
  - *The sensitivity slider* is now how sure the app must be to name a face by itself: 99.9% to 95%. It
    also has to be like a face *you* named, so its own guesses never carry a name further.
  - *Unknown people* come in groups, whoever was photographed on the most days first: 71% of one
    person's faces come together (6% before), 1 group in 142 holds two people. 633 groups wait.
  - *Never ignored without asking*: faces like ignored ones (4,333) are only suggested as Ignored.
  - *In memory* (250 MB), not in SQL: 17 s for the first answer after a start, then 2-3 s in the
    background after a confirm (all 19,108 faces again), 0.4 s if nothing changed. The three HNSW
    indexes on faces and `person_centroids` are gone (377 MB, and every confirm had to update them).
  - *A bug found on the way*: names that were only suggested were written into files with the next
    tag edit, as if confirmed. Fixed (`face_name`). 466 photos still carry such a name in the file.
  - *Tried, not worth it*: a larger detector setting found 16 more faces on 170 family photos, none
    of anyone named.
- **Face Review and Wildlife Review are one tool** (2026-12-25, `ReviewTool.svelte`,
  `review.svelte.ts`). On the left what to go through: Everyone, Unknown faces, Recently
  auto-confirmed, each person, or each *folder*. On the right one grid under headings: click, Shift or
  drag to select, confirm the selection, a heading, or all above the *Sure ≥* slider. Everything but
  deleting a face can be undone (Ctrl+Z), tiles leave at once, and the matching runs behind.
- **Wildlife Review** (2026-12-25, `species_match.py`, `wildlife.py`). Photos without a species, under
  the one they look like, beside approved examples; and approved ones that look like another.
  - *How*: all species at once, by linear discriminant analysis on the BioCLIP 2 vectors, then the
    likeliest eight weighed by the closest approved photo, the closest one that is *not* it, how many
    there are, and what the rest of the shoot looks like. Each clue's worth is learned from shoots left
    out, photos of no species, and one shoot in nine as if its species had no tag yet.
  - *Measured* on 39,473 photos of shoots it had not seen: 89% right, against 64% for the 40 nearest
    photos Cull went by; 99% right for the 53% it is at least 95% sure of. Of 3,190 photos of no
    species, 13 got one at 90%. Of 15,322 photos of species without a tag, 18% got a wrong one at 80%
    or more (27% before that last kind of learning).
  - *What it changes*: 40,125 suggestions, most of them noise, became 3,984 shots with a likely
    species, and 61 approved photos to look at again. Of slips planted on purpose it finds about
    three in ten, and then names the right species nine times in ten or better.
  - *Corrections move files only when asked*: "Move … to their species' folder" lists them first and
    stays in the same tree. *Portfolio Keywords* no longer puts the folder's old species back.
  - *Fast*: 25 s to learn and guess everything, about 8 s after an approval. **Learn all tags** went
    from 25 minutes to a few, since the species are no longer learned one by one.
  - Cull's Species panel and File shoots show the same guesses. *Tried, no gain*: place, season, GBIF's
    records, how well a species' name fits the picture, distance to every photo.
- **Numbered scans are not versions of one shot** (2026-12-25). "June 1995 (1).tif" and "(2).tif"
  counted as copies of one picture, so 742 "shots" were really several (one of them 154): a species
  given to one would have gone to all, and filing one would have moved them. A number in brackets is
  now a different picture, unless it follows "copy" or "edit". No harm had been done: every tag
  given that way agrees with its folder. 125,371 files are 120,641 shots; 4,714 have two or three versions.
- **Tag Review counts the same everywhere** (2026-12-25): its header, its list and Home each counted
  suggestions their own way (19,248 and 5,300). One definition now, without the species, which
  Wildlife Review counts.
- **Ready to share** (2026-12-09). Every version of every file and every commit message was
  scanned for personal details and secrets: a personal test video and old local database
  passwords were found in early commits and removed from the whole history, along with paths
  that named the machine's user. Remove Non-Keep RAW now defaults to the library's own
  `RAW_INTAKE_FOLDER` (it was one machine's `D:\` path), like Sort by Date. The README says
  who fernKam is for, what it sends outside (optional model downloads, GBIF names, a county
  map), how to get the code, a first session, and the optional library layout; its stale
  "Recent changes" and "promote to portfolio" are gone.
- **Tag write-back fixed** (2026-11-30). The audit pass's keyword-path change (below) shadowed
  `build_photo_payload`'s `tag_names` parameter with a list, so any photo with a tag raised
  `AttributeError` and neither DB → Files nor the automatic write could write it: the newest write
  in the database was 2026-11-04, and 50 tagged photos were pending. Found from one photo whose tag
  never reached its file; reproduced in the running app (queued, dropped within 14 s, still
  pending; a manual write said "1 could not be written" with no reason). The parameter is now
  `path_names`, a test builds a tagged photo's payload end to end (the old test covered only
  `hierarchical_names`), and a failed batch names its error in the task report. After the rebuild
  the same photo wrote in 1 s. Automatic writes still wait while a scan runs (file jobs own the
  disk), so an edit made during the start-up scan stays pending until it ends. Also: the Models
  panel follows an index run to its result instead of showing "Indexing…" after it finished. Not
  found: why this session's warnings never reached the Logs table (the sink's insert counter
  stayed 0).
- **Audit pass** (2026-11-10, measured on the 122k-photo library; migration 0039, `background.py`,
  `sql_util.py`):
  - *Bugs.* The Reference tag crashed the photo list (41,654 descendant ids sent as query
    parameters; asyncpg allows 32,767): the tag filter is now a subquery, and 30 other
    list-expanding `IN` clauses (bulk face review, batch edit, dedup, scan) send one array
    (`in_ids`). Trashing a photo left its stack's count and cover stale (6 wrong, 4 empty stacks,
    repaired): `refresh_stacks` runs on both trash paths. 33 background jobs (scan, write-back,
    learning...) were started without keeping a reference, which Python may drop mid-run: `spawn()`
    keeps them and logs a crash. Logs split a traceback into a row per line, and stored what the
    Python handler already had a second time: stderr lines are grouped into one record and the
    duplicate dropped; the list sends a preview and `GET /api/logs/{id}` the whole row (98 KB, not
    5.6 MB).
  - *Indexes.* Tags had none on path or parent (1.1 million full scans; 3 ms -> 0.03 ms), unique
    path now. Partial indexes on live photos make the whole-library sorts by import date,
    filename and rating 8 ms (were 83-141), the live count and album tree 20 ms (were 114), the
    never-synced count 6 ms (was 70). Dropped the never-used unconfirmed-face HNSW index (48 MB) and
    stopped start-up recreating it. +25 MB of indexes.
  - *Endpoints.* The album tree printed every folder to the console on every request and built
    itself quadratically: 570 ms -> ~60 ms, identical output on all 3,792 folders. RAW health ran its
    scan twice: 3.0 s -> 1.1 s. The Models panel (polled every 4 s) asked the vision server for its
    model list each time: cached 10 s, and the vector counts are one query: 970 -> 330 ms.
  - *Viewer.* A TIFF or RAW showed a spinner until the server finished converting it (0.5-2.4 s).
    It shows the cached large preview at once (0.3 s) and swaps in the full image; face boxes wait
    for the full image. Face crops (442 MB) are deferred, so face lists, People and a photo's
    detail stop reading them.
  - *Files.* The keyword path written into a file now uses tag names ("Cope's Gray Treefrog (...)")
    instead of ltree labels ("Cope_s_Gray_Treefrog__..."): for the 41,952 tags whose label is exactly
    their name's sanitized form; every tag reads back to itself. Tags renamed since keep their label.
  - *Safety.* A foreign Host header (DNS rebinding, which lets a web page read the library) is
    refused; same-origin writes were already checked. The Cull search the linter flagged as SQL
    injection is not (a constant is interpolated; the typed text is a bound parameter).
  - *Polish.* Frontend checker warnings 34 -> 1 (unrelated Node types): form captions, rows that
    were click-only now reachable by keyboard (`activate`), and the two deliberate initial-value
    captures marked. `tests/run_all.py` runs all 37 test files without pytest.
  - *Left on purpose.* `faces.embedding` (160 MB) is the source the start-up backfill reads, so it
    stays; the whole-library "File type" sort (240 ms) would need a stored column; the
    `shared_buffers`-style Postgres settings are the server's, not the app's (see the audit notes).
- **Right-click › Move to Recycle Bin…** in the photo grid (2026-11-09): exactly the clicked or
  selected files, after a confirmation naming them, through the same trash as Cull's Del key
  (Windows Recycle Bin, photo marked inactive). Another version of the same shot stays.
- **One person per name** (2026-10-28, migration 0038): 4 people existed twice. A rename changed a
  person's name but not their path (renamed from a first name, the tag kept `People.<first>`), so
  the next file read of `People|<full name>` made a second tag. Now a rename moves the path too
  (`_relabel`) and refuses a name another person has; file reads, face regions and New person
  reuse a person by name, any case; Merge moves the duplicate's photo tags as well as its faces
  (they used to be dropped with the tag); and a unique index on lower(name) for people makes a
  duplicate impossible. The 4 pairs were merged with every photo and face kept.
- **A twins tag may name two faces in one photo**: the exception existed but only for names with
  "- TWINS"; one shared test (`is_twins`, the word "twins") now serves all five checks, so the
  "Twins" tag counts and no other person does.
- **Every scan geocodes** (`geocode_pending`, shared with the map's Geocode button): photos with
  GPS and no place name get country / state / city at the end of each scan, offline. The first run
  filled the 6,718 waiting since mid-August in 4.2 s. The data is reverse_geocoder's bundled
  GeoNames list (144,564 places of 1,000+ people): the town is the nearest one in that list, so a
  city neighbourhood that isn't in it comes out as the nearest listed town.
- **County by boundary** (`us_counties.py`, migration 0037 `photos.county`): inside the US the
  county and state are the Census boundary the GPS falls in (cb_2024 1:500k, 11 MB, downloaded
  once into data/geo, read with the standard library and numpy), so a point near a line no longer
  takes the nearest town's county or state. The file is clipped to the shoreline, so 288 beach
  photos first fell in no county; a point outside every county now takes the one whose boundary is
  within ~3 km, but only if its nearest town is in the US (not one across a border river). Abroad, the field takes the nearest town's district from the same GeoNames list. Backfill: 42,847 photos in 20 s; all but 2 have a county or district. The county joins the state in the research keywords and Darwin
  Core (DCCounty), ahead of one a caption names, and shows in the viewer's new Place row.
- **An open side panel or viewer re-reads a photo an action changed** (`detailVersion` store,
  2026-10-24): a tag removed from the right-click menu or the other panel's tag list still showed
  until the photo was reopened. Checked in the app: Add / Remove Flickr tag from the menu shows and
  clears My Flickr in the side panel at once (one re-read each, no loop).
- **Viewer shows a suggested face's match %** on its box and its chip ("<name> 41%"): the photo
  endpoint built faces with its own copy of the converter, which dropped the score the viewer was
  already built to show; it uses the shared one now. Auto-confirm (strictness 0.95) already takes
  every face at 66–71%+; the most-tagged person's 3,507 remaining suggestions are all under 65%.

### Planned, agreed with the user

- **Portfolio suggestion with BioCLIP** instead of CLIP, for species-level folders. (Cull mode's
  species panel already does this per photo.)
- **Event suggestions for `Ordered by Dates`**, learned from the 24,608 filed event photos
  with the Tag Review ensemble. The season expert would catch birthdays.
- **Ideas strip in the cull** (suggested crops from qwen3-vl, a few looks), as previews only
  and only for the best frame of each burst. Extra JPG files would clutter the shoot, and a
  `-crop.jpg` would count as a keeper for Remove non-keep RAW.

---

## A window, not a web page: the layout revamp · DONE (first stage)

Review deck: `Documents\fernKam layout ideas\fernKam-layout-ideas.pdf` (16 pages). Everything the
user approved is in; what they declined is not (viewer panel order, queue layout, colour roles,
captions off, justified rows). Backup before starting: git tag `pre-layout-revamp` and
`Documents\fernKam backup 2026-12-17\` (old exe + old `frontend/build`).

| Page | Change | Result | Status |
|---|---|---|---|
| 4 | One row of chrome | Back/Forward, **Find anything**, running-task pill, outside-changes pill in one 36 px row; the status bar is gone (the photo count moved into the library toolbar) | DONE |
| 5 | Shorter rail with badges | 176 px rail with names and counts (File shoots 4, Tag review 110, Face review 22.9k, Changed outside), folds to 56 px; folds by itself under 1100 px | DONE |
| 6 | Find anything (Ctrl+K) | tags, albums, people, smart albums, pages, recent, plus photos by words and by look (BioCLIP/SigLIP thumbnails after 600 ms) | DONE |
| 7 | Home says what is waiting | new `GET /api/summary`: **0.46 s** warm (1.53 s on the first, cold call), polled at most every 10 s and every 60 s; Home shows the queues, the library card, the newest waiting shoots with a cover | DONE |
| 8 | Calmer toolbar | one wrapping bar (breadcrumb, count, Grid/Map, sort, Filter menu, size slider, panel, Cull); the six sidebar tabs are an icon row. Captions and row shape unchanged on purpose | DONE |
| 10 | Cull with the guess in front | fernKam's guess with one key (Enter), also-looks-like, Recent, search, groups folded away; `?` shows the keys; the filmstrip marks bursts (sharpest in amber), stars, rejects and To do | DONE |
| — | Latin names in italics | `Latin.svelte` everywhere a species name is shown; `(aka Other)` is not mistaken for Latin | DONE |
| — | Danger zone, one name for the scan, caption contrast | Reset database moved from Home to Maintenance > Danger zone; "Scan library" everywhere; caption dates and sizes zinc-500/600 → zinc-400 | DONE |
| 14 | Window memory, Alt+←/→, fold below 1100 px | the launcher saves size, position and maximised to `backend/data/window.json` and drops a position that is no longer on a screen; back/forward keys; sidebar and rail fold at 1100 px | DONE (exe check pending, see below) |

Checked in a browser at 1400×900 and 900×600 against the live catalogue (125,644 photos; 110 tags
to verify, 42,780 suggestions, 22,917 faces, 4 shoots with 121 shots), `svelte-check` 0 errors, and
`window.json` written by the rebuilt exe on a clean close (`x -2854, y 368, w 1856, h 1165`, the
position the user had left the window at).

Not done, on purpose:

- **Frameless title bar.** pywebview on Windows only drops the border (`FormBorderStyle.None`): no
  edge resizing, no snapping, no native buttons. Faking those over the JS bridge would cost
  resizing and Win+arrows in the exe every day to save about 30 px, so the native title bar stays.
- **Mouse side buttons for back/forward.** WebView2 may already handle them; adding a handler
  risks going back twice. Not tried.

Not checked in the exe window (computer-use access to it was declined): Alt+←/→ there (it goes
back exactly one page in the browser), reopening at the saved size.

---

## Where this ended up

Every phase in this roadmap is implemented.

| | before | after |
|---|---|---|
| no-op rescan | 7,632 s | **11.8 s** |
| database size | 34 GB | **1,775 MB** |
| catalogue query during a thumbnail burst | 19.19 ms | **2.55 ms** |
| photo embeddings | 0 | **116,106** |
| semantic / text search | none | working |
| tag suggestions from your own taxonomy | none | working |
| face clusters | 1,267 (largest 1,041, junk) | **452 (largest 112, cohesion 0.629)** |
| destructive workflows with a preview | 0 of 4 | **4 of 4** |
| `alert()`/`confirm()` | 39 | **0** |
| right-click menus | 0 | grid |
| grid rating shortcuts | none | `1`-`5`, `X`, `Ctrl+A` |

What was deliberately not built is unchanged and listed under **Not building**:
undo/`audit_log`, a develop module, drag-and-drop folder organisation, a plugin
system, auth, mobile, cloud sync, light table.

---

## Not building

Each of these is a real digiKam feature. Each is wrong here.

| | Why not |
|---|---|
| Undo / `audit_log` | 0 rows, never requested. digiKam spends 27 files on it. The table was dropped in 0.3. |
| A develop/edit module | Lightroom exists and is better. Never compete with it. |
| Drag & drop folder organisation | Category error on a tag-based library, and Phase 2 moves away from folders. |
| Plugin system | digiKam has ~100 DPlugins. fernKam has one user. |
| Auth / multi-user / sharing | One machine, one person. |
| Mobile app, cloud sync | Same. |
| Light table, batch queue manager | Lightroom. |

---

## Why continue fernKam rather than restart or extend digiKam

The expensive parts were already built: ingest of 116k files, a face pipeline
with adaptive thresholds, duplicate detection, RAW stacking, hierarchical
`ltree` tags. Everything in this roadmap compounded on that rather than
replacing it — and the two largest wins (a 647x faster rescan, a 19 GB smaller
database) came from deleting code, not adding it.

digiKam still cannot follow: zero ANN code in its entire source, and CUDA in
exactly one path. fernKam now runs CLIP over 116k photos and pgvector HNSW over
both faces and images, on hardware digiKam leaves idle.
