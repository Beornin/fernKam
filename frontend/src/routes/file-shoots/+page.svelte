<script lang="ts">
	// File shoots: the intake folder's (AA_RAW's) shoots, each shot guessed from approved photos
	// (backend: cull.py guess_shoot). Nothing moves until you approve a row and press File; filing is
	// Cull's own (tag every version, then /cull/file, which then runs Portfolio keywords and DB → Files).
	import Latin from '$lib/components/Latin.svelte';
	import { onMount } from 'svelte';
	import { api, type CullDest, type CullShot, type CullShoot, type CullTag } from '$lib/api';
	import { ask, notify, toast } from '$lib/dialog.svelte';
	import { libraryVersionStore, thumbSizeStore } from '$lib/stores';
	import { getThumbSize } from '$lib/thumbUtils';
	import PhotoLightbox from '$lib/components/PhotoLightbox.svelte';
	import { Check, FolderInput, Loader, RefreshCw } from '@lucide/svelte';

	type Row = { tag: number | null; looks: CullShot[]; approved: boolean; picked: boolean };

	let shoots = $state<CullShoot[]>([]);
	let cur = $state(0);
	let rowsBy = $state<Record<string, Row[]>>({});   // per shoot, kept while you switch shoots
	let dests = $state<Record<number, CullDest>>({});
	let loading = $state<string | null>(null);
	let sel = $state(new Set<number>());               // picked shots in this shoot
	let changing = $state<number | 'sel' | null>(null);
	let q = $state('');
	let found = $state<CullTag[]>([]);
	let adding = $state(false);                        // the new-species form under Change…
	let nw = $state({ common: '', latin: '', group: 0, sub: 0 });
	let groups = $state<CullTag[]>([]);                // Wildlife's groups
	let subs = $state<CullTag[]>([]);                  // the chosen group's sub-groups
	let preview = $state<{ ids: number[]; i: number } | null>(null);
	let busy = $state(false);

	const shoot = $derived(shoots[cur]?.shoot ?? '');
	const rows = $derived(rowsBy[shoot] ?? []);
	const shots = (r: Row) => r.looks.length;
	const share = (l: CullShot, tag: number | null) => l.guess.find(g => g.id === tag)?.share ?? 0;
	const minShare = (r: Row) => Math.min(...r.looks.map(l => share(l, r.tag)));
	const tile = $derived($thumbSizeStore);   // the status bar's size slider, as in the photo grid
	// Likely / Check / Guess: how much of the nearest approved photos agree, for the weakest shot.
	const tier = (x: number) => x >= 0.8 ? 'Likely' : x >= 0.45 ? 'Check' : 'Guess';
	const tierClass: Record<string, string> = { Likely: 'bg-emerald-600/90', Check: 'bg-amber-600/90', Guess: 'bg-red-700/90' };
	const pct = (x: number) => `${Math.round(x * 100)}%`;
	const where = (d: string) => d.split('/').slice(1).join(' › ');
	const fmtDate = (d: string | null) => d ? new Date(d + 'T12:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) : 'no date';
	const approved = $derived(Object.values(rowsBy).flatMap(rs => rs.filter(r => r.approved && r.tag)));
	const nApproved = $derived(approved.reduce((n, r) => n + shots(r), 0));

	function alts(r: Row) {
		const best = new Map<number, { id: number; name: string; share: number }>();
		for (const l of r.looks) for (const g of l.guess)
			if (g.id !== r.tag && g.share > (best.get(g.id)?.share ?? -1)) best.set(g.id, g);
		return [...best.values()].sort((a, b) => b.share - a.share).slice(0, 4);
	}

	// What Change… offers: search results, else the species the shots also look like.
	const choices = (r: Row | null): { id: number; name: string; share?: number }[] => q.trim() ? found.slice(0, 12) : r ? alts(r) : [];

	async function load() {
		const before = new Map(shoots.map(s => [s.shoot, s.shots]));
		shoots = await api.cull.shoots();
		for (const s of shoots)   // shots filed or added elsewhere (Cull, a scan): guess that shoot again
			if (before.has(s.shoot) && before.get(s.shoot) !== s.shots) delete rowsBy[s.shoot];
		await show(Math.min(cur, Math.max(0, shoots.length - 1)));
	}

	// A scan, filing or a workflow changed the library: the list of shoots follows.
	let seenVersion: number | null = null;
	$effect(() => {
		const v = $libraryVersionStore;
		if (v === null) return;
		if (seenVersion !== null && v !== seenVersion && !busy) load();
		seenVersion = v;
	});

	async function show(i: number) {
		cur = i;
		sel = new Set();
		changing = null;
		const s = shoots[i]?.shoot;
		if (!s || rowsBy[s]) return;
		loading = s;
		try {
			const g = await api.cull.guess(s);
			dests = { ...dests, ...g.species };
			const by = new Map<number | null, Row>();
			for (const l of g.shots) {
				const t = l.guess[0]?.id ?? null;
				if (!by.has(t)) by.set(t, { tag: t, looks: [], approved: false, picked: false });
				by.get(t)!.looks.push(l);
			}
			rowsBy[s] = [...by.values()].sort((a, b) => (a.tag === null ? 1 : 0) - (b.tag === null ? 1 : 0) || shots(b) - shots(a));
		} catch (e) {
			notify(`Could not guess ${s}: ${e instanceof Error ? e.message : e}`, 'danger');
		} finally {
			if (loading === s) loading = null;
		}
	}

	async function pick(t: { id: number; name: string }) {
		const key = changing, s = shoot;
		if (key === null) return;
		if (!dests[t.id]) dests[t.id] = await api.cull.destination(t.id);
		const rs = rowsBy[s];
		let looks: CullShot[] = [];
		if (key === 'sel') {
			for (const r of rs) r.looks = r.looks.filter(l => sel.has(l.id) ? (looks.push(l), false) : true);
			sel = new Set();
		} else {
			looks = rs[key].looks;
			rs[key].looks = [];
		}
		let target = rs.find(r => r.tag === t.id);
		if (!target) {
			rs.push({ tag: t.id, looks: [], approved: false, picked: false });
			target = rs[rs.length - 1];
		}
		target.looks.push(...looks);
		target.approved = true;   // choosing the species is the approval, as Approve is on a suggested row
		target.picked = true;   // your choice now, so its guess % no longer applies
		rowsBy[s] = rs.filter(r => r.looks.length);
		changing = null;
		q = '';
	}

	const focus = (el: HTMLElement) => el.focus();   // autofocus doesn't fire on inserted inputs
	const field = 'w-full bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-xs text-zinc-200 placeholder-zinc-500 focus:outline-none focus:border-violet-500';
	$effect(() => { if (changing === null) adding = false; });

	async function loadSubs(group: number) {
		nw.sub = 0;
		subs = group ? (await api.cull.species({ group_id: group })).filter(t => t.kids) : [];
	}

	// + New species…: what you typed fills the form ("Common (Latin)", as a folder is named, fills both boxes);
	// the group starts as the one these shots were guessed in, else the last one used.
	function openNew(r: Row | null) {
		const m = q.trim().match(/^(.+?)\s*\(([^()]+)\)$/);
		[nw.common, nw.latin] = m ? [m[1], m[2]] : [q.trim(), ''];
		const from = r ?? rows.find(x => x.looks.some(l => sel.has(l.id)));   // Another species…: the row the first picked shot is in
		nw.group = groups.find(g => g.name === (from?.tag ? dests[from.tag]?.group : ''))?.id || nw.group || groups[0]?.id || 0;
		adding = true;
		loadSubs(nw.group);
	}

	async function addSpecies() {
		try {
			const t = await api.cull.addSpecies({ common: nw.common, latin: nw.latin, parent_id: nw.sub || nw.group });
			toast(t.created ? `Added ${t.name}; its folder is made when you File` : `${t.name} is already a tag: using it`);
			if (t.note) toast(t.note, 'danger');
			await pick(t);
		} catch (e) {
			notify(`Could not add the species: ${e instanceof Error ? e.message : e}`, 'danger');
		}
	}

	// Guess this shoot again: what you approved since counts now (guesses come straight from approved photos).
	async function reguess() {
		if (rows.some(r => r.approved || r.picked) && !await ask('Guess this shoot again? Your approvals and picks here are cleared.', 'default')) return;
		delete rowsBy[shoot];
		await show(cur);
	}

	function toggleSel(rep: number) {
		const next = new Set(sel);
		if (next.has(rep)) next.delete(rep); else next.add(rep);
		sel = next;
		if (changing === 'sel' && !next.size) changing = null;
	}

	async function fileApproved() {
		if (!approved.length || busy) return;
		const folders = new Map<string, number>();
		for (const r of approved) folders.set(dests[r.tag!].dest, (folders.get(dests[r.tag!].dest) ?? 0) + shots(r));
		const isNew = (f: string) => !Object.values(dests).some(d => d.dest === f && d.exists);
		const list = [...folders].sort();
		const lines = list.slice(0, 15).map(([f, n]) => `• ${where(f)} · ${n}${isNew(f) ? ' (new folder)' : ''}`);
		if (list.length > 15) lines.push(`…and ${list.length - 15} more`);
		if (!await ask(`File ${nApproved} shots into ${folders.size} folder${folders.size === 1 ? '' : 's'}?\n\n${lines.join('\n')}\n\n`
			+ 'Each shot gets its species tag, approved, on every version, then moves: NEF → RAW/, JPG → the species folder. '
			+ 'Nothing is overwritten. Every move is logged in backend/data/file_moves.csv. Then each folder gets its '
			+ 'GBIF / Status / camera tags, research words, Darwin Core and Refs, and the files are written (see Tasks).', 'default')) return;
		busy = true;
		try {
			for (const r of approved) {
				for (const l of r.looks)   // a shot approved as another species before: that tag comes off
					if (l.tagged && l.tagged !== r.tag) await api.cull.tag({ photo_ids: [l.id], tag_id: l.tagged, on: false });
				await api.cull.tag({ photo_ids: r.looks.map(l => l.id), tag_id: r.tag!, on: true });
			}
			const res = await api.cull.file(approved.flatMap(r => r.looks.map(l => l.id)), false);
			const errs = res.errors ?? [];
			const msg = `Filed ${res.filed?.length ?? 0} shots into ${Object.keys(res.folders).length} folders; keywords and file writing follow in Tasks`
				+ (res.skipped.length ? `\n${res.skipped.length} stayed: ${res.skipped.slice(0, 3).map(x => `${x.file} (${x.why})`).join(', ')}` : '')
				+ (errs.length ? `\n${errs.length} failed: ${errs[0]}` : '');
			if (errs.length || res.skipped.length) notify(msg, 'danger'); else toast(msg);
			rowsBy = Object.fromEntries(Object.entries(rowsBy).filter(([, rs]) => !rs.some(r => r.approved)));
			await load();
		} catch (e) {
			notify(`Could not file: ${e instanceof Error ? e.message : e}`, 'danger');
		} finally {
			busy = false;
		}
	}

	$effect(() => {
		const s = q.trim();
		if (!s) { found = []; return; }
		const ctl = new AbortController();
		const t = setTimeout(() => api.cull.species({ q: s }, ctl.signal).then(r => found = r).catch(() => {}), 150);
		return () => { clearTimeout(t); ctl.abort(); };
	});

	function onKeydown(e: KeyboardEvent) {
		if (preview) return;
		if (e.key === 'Escape') { changing = null; sel = new Set(); }
		if ((e.target as HTMLElement).closest('input, select')) return;
		if (e.key === 'ArrowDown' && cur < shoots.length - 1) { e.preventDefault(); show(cur + 1); }
		if (e.key === 'ArrowUp' && cur > 0) { e.preventDefault(); show(cur - 1); }
	}

	onMount(() => { load(); api.cull.groups().then(g => groups = g); });
</script>

<svelte:window onkeydown={onKeydown} />

{#snippet changeBox(r: Row | null)}
	<div class="mt-2">
		<input use:focus bind:value={q} placeholder="Type a species: treefrog, egret, crayfish…"
			onkeydown={(e) => { if (e.key === 'Enter' && found[0]) pick(found[0]); }}
			class="w-full bg-zinc-950 border border-violet-600 rounded px-2 py-1 text-xs text-zinc-200 placeholder-zinc-500 focus:outline-none" />
		<div class="flex flex-wrap gap-1 mt-1">
			{#each choices(r) as t (t.id)}
				<button onclick={() => pick(t)} class="text-[11px] px-2 py-0.5 rounded-full bg-zinc-800 text-zinc-300 hover:bg-zinc-700">
					<Latin name={t.name} />{t.share != null ? ` ${pct(t.share)}` : ''}</button>
			{/each}
			{#if q.trim() && !found.length}<span class="text-[11px] text-zinc-500">No species tag matches.</span>{/if}
			<button onclick={() => openNew(r)} class="text-[11px] px-2 py-0.5 rounded-full border border-dashed border-violet-500 text-violet-300 hover:bg-violet-950">+ New species…</button>
		</div>
		{#if adding}
			<form onsubmit={(e) => { e.preventDefault(); addSpecies(); }} class="mt-2 rounded border border-violet-700 bg-zinc-950 p-2 space-y-1.5">
				<div class="grid grid-cols-2 gap-1.5">
					<input use:focus bind:value={nw.common} placeholder="Common name" class={field} />
					<input bind:value={nw.latin} placeholder="Latin: Genus species" class={field} />
				</div>
				<div class="flex gap-1.5">
					<select bind:value={nw.group} onchange={(e) => loadSubs(+e.currentTarget.value)} class={field}>
						{#each groups as g (g.id)}<option value={g.id}>{g.name}</option>{/each}
					</select>
					{#if subs.length}
						<select bind:value={nw.sub} class={field}>
							<option value={0}>no sub-group</option>
							{#each subs as s (s.id)}<option value={s.id}>{s.name}</option>{/each}
						</select>
					{/if}
				</div>
				<p class="text-[11px] text-zinc-500">Makes the tag "Common (Latin)" and approves these shots as it. File approved then makes its Portfolio folder; GBIF and Status tags follow.</p>
				<div class="flex gap-1.5">
					<button type="submit" disabled={!nw.common.trim() || !nw.latin.trim() || !nw.group}
						class="px-2 py-1 rounded bg-violet-600 hover:bg-violet-500 text-white disabled:opacity-40">Add and use</button>
					<button type="button" onclick={() => adding = false} class="px-2 py-1 rounded bg-zinc-800 text-zinc-300">Cancel</button>
				</div>
			</form>
		{/if}
	</div>
{/snippet}

{#if preview}
	{@const p = preview}
	<PhotoLightbox photoId={p.ids[p.i]} onClose={() => preview = null}
		onPrev={p.i > 0 ? () => preview = { ids: p.ids, i: p.i - 1 } : undefined}
		onNext={p.i < p.ids.length - 1 ? () => preview = { ids: p.ids, i: p.i + 1 } : undefined} />
{/if}

<div class="flex h-full bg-zinc-950">
	<aside class="w-64 shrink-0 border-r border-zinc-800 flex flex-col">
		<div class="px-3 py-2 border-b border-zinc-800">
			<p class="text-sm font-semibold text-zinc-100 flex items-center gap-1.5"><FolderInput size={14} class="text-violet-400" /> File shoots</p>
			<p class="text-[11px] text-zinc-500">{shoots.length} shoots · {shoots.reduce((n, s) => n + s.shots, 0)} shots waiting</p>
		</div>
		<nav class="flex-1 overflow-y-auto py-1">
			{#each shoots as s, i (s.shoot)}
				{@const rs = rowsBy[s.shoot]}
				{@const ok = rs ? rs.filter(r => r.approved).reduce((n, r) => n + shots(r), 0) : 0}
				<button onclick={() => show(i)}
					class="w-full text-left px-3 py-1.5 text-xs {i === cur ? 'bg-violet-500/15 text-violet-200' : 'text-zinc-300 hover:bg-zinc-800'}">
					<span class="block">{fmtDate(s.date)} <span class="text-zinc-500">{s.shoot.split('/').pop()}</span></span>
					<span class="text-[10px] text-zinc-500">{s.shots} shots{rs ? ` · ${rs.filter(r => r.tag).length} species` : ''}{ok ? ` · ${ok} approved` : ''}{loading === s.shoot ? ' · guessing…' : ''}</span>
				</button>
			{:else}
				<p class="px-3 py-4 text-xs text-zinc-500">Nothing waiting in the intake folder.</p>
			{/each}
		</nav>
	</aside>

	<main class="flex-1 overflow-y-auto">
		<div class="sticky top-0 z-10 bg-zinc-950/95 border-b border-zinc-800 px-5 py-2 flex items-center gap-2 flex-wrap">
			<div class="min-w-0">
				<h2 class="text-sm font-semibold text-zinc-100">{shoot || 'File shoots'}</h2>
				<p class="text-[11px] text-zinc-500">Each tile is one shot (its NEF and JPG move together), guessed from your approved photos · click tiles to pick them · double-click to look closer · ↑ ↓ change shoot</p>
			</div>
			<div class="flex-1"></div>
			{#if shoot}
				<button onclick={reguess} disabled={loading === shoot} title="Guess this shoot again, counting what you've approved since"
					class="text-xs px-2 py-1 rounded bg-zinc-800 text-zinc-300 hover:text-zinc-100 flex items-center gap-1 disabled:opacity-50">
					<RefreshCw size={12} class={loading === shoot ? 'animate-spin' : ''} /> Re-guess</button>
			{/if}
			{#if rows.length}
				<button onclick={() => rows.forEach(r => { if (r.tag && !r.picked && tier(minShare(r)) === 'Likely') r.approved = true; })}
					class="text-xs px-2 py-1 rounded bg-zinc-800 text-zinc-300 hover:text-zinc-100">Approve all Likely</button>
				<button onclick={() => sel = new Set(rows.flatMap(r => r.looks.map(l => l.id)))}
					class="text-xs px-2 py-1 rounded bg-zinc-800 text-zinc-300 hover:text-zinc-100">Pick all</button>
			{/if}
			<button onclick={fileApproved} disabled={busy || !nApproved}
				class="text-xs px-3 py-1.5 rounded bg-violet-600 hover:bg-violet-500 text-white flex items-center gap-1 disabled:opacity-50">
				{#if busy}<Loader size={12} class="animate-spin" />{:else}<Check size={12} />{/if} File approved · {nApproved} shots
			</button>
		</div>

		<div class="p-5 pb-24 space-y-2">
			{#if loading === shoot && !rows.length}
				<p class="text-xs text-zinc-500 flex items-center gap-1.5"><Loader size={12} class="animate-spin" /> Guessing each shot's species…</p>
			{/if}
			{#each rows as r, j (r.tag ?? 'none')}
				{@const d = r.tag ? dests[r.tag] : null}
				{@const m = minShare(r)}
				<div class="grid grid-cols-[1fr_340px] gap-3 rounded-lg border p-2.5 {r.approved ? 'border-emerald-600 bg-emerald-950/40' : 'border-zinc-800 bg-zinc-900'}">
					<div class="flex flex-wrap gap-1.5 content-start">
						{#each r.looks as l, k (l.id)}
							<button onclick={() => toggleSel(l.id)} ondblclick={() => preview = { ids: r.looks.map(x => x.id), i: k }}
								title="{l.tagged ? 'Already approved as a species' : 'Guessed'}{l.guess.length ? `\nlooks like: ${l.guess.map(g => `${g.name} ${pct(g.share)}`).join(', ')}` : ''}"
								style="width: {tile}px; height: {Math.round(tile * 0.75)}px"
								class="relative rounded overflow-hidden border-2 bg-black {sel.has(l.id) ? 'border-violet-400' : 'border-transparent'}">
								<img src="/media/thumbnail/{l.id}?size={getThumbSize(tile)}" alt="" class="w-full h-full object-cover" loading="lazy" />
								{#if r.tag && !r.picked}
									<span class="absolute left-1 bottom-1 text-[10px] font-semibold px-1 rounded text-white {tierClass[tier(share(l, r.tag))]}">{pct(share(l, r.tag))}</span>
								{/if}
							</button>
						{/each}
					</div>
					<div class="text-xs min-w-0">
						{#if d}
							<p class="text-sm font-semibold text-zinc-100"><Latin name={d.name} />
								{#if r.picked}<span class="ml-1 text-[10px] font-medium px-1.5 rounded-full bg-violet-900 text-violet-200">your pick</span>
								{:else}<span class="ml-1 text-[10px] font-medium px-1.5 rounded-full text-white {tierClass[tier(m)]}" title="The weakest shot's agreement">{tier(m)} · {pct(m)}</span>{/if}
							</p>
							<p class="mt-1 text-zinc-400 break-words">→ {where(d.dest)}
								<span class="ml-1 text-[10px] px-1.5 rounded {d.exists ? 'bg-zinc-800 text-zinc-400' : 'bg-violet-900 text-violet-200'}">{d.exists ? 'existing folder' : 'new folder'}</span></p>
						{:else}
							<p class="text-sm font-semibold text-zinc-100">No guess</p>
							<p class="mt-1 text-zinc-500">Nothing approved looks like these yet: pick the species with Change….</p>
						{/if}
						<p class="mt-1 text-[11px] text-zinc-500">{shots(r)} shot{shots(r) === 1 ? '' : 's'} · NEF → RAW/, JPG → the species folder</p>
						<div class="flex gap-1.5 mt-2">
							<button onclick={() => r.approved = !r.approved} disabled={!d}
								class="px-2 py-1 rounded {r.approved ? 'bg-emerald-700 text-white' : 'bg-zinc-800 text-zinc-300 hover:text-zinc-100'} disabled:opacity-40">
								{r.approved ? '✓ Approved' : 'Approve'}</button>
							<button onclick={() => { changing = changing === j ? null : j; q = ''; }}
								class="px-2 py-1 rounded bg-zinc-800 text-zinc-300 hover:text-zinc-100">Change…</button>
						</div>
						{#if changing === j}{@render changeBox(r)}{/if}
					</div>
				</div>
			{/each}
			{#if rows.length}
				<p class="text-[11px] text-zinc-500 pt-2">Rows you don't approve stay in {shoot.split('/')[0]}. Setup shots and misses can be deleted in Cull.</p>
			{/if}
		</div>

		{#if sel.size}
			<div class="sticky bottom-0 border-t border-violet-700 bg-zinc-900/95 px-5 py-2 text-xs">
				<div class="flex items-center gap-2">
					<b class="text-zinc-200">{sel.size} shot{sel.size === 1 ? '' : 's'} picked</b>
					<button onclick={() => { changing = changing === 'sel' ? null : 'sel'; q = ''; }}
						class="px-2 py-1 rounded bg-violet-600 hover:bg-violet-500 text-white">Another species…</button>
					<button onclick={() => { sel = new Set(); changing = null; }} class="px-2 py-1 rounded bg-zinc-800 text-zinc-300">Clear</button>
				</div>
				{#if changing === 'sel'}{@render changeBox(null)}{/if}
			</div>
		{/if}
	</main>
</div>
