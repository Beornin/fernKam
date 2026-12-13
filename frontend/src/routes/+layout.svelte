<script lang="ts">
	import { ask, toast } from '$lib/dialog.svelte';
	import AppDialog from '$lib/components/AppDialog.svelte';
import '../app.css';
import { page } from '$app/stores';
import { Images, Tag, Users, FolderOpen, Search, Activity, MapPin, RefreshCw, Power, ScanFace, ZoomIn, Bug, Workflow, Bookmark, Copy, CalendarDays, CalendarClock, Layers, Star, Wrench, Settings, ChevronDown, Database,
	Sparkles, FileDiff, Tags, FolderInput
} from '@lucide/svelte';
import { onMount, onDestroy } from 'svelte';
import { thumbSizeStore, statusCountStore, libraryVersionStore } from '$lib/stores';
import { inferTab } from '$lib/shellFilters';

let { children } = $props();

let thumbSize = $state(180);
const unsubThumb = thumbSizeStore.subscribe(v => { thumbSize = v; });

let taskMessage = $state('No active process');
let taskRunning = $state(false);
let taskInterval: ReturnType<typeof setInterval>;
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
		taskMessage = running.length > 0 ? running[0].message : 'No active process';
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
	unsubThumb();
});

async function shutdown() {
	if (!(await ask('Shutdown fernKam?'))) return;
	// In the desktop app, close the window the way its X does: the launcher
	// stops the backend first and the window goes last. /api/shutdown alone
	// left the window up on "Backend stopped". Plain browsers keep using it.
	const desktop = (window as any).pywebview?.api;
	if (desktop?.quit) { desktop.quit(); return; }
	try { await fetch('/api/shutdown', { method: 'POST' }); } catch { /* expected */ }
}

const navItems = [
	{ href: '/', label: 'Home', icon: Activity, exact: true },
	{ href: '/photos?tab=albums', label: 'Albums', icon: FolderOpen, tab: 'albums' },
	{ href: '/photos?tab=tags', label: 'Tags', icon: Tag, tab: 'tags' },
	{ href: '/photos?tab=search', label: 'Search', icon: Search, tab: 'search' },
	{ href: '/smart-albums', label: 'Smart Albums', icon: Bookmark, exact: false },
	{ href: '/photos?tab=timeline', label: 'Timeline', icon: CalendarDays, tab: 'timeline' },
	{ href: '/photos?tab=people', label: 'People', icon: Users, tab: 'people' },
	{ href: '/photos?tab=labels', label: 'Labels', icon: Star, tab: 'labels' },
	{ href: '/discover', label: 'Discover', icon: Sparkles, exact: false },
	{ href: '/review', label: 'Face Review', icon: ScanFace, exact: false },
	{ href: '/tag-review', label: 'Tag Review', icon: Tags, exact: false },
	{ href: '/photos?view=map', label: 'Map', icon: MapPin, view: 'map' },
];

// Less-frequent, tool-like destinations — grouped under the header's Tools
// menu instead of the left rail so the rail stays focused on daily browsing.
const toolsItems = [
	{ href: '/maintenance', label: 'Maintenance', icon: Database },
	{ href: '/duplicates', label: 'Duplicates', icon: Copy },
	{ href: '/date-inference', label: 'Date Inference', icon: CalendarClock },
	{ href: '/stacks', label: 'Stacks', icon: Layers },
	{ href: '/workflows', label: 'Workflows', icon: Workflow },
	{ href: '/file-shoots', label: 'File Shoots', icon: FolderInput },
	{ href: '/outside-changes', label: 'Changed Outside fernKam', icon: FileDiff },
	{ href: '/tasks', label: 'Tasks', icon: RefreshCw },
	{ href: '/logs', label: 'Logs', icon: Bug },
	// One-off tools kept on this machine only (git-ignored routes/local-*).
	...Object.keys(import.meta.glob('./local-*/+page.svelte')).map(p => {
		const href = p.slice(1, -'/+page.svelte'.length), name = href.slice('/local-'.length).replace(/-/g, ' ');
		return { href, label: name[0].toUpperCase() + name.slice(1), icon: Wrench };
	}),
];

let toolsOpen = $state(false);

function closeToolsMenu(e: MouseEvent) {
	if (!toolsOpen) return;
	const target = e.target as HTMLElement;
	if (!target.closest('[data-tools-menu]')) toolsOpen = false;
}

function isActive(item: typeof navItems[0]) {
	if (item.exact) return $page.url.pathname === item.href;
	if ('view' in item && item.view) {
		return $page.url.pathname === '/photos' && $page.url.searchParams.get('view') === item.view;
	}
	if ('tab' in item && item.tab) {
		return $page.url.pathname === '/photos'
			&& $page.url.searchParams.get('view') !== 'map'
			&& inferTab($page.url.searchParams) === item.tab;
	}
	return $page.url.pathname.startsWith(item.href);
}
</script>

<div class="flex h-screen overflow-hidden bg-zinc-950">
	<!-- Slim nav rail -->
	<aside class="w-14 shrink-0 bg-zinc-900 border-r border-zinc-800 flex flex-col items-center py-2 gap-0.5 z-10">
		<!-- Logo -->
		<a href="/" class="w-10 h-10 flex items-center justify-center mb-1 hover:opacity-80 transition-opacity" title="fernKam">
			<img src="/favicon.svg" alt="fernKam" class="w-8 h-8" />
		</a>

		<!-- Nav icons -->
		{#each navItems as item}
			{@const active = isActive(item)}
			{@const Icon = item.icon}
			<a
				href={item.href}
				title={item.label}
				class="relative w-10 h-10 flex items-center justify-center rounded-lg transition-colors group
					{active ? 'bg-amber-500/20 text-amber-400' : 'text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800'}"
			>
				<Icon size={18} />
				<span class="pointer-events-none absolute left-full ml-2 px-2 py-1 rounded bg-zinc-800 text-zinc-200 text-xs whitespace-nowrap opacity-0 group-hover:opacity-100 transition-opacity z-50 shadow-lg">
					{item.label}
				</span>
			</a>
		{/each}

		<!-- Spacer -->
		<div class="flex-1"></div>

		<!-- Shutdown -->
		<button
			onclick={shutdown}
			title="Shutdown fernKam"
			class="w-10 h-10 flex items-center justify-center rounded-lg text-zinc-600 hover:text-red-400 hover:bg-zinc-800 transition-colors"
		>
			<Power size={16} />
		</button>
	</aside>

	<!-- Content + status bar -->
	<div class="flex flex-col flex-1 overflow-hidden">
		<!-- Top header bar: Tools / Settings (digiKam-style menu, separate from the browsing rail) -->
		<div class="shrink-0 h-9 bg-zinc-900 border-b border-zinc-800 flex items-center justify-end px-2 gap-1 relative z-20">
			<div class="relative" data-tools-menu>
				<button
					onclick={() => toolsOpen = !toolsOpen}
					class="flex items-center gap-1 px-2 py-1 rounded text-xs text-zinc-400 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
				>
					<Wrench size={13} /> Tools <ChevronDown size={12} class={toolsOpen ? 'rotate-180 transition-transform' : 'transition-transform'} />
				</button>
				{#if toolsOpen}
					<div class="absolute right-0 top-full mt-1 w-48 bg-zinc-900 border border-zinc-800 rounded-lg shadow-xl py-1 z-30">
						{#each toolsItems as item}
							{@const Icon = item.icon}
							<a
								href={item.href}
								onclick={() => toolsOpen = false}
								class="flex items-center gap-2 px-3 py-1.5 text-xs text-zinc-300 hover:bg-zinc-800 hover:text-amber-300 transition-colors"
							>
								<Icon size={14} /> {item.label}
							</a>
						{/each}
					</div>
				{/if}
			</div>
			<a
				href="/settings"
				title="Settings"
				class="flex items-center gap-1 px-2 py-1 rounded text-xs text-zinc-400 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
			>
				<Settings size={13} /> Settings
			</a>
		</div>

		<main class="flex-1 overflow-y-auto bg-zinc-950">
			{@render children()}
		</main>

		<!-- Bottom status bar -->
		<div class="shrink-0 h-8 bg-zinc-900 border-t border-zinc-800 flex items-center px-3 gap-3 text-xs text-zinc-500 select-none">
			<!-- Item count from page context -->
			<span class="text-zinc-600 min-w-0 truncate">{$statusCountStore || ''}</span>

			<!-- Task status (center) -->
			<div class="flex-1 flex items-center justify-center gap-2 min-w-0">
				{#if taskRunning || actions.length}
					<div class="w-3 h-3 border border-amber-500 border-t-transparent rounded-full animate-spin shrink-0"></div>
					<span class="text-amber-400 truncate">{[...(taskRunning ? [taskMessage] : []), ...actions.map(a => a.label)].join(' · ')}</span>
				{:else}
					<span class="text-zinc-600 truncate">{taskMessage}</span>
				{/if}
			</div>

			{#if outsideChanges > 0}
				<a
					href="/outside-changes"
					class="shrink-0 flex items-center gap-1 px-2 py-0.5 rounded bg-sky-500/15 text-sky-300 hover:bg-sky-500/25 transition-colors"
					title="Files were edited outside fernKam; fernKam picked up the changes"
				>
					<FileDiff size={12} />
					{outsideChanges} {outsideChanges === 1 ? 'photo' : 'photos'} changed outside fernKam
				</a>
			{/if}

			<!-- Thumb size slider (right) -->
			<div class="flex items-center gap-1.5 shrink-0">
				<ZoomIn size={11} class="text-zinc-600" />
				<input
					type="range" min="80" max="400" step="20"
					value={thumbSize}
					oninput={(e) => thumbSizeStore.set(Number(e.currentTarget.value))}
					class="w-20 accent-amber-500 cursor-pointer h-1"
					title="Thumbnail size"
				/>
				<span class="text-zinc-600 w-8 text-right">{thumbSize}px</span>
			</div>
		</div>
	</div>
</div>

<svelte:window onclick={closeToolsMenu} />

<!-- One mounted dialog host for the whole app (replaces window.alert/confirm) -->
<AppDialog />
