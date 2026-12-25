<script module lang="ts">
	let lastGroup = 0;   // where a new species went last
</script>

<script lang="ts">
	// Choose a species for some photos: one of those offered, any other by name, or a new one ("Common (Latin)" under a
	// Wildlife group). File shoots and Wildlife Review.
	import { api, type CullTag } from '$lib/api';
	import { notify, toast } from '$lib/dialog.svelte';
	import Latin from '$lib/components/Latin.svelte';

	let { offered, group = '', adds, onPick }: {
		offered: { id: number; name: string; sure?: number }[];   // before you type
		group?: string;                                           // the group a new one starts in
		adds: string;                                             // what adding one does
		onPick: (t: { id: number; name: string }) => unknown;
	} = $props();

	let q = $state('');
	let found = $state<CullTag[]>([]);
	let adding = $state(false);
	let nw = $state({ common: '', latin: '', group: 0, sub: 0 });
	let groups = $state<CullTag[]>([]);   // Wildlife's groups
	let subs = $state<CullTag[]>([]);     // the chosen group's sub-groups

	const shown = $derived<{ id: number; name: string; sure?: number }[]>(q.trim() ? found.slice(0, 12) : offered);
	const focus = (el: HTMLElement) => el.focus();   // autofocus doesn't fire on inserted inputs
	const field = 'w-full bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-xs text-zinc-200 placeholder-zinc-500 focus:outline-none focus:border-violet-500';

	$effect(() => {
		const s = q.trim();
		if (!s) { found = []; return; }
		const ctl = new AbortController();
		const t = setTimeout(() => api.cull.species({ q: s }, ctl.signal).then(r => found = r).catch(() => {}), 150);
		return () => { clearTimeout(t); ctl.abort(); };
	});

	async function loadSubs() {
		nw.sub = 0;
		subs = nw.group ? (await api.cull.species({ group_id: nw.group })).filter(t => t.kids) : [];
	}

	// What you typed fills the form ("Common (Latin)", as a folder is named, fills both boxes).
	async function openNew() {
		const m = q.trim().match(/^(.+?)\s*\(([^()]+)\)$/);
		[nw.common, nw.latin] = m ? [m[1], m[2]] : [q.trim(), ''];
		adding = true;
		groups = await api.cull.groups();
		nw.group = groups.find(g => g.name === group)?.id || lastGroup || groups[0]?.id || 0;
		loadSubs();
	}

	async function add() {
		try {
			const t = await api.cull.addSpecies({ common: nw.common, latin: nw.latin, parent_id: nw.sub || nw.group });
			lastGroup = nw.group;
			toast(t.created ? `Added ${t.name}` : `${t.name} is already a tag: using it`);
			if (t.note) toast(t.note, 'danger');
			await onPick(t);
		} catch (e) {
			notify(`Could not add the species: ${e instanceof Error ? e.message : e}`, 'danger');
		}
	}
</script>

<div class="mt-2 text-xs">
	<input use:focus bind:value={q} placeholder="Type a species: treefrog, egret, crayfish…"
		onkeydown={(e) => { if (e.key === 'Enter' && found[0]) onPick(found[0]); }}
		class="w-full bg-zinc-950 border border-violet-600 rounded px-2 py-1 text-xs text-zinc-200 placeholder-zinc-500 focus:outline-none" />
	<div class="flex flex-wrap gap-1 mt-1">
		{#each shown as t (t.id)}
			<button onclick={() => onPick(t)} class="text-[11px] px-2 py-0.5 rounded-full bg-zinc-800 text-zinc-300 hover:bg-zinc-700">
				<Latin name={t.name} />{t.sure != null ? ` ${Math.round(t.sure * 100)}%` : ''}</button>
		{/each}
		{#if q.trim() && !found.length}<span class="text-[11px] text-zinc-500">No species tag matches.</span>{/if}
		<button onclick={openNew} class="text-[11px] px-2 py-0.5 rounded-full border border-dashed border-violet-500 text-violet-300 hover:bg-violet-950">+ New species…</button>
	</div>
	{#if adding}
		<form onsubmit={(e) => { e.preventDefault(); add(); }} class="mt-2 rounded border border-violet-700 bg-zinc-950 p-2 space-y-1.5">
			<div class="grid grid-cols-2 gap-1.5">
				<input use:focus bind:value={nw.common} placeholder="Common name" class={field} />
				<input bind:value={nw.latin} placeholder="Latin: Genus species" class={field} />
			</div>
			<div class="flex gap-1.5">
				<select bind:value={nw.group} onchange={loadSubs} class={field}>
					{#each groups as g (g.id)}<option value={g.id}>{g.name}</option>{/each}
				</select>
				{#if subs.length}
					<select bind:value={nw.sub} class={field}>
						<option value={0}>no sub-group</option>
						{#each subs as s (s.id)}<option value={s.id}>{s.name}</option>{/each}
					</select>
				{/if}
			</div>
			<p class="text-[11px] text-zinc-500">{adds}</p>
			<div class="flex gap-1.5">
				<button type="submit" disabled={!nw.common.trim() || !nw.latin.trim() || !nw.group}
					class="px-2 py-1 rounded bg-violet-600 hover:bg-violet-500 text-white disabled:opacity-40">Add and use</button>
				<button type="button" onclick={() => adding = false} class="px-2 py-1 rounded bg-zinc-800 text-zinc-300">Cancel</button>
			</div>
		</form>
	{/if}
</div>
