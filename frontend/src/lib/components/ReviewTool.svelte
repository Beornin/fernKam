<script module lang="ts">
	import type { User } from '@lucide/svelte';

	/** A line of the list. `own`: its count is not of tiles, so it does not follow the open grid. */
	export interface Entry { key: string; name: string; count: number | null; icon: typeof User; hint: string; where?: string; own?: boolean }
	export const btn = 'text-xs px-3 py-1.5 rounded flex items-center gap-1 disabled:opacity-50';
	export const small = 'text-xs px-2 py-1 rounded flex items-center gap-1 disabled:opacity-40';
</script>

<script lang="ts" generics="T extends ReviewTile">
	// The screen Face Review and Wildlife Review share (its state: lib/review.svelte.ts): on the left who or what to open;
	// on the right what is open, under headings, to confirm one by one, by selection, by heading or all at once.
	import type { Snippet } from 'svelte';
	import { Check, ChevronRight, Search, Undo2 } from '@lucide/svelte';
	import type { ReviewTile } from '$lib/api';
	import { dragSelect } from '$lib/dragSelect';
	import { scoreBadgeClass } from '$lib/faceConfidence';
	import type { Block, Review } from '$lib/review.svelte';

	let {
		r, tabs, tab, onTab, search = $bindable(''), top, items, listing, none, onOpen, next, title, where = '', slider = true, size, shape = 'aspect-square',
		done, onPhoto, tip, bar, actions, start, instead, hint, heading, count, blockActions, first, image, tileActions, selection,
	}: {
		r: Review<T>;
		tabs: [key: string, name: string][];                  // of the list
		tab: string;
		onTab: (key: string) => void;
		search?: string;
		top: Entry[];
		items: Entry[];
		listing: string;                                      // what to say while the list loads; '' once it has
		none: string;                                         // when no entry matches the search
		onOpen: (key: string) => void;
		next: { key: string; name: string } | undefined;
		title: string;
		where?: string;
		slider?: boolean;
		size: number;
		shape?: string;                                       // classes for a tile's picture
		done: string;                                         // when nothing is left
		onPhoto: (t: T) => void;
		tip?: (t: T) => string;                               // about a tile, in its tooltip
		bar?: Snippet;                                        // beside the title
		actions?: Snippet;                                    // what acts on all of it
		start: Snippet;                                       // before anything is opened
		instead?: Snippet;                                    // in place of the grid
		hint: Snippet;
		heading: Snippet<[Block<T>]>;
		count?: Snippet<[Block<T>]>;
		blockActions?: Snippet<[Block<T>]>;
		first?: Snippet<[Block<T>]>;                          // before a heading's tiles
		image: Snippet<[T]>;
		tileActions: Snippet<[T]>;
		selection: Snippet<[T[]]>;
	} = $props();

	const picking = { get: () => r.picked, set: (to: Set<string>) => { r.picked = to; } };
	const grid = $derived(`grid-template-columns: repeat(auto-fill, minmax(${size}px, 1fr))`);
</script>

{#snippet entry(e: Entry)}
	{@const on = r.view === e.key}
	<button onclick={() => onOpen(e.key)} title={e.hint} aria-current={on}
		class="w-full text-left flex items-center gap-2 px-3 py-1.5 transition-colors {on ? 'bg-emerald-600/20 text-emerald-300' : e.count === 0 ? 'text-zinc-500 hover:bg-zinc-800' : 'text-zinc-300 hover:bg-zinc-800'}">
		<e.icon size={14} class="shrink-0 {on ? '' : 'text-zinc-500'}" />
		<span class="flex-1 min-w-0">
			<span class="block text-sm truncate">{e.name}</span>
			{#if e.where}<span class="block text-[10px] text-zinc-500 truncate">{e.where}</span>{/if}
		</span>
		<!-- the open one follows its grid, so the two always agree -->
		{#if e.count !== null}<span class="text-xs text-zinc-500">{(on && !e.own && !instead && !r.loading ? r.left : e.count).toLocaleString()}</span>{/if}
	</button>
{/snippet}

{#snippet spinner(what: string)}
	<div class="flex flex-col items-center justify-center py-20 gap-3 text-xs text-zinc-500">
		<div class="w-6 h-6 border-2 border-zinc-700 border-t-emerald-400 rounded-full animate-spin"></div>
		{what}
	</div>
{/snippet}

<div class="flex flex-1 overflow-hidden">
	<!-- The list -->
	<aside class="w-60 shrink-0 border-r border-zinc-800 flex flex-col overflow-hidden bg-zinc-950">
		<div class="p-2 border-b border-zinc-800 space-y-2">
			<div class="flex rounded-lg bg-zinc-800 p-0.5 text-xs">
				{#each tabs as [key, name] (key)}
					<button onclick={() => onTab(key)} aria-pressed={tab === key}
						class="flex-1 py-1 rounded-md transition-colors {tab === key ? 'bg-emerald-600 text-white' : 'text-zinc-400 hover:text-zinc-200'}">{name}</button>
				{/each}
			</div>
			<div class="relative">
				<Search size={12} class="absolute left-2 top-1/2 -translate-y-1/2 text-zinc-500" />
				<input type="text" bind:value={search} placeholder="Search {tabs.find(t => t[0] === tab)?.[1].toLowerCase()}…"
					class="w-full bg-zinc-800 border border-zinc-700 rounded pl-6 pr-2 py-1 text-xs text-zinc-200 placeholder-zinc-500 focus:outline-none focus:border-emerald-500" />
			</div>
		</div>
		<nav class="flex-1 overflow-y-auto py-1">
			{#each top as e (e.key)}{@render entry(e)}{/each}
			{#if top.length}<div class="border-t border-zinc-800 my-1"></div>{/if}
			{#if listing}
				{@render spinner(listing)}
			{:else}
				{#each items as e (e.key)}{@render entry(e)}{:else}<p class="text-xs text-zinc-500 px-3 py-3">{none}</p>{/each}
			{/if}
		</nav>
	</aside>

	<div class="flex-1 min-w-0 flex flex-col">
		{#if r.view}
			<!-- What is open, and what acts on all of it: stays in sight while the grid scrolls -->
			<div class="shrink-0 px-5 py-2 border-b border-zinc-800 flex items-center gap-x-3 gap-y-2 flex-wrap">
				<h2 class="text-sm font-semibold text-zinc-200 truncate max-w-[16rem]" {title}>{title}</h2>
				{#if where}<span class="text-xs text-zinc-500 truncate max-w-[16rem]" title={where}>{where}</span>{/if}
				{@render bar?.()}
				{#if slider && !instead}
					<label class="flex items-center gap-2 text-xs text-zinc-500">
						Sure ≥
						<input type="range" min="0.05" max="0.99" step="0.01" bind:value={r.threshold} class="w-28 accent-emerald-400" />
						<span class="text-zinc-300 w-8 font-mono">{Math.round(r.threshold * 100)}%</span>
					</label>
				{/if}
				<div class="ml-auto flex items-center gap-2 flex-wrap">
					{#if r.undos.length}
						<span class="text-xs text-zinc-400 truncate max-w-[14rem]">{r.undos.at(-1)!.did}</span>
						<button onclick={() => r.undo()} disabled={r.busy} title="Ctrl+Z" class="{btn} bg-zinc-800 hover:bg-zinc-700 text-sky-300"><Undo2 size={12} /> Undo</button>
					{/if}
					{#if !instead}{@render actions?.()}{/if}
					{#if next}
						<button onclick={() => onOpen(next.key)} title="Next: {next.name}" class="{btn} bg-zinc-700 hover:bg-zinc-600 text-zinc-200">Next <span class="max-w-[8rem] truncate">{next.name}</span> <ChevronRight size={12} /></button>
					{/if}
				</div>
			</div>
		{/if}

		<div class="flex-1 overflow-y-auto" bind:this={r.scroller}>
			{#if !r.view}
				{@render start()}
			{:else if instead}
				{@render instead()}
			{:else if r.loading}
				{@render spinner('')}
			{:else if !r.tiles.length}
				<div class="flex flex-col items-center justify-center h-full gap-3 text-zinc-600">
					<Check size={32} />
					<p class="text-sm text-zinc-400">{done}</p>
					{#if next}
						<button onclick={() => onOpen(next.key)} class="{btn} bg-emerald-600 hover:bg-emerald-500 text-white">Next: {next.name} <kbd class="text-[10px] bg-black/30 px-1 rounded">Enter</kbd></button>
					{/if}
				</div>
			{:else}
				<div class="px-5 pb-5 select-none" use:dragSelect={picking}>
					<p class="text-[11px] text-zinc-500 pt-3">{@render hint()}</p>
					{#each r.blocks as b (b.name)}
						{@const total = r.totals[b.name] ?? b.tiles.length}
						{@const all = b.tiles.every(t => r.picked.has(t.id))}
						<section>
							<header class="sticky top-0 z-10 flex items-center gap-2 py-2 -mx-2 px-2 bg-zinc-950 {r.whole && b === r.focusBlock ? 'text-emerald-300' : 'text-zinc-200'}">
								<button onclick={() => r.pickBlock(b)} aria-pressed={all} title="Select all of these"
									class="w-4 h-4 rounded border flex items-center justify-center shrink-0 {all ? 'bg-sky-500 border-sky-500 text-white' : 'border-zinc-600 hover:border-sky-400 text-transparent'}"><Check size={11} /></button>
								<h3 class="text-xs font-semibold truncate">{@render heading(b)}</h3>
								<span class="text-xs text-zinc-500 shrink-0">{total > b.tiles.length ? `${b.tiles.length} of ${total.toLocaleString()}` : b.tiles.length}{@render count?.(b)}</span>
								<div class="flex items-center gap-1.5 shrink-0">{@render blockActions?.(b)}</div>
							</header>
							<div class="grid gap-3 mb-3" style={grid}>
								{@render first?.(b)}
								{#each b.tiles as t, j (t.id)}
									{@const chosen = r.picked.has(t.id)}
									{@const inFocus = b.from + j === r.focus && !r.whole}
									<div data-tile={t.id} role="group" onmouseenter={() => r.focus = b.from + j}
										class="relative group scroll-mt-12 scroll-mb-3 rounded-lg overflow-hidden border transition-all {chosen ? 'border-sky-400 ring-4 ring-sky-400' : inFocus ? 'border-emerald-400 ring-2 ring-emerald-400/40' : r.over(t) ? 'border-emerald-700/40' : 'border-zinc-800'}">
										<button ondblclick={() => onPhoto(t)} aria-pressed={chosen}
											title="{tip ? `${tip(t)}\n` : ''}Click or drag to select · double-click to open the photo" class="block w-full bg-zinc-800 {shape}">
											{@render image(t)}
										</button>
										{#if t.score !== null}
											<div class="absolute top-1 left-1 text-[10px] font-semibold px-1.5 py-0.5 rounded pointer-events-none {scoreBadgeClass(t.score)}">{Math.round(t.score * 100)}%</div>
										{/if}
										{#if chosen}
											<div class="absolute top-1 right-1 w-5 h-5 rounded-full bg-sky-500 text-white flex items-center justify-center pointer-events-none"><Check size={12} /></div>
										{/if}
										<div class="absolute inset-x-0 bottom-0 flex bg-gradient-to-t from-black/80 to-transparent pt-4 transition-opacity {inFocus ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'}">
											{@render tileActions(t)}
										</div>
									</div>
								{/each}
							</div>
						</section>
					{/each}
					<!-- at the bottom, so showing it never moves the tiles in the middle of a drag -->
					{#if r.pickedTiles.length}
						<div class="sticky bottom-3 z-20 mt-3 mx-auto w-fit flex flex-wrap items-center justify-center gap-2 rounded-xl border border-zinc-700 bg-zinc-900 px-3 py-2 shadow-2xl">
							<span class="text-xs font-semibold text-sky-300">{r.pickedTiles.length} selected</span>
							{@render selection(r.pickedTiles)}
							<button onclick={() => r.picked = new Set()} class="{btn} text-zinc-400 hover:text-zinc-200">Clear</button>
						</div>
					{/if}
				</div>
			{/if}
		</div>
	</div>
</div>
