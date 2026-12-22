<script lang="ts">
	import { notify } from '$lib/dialog.svelte';
	import { api, type PersonOut } from '$lib/api';
	import { Search, X, User, Plus } from '@lucide/svelte';

	let {
		open = $bindable(false),
		onPick,
		title = 'Assign to…',
	}: {
		open: boolean;
		onPick: (personId: number) => void | Promise<void>;
		title?: string;
	} = $props();

	let people = $state<PersonOut[]>([]);
	let loaded = $state(false);
	let search = $state('');
	let creating = $state(false);
	let inputEl = $state<HTMLInputElement | undefined>(undefined);

	let term = $derived(search.trim().toLowerCase());
	// 0: that exact name. 1: a word in the name starts with it. 2: it is only somewhere inside.
	const words = (s: string) => ' ' + s.replace(/[\s_()-]+/g, ' ');
	function rank(p: PersonOut) {
		const name = p.name.toLowerCase();
		return name === term ? 0 : words(name).includes(words(term)) ? 1 : 2;
	}
	let filtered = $derived(
		term ? people.filter((p) => p.name.toLowerCase().includes(term)).sort((a, b) => rank(a) - rank(b)) : people
	);
	// A new person is offered unless one already has exactly this name (the server's own rule).
	let canCreate = $derived(!!term && !people.some((p) => p.name.toLowerCase() === term));

	$effect(() => {
		if (open && !loaded) {
			api.people.list({ limit: 500 }).then((list) => {
				people = list;
				loaded = true;
			});
		}
		if (open) queueMicrotask(() => inputEl?.focus());
	});

	function close() {
		open = false;
		search = '';
	}

	async function pick(id: number) {
		close();
		await onPick(id);
	}

	async function createAndPick() {
		const name = search.trim();
		if (!name || creating) return;
		creating = true;
		try {
			const person = await api.people.create(name);
			people = [...people, person];
			await pick(person.id);
		} catch (e) {
			notify(`Failed to create person: ${e}`);
		} finally {
			creating = false;
		}
	}

	function onKeydown(e: KeyboardEvent) {
		if (e.key === 'Escape') { e.preventDefault(); close(); }
		else if (e.key === 'Enter') {
			e.preventDefault();
			// Never a mid-word match: typing "Ed" must not hand the face to a "Fred".
			if (!filtered.length) createAndPick();
			else if (!term || rank(filtered[0]) < 2) pick(filtered[0].id);
		}
	}
</script>

{#if open}
<div class="fixed inset-0 z-50 flex items-center justify-center">
	<button class="absolute inset-0 bg-black/70" aria-label="Close" onclick={close}></button>
	<div class="relative bg-zinc-900 border border-zinc-700 rounded-xl shadow-2xl w-72 flex flex-col max-h-[70vh]" role="dialog" aria-modal="true">
		<div class="p-3 border-b border-zinc-800 flex items-center gap-2">
			<Search size={14} class="text-zinc-500 shrink-0" />
			<input
				bind:this={inputEl}
				type="text"
				bind:value={search}
				placeholder={title}
				onkeydown={onKeydown}
				class="flex-1 bg-zinc-800 border border-zinc-700 rounded px-2 py-1 text-sm text-zinc-200 placeholder-zinc-500 focus:outline-none focus:border-amber-500"
			/>
			<button onclick={close} class="p-1 rounded hover:bg-zinc-700 text-zinc-400"><X size={16} /></button>
		</div>
		<div class="overflow-y-auto flex-1 p-1">
			{#if !loaded}
				<div class="flex justify-center py-6"><div class="w-4 h-4 border-2 border-zinc-700 border-t-amber-400 rounded-full animate-spin"></div></div>
			{:else if filtered.length === 0 && !canCreate}
				<p class="text-xs text-zinc-500 px-3 py-3">No people yet — type a name to create one</p>
			{:else}
				{#each filtered as person (person.id)}
					<button onclick={() => pick(person.id)} class="w-full flex items-center gap-2 px-3 py-2 rounded hover:bg-zinc-800 text-left">
						<div class="w-6 h-6 rounded-full bg-zinc-700 flex items-center justify-center text-zinc-400 shrink-0"><User size={12} /></div>
						<span class="text-sm text-zinc-200 flex-1 truncate">{person.name}</span>
						<span class="text-xs text-zinc-500 shrink-0">{person.face_count}</span>
					</button>
				{/each}
			{/if}
		</div>
		<!-- Under the list, so it is in view however many names match -->
		{#if loaded && canCreate}
			<div class="p-1 border-t border-zinc-800">
				<button onclick={createAndPick} disabled={creating}
					class="w-full flex items-center gap-2 px-3 py-2 rounded hover:bg-zinc-800 text-left text-amber-400 disabled:opacity-50">
					<Plus size={14} class="shrink-0" />
					<span class="text-sm truncate">{creating ? 'Creating…' : `Create "${search.trim()}"`}</span>
				</button>
			</div>
		{/if}
	</div>
</div>
{/if}
