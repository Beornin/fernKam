<script lang="ts">
	import { ask, toast } from '$lib/dialog.svelte';
	import AppDialog from '$lib/components/AppDialog.svelte';
	import CommandPalette from '$lib/components/CommandPalette.svelte';
	import ThumbSlider from '$lib/components/ThumbSlider.svelte';
import '../app.css';
import { page } from '$app/stores';
import { afterNavigate } from '$app/navigation';
import { Power, Wrench, ChevronRight, ChevronLeft, ChevronsLeft, ChevronsRight, Search, FileDiff } from '@lucide/svelte';
import { onMount, onDestroy } from 'svelte';
import { statusCountStore, libraryVersionStore } from '$lib/stores';
import { waitingStore, refreshWaiting } from '$lib/waiting';
import { railMain, railQueues, toolsItems, settingsItem, type NavItem } from '$lib/nav';

let { children } = $props();

let taskMessage = $state('');
let taskRunning = $state(false);
let taskInterval: ReturnType<typeof setInterval>;
let waitingInterval: ReturnType<typeof setInterval>;
// Files edited outside fernKam since the user last looked (see /outside-changes).
let outsideChanges = $state(0);
let pollCount = 0;
let lastPoll: string | null = null;   // the server's clock at the last task poll

async function pollTasks() {
	try {
		const res = await fetch(`/api/sync/tasks?running_only=1${lastPoll ? `&ended_since=${encodeURIComponent(lastPoll)}` : ''}`);
		if (!res.ok) return;
		const data = await res.json();
		const running = data.tasks ?? [];
		if (typeof data.library_version === 'number') libraryVersionStore.set(data.library_version);
		taskRunning = running.length > 0;
		taskMessage = running.length > 0 ? running[0].message : '';
		// Tasks that ended since the last poll (even ones too quick to see running): a toast that fades.
		for (const t of data.ended ?? [])
			toast(`${t.status === 'cancelled' ? 'Cancelled: ' : ''}${t.message}`, t.status === 'failed' ? 'danger' : 'default');
		lastPoll = data.now ?? lastPoll;
	} catch { /* ignore */ }
	// Every 5th tick (15 s), or right after a task finishes, which is when new
	// outside edits get detected.
	if (pollCount++ % 5 === 0 || !taskRunning) {
		try {
			const r = await fetch('/api/outside-changes/count');
			if (r.ok) outsideChanges = (await r.json()).open ?? 0;
		} catch { /* ignore */ }
	}
}

// Work started on a page (approving tags, merging, trashing…) is a request,
// not a server task, so the task poll never saw it and the bar said "No
// active process" while it ran. Every request that changes something shows
// here until it finishes; ones done within 300 ms never flash.
let actions = $state<{ id: number; label: string }[]>([]);
let actionSeq = 0;
const ACTION_LABELS: [RegExp, string][] = [
	[/^tag-review\/tags\/\d+\/decide$/, 'Saving tag decisions and relearning the tag…'],
	[/^tag-review\/tags\/\d+\/train$/, 'Learning the tag…'],
	[/^tag-review\/tags\/\d+\/find-by-name$/, 'Finding photos by the tag name…'],
	[/^tag-review\/tags\/\d+\/check$/, 'Checking with the vision model…'],
	[/^tags\/\d+\/merge$/, 'Merging tags…'],
	[/^photos\/batch-edit$/, 'Saving edits…'],
	[/^photos\/orient$/, 'Rotating…'],
	[/^photos\/\d+\/trash$/, 'Moving to the Recycle Bin…'],
	[/^people\/\d+\/merge$/, 'Merging people…'],
];
function actionLabel(url: string): string {
	const path = new URL(url, location.href).pathname.replace(/^\/api\//, '');
	for (const [re, label] of ACTION_LABELS) if (re.test(path)) return label;
	return `Working: ${path.split('/').filter(seg => !/^\d+$/.test(seg)).join(' ').replace(/-/g, ' ')}…`;
}

onMount(() => {
	pollTasks();
	taskInterval = setInterval(pollTasks, 3000);
	waitingInterval = setInterval(() => refreshWaiting(), 60_000);
	const realFetch = window.fetch.bind(window);
	window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
		const req = realFetch(input, init);
		const method = (init?.method ?? (input instanceof Request ? input.method : 'GET')).toUpperCase();
		if (method === 'GET') return req;
		const action = { id: ++actionSeq,
			label: actionLabel(typeof input === 'string' ? input : input instanceof URL ? input.href : input.url) };
		const show = setTimeout(() => { actions = [...actions, action]; }, 300);
		req.finally(() => { clearTimeout(show); actions = actions.filter(a => a.id !== action.id); }).catch(() => {});
		return req;
	};
	return () => { window.fetch = realFetch; };
});

onDestroy(() => {
	clearInterval(taskInterval);
	clearInterval(waitingInterval);
});

// The counts behind the badges change when you finish something, so ask again after each move
// (at most every 10 s) and whenever a scan changes the library.
afterNavigate(() => {
	refreshWaiting();
	const nav = (window as any).navigation;
	canBack = nav?.canGoBack ?? true;
	canForward = nav?.canGoForward ?? true;
});
$effect(() => { $libraryVersionStore; refreshWaiting(true); });

async function shutdown() {
	if (!(await ask('Shutdown fernKam?'))) return;
	// In the desktop app, close the window the way its X does: the launcher
	// stops the backend first and the window goes last. /api/shutdown alone
	// left the window up on "Backend stopped". Plain browsers keep using it.
	const desktop = (window as any).pywebview?.api;
	if (desktop?.quit) { desktop.quit(); return; }
	try { await fetch('/api/shutdown', { method: 'POST' }); } catch { /* expected */ }
}

// ── Rail: names beside the icons when there is room; your choice is kept, and a narrow window
// (fernKam's smallest is 900 px) always gets the icons.
let winW = $state(1400);
const wide = $derived(winW >= 1100);
const RAIL_KEY = 'fernkam-rail';
let railWanted = $state(typeof localStorage === 'undefined' || localStorage.getItem(RAIL_KEY) !== 'compact');
const expanded = $derived(railWanted && wide);
function toggleRail() {
	railWanted = !railWanted;
	localStorage.setItem(RAIL_KEY, railWanted ? 'wide' : 'compact');
}

/** Library goes back to where you were in it (album, tag, tab) rather than to the start. */
let libraryHref = $state('/photos?tab=albums');
$effect(() => { if ($page.url.pathname === '/photos') libraryHref = $page.url.pathname + $page.url.search; });

function count(n: number | undefined): string {
	if (!n) return '';
	return n >= 10_000 ? `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k` : n.toLocaleString();
}
function badge(kind: NavItem['badge']): string {
	if (kind === 'outside') return count(outsideChanges);
	const w = $waitingStore;
	return !kind || !w ? '' : count(w[kind]);
}

let toolsOpen = $state(false);
let paletteOpen = $state(false);

function closeToolsMenu(e: MouseEvent) {
	if (!toolsOpen) return;
	const target = e.target as HTMLElement;
	if (!target.closest('[data-tools-menu]')) toolsOpen = false;
}

function isActive(item: NavItem) {
	const p = $page.url.pathname;
	return item.href === '/' ? p === '/' : p.startsWith(item.href.split('?')[0]);
}

// Back and forward: the window has no browser around it, so no back button. Alt+Left and Alt+Right
// do the same, and Ctrl+K opens the search box from any page.
let canBack = $state(true);
let canForward = $state(true);
function onKey(e: KeyboardEvent) {
	if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); paletteOpen = !paletteOpen; }
	else if (e.altKey && !e.ctrlKey && !e.shiftKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
		e.preventDefault();
		if (e.key === 'ArrowLeft') history.back(); else history.forward();
	}
}

// Pages whose grid follows the thumbnail slider, which sits in the top row for them (the Library
// page has it in its own toolbar).
const SLIDER_PAGES = ['/file-shoots', '/people', '/stacks', '/tag-review', '/wildlife', '/review', '/discover', '/local-'];
const showSlider = $derived(SLIDER_PAGES.some(p => $page.url.pathname.startsWith(p)));
</script>

{#snippet navLink(item: NavItem)}
	{@const active = isActive(item)}
	{@const Icon = item.icon}
	{@const n = badge(item.badge)}
	<a
		href={item.href === '/photos' ? libraryHref : item.href}
		title={expanded ? undefined : item.label}
		aria-label={item.label}
		class="relative h-9 flex items-center rounded-lg transition-colors group shrink-0
			{expanded ? 'gap-2 px-2 w-full' : 'justify-center w-10'}
			{active ? 'bg-amber-500/20 text-amber-400' : 'text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800'}"
	>
		<Icon size={18} class="shrink-0" />
		{#if expanded}
			<span class="text-[12.5px] truncate">{item.label}</span>
			{#if n}<span class="ml-auto text-[10px] leading-none px-1.5 py-1 rounded-full bg-zinc-800 text-zinc-300 shrink-0">{n}</span>{/if}
		{:else}
			{#if n}<span class="absolute -top-0.5 -right-0.5 min-w-4 h-4 px-1 rounded-full bg-amber-500 text-zinc-950 text-[9px] font-semibold flex items-center justify-center">{n.replace(/,(\d)\d\d$/, '.$1k')}</span>{/if}
			<span class="pointer-events-none absolute left-full ml-2 px-2 py-1 rounded bg-zinc-800 text-zinc-200 text-xs whitespace-nowrap opacity-0 group-hover:opacity-100 transition-opacity z-50 shadow-lg">{item.label}</span>
		{/if}
	</a>
{/snippet}

<div class="flex h-screen overflow-hidden bg-zinc-950">
	<!-- Rail: where you go, with what is waiting beside it -->
	<aside class="shrink-0 bg-zinc-900 border-r border-zinc-800 flex flex-col py-2 gap-0.5 z-30 {expanded ? 'w-44 px-2' : 'w-14 items-center'}">
		<a href="/" class="h-10 flex items-center mb-1 hover:opacity-80 transition-opacity {expanded ? 'gap-2 px-1.5' : 'justify-center w-10'}" title="fernKam">
			<img src="/favicon.svg" alt="fernKam" class="w-7 h-7 shrink-0" />
			{#if expanded}<span class="text-sm font-semibold text-zinc-100">fernKam</span>{/if}
		</a>

		{#each railMain as item}{@render navLink(item)}{/each}
		<div class="my-1.5 h-px bg-zinc-800 shrink-0 {expanded ? 'mx-1' : 'w-6'}"></div>
		{#each railQueues as item}{@render navLink(item)}{/each}

		<div class="flex-1"></div>

		<!-- Tools: what the top bar's menu held -->
		<div class="relative {expanded ? 'w-full' : ''}" data-tools-menu>
			<button
				onclick={() => toolsOpen = !toolsOpen}
				title={expanded ? undefined : 'Tools'}
				aria-label="Tools"
				class="h-9 flex items-center rounded-lg transition-colors text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800
					{expanded ? 'gap-2.5 px-2.5 w-full' : 'justify-center w-10'} {toolsOpen ? 'bg-zinc-800 text-zinc-100' : ''}"
			>
				<Wrench size={18} class="shrink-0" />
				{#if expanded}<span class="text-[13px]">Tools</span><ChevronRight size={14} class="ml-auto" />{/if}
				{#if !expanded && outsideChanges > 0}<span class="absolute top-1 right-1 w-2 h-2 rounded-full bg-sky-400"></span>{/if}
			</button>
			{#if toolsOpen}
				<div class="absolute left-full bottom-0 ml-2 w-60 max-h-[80vh] overflow-y-auto bg-zinc-900 border border-zinc-800 rounded-lg shadow-xl py-1 z-50">
					{#each toolsItems as item}
						{@const Icon = item.icon}
						{@const n = badge(item.badge)}
						<a
							href={item.href}
							onclick={() => toolsOpen = false}
							class="flex items-center gap-2 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800 hover:text-amber-300 transition-colors"
						>
							<Icon size={14} /> {item.label}
							{#if n}<span class="ml-auto text-[11px] leading-none px-1.5 py-1 rounded-full bg-sky-500/15 text-sky-300">{n}</span>{/if}
						</a>
					{/each}
				</div>
			{/if}
		</div>

		{@render navLink(settingsItem)}

		<button
			onclick={shutdown}
			title={expanded ? undefined : 'Shutdown fernKam'}
			aria-label="Shutdown fernKam"
			class="h-9 flex items-center rounded-lg text-zinc-500 hover:text-red-400 hover:bg-zinc-800 transition-colors shrink-0
				{expanded ? 'gap-2.5 px-2.5 w-full' : 'justify-center w-10'}"
		>
			<Power size={17} class="shrink-0" />
			{#if expanded}<span class="text-[13px]">Quit</span>{/if}
		</button>

		{#if wide}
			<button
				onclick={toggleRail}
				title={railWanted ? 'Show icons only' : 'Show names'}
				aria-label={railWanted ? 'Show icons only' : 'Show names'}
				class="h-7 flex items-center rounded-lg text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 transition-colors shrink-0
					{expanded ? 'px-2.5 w-full justify-end' : 'justify-center w-10'}"
			>
				{#if expanded}<ChevronsLeft size={15} />{:else}<ChevronsRight size={15} />{/if}
			</button>
		{/if}
	</aside>

	<div class="flex flex-col flex-1 overflow-hidden min-w-0">
		<!-- One top row: back and forward, the search box, and what is running -->
		<div class="shrink-0 h-9 bg-zinc-900 border-b border-zinc-800 flex items-center gap-2 px-2 relative z-20">
			<button onclick={() => history.back()} disabled={!canBack} title="Back (Alt+←)" aria-label="Back"
				class="p-1.5 rounded text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 disabled:opacity-30 disabled:hover:bg-transparent transition-colors"><ChevronLeft size={16} /></button>
			<button onclick={() => history.forward()} disabled={!canForward} title="Forward (Alt+→)" aria-label="Forward"
				class="p-1.5 rounded text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 disabled:opacity-30 disabled:hover:bg-transparent transition-colors"><ChevronRight size={16} /></button>

			<div class="flex-1 flex justify-center min-w-0">
				<button onclick={() => paletteOpen = true}
					class="w-full max-w-[440px] min-w-[150px] h-6 flex items-center gap-2 px-3 rounded-full bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-400 text-xs transition-colors">
					<Search size={13} class="shrink-0" />
					<span class="truncate">Find anything</span>
					<kbd class="ml-auto text-[10px] px-1.5 rounded border border-zinc-600 text-zinc-400 shrink-0">Ctrl K</kbd>
				</button>
			</div>

			<div class="flex items-center gap-3 min-w-0 shrink-0 justify-end">
				{#if taskRunning || actions.length}
					<div class="flex items-center gap-2 min-w-0 max-w-[340px] px-2.5 py-0.5 rounded-full bg-zinc-800 text-xs">
						<div class="w-3 h-3 border border-amber-500 border-t-transparent rounded-full animate-spin shrink-0"></div>
						<span class="text-amber-400 truncate">{[...(taskRunning ? [taskMessage] : []), ...actions.map(a => a.label)].join(' · ')}</span>
					</div>
				{/if}
				{#if outsideChanges > 0}
					<a
						href="/outside-changes"
						class="shrink-0 flex items-center gap-1 px-2 py-0.5 rounded bg-sky-500/15 text-sky-300 hover:bg-sky-500/25 transition-colors text-xs"
						title="{outsideChanges} {outsideChanges === 1 ? 'photo' : 'photos'} edited outside fernKam; fernKam picked up the changes"
					>
						<FileDiff size={12} />
						{outsideChanges}{#if wide}&nbsp;changed outside fernKam{/if}
					</a>
				{/if}
				{#if $statusCountStore && $page.url.pathname !== '/photos' && wide}
					<span class="text-xs text-zinc-400 truncate max-w-[220px]">{$statusCountStore}</span>
				{/if}
				{#if showSlider}<ThumbSlider />{/if}
			</div>
		</div>

		<main class="flex-1 overflow-y-auto bg-zinc-950">
			{@render children()}
		</main>
	</div>
</div>

<svelte:window bind:innerWidth={winW} onclick={closeToolsMenu} onkeydown={onKey} />

<CommandPalette bind:open={paletteOpen} />

<!-- One mounted dialog host for the whole app (replaces window.alert/confirm) -->
<AppDialog />
