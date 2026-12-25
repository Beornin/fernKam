# fernKam backend

FastAPI app served by Granian, with async SQLAlchemy 2 (asyncpg) on PostgreSQL 17 + pgvector.
It also serves the built frontend (`../frontend/build`) on the same port. Setup and running
are covered in the [top-level README](../README.md); this file covers the code.

## Commands

```sh
uv sync                                  # dependencies (+ dev group: reload support)
uv run fernkam setup-db [--docker]       # database user/db/extensions, write .env, migrate
uv run fernkam preflight                 # environment checks; exit code 1 on a hard failure
uv run fernkam serve [--reload] [--host 0.0.0.0] [--port 8000]
uv run fernkam download-model siglip2 [--text]            # same as Tag Review → Models → Install
uv run --with open-clip-torch fernkam export-model bioclip2  # build BioCLIP 2's ONNX once

uv run alembic upgrade head              # the server also does this on every start
uv run alembic revision -m "..."         # new migration in alembic/versions/

for t in tests/test_*.py; do uv run python "$t"; done
```

## Layout

```
src/fernkam/
├── config.py            Settings (pydantic-settings). Loads backend/.env into the process
│                        environment too, so FERNKAM_* knobs read via os.getenv work from .env.
├── cli.py               Typer CLI (setup-db, preflight, serve, export-model, download-model)
├── api/
│   ├── app.py           FastAPI app: startup sequence, cross-site write guard, routers, SPA fallback
│   ├── deps.py          `DB` dependency (one AsyncSession per request)
│   ├── schemas.py       Pydantic response models
│   └── routers/         photos, albums, tags, people, faces/, media, sync/ (scan, metadata,
│                        maintenance, tasks), dedup, stacks, workflows, semantic, geocode,
│                        outside_changes, tag_review, wildlife, cull, backup, logs, debug
├── services/
│   ├── photo_query.py   The one photo filter/search/sort/keyset-cursor builder (grid, search,
│   │                    debug EXPLAIN)
│   └── stacks.py        RAW+derivative stack detection
├── importers/
│   └── filesystem.py    Library scanner: walk → import new / refresh changed / remove gone
├── workflows/           File-system workflows (sort videos, move stray RAWs, remove unkept
│                        RAWs, sync stack tags) — plain functions run in a worker thread
├── db/
│   ├── models/          ORM models (photos.py holds almost everything; tasks.py)
│   ├── session.py       Engine + session factories (async pool: 20 + 30 overflow)
│   ├── index_setup.py   Idempotent startup indexes + per-database planner settings
│   └── *_setup.py       Idempotent startup DDL for tables created outside Alembic
├── task_manager.py      Background task registry (the `tasks` table + in-memory cache)
├── face_processor.py    InsightFace: where the faces are, and a 512-number print of each
├── face_match.py        who each unreviewed face is, and how sure that is (Face Review)
├── species_match.py     which species each photo shows, and how sure that is (Wildlife Review)
├── clip_embed.py        CLIP ViT-B/32 image/text towers via onnxruntime (downloaded on first use)
├── tag_learning.py      per-tag ensembles learned from approved/rejected tags (Tag Review)
├── embed_models.py      extra image models (SigLIP 2, BioCLIP 2): registry, download, ONNX runtime
├── embed_index.py       where each model's vectors live; indexing tasks; per-model HNSW
├── model_export.py      open_clip weights -> ONNX, verified against PyTorch (run via uv --with)
├── vision_check.py      local vision model (Ollama / OpenAI-compatible) double-checks tags
├── photo_context.py     place and season features (context experts for tag learning)
├── species_range.py     GBIF species link, per-cell monthly counts, range prior and badges
├── metadata_sync.py     exiftool read (persistent -stay_open process) and XMP write-back
├── sync_merge.py        three-way merge of editable metadata between catalogue and file
├── library_watch.py     watches LIBRARY_ROOT while running and triggers scans
├── thumbnails.py        WebP thumbnails in the disk cache, RAW previews (rawpy), video frames (ffmpeg)
├── media_types.py       Extension → image/video/RAW classification
├── logs_sink.py         Batched, de-duplicated WARNING+ logs into app_logs (the Logs page)
└── stderr_capture.py    Captures native stderr (OpenCV/ffmpeg noise) into the same sink
```

## Things worth knowing before changing code

**Startup** (`api/app.py` lifespan): Alembic `upgrade head`, connectivity check, pgvector
columns, `app_logs`/`tasks`/`face_clusters` tables, index
maintenance, then any tasks left "running" by a previous process are marked cancelled. Then a
background library scan refreshes from disk (`SCAN_ON_STARTUP`), the library watcher starts
(`WATCH_LIBRARY`), and InsightFace warms up. Every step is idempotent and logs instead of
crashing.

**Staying in sync with the files.** `photos.synced_meta` holds rating, label, title, caption and
tag keys as the file had them at the last read or write. Every path that reads a file
(`importers.filesystem.update_photo_metadata`: scans, Files → DB, the pre-write check) runs
`sync_merge.apply`: changes only in the file are taken, fernKam-only changes are kept, and on
conflict the file wins with the replaced value recorded in `outside_changes` for restore. Tags
are compared by ltree key (`sync_merge.tag_key`), so names written from the database read back
equal. Rows without an ancestor never have tags touched. A file that lost all its metadata is
treated as damaged. Every path that writes a file calls `metadata_sync.mark_files_synced`: it
records mtime, size and sha256, and reads the file back for the new ancestor. Before writing,
`importers.filesystem.reconcile_outdated` re-reads and merges files changed since the last read.

**The watcher** (`library_watch.py`) runs watchfiles' synchronous `watch()` in its own daemon
thread. Its async `awatch()` uses AnyIO's thread pool, whose non-daemon workers kept the
Granian worker from exiting. Events only say *where*. They pile up until the interval passes
(`app_settings.watch_interval_min`, default 10, set on the Settings page; 0 = off). Then it
calls `start_library_scan()` on the smallest folder covering them, so every scan rule applies.

**Tag verification.** `photo_tags.verified_at` is NULL for a tag nobody has checked. Anything
that links a tag on its own (file reads in `sync_merge`, the scanner,
duplicate merges) leaves it NULL. A tag the user adds or accepts sets it (tag picker,
`/semantic/apply-tags`, promote with tags, `/tag-review/.../decide`), and a stack's tag sync
carries approval across members. Rejections live in `tag_rejections`, and the tag is removed.
`tag_learning` trains only on approved links (a tag's own and its descendants') and
rejections (its own and its ancestors'). Weak negatives are a random sample of other photos,
and unverified links are never used. Each image model is an expert: a logistic regression per tag
on that model's vectors, calibrated on its cross-validation output. A non-negative stacker
per combination of experts learns how much to trust each one for that tag. A photo only
some models have indexed is scored by the stacker for exactly those models, so a missing
vector never silently lowers its score. Library-wide scores add the tag's prevalence, so a
suggestion means "more likely than not". Vectors are unit length, so each model's HNSW
cosine index ranks candidates for its expert directly; candidates from every model are
pooled and scored by the whole ensemble. Training runs twice: weak negatives that the
first pass's held-out score calls positive are left out of the second (reliable negatives
only) and scored by a model that never saw them. That call is made on appearance alone
(`CONTEXT_EXPERTS` are masked out): when place, season and range helped decide, every
ordinary photo at the heron's marsh in season dropped out of the negatives and got
suggested.

**Faces and species are matched in memory, not in SQL.** `face_match` and `species_match` hold the
vectors in numpy arrays (about 250 and 190 MB for 82,000 faces and 125,000 photos) and compare every
open one with everything known at once, which took one query per face or photo before. Both
catch up with the database when asked, so an endpoint never has to tell them what it changed: it
saves, then calls `relearn_soon()` (faces) or `species_match.refresh_soon()`. Both gather evidence for
the likeliest few people or species, then a small gradient-boosted model, trained on what the user
approved with the photo's own day or shoot left out, turns it into a probability. Each also learns
from known faces or photos whose own person or species is hidden, or it would never answer "none of
these". Faces answer from memory (`face_scores`); species guesses are saved as rows of
`tag_suggestions` (source `model`, or `doubt` for an approved photo that looks like another species), so
Cull, File shoots and Tag Review just read them. `not_person_ids` and `tag_rejections` hold what
you said something is *not*. Confirming is the only thing that writes a name: `face_name()` never
puts a suggestion in a file.

**Context experts** (`photo_context`, `species_range`) are `ContextSpace`s: features computed
from `latitude`, `longitude` and `taken_at` (and, for range, `gbif_cell_counts`) instead of
fetched vectors. Place is Gaussian bumps at 30 and 300 km around k-means centres of the
library's GPS positions; season is two yearly harmonics and one daily. They join
`fit_ensemble` like image models, but `train_tag` never uses them to search, and a photo
needs at least one image vector to be scored. GBIF range counts are fetched per 1° cell
(3°×3° query box, `facet=month`) for the species and for its class, cached with a month-0
row that marks a cell as fetched even at zero. The features are the species' smoothed share
of its class's records there (this month and all year), its record count, and "never
recorded here". Picture search's kNN suggestions follow the
same rule: approved neighbours only, never a rejected pair.

**Image models and vectors.** CLIP's vectors stay in `photos.embedding_v`. Every other model's
live in `photo_embeddings (photo_id, model, v)`, where `v` has no fixed dimension. Each model
gets a partial expression index, `hnsw ((v::vector(dim))) WHERE model = 'key'`, built after
its first indexing run (then `ANALYZE`, or the planner sorts every row instead). Model keys
come from `embed_models.MODELS` and are written into SQL as literals: a partial index is
only used when the query's `WHERE` matches its predicate literally. `embed_models` reads
each model's `preprocessor_config.json` rather than hard-coding sizes and means; exports
record torchvision's crop rounding (`"torchvision": true`). SigLIP 2 comes as ready ONNX from
onnx-community. BioCLIP 2 has only PyTorch weights, so `model_export.py` exports it once in
a uv throwaway environment and refuses the result unless onnxruntime reproduces PyTorch
(cosine ≥ 0.999 for images and text). Pixel changes drop a photo's `photo_embeddings` and
`tag_checks` rows along with its CLIP vector.

**The vision model never labels.** `vision_check` asks a yes/no question per photo and
stores the answer (and P(yes) when the server returns token probabilities) in `tag_checks`.
It is shown and compared with the user's decisions, and nothing in `tag_learning` reads it.

**Schema.** Alembic owns the core tables (`photos`, `tags`, `photo_tags`, `faces`, `cameras`,
`lenses`, `photo_stacks`, `app_settings`). A few support tables and indexes are
also created by the `db/*_setup.py` helpers at startup, for historical reasons. The pgvector
extension must exist before migrations run, and creating it needs a superuser; `setup-db` and
`docker-initdb` handle that. Migrations must work on an empty database: `setup-db` runs the
whole chain from scratch.

**Background tasks.** Long jobs are `asyncio` tasks started from an endpoint, tracked through
`task_manager` (`create_task` / `update_task`), and visible on the Tasks page. They open their
own sessions (the request's session closes when the handler returns). Loops should check
`task.status == "cancelled"` between batches. Five task types touch files (`FILE_MUTATING_TASKS`:
the library scan, three workflows and removing duplicates), and `create_task` refuses to start one while another is
still working. Cancelling one only takes effect once its work actually stops. Endpoints that move
files without a task (promote to portfolio) call `task_manager.ensure_no_file_task()`.

**Deleting rows is expensive to get wrong.** A photo row cascades to its tags, faces and rating.
The scanner only removes rows for files it could positively see were gone. It keeps rows under
folders it could not read, deletes nothing if the walk found no media at all (unplugged drive),
and matches on id *and* path so a row moved mid-scan survives. Before deleting, vanished rows
are matched to newly found files by sha256 (`_match_moves`): a moved or renamed file keeps its
row. So sha256 must stay current; it is refreshed whenever a changed file is re-read or
written. Scans only walk inside `LIBRARY_ROOT` (`resolve_scan_root`). Photo trash and dedup
auto-clean are soft deletes (`status = 0`).

**Destructive endpoints default to preview.** Every workflow request model has
`dry_run: bool = True` and `extra="forbid"`, so a typo'd field is a 422, not a silent real run.

**Thumbnails** live on disk at `data/thumbnails/{id % 1000:03d}/{id}_{size}.webp` (sizes
`sm`/`md`/`lg`/`xl`/`xxl`), written atomically, generated on demand if missing, served with an
ETag and `no-cache` so browsers revalidate. When a file changes, `thumbnails.refresh_thumbnail`
rebuilds the `md` size and reports whether the picture visibly changed, which decides whether
faces and the CLIP embedding are reset. Face crops (200 px) are stored in `faces.crop_data`.

**XMP write-back** (`metadata_sync.write_metadata_batch`) runs one exiftool process per batch
and returns (written, {failed: reason}), using `-efile`. Only written files get
`mark_files_synced()`; failed ones stay "needs sync". Payloads never contain `None`, which
exiftool writes as the text "null". To clear a field, send `""` or `[]`, and only when
`synced_meta` says the file has a value.

**Sorting and pagination.** Every sort in `photo_query.SORT_OPTIONS` ends in an `id`
tiebreaker matching the keyset cursor's direction. Without it, pages skip or repeat photos
that tie on the sort key.

**Security model.** No authentication, because it's a single-user desktop app. `serve` binds
to `127.0.0.1`. A middleware in `app.py` rejects state-changing requests whose `Origin` is not
loopback, not the address the server was reached on, and not in `CORS_ORIGINS`. That blocks
drive-by requests from other websites and DNS rebinding.

**Event loops.** Workflows run in worker threads. If one needs the database, it must create
its own engine (see `workflows/sync_stack_tags.py`). The shared async engine's pooled
connections belong to the server's event loop.

## Tests

Standalone scripts; each prints `ok - ...` or raises:

| | needs DB |
|---|---|
| `test_scan_skip.py`: unchanged files are skipped by mtime | no |
| `test_scan_removals.py`: which rows a scan may delete | no |
| `test_photo_sort.py`: sort tiebreakers match the cursor | no |
| `test_task_conflict.py`: file-mutating task guard, incl. double-click and cancel | no |
| `test_cull.py`: Cull mode filing: a shot's versions, RAW/ and dng/, group folders | no |
| `test_sync_merge.py`: three-way metadata merge rules | no |
| `test_move_match.py`: moved/renamed files matched by content hash | no |
| `test_scan_root.py`: scans stay inside `LIBRARY_ROOT` | no |
| `test_face_sweep.py`: who a face is: suggested, named or left alone, "not them", groups, undo | yes (temp tables) |
| `test_species_match.py`: which species a photo shows, doubts, corrections and moving them | yes (temp tables) |
| `test_tag_learning.py`: tag classifier: calibration, rejections, held-out weak scores | no |
| `test_tag_ensemble.py`: per-tag model weights, missing vectors, reliable-negative pass | no |
| `test_embed_models.py`: ONNX runtime: preprocessing from config, output pick, fp16, text | no |
| `test_vision_check.py`: vision client against a fake Ollama / OpenAI server | no |
| `test_species_priors.py`: place/season/range experts, range verdicts, GBIF client (fake server) | no |
| `test_no_duplicate_photos.py`: live catalogue has no duplicate paths | yes (`.env`) |
