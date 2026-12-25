# fernKam Workflows

What each action in fernKam does to the **database** and to **your files**, in plain terms.
Keep this updated as features change.

The short version:

- **The catalogue is PostgreSQL. Your photos are never modified unless you ask.** Tagging,
  rating, labelling, captioning and naming faces change the database only. They flag the photo
  as "needs sync".
- **Writing to files is explicit.** Metadata is written into the files (embedded XMP; never
  sidecars) only by **Maintenance → DB → Files**, right-click → *Write metadata to file*, or a
  stack's *Sync tags*. Files are moved or deleted only by
  the Workflows page, Duplicates auto-clean, Cull mode's *File into species folders* and Trash. All of these
  preview first or ask for confirmation.
- **Deleting means the Recycle Bin.** Trash and duplicate auto-clean use the system trash, and
  the catalogue row is kept but hidden (`status = 0`).
- **Only what you have checked teaches fernKam.** Tags from files and imports start unverified.
  What you approve and reject on **Tag Review**, **Wildlife Review** and **Face Review** is what it
  learns from.
- **Edits made outside fernKam are honoured.** fernKam refreshes from disk at every start and
  watches the library while running. Other programs' changes are merged in, you're told about
  them on **Changed outside fernKam**, and files moved or renamed elsewhere keep their tags.
- **Only one job that moves or removes files runs at a time.** A second library scan or file
  workflow is refused (HTTP 409) until the first has actually stopped. Searching, face work and
  indexing keep running alongside.

Long jobs run in the background. The status bar and the **Tasks** page show progress, and most
jobs can be cancelled between batches.

---

## Quick Scan / Import Photos

**User action:** Home → **Quick Scan** (whole library), or **Import Photos** with a folder path.
Also Maintenance → **Rescan Library**, and right-click a folder in the Albums tree → **Refresh this
album** (that folder and the folders inside it). The same menu has *Reread metadata from files*,
*Write metadata to files* (that folder's photos with changes not yet written) and *Show in File Explorer*. It also runs by itself: in the background at every start
(`SCAN_ON_STARTUP`), and when the library watcher has seen changes while fernKam is running
(`WATCH_LIBRARY`). Changes are collected as they happen and scanned at most once per interval,
**Settings → Scan for outside changes every N minutes** (default 10, 0 = off), counted from the
first unscanned change. The scan covers only the smallest folder holding the changes.
An imported folder must be inside `LIBRARY_ROOT`, because photos are catalogued by their path
relative to it; one outside it is refused.

**What happens:**
1. Walks the folder tree and compares each media file with the catalogue by path and
   modification time:
   - **New file**: reads its metadata with exiftool (date, camera, lens, GPS, rating, label,
     title, caption, dimensions). It restores tags from XMP `HierarchicalSubject` and named face
     regions from XMP (e.g. written by digiKam or by fernKam earlier), computes a SHA-256, and
     writes four thumbnail sizes to the disk cache. Videos get a poster frame and a duration
     via ffmpeg.
   - **Changed file** (mtime differs from the one recorded at last sync by more than 2 s):
     re-reads its metadata and merges it (see *Edits made outside fernKam*), and refreshes its
     SHA-256. Its thumbnail is rebuilt and compared with the cached one: if the picture itself
     changed, faces nobody reviewed are dropped and re-detected, confirmed faces get new crops,
     and the photo is re-embedded for semantic search (at the end of the scan, if the CLIP model
     is downloaded).
   - **Moved or renamed file**: a file that disappeared from one path and appeared at another
     with identical content (SHA-256) keeps its catalogue row. Tags, faces, rating, thumbnails
     and embedding stay; only the path changes.
   - **Unchanged file**: skipped without opening it. A no-op rescan of ~116k files takes
     seconds.
   - **File no longer on disk** (and not found elsewhere): its catalogue row is deleted,
     together with its tags, faces and rating. Safeguards: rows under folders that could not be read are kept, nothing is
     deleted if the walk found no media at all (drive unplugged, empty `LIBRARY_ROOT`), and a
     row whose path changed during the scan is not deleted.
2. Face detection runs on each new (or re-edited) image as soon as its batch is saved, then one
   auto-confirm sweep runs at the end (see *Face detection*). New photos are added to semantic
   search if the CLIP model is downloaded.
3. The task reports imported / refreshed / moved / removed / unchanged counts, and a warning if
   removals were skipped.

**Cancel:** stops after the current batch. Photos imported so far are kept, and nothing is
removed.

| Database | Files | Disk reads |
|---|---|---|
| Adds, refreshes, moves and removes photo rows; merges tags from XMP | none (thumbnails go to `backend/data/thumbnails`) | new and changed files only |

---

## Edit tags, rating, colour label, title, caption, date

**User action:** lightbox, right panel, batch edit bar, keyboard shortcuts (`1`–`5`, `0`, `X`),
Cull mode, *Picture search → apply suggested tags*, *Date Inference → apply*.

**What happens:** updates the catalogue and sets `file_sync_dirty` on the photo. Renaming,
moving or deleting a tag, or removing it from all photos, flags every affected photo the same
way. A tag you add yourself (tag picker, accepted suggestion, promote dialog) counts as
approved. Removing one with the tag picker is not a rejection: only Tag Review records those.

| Database | Files | Disk reads |
|---|---|---|
| Photo/tag rows; "needs sync" flag | none (deferred to DB → Files) | none |

---

## Face detection

**User action:** runs automatically during a scan; also Maintenance/Face Review "scan unscanned
photos", or detect faces on a single photo.

**Not in the prep folders.** Photos in `AA_RAW`, `AB_TO_SORT` and `AC_SORTED` only pass through,
so the scan and "scan unscanned photos" skip them. When the scan sees a photo filed out of them
(a move matched by content), it detects that photo's faces then. Detecting faces on a single
photo still works anywhere.

**What happens:**
1. Decodes the image (RAW files are skipped) and runs InsightFace (`buffalo_l`) on the GPU if
   available, otherwise the CPU. Detections below `MIN_DET_SCORE` or smaller than
   `MIN_FACE_PX` are dropped.
2. A 512-number print of the face and a 200 px crop are stored with it, so review pages never
   re-read the original.
3. The photo is stamped as scanned, so it isn't scanned again.
4. When all photos are done, every unreviewed face is matched (below).

| Database | Files | Disk reads |
|---|---|---|
| Face rows (box, print, crop); photo "scanned" stamp | none | the original image |

## Who is it? How faces get their names

**User action:** none: it runs after a scan, and within seconds of everything you decide about a
face. **Auto Sweep** on Face Review first learns afresh from everyone you have named.

**What happens:** each unreviewed face is weighed against each person:

- how alike it is to their faces from other days (the closest one, and their average) and from the
  same day;
- how near in time to photos of them it was taken, and how often they are in that folder;
- how big, sharp and clear it is;
- how alike it is to faces you ignored, and to faces you said are not that person.

What each of these is worth is learned from the faces you confirmed and ignored. So the answer is a
real chance, and it can be "no one you know". (With fewer than 2,000 named faces, only likeness counts.)

| How sure it is | What happens |
|---|---|
| 5% or more | listed for that person, under *Less likely* |
| 50% or more | **suggested**: *Everyone*, and the person's *Suggested* |
| the level set in Settings, 95% to 99.9% | **named** without asking, if it is also like a face *you* named; listed under *Recently auto-confirmed* |

- One person, one face per photo (a "twins" tag may repeat), and nobody before they were born
  (`PERSON_MIN_DATES`). When a photo is tagged with someone and has no face of theirs yet, its
  faces are likelier to be them.
- A face is never ignored without asking: one like a face you ignored is *suggested* as Ignored.
- "Not them" is never offered again for that face, and the faces that look like it become less
  likely to be them too.
- After a bulk confirm the look-alikes are only suggested, never named: nobody looked at each face.
- Faces like no one you know are grouped, one group per person (*Unknown faces*).

A suggestion is never written into a file. A name the app gave goes in when you OK it, or with the
next thing you change on that photo.

| Database | Files | Disk reads |
|---|---|---|
| The person, status and sureness of unreviewed faces; groups of unknown faces | none | none (prints are kept in memory, about 250 MB for 82,000 faces) |

## Face Review

**User action:** Face Review (left rail). Pick on the left what to go through:

- **Everyone**: every likely face, by person. The quickest way through.
- **Unknown faces**: people you have not named, whoever was photographed on the most days first.
  *Name…* names the whole group; **✕** takes a wrong face out of it first. *Ignore tiny* ignores
  faces under 50 px; *Regroup* groups them again.
- **Recently auto-confirmed**: what the app named, newest day first, the least sure on top.
- **Ignored** and **every person**, with the number of faces that could be them: *To review*, and
  *Confirmed* to look through the ones they have.
- **Folders** (the other tab): one folder at a time.

*Sure ≥* sets which faces **Confirm all** takes. Click or drag to select, Shift-click for a run,
double-click to open the photo. **Whole photo** shows each face in its picture with a box around it.

| Key | On the selected faces, or the one in focus |
|---|---|
| Enter, A | confirm, as the heading says |
| W | not them |
| O | someone else (or a new person) |
| I / D | ignore / delete |
| X | skip for now |
| Ctrl+Z, Ctrl+A, ← → | undo (all but a delete), select all, move |

Faces can also be named, changed or deleted in the viewer. What you decide flags the photo "needs
sync" if its file may hold the name.

| Database | Files | Disk reads |
|---|---|---|
| The face's person and status, and who you said it is not; "needs sync" flag | none (see *Hand edits write themselves*) | none |

---

## DB → Files (write metadata to files)

**User action:** Maintenance → **DB → Files** (pending changes; tick *Rewrite every photo* to
write all), or right-click a selection → **Write metadata to file**. A stack's *Sync tags* does
the same for its members, after merging their tags, best rating and label.

**What happens:**
1. **Checks first whether fernKam is out of date.** Any file whose modification time changed
   since fernKam last read or wrote it was edited by another program. It's re-read and merged
   first (see *Edits made outside fernKam*), so that edit is carried into the write rather than
   overwritten.
2. For each photo, collects its tags (plus `People/<name>` for each named face), rating, colour
   label, title, caption and named face regions. A field emptied in fernKam is cleared in the
   file too, if the file has it.
3. Writes them **into the file itself** (exiftool, overwriting in place; no sidecars) in batches
   of 200 with 4 exiftool processes. Fields: `Subject`/`Keywords`, `HierarchicalSubject`,
   `Rating`, `Label`, `Title`, `Description`, and MWG face regions, which digiKam reads.
4. For each file actually written: clears "needs sync", records the new modification time,
   size and SHA-256, and reads the file back to record what it now holds (the merge ancestor).
   A file exiftool couldn't write stays pending with the reason shown, so the next run retries
   only the failures.

| Database | Files | Disk reads |
|---|---|---|
| "needs sync" cleared for written files; mtime, size, hash and ancestor recorded | **writes metadata into the originals** | yes |

## Files → DB (refresh metadata from files)

**User action:** Maintenance → **Files → DB** (every photo), or right-click a selection →
**Reread metadata from file**.

**What happens:** re-reads each photo's metadata with exiftool. Facts only the file knows
(date, camera, lens, GPS, dimensions) are updated. Rating, label, title, caption and tags are
merged, the same as during a scan (see *Edits made outside fernKam*). Missing files are skipped.
Scans and the watcher already do this for files whose modification time changed; this forces
it.

| Database | Files | Disk reads |
|---|---|---|
| File facts updated; editable fields merged | none | every selected file |

## Edits made outside fernKam

fernKam is meant to be where you tag and organise, but an edit made in another program
(Lightroom, digiKam, exiftool) is honoured, never silently lost.

**How a field is decided.** For each photo fernKam remembers what the file held the last time it
read or wrote it (rating, label, title, caption, tags). Compared with that:

| changed in the file | changed in fernKam | result |
|---|---|---|
| yes | no | the file's value is taken |
| no | yes | fernKam's value is kept and written on the next write-back |
| yes | yes | **the file's value is taken** (outside edit honoured); fernKam's value is kept for restore |

Tags merge as sets: tags added or removed in the file are added or removed here, and tags you
added or removed in fernKam stay that way. A file that suddenly has none of its metadata is
treated as damaged: nothing is cleared, and fernKam's values are written back. Face regions are
not merged; fernKam's faces are what gets written.

**Changed outside fernKam** (status-bar badge, Tools menu) lists every outside edit fernKam
picked up: fields and tags changed, pictures re-edited, files moved or renamed, files that look
damaged. Where an outside edit replaced an unsaved fernKam value, **Restore fernKam's value**
puts it back and flags the photo for write-back. Dismissing an entry changes nothing.

| Database | Files | Disk reads |
|---|---|---|
| Merged fields and tags; entries on Changed outside fernKam | none | changed files |

---

## Wildlife Review

**User action:** Wildlife (left rail). Photos without a species, under the one they look like.
It is Face Review's screen, with the same slider, selecting and keys (**W** not this species, **O**
another species, **I** not wildlife). On the left:

- **Everything**: every photo that is likely some species, by species. The first tile of each shows
  photos you approved as that species, to compare with.
- **Might be wrong**: photos you approved as one species that look like another. *It's …* changes the
  tag, *Right as it is* keeps it and is not asked again.
- **Every species**, with the number of photos that could be it (5% or more), and **Folders**.

Approving gives the tag to every version of the shot (NEF, JPG, DNG, edit). **O** finds any species,
and makes the tag if there is none. A photo you say is another species than its folder's keeps your
species; its files move only when you press **Move … to their species' folder**, which first lists what
goes where.

**How it knows.** It learns all your species together, from the photos you approved: what each one
looks like to BioCLIP 2 (light, pose and background count less), the closest approved photo of it and
the closest photo that is *not* it, how many you have, and what the photos like it from the same shoot
look like. It learns how much each of these is worth from shoots it had not seen, so "90%" means right
nine times in ten, and it can say "none of these". Every approval, "not this species" and "not
wildlife" counts within about ten seconds. Nothing is tagged without you.

It needs BioCLIP 2 (Tag Review → Models) and 200 photos with an approved species, of ten species or
more; until then each species learns by itself, as other tags do (Tag Review). Cull's *Species* panel
and File shoots show the same guesses.

| Database | Files | Disk reads |
|---|---|---|
| `photo_tags` (approved), `tag_rejections`, `tag_suggestions`; "needs sync" flag | none; **originals moved** by *Move … to their species' folder* | thumbnails |

---

## Tag Review

**User action:** Tag Review (left rail). Pick a tag; work through its tabs:

- **To verify**: photos that carry the tag but nobody has checked it (it came from the file or a
  workflow). Click the wrong ones (or `←` `→` and `X`), then **Enter**
  approves the rest and rejects the clicked ones. `Space` opens the photo. Once the tag is
  learning, *Most doubtful first* puts the likely mistakes on the first page.
- **Suggestions**: photos the tag's model thinks should have it, best first. Same keys: accept
  the rest, reject the clicked ones, or *Reject all*.
- **Approved** / **Rejected**: audit what you decided; reject an approved photo, or restore a
  rejected one.

Unverified tags also show in the lightbox with a dashed outline and a ✓ to approve in place.

**Subjects and facts.** Tag Review learns tags for *what is in* a photo, and one subject tag
should serve every collection: a spider is the same Spider tag on anyone's photo, so its model
learns from all of them. A tag that records a *fact about* the photo (who took it, where it is
posted, "needs review") is marked as a fact in the Tags sidebar (pin icon). Tag Review doesn't
learn, suggest or queue fact tags. **Merge into…** in the same sidebar folds a duplicate tag into
another: photos, approvals and child tags move over (children with the same name merge too).

**What happens:**

- *Approve*: marks the tag verified (`photo_tags.verified_at`), or adds it if it was a
  suggestion.
- *Reject*: removes the tag from the photo and records the rejection (`tag_rejections`). The
  photo becomes a negative example and is never suggested that tag again.
- **Learning** starts once a tag has 8 approved photos (counting its sub-tags: an approved
  *Birds › Heron* also teaches *Birds*). Every 10 new decisions it retrains straight away. It
  learns from your approved tags, your rejections, and a random sample of other photos as weak
  negatives. Unverified tags are left out entirely. The panel shows how much of your approved
  set it finds in testing, how often it agrees with your decisions, and the share of its
  suggestions you accepted (the real accuracy). **Learn all tags** retrains every tag in the
  background, which also finds suggestions among newly imported photos.
- **Species** are the exception: they are learned together and have their own page, *Wildlife
  Review*. Their suggestions still show when you open one here, but don't count in the totals.

Suggestions need photos in the search index (Picture search). The model's suggestions stay
suggestions until you accept them.

**More image models** (Tag Review → **Models**). Beside CLIP you can add:

| Model | Good at | How it arrives |
|---|---|---|
| SigLIP 2 (so400m, 512 px) | the same, plus small or distant subjects; reads 960 px thumbnails | download, 1.7 GB |
| SigLIP 2 (so400m, 384 px) | general scenes, objects, activities; much stronger than CLIP | download, 1.7 GB |
| SigLIP 2 (base) | the same family, fine on a CPU | download, 370 MB |
| BioCLIP 2 | wildlife; tells similar species apart | built once from the official weights (about 1.7 GB, plus PyTorch in a throwaway uv environment) |

Installing a model indexes the library with it (a background task; new and re-edited photos
are added at every scan). Each tag then learns one classifier per model, and a combiner
learns how much to trust each model *for that tag*. The learning panel shows the split
("Trusts CLIP 29% · BioCLIP 2 71%"). A photo that one model has not indexed yet is judged by
the models it has. **Relearn** tags (or **Learn all tags**) after adding a model.

**Double-check** (a tag's Suggestions or To verify tab). A local vision model (Ollama) is
asked "Does this photo show *Heron* (category: Wildlife > Birds)?" for each photo, using a
960 px JPEG. Answers show as ✓/✗ on the photos, and you can sort by them. After you decide, the
panel shows how often it agreed with you. **Learn all tags** with *+ vision check* also checks
each tag's best 30 new suggestions. The answers are never used as labels.

**Where and when.** Two more experts learn from your approvals where a tag turns up (closeness
to the clusters your photos are taken in) and when (day of year, time of day). A photo without
GPS or a date is judged by what it has. A species tag named with its Latin name ("Great Egret
(Ardea alba)") links itself to GBIF at the next **Learn all tags**. Before it learns, fernKam
fetches, for each 1° cell your photos are in (up to 800), how many records of the species GBIF holds in the surrounding 3°×3°
box per month, and the same for its whole class (all birds, say). The species' share of those
records is the prior: it corrects for places where people simply record a lot. It joins the
tag's ensemble as a third context expert, so its weight is learned per tag. Photos taken where
and when the species is not recorded get a red *not here* badge (amber *rare* below 0.2% of the
class's records), and find-by-name skips them. **Unlink** drops the prior (a zoo species, say);
renaming the Latin name links it again. Range data for new places comes at the next learn.
Once Wildlife Review guesses the species, the badge is all that is left of this for them: tested there,
place, season and range made no guess better.
Only aggregate counts are fetched, never anything about your photos beyond the boxes asked about.

**Find by name** (a tag that is not learning yet). The models that have a text tower (CLIP,
and SigLIP 2 once its text tower is added) rank photos by how well they match the tag's name.
The best 60 appear under Suggestions marked *name*. Approve 8 and the tag starts learning.

| Database | Files | Disk reads |
|---|---|---|
| `photo_tags.verified_at`, `tag_rejections`, `tag_suggestions`, `tag_models`, `photo_embeddings`, `tag_checks`, `tag_species`, `gbif_cell_counts`; added or removed tags flagged "needs sync" | none (deferred to DB → Files); model files in `backend/data/models/` | thumbnails (models and vision checks read the 480/960 px thumbnails) |

---

## Semantic indexing and picture search

**User action:** Picture search → index the library; then search by description, *Find visually
similar*, or review suggested tags.

**What happens:** computes a CLIP embedding for each photo from its 480 px thumbnail (not the
original) and stores it in `photos.embedding_v`. The model (~600 MB) downloads on first use.
Search compares text or photo embeddings against that index. Tag suggestions come from the
approved tags of a photo's nearest neighbours, and are only applied when you accept them. A
re-edited picture loses its embedding and its pending Tag Review suggestions.

| Database | Files | Disk reads |
|---|---|---|
| Embeddings; accepted tags (flagged "needs sync") | none | thumbnails (originals only if a thumbnail is missing) |

---

## Duplicates

**User action:** Duplicates page. **Compute hashes** fills in missing SHA-256s. The list shows
groups of byte-identical files. **Auto-clean** previews a plan, then applies it.

**What happens (auto-clean):** folders are ranked: any hand-organised folder beats the
archive (`DEDUP_ARCHIVE_FOLDER`), which beats the staging folders (`DEDUP_STAGING_FOLDERS`). In
each group, copies in the best-ranked folder present are kept, and copies in lower-ranked
folders are removed. A copy that belongs to a RAW stack, or has confirmed faces the kept copy
lacks, is listed for manual review instead. Groups whose copies all share one rank are left
alone. The keepers receive the best rating, and any label, title or caption they lack. Removed
copies go to the Recycle Bin and are hidden from the catalogue.

| Database | Files | Disk reads |
|---|---|---|
| Keeper metadata merged; removed copies hidden (`status = 0`) | **duplicates moved to the Recycle Bin** | hashing reads whole files |

## Trash a photo

**User action:** lightbox / Cull mode delete.

**Cull mode and bursts.** Frames within a second of each other in one folder are a moment.
Cull mode groups them and shows the sharpest first, scored as the Laplacian variance of the
sharpest tile of the thumbnail. **B** keeps the frame on screen, rejects the rest of the burst
and moves to the next moment. **Shift+←/→** jumps between moments. Frames shot with Nikon focus
shift (`FocusShiftShooting`, read from the NEF, because PureRAW's JPGs drop it) are a *focus
stack*: kept together, in order, never ranked, and B doesn't apply.

**What happens:** moves the file to the Recycle Bin and hides the photo (`status = 0`). If the
move fails, the photo stays and the error is shown. The next scan removes the hidden row.

---

## Workflows page

All default to **Preview** (dry run), which prints exactly what would happen. **Apply** asks
for confirmation first. They're listed in the order of a shoot: Remove, then Sort. Remove,
Sort and Move count as file jobs, so only one runs at a time.

| Workflow | Does |
|---|---|
| Remove non-keep RAW | Sends RAW files with no matching JPEG/derivative (the shot was culled) to the Recycle Bin. A folder with no pictures at all (culled in Cull mode, or not through PureRAW yet) is left alone |
| Sort by Date | Pulls everything in AA_RAW into SORT ME, then moves SORT ME into `AC_SORTED/YYYY/MM`. The date comes from Pixel file names, else the camera date via exiftool (videos included). A shoot folder moves whole, `jpg/` and all, to `AC_SORTED/YYYY/MM/<shoot>/`, dated by the month most of it was taken in, so shoots headed for different places stay apart. Loose files go to `YYYY/MM/` each by its own date. A loose file with **no camera date**, or a shoot with none at all, **waits in SORT ME** and is listed. A file already there with the same name and size is left in place. Shoot folders the moves empty are removed |
| Move RAWs to folders | Moves RAW files into a `RAW/` subfolder next to their JPEGs |
| Sync stack tags | Detects RAW+JPEG stacks, then (on Apply) writes merged tags/rating/label into every member's file |
| Export for web (Flickr) | Writes web-sized JPEG **copies** of a picture or a folder (originals untouched) to the export folder, which must be outside the library. See below |
| Portfolio keywords and tags | Species folders → approved species tags, GBIF / IUCN / introduced / camera tags, and research words + Darwin Core for **DB → Files** to write into the originals. See below |

### Export for web (Flickr)

Each copy is at most `EXPORT_MAX_EDGE` (2048) px on its long side and carries what a researcher
searches for, as plain keywords (never tag paths):

- **Title and caption** from the photo's catalogue row. An edited copy that isn't catalogued
  (`edited_DSC6748.jpg`, `…-DxO_DeepPRIME.jpg`, `… - Copy.jpg`) borrows them from its original
  in the same folder or its `RAW/`. Not tagged yet? A species folder named "Common - note (Latin)"
  names it.
- **Species**: common and Latin name, GBIF's current and English names, an older Latin name the
  caption uses, genus, family, order, class, plain words (reptile, amphibian, herps, bird ...),
  Flickr machine tags (`taxonomy:binomial="..."`), the subject's group, and conservation status
  in IUCN and plain words ("endangered species"). A species tag not yet linked to GBIF is looked
  up by its Latin name. Only names go to GBIF.
- **Place**: state, county and country, only where the GPS, caption or a trip folder says so;
  never guessed from a range, and species names ("Virginia Opossum") don't count.
- **Darwin Core** (XMP-dwc): scientific and common name, genus to class, country, state, county.
- **Camera**: maker, model and lens from the file ("Nikon", "Z9", the lens name). A film scan
  gets "film" and "slide film" instead of its scanner.
- **Rights**: `EXPORT_NOTICE` (description), `EXPORT_COPYRIGHT`, `EXPORT_CREATOR`, IPTC Data
  Mining "prohibited", and a `Ref:` line naming the original so a copy leads back to its file.
- **Kept off**: people, branch roots (Camera, Status, Wildlife…), and anything in
  `EXPORT_EXCLUDE_TAGS` (with its branch). GPS is kept unless *Remove GPS* is set.

Flickr and most sites read the title, description and keywords when the copy is uploaded.

| Database | Files | Disk reads |
|---|---|---|
| none (reads the catalogue) | **new copies** in the export folder | the picked pictures |

### Portfolio keywords and tags

Keeps wildlife folders and their pictures in step, in one pass over the folders picked (separated by `;`;
left blank, the `PORTFOLIO_FOLDERS` setting's folders):

1. **Species folders are the record.** A folder named "Common (Latin)", "Common - note (Latin)" or a
   genus / family "(Tantilla)", "(Taxodium sp.)" gives every picture in it, and in its subfolders without
   a Latin name of their own (`RAW/`, `dng/`), that species tag, approved. With no tag of that Latin name:
   a tag GBIF knows under the same accepted name is used (a merged or older name), or the one species the
   folder's pictures are already approved as; failing both, a tag named like the folder is made next to
   the tags its neighbouring folders use (only if GBIF knows the name).
2. **GBIF, status and camera**, as Learn all does: unlinked species tags are looked up, the Status tags
   (IUCN category, introduced to the US) put on, and Camera › maker › model tags synced.
3. **Research words and Darwin Core**: the Export for web keywords (minus Flickr machine tags) and
   `XMP-dwc` fields are stored in `photos.research`; a photo whose words changed is marked for
   write-back, and **Maintenance › DB → Files** writes them into the file's flat keywords (`Subject`,
   `Keywords`) and Darwin Core fields. Tags are read back from `HierarchicalSubject`, so research words
   never return as tags. GBIF's spelling of a name (*Heterodon platirhinos* for *platyrhinos*) is added
   alongside the folder's.

Listed, not changed: Latin names GBIF spells differently or has no single match for, folders with
pictures but no Latin name, pictures you said are another species than their folder's (Wildlife Review
moves them), and pictures in a species folder already approved as another species.
Only what's missing changes, so it's cheap to run after new shoots or folder moves.

| Database | Files | Disk reads |
|---|---|---|
| `photo_tags`, `tags` (new species tags), `species_status`, `photos.research`, `file_sync_dirty` | none until DB → Files | none |

The page also shows the pipeline stages (intake → staging → archive → portfolio) with live
counts, and a RAW/JPEG pair health check. Both are read-only.

## Cull mode: species, To do, filing

**User action:** open a shoot folder (an `AA_RAW/<shoot>` straight from the camera works) and
press **Cull**. Besides trash, reject, rate and the burst keys:

- **T** marks the photo **To do** (a fact tag): something to come back to, an edit in Affinity Photo
  say. Right-click › *Mark To do* / *Clear To do* does it in the grid.
- The **Species** panel shows which species the photo could be and how sure that is (see *Wildlife
  Review*), until it has one. **S**
  searches every species by name; or browse Wildlife's groups (Birds › … › species). A pick applies
  to *this photo*, *its burst* or *all kept* (not rejected) photos here, and goes on **every version
  of the shot**: the NEF, its PureRAW `jpg/` copy, its `dng/`, an `edited_` copy. **A** repeats the
  last species.
- **File into species folders…** (or right-click › *File into species folder…*) previews, then
  moves each species-tagged photo with all its versions and sidecars to
  `PORTFOLIO_FOLDER/<group>/<Common (Latin)>/`: pictures in the folder, RAWs in `RAW/`, DNGs in
  `dng/`. The folder is the one already holding most of that species, else one named with its Latin
  name, else a new one named after the tag in its group's folder ("Snakes" → an existing `Snake`).
  Photos with no species tag or two, and any whose file is already at the destination, stay put and
  are listed. Shoot folders left empty are removed (top-level folders like AA_RAW never). Refused
  while a scan or file workflow runs.

| Database | Files | Disk reads |
|---|---|---|
| Species and To do tags (approved), paths and stacks updated on filing | **originals moved** when filing | yes, when filing |

## Edit in Affinity Photo

**User action:** right-click › *Edit in Affinity Photo*, or **E** in Cull mode. Opens exactly that
file in `EDITOR_EXE` (blank = the `AffinityPhoto2.exe` command, else the file's own app). PureRAW's
DNGs are kept outside the library (on another drive) and opened from Affinity directly. Save the
edit into the photo's folder named like its NEF (`_DSC7763.jpg`) or `edited_DSC7763.jpg` and it files,
tags and exports with that shot.

## Export for Flickr (right-click)

**User action:** right-click › *Export for Flickr (2048 px copy)* on the pictures to export (the
one clicked, or the selection): exactly those files, each a JPEG, TIFF or PNG (the PureRAW JPG or
your edit; a NEF or DNG is skipped and listed). Each gets the Workflows › Export for Web copy in the
export folder, with its title, tags, rights and Ref, ready to upload to Flickr by hand. **Nothing is
uploaded**, but each exported picture gets its Flickr tag (below), since what you export is what
you upload. The result lists the copies, the tag given, and any picture whose shot is already in
`data/flickr_map.csv` (on Flickr).

| Database | Files | Disk reads |
|---|---|---|
| Ref tag given on first export; the Flickr fact tag | a new web copy in the export folder | yes |

## Add Flickr tag / Remove Flickr tag (right-click)

**User action:** right-click › *Add Flickr tag* on exactly the pictures you uploaded some other way
(the one clicked, or the selection); Export for Flickr already tags what it exports. Each gets the
`FLICKR_TAG` fact tag, or `ARCHIVE_FLICKR_TAG` when it lives under `ARCHIVE_FOLDER`; *Remove Flickr
tag* takes either off, e.g. for an export you didn't upload.

| Database | Files | Disk reads |
|---|---|---|
| the Flickr fact tag; flagged for DB → Files | no | no |

## Smaller copy for sharing (right-click)

**User action:** right-click › *Smaller copy for sharing (full size)*: exactly those JPEG, TIFF or
PNG files become full-resolution JPEGs (quality 85) in the export folder's `Share/`, with camera
info, colour profile and keywords; a NEF or DNG is skipped. A 45 MP PureRAW JPEG comes out at
about 40% of its size. Never overwrites: a second copy is "name (2).jpg".

| Database | Files | Disk reads |
|---|---|---|
| no | a new copy in `Share/` | yes |

## Hand edits write themselves (auto-write)

**User action:** none. A hand edit to a photo (rating, label, title, caption, a tag added or
removed in the panel or viewer, a face named, confirmed or deleted, To do or a species tag in
Cull, the Flickr tag, Export for Flickr, accepting suggested tags, Restore my values) is written
into its file about 8 seconds after the photo was last touched, one file at a time, exactly as DB →
Files would (outside edits merged first). The viewer's **File** row shows *Writing in a few
seconds…*, then *Up to date* with the time. Bulk jobs (Tag Review, Learn all, Portfolio keywords,
tag rename / merge, date inference) and any edit touching more than 50 photos stay batch: *Pending:
Maintenance › DB → Files*. Nothing is lost if fernKam closes first or a file job is running: the
photo simply stays pending.

| Database | Files | Disk reads |
|---|---|---|
| the photo marked written (as DB → Files) | its XMP, one photo at a time | yes |

---

## Maintenance tools

| Action | Does |
|---|---|
| Backfill thumbnails | Generates missing thumbnails (4 sizes) into the disk cache |
| Backfill face crops | Generates missing 200 px face crops from the originals |
| Backfill video duration | Reads missing video durations with ffprobe |
| Archive low-quality faces | Marks unconfirmed faces below `MIN_DET_SCORE` / `MIN_FACE_PX` as ignored |
| VACUUM ANALYZE / REINDEX / Rebuild indexes | Database housekeeping; no effect on files |
| Backup / Restore | `pg_dump` / `pg_restore` of the catalogue to `backend/data/backups/`; thumbnails and models are not included |

---

## Viewing

| What | Where it comes from |
|---|---|
| Grid thumbnails | Disk cache (`backend/data/thumbnails`), generated on first view if missing; the browser caches them for a day |
| Face crops | Stored in the database; larger close-ups are cut from the original |
| Full-size photo | The original file. RAW is shown via its embedded preview, and TIFF is converted to JPEG on the fly |
| Video | The original file when the browser can play it (H.264 MP4), otherwise a live H.264 transcode by ffmpeg |

Browsing never writes to your files.
