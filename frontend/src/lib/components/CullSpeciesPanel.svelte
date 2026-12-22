<script lang="ts">
	// Cull mode's species picker. fernKam's own guess (BioCLIP's nearest tagged photos) comes first,
	// with one key to accept it; then the species you used lately; then a search across every
	// species; and Wildlife's groups to browse (Birds › Herons › ...) when you need them.
	// Picking applies the tag to the scope chosen here; the page does the applying.
	import Latin from '$lib/components/Latin.svelte';
	import { splitLatin } from '$lib/latin';
	import { onMount } from 'svelte';
	import { api, type CullPhoto, type CullTag } from '$lib/api';
	import { X, ChevronLeft, ChevronRight, ChevronDown, Loader } from '@lucide/svelte';

	let {
		info,
		loading = false,
		scope = $bindable<'photo' | 'burst' | 'kept'>('photo'),
		recent = [],
		searchEl = $bindable<HTMLInputElement | undefined>(undefined),
		onApply,
		onRemove,
	}: {
		info: CullPhoto | null;
		loading?: boolean;
		scope?: 'photo' | 'burst' | 'kept';
		recent?: { id: number; name: string }[];
		searchEl?: HTMLInputElement;
		onApply: (tag: { id: number; name: string }) => void;
		onRemove: (tagId: number) => void;
	} = $props();

	let groups = $state<CullTag[]>([]);
	let trail = $state<CullTag[]>([]);          // groups opened, outermost first
	let list = $state<CullTag[]>([]);
	let filter = $state('');
	let q = $state('');
	let hits = $state<CullTag[]>([]);
	let browse = $state(false);                  // the group list stays closed until you ask for it
	let searchAbort: AbortController | null = null;

	onMount(async () => { groups = await api.cull.groups(); });

	async function open(t: CullTag) {
		trail = [...trail, t];
		filter = '';
		list = await api.cull.species({ group_id: t.id });
	}
	async function back() {
		trail = trail.slice(0, -1);
		filter = '';
		list = trail.length ? await api.cull.species({ group_id: trail[trail.length - 1].id }) : [];
	}

	let timer: ReturnType<typeof setTimeout>;
	$effect(() => {
		const term = q.trim();
		clearTimeout(timer);
		if (!term) { hits = []; return; }
		timer = setTimeout(async () => {
			searchAbort?.abort();
			searchAbort = new AbortController();
			try { hits = await api.cull.species({ q: term }, searchAbort.signal); } catch { /* superseded */ }
		}, 200);
	});

	const shown = $derived(filter.trim()
		? list.filter(t => t.name.toLowerCase().includes(filter.trim().toLowerCase())) : list);

	function pick(t: CullTag) {
		if (t.kids) { open(t); return; }
		onApply({ id: t.id, name: t.name });
	}

	const guess = $derived(info?.suggestions[0] ?? null);
	const guessName = $derived(splitLatin(guess?.name));
	const onShot = $derived(!!guess && !!info?.species.some(s => s.id === guess.id));
	// "Last" (key A) is the first of the recent species; don't offer the guess twice.
	const recents = $derived(recent.filter(r => r.id !== guess?.id).slice(0, 5));

	const btn = 'w-full text-left px-2 py-1 rounded hover:bg-zinc-800 text-zinc-200 truncate';
</script>

<aside class="w-80 shrink-0 border-l border-zinc-800 bg-zinc-950 flex flex-col text-xs text-zinc-300 min-h-0">
	<div class="px-3 pt-2 pb-1 flex items-center justify-between">
		<span class="font-semibold text-zinc-100 text-sm">Species</span>
		<span class="flex rounded overflow-hidden border border-zinc-700" title="What a pick applies to">
			{#each [['photo', 'This photo'], ['burst', 'Burst'], ['kept', 'All kept']] as [k, label] (k)}
				<button onclick={() => scope = k as typeof scope}
					class="px-1.5 py-0.5 text-[10px] {scope === k ? 'bg-violet-600 text-white' : 'text-zinc-400 hover:bg-zinc-800'}">{label}</button>
			{/each}
		</span>
	</div>

	<!-- On this photo now -->
	<div class="px-3 py-1 flex flex-wrap gap-1 min-h-[1.75rem] items-center">
		{#if loading}<Loader size={12} class="animate-spin text-zinc-500" />{/if}
		{#each info?.species ?? [] as s (s.id)}
			<span class="flex items-center gap-1 rounded-full pl-2 pr-1 py-0.5 {s.approved ? 'bg-emerald-700/40 text-emerald-200' : 'bg-zinc-800 text-zinc-400'}"
				title={s.approved ? 'Approved' : 'Unverified (from the file or a workflow)'}>
				<Latin name={s.name} />
				<button onclick={() => onRemove(s.id)} class="rounded-full hover:bg-black/30 p-0.5" title="Remove from this shot"><X size={10} /></button>
			</span>
		{:else}
			{#if !loading}<span class="text-zinc-500">No species yet</span>{/if}
		{/each}
	</div>

	<!-- fernKam's guess: the nearest tagged photos agree on this species -->
	{#if guess}
		<div class="mx-3 my-1 rounded-lg border border-violet-500/60 bg-violet-500/10 p-3">
			<div class="text-[11px] text-zinc-400">fernKam's guess · {Math.round(guess.share * 100)}%</div>
			<div class="text-[15px] font-semibold text-zinc-100 leading-snug mt-0.5">{guessName.common}</div>
			{#if guessName.latin}<div class="text-xs text-zinc-300 italic">{guessName.latin}</div>{/if}
			<div class="flex items-center gap-2 mt-2.5">
				<button onclick={() => onApply(guess)} disabled={onShot}
					class="px-3 py-1 rounded bg-emerald-700 hover:bg-emerald-600 text-white text-xs font-medium disabled:opacity-40 flex items-center gap-1.5"
					title="Tag {scope === 'photo' ? 'this photo' : scope === 'burst' ? 'this burst' : 'every kept photo'} as {guess.name}  (Enter)">
					Accept <kbd class="px-1 rounded bg-black/30 text-[10px] font-mono">Enter</kbd>
				</button>
				{#if onShot}<span class="text-[11px] text-emerald-300">on this shot</span>{/if}
			</div>
		</div>
		{#if info && info.suggestions.length > 1}
			<div class="px-3 pt-1 text-[11px] text-zinc-400">Also looks like</div>
			<div class="px-1.5 pb-1">
				{#each info.suggestions.slice(1) as s (s.id)}
					<button class={btn} onclick={() => onApply(s)} title="{s.group} · {Math.round(s.share * 100)}% of the nearest tagged photos">
						<Latin name={s.name} /> <span class="text-zinc-400">{Math.round(s.share * 100)}%</span>
					</button>
				{/each}
			</div>
		{/if}
	{/if}

	<!-- Species you used lately; the first is key A -->
	{#if recents.length}
		<div class="px-3 pt-1 text-[11px] text-zinc-400">Recent</div>
		<div class="px-3 pb-1 flex flex-wrap gap-1">
			{#each recents as r (r.id)}
				<button onclick={() => onApply(r)} title={r.id === recent[0]?.id ? 'The species you picked last (key A)' : r.name}
					class="px-2 py-0.5 rounded-full bg-zinc-800 hover:bg-zinc-700 text-zinc-200 max-w-full truncate"><Latin name={r.name} /></button>
			{/each}
		</div>
	{/if}

	<!-- Search everything -->
	<div class="px-3 py-1">
		<input bind:this={searchEl} bind:value={q} placeholder="Search species… (S)"
			class="w-full bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-xs text-zinc-100 placeholder:text-zinc-500 focus:outline-none focus:border-violet-500" />
	</div>

	<div class="flex-1 overflow-y-auto px-1.5 pb-2 min-h-0">
		{#if q.trim()}
			{#each hits as t (t.id)}
				<button class={btn} onclick={() => pick(t)}><Latin name={t.name} /> <span class="text-zinc-400">{t.group}</span></button>
			{:else}
				<p class="px-2 py-1 text-zinc-500">No species match. Add new ones in the Tags tab.</p>
			{/each}
		{:else if !browse && !trail.length}
			<button onclick={() => browse = true} class="flex items-center gap-1 px-2 py-1 text-zinc-400 hover:text-zinc-100">
				<ChevronRight size={13} /> Browse groups <span class="text-zinc-500">({groups.length})</span>
			</button>
		{:else if trail.length}
			<div class="flex items-center gap-1 px-1 py-1 text-zinc-400">
				<button onclick={back} class="p-0.5 rounded hover:bg-zinc-800" title="Back"><ChevronLeft size={14} /></button>
				<span class="truncate">{trail.map(t => t.name).join(' › ')}</span>
			</div>
			{#if list.length > 12}
				<input bind:value={filter} placeholder="Filter {trail[trail.length - 1].name}…"
					class="w-full mb-1 bg-zinc-900 border border-zinc-800 rounded px-2 py-1 text-xs text-zinc-100 placeholder:text-zinc-500 focus:outline-none" />
			{/if}
			{#each shown as t (t.id)}
				<button class={btn} onclick={() => pick(t)}><Latin name={t.name} />{#if t.kids}<span class="text-zinc-400"> › {t.kids}</span>{/if}</button>
			{/each}
		{:else}
			<button onclick={() => browse = false} class="flex items-center gap-1 px-2 py-1 mb-1 text-zinc-400 hover:text-zinc-100">
				<ChevronDown size={13} /> Browse groups
			</button>
			<div class="grid grid-cols-2 gap-1">
				{#each groups as g (g.id)}
					<button class="text-left px-2 py-1 rounded bg-zinc-900 hover:bg-zinc-800 text-zinc-200 truncate" onclick={() => open(g)}>
						{g.name} <span class="text-zinc-400">{g.n}</span>
					</button>
				{/each}
			</div>
		{/if}
	</div>
</aside>
