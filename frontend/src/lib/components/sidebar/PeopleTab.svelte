<script lang="ts">
	import { page } from '$app/stores';
	import { goto } from '$app/navigation';
	import { api, type TagOut } from '$lib/api';
	import { User, Search, Edit2 } from '@lucide/svelte';
	import { notify } from '$lib/dialog.svelte';
	import { focusAndSelect } from '$lib/a11y';
	import { buildFilterUrl } from '$lib/shellFilters';

	let selectedPersonTagId = $derived(Number($page.url.searchParams.get('person_tag_id')) || null);

	let people = $state<TagOut[]>([]);
	let loading = $state(true);
	let search = $state('');

	let filtered = $derived(
		search.trim()
			? people.filter(p => p.name.toLowerCase().includes(search.toLowerCase()))
			: people
	);

	async function loadPeople() {
		loading = true;
		const tags = await api.tags.list({ flat: true });
		people = tags.filter(t => t.is_person).sort((a, b) => a.name.localeCompare(b.name));
		loading = false;
	}

	loadPeople();

	function selectPerson(tag: TagOut) {
		goto(buildFilterUrl($page.url, 'people', { person_tag_id: tag.id }));
	}

	let editing = $state<TagOut | null>(null);
	let editName = $state('');

	function startRename(tag: TagOut) { editing = tag; editName = tag.name; }

	async function saveRename() {
		const name = editName.trim();
		if (!editing || !name || name === editing.name) { editing = null; return; }
		try {
			await api.people.rename(editing.id, name);
			editing = null;
			await loadPeople();
		} catch (e) {
			const message = e instanceof Error ? e.message : String(e);
			notify(message.startsWith('409') ? `The name "${name}" is already in use.` : message, 'danger');
		}
	}
</script>

<div class="px-2 py-2 border-b border-zinc-800 flex gap-1 shrink-0">
	<div class="relative flex-1">
		<Search size={11} class="absolute left-2 top-1/2 -translate-y-1/2 text-zinc-600" />
		<input
			type="search"
			placeholder="Filter…"
			class="w-full pl-6 pr-2 py-1 text-xs bg-zinc-800 border border-zinc-700 rounded text-zinc-300 placeholder:text-zinc-600 focus:outline-none focus:ring-1 focus:ring-amber-500"
			bind:value={search}
		/>
	</div>
</div>

<div class="flex-1 overflow-y-auto py-1">
	{#if loading}
		<div class="flex items-center justify-center py-8 text-zinc-600 text-xs gap-1.5">
			<div class="w-3 h-3 border border-zinc-600 border-t-amber-400 rounded-full animate-spin"></div>
			Loading…
		</div>
	{:else if filtered.length === 0}
		<div class="flex items-center justify-center py-8 text-zinc-600 text-xs">No people found</div>
	{:else}
		{#each filtered as p (p.id)}
			{@const isSelected = selectedPersonTagId === p.id}
			<div class="group flex items-center transition-colors {isSelected ? 'bg-amber-500/15' : 'hover:bg-zinc-800'}">
				<button
					onclick={() => selectPerson(p)}
					class="flex-1 min-w-0 flex items-center gap-1.5 px-3 py-1.5 text-xs text-left
						{isSelected ? 'text-amber-300' : 'text-zinc-300 hover:text-white'}"
				>
					<User size={12} class="shrink-0 {isSelected ? 'text-amber-400' : 'text-sky-400'}" />
					<span class="flex-1 truncate">{p.name}</span>
				</button>
				<button onclick={() => startRename(p)} title="Rename"
					class="p-0.5 mr-2 shrink-0 hidden group-hover:block group-focus-within:block text-zinc-500 hover:text-zinc-200 rounded"
				><Edit2 size={11} /></button>
			</div>
		{/each}
	{/if}
</div>

{#if editing}
	<div class="fixed inset-0 bg-black/50 flex items-center justify-center z-50">
		<form class="bg-zinc-900 rounded-lg p-5 w-80 border border-zinc-800" onsubmit={(e) => { e.preventDefault(); saveRename(); }}>
			<h2 class="text-sm font-semibold text-zinc-100 mb-3">Rename Person</h2>
			<input type="text" bind:value={editName} use:focusAndSelect placeholder="Name"
				onkeydown={(e) => { if (e.key === 'Escape') editing = null; }}
				class="w-full bg-zinc-800 border border-zinc-700 rounded px-3 py-2 text-sm text-zinc-200 focus:outline-none focus:ring-1 focus:ring-amber-500 mb-3" />
			<div class="flex gap-2 justify-end">
				<button type="button" onclick={() => editing = null} class="px-3 py-1.5 rounded bg-zinc-800 hover:bg-zinc-700 text-zinc-300 text-sm transition-colors">Cancel</button>
				<button type="submit" class="px-3 py-1.5 rounded bg-amber-600 hover:bg-amber-500 text-white text-sm transition-colors">Save</button>
			</div>
		</form>
	</div>
{/if}
