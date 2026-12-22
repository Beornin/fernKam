<script lang="ts">
	import { onMount, tick, untrack } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { ask, notify } from '$lib/dialog.svelte';
	import { page } from '$app/stores';
	import { goto } from '$app/navigation';
	import { api, type BurstInfo, type CullFileResult, type CullPhoto, type PhotoSummary } from '$lib/api';
	import CullSpeciesPanel from '$lib/components/CullSpeciesPanel.svelte';
	import PhotoGrid from '$lib/components/PhotoGrid.svelte';
	import ContextMenu from '$lib/components/ContextMenu.svelte';
	import FileMetadataDialog from '$lib/components/FileMetadataDialog.svelte';
	import PhotoLightbox from '$lib/components/PhotoLightbox.svelte';
	import AlbumsTab from '$lib/components/sidebar/AlbumsTab.svelte';
	import TagsTab from '$lib/components/sidebar/TagsTab.svelte';
	import TimelineTab from '$lib/components/sidebar/TimelineTab.svelte';
	import SearchTab from '$lib/components/sidebar/SearchTab.svelte';
	import PeopleTab from '$lib/components/sidebar/PeopleTab.svelte';
	import LabelsTab from '$lib/components/sidebar/LabelsTab.svelte';
	import MapView from '$lib/components/MapView.svelte';
	import { ChevronLeft, ChevronRight, ChevronDown, PanelLeftClose, PanelLeftOpen, PanelRightOpen, PanelRightClose, Clapperboard, Trash2, X, ZoomIn, ZoomOut, Maximize2, Map as MapIcon, Star, Loader, FolderOpen, Tag, Search, CalendarDays, Users, SlidersHorizontal } from '@lucide/svelte';
	import ThumbSlider from '$lib/components/ThumbSlider.svelte';
	import Latin from '$lib/components/Latin.svelte';
	import RightPanel from '$lib/components/RightPanel.svelte';
	import { statusCountStore, libraryVersionStore, thumbVersion, photosChanged, hiddenTypesStore, FILE_TYPES } from '$lib/stores';
	import { createLightboxNav } from '$lib/lightboxNav.svelte';
	import { inferTab, readListFilterParams, buildFilterUrl, type ShellTab } from '$lib/shellFilters';

	// Query params
	let albumPath = $derived($page.url.searchParams.get('album_path') ?? '');
	let tagIdParam = $derived(Number($page.url.searchParams.get('tag_id')) || undefined);
	let photoIdParam = $derived(Number($page.url.searchParams.get('photo_id')) || null);
	let referrer = $derived($page.url.searchParams.get('referrer') ?? null);
	let backUrl = $derived($page.url.searchParams.get('back') ?? null);
	let sort = $derived($page.url.searchParams.get('sort') ?? 'taken_at_desc');
	let activeTab = $derived<ShellTab>(inferTab($page.url.searchParams));
	const PAGE_SIZE = 500;   // photos per request as the grid scrolls (no page buttons)

	const TABS: Array<{ key: ShellTab; label: string; icon: typeof Tag }> = [
		{ key: 'albums', label: 'Albums', icon: FolderOpen },
		{ key: 'tags', label: 'Tags', icon: Tag },
		{ key: 'search', label: 'Search', icon: Search },
		{ key: 'timeline', label: 'Timeline', icon: CalendarDays },
		{ key: 'people', label: 'People', icon: Users },
		{ key: 'labels', label: 'Labels', icon: Star },
	];

	// Map replaces the center grid entirely (its own layout, no album/tag filters) —
	// a toolbar toggle rather than a sidebar tab, since it has no tree/list content.
	let mapMode = $derived($page.url.searchParams.get('view') === 'map');

	function toggleMapMode() {
		const u = new URL($page.url);
		if (mapMode) u.searchParams.delete('view');
		else u.searchParams.set('view', 'map');
		goto(u.toString());
	}

	// Photos state
	let photos = $state<PhotoSummary[]>([]);
	let total = $state(0);
	let loading = $state(false);
	let selectedIds = $state<Set<number>>(new Set());
	let batchDetecting = $state(false);
	let batchResult = $state<string | null>(null);
	let filterOpen = $state(false);
	// Below about 1100 px wide the sidebar starts folded (fernKam's smallest window is 900).
	let treeOpen = $state(window.innerWidth >= 1100);
	let rightPanelOpen = $state(false);
	let rightPanelPhotoId = $state<number | null>(null);
	// The right panel follows the photo you click (one selected); ticking more keeps the last one shown.
	$effect(() => { if (selectedIds.size === 1) rightPanelPhotoId = [...selectedIds][0]; });

	const lightbox = createLightboxNav();

	// One continuous list: the first PAGE_SIZE photos, then more (keyset cursor) as the grid
	// scrolls near the end. Aborts the in-flight request when filters/sort change again before
	// it resolves, so a slow earlier response can't land after a newer one and show stale photos.
	// The .catch() also stops a failed request from leaving the loading spinner stuck forever.
	let listAbort: AbortController | null = null;
	let listParams: Record<string, unknown> = {};
	let nextCursor: string | null = null;
	let loadingMore = false;

	async function fetchUpTo(params: Record<string, unknown>, want: number, signal: AbortSignal, cursor?: string) {
		let items: PhotoSummary[] = [], total = 0;
		do {
			const d = await api.photos.list({ ...params, page_size: Math.min(2000, want - items.length), cursor }, signal);
			items = items.concat(d.items); total = d.total; cursor = d.next_cursor ?? undefined;
		} while (cursor && items.length < want);
		return { items, total, cursor: cursor ?? null };
	}

	async function loadMore() {
		if (!nextCursor || loadingMore || loading || !listAbort) return;
		loadingMore = true;
		const signal = listAbort.signal;
		try {
			const d = await fetchUpTo(listParams, PAGE_SIZE, signal, nextCursor);
			if (signal.aborted) return;
			photos = photos.concat(d.items);
			total = d.total;
			nextCursor = d.cursor;
		} catch { /* aborted by a new list, or failed: the next scroll asks again */ }
		finally { loadingMore = false; }
	}

	$effect(() => {
		listAbort?.abort();
		const controller = new AbortController();
		listAbort = controller;
		void reloadTick; // bumped after "Reread metadata from file" and when the library changes
		const params = { ...readListFilterParams($page.url.searchParams), sort, hide_types: $hiddenTypesStore.join(',') || undefined };
		// The same list reloaded (the library changed) loads as far as you had scrolled, so you keep your place.
		const same = JSON.stringify(params) === JSON.stringify(untrack(() => listParams));
		const want = same ? Math.max(PAGE_SIZE, untrack(() => photos.length)) : PAGE_SIZE;
		listParams = params;

		loading = true;
		fetchUpTo(params, want, controller.signal).then(data => {
			if (controller.signal.aborted) return;
			photos = data.items;
			total = data.total;
			nextCursor = data.cursor;
			loading = false;
			statusCountStore.set(`${total.toLocaleString()} items`);

			if (photoIdParam) {
				lightbox.openById(photos, photoIdParam).then(() => {
					const u = new URL($page.url);
					u.searchParams.delete('photo_id');
					goto(u.toString(), { replaceState: true });
				});
			}
		}).catch((e: any) => {
			if (e?.name === 'AbortError' || controller.signal.aborted) return;
			loading = false;
			statusCountStore.set('Failed to load photos');
		});
	});

	function setParam(key: string, value: string | null) {
		const u = new URL($page.url);
		if (value) u.searchParams.set(key, value);
		else u.searchParams.delete(key);
		u.searchParams.delete('page');
		goto(u.toString());
	}

	function openPhoto(p: PhotoSummary) {
		lightbox.open(photos, p);
		rightPanelPhotoId = p.id;
		rightPanelOpen = true;
	}

	function closeLightbox() {
		lightbox.close();
		if (backUrl) goto(decodeURIComponent(backUrl));
		else if (referrer === 'review') goto('/review');
	}

	// The viewer steps past the last loaded photo too.
	$effect(() => { if (lightbox.selectedIdx >= 0 && lightbox.selectedIdx >= photos.length - 3) loadMore(); });

	async function runBatchDetect() {
		if (selectedIds.size === 0) return;
		batchDetecting = true;
		batchResult = null;
		try {
			const result = await api.photos.batchDetect(Array.from(selectedIds));
			batchResult = `Processed ${result.processed}, found ${result.faces_found} faces, ${result.suggested} identified${result.errors > 0 ? `, ${result.errors} errors` : ''}`;
			selectedIds = new Set();
		} catch {
			batchResult = 'Batch detect failed';
		} finally {
			batchDetecting = false;
		}
	}

	// ── Review Mode ──
	let reviewMode = $state(false);
	let reviewIdx = $state(0);
	let reviewPhotos = $state<PhotoSummary[]>([]);
	let reviewTrashedCount = $state(0);
	let reviewTrashing = $state(false);
	let reviewFit = $state(false); // true = scale to fit; otherwise reviewZoom applies
	// Continuous zoom. Culling wildlife means checking feather and eye detail,
	// which 100%-or-fit cannot express: 1:1 on an 8256px frame shows a corner,
	// fit shows a thumbnail, and the useful range is between them.
	let reviewZoom = $state(1);
	let reviewNatW = $state(0);
	const REVIEW_ZOOM_MIN = 0.05, REVIEW_ZOOM_MAX = 8;
	let reviewAdvance = $state(true); // move on after rating/rejecting

	// pan state
	let reviewScroll = $state<HTMLDivElement | undefined>(undefined);
	let panActive = $state(false);
	let panStartX = 0, panStartY = 0, panScrollX = 0, panScrollY = 0;

	// scroll preservation across navigation
	let savedScrollX = 0, savedScrollY = 0, restoreScroll = false;

	// filmstrip
	let filmstripEl = $state<HTMLDivElement | undefined>(undefined);

	$effect(() => {
		// auto-scroll filmstrip to keep active thumb centred
		const idx = reviewIdx;
		if (filmstripEl) {
			const thumb = filmstripEl.querySelector(`[data-fidx="${idx}"]`) as HTMLElement | null;
			if (thumb) thumb.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
		}
	});

	// Bursts: frames within a second of each other are one moment, shown
	// sharpest first. Fetched after Review opens, so a big shoot doesn't wait.
	let burstInfo = $state<Record<number, BurstInfo>>({});

	function enterReview() {
		if (photos.length === 0) return;
		reviewPhotos = [...photos];
		reviewIdx = 0;
		reviewTrashedCount = 0;
		reviewFit = true;
		reviewMode = true;
		burstInfo = {};
		api.photos.bursts(reviewPhotos.map(p => p.id)).then(({ bursts }) => {
			if (!reviewMode) return;
			const info: Record<number, BurstInfo> = {};
			for (const [id, b] of Object.entries(bursts)) info[Number(id)] = b;
			// Keep moments in their current order; within one, sharpest first.
			// The photo on screen stays on screen, unless the cull hasn't moved
			// yet: then it starts on the sharpest frame of the first moment.
			const cur = reviewIdx === 0 ? undefined : reviewPhotos[reviewIdx];
			const seen = new Set<number>(), out: PhotoSummary[] = [];
			for (const p of reviewPhotos) {
				const b = info[p.id];
				if (!b) { out.push(p); continue; }
				if (seen.has(b.burst)) continue;
				seen.add(b.burst);
				out.push(...reviewPhotos.filter(q => info[q.id]?.burst === b.burst).sort((x, y) => info[x.id].rank - info[y.id].rank));
			}
			burstInfo = info;
			reviewPhotos = out;
			reviewIdx = cur ? Math.max(0, out.indexOf(cur)) : 0;
		}).catch(e => notify(`Could not group bursts: ${e}`));
	}

	/** Which moment a frame belongs to: its burst, or itself. */
	const momentOf = (i: number) => {
		const p = reviewPhotos[i];
		return p ? (burstInfo[p.id]?.burst ?? -p.id) : 0;
	};

	/** Index of the first frame of the next (1) or previous (-1) moment. */
	function momentStart(from: number, dir: 1 | -1): number {
		const here = momentOf(from);
		let i = from;
		if (dir === 1) {
			while (i < reviewPhotos.length && momentOf(i) === here) i++;
			return i < reviewPhotos.length ? i : from;
		}
		while (i >= 0 && momentOf(i) === here) i--;        // leave this moment,
		if (i < 0) return from;
		const prev = momentOf(i);
		while (i > 0 && momentOf(i - 1) === prev) i--;     // then go to the start of the previous one
		return i;
	}

	function reviewJump(dir: 1 | -1) {
		const i = momentStart(reviewIdx, dir);
		if (i !== reviewIdx) { saveScroll(); reviewIdx = i; resetReviewView(); }
	}

	/** B: keep the frame on screen, reject the rest of its burst, go to the next moment. */
	function reviewKeepBest() {
		const cur = reviewPhotos[reviewIdx];
		const b = cur && burstInfo[cur.id];
		if (!b || b.focus_stack) {
			notify(b ? 'A focus stack is kept together; reject frames one by one with X.' : 'This photo is not part of a burst.');
			return;
		}
		const rest = reviewPhotos
			.filter(p => p.id !== cur.id && burstInfo[p.id]?.burst === b.burst && p.color_label !== 1)
			.map(p => p.id);
		if (rest.length) applyToPhotos(rest, { color_label: 1 }, `Kept 1, rejected ${rest.length} in the burst`);
		reviewJump(1);
	}

	function exitReview() {
		reviewMode = false;
		if (reviewTrashedCount > 0) {
			// Reload grid to reflect trashed photos
			photos = reviewPhotos;
		}
	}

	function resetReviewView() {
		reviewFit = true;   // every photo opens at fit
		reviewZoom = 1;
		reviewNatW = 0;
	}

	function reviewPrev() {
		if (reviewIdx > 0) { saveScroll(); reviewIdx--; resetReviewView(); }
	}

	function reviewNext() {
		if (reviewIdx < reviewPhotos.length - 1) { saveScroll(); reviewIdx++; resetReviewView(); }
	}

	function saveScroll() {
		if (reviewScroll) {
			savedScrollX = reviewScroll.scrollLeft;
			savedScrollY = reviewScroll.scrollTop;
			restoreScroll = true;
		}
	}

	// A 59 MB NEF takes ~12s to decode and send, during which the viewport was
	// plain black — the worst moment to accept a rating keystroke, because the
	// filename has already advanced to a photo you cannot see yet.
	let reviewLoadedId = $state<number | null>(null);
	let reviewFailedId = $state<number | null>(null);
	let reviewImgEl = $state<HTMLImageElement | undefined>(undefined);

	const reviewCur = $derived(reviewPhotos[reviewIdx]);

	// Every photo opens at fit, however you got to it: arrows, B, the
	// filmstrip, auto-advance, or the next photo sliding in after a trash.
	const reviewCurId = $derived(reviewCur?.id);
	$effect(() => {
		void reviewCurId;
		reviewFit = true;
		reviewZoom = 1;
	});
	const reviewFailed = $derived(
		reviewCur !== undefined && reviewFailedId === reviewCur.id
	);
	const reviewLoading = $derived(
		reviewMode && reviewCur !== undefined
		&& reviewCur.media_type !== 'video'
		&& reviewLoadedId !== reviewCur.id
		&& !reviewFailed
	);

	// The load event alone is not enough to decide "it is on screen":
	//  * a cached image can already be complete by the time the listener runs,
	//    so no event ever arrives — this is why fast-loading JPEGs, not slow
	//    RAWs, were the ones that stuck on "Decoding…";
	//  * a failed image fires `error`, never `load`.
	// Either way the old code waited forever with the verdict keys disabled.
	// Checking the element's own state after each src change covers both.
	$effect(() => {
		const cur = reviewPhotos[reviewIdx];
		const el = reviewImgEl;
		if (!cur || cur.media_type === 'video' || !el) return;
		if (el.complete && el.naturalWidth > 0) reviewLoadedId = cur.id;
	});

	function onImgLoad() {
		reviewLoadedId = reviewPhotos[reviewIdx]?.id ?? null;
		reviewNatW = reviewImgEl?.naturalWidth ?? 0;
		if (restoreScroll && reviewScroll) {
			reviewScroll.scrollLeft = savedScrollX;
			reviewScroll.scrollTop = savedScrollY;
			restoreScroll = false;
		}
	}

	async function reviewTrash() {
		if (reviewTrashing || reviewPhotos.length === 0) return;
		reviewTrashing = true;
		const photo = reviewPhotos[reviewIdx];
		try {
			await api.photos.trash(photo.id);
			reviewPhotos = reviewPhotos.filter((_, i) => i !== reviewIdx);
			reviewTrashedCount++;
			if (reviewIdx >= reviewPhotos.length && reviewIdx > 0) reviewIdx--;
		} catch (e) {
			notify(`Failed to trash: ${e}`);
		} finally {
			reviewTrashing = false;
		}
	}


	// ── Cull: species, To do, filing (api.cull) ──
	// The species tag decides the folder a photo files into, so it is picked here,
	// while the shoot is still in AA_RAW. Tags go on every version of the shot.
	let cullInfo = $state.raw<CullPhoto | null>(null);   // replaced whole, never mutated
	let cullInfoLoading = $state(false);
	const cullCache = new Map<number, CullPhoto>();
	// Photos marked To do, for the filmstrip's dot. Kept apart from cullCache, which every tag change empties.
	const todoIds = new SvelteSet<number>();
	function markTodo(ids: number[], on: boolean) { for (const id of ids) { if (on) todoIds.add(id); else todoIds.delete(id); } }
	let cullScope = $state<'photo' | 'burst' | 'kept'>('photo');
	// The species you picked lately, newest first (kept between culls); the first is key A.
	let cullRecent = $state<{ id: number; name: string }[]>(
		(() => { try { return JSON.parse(localStorage.getItem('fernkam-cull-recent') ?? '[]'); } catch { return []; } })());
	let showKeys = $state(false);   // the key legend, behind the ? button
	let cullSearchEl = $state<HTMLInputElement | undefined>(undefined);
	let cullPanel = $state(true);
	let cullFiling = $state(false);

	let cullTimer: ReturnType<typeof setTimeout>;
	$effect(() => {
		const id = reviewCurId;
		if (!reviewMode || id === undefined) { cullInfo = null; return; }
		const hit = cullCache.get(id);   // not cullInfo: reading what this effect writes would loop
		cullInfo = hit ?? null;
		clearTimeout(cullTimer);
		if (!hit) cullTimer = setTimeout(() => loadCullInfo(id), 150);   // arrowing fast fetches only where you stop
	});

	async function loadCullInfo(id: number) {
		cullInfoLoading = true;
		try {
			const r = await api.cull.photo(id);
			cullCache.set(id, r);
			markTodo([id], r.todo);
			if (reviewCurId === id) cullInfo = r;
		} catch { /* the panel just shows nothing for this photo */ }
		finally { cullInfoLoading = false; }
	}

	function forget(ids: number[]) { for (const id of ids) cullCache.delete(id); photosChanged(ids); }

	/** The photos a species pick applies to: this one, its burst, or everything not rejected. */
	function cullScopeIds(): number[] {
		const cur = reviewPhotos[reviewIdx];
		if (!cur) return [];
		const kept = (p: PhotoSummary) => p.color_label !== 1;
		if (cullScope === 'kept') return reviewPhotos.filter(kept).map(p => p.id);
		const b = burstInfo[cur.id];
		if (cullScope === 'burst' && b) return reviewPhotos.filter(p => burstInfo[p.id]?.burst === b.burst && kept(p)).map(p => p.id);
		return [cur.id];
	}

	async function cullApplySpecies(tag: { id: number; name: string }) {
		const ids = cullScopeIds();
		if (!ids.length) return;
		if (ids.length > 1 && cullScope === 'kept'
			&& !(await ask(`Tag all ${ids.length} kept photos here as ${tag.name}?`, 'default'))) return;
		try {
			forget((await api.cull.tag({ photo_ids: ids, tag_id: tag.id, on: true })).photos);
			cullRecent = [tag, ...cullRecent.filter(r => r.id !== tag.id)].slice(0, 6);
			localStorage.setItem('fernkam-cull-recent', JSON.stringify(cullRecent));
			flashGridMsg(`${tag.name} — ${ids.length} photo${ids.length === 1 ? '' : 's'}`);
			const cur = reviewCurId;
			if (cur !== undefined) await loadCullInfo(cur);
			if (cullScope === 'photo' && reviewAdvance) reviewNext();
		} catch (e) {
			notify(`Could not tag: ${e instanceof Error ? e.message : e}`);
		}
	}

	async function cullRemoveSpecies(tagId: number) {
		const cur = reviewPhotos[reviewIdx];
		if (!cur) return;
		try {
			forget((await api.cull.tag({ photo_ids: [cur.id], tag_id: tagId, on: false })).photos);
			await loadCullInfo(cur.id);
		} catch (e) {
			notify(`Could not remove the tag: ${e instanceof Error ? e.message : e}`);
		}
	}

	async function cullToggleTodo() {
		const cur = reviewPhotos[reviewIdx];
		if (!cur) return;
		const on = !(cullInfo?.todo ?? false);
		try {
			const done = (await api.cull.tag({ photo_ids: [cur.id], on })).photos;   // the photo and the other versions of its shot
			forget(done); markTodo(done, on);
			if (cullInfo && reviewCurId === cur.id) { cullInfo = { ...cullInfo, todo: on }; cullCache.set(cur.id, cullInfo); }
			flashGridMsg(on ? 'To do — come back to it' : 'To do cleared');
		} catch (e) {
			notify(`Could not set To do: ${e instanceof Error ? e.message : e}`);
		}
	}

	function skippedText(plan: CullFileResult) {
		const n = plan.skipped.length;
		return n ? `\n\n${n} not filed: ${[...new Set(plan.skipped.map(s => s.why))].join('; ')}.` : '';
	}

	/** Preview, confirm, then move photos (with their RAW, DNG and JPG) into their species folders. */
	async function fileToSpecies(ids: number[]) {
		if (!ids.length || cullFiling) return;
		cullFiling = true;
		try {
			const plan = await api.cull.file(ids, true);
			if (!plan.to_file) { notify(`Nothing to file.${skippedText(plan)}`); return; }
			const where = Object.entries(plan.folders).map(([f, n]) => `${n} → ${f}`).join('\n');
			const fresh = plan.new_folders.length ? `\n\nNew folder${plan.new_folders.length === 1 ? '' : 's'}: ${plan.new_folders.join(', ')}` : '';
			if (!(await ask(`File ${plan.to_file} photo${plan.to_file === 1 ? '' : 's'}, each with its RAW, DNG and JPG?\n\n${where}${fresh}${skippedText(plan)}`, 'default'))) return;
			const done = await api.cull.file(ids, false);
			const gone = new Set(done.moved_ids ?? []);
			reviewPhotos = reviewPhotos.filter(p => !gone.has(p.id));
			photos = photos.filter(p => !gone.has(p.id));
			reviewIdx = Math.min(reviewIdx, Math.max(0, reviewPhotos.length - 1));
			selectedIds = new Set([...selectedIds].filter(id => !gone.has(id)));
			if (done.errors?.length) notify(`${done.filed?.length ?? 0} filed; ${done.errors.length} could not be moved:\n${done.errors.slice(0, 5).join('\n')}`);
			else flashGridMsg(`${done.filed?.length ?? 0} filed into species folders`);
		} catch (e) {
			notify(`Could not file: ${e instanceof Error ? e.message : e}`);
		} finally {
			cullFiling = false;
		}
	}

	async function openInEditor(id: number) {
		try {
			const r = await api.cull.edit(id);
			flashGridMsg(`Opening ${r.opened.split(/[\\/]/).pop()}`);
		} catch (e) {
			notify(`Could not open the editor: ${e instanceof Error ? e.message : e}`);
		}
	}

	function reviewRate(n: number) {
		const cur = reviewPhotos[reviewIdx];
		if (!cur || reviewLoading) return;
		applyToPhotos([cur.id], { rating: n }, n === 0 ? 'Rating cleared' : `${n} star${n === 1 ? '' : 's'}`);
		if (n > 0 && reviewAdvance) reviewNext();
	}

	function reviewToggleReject() {
		const cur = reviewPhotos[reviewIdx];
		if (!cur || reviewLoading) return;
		// Toggle, so a mis-press is undone by pressing the same thing again.
		const next = cur.color_label === 1 ? 0 : 1;
		applyToPhotos([cur.id], { color_label: next }, next === 1 ? 'Rejected (red)' : 'Reject removed');
		if (next === 1 && reviewAdvance) reviewNext();
	}

	function onReviewKey(e: KeyboardEvent) {
		if (!reviewMode) return;
		// Typing a species name must not rate, reject or trash the photo.
		const t = e.target as HTMLElement | null;
		if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) {
			if (e.key === 'Escape') t.blur();
			return;
		}
		if (e.key === 'ArrowLeft' && e.shiftKey) { e.preventDefault(); reviewJump(-1); }
		else if (e.key === 'ArrowRight' && e.shiftKey) { e.preventDefault(); reviewJump(1); }
		else if (e.key === 'ArrowLeft') { e.preventDefault(); reviewPrev(); }
		else if (e.key === 'ArrowRight') { e.preventDefault(); reviewNext(); }
		else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); reviewTrash(); }
		else if (e.key === 'Escape') exitReview();
		else if (e.key === 'f' || e.key === 'F') { reviewFit = !reviewFit; reviewZoom = 1; }
		else if (!e.ctrlKey && !e.metaKey && !e.altKey) {
			// Same cull keys as the grid, acting on the photo on screen. Review
			// mode could previously only trash, so marking a keeper meant
			// leaving it — which is why culling here never happened.
			if (!reviewPhotos[reviewIdx]) return;
			if (e.key >= '1' && e.key <= '5') { e.preventDefault(); reviewRate(Number(e.key)); }
			else if (e.key === '0') { e.preventDefault(); reviewRate(0); }
			else if (e.key === 'x' || e.key === 'X') { e.preventDefault(); reviewToggleReject(); }
			else if (e.key === 'b' || e.key === 'B') { e.preventDefault(); reviewKeepBest(); }
			else if (e.key === 't' || e.key === 'T') { e.preventDefault(); cullToggleTodo(); }
			else if (e.key === 's' || e.key === 'S') { e.preventDefault(); cullPanel = true; tick().then(() => cullSearchEl?.focus()); }
			else if ((e.key === 'a' || e.key === 'A') && cullRecent[0]) { e.preventDefault(); cullApplySpecies(cullRecent[0]); }
			else if (e.key === 'e' || e.key === 'E') { e.preventDefault(); openInEditor(reviewPhotos[reviewIdx].id); }
			else if (e.key === 'Enter' && t?.tagName !== 'BUTTON' && cullInfo?.suggestions[0] && !reviewLoading) { e.preventDefault(); cullApplySpecies(cullInfo.suggestions[0]); }
			else if (e.key === '?') { e.preventDefault(); showKeys = !showKeys; }
		}
	}



	// ── Resizable sidebar ───────────────────────────────────────────────────
	// Scientific-name tags ("Scientific_Names.Haemorhous_mexicanus") do not fit
	// in 220px, and the tree is the main way to navigate them.
	const SIDEBAR_MIN = 160, SIDEBAR_MAX = 560, SIDEBAR_DEFAULT = 220;
	let sidebarW = $state(SIDEBAR_DEFAULT);
	let resizing = $state(false);

	onMount(() => {
		// Per-viewer preference, so localStorage is the right home for it.
		try {
			const saved = Number(localStorage.getItem('fk.sidebarWidth'));
			if (saved >= SIDEBAR_MIN && saved <= SIDEBAR_MAX) sidebarW = saved;
		} catch { /* private window or blocked storage — the default is fine */ }
	});

	function persistSidebar() {
		try { localStorage.setItem('fk.sidebarWidth', String(sidebarW)); } catch { /* ignore */ }
	}

	function startResize(e: PointerEvent) {
		e.preventDefault();
		resizing = true;
		const startX = e.clientX;
		const startW = sidebarW;
		const move = (ev: PointerEvent) => {
			sidebarW = Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, startW + ev.clientX - startX));
		};
		const stop = () => {
			resizing = false;
			window.removeEventListener('pointermove', move);
			window.removeEventListener('pointerup', stop);
			persistSidebar();
		};
		window.addEventListener('pointermove', move);
		window.addEventListener('pointerup', stop);
	}

	function resizeKey(e: KeyboardEvent) {
		// Keyboard-reachable too — a bare drag handle is unusable without a mouse.
		const step = e.shiftKey ? 40 : 10;
		if (e.key === 'ArrowLeft') sidebarW = Math.max(SIDEBAR_MIN, sidebarW - step);
		else if (e.key === 'ArrowRight') sidebarW = Math.min(SIDEBAR_MAX, sidebarW + step);
		else if (e.key === 'Home') sidebarW = SIDEBAR_DEFAULT;
		else return;
		e.preventDefault();
		persistSidebar();
	}

	// ── Right-click menu (Roadmap 5.2) ──────────────────────────────────────
	const menuItem = 'w-full text-left px-3 py-1.5 text-xs text-zinc-200 hover:bg-zinc-800 transition-colors';
	let menu = $state<{ x: number; y: number; photo: PhotoSummary } | null>(null);
	const menuCount = $derived(selectedIds.size || (menu ? 1 : 0));

	function openMenu(photo: PhotoSummary, e: MouseEvent) {
		menu = { x: e.clientX, y: e.clientY, photo };
	}

	async function menuRate(n: number) {
		const m = menu; menu = null;
		if (!m) return;
		await applyToSelection({ rating: n }, n === 0 ? 'Rating cleared' : `${n} star${n === 1 ? '' : 's'}`);
	}

	async function menuReject() {
		menu = null;
		await applyToSelection({ color_label: 1 }, 'Rejected (red)');
	}

	/** Exactly the clicked (or selected) files to the Recycle Bin, after asking: a NEF or JPG of
	 *  the same shot stays. The same trash as Cull's Del key. */
	async function menuTrash() {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		const names = photos.filter(p => ids.includes(p.id)).map(p => p.filename);
		const what = ids.length === 1 ? (names[0] ?? 'this photo') : `${ids.length} photos`;
		const list = ids.length > 1 ? `\n\n${names.slice(0, 8).join('\n')}${names.length > 8 ? '\n…' : ''}` : '';
		if (!(await ask(`Move ${what} to the Recycle Bin?${list}\n\nOnly ${ids.length === 1 ? 'this file' : 'these files'}: another version of the same shot (its NEF or JPG) stays. You can restore from the Recycle Bin.`))) return;
		const gone = new Set<number>(), failed: string[] = [];
		for (const id of ids) {
			try {
				await api.photos.trash(id);
				gone.add(id);
			} catch (e) {
				failed.push(`${photos.find(p => p.id === id)?.filename ?? id}: ${e instanceof Error ? e.message : e}`);
			}
		}
		photos = photos.filter(p => !gone.has(p.id));
		selectedIds = new Set([...selectedIds].filter(id => !gone.has(id)));
		total = Math.max(0, total - gone.size);
		if (failed.length) notify(`${gone.size} moved to the Recycle Bin; ${failed.length} could not be:\n${failed.slice(0, 5).join('\n')}`);
		else flashGridMsg(`${gone.size} moved to the Recycle Bin`);
	}

	async function menuReveal() {
		const m = menu; menu = null;
		if (!m) return;
		try {
			const r = await fetch(`/api/photos/${m.photo.id}/reveal`, { method: 'POST' });
			if (!r.ok) notify(`Could not reveal file: ${(await r.json()).detail ?? r.status}`);
		} catch (e) {
			notify(`Could not reveal file: ${e}`);
		}
	}

	async function menuTodo(on: boolean) {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		try {
			const done = (await api.cull.tag({ photo_ids: ids, on })).photos;
			forget(done); markTodo(done, on);
			flashGridMsg(`${on ? 'To do' : 'To do cleared'} — ${ids.length} photo${ids.length === 1 ? '' : 's'}`);
		} catch (e) {
			notify(`Could not set To do: ${e instanceof Error ? e.message : e}`);
		}
	}

	function menuFile() {
		const m = menu; menu = null;
		if (m) fileToSpecies(selectedIds.size ? [...selectedIds] : [m.photo.id]);
	}

	function menuEdit() {
		const m = menu; menu = null;
		if (m) openInEditor(m.photo.id);
	}

	/** Export for Web on exactly the pictures clicked or selected: copies in the export folder, to
	 *  upload to Flickr by hand, and each one marked as on Flickr. Nothing is uploaded. */
	async function menuExport() {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		flashGridMsg(`Exporting ${ids.length} for Flickr…`);
		try {
			const r = await api.cull.export(ids);
			photosChanged(ids);
			const lines = [];
			if (r.saved.length) lines.push(`Saved ${r.saved.length} cop${r.saved.length === 1 ? 'y' : 'ies'} to ${r.folder}:\n${r.saved.slice(0, 8).join('\n')}${r.saved.length > 8 ? '\n…' : ''}`);
			if (r.tags.length) lines.push(`Tagged ${r.tags.join(' / ')}`);
			if (r.skipped.length) lines.push(`Not exported:\n${r.skipped.slice(0, 8).join('\n')}`);
			if (r.on_flickr.length) lines.push(`Already on Flickr: ${r.on_flickr.join(', ')}`);
			notify(lines.join('\n\n') || 'Nothing to export.');
		} catch (e) {
			notify(`Could not export: ${e instanceof Error ? e.message : e}`);
		}
	}

	async function menuFlickrMark(on: boolean) {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		try {
			const r = await api.cull.flickrMark(ids, on);
			photosChanged(r.photos);
			flashGridMsg(`${on ? `${r.tags.join(' / ')} added` : 'Flickr tag removed'} — ${r.photos.length} photo${r.photos.length === 1 ? '' : 's'}`);
		} catch (e) {
			notify(`Could not mark: ${e instanceof Error ? e.message : e}`);
		}
	}

	/** Smaller full-resolution copies of exactly the pictures clicked or selected, for sharing. */
	async function menuShare() {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		flashGridMsg(`Making ${ids.length} smaller cop${ids.length === 1 ? 'y' : 'ies'}…`);
		try {
			const r = await api.cull.share(ids);
			const mb = (n: number) => `${Math.round(n / 1048576).toLocaleString()} MB`;
			const lines = [];
			if (r.saved.length) lines.push(`Saved ${r.saved.length} cop${r.saved.length === 1 ? 'y' : 'ies'} at full size, ${mb(r.before)} → ${mb(r.after)}, to ${r.folder}`);
			if (r.skipped.length) lines.push(`Not copied:\n${r.skipped.slice(0, 8).join('\n')}`);
			notify(lines.join('\n\n') || 'Nothing to copy.');
		} catch (e) {
			notify(`Could not make copies: ${e instanceof Error ? e.message : e}`);
		}
	}

	// Rotate or flip the selection (or the photo right-clicked): written as the
	// orientation tag, so the pixels are never re-encoded.
	async function menuOrient(op: 'left' | 'right' | '180' | 'flip_h' | 'flip_v') {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		try {
			const r = await api.photos.orient(ids, op);
			thumbVersion.update(v => { for (const id of r.ids) v[id] = (v[id] ?? 0) + 1; return v; });
			photosChanged(r.ids);
			if (r.errors.length) notify(`${r.turned} turned; ${r.errors.length} could not be: ${r.errors[0]}`);
			else flashGridMsg(`${r.turned} ${op.startsWith('flip') ? 'flipped' : 'rotated'}`);
		} catch (e) {
			notify(`Could not rotate: ${e instanceof Error ? e.message : e}`);
		}
	}

	let fileMetaIds = $state<number[] | null>(null);
	function menuFileMeta() {
		const m = menu; menu = null;
		if (m) fileMetaIds = selectedIds.size ? [...selectedIds] : [m.photo.id];
	}

	function menuOpen() {
		const m = menu; menu = null;
		if (m) openPhoto(m.photo);
	}

	function menuSimilar() {
		const m = menu; menu = null;
		if (m) goto(`/discover?similar=${m.photo.id}`);
	}

	// digiKam's "Reread Metadata From File" / "Write Metadata to File", on the
	// selection (or the photo right-clicked when nothing is selected).
	let reloadTick = $state(0);

	// Reload the grid when a scan changes the library (a new folder, photos
	// added by the watcher), not on the first reading of the version.
	let libraryVersionSeen: number | null = null;
	$effect(() => {
		const v = $libraryVersionStore;
		if (v === null) return;
		if (libraryVersionSeen !== null && v !== libraryVersionSeen) reloadTick++;
		libraryVersionSeen = v;
	});

	async function waitForTask(taskId: string): Promise<{ status: string; message: string }> {
		for (;;) {
			await new Promise(r => setTimeout(r, 800));
			const t = await api.sync.task(taskId);
			if (t && t.status !== 'running') return t;
		}
	}

	async function menuFileSync(direction: 'reread' | 'write') {
		const m = menu; menu = null;
		if (!m) return;
		const ids = selectedIds.size ? [...selectedIds] : [m.photo.id];
		const n = `${ids.length} photo${ids.length === 1 ? '' : 's'}`;
		try {
			const r = direction === 'reread'
				? await api.sync.refreshMetadata({ photo_ids: ids })
				: await api.sync.writeMetadata({ photo_ids: ids });
			if (!r.task_id) { flashGridMsg(r.message); return; }
			flashGridMsg(direction === 'reread' ? `Rereading ${n} from file…` : `Writing ${n} to file…`);
			const done = await waitForTask(r.task_id);
			// Failures deserve a dialog; a clean run just flashes.
			const problem = done.status !== 'completed' || /could not be written|[1-9]\d* errors?/.test(done.message);
			if (problem) notify(done.message);
			else flashGridMsg(done.message);
			if (direction === 'reread') reloadTick++;
		} catch (e) {
			notify(`${direction === 'reread' ? 'Reread' : 'Write'} failed: ${e}`);
		}
	}

	// ── Grid cull loop (Roadmap 4.1) ────────────────────────────────────────
	// Only 73 of 116k photos were ever rated, because rating required opening a
	// photo and clicking. digiKam's loop is: arrow through, press 1-5, press X.
	let gridKeyMsg = $state<string | null>(null);
	let gridKeyTimer: ReturnType<typeof setTimeout>;

	function flashGridMsg(text: string) {
		gridKeyMsg = text;
		clearTimeout(gridKeyTimer);
		gridKeyTimer = setTimeout(() => { gridKeyMsg = null; }, 1800);
	}

	async function applyToPhotos(
		ids: number[],
		fields: { rating?: number; color_label?: number },
		label: string,
	) {
		if (ids.length === 0) return;
		// Optimistic: both the grid and the review filmstrip re-render
		// immediately, the write follows. Same photo objects back both views.
		const touched = new Set(ids);
		for (const list of [photos, reviewPhotos]) {
			for (const p of list) {
				if (!touched.has(p.id)) continue;
				if (fields.rating !== undefined) p.rating = fields.rating;
				if (fields.color_label !== undefined) p.color_label = fields.color_label;
			}
		}
		photos = [...photos];
		reviewPhotos = [...reviewPhotos];
		flashGridMsg(`${label} — ${ids.length} photo${ids.length === 1 ? '' : 's'}`);
		try {
			await api.photos.batchEdit(ids, fields);
			photosChanged(ids);
		} catch (e) {
			flashGridMsg(`Failed: ${e}`);
		}
	}

	const applyToSelection = (fields: { rating?: number; color_label?: number }, label: string) =>
		applyToPhotos([...selectedIds], fields, label);

	function onGridKey(e: KeyboardEvent) {
		if (reviewMode || mapMode || lightbox.selectedId !== null) return;
		// Never hijack typing in the search box or any other field.
		const t = e.target as HTMLElement | null;
		if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;

		if ((e.ctrlKey || e.metaKey) && (e.key === 'a' || e.key === 'A')) {
			e.preventDefault();
			selectedIds = new Set(photos.map(p => p.id));
			flashGridMsg(`Selected ${photos.length}${photos.length < total ? ` (loaded so far of ${total.toLocaleString()}; scroll on for more)` : ''}`);
			return;
		}
		if (e.ctrlKey || e.metaKey || e.altKey) return;

		if (e.key === 'Escape' && selectedIds.size > 0) {
			selectedIds = new Set();
			return;
		}
		if (selectedIds.size === 0) return;

		if (e.key >= '1' && e.key <= '5') {
			e.preventDefault();
			applyToSelection({ rating: Number(e.key) }, `${e.key} star${e.key === '1' ? '' : 's'}`);
		} else if (e.key === '0') {
			e.preventDefault();
			applyToSelection({ rating: 0 }, 'Rating cleared');
		} else if (e.key === 'x' || e.key === 'X') {
			// digiKam's reject. fernKam has no pick-label column, so red is the
			// reject marker — it is already the first colour label everywhere.
			e.preventDefault();
			applyToSelection({ color_label: 1 }, 'Rejected (red)');
		} else if (e.key === 'u' || e.key === 'U') {
			e.preventDefault();
			applyToSelection({ color_label: 0 }, 'Label cleared');
		}
	}


	/** Zoom to `next`, keeping the image pixel under (clientX, clientY) put.
	 * Without the anchoring every step lands top-left, which on an 8256px frame
	 * throws away whatever you were looking at. From fit, the letterbox around
	 * the photo is accounted for. */
	function zoomAt(next: number, clientX: number, clientY: number) {
		const el = reviewScroll, img = reviewImgEl;
		if (!el || !img || !reviewNatW || !img.naturalHeight) return;
		const r = el.getBoundingClientRect();
		const px = clientX - r.left, py = clientY - r.top;
		let ix: number, iy: number;   // image pixel under the cursor now
		if (reviewFit) {
			const fz = fittedZoom();
			ix = (px - (el.clientWidth - reviewNatW * fz) / 2) / fz;
			iy = (py - (el.clientHeight - img.naturalHeight * fz) / 2) / fz;
		} else {
			ix = (el.scrollLeft + px) / reviewZoom;
			iy = (el.scrollTop + py) / reviewZoom;
		}
		ix = Math.min(Math.max(ix, 0), reviewNatW);
		iy = Math.min(Math.max(iy, 0), img.naturalHeight);
		reviewFit = false;
		reviewZoom = next;
		// After Svelte has resized the image (not requestAnimationFrame, which
		// never fires while the window is covered).
		tick().then(() => {
			el.scrollLeft = ix * next - px;
			el.scrollTop = iy * next - py;
		});
	}

	function reviewWheel(e: WheelEvent) {
		if (!reviewScroll) return;
		e.preventDefault();
		const before = reviewFit ? fittedZoom() : reviewZoom;
		const next = Math.min(REVIEW_ZOOM_MAX, Math.max(REVIEW_ZOOM_MIN,
			before * (e.deltaY < 0 ? 1.15 : 1 / 1.15)));
		if (next !== before) zoomAt(next, e.clientX, e.clientY);
	}

	// Culling zoom: each photo opens at fit. Double-click goes to 75% at that
	// spot, a click there goes on to 100%, and double-clicking a zoomed photo
	// returns to fit. A click that ends a drag-to-pan doesn't count.
	let downX = 0, downY = 0;
	function reviewClick(e: MouseEvent) {
		if (e.detail !== 1 || Math.hypot(e.clientX - downX, e.clientY - downY) > 4) return;
		if (!reviewFit && reviewZoom < 1) zoomAt(1, e.clientX, e.clientY);
	}
	function reviewDblClick(e: MouseEvent) {
		if (reviewFit) zoomAt(0.75, e.clientX, e.clientY);
		else { reviewFit = true; reviewZoom = 1; }
	}

	/** The zoom that would fit the current photo in the viewport. */
	function fittedZoom(): number {
		if (!reviewScroll || !reviewNatW || !reviewImgEl?.naturalHeight) return 1;
		return Math.min(
			reviewScroll.clientWidth / reviewNatW,
			reviewScroll.clientHeight / reviewImgEl.naturalHeight,
		);
	}

	function panStart(e: MouseEvent) {
		downX = e.clientX;
		downY = e.clientY;
		// Panning depends on whether the image overflows, not on which mode we
		// are in — a wheel-zoomed image is pannable even though reviewFit is off.
		if (!reviewScroll) return;
		const overflows = reviewScroll.scrollWidth > reviewScroll.clientWidth
			|| reviewScroll.scrollHeight > reviewScroll.clientHeight;
		if (!overflows) return;
		panActive = true;
		panStartX = e.clientX;
		panStartY = e.clientY;
		panScrollX = reviewScroll?.scrollLeft ?? 0;
		panScrollY = reviewScroll?.scrollTop ?? 0;
		e.preventDefault();
	}

	function panMove(e: MouseEvent) {
		if (!panActive || !reviewScroll) return;
		reviewScroll.scrollLeft = panScrollX - (e.clientX - panStartX);
		reviewScroll.scrollTop = panScrollY - (e.clientY - panStartY);
	}

	function panEnd() { panActive = false; }

	// Breadcrumb from albumPath (Albums tab only)
	function breadcrumbParts(path: string): Array<{label: string, path: string}> {
		if (!path) return [];
		const parts = path.split('/').filter(Boolean);
		return parts.map((p, i) => ({
			label: p,
			path: '/' + parts.slice(0, i + 1).join('/'),
		}));
	}

	function selectAlbumFromBreadcrumb(path: string) {
		goto(buildFilterUrl($page.url, 'albums', { album_path: path || undefined }));
	}
</script>

<div class="flex h-full overflow-hidden">
	<!-- Tab content panel -->
	{#if treeOpen}
		<aside
			style="width:{sidebarW}px"
			class="relative shrink-0 border-r border-zinc-800 bg-zinc-900 flex flex-col overflow-hidden"
		>
			<!-- The six tabs of the Library, one click each (they used to be six icons in the rail) -->
			<div class="flex items-center gap-0.5 px-1.5 py-1.5 border-b border-zinc-800 shrink-0">
				{#each TABS as tab (tab.key)}
					{@const Icon = tab.icon}
					<a href="/photos?tab={tab.key}" title={tab.label} aria-label={tab.label}
						class="flex-1 min-w-0 h-7 flex items-center justify-center rounded-md transition-colors
							{activeTab === tab.key ? 'bg-amber-500/20 text-amber-400' : 'text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800'}">
						<Icon size={15} />
					</a>
				{/each}
				<button onclick={() => treeOpen = false} class="ml-1 p-1 shrink-0 text-zinc-500 hover:text-zinc-200 transition-colors" title="Hide panel">
					<PanelLeftClose size={14} />
				</button>
			</div>
			<div class="px-3 pt-2 pb-1 text-xs font-semibold text-zinc-300 shrink-0">{TABS.find(t => t.key === activeTab)?.label}</div>
			{#if activeTab === 'albums'}
				<AlbumsTab />
			{:else if activeTab === 'tags'}
				<TagsTab />
			{:else if activeTab === 'timeline'}
				<TimelineTab />
			{:else if activeTab === 'search'}
				<SearchTab />
			{:else if activeTab === 'people'}
				<PeopleTab />
			{:else if activeTab === 'labels'}
				<LabelsTab />
			{:else}
				<div class="flex-1 flex items-center justify-center text-xs text-zinc-600 text-center px-4">
					{TABS.find(t => t.key === activeTab)?.label} tab coming soon
				</div>
			{/if}
			<!-- Drag handle: 5px hit area, 1px visual, so it is grabbable without
			     stealing width from the panel. -->
			<button
				type="button"
				aria-label="Resize sidebar (arrow keys, or drag)"
				title="Drag to resize · double-click to reset"
				onpointerdown={startResize}
				ondblclick={() => { sidebarW = SIDEBAR_DEFAULT; persistSidebar(); }}
				onkeydown={resizeKey}
				class="absolute top-0 right-0 h-full w-[5px] cursor-col-resize z-10
					hover:bg-amber-600/60 focus:bg-amber-600/60 focus:outline-none transition-colors
					{resizing ? 'bg-amber-600/80' : ''}"
			></button>
		</aside>
	{/if}

	<!-- Main area + right panel -->
	<div class="flex flex-1 overflow-hidden">
	<!-- Center column -->
	<div class="flex flex-col flex-1 overflow-hidden">
		<!-- Toolbar: where you are on the left, how you look at it on the right -->
		<div class="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 py-2 border-b border-zinc-800 bg-zinc-900/50 shrink-0">
			{#if !treeOpen}
				<button onclick={() => treeOpen = true} class="text-zinc-500 hover:text-zinc-200 transition-colors mr-1" title="Show sidebar">
					<PanelLeftOpen size={14} />
				</button>
			{/if}
			<!-- Breadcrumb (Albums tab). It clips instead of printing over the count when the window is narrow. -->
			{#if activeTab === 'albums'}
				<div class="flex items-center gap-1 text-xs text-zinc-300 flex-1 min-w-[7rem] overflow-hidden">
					<button class="hover:text-zinc-100 transition-colors shrink-0" onclick={() => selectAlbumFromBreadcrumb('')}>Albums</button>
					{#each breadcrumbParts(albumPath) as crumb, i}
						<span class="text-zinc-600 shrink-0">/</span>
						<button
							class="hover:text-zinc-100 transition-colors truncate {i === breadcrumbParts(albumPath).length - 1 ? 'text-amber-400' : ''}"
							onclick={() => selectAlbumFromBreadcrumb(crumb.path)}
						><Latin name={crumb.label} /></button>
					{/each}
				</div>
			{:else}
				<div class="flex-1"></div>
			{/if}
			<span class="text-xs text-zinc-400 shrink-0">{mapMode ? $statusCountStore : `${total.toLocaleString()} items`}</span>

			{#if selectedIds.size > 0}
				<button
					onclick={runBatchDetect}
					disabled={batchDetecting}
					class="text-xs px-2 py-1 rounded bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-50 transition-colors"
				>
					{batchDetecting ? 'Detecting...' : `Detect (${selectedIds.size})`}
				</button>
				<button
					onclick={() => selectedIds = new Set()}
					class="text-xs px-2 py-1 rounded bg-zinc-700 text-zinc-300 hover:bg-zinc-600 transition-colors"
				>Clear</button>
			{/if}
			{#if batchResult}
				<span class="text-xs text-zinc-400 max-w-[200px] truncate">{batchResult}</span>
			{/if}

			<!-- Grid | Map -->
			<div class="flex rounded overflow-hidden border border-zinc-700 text-xs shrink-0" title="Browse as a grid, or by location">
				<button onclick={() => mapMode && toggleMapMode()}
					class="px-2 py-1 transition-colors {!mapMode ? 'bg-zinc-700 text-zinc-100' : 'bg-zinc-800 text-zinc-400 hover:bg-zinc-700'}">Grid</button>
				<button onclick={() => !mapMode && toggleMapMode()}
					class="px-2 py-1 flex items-center gap-1 transition-colors {mapMode ? 'bg-zinc-700 text-zinc-100' : 'bg-zinc-800 text-zinc-400 hover:bg-zinc-700'}"><MapIcon size={12} /> Map</button>
			</div>

			<!-- Sort -->
			<select
				class="text-xs bg-zinc-800 text-zinc-300 border border-zinc-700 rounded px-2 py-1 shrink-0"
				aria-label="Sort"
				value={sort}
				onchange={(e) => setParam('sort', e.currentTarget.value)}
			>
				<option value="taken_at_desc">Newest first</option>
				<option value="taken_at_asc">Oldest first</option>
				<option value="rating_desc">Highest rated</option>
				<option value="filename_asc">Filename A–Z</option>
				<option value="size_desc">Largest first</option>
				<option value="imported_at_desc">Recently imported</option>
			</select>

			<!-- Filter: the file types to show (untick RAW to see only the finished pictures); kept across albums.
			     A chip says so whenever something is hidden. -->
			<div class="relative shrink-0" data-filter-menu>
				<button onclick={() => filterOpen = !filterOpen}
					class="text-xs px-2 py-1 rounded border border-zinc-700 flex items-center gap-1 transition-colors {filterOpen ? 'bg-zinc-700 text-zinc-100' : 'bg-zinc-800 text-zinc-300 hover:bg-zinc-700'}">
					<SlidersHorizontal size={12} /> Filter <ChevronDown size={11} />
				</button>
				{#if filterOpen}
					<div class="absolute right-0 top-full mt-1 z-30 w-48 bg-zinc-900 border border-zinc-700 rounded-lg shadow-xl p-2">
						<div class="px-1 pb-1 text-[11px] text-zinc-400">Show these file types</div>
						{#each FILE_TYPES as t (t.id)}
							<label class="flex items-center gap-2 px-1 py-1 text-xs text-zinc-300 cursor-pointer select-none rounded hover:bg-zinc-800" title={t.title}>
								<input type="checkbox" class="accent-amber-500"
									checked={!$hiddenTypesStore.includes(t.id)}
									onchange={(e) => hiddenTypesStore.update(h => e.currentTarget.checked ? h.filter(x => x !== t.id) : [...h, t.id])} />
								{t.label}
							</label>
						{/each}
					</div>
				{/if}
			</div>
			{#if $hiddenTypesStore.length}
				<button onclick={() => hiddenTypesStore.set([])} title="Show every file type again"
					class="text-[11px] px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 shrink-0 transition-colors">
					{FILE_TYPES.filter(t => $hiddenTypesStore.includes(t.id)).map(t => t.label).join(', ')} hidden ×
				</button>
			{/if}

			{#if !mapMode}<ThumbSlider />{/if}

			<!-- Right panel toggle -->
			<button
				onclick={() => rightPanelOpen = !rightPanelOpen}
				class="p-1 rounded text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 transition-colors shrink-0"
				title="{rightPanelOpen ? 'Hide' : 'Show'} properties"
			>
				{#if rightPanelOpen}<PanelRightClose size={14} />{:else}<PanelRightOpen size={14} />{/if}
			</button>

			<!-- Cull mode: the one coloured button -->
			{#if !mapMode && activeTab === 'albums' && albumPath && photos.length > 0}
				<button
					onclick={enterReview}
					class="text-xs px-2.5 py-1 rounded bg-violet-600 hover:bg-violet-500 text-white flex items-center gap-1 transition-colors shrink-0"
					title="Cull: trash, reject and rate, mark To do, tag the species, then file into species folders"
				>
					<Clapperboard size={12} /> Cull
				</button>
			{/if}
		</div>

		{#if mapMode}
			<MapView albumPath={albumPath || undefined} tagId={tagIdParam} />
		{:else}
			<!-- Grid (dimmed while a new list loads over it) -->
			<div class="flex-1 overflow-hidden transition-opacity {loading && photos.length ? 'opacity-60' : ''}">
				<!-- A reload (the library changed) keeps the grid and your place; the spinner is for an empty view. -->
				{#if loading && photos.length === 0}
					<div class="flex items-center justify-center h-40 text-zinc-500 text-sm gap-2">
						<div class="w-5 h-5 border-2 border-zinc-700 border-t-amber-400 rounded-full animate-spin"></div>
						Loading…
					</div>
				{:else if photos.length === 0}
					<div class="flex items-center justify-center h-40 text-zinc-500 text-sm">No photos found</div>
				{:else}
					<PhotoGrid {photos} onSelect={openPhoto} onContext={openMenu} onNearEnd={loadMore} bind:selectedIds={selectedIds} />
					{#if gridKeyMsg}
						<div class="absolute bottom-4 left-1/2 -translate-x-1/2 px-3 py-1.5 rounded-lg bg-zinc-800 border border-zinc-700 text-xs text-zinc-100 shadow-lg pointer-events-none">
							{gridKeyMsg}
						</div>
					{/if}
				{/if}
			</div>

		{/if}
	</div><!-- end center column -->

	<!-- Right properties panel -->
	{#if !mapMode && rightPanelOpen}
		<RightPanel photoId={rightPanelPhotoId} onClose={() => rightPanelOpen = false} />
	{/if}
	</div><!-- end main area + right panel -->
</div>

{#if lightbox.selectedId !== null}
	<PhotoLightbox
		photoId={lightbox.selectedId}
		photo={lightbox.standalonePhoto}
		onClose={closeLightbox}
		onPrev={lightbox.selectedIdx > 0 ? () => lightbox.prev(photos) : undefined}
		onNext={lightbox.selectedIdx >= 0 && lightbox.selectedIdx < photos.length - 1 ? () => lightbox.next(photos) : undefined}
	/>
{/if}

<svelte:window onkeydown={(e) => { onReviewKey(e); onGridKey(e); }}
	onclick={(e) => { if (filterOpen && !(e.target as HTMLElement).closest('[data-filter-menu]')) filterOpen = false; }} />

<!-- ── Review Mode Overlay ── -->
{#if reviewMode}
<div class="fixed inset-0 z-50 bg-black flex flex-col">

	<!-- Top bar -->
	<div class="shrink-0 flex items-center justify-between px-4 py-2 bg-black/80 backdrop-blur-sm z-10">
		<div class="flex items-center gap-3">
			<span class="text-white font-semibold text-sm">{reviewPhotos[reviewIdx]?.filename ?? ''}</span>

			<!-- Verdict controls. Clickable as well as keyed: during a cull the
			     risk is pressing the wrong key on a photo you meant to keep, so
			     every key has a visible button doing the same thing. -->
			<span class="flex items-center gap-0.5 pl-2 border-l border-zinc-700 transition-opacity {reviewLoading ? 'opacity-30' : ''}">
				{#each [1, 2, 3, 4, 5] as n}
					<button
						onclick={() => reviewRate(n)}
						disabled={reviewLoading}
						title="{n} star{n === 1 ? '' : 's'}  (key {n})"
						class="p-0.5 rounded hover:bg-zinc-700 transition-colors"
					>
						<Star size={14} class={(reviewPhotos[reviewIdx]?.rating ?? 0) >= n
							? 'fill-yellow-400 text-yellow-400' : 'text-zinc-600'} />
					</button>
				{/each}
				<button
					onclick={() => reviewRate(0)}
					disabled={reviewLoading}
					title="Clear rating  (key 0)"
					class="ml-0.5 px-1.5 py-0.5 text-[10px] rounded text-zinc-500 hover:text-zinc-200 hover:bg-zinc-700 transition-colors"
				>clear</button>
			</span>

			<button
				onclick={reviewToggleReject}
				disabled={reviewLoading}
				title="Reject — marks the red label, does not delete  (key X)"
				class="px-2 py-1 text-[11px] rounded transition-colors
					{reviewPhotos[reviewIdx]?.color_label === 1
						? 'bg-red-600 text-white'
						: 'bg-zinc-800 text-zinc-400 hover:bg-zinc-700 hover:text-zinc-200'}"
			>{reviewPhotos[reviewIdx]?.color_label === 1 ? 'rejected ✕' : 'reject'}</button>

			<button
				onclick={cullToggleTodo}
				title="To do: come back to it, an edit in Affinity Photo say  (key T)"
				class="px-2 py-1 text-[11px] rounded transition-colors
					{cullInfo?.todo ? 'bg-sky-600 text-white' : 'bg-zinc-800 text-zinc-400 hover:bg-zinc-700 hover:text-zinc-200'}"
			>{cullInfo?.todo ? 'to do ✓' : 'to do'}</button>

			{#if cullInfo?.species.length}
				<span class="text-xs text-emerald-300 truncate max-w-[22rem]" title="Species tags on this shot">
					{#each cullInfo.species as s, i (s.id)}{#if i} · {/if}<Latin name={s.name} />{/each}
				</span>
			{/if}

			{#if reviewTrashedCount > 0}
				<span class="text-xs px-2 py-0.5 rounded-full bg-red-500/30 text-red-300">{reviewTrashedCount} trashed</span>
			{/if}
			{#if reviewPhotos[reviewIdx] && burstInfo[reviewPhotos[reviewIdx].id]}
				{@const b = burstInfo[reviewPhotos[reviewIdx].id]}
				<span class="text-xs px-2 py-0.5 rounded-full {b.focus_stack ? 'bg-sky-500/20 text-sky-300' : 'bg-amber-500/20 text-amber-300'}"
					title={b.focus_stack ? 'Nikon focus shift: each frame is sharp at a different depth, so they are not ranked' : 'Frames within a second of each other, sharpest first'}>
					{b.focus_stack ? 'Focus stack' : 'Burst'} {b.rank + 1}/{b.size}{!b.focus_stack && b.rank === 0 ? ' · sharpest' : ''}
				</span>
			{/if}
		</div>
		<div class="flex items-center gap-2">
			<span class="text-zinc-400 text-sm">{reviewIdx + 1} / {reviewPhotos.length}</span>
			<button
				onclick={() => reviewAdvance = !reviewAdvance}
				class="text-[11px] px-2 py-1 rounded transition-colors
					{reviewAdvance ? 'bg-violet-600/40 text-violet-200' : 'text-zinc-500 hover:text-zinc-300'}"
				title="After rating or rejecting, move to the next photo"
			>auto-advance</button>
			<span class="text-[11px] text-zinc-500 tabular-nums w-12 text-right"
				title="Scroll wheel to zoom">
				{reviewFit ? 'fit' : Math.round(reviewZoom * 100) + '%'}
			</span>
			<button
				onclick={() => { reviewFit = !reviewFit; reviewZoom = 1; }}
				class="p-1.5 rounded hover:bg-zinc-700 text-zinc-400 hover:text-white transition-colors"
				title={reviewFit ? '1:1 pixel zoom (F)' : 'Fit to screen (F)'}
			>
				{#if reviewFit}<ZoomIn size={16} />{:else}<Maximize2 size={16} />{/if}
			</button>
			<button
				onclick={() => cullPanel = !cullPanel}
				class="text-[11px] px-2 py-1 rounded transition-colors
					{cullPanel ? 'bg-violet-600/40 text-violet-200' : 'text-zinc-500 hover:text-zinc-300'}"
				title="Show or hide the species picker"
			>species</button>
			<button
				onclick={() => showKeys = !showKeys}
				class="w-6 h-6 text-xs rounded transition-colors {showKeys ? 'bg-violet-600/40 text-violet-200' : 'text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800'}"
				title="Keys (?)"
				aria-label="Show the keys"
			>?</button>
			<button
				onclick={exitReview}
				class="p-1.5 rounded hover:bg-zinc-700 text-zinc-400 hover:text-white transition-colors"
				title="Exit cull (Esc)"
			>
				<X size={16} />
			</button>
		</div>
	</div>

	<!-- Key legend. A cull pass is fast and destructive-ish; the mistake to
	     prevent is pressing a key whose meaning you half-remember. -->
	{#if showKeys}
	<div class="shrink-0 flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-1 bg-zinc-950/90 border-b border-zinc-800 text-[11px] text-zinc-400">
		{#each [
			['1–5', 'rate'], ['0', 'clear rating'], ['X', 'reject (toggle)'], ['B', 'keep this, reject rest of burst'],
			['T', 'to do'], ['S', 'search species'], ['A', 'last species again'], ['Enter', 'accept the guess'], ['E', 'edit in Affinity'],
			['← →', 'prev / next'], ['⇧← ⇧→', 'prev / next moment'],
			['Del', 'trash file'], ['dbl-click', '75% / back to fit'], ['click', '100%'], ['wheel', 'zoom'], ['F', 'fit / 1:1'], ['Esc', 'exit'],
		] as [key, what]}
			<span class="flex items-center gap-1">
				<kbd class="px-1 py-0.5 rounded bg-zinc-800 border border-zinc-700 text-zinc-300 font-mono text-[10px]">{key}</kbd>
				{what}
			</span>
		{/each}
		<span class="ml-auto text-zinc-500">
			Rating, reject, to do and species are catalogue-only — nothing is deleted except <kbd class="px-1 rounded bg-zinc-800 border border-zinc-700 text-zinc-400 font-mono text-[10px]">Del</kbd>
		</span>
	</div>
	{/if}

	<div class="flex-1 flex min-h-0 relative">
	<!-- Image area. Click/double-click zoom has a keyboard equivalent (F, fit/1:1),
	     handled window-wide like every Cull key. -->
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
	<div
		bind:this={reviewScroll}
		role="application"
		aria-label="Photo cull area"
		class="flex-1 min-w-0 overflow-auto relative {panActive ? 'cursor-grabbing' : reviewFit ? 'cursor-default' : 'cursor-grab'}"
		onmousedown={panStart}
		onmousemove={panMove}
		onmouseup={panEnd}
		onmouseleave={panEnd}
		onwheel={reviewWheel}
		onclick={reviewClick}
		ondblclick={reviewDblClick}
	>
		{#if reviewPhotos.length > 0}
			{#if reviewPhotos[reviewIdx].media_type === 'video'}
				<!-- A video in an <img> renders nothing, which is why MOV/MP4
				     looked broken here. /media/video transcodes when the codec
				     is not browser-playable. -->
				{#key reviewPhotos[reviewIdx].id}
					<video
						src="/media/video/{reviewPhotos[reviewIdx].id}"
						controls
						autoplay
						class="block m-auto max-w-full max-h-full"
					><track kind="captions" /></video>
				{/key}
			{:else}
				{#if reviewFailed}
					<div class="absolute inset-0 flex flex-col items-center justify-center gap-2 text-center px-6">
						<span class="text-sm text-red-300">Could not display {reviewPhotos[reviewIdx].filename}</span>
						<span class="text-xs text-zinc-500">
							The file may be missing from disk or unreadable. Rating still works; use
							<kbd class="px-1 rounded bg-zinc-800 border border-zinc-700 font-mono text-[10px]">→</kbd> to skip.
						</span>
					</div>
				{:else if reviewLoading}
					<!-- The cached thumbnail stands in while the full-size decode
					     runs, so you always see which photo you are judging. -->
					<div class="absolute inset-0 flex flex-col items-center justify-center gap-3 pointer-events-none">
						<img
							src="/media/thumbnail/{reviewPhotos[reviewIdx].id}?size=xl"
							alt=""
							class="max-w-[70%] max-h-[70%] object-contain opacity-40 blur-[2px]"
						/>
						<span class="flex items-center gap-2 text-xs text-zinc-300 bg-black/70 px-3 py-1.5 rounded-full">
							<Loader size={13} class="animate-spin" />
							Decoding {reviewPhotos[reviewIdx].filename}…
						</span>
					</div>
				{/if}
				<img
					bind:this={reviewImgEl}
					src="/media/original/{reviewPhotos[reviewIdx].id}"
					alt={reviewPhotos[reviewIdx].filename}
					draggable="false"
					onload={onImgLoad}
					onerror={() => { reviewFailedId = reviewPhotos[reviewIdx]?.id ?? null; }}
					class="block select-none {reviewLoading || reviewFailed ? 'invisible' : ''} {reviewFit ? 'max-w-full max-h-full w-auto h-auto m-auto' : ''}"
					style={reviewFit
						? 'width:100%;height:100%;object-fit:contain;'
						: `width:${reviewNatW ? Math.round(reviewNatW * reviewZoom) + 'px' : 'auto'};height:auto;max-width:none;max-height:none;`}
				/>
			{/if}
		{:else}
			<div class="flex items-center justify-center h-full text-zinc-500">No photos left</div>
		{/if}
	</div>
	{#if cullPanel}
		<CullSpeciesPanel
			info={cullInfo}
			loading={cullInfoLoading}
			bind:scope={cullScope}
			recent={cullRecent}
			bind:searchEl={cullSearchEl}
			onApply={cullApplySpecies}
			onRemove={cullRemoveSpecies}
		/>
	{/if}
	{#if gridKeyMsg}
		<div class="absolute bottom-3 left-1/2 -translate-x-1/2 px-3 py-1.5 rounded-lg bg-zinc-800 border border-zinc-700 text-xs text-zinc-100 shadow-lg pointer-events-none">
			{gridKeyMsg}
		</div>
	{/if}
	</div>

	<!-- Filmstrip -->
	<div
		bind:this={filmstripEl}
		class="shrink-0 h-20 bg-zinc-950 border-t border-zinc-800 flex items-center gap-1 overflow-x-auto overflow-y-hidden px-2"
		style="scrollbar-width:thin;scrollbar-color:#3f3f46 transparent;"
	>
		{#each reviewPhotos as fp, fi (fp.id)}
			{@const b = burstInfo[fp.id]}
			<!-- Each thumbnail carries what you decided: a bar over a burst's frames (bright on the sharpest),
			     stars, a red bar for reject, a blue dot for To do. -->
			<button
				data-fidx={fi}
				onclick={() => { saveScroll(); reviewIdx = fi; }}
				class="relative shrink-0 w-16 h-16 rounded overflow-hidden border-2 transition-all
					{fi === reviewIdx ? 'border-violet-400 opacity-100' : 'border-transparent opacity-60 hover:opacity-90'}"
				title="{fp.filename}{b ? (b.focus_stack ? ' · focus stack' : ` · burst ${b.rank + 1}/${b.size}${b.rank === 0 ? ', sharpest' : ''}`) : ''}"
			>
				<img
					src="/media/thumbnail/{fp.id}?size=sm"
					alt={fp.filename}
					class="w-full h-full object-cover"
					loading="lazy"
				/>
				{#if b}<span class="absolute left-0 right-0 top-0 {b.rank === 0 && !b.focus_stack ? 'h-1.5 bg-amber-400' : b.focus_stack ? 'h-1 bg-sky-400/80' : 'h-1 bg-amber-500/50'}"></span>{/if}
				{#if fp.rating > 0}<span class="absolute right-0.5 top-2 text-[9px] leading-none text-yellow-400 drop-shadow">{'★'.repeat(fp.rating)}</span>{/if}
				{#if fp.color_label === 1}<span class="absolute left-0 right-0 bottom-0 h-1 bg-red-500"></span>{/if}
				{#if todoIds.has(fp.id)}<span class="absolute left-1 bottom-1.5 w-2 h-2 rounded-full bg-sky-400"></span>{/if}
			</button>
		{/each}
	</div>

	<!-- Bottom bar -->
	<div class="shrink-0 flex items-center justify-center gap-4 px-4 py-3 bg-black/80 backdrop-blur-sm">
		<button
			onclick={reviewPrev}
			disabled={reviewIdx === 0}
			class="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300 disabled:opacity-30 transition-colors"
			title="Previous (←)"
		><ChevronLeft size={20} /></button>

		<button
			onclick={reviewTrash}
			disabled={reviewTrashing || reviewPhotos.length === 0}
			class="flex items-center gap-2 px-4 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white font-medium disabled:opacity-40 transition-colors"
			title="Trash this photo (Delete)"
		>
			<Trash2 size={16} />
			{reviewTrashing ? 'Trashing…' : 'Trash'}
		</button>

		<button
			onclick={reviewNext}
			disabled={reviewIdx >= reviewPhotos.length - 1}
			class="p-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-300 disabled:opacity-30 transition-colors"
			title="Next (→)"
		><ChevronRight size={20} /></button>

		<button
			onclick={() => fileToSpecies(reviewPhotos.filter(p => p.color_label !== 1).map(p => p.id))}
			disabled={cullFiling || reviewPhotos.length === 0}
			class="ml-6 px-4 py-2 rounded-lg bg-emerald-700 hover:bg-emerald-600 text-white text-sm font-medium disabled:opacity-40 transition-colors"
			title="Move every species-tagged photo here (not rejected) into its species folder, with its RAW, DNG and JPG. You see the plan first."
		>{cullFiling ? 'Filing…' : 'File into species folders…'}</button>
	</div>

</div>
{/if}

{#if fileMetaIds}
	<FileMetadataDialog photoIds={fileMetaIds} onClose={() => fileMetaIds = null} onSaved={flashGridMsg} />
{/if}

{#if menu}
	<ContextMenu x={menu.x} y={menu.y} onClose={() => menu = null}>
		<div class="px-3 py-1 text-[10px] uppercase tracking-wider text-zinc-500">
			{menuCount} photo{menuCount === 1 ? '' : 's'}
		</div>
		<button class={menuItem} onclick={menuOpen}>Open</button>
		<button class={menuItem} onclick={menuSimilar}>Find visually similar</button>
		<div class="my-1 border-t border-zinc-800"></div>
		<div class="px-3 py-1 flex items-center gap-1">
			{#each [1, 2, 3, 4, 5] as n}
				<button
					onclick={() => menuRate(n)}
					class="w-6 h-6 rounded hover:bg-zinc-800 text-zinc-400 hover:text-amber-400 text-xs"
					title="{n} star{n === 1 ? '' : 's'}">{n}</button>
			{/each}
			<button onclick={() => menuRate(0)}
				class="ml-1 px-1.5 h-6 rounded hover:bg-zinc-800 text-zinc-500 text-[10px]">clear</button>
		</div>
		<button class={menuItem} onclick={menuReject}>Reject (red label)</button>
		<button class={menuItem} onclick={() => menuTodo(true)}>Mark To do</button>
		<button class={menuItem} onclick={() => menuTodo(false)}>Clear To do</button>
		<div class="my-1 border-t border-zinc-800"></div>
		<button class={menuItem} onclick={menuFile}>File into species folder…</button>
		<button class={menuItem} onclick={menuEdit}>Edit in Affinity Photo</button>
		<button class={menuItem} onclick={menuExport}>Export for Flickr (2048 px copy)</button>
		<button class={menuItem} onclick={() => menuFlickrMark(true)}
			title="Your Flickr tag (FLICKR_TAG), or the archive's for its photos (ARCHIVE_FLICKR_TAG)">Add Flickr tag</button>
		<button class={menuItem} onclick={() => menuFlickrMark(false)}>Remove Flickr tag</button>
		<button class={menuItem} onclick={menuShare}>Smaller copy for sharing (full size)</button>
		<div class="my-1 border-t border-zinc-800"></div>
		<button class={menuItem} onclick={() => menuOrient('left')}>Rotate left</button>
		<button class={menuItem} onclick={() => menuOrient('right')}>Rotate right</button>
		<button class={menuItem} onclick={() => menuOrient('180')}>Rotate 180°</button>
		<button class={menuItem} onclick={() => menuOrient('flip_h')}>Flip horizontal</button>
		<button class={menuItem} onclick={() => menuOrient('flip_v')}>Flip vertical</button>
		<div class="my-1 border-t border-zinc-800"></div>
		<button class={menuItem} onclick={menuFileMeta}>Edit file metadata (rights, usage)…</button>
		<button class={menuItem} onclick={menuReveal}>Reveal in File Explorer</button>
		<div class="my-1 border-t border-zinc-800"></div>
		<button class={menuItem} onclick={() => menuFileSync('reread')}>Reread metadata from file</button>
		<button class={menuItem} onclick={() => menuFileSync('write')}>Write metadata to file</button>
		<div class="my-1 border-t border-zinc-800"></div>
		<button class="{menuItem} text-red-400 hover:text-red-300" onclick={menuTrash}>Move to Recycle Bin…</button>
	</ContextMenu>
{/if}
