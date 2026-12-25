<script lang="ts">
	// Duplicates › copies by picture, one view at a time: inside the staging folders, staging
	// against the library, and inside the library. Tick the copies, move them to the Recycle Bin.
	import { onDestroy, onMount } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { api, type CopyExtra, type CopyGroup, type CopyPhoto, type CopyView } from '$lib/api';
	import { ask, notify } from '$lib/dialog.svelte';
	import { formatBytes } from '$lib/format';
	import { Search, Trash2, Video } from '@lucide/svelte';

	let { view, folders, onOpen }: { view: CopyView; folders: string[]; onOpen: (photoId: number) => void } = $props();

	const PAGE = 50;
	let groups = $state<CopyGroup[]>([]);
	let checked = $state(0);
	let checkedAt = $state<string | null>(null);
	let progress = $state<string | null>(null);
	let minScore = $state(97);
	let shown = $state(PAGE);
	const chosen = new SvelteSet<number>();
	let alive = true;
	onDestroy(() => alive = false);

	const staging = $derived(folders.join(', '));
	const about = $derived({
		staging: `Finds photos that are in ${staging} more than once. Other frames of a shot show too, unticked, for thinning.`,
		incoming: `Finds photos in ${staging} that are already in your library.`,
		library: `Finds the same photo filed twice outside ${staging}: identical files and re-saved or resized copies. Other frames of a shot, stacks and Flickr copies are left out.`
	}[view]);

	const rows = $derived(groups
		.map(g => ({ keep: g.keep, extras: g.extras.filter(e => e.score * 100 >= minScore) }))
		.filter(g => g.extras.length));
	const picked = $derived(rows.flatMap(g => [g.keep, ...g.extras]).filter(p => chosen.has(p.id)));
	const pickedBytes = $derived(picked.reduce((n, p) => n + (p.file_size ?? 0), 0));
	const emptied = $derived(rows.some(g => chosen.has(g.keep.id) && g.extras.every(e => chosen.has(e.id))));

	// Ticked to start with: what loses nothing. In the library, only true repeats.
	const sure = (e: CopyExtra) => e.kind === 'identical' || e.kind === 'same' || (e.kind === 'smaller' && view !== 'library');
	function tick(which: (e: CopyExtra) => boolean) {
		chosen.clear();
		for (const g of rows) for (const e of g.extras) if (which(e)) chosen.add(e.id);
	}
	const toggle = (id: number) => chosen.has(id) ? chosen.delete(id) : chosen.add(id);

	function label(e: CopyExtra): string {
		const same = `${Math.floor(e.score * 100)}% the same`;
		if (e.kind === 'identical') return 'Identical file';
		if (e.kind === 'same') return 'Same picture';
		return e.kind === 'smaller' ? `Smaller copy · ${same}` : `${e.why} · ${same}`;
	}

	async function load(fresh: boolean) {
		const data = await api.dedup.visual(view);
		groups = data.groups;
		checked = data.checked;
		checkedAt = data.checked_at;
		if (fresh) {
			shown = PAGE;
			tick(sure);
		}
	}

	/** Start (or pick up) a task, show how it goes, then reload. */
	async function run(start: () => Promise<{ task_id: string }>, failed: string, fresh: boolean) {
		if (progress !== null) return;
		progress = 'Starting…';
		try {
			const { task_id } = await start();
			while (alive) {
				await new Promise(r => setTimeout(r, 1000));
				const t = await api.sync.task(task_id);
				if (t?.status === 'running') { progress = t.message; continue; }
				if (t && (t.status === 'failed' || !fresh)) notify(t.message);
				break;
			}
			await load(fresh);
		} catch (e) {
			notify(`${failed}: ${e}`);
		} finally {
			progress = null;
		}
	}
	const check = () => run(() => api.dedup.visualCheck(view === 'library' ? 'library' : 'staging'), 'Could not look for copies', true);

	async function bin() {
		const ids = picked.map(p => p.id);
		if (!ids.length || emptied) return;
		if (!(await ask(`Move ${ids.length.toLocaleString()} file${ids.length > 1 ? 's' : ''} (${formatBytes(pickedBytes)}) to the Recycle Bin?\n\nEvery group keeps at least one, and their ratings and tags move to it.`))) return;
		await run(() => api.dedup.visualTrash(view, ids), 'Could not move them', false);
	}

	onMount(async () => {
		await load(true).catch(e => notify(`Could not load: ${e}`));
		const running = await api.sync.tasks()
			.then(r => r.tasks.find(t => t.task_type === 'visual_duplicates' && t.status === 'running'))
			.catch(() => undefined);
		if (running) run(async () => ({ task_id: running.id }), 'Could not follow the check', true);
	});
</script>

{#snippet tile(p: CopyPhoto, tickable: boolean)}
	<button ondblclick={() => onOpen(p.id)} title="Double-click to view full-screen"
		class="block relative rounded {chosen.has(p.id) ? 'ring-2 ring-red-500' : ''}">
		<img src="/media/thumbnail/{p.id}?size=sm" alt={p.filename} loading="lazy"
			class="w-44 h-44 object-contain rounded bg-zinc-950" />
		{#if p.media_type === 'video'}<Video size={14} class="absolute bottom-1 right-1 text-white drop-shadow" />{/if}
	</button>
	{#if tickable}
		<label class="mt-1 flex items-center gap-1.5 text-xs cursor-pointer {chosen.has(p.id) ? 'text-red-300' : 'text-zinc-400'}">
			<input type="checkbox" checked={chosen.has(p.id)} onchange={() => toggle(p.id)} class="accent-red-500" /> Delete
		</label>
	{/if}
	<p class="mt-1 text-xs text-zinc-200 truncate" title={p.filename}>{p.filename}</p>
	<p class="text-[11px] text-zinc-500 truncate" title={p.album_path}>{p.album_path}</p>
	<p class="text-[11px] text-zinc-600">
		{p.width && p.height ? `${p.width}×${p.height} · ` : ''}{formatBytes(p.file_size)}{p.taken_at ? ` · ${new Date(p.taken_at).toLocaleDateString()}` : ''}
	</p>
{/snippet}

<div class="shrink-0 px-5 py-2 bg-zinc-900/30 border-b border-zinc-800/50 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-zinc-400">
	<button onclick={check} disabled={progress !== null}
		title={view === 'library' ? 'Takes a while: every photo is compared' : 'Reads the staging folders for new files first'}
		class="flex items-center gap-1.5 px-3 py-1.5 rounded bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-50">
		<Search size={12} /> {view === 'library' ? 'Check the library' : 'Check staging'}
	</button>
	<label class="flex items-center gap-2" title="100% is the same picture. Lower shows more edits.">
		Match at least <input type="range" min="90" max="99" bind:value={minScore} class="w-28 accent-amber-500" />
		<span class="w-8 text-zinc-200">{minScore}%</span>
	</label>
	<span class="ml-auto">
		{#if progress !== null}
			<span class="text-amber-400">{progress}</span>
		{:else if checkedAt}
			<span class="text-zinc-200 font-medium">{rows.length.toLocaleString()}</span> groups · {checked.toLocaleString()} pictures checked {new Date(checkedAt).toLocaleString()}
		{/if}
	</span>
</div>

{#if rows.length}
	<div class="shrink-0 px-5 py-2 border-b border-zinc-800/50 flex flex-wrap items-center gap-2 text-xs">
		<button onclick={() => tick(sure)} title="Identical files, the same picture{view === 'library' ? '' : ' and smaller copies'}"
			class="px-2.5 py-1.5 rounded bg-zinc-800 hover:bg-zinc-700 text-zinc-300">Tick sure copies</button>
		<button onclick={() => tick(() => true)} title="Everything but the one kept in each group"
			class="px-2.5 py-1.5 rounded bg-zinc-800 hover:bg-zinc-700 text-zinc-300">Tick all but the best</button>
		<button onclick={() => chosen.clear()} class="px-2.5 py-1.5 rounded bg-zinc-800 hover:bg-zinc-700 text-zinc-300">Untick all</button>
		<span class="ml-auto flex items-center gap-3">
			{#if emptied}<span class="text-amber-400">Keep at least one in every group</span>{/if}
			<button onclick={bin} disabled={!picked.length || emptied || progress !== null}
				class="flex items-center gap-1.5 px-3 py-1.5 rounded bg-red-600 hover:bg-red-500 text-white disabled:opacity-50">
				<Trash2 size={12} /> Move {picked.length.toLocaleString()} to Recycle Bin ({formatBytes(pickedBytes)})
			</button>
		</span>
	</div>
{/if}

<div class="flex-1 overflow-y-auto p-5">
	{#if !rows.length}
		<p class="text-sm text-zinc-500 text-center mt-16">
			{checkedAt ? `No copies at ${minScore}% or more.` : about}
		</p>
	{:else}
		<div class="space-y-3">
			{#each rows.slice(0, shown) as g (g.keep.id)}
				<div class="bg-zinc-900 border border-zinc-800 rounded-lg p-3 flex gap-4 overflow-x-auto">
					<div class="w-44 shrink-0">
						<p class="mb-1 text-[11px] font-medium text-emerald-400">{view === 'incoming' ? 'In your library' : 'Best: kept'}</p>
						{@render tile(g.keep, view !== 'incoming')}
						{#if g.extras.length > 1}
							<button onclick={() => g.extras.forEach(e => chosen.add(e.id))}
								class="mt-1.5 px-2 py-1 text-[11px] rounded bg-zinc-800 hover:bg-zinc-700 text-zinc-300">Tick the other {g.extras.length}</button>
						{/if}
					</div>
					<div class="w-px shrink-0 bg-zinc-800"></div>
					{#each g.extras as e (e.id)}
						<div class="w-44 shrink-0">
							<p class="mb-1 text-[11px] truncate {e.kind === 'check' ? 'text-amber-400' : 'text-zinc-400'}" title={label(e)}>{label(e)}</p>
							{@render tile(e, true)}
						</div>
					{/each}
				</div>
			{/each}
		</div>
		{#if rows.length > shown}
			<div class="flex justify-center py-4">
				<button onclick={() => shown += PAGE} class="px-4 py-2 text-xs rounded bg-zinc-700 hover:bg-zinc-600 text-zinc-300">
					Show more ({(rows.length - shown).toLocaleString()} left)
				</button>
			</div>
		{/if}
	{/if}
</div>
