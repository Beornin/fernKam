<script lang="ts">
	// Wildlife Review: photos without a species under the one they look like, to approve many at a time, and approved ones
	// that look like another (backend: wildlife.py, species_match.py). Face Review's screen and keys (ReviewTool).
	import { ask, notify, toast } from '$lib/dialog.svelte';
	import { onMount } from 'svelte';
	import { api, type SpeciesTile } from '$lib/api';
	import { splitLatin } from '$lib/latin';
	import { getThumbSize } from '$lib/thumbUtils';
	import { thumbSizeStore } from '$lib/stores';
	import { Review } from '$lib/review.svelte';
	import ReviewTool, { btn, small, type Entry } from '$lib/components/ReviewTool.svelte';
	import SpeciesPicker from '$lib/components/SpeciesPicker.svelte';
	import PhotoLightbox from '$lib/components/PhotoLightbox.svelte';
	import Latin from '$lib/components/Latin.svelte';
	import { Check, CircleOff, Folder, FolderInput, HelpCircle, Leaf, PawPrint, Search, X } from '@lucide/svelte';

	const GRID = 500;   // shots shown at once; as they are dealt with the next ones join

	// ── The list on the left: every species, or every folder with photos that could be one ──
	let listTab = $state<'species' | 'folders'>('species');
	let listLoading = $state(true);
	let search = $state('');
	let all = $state.raw<Awaited<ReturnType<typeof api.wildlife.species>>>({ species: [], likely: 0, doubts: 0, moves: 0 });
	let folders = $state.raw<Awaited<ReturnType<typeof api.wildlife.folders>>>([]);

	const found = (s: string) => s.toLowerCase().includes(search.trim().toLowerCase());
	const byId = $derived(new Map(all.species.map(s => [s.id, s])));
	const nameOf = (id: number) => splitLatin(byId.get(id)?.name).common;
	const folderName = (album: string) => album.split('/').pop() || 'Library';
	const parents = (album: string) => album.split('/').slice(0, -1).join(' / ');

	const top = $derived<Entry[]>(listTab === 'folders' ? [] : [
		{ key: 'everything', name: 'Everything', icon: PawPrint, count: listLoading ? null : all.likely, hint: 'Every photo that is likely some species, by species' },
		{ key: 'doubts', name: 'Might be wrong', icon: HelpCircle, count: listLoading ? null : all.doubts, hint: 'Photos you approved as one species that look like another' },
	]);
	const items = $derived<Entry[]>(listTab === 'folders'
		? folders.filter(f => found(f.album)).map(f => ({ key: 'f:' + f.album, name: folderName(f.album), where: parents(f.album), icon: Folder, count: f.count,
			hint: `${f.album}: ${f.count} photos could be a species, ${f.suggested} of them likely` }))
		: all.species.filter(s => found(`${s.name} ${s.group}`)).map(s => {
			const { common, latin } = splitLatin(s.name);
			return { key: 'p:' + s.id, name: common, where: latin ? `${s.group} · ${latin}` : s.group, icon: Leaf, count: s.count,
				hint: `${s.suggested} likely, ${s.count - s.suggested} less likely (5% or more) · ${s.approved} approved` };
		}));

	async function loadList() {
		try {
			[all, folders] = await Promise.all([api.wildlife.species(), listTab === 'folders' ? api.wildlife.folders() : folders]);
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

	// ── The grid. Its views: p:<species id>, f:<folder>, everything, doubts ──
	const r = new Review<SpeciesTile>({
		lists: loadList,
		ask: async (view, skipped) => {
			const a = await api.wildlife.review({ tag_id: view.startsWith('p:') ? +view.slice(2) : null, album: view.startsWith('f:') ? view.slice(2) : null,
				doubts: view === 'doubts', limit: GRID + skipped });
			examples = a.examples;
			return a;
		},
	});
	const species = $derived(r.view.startsWith('p:') ? byId.get(+r.view.slice(2)) : undefined);
	const album = $derived(r.view.startsWith('f:') ? r.view.slice(2) : null);
	const doubts = $derived(r.view === 'doubts');
	const next = $derived((species || album !== null) ? items.find(e => e.count && !r.seen.has(e.key)) : undefined);
	const allOver = $derived(r.tiles.filter(r.over));
	let examples = $state.raw<Record<number, number[]>>({});   // approved photos of each species in the headings
	let preview = $state<number | null>(null);                 // the photo open full screen

	// ── What you can say of photos ──
	let naming = $state.raw<SpeciesTile[] | null>(null);       // being given another species
	const offered = $derived.by(() => {
		const best = new Map<number, SpeciesTile['also'][number]>();
		for (const a of naming?.flatMap(t => t.also) ?? []) if (a.sure > (best.get(a.id)?.sure ?? 0)) best.set(a.id, a);
		return [...best.values()].sort((a, b) => b.sure - a.sure).slice(0, 8);
	});

	/** Each photo shows the species its heading says, or all of them this one. */
	function approve(ts: SpeciesTile[], as?: { id: number; name: string }) {
		const picks = ts.map(({ photo_id, who, was }) => ({ photo_id, was, who: as?.id ?? who }));
		const one = new Set(picks.map(p => p.who)).size === 1;
		return r.save(`${ts.length} approved${one ? ` as ${as ? splitLatin(as.name).common : nameOf(ts[0].who)}` : ''}`, ts,
			() => api.wildlife.approve(picks), () => api.wildlife.approve(picks, true));
	}

	/** Not what the heading says: never offered as that again. An approved photo stays as it is. */
	function notIt(ts: SpeciesTile[]) {
		const picks = ts.map(({ photo_id, who }) => ({ photo_id, who }));
		const one = new Set(ts.map(t => t.who)).size === 1;
		return r.save(`${ts.length} ${doubts ? 'right as they are' : one ? `not ${nameOf(ts[0].who)}` : 'not those'}`, ts,
			() => api.wildlife.not(picks), () => api.wildlife.not(picks, true));
	}

	function notWildlife(ts: SpeciesTile[]) {
		if (doubts) return;
		const picks = ts.map(({ photo_id }) => ({ photo_id }));
		return r.save(`${ts.length} not wildlife`, ts, () => api.wildlife.not(picks), () => api.wildlife.not(picks, true));
	}

	/** The files of photos you said are another species than their folder's. */
	async function moveCorrected() {
		r.busy = true;
		try {
			const m = await api.wildlife.moves();
			const list = Object.entries(m.folders).sort();
			const lines = list.slice(0, 15).map(([f, n]) => `• ${f} · ${n}${m.new_folders.includes(f) ? ' (new folder)' : ''}`);
			if (list.length > 15) lines.push(`…and ${list.length - 15} more`);
			if (m.skipped.length) lines.push(`${m.skipped.length} stay: ${m.skipped[0].file} (${m.skipped[0].why})${m.skipped.length > 1 ? ', …' : ''}`);
			if (!m.to_file) return notify(lines.join('\n') || 'Nothing to move.');
			if (!(await ask(`Move ${m.to_file} photo${m.to_file === 1 ? '' : 's'} to the folder of the species you said ${m.to_file === 1 ? 'it shows' : 'they show'}?\n\n${lines.join('\n')}\n\n`
				+ 'Every version of a photo moves with it. Nothing is overwritten, and every move is logged in backend/data/file_moves.csv.', 'default'))) return;
			const res = await api.cull.file(m.photo_ids, false, true);
			const msg = `Moved ${res.filed?.length ?? 0} photos; keywords and file writing follow in Tasks`;
			if (res.errors?.length) notify(`${msg}\n${res.errors.length} failed: ${res.errors[0]}`, 'danger'); else toast(msg);
			r.refresh();
		} catch (e) {
			notify(`Could not move them: ${e instanceof Error ? e.message : e}`, 'danger');
		} finally {
			r.busy = false;
		}
	}

	function keydown(e: KeyboardEvent) {
		if (naming) { if (e.key === 'Escape') naming = null; return; }
		if (preview !== null) return;
		const rename = (ts: SpeciesTile[]) => { if (ts.length) naming = ts; };
		const skip = (ts: SpeciesTile[]) => r.skip(ts);
		r.keydown(e, { enter: ts => approve(ts), a: ts => approve(ts), w: notIt, o: rename, n: rename, i: notWildlife, x: skip, r: skip, s: skip }, next && (() => r.open(next.key)));
	}

	onMount(() => r.refresh());
</script>

<svelte:window onkeydown={keydown} />

{#if preview !== null}
	{@const i = r.tiles.findIndex(t => t.photo_id === preview)}
	<PhotoLightbox photoId={preview} onClose={() => { preview = null; r.refresh(); }}
		onPrev={i > 0 ? () => preview = r.tiles[i - 1].photo_id : undefined}
		onNext={i >= 0 && i < r.tiles.length - 1 ? () => preview = r.tiles[i + 1].photo_id : undefined} />
{/if}

{#if naming}
	{@const ts = naming}
	<div class="fixed inset-0 z-50 flex items-center justify-center">
		<button class="absolute inset-0 bg-black/70" aria-label="Close" onclick={() => naming = null}></button>
		<div class="relative bg-zinc-900 border border-zinc-700 rounded-xl shadow-2xl w-[30rem] max-w-[92vw] p-3" role="dialog" aria-modal="true" aria-label="Another species">
			<div class="flex gap-1.5 items-end">
				{#each ts.slice(0, 3) as t (t.id)}<img src="/media/thumbnail/{t.photo_id}?size=md" alt="" class="h-28 min-w-0 rounded object-contain bg-zinc-950" />{/each}
				{#if ts.length > 3}<span class="text-xs text-zinc-500 shrink-0">and {ts.length - 3} more</span>{/if}
			</div>
			<p class="text-xs text-zinc-400 mt-2">What {ts.length === 1 ? 'does this photo' : `do these ${ts.length} photos`} show?</p>
			<SpeciesPicker {offered} group={byId.get(ts[0].who)?.group} onPick={t => { approve(ts, t); naming = null; }}
				adds={'Makes the tag "Common (Latin)" and approves these photos as it.'} />
		</div>
	</div>
{/if}

{#snippet approved(id: number)}
	{@const photos = examples[id] ?? []}
	{#if photos.length}
		<div class="relative rounded-lg overflow-hidden border border-sky-900 bg-zinc-900 aspect-[4/3] grid gap-px {photos.length > 1 ? 'grid-cols-2' : ''} {photos.length > 2 ? 'grid-rows-2' : ''}">
			{#each photos as p (p)}
				<button onclick={() => preview = p} title="Approved as {nameOf(id)}: click to open" class="min-h-0 min-w-0 overflow-hidden">
					<img src="/media/thumbnail/{p}?size=md" alt="Approved as {nameOf(id)}" class="w-full h-full object-cover" loading="lazy" draggable="false" /></button>
			{/each}
			<span class="absolute top-1 left-1 right-1 pointer-events-none"><span class="inline-block max-w-full truncate text-[10px] font-semibold px-1.5 py-0.5 rounded bg-sky-900/90 text-sky-100">
				{doubts ? nameOf(id) : 'Approved'}</span></span>
		</div>
	{/if}
{/snippet}

<div class="flex flex-col h-full bg-zinc-950">
	<div class="shrink-0 px-5 py-3 border-b border-zinc-800 bg-zinc-900/50 flex items-center gap-3 flex-wrap">
		<PawPrint size={20} class="text-emerald-400" />
		<h1 class="text-base font-semibold text-zinc-100">Wildlife Review</h1>
		<span class="text-xs text-zinc-400 bg-zinc-800 px-2 py-0.5 rounded-full">{all.likely.toLocaleString()} likely a species</span>
		{#if all.doubts}<span class="text-xs text-amber-400 bg-amber-400/10 px-2 py-0.5 rounded-full">{all.doubts.toLocaleString()} might be wrong</span>{/if}
		{#if all.moves}
			<button onclick={moveCorrected} disabled={r.busy} title="The photos you said are another species than their folder's"
				class="{btn} ml-auto bg-violet-600 hover:bg-violet-500 text-white"><FolderInput size={12} /> Move {all.moves} to their species' folder…</button>
		{/if}
	</div>

	<ReviewTool {r} tabs={[['species', 'Species'], ['folders', 'Folders']]} tab={listTab} onTab={showList} bind:search {top} {items}
		listing={listLoading ? 'Looking at every photo…' : ''} none={listTab === 'species' ? 'No species by that name' : 'No folder with photos to review'}
		onOpen={key => r.view === key || r.open(key)} {next}
		title={r.view === 'everything' ? 'Everything' : doubts ? 'Might be wrong' : album !== null ? folderName(album) : species?.name ?? ''}
		where={album?.includes('/') ? `in ${parents(album)}` : species?.group ?? ''}
		slider={!doubts} size={$thumbSizeStore} shape="aspect-[4/3]"
		done={species ? 'No photo without a species looks like it' : 'Nothing left to review here'} onPhoto={t => preview = t.photo_id} tip={t => t.file}>
		{#snippet bar()}
			{#if species?.approved}
				<a href="/photos?tab=tags&tag_id={species.id}" class="text-xs text-sky-300 hover:underline">{species.approved.toLocaleString()} approved</a>
			{/if}
		{/snippet}
		{#snippet actions()}
			<!-- off while photos are selected, so it is not taken for "selected" -->
			{#if !doubts}
				<button onclick={() => approve(allOver)} disabled={!allOver.length || r.busy || r.picked.size > 0} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white">
					<Check size={12} /> Approve all {allOver.length}</button>
			{/if}
		{/snippet}
		{#snippet start()}
			<div class="flex flex-col items-center justify-center h-full gap-3 text-zinc-600 px-6 text-center">
				<PawPrint size={48} />
				<p class="text-sm font-medium text-zinc-400">Start with Everything: every photo that is likely some species, by species</p>
				<p class="text-xs text-zinc-500 max-w-md">Then a species of its own for the less likely ones, Folders, to finish one folder at a time, and Might be wrong, for photos you approved that look like another species.</p>
			</div>
		{/snippet}
		{#snippet hint()}
			{#if doubts}Approved as the first, but they look like the second. "It's…" changes the tag; the button at the top then moves the files to that species' folder.
			{:else}The first tile of each shows photos you approved.{/if}
			Click or drag to select · Shift-click for a run · Ctrl+A all · Enter/A {doubts ? "it's the second" : 'approve'} · W {doubts ? 'right as it is' : 'not this species'} · O another species · X skip{doubts ? '' : ' · I not wildlife'} · Ctrl+Z undo · ← → move
		{/snippet}
		{#snippet heading(b)}
			{#each b.name.split(' → ') as name, i}{i ? ' → ' : ''}<Latin {name} />{/each}
		{/snippet}
		{#snippet blockActions(b)}
			{@const ok = b.tiles.filter(r.over)}
			{#if doubts}
				<button onclick={() => approve(b.tiles)} disabled={r.busy} class="{small} bg-emerald-700 hover:bg-emerald-600 text-white"><Check size={11} /> It's {nameOf(b.who!)}</button>
				<button onclick={() => notIt(b.tiles)} disabled={r.busy} class="{small} bg-zinc-800 hover:bg-zinc-700 text-zinc-300">Right as {b.tiles.length === 1 ? 'it is' : 'they are'}</button>
			{:else if !species}
				<button onclick={() => approve(ok)} disabled={r.busy || !ok.length} title="Those at or above the slider" class="{small} bg-emerald-700 hover:bg-emerald-600 text-white"><Check size={11} /> Approve {ok.length}</button>
			{/if}
		{/snippet}
		{#snippet first(b)}
			{#if doubts && b.tiles[0].was}{@render approved(b.tiles[0].was)}{/if}
			{@render approved(b.who!)}
		{/snippet}
		{#snippet image(t)}
			<!-- a video has no larger picture than md -->
			<img src="/media/thumbnail/{t.photo_id}?size={getThumbSize($thumbSizeStore)}" alt={nameOf(t.who)} class="w-full h-full object-contain" loading="lazy" draggable="false"
				onerror={e => { const img = e.currentTarget as HTMLImageElement; if (!img.src.endsWith('md')) img.src = `/media/thumbnail/${t.photo_id}?size=md`; }} />
		{/snippet}
		{#snippet tileActions(t)}
			<button data-act onclick={() => approve([t])} title={doubts ? `It's ${nameOf(t.who)}` : `Yes, ${nameOf(t.who)}`}
				class="flex-1 py-1.5 flex items-center justify-center text-emerald-400 hover:bg-emerald-500/20"><Check size={14} /></button>
			<button data-act onclick={() => notIt([t])} title={doubts ? `Right as it is: ${nameOf(t.was!)}` : `Not ${nameOf(t.who)}`}
				class="flex-1 py-1.5 flex items-center justify-center text-red-400 hover:bg-red-500/20"><CircleOff size={13} /></button>
			<button data-act onclick={() => naming = [t]} title="Another species…"
				class="flex-1 py-1.5 flex items-center justify-center text-sky-300 hover:bg-sky-500/20"><Search size={13} /></button>
			<button data-act onclick={() => r.skip([t])} title="Skip"
				class="flex-1 py-1.5 flex items-center justify-center text-zinc-300 hover:bg-zinc-700/50"><X size={14} /></button>
		{/snippet}
		{#snippet selection(picked)}
			{@const one = new Set(picked.map(t => t.who)).size === 1 ? nameOf(picked[0].who) : ''}
			<button onclick={() => approve(picked)} disabled={r.busy} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white">
				<Check size={12} /> {doubts ? `It's ${one || 'the second, each as its heading says'}` : one ? `Approve as ${one}` : 'Approve, each as its heading says'}</button>
			<button onclick={() => notIt(picked)} disabled={r.busy} class="{btn} bg-zinc-700 {doubts ? 'hover:bg-zinc-600' : 'hover:bg-red-700'} text-zinc-200">
				{#if doubts}Right as they are{:else}<CircleOff size={12} /> Not {one || 'those'}{/if}</button>
			<button onclick={() => naming = picked} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-zinc-600 text-zinc-200"><Search size={12} /> Another species…</button>
			<button onclick={() => r.skip(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-zinc-600 text-zinc-200">Skip</button>
			{#if !doubts}<button onclick={() => notWildlife(picked)} disabled={r.busy} class="{btn} bg-zinc-700 hover:bg-amber-700 text-zinc-200">Not wildlife</button>{/if}
		{/snippet}
	</ReviewTool>
</div>
