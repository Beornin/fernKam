<script lang="ts">
	// Ctrl+K, the one search box: a tag, album, person or page by name; photos by what they show (all
	// of them on the Picture search page) or by the words written on them. With nothing typed it
	// suggests where you can go (and where you went last).
	import { tick } from 'svelte';
	import { goto } from '$app/navigation';
	import { api, type AlbumNode, type PersonOut, type SemanticHit, type TagOut } from '$lib/api';
	import Latin from '$lib/components/Latin.svelte';
	import { getThumbSize } from '$lib/thumbUtils';
	import { railMain, railQueues, toolsItems, libraryPlaces } from '$lib/nav';
	import { Tag, FolderOpen, Users, Sparkles, Search, Loader, CornerDownLeft } from '@lucide/svelte';

	let { open = $bindable(false) }: { open: boolean } = $props();

	type Row = { group: string; label: string; hint?: string; href: string; icon?: typeof Tag; kind?: string };

	let q = $state('');
	let idx = $state(0);
	let input = $state<HTMLInputElement>();
	let list = $state<HTMLElement>();

	let tags = $state<TagOut[]>([]);
	let albums = $state<{ name: string; path: string; n: number }[]>([]);
	let people = $state<PersonOut[]>([]);
	let loadedAt = 0;

	function walk(nodes: AlbumNode[], out: typeof albums) {
		for (const a of nodes) { out.push({ name: a.name, path: a.path, n: a.photo_count }); walk(a.children, out); }
		return out;
	}
	async function load() {
		if (Date.now() - loadedAt < 60_000) return;
		loadedAt = Date.now();
		const [t, a, p] = await Promise.allSettled([
			api.tags.list({ flat: true }), api.albums.list(), api.people.list({ limit: 2000 })]);
		if (t.status === 'fulfilled') tags = t.value.filter(x => !x.is_person);
		if (a.status === 'fulfilled') albums = walk(a.value, []);
		if (p.status === 'fulfilled') people = p.value;
	}

	const pretty = (path: string) => path.replace(/_/g, ' ').split('.').join(' › ');
	const RECENT_KEY = 'fernkam-palette-recent';
	let recent = $state<Row[]>((() => { try { return JSON.parse(localStorage.getItem(RECENT_KEY) ?? '[]').filter((r: Row) => r.href !== '/smart-albums'); } catch { return []; } })());
	const iconOf = (group: string) => ({ Tags: Tag, Albums: FolderOpen, People: Users }[group] ?? Search);

	// The two ways to search for photos; their headings say which is which.
	const LOOKS = 'What the picture shows', WORDS = 'Words on the photo';

	const pages: Row[] = [...railMain, ...railQueues, ...libraryPlaces, ...toolsItems]
		.map(p => ({ group: 'Go to', label: p.label, href: p.href, icon: p.icon as typeof Tag }));

	/** Every word typed must be in the haystack; names that start with the first word come first. */
	function find<T>(items: T[], words: string[], text: (x: T) => string, name: (x: T) => string, max = 5): T[] {
		const hits = items.filter(x => { const h = text(x).toLowerCase(); return words.every(w => h.includes(w)); });
		const rank = (x: T) => (name(x).toLowerCase().startsWith(words[0]) ? 0 : 1) * 1000 + name(x).length;
		return hits.sort((a, b) => rank(a) - rank(b)).slice(0, max);
	}

	const rows = $derived.by<Row[]>(() => {
		const term = q.trim();
		// The icon is a component and cannot be stored: it comes back from the page list or the kind.
		if (!term) return [...recent.map(r => ({ ...r, group: 'Recent', icon: pages.find(p => p.href === r.href)?.icon ?? iconOf(r.kind ?? '') })), ...pages.slice(0, 9)];
		const w = term.toLowerCase().split(/\s+/);
		const out: Row[] = [];
		for (const p of find(pages, w, p => p.label, p => p.label, 4)) out.push(p);
		for (const t of find(tags, w, t => `${t.name} ${t.path.replace(/[_.]/g, ' ')}`, t => t.name, 6))
			out.push({ group: 'Tags', label: t.name, hint: pretty(t.path), href: `/photos?tab=tags&tag_id=${t.id}`, icon: Tag });
		for (const a of find(albums, w, a => a.path, a => a.name, 6))
			// A folder called RAW or jpg says nothing on its own: lead with its parent.
			out.push({ group: 'Albums', label: /^(raw|jpg|jpeg|dng|tiff?)$/i.test(a.name) ? a.path.split('/').slice(-2).join(' / ') : a.name, hint: `${a.path.split('/').slice(0, -1).join(' › ')}  ·  ${a.n.toLocaleString()}`, href: `/photos?tab=albums&album_path=${encodeURIComponent(a.path)}`, icon: FolderOpen });
		for (const p of find(people, w, p => p.name, p => p.name, 4))
			out.push({ group: 'People', label: p.name, hint: `${p.face_count.toLocaleString()} faces`, href: `/photos?tab=people&person_tag_id=${p.tag_id}`, icon: Users });
		const looks: Row = { group: LOOKS, label: `All photos that show “${term}”`, hint: 'Picture search', href: `/discover?q=${encodeURIComponent(term)}`, icon: Sparkles };
		const words: Row = { group: WORDS, label: `Search photos for “${term}”`, hint: 'filename, caption, tag, camera', href: `/photos?tab=search&search=${encodeURIComponent(term)}`, icon: Search };
		// Enter on a description should reach the pictures; a number means a filename or a camera.
		out.push(...(/\d/.test(term) ? [words, looks] : [looks, words]));
		return out;
	});
	$effect(() => { rows; idx = 0; });

	// Photos that show what was typed, as a strip under its heading.
	let sem = $state<SemanticHit[]>([]);
	let semBusy = $state(false);
	$effect(() => {
		const term = q.trim();
		sem = [];
		if (!open || term.length < 3) { semBusy = false; return; }   // closing cancels a search still waiting to start
		const ctl = new AbortController();
		semBusy = true;
		const t = setTimeout(async () => {
			try { sem = (await api.semantic.search({ q: term, limit: 10 }, ctl.signal)).results; }
			catch { /* not indexed, or typed on: no strip */ }
			finally { if (!ctl.signal.aborted) semBusy = false; }
		}, 600);
		return () => { clearTimeout(t); ctl.abort(); };
	});

	$effect(() => {
		if (!open) return;
		q = '';
		load();
		tick().then(() => input?.focus());
	});

	function choose(r: Row | undefined) {
		if (!r) return;
		if (![LOOKS, WORDS, 'Recent'].includes(r.group)) {
			recent = [{ label: r.label, hint: r.hint, href: r.href, kind: r.group, group: 'Recent' }, ...recent.filter(x => x.href !== r.href)].slice(0, 5);
			localStorage.setItem(RECENT_KEY, JSON.stringify(recent));
		}
		open = false;
		goto(r.href);
	}

	function key(e: KeyboardEvent) {
		if (e.key === 'Escape') { open = false; return; }
		if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			e.preventDefault();
			idx = (idx + (e.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length;
			tick().then(() => list?.querySelector(`[data-i="${idx}"]`)?.scrollIntoView({ block: 'nearest' }));
		} else if (e.key === 'Enter') { e.preventDefault(); choose(rows[idx]); }
	}
</script>

{#if open}
	<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
	<div class="fixed inset-0 z-[60] bg-black/55" onclick={() => open = false}>
		<div class="mx-auto mt-[9vh] w-[620px] max-w-[94vw] bg-zinc-900 border border-zinc-700 rounded-xl shadow-2xl overflow-hidden flex flex-col max-h-[78vh]"
			onclick={(e) => e.stopPropagation()} role="dialog" aria-label="Find anything" tabindex="-1">
			<div class="flex items-center gap-2.5 px-4 py-3 border-b border-zinc-800 shrink-0">
				<Search size={16} class="text-zinc-400 shrink-0" />
				<input bind:this={input} bind:value={q} onkeydown={key} placeholder="Type a name, or describe a photo…"
					class="flex-1 bg-transparent text-sm text-zinc-100 placeholder:text-zinc-500 focus:outline-none" />
				<kbd class="text-[10px] px-1.5 py-0.5 rounded border border-zinc-700 text-zinc-400">Esc</kbd>
			</div>

			<div bind:this={list} class="overflow-y-auto py-1 min-h-0">
				{#each rows as r, i (r.group + r.href + i)}
					{#if i === 0 || rows[i - 1].group !== r.group}
						<div class="px-4 pt-2.5 pb-1 text-[11px] text-zinc-400">{r.group === 'Go to' && !q.trim() ? 'Places' : r.group}</div>
					{/if}
					<!-- What picture search finds, under its heading -->
					{#if r.group === LOOKS && (sem.length || semBusy)}
						<div class="px-4 py-1.5 flex items-center gap-1.5 min-h-[58px]">
							{#if semBusy}<Loader size={13} class="animate-spin text-zinc-500" /><span class="text-[11px] text-zinc-500">Looking at the pictures…</span>{/if}
							{#each sem as h (h.id)}
								<button onclick={() => { open = false; goto(`/photos?photo_id=${h.id}`); }} title={h.filename}
									class="w-[54px] h-[54px] rounded overflow-hidden shrink-0 border border-zinc-800 hover:border-amber-400">
									<img src="/media/thumbnail/{h.id}?size={getThumbSize(80)}" alt={h.filename} class="w-full h-full object-cover" loading="lazy" />
								</button>
							{/each}
						</div>
					{/if}
					{@const Icon = r.icon ?? iconOf(r.group)}
					<button data-i={i} onclick={() => choose(r)} onmousemove={() => idx = i}
						class="w-full flex items-center gap-3 px-4 py-1.5 text-left {i === idx ? 'bg-amber-500/20' : ''}">
						<Icon size={15} class="shrink-0 {i === idx ? 'text-amber-300' : 'text-zinc-400'}" />
						<span class="text-sm text-zinc-100 truncate"><Latin name={r.label} /></span>
						{#if r.hint}<span class="ml-auto text-[11px] text-zinc-400 truncate max-w-[55%]">{r.hint}</span>{/if}
					</button>
				{/each}
			</div>

			<div class="flex items-center gap-4 px-4 py-2 border-t border-zinc-800 text-[11px] text-zinc-400 shrink-0">
				<span><kbd class="px-1 rounded border border-zinc-700">↑↓</kbd> move</span>
				<span class="flex items-center gap-1"><kbd class="px-1 rounded border border-zinc-700"><CornerDownLeft size={10} class="inline" /></kbd> open</span>
				<span class="ml-auto">Ctrl K from any page</span>
			</div>
		</div>
	</div>
{/if}
