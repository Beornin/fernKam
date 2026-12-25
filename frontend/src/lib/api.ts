export interface BurstInfo {
  burst: number;        // id of the burst's first frame
  size: number;
  rank: number;         // 0 = sharpest (or first, for a focus stack)
  focus_stack: boolean; // Nikon focus shift: kept together, never ranked
}

export interface PhotoSummary {
  id: number;
  filename: string;
  album_path: string;
  taken_at: string | null;
  rating: number;
  color_label: number;
  media_type: string;
  width: number | null;
  height: number | null;
  file_size: number | null;
  duration_secs: number | null;
}

/** Cull mode: a Wildlife group or species tag. */
export interface CullTag { id: number; name: string; group?: string; kids?: number; n?: number }
export interface CullPhoto {
  todo_tag_id: number;
  todo: boolean;
  species: { id: number; name: string; approved: boolean }[];
  suggestions: { id: number; name: string; group: string; sure: number }[];
}
export interface CullFileResult {
  to_file: number;
  skipped: { id: number; file: string; why: string }[];
  folders: Record<string, number>;
  new_folders: string[];
  filed?: number[];
  moved_ids?: number[];
  errors?: string[];
}
/** File shoots: an intake (AA_RAW) shoot, a species' destination, and a shoot's shots, each guessed. */
export interface CullShoot { shoot: string; shots: number; date: string | null }
export interface CullDest { id: number; name: string; group: string; dest: string; exists: boolean }
export interface CullShot { id: number; tagged: number | null; guess: { id: number; name: string; sure: number }[] }
export interface CullGuess { shoot: string; shots: CullShot[]; species: Record<number, CullDest> }
export interface CullExportResult { folder: string; saved: string[]; skipped: string[]; on_flickr: string[]; tags: string[] }

export interface PhotoDetail extends PhotoSummary {
  sha256: string | null;
  imported_at: string | null;
  modified_at: string | null;
  title: string | null;
  caption: string | null;
  research?: { keywords?: string[]; dwc?: Record<string, string> } | null;
  gbif?: { tag: string; taxon_key: number | null; iucn: string | null; introduced: boolean }[];
  latitude: number | null;
  longitude: number | null;
  altitude: number | null;
  /** Nearest listed town, and the county / state the GPS falls in (geocode). */
  city?: string | null;
  county?: string | null;
  state?: string | null;
  exif: Record<string, unknown> | null;
  camera: { id: number; make: string | null; model: string | null } | null;
  lens: { id: number; make: string | null; model: string | null } | null;
  tags: TagOut[];
  /** Tags not yet approved on the Tag Review page. */
  unverified_tag_ids?: number[];
  faces: FaceOut[];
}

export type FileFieldKey = 'creator' | 'copyright' | 'credit' | 'source' | 'web_statement' | 'instructions';
export type FileFields = Record<FileFieldKey, string> & { usage: string[] };

export interface TagOut {
  id: number;
  name: string;
  path: string;
  parent_id: number | null;
  is_person: boolean;
  is_fact: boolean;
  children: TagOut[];
}

export interface FaceOut {
  id: string;
  photo_id: number;
  person_tag_id: number | null;
  person_name: string | null;
  x: number | null;
  y: number | null;
  w: number | null;
  h: number | null;
  status: string;
  region_name: string | null;
  score: number | null;  // best_match_score from sweep
}

export interface BatchDetectResult {
  processed: number;
  faces_found: number;
  suggested: number;
  errors: number;
  details: Array<{ photo_id: number; faces?: number; suggested?: number; error?: string }>;
}

export interface PersonOut {
  id: number;
  tag_id: number;
  name: string;
  face_count: number;
  avatar_face_id: string | null;
}

export interface ClusterFace {
  id: string;
  photo_id: number;
  score?: number; // present only for the sampled faces the server scored (see backend clusters.py)
}

export interface FaceCluster {
  cluster_id: number;
  size: number;
  days: number;   // photographed on this many days
  faces: ClusterFace[];
  suggested_person: { person_id: number; person_name: string | null; score: number } | null;
}

/** A tile of Face Review or Wildlife Review: the heading it is under, the person or species a yes there makes it
 * (0: Ignored, null: no one yet), and how sure that is. */
export interface ReviewTile { id: string; photo_id: number; who: number | null; block: string; score: number | null }
/** `totals`: how many are under each heading, shown or not; `behind`: a better answer is being made. */
export interface ReviewAnswer<T extends ReviewTile> { tiles: T[]; totals: Record<string, number>; behind?: boolean }

/** `was`: the species it is approved as, `also`: the others it could be, `file`: its folder and name. */
export interface SpeciesTile extends ReviewTile { who: number; was: number | null; file: string; also: { id: number; name: string; sure: number }[] }
/** A shot is this species, in place of `was`; none: any wildlife at all. */
export interface SpeciesPick { photo_id: number; who?: number | null; was?: number | null }

export interface ClusterPage {
  clusters: FaceCluster[];
  total: number;
}

export interface AlbumNode {
  name: string;
  path: string;
  photo_count: number;
  children: AlbumNode[];
}

export interface StackSummary {
  id: number;
  album_path: string;
  stem_key: string;
  cover_photo_id: number | null;
  member_count: number;
}

export interface StackMember {
  id: number;
  filename: string;
  album_path: string;
  stack_role: string;
  media_type: string;
  rating: number;
  is_cover: boolean;
}

export interface StackDetail extends StackSummary {
  members: StackMember[];
}

export interface PhotoPage {
  total: number;
  page: number;
  page_size: number;
  items: PhotoSummary[];
  next_cursor?: string | null;
}

export interface DedupPhoto {
  id: number;
  filename: string;
  album_path: string;
  taken_at: string | null;
  file_size: number | null;
  media_type: string;
  tier: number; // 0 = staging (AB_TO_SORT/AC_SORTED), 1 = archive (Ordered by Dates), 2 = special/manually-organized folder
}

/** Copies by picture: inside the staging folders, staging against the library, inside the library. */
export type CopyView = 'staging' | 'incoming' | 'library';

export interface CopyPhoto {
  id: number;
  filename: string;
  album_path: string;
  taken_at: string | null;
  file_size: number | null;
  width: number | null;
  height: number | null;
  media_type: string;
}

/** Looks like the one kept (score 1 is the same picture). Anything but 'check' loses nothing when
 * removed; 'check' says why it might. */
export type CopyExtra = CopyPhoto & { kind: 'identical' | 'same' | 'smaller' | 'check'; why: string; score: number };

export interface CopyGroup { keep: CopyPhoto; extras: CopyExtra[] }

export interface DedupAutoCleanGroup {
  sha256: string;
  keep: DedupPhoto[];
  delete: DedupPhoto[];
  merge: { rating: number | null; color_label: number | null; title: string | null; caption: string | null; tags: string[] };
}

export interface DedupAutoCleanSkip {
  id: number;
  sha256: string;
  filename: string;
  album_path: string;
  media_type: string;
  reason: string;
}

export interface DedupAutoCleanPlan {
  groups: DedupAutoCleanGroup[];
  skipped: DedupAutoCleanSkip[];
  total_delete_count: number;
  total_reclaim_bytes: number;
}

async function get<T>(path: string, params?: Record<string, string | number | boolean | null | undefined>, signal?: AbortSignal): Promise<T> {
  const url = new URL(path, window.location.origin);
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null) url.searchParams.set(k, String(v));
    }
  }
  const res = await fetch(url.toString(), signal ? { signal } : undefined);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} — ${path}`);
  return res.json();
}

export interface SemanticHit {
  id: number;
  filename: string;
  album_path: string;
  taken_at: string | null;
  media_type?: string;
  rating?: number;
  file_size?: number;
  score: number;
}

export interface TagSuggestion {
  tag_id: number;
  name: string;
  path: string;
  weight: number;
  votes: number;
}

export type TagReviewState = 'unverified' | 'suggested' | 'approved' | 'rejected';

export interface TagReviewSummary {
  unverified: number;
  approved: number;
  suggested: number;
  rejected: number;
  models: number;
  embedded: number;
  photos: number;
  min_positives: number;
}

export interface TagReviewTag {
  id: number;
  name: string;
  path: string;
  unverified: number;
  approved: number;
  suggested: number;
  rejected: number;
  learning: boolean;
}

export interface TagExpert {
  space: string;
  label: string;
  weight: number;
  cv_recall: number | null;
  cv_agreement: number | null;
  photos: number;
}

export interface TagModelStats {
  trained_at: string;
  positives: number;
  negatives: number;
  cv_agreement: number | null;
  cv_recall: number | null;
  reviewed_accepted: number;
  reviewed_rejected: number;
  hit_rate: number | null;
  experts: TagExpert[];
}

export interface VisionAgreement {
  agreed: number;
  judged: number;
  checked: number;
  rate: number | null;
}

export interface VisionStatus {
  url: string;
  reachable: boolean;
  error?: string;
  models: { name: string; size_gb: number | null; thinking?: boolean }[];
  model: string | null;
  api?: 'ollama' | 'openai';
}

export interface ImageModelInfo {
  key: string;
  label: string;
  purpose: string;
  source: 'builtin' | 'download' | 'export';
  installed: boolean;
  text_installed: boolean;
  indexed: number;
  dim?: number;
  size_mb?: number;
  text_size_mb?: number;
  gpu_recommended?: boolean;
  recommended_24gb?: boolean;
  export_command?: string | null;
}

export interface TagModelsInfo {
  models: ImageModelInfo[];
  photos: number;
  gpu: boolean;
  uv_available: boolean;
  vision: VisionStatus & { agreement: VisionAgreement };
  /** Photos no model has a vector for, when 20 or fewer: unreadable (empty or damaged) files. */
  left: { id: number; path: string; empty: boolean }[];
}

export interface TagReviewDetail {
  id: number;
  name: string;
  path: string;
  counts: Record<TagReviewState, number>;
  learning_positives: number;
  learning_negatives: number;
  min_positives: number;
  model: TagModelStats | null;
  found_by_name: number;
  name_models: string[];
  vision: VisionAgreement;
  species: TagSpecies | null;
  /** A species: learned with all the others (Wildlife Review), not by a model of its own. */
  together: boolean;
}

export interface TagSpecies {
  taxon_key: number;
  scientific_name: string;
  common_name: string | null;
  rank: string | null;
  class_name: string | null;
  range_fetched_at: string | null;
  places: number;
  places_with_data: number;
}

/** GBIF says the linked species is not (or hardly) recorded here and then. */
export interface RangeVerdict {
  status: 'absent' | 'rare';
  when: string;
  species: number;
  class: number;
  year: number;
}

export interface TagReviewPhoto {
  photo_id: number;
  filename: string;
  album_path: string;
  taken_at: string | null;
  media_type: string;
  score: number | null;
  source: 'model' | 'name' | null;
  /** Local vision model's answer: 1 yes, 0 no, null unsure/unchecked. */
  vision: number | null;
  vision_p: number | null;
  range: RangeVerdict | null;
  rejected_before: boolean;
}

export interface TagDecisionResult {
  approved: number;
  rejected: number;
  files_to_update: number;
  from_suggestions: { accepted: number; rejected: number };
  retrained: { suggestions: number; cv_agreement: number | null; cv_recall: number | null } | null;
}


/** Throw on a non-2xx so callers' try/catch actually fires.
 *
 * `fetch` rejects only on network failure, so `fetch(...).then(r => r.json())`
 * treats a 500 as success and hands back the error body typed as the success
 * shape. On a destructive call that is worse than an error: Review Mode
 * dropped a photo from its list on a failed trash, leaving the view desynced
 * from the library with nothing reported.
 */
async function okJson<T>(r: Response): Promise<T> {
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.json())?.detail ?? ''; } catch { /* not JSON */ }
    throw new Error(detail || `${r.status} ${r.statusText}`);
  }
  return r.json() as Promise<T>;
}

async function okVoid(r: Response): Promise<void> {
  if (!r.ok) {
    let detail = '';
    try { detail = (await r.json())?.detail ?? ''; } catch { /* not JSON */ }
    throw new Error(detail || `${r.status} ${r.statusText}`);
  }
}

export interface OutsideChange {
  id: number;
  photo_id: number;
  detected_at: string;
  kind: 'metadata' | 'pixels' | 'moved' | 'damaged';
  details: {
    fields?: Record<string, { from: unknown; to: unknown }>;
    tags_added?: string[];
    tags_removed?: string[];
    conflicts?: Record<string, { fernkam: unknown; file: unknown }>;
    from?: string;
    to?: string;
    note?: string;
    restored?: Record<string, unknown>;
  };
  dismissed: boolean;
  filename: string;
  album_path: string;
  media_type: string;
}

export interface BackgroundTask {
  id: string; task_type: string; status: string; message: string;
  started_at: string; completed_at: string | null; progress: any;
}

/** What is waiting for you (GET /api/summary): the counts behind the rail's badges and Home's queues. */
export interface Waiting {
  photos: number; todo: number; todo_tag_id: number | null; unverified: number; suggestions: number; wildlife: number; faces: number; outside: number;
  shoots: number; shots: number;
  latest_shoots: (CullShoot & { cover: number | null })[];
  last_backup: { date: string; time: string } | null;
}

export const api = {
  summary: () => get<Waiting>('/api/summary'),
  albums: {
    list: () => get<AlbumNode[]>('/api/albums'),
    reveal: (album_path: string) =>
      fetch('/api/albums/reveal', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ album_path }) })
        .then(r => okJson<{ opened: string }>(r)),
  },
  map: {
    points: (params?: { album_path?: string; tag_id?: number; limit?: number }, signal?: AbortSignal) =>
      get<Array<{ id: number; lat: number; lon: number; filename: string; taken_at: string | null }>>('/api/photos/map/points', params, signal),
  },
  photos: {
    // Rights, credit and usage notes written straight into the file (blank fields never clear).
    fileFields: (id: number) => get<FileFields>(`/api/photos/${id}/file-fields`),
    editFileFields: (body: { photo_ids: number[]; fields: Partial<Record<FileFieldKey, string>>;
                             usage?: { when: string; who: string; usage: string } }) =>
      fetch('/api/photos/file-fields', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<{ written: number; usage_line: string | null; errors: string[] }>(r)),
    // Everything exiftool reads from the file, by group.
    allMetadata: (id: number) => get<{ groups: Record<string, Record<string, string>> }>(`/api/photos/${id}/all-metadata`),
    /** Whether fernKam's changes are in the file yet: queued = written within seconds, else DB → Files. */
    fileSync: (id: number) => get<{ pending: boolean; queued: boolean; written_at: string | null }>(`/api/photos/${id}/file-sync`),
    // Rotate or flip without touching pixels (EXIF Orientation; QuickTime Rotation for videos).
    orient: (photo_ids: number[], op: 'left' | 'right' | '180' | 'flip_h' | 'flip_v') =>
      fetch('/api/photos/orient', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_ids, op }) })
        .then(r => okJson<{ turned: number; ids: number[]; errors: string[] }>(r)),
    // Bursts among these photos, each ranked sharpest-first (fernkam/bursts.py).
    bursts: (ids: number[]) =>
      fetch('/api/photos/bursts', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids }) })
        .then(r => okJson<{ bursts: Record<string, BurstInfo> }>(r)),
    list: (params: {
      album_path?: string;
      tag_id?: number;
      person_tag_id?: number;
      rating_min?: number;
      color_label?: number;
      media_type?: string;
      camera_id?: number;
      lens_id?: number;
      has_gps?: boolean;
      has_faces?: boolean;
      unnamed_faces?: boolean;
      no_date?: boolean;
      search?: string;
      date_from?: string;
      date_to?: string;
      hide_types?: string;
      sort?: string;
      page?: number;
      page_size?: number;
      cursor?: string;
    }, signal?: AbortSignal) => get<PhotoPage>('/api/photos', params, signal),
    get: (id: number, signal?: AbortSignal) => get<PhotoDetail>(`/api/photos/${id}`, undefined, signal),
    batch: (ids: number[]) => get<PhotoSummary[]>('/api/photos/batch', { ids: ids.join(',') }),
    patch: (id: number, body: Partial<{ rating: number; color_label: number; title: string; caption: string }>) =>
      fetch(`/api/photos/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json()),
    detectFaces: (id: number) =>
      fetch(`/api/photos/${id}/detect-faces`, { method: 'POST' }).then(r => r.json() as Promise<FaceOut[]>),
    batchDetect: (photoIds: number[]) =>
      fetch('/api/photos/batch-detect', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(photoIds) }).then(r => r.json() as Promise<BatchDetectResult>),
    timeline: () => get<{ years: Array<{ year: number; count: number; months: Array<{ month: number; count: number }> }> }>('/api/photos/timeline'),
    inferDatesPreview: (params?: { limit?: number; offset?: number }) =>
      get<{ total_undated: number; offset: number; limit: number; candidates: Array<{ id: number; filename: string; album_path: string; inferred_date: string; source: string }> }>('/api/photos/infer-dates/preview', params),
    inferDatesApply: (ids: number[]) =>
      fetch('/api/photos/infer-dates/apply', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids }) }).then(r => r.json() as Promise<{ updated: number; skipped: number }>),
    batchEdit: (ids: number[], fields: Partial<{ rating: number; color_label: number; title: string; caption: string }>) =>
      fetch('/api/photos/batch-edit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids, ...fields }) }).then(r => {
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        return r.json() as Promise<{ updated: number }>;
      }),
    cameras: () => get<Array<{ id: number; make: string | null; model: string | null; label: string }>>('/api/photos/cameras'),
    lenses: () => get<Array<{ id: number; make: string | null; model: string | null; label: string }>>('/api/photos/lenses'),
    unscannedCount: () => get<{ count: number }>('/api/photos/unscanned-count'),
    trash: (id: number) =>
      fetch(`/api/photos/${id}/trash`, { method: 'POST' })
        .then(r => okJson<{ ok: boolean; filename: string }>(r)),
  },
  semantic: {
    status: () => get<{
      embedded: number; total: number; remaining: number; search_model: string;
      models: { key: string; label: string; indexed: number; missing: number }[];
    }>('/api/semantic/status'),
    /** Index with every model in use: missing photos, or with redo all; optionally one folder. */
    embed: (params?: { album_path?: string; redo?: boolean }) =>
      fetch(`/api/semantic/embed?${new URLSearchParams(Object.entries(params ?? {})
        .filter(([, v]) => v !== undefined && v !== '').map(([k, v]) => [k, String(v)]))}`, { method: 'POST' })
        .then(r => okJson<{ task_id: string | null; queued: number; message: string }>(r)),
    search: (params: { q: string; limit?: number; min_score?: number }, signal?: AbortSignal) =>
      get<{ query: string; count: number; results: SemanticHit[]; model: string }>('/api/semantic/search', params, signal),
    similar: (photoId: number, params?: { limit?: number; min_score?: number }) =>
      get<{ photo_id: number; results: SemanticHit[] }>(`/api/semantic/similar/${photoId}`, params),
    suggestTags: (photoId: number, params?: { k?: number; min_score?: number; limit?: number }) =>
      get<{ photo_id: number; suggestions: TagSuggestion[] }>(`/api/semantic/suggest-tags/${photoId}`, params),
    applyTags: (body: { photo_ids: number[]; tag_ids: number[] }) =>
      fetch('/api/semantic/apply-tags', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => r.json() as Promise<{ linked: number }>),
  },

  tags: {
    list: (params?: { flat?: boolean; search?: string }, signal?: AbortSignal) => get<TagOut[]>('/api/tags', params, signal),
    create: (body: { name: string; parent_id?: number | null; is_person?: boolean }) =>
      fetch('/api/tags', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json() as Promise<TagOut>),
    update: (id: number, body: { name?: string; parent_id?: number | null; is_fact?: boolean }) =>
      fetch(`/api/tags/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => okJson<TagOut>(r)),
    merge: (id: number, into: number) =>
      fetch(`/api/tags/${id}/merge`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ into }) }).then(r => okJson<TagOut>(r)),
    delete: (id: number) => fetch(`/api/tags/${id}`, { method: 'DELETE' }).then(okVoid),
    removeFromPhotos: (id: number) =>
      fetch(`/api/tags/${id}/from-photos`, { method: 'DELETE' }).then(r => okJson<{ removed: number }>(r)),
  },
  cull: {
    groups: () => get<CullTag[]>('/api/cull/groups'),
    species: (params: { group_id?: number; q?: string }, signal?: AbortSignal) =>
      get<CullTag[]>('/api/cull/species', params, signal),
    /** A species the tags lack, "Common (Latin)" under a Wildlife group. created false: that Latin name was already a tag. */
    addSpecies: (body: { common: string; latin: string; parent_id: number }) =>
      fetch('/api/cull/species', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<{ id: number; name: string; created: boolean; note: string | null }>(r)),
    photo: (id: number, signal?: AbortSignal) => get<CullPhoto>(`/api/cull/photo/${id}`, undefined, signal),
    /** No tag_id: the To do tag. Applies to every version of each shot (NEF, PureRAW JPG, DNG). */
    tag: (body: { photo_ids: number[]; tag_id?: number; on: boolean }) =>
      fetch('/api/cull/tag', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<{ photos: number[] }>(r)),
    /** same_tree: into the species' folder of the tree each photo is in, not the Portfolio's. */
    file: (photo_ids: number[], dry_run: boolean, same_tree = false) =>
      fetch('/api/cull/file', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_ids, dry_run, same_tree }) })
        .then(r => okJson<CullFileResult>(r)),
    shoots: () => get<CullShoot[]>('/api/cull/shoots'),
    guess: (shoot: string, fresh = false) => get<CullGuess>('/api/cull/shoots/guess', { shoot, fresh }),
    destination: (tag_id: number) => get<CullDest>(`/api/cull/destination/${tag_id}`),
    edit: (id: number) =>
      fetch(`/api/cull/edit/${id}`, { method: 'POST' }).then(r => okJson<{ opened: string }>(r)),
    /** Export for Web on exactly these pictures, into the export folder. Nothing is uploaded. */
    export: (photo_ids: number[]) =>
      fetch('/api/cull/export', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_ids }) })
        .then(r => okJson<CullExportResult>(r)),
    /** My Flickr / the archive's Flickr tag on exactly these pictures (on: false clears it). */
    flickrMark: (photo_ids: number[], on: boolean) =>
      fetch('/api/cull/flickr-mark', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_ids, on }) })
        .then(r => okJson<{ photos: number[]; tags: string[] }>(r)),
    /** Smaller full-resolution JPEG copies, for sharing, in the export folder's Share/. */
    share: (photo_ids: number[]) =>
      fetch('/api/cull/share', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ photo_ids }) })
        .then(r => okJson<{ folder: string; saved: string[]; skipped: string[]; before: number; after: number }>(r)),
  },
  wildlife: {
    /** Every species: `count` photos without one that could be it, `suggested` of them likely. */
    species: () => get<{
      species: { id: number; name: string; group: string; approved: number; count: number; suggested: number }[];
      likely: number; doubts: number; moves: number;
    }>('/api/wildlife/species'),
    folders: () => get<{ album: string; count: number; suggested: number }[]>('/api/wildlife/folders'),
    /** One species' possible photos, a folder's, or approved ones that look like another; none of these: every likely one. */
    review: (params: { tag_id?: number | null; album?: string | null; doubts?: boolean; limit?: number }) =>
      get<ReviewAnswer<SpeciesTile> & { examples: Record<number, number[]> }>('/api/wildlife/review', params),
    approve: (picks: SpeciesPick[], undo = false) =>
      fetch('/api/wildlife/approve', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ picks, undo }) }).then(okVoid),
    /** Never offered as this species again. */
    not: (picks: SpeciesPick[], undo = false) =>
      fetch('/api/wildlife/not', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ picks, undo }) }).then(okVoid),
    /** Photos you said are another species than their folder's, and where they would go. */
    moves: () => get<CullFileResult & { photo_ids: number[] }>('/api/wildlife/moves'),
  },
  photoTags: {
    add: (photoId: number, tagId: number) =>
      fetch(`/api/photos/${photoId}/tags/${tagId}`, { method: 'POST' }),
    remove: (photoId: number, tagId: number) =>
      fetch(`/api/photos/${photoId}/tags/${tagId}`, { method: 'DELETE' }).then(okVoid),
  },
  faces: {
    list: (params?: { photo_id?: number; person_tag_id?: number; status?: string; limit?: number; offset?: number }) =>
      get<FaceOut[]>('/api/faces/', params),
    unassignedCount: () => get<{ count: number }>('/api/faces/unassigned/count'),
    ignoredCount: () => get<{ count: number }>('/api/faces/ignored/count'),
    suggestionsPeople: () =>
      get<Array<{ person_id: number; person_name: string; count: number; suggested: number }>>('/api/faces/suggestions/people'),
    folders: () => get<Array<{ album: string; count: number; suggested: number }>>('/api/faces/folders'),
    /** One person's possible faces (0: Ignored), a folder's, or those the app named; none of these: every likely face. */
    review: (params: { person_tag_id?: number | null; album?: string | null; auto?: boolean; limit?: number }) =>
      get<ReviewAnswer<ReviewTile>>('/api/faces/review', params),
    /** These faces are not this person: never offered as them again. */
    notThem: (face_ids: string[], person_tag_id: number, undo = false) =>
      fetch('/api/faces/not-them', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ face_ids, person_tag_id, undo }) }).then(okVoid),
    recentAutoCount: () => get<{ count: number }>('/api/faces/recent-auto/count'),
    getSensitivity: () =>
      get<{ sensitivity: number; auto_confirm_thresh: number }>('/api/faces/sensitivity'),
    setSensitivity: (sensitivity: number) =>
      fetch('/api/faces/sensitivity', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sensitivity }) })
        .then(r => okJson<{ sensitivity: number; auto_confirm_thresh: number }>(r)),
    update: (faceId: string, body: { person_tag_id?: number | null; status?: string; region_name?: string }) =>
      fetch(`/api/faces/${faceId}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json() as Promise<FaceOut>),
    batchAssign: (body: { face_ids: string[]; person_tag_id: number | null; status?: string; by_app?: boolean }) =>
      fetch('/api/faces/batch-assign', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(okVoid),
    autoConfirmAll: () =>
      fetch('/api/faces/auto-confirm-all', { method: 'POST' }).then(r => r.json() as Promise<{ task_id: string; status: string }>),
    archiveLowQuality: () =>
      fetch('/api/faces/archive-low-quality', { method: 'POST' }).then(r => r.json() as Promise<{ archived: number; min_det_score: number; min_face_px: number }>),
    delete: (faceId: string) => fetch(`/api/faces/${faceId}`, { method: 'DELETE' }).then(okVoid),
    clustersRebuild: () => fetch('/api/faces/clusters/rebuild', { method: 'POST' }).then(r => okJson<{ clusters: number }>(r)),
    clusters: (params?: { offset?: number; limit?: number }) =>
      get<ClusterPage>('/api/faces/clusters', params),
    batchDelete: (face_ids: string[]) =>
      fetch('/api/faces/batch-delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(face_ids) }).then(okVoid),
    ignoreTiny: (max_size = 50) =>
      fetch(`/api/faces/ignore-tiny?max_size=${max_size}`, { method: 'POST' }).then(r => r.json() as Promise<{ ignored: number; max_size: number }>),
  },
  people: {
    list: (params?: { search?: string; limit?: number }) =>
      get<PersonOut[]>('/api/people', params),
    create: (name: string, parent_id?: number | null) =>
      fetch('/api/people', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, parent_id }) }).then(r => {
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        return r.json() as Promise<PersonOut>;
      }),
    rename: (id: number, name: string) =>
      fetch(`/api/people/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }) }).then(r => {
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        return r.json() as Promise<PersonOut>;
      }),
    delete: (id: number) => fetch(`/api/people/${id}`, { method: 'DELETE' }).then(r => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
    faces: (id: number, params?: { limit?: number; offset?: number; sort?: string; dir?: string }) =>
      get<FaceOut[]>(`/api/people/${id}/faces`, params),
    merge: (id: number, into_id: number) =>
      fetch(`/api/people/${id}/merge`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ into_id }) }).then(r => {
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        return r.json() as Promise<{ merged: number; into: string; face_count: number }>;
      }),
    split: (id: number, face_ids: string[], new_name?: string, into_id?: number) =>
      fetch(`/api/people/${id}/split`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ face_ids, new_name: new_name ?? null, into_id: into_id ?? null }) }).then(r => {
        if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
        return r.json() as Promise<{ split: number; into: string; target_id: number }>;
      }),
  },
  tagReview: {
    summary: () => get<TagReviewSummary>('/api/tag-review/summary'),
    tags: () => get<TagReviewTag[]>('/api/tag-review/tags'),
    tag: (id: number) => get<TagReviewDetail>(`/api/tag-review/tags/${id}`),
    photos: (id: number, params: { state: TagReviewState; sort?: string; limit?: number; offset?: number }) =>
      get<{ total: number; photos: TagReviewPhoto[] }>(`/api/tag-review/tags/${id}/photos`, params),
    decide: (id: number, body: { approve?: number[]; reject?: number[] }) =>
      fetch(`/api/tag-review/tags/${id}/decide`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<TagDecisionResult>(r)),
    train: (id: number) =>
      fetch(`/api/tag-review/tags/${id}/train`, { method: 'POST' })
        .then(r => okJson<{ suggestions: number; cv_agreement: number | null; cv_recall: number | null }>(r)),
    trainAll: (check = false) =>
      fetch('/api/tag-review/train-all', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ check }) })
        .then(r => okJson<{ task_id: string | null; tags: number; message: string }>(r)),
    findByName: (id: number) =>
      fetch(`/api/tag-review/tags/${id}/find-by-name`, { method: 'POST' })
        .then(r => okJson<{ suggestions: number; models: string[] }>(r)),
    check: (id: number, body: { state: 'suggested' | 'unverified' | 'approved'; limit?: number }) =>
      fetch(`/api/tag-review/tags/${id}/check`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<{ task_id: string | null; queued: number; message: string }>(r)),
    models: () => get<TagModelsInfo>('/api/tag-review/models'),
    unlinkSpecies: (id: number) =>
      fetch(`/api/tag-review/tags/${id}/species`, { method: 'DELETE' }).then(r => okJson<{ unlinked: number }>(r)),
    installModel: (key: string) =>
      fetch(`/api/tag-review/models/${key}/install`, { method: 'POST' }).then(r => okJson<{ task_id: string }>(r)),
    installText: (key: string) =>
      fetch(`/api/tag-review/models/${key}/text`, { method: 'POST' }).then(r => okJson<{ task_id: string }>(r)),
    removeModel: (key: string) =>
      fetch(`/api/tag-review/models/${key}`, { method: 'DELETE' }).then(r => okJson<{ removed: string }>(r)),
    setVision: (body: { model?: string; url?: string }) =>
      fetch('/api/tag-review/vision', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<VisionStatus>(r)),
  },
  outsideChanges: {
    list: (includeDismissed = false) =>
      get<{ changes: OutsideChange[] }>('/api/outside-changes', { include_dismissed: includeDismissed }),
    count: () => get<{ open: number }>('/api/outside-changes/count'),
    restore: (id: number) =>
      fetch(`/api/outside-changes/${id}/restore`, { method: 'POST' })
        .then(r => okJson<{ photo_id: number; restored: Record<string, unknown> }>(r)),
    dismiss: (body: { ids?: number[]; all?: boolean }) =>
      fetch('/api/outside-changes/dismiss', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
        .then(r => okJson<{ dismissed: number }>(r)),
    watchInterval: () => get<{ minutes: number }>('/api/outside-changes/watch-interval'),
    setWatchInterval: (minutes: number) =>
      fetch('/api/outside-changes/watch-interval', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ minutes }) })
        .then(r => okJson<{ minutes: number }>(r)),
  },
  sync: {
    writeMetadata: (body?: { dirty_only?: boolean; album_path?: string; photo_ids?: number[] }) =>
      fetch('/api/sync/write-metadata', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) }).then(r => r.json() as Promise<{ task_id: string | null; queued: number; message: string; scope?: string }>),
    refreshMetadata: (body?: { album_path?: string; photo_ids?: number[] }) =>
      fetch('/api/sync/refresh-metadata', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) }).then(r => r.json() as Promise<{ status: string; task_id: string | null; queued: number; message: string }>),
    status: () => get<{ file_newer_than_db: number[]; db_never_synced_to_file: number[] }>('/api/sync/status'),
    scanFaces: (body?: { album_path?: string; limit?: number }) =>
      fetch('/api/sync/scan-faces', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) }).then(r => r.json() as Promise<{ task_id: string | null; queued: number; message: string }>),
    tasks: () => get<{ tasks: BackgroundTask[] }>('/api/sync/tasks'),
    // One task, or null once the server no longer knows it. A page waiting on its own task asks
    // for just that one: the list above reads the last 200 rows of the table on every call.
    task: (id: string) => fetch(`/api/sync/tasks/${id}`).then(r => r.status === 404 ? null : okJson<BackgroundTask>(r)),
    cancelTask: (taskId: string) =>
      fetch(`/api/sync/tasks/${taskId}/cancel`, { method: 'POST' }).then(r => r.json() as Promise<{ cancelled: boolean }>),
    // Returns 409 when another file-mutating task is running, so this has to
    // check status — otherwise the refusal is parsed as a successful start and
    // the caller waits on a task_id that does not exist.
    libraryRoot: () => get<{ library_root: string }>('/api/sync/library-root'),
    scanLibrary: (body?: { custom_path?: string; limit?: number }) =>
      fetch('/api/sync/scan-library', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) })
        .then(r => okJson<{ status: string; task_id: string; message: string }>(r)),
    backfillThumbnails: () =>
      fetch('/api/sync/backfill-thumbnails', { method: 'POST' }).then(r => r.json() as Promise<{ task_id: string | null; queued: number; message: string }>),
    backfillCrops: () =>
      fetch('/api/sync/backfill-crops', { method: 'POST' }).then(r => r.json() as Promise<{ task_id: string | null; queued: number; message: string }>),
    rebuild: (steps: string[], album_path: string, redo_faces = false) =>
      fetch('/api/sync/rebuild', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ steps, album_path, redo_faces }) })
        .then(r => okJson<{ task_id: string; steps: string[] }>(r)),
    indexingThreads: () => get<{ threads: number; max: number }>('/api/sync/indexing-threads'),
    setIndexingThreads: (threads: number) =>
      fetch('/api/sync/indexing-threads', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ threads }) })
        .then(r => okJson<{ threads: number; max: number }>(r)),
    dbStats: () =>
      get<{
        db_size_bytes: number;
        dead_row_pct: number;
        tables: Array<{ table_name: string; live_rows: number; dead_rows: number; dead_pct: number; last_vacuum: string | null; total_size: number }>;
      }>('/api/sync/db-stats'),
    vacuumAnalyze: () =>
      fetch('/api/sync/vacuum-analyze', { method: 'POST' }).then(r => r.json() as Promise<{ task_id: string; status: string }>),
    reindex: () =>
      fetch('/api/sync/reindex', { method: 'POST' }).then(r => r.json() as Promise<{ task_id: string; status: string }>),
    rebuildIndexes: () =>
      fetch('/api/sync/rebuild-indexes', { method: 'POST' }).then(r => r.json() as Promise<{ status: string }>),
  },
  media: {
    original: (id: number) => `/media/original/${id}`,
    video: (id: number) => `/media/video/${id}`,
  },
  logs: {
    list: (params?: { level?: string; source?: string; q?: string; since?: string; before?: string; limit?: number; offset?: number }) =>
      get<{ items: LogEntry[]; limit: number; offset: number }>('/api/logs', params),
    count: (params?: { level?: string; source?: string; q?: string; since?: string; before?: string }) =>
      get<{ count: number }>('/api/logs/count', params),
    get: (id: number) => get<{ id: number; message: string; exc_info: string | null }>(`/api/logs/${id}`),
    levels: () => get<{ levels: Array<{ level_name: string; count: number }> }>('/api/logs/levels'),
    sources: () => get<{ sources: Array<{ source: string; count: number }> }>('/api/logs/sources'),
    clear: (params?: { level?: string; before?: string }) => {
      const qs = params ? '?' + new URLSearchParams(params as any).toString() : '';
      return fetch(`/api/logs${qs}`, { method: 'DELETE' }).then(r => r.json() as Promise<{ deleted: number }>);
    },
    sinkStats: () => get<{ queued: number; inserted_total: number; updated_total: number; dropped_total: number; last_flush_ms: number; running: boolean }>('/api/logs/sink-stats'),
  },
  geocode: {
    stats: () => get<{ with_gps: number; geocoded: number; pending: number }>('/api/geocode/stats'),
    run: (params?: { limit?: number; force?: boolean }) =>
      fetch('/api/geocode/run?' + new URLSearchParams(params as any ?? {}).toString(), { method: 'POST' })
        .then(r => { if (!r.ok) throw new Error(`${r.status}`); return r.json() as Promise<{ task_id: string; status: string }>; }),
  },
  dedup: {
    stats: () => get<{ hashed: number; unhashed: number; total: number; duplicate_groups: number; wasted_bytes: number; staging_folders: string[] }>('/api/dedup/stats'),
    visualCheck: (what: 'staging' | 'library') =>
      fetch(`/api/dedup/visual/check?what=${what}`, { method: 'POST' }).then(r => okJson<{ task_id: string }>(r)),
    visual: (view: CopyView) =>
      get<{ checked_at: string | null; checked: number; groups: CopyGroup[] }>('/api/dedup/visual', { view }),
    visualTrash: (view: CopyView, ids: number[]) =>
      fetch('/api/dedup/visual/trash', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ view, ids }) })
        .then(r => okJson<{ task_id: string }>(r)),
    computeHashes: (params?: { limit?: number }) =>
      fetch('/api/dedup/compute-hashes' + (params?.limit ? `?limit=${params.limit}` : ''), { method: 'POST' }).then(r => {
        if (!r.ok) throw new Error(`${r.status}`);
        return r.json() as Promise<{ task_id: string; status: string }>;
      }),
    groups: (params?: { page?: number; page_size?: number; min_count?: number }) =>
      get<{ total_groups: number; page: number; page_size: number; groups: Array<{ sha256: string; count: number; photos: Array<DedupPhoto> }> }>('/api/dedup/groups', params),
    autoCleanPreview: () => get<DedupAutoCleanPlan>('/api/dedup/auto-clean/preview'),
    autoCleanApply: () =>
      fetch('/api/dedup/auto-clean/apply', { method: 'POST' }).then(r => {
        if (!r.ok) throw new Error(`${r.status}`);
        return r.json() as Promise<{ task_id: string; status: string }>;
      }),
  },
  stacks: {
    list: (params?: { album_path?: string; limit?: number; offset?: number }) =>
      get<{ items: StackSummary[]; total: number }>('/api/stacks', params),
    tree: () => get<AlbumNode[]>('/api/stacks/tree'),
    get: (id: number) => get<StackDetail>(`/api/stacks/${id}`),
    detect: (album_path?: string) =>
      fetch(`/api/stacks/detect`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(album_path ? { album_path } : {}),
      }).then(r => { if (!r.ok) throw new Error(`${r.status}`); return r.json() as Promise<{ created: number; updated: number; removed: number }>; }),
    syncTags: (stackId: number) =>
      fetch(`/api/stacks/${stackId}/sync-tags`, { method: 'POST' })
        .then(r => { if (!r.ok) throw new Error(`${r.status}`); return r.json() as Promise<{ synced: number; errors: number; members: number }>; }),
  },
};

export interface LogEntry {
  id: number;
  ts: string;
  level: number;
  level_name: string;
  source: string;
  logger_name: string | null;
  message: string;
  file: string | null;
  line: number | null;
  func: string | null;
  exc_info: string | null;
  /** The list sends only the start of a long traceback; api.logs.get has all of it. */
  exc_truncated?: boolean;
  fingerprint: string;
  occurrences: number;
  last_seen_at: string;
}
