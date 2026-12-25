<script lang="ts">
	import { ask, notify } from '$lib/dialog.svelte';
	import { onMount } from 'svelte';
	import { api, type FaceCluster, type FaceOut, type ReviewAnswer, type ReviewTile } from '$lib/api';
	import {
		ScanFace, Check, X, User, Users, UserX, UserPlus, RefreshCw, Scan, AlertCircle, EyeOff, Folder,
		Search, HelpCircle, History, Image as ImageIcon
	} from '@lucide/svelte';
	import PhotoLightbox from '$lib/components/PhotoLightbox.svelte';
	import PersonPicker from '$lib/components/PersonPicker.svelte';
	import FaceCloseup from '$lib/components/FaceCloseup.svelte';
	import ReviewTool, { btn, small, type Entry } from '$lib/components/ReviewTool.svelte';
	import { Review, type Block } from '$lib/review.svelte';
	import { thumbSizeStore } from '$lib/stores';

	// "Ignored" is listed like a person (the server's id 0): confirming a face there ignores it.
	const IGNORED = 0;
	const GRID = 500;     // faces shown at once; as they are dealt with the next ones join
	const GROUPS = 100;   // and groups of unknown people

	// ---------------------------------------------------------------------
	// Top bar: scan new photos, match everything again
	// ---------------------------------------------------------------------
	let unscannedCount = $state(0);
	let unassignedCount = $state(0);
	let faceScanTaskId = $state<string | null>(null);
	let faceScanMessage = $state('');
	let faceScanRunning = $state(false);
	let sweeping = $state(false);
	let sweepMessage = $state('');

	const loadUnscanned = async () => { unscannedCount = (await api.photos.unscannedCount()).count; };

	async function startFaceScan() {
		const started = await api.sync.scanFaces({});
		faceScanTaskId = started.task_id;
		faceScanRunning = !!started.task_id;
		faceScanMessage = started.message;
		if (faceScanRunning) pollFaceScan();
	}

	async function cancelFaceScan() {
		if (faceScanTaskId) await api.sync.cancelTask(faceScanTaskId);
	}

	async function pollFaceScan() {
		if (!faceScanTaskId) return;
		try {
			const t = await api.sync.task(faceScanTaskId);
			if (!t) return;
			faceScanMessage = t.message;
			if (t.status === 'running') {
				setTimeout(pollFaceScan, 2000);
			} else {
				faceScanRunning = false;
				loadUnscanned();
				r.refresh();
			}
		} catch (_e) {
			setTimeout(pollFaceScan, 5000);
		}
	}

	async function runAutoConfirmSweep() {
		sweeping = true;
		sweepMessage = '';
		try {
			const { task_id } = await api.faces.autoConfirmAll();
			while (true) {
				await new Promise(r => setTimeout(r, 1500));
				const task = await api.sync.task(task_id);
				if (!task) break;
				sweepMessage = task.message || '';
				if (task.status === 'completed' || task.status === 'failed') break;
			}
			notify(sweepMessage);
			r.refresh();
		} catch (e) {
			notify(`The sweep failed: ${e}`);
		} finally {
			sweeping = false;
			sweepMessage = '';
		}
	}

	// ---------------------------------------------------------------------
	// The list on the left: everyone, or every folder with faces to review
	// ---------------------------------------------------------------------
	let listTab = $state<'people' | 'folders'>('people');
	let listLoading = $state(true);
	let search = $state('');
	let people = $state<Array<{ person_id: number; person_name: string; count: number; suggested: number }>>([]);
	let folders = $state<Array<{ album: string; count: number; suggested: number }>>([]);
	let groupCount = $state<number | null>(null);
	let autoCount = $state<number | null>(null);

	const found = (s: string) => s.toLowerCase().includes(search.trim().toLowerCase());
	let shownPeople = $derived(people.filter(p => found(p.person_name)));
	let shownFolders = $derived(folders.filter(f => found(f.album)));
	const folderName = (album: string) => album.split('/').pop() || 'Library';
	const nameOf = (id: number) => id === IGNORED ? 'Ignored' : people.find(p => p.person_id === id)?.person_name ?? '';
	// One person, one face per photo, except a twins tag; any number of faces can be Ignored
	const mayRepeat = (id: number) => id === IGNORED || /\btwins\b/i.test(nameOf(id));

	const top = $derived<Entry[]>(listTab === 'folders' ? [] : [
		{ key: 'everyone', name: 'Everyone', icon: Users, hint: 'Every face that is likely someone, by person',
			count: listLoading ? null : people.reduce((n, p) => n + (p.person_id === IGNORED ? 0 : p.suggested), 0) },
		{ key: 'unknown', name: 'Unknown faces', icon: HelpCircle, count: groupCount, own: true,
			hint: 'People you have not named, one group each: whoever was photographed on the most days first' },
		{ key: 'auto', name: 'Recently auto-confirmed', icon: History, count: autoCount, own: true, hint: 'The faces the app named by itself, to check' },
	]);
	const items = $derived<Entry[]>(listTab === 'folders'
		? shownFolders.map(f => ({ key: 'f:' + f.album, name: folderName(f.album), where: f.album.split('/').slice(0, -1).join(' / '), icon: Folder, count: f.count,
			hint: `${f.album}: ${f.count} faces, ${f.suggested} likely someone` }))
		: shownPeople.map(p => ({ key: 'p:' + p.person_id, name: p.person_name, icon: p.person_id === IGNORED ? EyeOff : User, count: p.count,
			hint: p.person_id === IGNORED ? 'Like faces you ignored, or like no one you know' : `${p.suggested} suggested, ${p.count - p.suggested} less likely (5% or more)` })));

	async function loadList() {
		try {
			if (listTab === 'folders') folders = await api.faces.folders();
			else [people, groupCount] = await Promise.all([api.faces.suggestionsPeople(), api.faces.clusters({ limit: 1 }).then(c => c.total)]);
			[unassignedCount, autoCount] = await Promise.all([api.faces.unassignedCount(), api.faces.recentAutoCount()].map(async n => (await n).count));
		} catch (e) {
			notify(`Could not load the list: ${e}`);
		} finally {
			listLoading = false;
		}
	}

	function showList(to: string) {
		if (listTab === to) return;
		listTab = to as typeof listTab;
		search = '';
		listLoading = true;
		loadList();
	}

	// ---------------------------------------------------------------------
	// The grid (lib/review.svelte.ts). Its views: p:<person id>, f:<folder>, everyone, auto, unknown
	// ---------------------------------------------------------------------
	const r = new Review<ReviewTile>({ ask: answer, lists: loadList, whole: 'unknown' });
	const personIn = (view: string) => view.startsWith('p:') ? +view.slice(2) : null;
	const albumIn = (view: string) => view.startsWith('f:') ? view.slice(2) : null;
	let person = $derived(personIn(r.view));
	let album = $derived(albumIn(r.view));
	let title = $derived(r.view === 'everyone' ? 'Everyone' : r.view === 'auto' ? 'Recently auto-confirmed' : r.view === 'unknown' ? 'Unknown faces'
		: album !== null ? folderName(album) : person !== null ? nameOf(person) : '');
	let groups = $state<Record<string, FaceCluster>>({});  // Unknown faces: what each heading says
	let previewPhotoId = $state<number | null>(null);

	// "Confirm all" leaves out the faces that are no one you know (unless that is what you opened).
	let allOver = $derived(r.tiles.filter(t => r.over(t) && (t.who !== IGNORED || person === IGNORED)));

	let next = $derived.by(() => {
		if (person === null && album === null) return undefined;
		if (listTab === 'folders') {
			const f = shownFolders.find(f => f.count && !r.seen.has('f:' + f.album));
			return f && { key: 'f:' + f.album, name: folderName(f.album) };
		}
		const p = shownPeople.find(p => p.count && p.person_id !== IGNORED && !r.seen.has('p:' + p.person_id));
		return p && { key: 'p:' + p.person_id, name: p.person_name };
	});

	function open(view: string) {
		if (r.view === view) return;
		tab = 'review';
		r.open(view);
	}

	async function answer(view: string, skipped: number): Promise<ReviewAnswer<ReviewTile>> {
		if (view !== 'unknown') return api.faces.review({ person_tag_id: personIn(view), album: albumIn(view), auto: view === 'auto', limit: GRID + skipped });
		const { clusters } = await api.faces.clusters({ limit: Math.min(1000, GROUPS + skipped) });
		groups = Object.fromEntries(clusters.map(c => [`#${c.cluster_id}`, c]));
		return {
			tiles: clusters.flatMap(c => c.faces.map(f => ({
				id: f.id, photo_id: f.photo_id, block: `#${c.cluster_id}`, score: f.score ?? null, who: c.suggested_person?.person_id ?? null,
			}))),
			totals: Object.fromEntries(clusters.map(c => [`#${c.cluster_id}`, c.size])),
		};
	}

	// ---------------------------------------------------------------------
	// What you can do with faces
	// ---------------------------------------------------------------------
	let naming: ReviewTile[] = [];
	let pickerOpen = $state(false);
	const ids = (ts: ReviewTile[]) => ts.map(t => t.id);
	const byPerson = (ts: ReviewTile[]) => [...Map.groupBy(ts, t => t.who as number)];

	// Undone: a name the app gave is the app's again, any other face goes back to be reviewed.
	function putBack(ts: ReviewTile[]) {
		if (r.view === 'auto') return () => Promise.all(byPerson(ts).map(([p, f]) =>
			api.faces.batchAssign({ face_ids: ids(f), person_tag_id: p, status: 'confirmed', by_app: true })));
		return () => api.faces.batchAssign({ face_ids: ids(ts), person_tag_id: null, status: 'unconfirmed' });
	}

	/** Each face becomes who its heading says, or all of them `as` one person. */
	function confirm(ts: ReviewTile[], as?: number) {
		const meant = as === undefined ? ts : ts.map(t => ({ ...t, who: as }));
		if (meant.some(t => t.who === null)) return nameThem(ts);
		// One person, one face per photo: the first one here (the surest); another is left as it is
		const taken = new Set<string>();
		const spot = (t: ReviewTile) => `${t.who} ${t.photo_id}`;
		const sent = meant.filter(t => mayRepeat(t.who!) || (!taken.has(spot(t)) && taken.add(spot(t))));
		const out = new Set(ids(sent));
		const gone = r.tiles.filter(t => out.has(t.id) || (r.view !== 'auto' && taken.has(spot(t))));
		const who = byPerson(sent);
		const named = who.length === 1 ? ` as ${nameOf(who[0][0]) || 'someone new'}` : '';
		return r.save(who.every(([p]) => p === IGNORED) ? `${sent.length} ignored` : `${sent.length} confirmed${named}`, gone,
			() => Promise.all(who.map(([p, f]) => api.faces.batchAssign(p === IGNORED
				? { face_ids: ids(f), person_tag_id: null, status: 'ignored' }
				: { face_ids: ids(f), person_tag_id: p, status: 'confirmed' }))),
			putBack(ts.filter(t => out.has(t.id))));
	}

	/** Not who their heading says: never offered as them again. */
	function notThem(ts: ReviewTile[]) {
		const named = r.view === 'unknown' ? [] : ts.filter(t => t.who);
		const say = (undo: boolean) => Promise.all(byPerson(named).map(([p, f]) => api.faces.notThem(ids(f), p, undo)));
		const who = byPerson(named);
		return r.save(`${named.length} not ${who.length === 1 ? nameOf(who[0][0]) : 'them'}`, named, () => say(false),
			r.view === 'auto' ? putBack(named) : () => say(true));
	}

	function ignore(ts: ReviewTile[]) {
		return r.save(`${ts.length} ignored`, ts, () => api.faces.batchAssign({ face_ids: ids(ts), person_tag_id: null, status: 'ignored' }), putBack(ts));
	}

	async function remove(ts: ReviewTile[]) {
		if (ts.length > 1 && !(await ask(`Permanently delete ${ts.length} face record(s)?`))) return;
		return r.save(`${ts.length} deleted`, ts, () => api.faces.batchDelete(ids(ts)));
	}

	/** All the faces under a heading of Ignored, those past the grid's limit too. */
	async function ignoreRest(b: Block<ReviewTile>) {
		if (!(await ask(`Ignore all ${r.totals[b.name].toLocaleString()} faces under "${b.name}"? You see ${b.tiles.length} of them. People who keep turning up are not among them: they are in Unknown faces.`))) return;
		try {
			ignore((await api.faces.review({ person_tag_id: IGNORED, limit: 100_000 })).tiles.filter(t => t.block === b.name && !r.skipped.has(t.id)));
		} catch (e) {
			notify(`Could not load the rest: ${e}`);
		}
	}

	function nameThem(ts: ReviewTile[]) {
		if (!ts.length) return;
		naming = ts;
		pickerOpen = true;
	}

	async function regroup() {
		r.busy = true;
		try {
			await api.faces.clustersRebuild();
			await r.refresh(true);
		} catch (e) {
			notify(`Could not group the faces: ${e}`);
		} finally {
			r.busy = false;
		}
	}

	async function ignoreTinyFaces() {
		if (!(await ask('Ignore all unconfirmed faces smaller than 50px? This clears junk crops.'))) return;
		try {
			const { ignored } = await api.faces.ignoreTiny(50);
			notify(`Ignored ${ignored} tiny faces.`);
			r.refresh();
		} catch (e) {
			notify(`Failed: ${e}`);
		}
	}

	function keydown(e: KeyboardEvent) {
		// The photo viewer, the person picker and the close-up have the keys while they are open; on the Confirmed tab only undo
		if (previewPhotoId !== null || pickerOpen || closeupStartIndex !== null || (tab === 'confirmed' && !(e.ctrlKey && e.key === 'z'))) return;
		r.keydown(e, {
			enter: ts => confirm(ts), a: ts => confirm(ts), w: notThem, o: nameThem, n: nameThem, i: ignore, d: remove,
			x: ts => r.skip(ts), r: ts => r.skip(ts), s: ts => r.skip(ts),
		}, next && (() => open(next.key)));
	}

	// ---------------------------------------------------------------------
	// Confirmed faces of a person: browse close-up what is already tagged, to catch and fix a wrong one.
	// ---------------------------------------------------------------------
	const CONFIRMED_PAGE = 60;
	let tab = $state<'review' | 'confirmed'>('review');
	let confirmedFaces = $state<FaceOut[]>([]);
	let loadingConfirmed = $state(false);
	let confirmedHasMore = $state(true);
	let closeupStartIndex = $state<number | null>(null);

	async function loadConfirmed(more = false) {
		loadingConfirmed = true;
		if (!more) confirmedFaces = [];
		try {
			const whose = person === IGNORED ? { status: 'ignored' } : { person_tag_id: person!, status: 'confirmed' };
			const batch = await api.faces.list({ ...whose, limit: CONFIRMED_PAGE, offset: confirmedFaces.length });
			confirmedFaces = [...confirmedFaces, ...batch];
			confirmedHasMore = batch.length === CONFIRMED_PAGE;
		} catch (e) {
			notify(`Could not load confirmed faces: ${e}`);
		} finally {
			loadingConfirmed = false;
		}
	}

	function showTab(to: 'review' | 'confirmed') {
		if (tab === to) return;
		tab = to;
		r.picked = new Set();
		if (to === 'confirmed') loadConfirmed();   // every time: you may just have accepted more
		else r.refresh();
	}

	// Tiles show the cropped face, or with "Whole photo" on, the picture with a box on the face.
	const WHOLE_KEY = 'fernkam-review-whole-photo';
	let wholePhoto = $state(typeof localStorage !== 'undefined' && localStorage.getItem(WHOLE_KEY) === '1');
	const tileSize = $derived(wholePhoto ? Math.round($thumbSizeStore * 1.5) : $thumbSizeStore);
	function toggleWholePhoto() {
		wholePhoto = !wholePhoto;
		localStorage.setItem(WHOLE_KEY, wholePhoto ? '1' : '0');
	}

	onMount(() => {
		loadList();
		loadUnscanned();
		(async () => {
			try {
				const t = (await api.sync.tasks()).tasks.find(x => x.task_type === 'scan_faces' && x.status === 'running');
				if (!t) return;
				faceScanTaskId = t.id;
				faceScanRunning = true;
				faceScanMessage = t.message;
				pollFaceScan();
			} catch { /* the button shows instead */ }
		})();
	});

	const grid = $derived(`grid-template-columns: repeat(auto-fill, minmax(${tileSize}px, 1fr))`);
</script>

<svelte:window onkeydown={keydown} />

<PersonPicker bind:open={pickerOpen} title="Search or create person…" onPick={(id) => { confirm(naming, id); }} />

{#if previewPhotoId !== null}
	<PhotoLightbox photoId={previewPhotoId} onClose={() => { previewPhotoId = null; r.refresh(); }} />
{/if}

{#snippet tileImage(id: string, alt: string)}
	<img src="/media/face/{id}{wholePhoto ? '/context' : '?size=200'}" {alt}
		class="w-full h-full {wholePhoto ? 'object-contain' : 'object-cover'}" loading="lazy" draggable="false" />
{/snippet}

{#snippet confirmed()}
	<div class="px-5 pb-5">
		<p class="text-[11px] text-zinc-500 py-3">Click a face to review it close-up — reassign, mark unknown, or delete the tag. Double-click the close-up to open the photo.</p>
		{#if loadingConfirmed && !confirmedFaces.length}
			<div class="w-6 h-6 mx-auto my-20 border-2 border-zinc-700 border-t-emerald-400 rounded-full animate-spin"></div>
		{:else if !confirmedFaces.length}
			<p class="text-sm text-zinc-500 text-center py-20">{person === IGNORED ? 'No ignored faces' : 'No confirmed faces for this person yet'}</p>
		{:else}
			<div class="grid gap-3" style={grid}>
				{#each confirmedFaces as f, i (f.id)}
					<button onclick={() => closeupStartIndex = i}
						class="relative group rounded-lg overflow-hidden border border-zinc-800 hover:border-emerald-500/60 transition-colors aspect-square bg-zinc-800">
						{@render tileImage(f.id, 'Confirmed face')}
					</button>
				{/each}
			</div>
			{#if confirmedHasMore}
				<button onclick={() => loadConfirmed(true)} disabled={loadingConfirmed} class="{btn} mx-auto mt-4 bg-zinc-800 hover:bg-zinc-700 text-zinc-300">
					{loadingConfirmed ? 'Loading…' : 'Load more'}
				</button>
			{/if}
		{/if}
	</div>
{/snippet}

<div class="flex flex-col h-full bg-zinc-950">
	<!-- Header -->
	<div class="shrink-0 px-5 py-3 border-b border-zinc-800 bg-zinc-900/50 flex items-center gap-3 flex-wrap">
		<ScanFace size={20} class="text-emerald-400" />
		<h1 class="text-base font-semibold text-zinc-100">Face Review</h1>
		<span class="text-xs text-zinc-400 bg-zinc-800 px-2 py-0.5 rounded-full">{unassignedCount.toLocaleString()} to review</span>
		{#if unscannedCount > 0}
			<span class="text-xs text-amber-400 bg-amber-400/10 px-2 py-0.5 rounded-full flex items-center gap-1">
				<AlertCircle size={11} /> {unscannedCount} unscanned photos
			</span>
		{/if}
		<div class="ml-auto flex items-center gap-2">
			<button onclick={toggleWholePhoto} aria-pressed={wholePhoto} title="Show each face in its whole photo, with a box around it"
				class="{btn} {wholePhoto ? 'bg-sky-600 hover:bg-sky-500 text-white' : 'bg-zinc-700 hover:bg-zinc-600 text-zinc-300'}">
				<ImageIcon size={12} /> Whole photo
			</button>
			{#if faceScanRunning}
				<button onclick={cancelFaceScan} class="{btn} bg-zinc-800 hover:bg-red-700 text-zinc-300 hover:text-white" title={faceScanMessage}>
					<X size={12} /> Cancel scan
				</button>
				<span class="text-xs text-zinc-400 max-w-xs truncate" title={faceScanMessage}>{faceScanMessage}</span>
			{:else if unscannedCount > 0}
				<button onclick={startFaceScan} class="{btn} bg-amber-700 hover:bg-amber-600 text-white" title={`Detect faces on ${unscannedCount} unscanned photos`}>
					<ScanFace size={12} /> Scan {unscannedCount}
				</button>
			{/if}
			<button onclick={runAutoConfirmSweep} disabled={sweeping || !unassignedCount} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white"
				title="Learn afresh from every face you have named, then name the ones it is sure of (Settings says how sure) and suggest the rest">
				<Scan size={12} class={sweeping ? 'animate-spin' : ''} /> {sweeping ? 'Sweeping…' : 'Auto Sweep'}
			</button>
			{#if sweeping}<span class="text-xs text-zinc-400 max-w-md truncate" title={sweepMessage}>{sweepMessage}</span>{/if}
		</div>
	</div>

	<ReviewTool {r} tabs={[['people', 'People'], ['folders', 'Folders']]} tab={listTab} onTab={showList} bind:search {top} {items}
		listing={listLoading ? 'Learning who everyone is…' : ''} none={listTab === 'people' ? 'No one by that name' : 'No folder with faces to review'}
		onOpen={open} {next} {title} where={album?.includes('/') ? `in ${album.split('/').slice(0, -1).join(' / ')}` : ''}
		slider={r.view !== 'auto' && r.view !== 'unknown'} size={tileSize} shape={wholePhoto ? 'aspect-square pb-7' : 'aspect-square'}
		done={r.view === 'unknown' ? 'No groups left' : person !== null && person !== IGNORED ? 'No unreviewed face looks like them' : 'Nothing left to review here'}
		onPhoto={t => previewPhotoId = t.photo_id} instead={tab === 'confirmed' ? confirmed : undefined}>
		{#snippet bar()}
			{#if person !== null}
				<div class="flex items-center rounded-lg bg-zinc-800 p-0.5 text-xs">
					{#each [['review', 'To review'], ['confirmed', person === IGNORED ? 'Already ignored' : 'Confirmed']] as const as [key, name] (key)}
						<button onclick={() => showTab(key)} aria-pressed={tab === key}
							class="px-2.5 py-1 rounded-md transition-colors {tab === key ? 'bg-emerald-600 text-white' : 'text-zinc-400 hover:text-zinc-200'}">{name}</button>
					{/each}
				</div>
			{/if}
		{/snippet}
		{#snippet actions()}
			<!-- "all" is off while faces are selected, so it is not taken for "selected" -->
			{#if r.view === 'unknown'}
				<button onclick={ignoreTinyFaces} disabled={r.busy} class="{btn} bg-zinc-800 hover:bg-zinc-700 text-zinc-300"><EyeOff size={12} /> Ignore tiny</button>
				<button onclick={regroup} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-zinc-600 text-zinc-200"><RefreshCw size={12} class={r.busy ? 'animate-spin' : ''} /> Regroup</button>
			{:else if r.view === 'auto'}
				<button onclick={() => confirm(r.tiles)} disabled={!r.tiles.length || r.busy || r.picked.size > 0} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white"><Check size={12} /> All {r.tiles.length} are right</button>
			{:else}
				<button onclick={() => confirm(allOver)} disabled={!allOver.length || r.busy || r.picked.size > 0} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white">
					<Check size={12} /> {person === IGNORED ? 'Ignore' : 'Confirm'} all {allOver.length}
				</button>
			{/if}
		{/snippet}
		{#snippet start()}
			<div class="flex flex-col items-center justify-center h-full gap-3 text-zinc-600 px-6 text-center">
				<ScanFace size={48} />
				<p class="text-sm font-medium text-zinc-400">Start with Everyone: every likely face, by person</p>
				<p class="text-xs text-zinc-500 max-w-md">Then Unknown faces, for people you have not named yet, and Folders, to finish one folder at a time. "Recently auto-confirmed" shows what the app named by itself.</p>
			</div>
		{/snippet}
		{#snippet hint()}
			{#if r.view === 'unknown'}Each group looks like one person. Name it, or take a wrong face out first (✕).
			{:else if r.view === 'auto'}Newest first, the least sure of those on top. A name you OK is also written into the photo's file.{/if}
			Click or drag to select · Shift-click for a run · Ctrl+A all · Enter/A confirm{#if r.view !== 'unknown'} · W not them{/if} · O someone else · X skip · I ignore · D delete · Ctrl+Z undo · ← → move
		{/snippet}
		{#snippet heading(b)}
			{@const could = groups[b.name]?.suggested_person?.person_name}
			{r.view !== 'unknown' ? b.name : could ? `Could be ${could}` : 'Someone you have not named'}
		{/snippet}
		{#snippet count(b)}
			{@const days = groups[b.name]?.days}
			{#if r.view === 'unknown' && days}{' '}faces, {days === 1 ? 'one day' : `${days} days`}{/if}
		{/snippet}
		{#snippet blockActions(b)}
			{@const total = r.totals[b.name] ?? b.tiles.length}
			{#if r.view === 'unknown'}
				{#if b.who !== null}<button onclick={() => confirm(b.tiles)} disabled={r.busy} class="{small} bg-emerald-700 hover:bg-emerald-600 text-white"><Check size={11} /> Yes</button>{/if}
				<button onclick={() => nameThem(b.tiles)} disabled={r.busy} class="{small} bg-zinc-800 hover:bg-emerald-700 text-zinc-200"><UserPlus size={11} /> Name…</button>
				<button onclick={() => ignore(b.tiles)} disabled={r.busy} class="{small} bg-zinc-800 hover:bg-amber-700 text-zinc-300"><EyeOff size={11} /> Ignore</button>
				<button onclick={() => r.skip(b.tiles)} disabled={r.busy} class="{small} bg-zinc-800 hover:bg-zinc-700 text-zinc-400">Skip</button>
			{:else if r.view === 'auto'}
				<button onclick={() => confirm(b.tiles)} disabled={r.busy} class="{small} bg-emerald-700 hover:bg-emerald-600 text-white"><Check size={11} /> {b.tiles.length} right</button>
			{:else if person === null || person === IGNORED}
				{@const ok = b.tiles.filter(r.over)}
				<button onclick={() => confirm(ok)} disabled={r.busy || !ok.length} title="Those at or above the slider"
					class="{small} {b.who === IGNORED ? 'bg-zinc-800 hover:bg-amber-700 text-zinc-200' : 'bg-emerald-700 hover:bg-emerald-600 text-white'}">
					{#if b.who === IGNORED}<EyeOff size={11} /> Ignore{:else}<Check size={11} /> Confirm{/if} {ok.length}
				</button>
				{#if person === IGNORED && total > b.tiles.length}
					<button onclick={() => ignoreRest(b)} disabled={r.busy} class="{small} bg-zinc-800 hover:bg-amber-700 text-zinc-200"><EyeOff size={11} /> Ignore all {total.toLocaleString()}…</button>
				{/if}
			{/if}
		{/snippet}
		{#snippet image(t)}{@render tileImage(t.id, t.block)}{/snippet}
		{#snippet tileActions(t)}
			{#if r.view !== 'unknown'}
				<button data-act onclick={() => confirm([t])} title={t.who === IGNORED ? 'Ignore' : `Yes, ${nameOf(t.who!)}`}
					class="flex-1 py-1.5 flex items-center justify-center text-emerald-400 hover:bg-emerald-500/20">{#if t.who === IGNORED}<EyeOff size={14} />{:else}<Check size={14} />{/if}</button>
				{#if t.who !== IGNORED}
					<button data-act onclick={() => notThem([t])} title="Not {nameOf(t.who!)}"
						class="flex-1 py-1.5 flex items-center justify-center text-red-400 hover:bg-red-500/20"><UserX size={14} /></button>
				{/if}
			{/if}
			<button data-act onclick={() => r.skip([t])} title={r.view === 'unknown' ? 'Not one of this group' : 'Skip'}
				class="flex-1 py-1.5 flex items-center justify-center text-zinc-300 hover:bg-zinc-700/50"><X size={14} /></button>
		{/snippet}
		{#snippet selection(picked)}
			{@const who = [...new Set(picked.map(t => t.who))]}
			{@const one = who.length === 1 ? who[0] : undefined}
			{#if one !== null && one !== IGNORED}
				<button onclick={() => confirm(picked)} disabled={r.busy} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white">
					<Check size={12} /> {r.view === 'auto' ? 'Right' : one === undefined ? 'Confirm, each as its heading says' : `Confirm as ${nameOf(one)}`}</button>
			{/if}
			{#if r.view !== 'unknown' && who.some(p => p)}
				<button onclick={() => notThem(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-red-700 text-zinc-200"><UserX size={12} /> Not {one ? nameOf(one) : 'them'}</button>
			{/if}
			<button onclick={() => nameThem(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-zinc-600 text-zinc-200"><Search size={12} /> {r.view === 'unknown' ? 'Name…' : 'Someone else…'}</button>
			<button onclick={() => r.skip(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-zinc-600 text-zinc-200">Skip</button>
			<button onclick={() => ignore(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-amber-700 text-zinc-200"><EyeOff size={12} /> Ignore</button>
			<button onclick={() => remove(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-red-700 text-zinc-200"><X size={12} /> Delete</button>
		{/snippet}
	</ReviewTool>
</div>

{#if closeupStartIndex !== null}
	<FaceCloseup
		bind:faces={confirmedFaces}
		startIndex={closeupStartIndex}
		onClose={() => { closeupStartIndex = null; loadList(); }}
		onOpenPhoto={id => { closeupStartIndex = null; previewPhotoId = id; }}
	/>
{/if}
