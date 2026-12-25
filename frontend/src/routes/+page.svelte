<script lang="ts">
	import { ask } from '$lib/dialog.svelte';
	import { Download, RefreshCw, Save, RotateCcw, FileSearch, FolderInput, Tags, PawPrint, ScanFace, FileDiff, Star, Database, Workflow, Loader2 } from '@lucide/svelte';
	import { onMount } from 'svelte';
	import { api } from '$lib/api';
	import { waitingStore, refreshWaiting } from '$lib/waiting';
	import { getThumbSize } from '$lib/thumbUtils';

	let showImportModal = $state(false);
	let importPath = $state('');
	let importing = $state(false);
	let importResult = $state<string | null>(null);
	let scanning = $state(false);
	let scanResult = $state<string | null>(null);

	// Refresh metadata state
	let refreshingMeta = $state(false);
	let refreshMetaResult = $state<string | null>(null);

	onMount(() => refreshWaiting(true));

	async function refreshAllMetadata() {
		refreshingMeta = true;
		refreshMetaResult = null;
		try {
			const data = await api.sync.refreshMetadata();
			if (data.task_id) {
				refreshMetaResult = `Started: ${data.queued.toLocaleString()} photos queued. Check Tasks for progress.`;
			} else {
				refreshMetaResult = data.message;
			}
		} catch (e) {
			refreshMetaResult = `Failed: ${e}`;
		} finally {
			refreshingMeta = false;
		}
	}

	// Backup state
	let showBackupModal = $state(false);
	let backingUp = $state(false);
	let backupResult = $state<string | null>(null);
	let backups = $state<any[]>([]);
	let backupDir = $state('');
	let loadingBackups = $state(false);
	let restoringPath = $state<string | null>(null);
	let restoreResult = $state<string | null>(null);

	async function startImport() {
		if (!importPath) return;
		importing = true;
		importResult = null;
		try {
			// Convert backslashes to forward slashes for JSON. scanLibrary throws
			// with the server's message on a refusal (409 while another scan or
			// file workflow is running) instead of reporting "Added: undefined".
			await api.sync.scanLibrary({ custom_path: importPath.replace(/\\/g, '/') });
			importResult = `Scan started in background. Check Tasks page for progress.`;
			showImportModal = false; // Close modal after starting
		} catch (e) {
			importResult = `Import failed: ${e}`;
		} finally {
			importing = false;
		}
	}

	// The same call as Maintenance's "Scan library".
	async function scanLibrary() {
		scanning = true;
		scanResult = null;
		try {
			await api.sync.scanLibrary();
			scanResult = `Scan started in background. Check the Tasks page for progress.`;
		} catch (e) {
			scanResult = `Scan failed: ${e}`;
		} finally {
			scanning = false;
		}
	}

	let libraryRoot = $state('');

	function openImport() {
		importPath = libraryRoot ? `${libraryRoot}/` : '';
		if (!libraryRoot) {
			api.sync.libraryRoot().then(r => {
				libraryRoot = r.library_root;
				if (!importPath) importPath = `${libraryRoot}/`;
			}).catch(() => { /* the backend still validates the path */ });
		}
		importResult = null;
		showImportModal = true;
	}

	async function openBackupModal() {
		backupResult = null;
		restoreResult = null;
		showBackupModal = true;
		loadingBackups = true;
		try {
			const res = await fetch('/api/backup/list');
			const data = await res.json();
			backups = data.backups || [];
			backupDir = data.backup_dir || '';
		} catch (e) {
			backupResult = `Failed to load backups: ${e}`;
		} finally {
			loadingBackups = false;
		}
	}

	async function createBackup() {
		backingUp = true;
		backupResult = null;
		try {
			const res = await fetch('/api/backup/create', { method: 'POST' });
			const data = await res.json();
			backupResult = data.message;
			if (data.ok) {
				// Refresh list
				const r2 = await fetch('/api/backup/list');
				const d2 = await r2.json();
				backups = d2.backups || [];
				refreshWaiting(true);
			}
		} catch (e) {
			backupResult = `Backup failed: ${e}`;
		} finally {
			backingUp = false;
		}
	}

	async function restoreBackup(path: string) {
		if (!(await ask(`Restore from this backup? This will overwrite the current database.`))) return;
		restoringPath = path;
		restoreResult = null;
		try {
			const res = await fetch('/api/backup/restore', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ backup_path: path })
			});
			const data = await res.json();
			restoreResult = data.message;
		} catch (e) {
			restoreResult = `Restore failed: ${e}`;
		} finally {
			restoringPath = null;
		}
	}

	const w = $derived($waitingStore);
	const plural = (x: number, one: string) => `${x.toLocaleString()} ${one}${x === 1 ? '' : 's'}`;
	const nothingWaiting = $derived(!!w && !w.shoots && !w.todo && !w.unverified && !w.suggestions && !w.wildlife && !w.faces && !w.outside);
	function ago(date: string): string {
		const days = Math.round((Date.now() - new Date(`${date}T12:00`).getTime()) / 864e5);
		return days <= 0 ? 'today' : days === 1 ? 'yesterday' : `${days} days ago`;
	}
</script>

{#snippet queue(Icon: typeof Tags, title: string, detail: string, href: string, button: string, accent = false)}
	<div class="flex items-center gap-3 px-4 py-3 border-b border-zinc-800 last:border-b-0">
		<Icon size={18} class="shrink-0 {accent ? 'text-amber-400' : 'text-zinc-400'}" />
		<div class="flex-1 min-w-0">
			<div class="text-sm text-zinc-100">{title}</div>
			<div class="text-xs text-zinc-400">{detail}</div>
		</div>
		<a {href} class="shrink-0 text-xs px-3 py-1.5 rounded-lg transition-colors {accent ? 'bg-amber-600 text-white hover:bg-amber-500' : 'bg-zinc-800 text-zinc-200 hover:bg-zinc-700'}">{button}</a>
	</div>
{/snippet}

<div class="p-8 max-w-5xl mx-auto">
	<h1 class="text-2xl font-semibold text-zinc-100 mb-5">Waiting for you</h1>

	<div class="flex flex-col lg:flex-row gap-6 items-start">
		<!-- What needs you, most useful first -->
		<div class="w-full lg:flex-1 min-w-0 bg-zinc-900 border border-zinc-800 rounded-xl overflow-hidden">
			{#if !w}
				<div class="px-4 py-6 text-sm text-zinc-400 flex items-center gap-2"><Loader2 size={14} class="animate-spin" /> Counting what is waiting…</div>
			{:else if nothingWaiting}
				<div class="px-4 py-6 text-sm text-zinc-300">Nothing is waiting. No shoots to file, nothing to verify, no faces to review.</div>
			{:else}
				{#if w.shoots}{@render queue(FolderInput, 'File shoots', `${plural(w.shoots, 'shoot')}, ${plural(w.shots, 'shot')} waiting to be filed`, '/file-shoots', 'File shoots', true)}{/if}
				{#if w.todo}{@render queue(Star, 'To do', `${plural(w.todo, 'photo')} marked to come back to`, `/photos?tab=tags&tag_id=${w.todo_tag_id}`, 'Open')}{/if}
				{#if w.unverified || w.suggestions}{@render queue(Tags, 'Tag review', `${plural(w.unverified, 'tag')} to verify, ${plural(w.suggestions, 'suggestion')}`, '/tag-review', 'Review tags')}{/if}
				{#if w.wildlife}{@render queue(PawPrint, 'Wildlife review', `${plural(w.wildlife, 'photo')} likely a species`, '/wildlife', 'Review wildlife')}{/if}
				{#if w.faces}{@render queue(ScanFace, 'Face review', `${plural(w.faces, 'face')} to review`, '/review', 'Review faces')}{/if}
				{#if w.outside}{@render queue(FileDiff, 'Changed outside fernKam', `${plural(w.outside, 'photo')} picked up`, '/outside-changes', 'See changes')}{/if}
			{/if}
		</div>

		<!-- The library itself -->
		<div class="w-full lg:w-72 shrink-0 bg-zinc-900 border border-zinc-800 rounded-xl p-5">
			<div class="text-xs text-zinc-400">Library</div>
			<div class="text-2xl font-semibold text-zinc-100">{w ? plural(w.photos, 'photo') : '…'}</div>
			<div class="text-xs text-zinc-400 mt-1">
				{#if w?.last_backup}Last backup {ago(w.last_backup.date)}{:else if w}No backup yet{/if}
			</div>
			<div class="grid grid-cols-2 gap-2 mt-4">
				<button onclick={openImport} class="flex items-center justify-center gap-1.5 text-xs px-2 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 transition-colors"
					title="Scan a folder inside the library and import its new photos"><Download size={13} /> Import</button>
				<button onclick={scanLibrary} disabled={scanning} class="flex items-center justify-center gap-1.5 text-xs px-2 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 transition-colors disabled:opacity-50"
					title="Look through the whole library for new, moved and changed files"><RefreshCw size={13} class={scanning ? 'animate-spin' : ''} /> Scan library</button>
				<button onclick={openBackupModal} class="flex items-center justify-center gap-1.5 text-xs px-2 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 transition-colors"
					title="Create or restore a database backup"><Save size={13} /> Back up</button>
				<button onclick={refreshAllMetadata} disabled={refreshingMeta} class="flex items-center justify-center gap-1.5 text-xs px-2 py-2 rounded-lg bg-zinc-800 hover:bg-zinc-700 text-zinc-200 transition-colors disabled:opacity-50"
					title="Re-read EXIF, GPS, camera and dates from every file"><FileSearch size={13} class={refreshingMeta ? 'animate-pulse' : ''} /> Re-read files</button>
			</div>
			{#if scanResult}<div class="mt-3 text-xs {scanResult.startsWith('Scan failed') ? 'text-red-400' : 'text-emerald-400'}">{scanResult}</div>{/if}
			{#if refreshMetaResult}<div class="mt-3 text-xs {refreshMetaResult.startsWith('Failed') ? 'text-red-400' : 'text-sky-400'}">{refreshMetaResult}</div>{/if}
			<div class="flex gap-4 mt-4 pt-3 border-t border-zinc-800 text-xs">
				<a href="/maintenance" class="flex items-center gap-1 text-zinc-300 hover:text-amber-300"><Database size={12} /> Maintenance</a>
				<a href="/workflows" class="flex items-center gap-1 text-zinc-300 hover:text-amber-300"><Workflow size={12} /> Workflows</a>
			</div>
		</div>
	</div>

	{#if w?.latest_shoots.length}
		<h2 class="text-sm text-zinc-300 mt-8 mb-2">Newest shoots waiting to be filed</h2>
		<div class="grid grid-cols-3 sm:grid-cols-6 gap-2">
			{#each w.latest_shoots as s (s.shoot)}
				<a href="/file-shoots" class="group block rounded-lg overflow-hidden bg-zinc-900 border border-zinc-800 hover:border-amber-500/60 transition-colors" title={s.shoot}>
					{#if s.cover}
						<img src="/media/thumbnail/{s.cover}?size={getThumbSize(180)}" alt="" class="w-full aspect-[4/3] object-cover" loading="lazy" />
					{/if}
					<div class="px-2 py-1.5">
						<div class="text-[11px] text-zinc-200 truncate">{s.date ?? s.shoot.split('/').pop()}</div>
						<div class="text-[11px] text-zinc-400">{plural(s.shots, 'shot')}</div>
					</div>
				</a>
			{/each}
		</div>
	{/if}
</div>

<!-- Backup Modal -->
{#if showBackupModal}
	<div class="fixed inset-0 bg-black/80 flex items-center justify-center z-50 p-4">
		<div class="bg-zinc-900 border border-zinc-700 rounded-xl p-6 w-full max-w-lg max-h-[90vh] flex flex-col">
			<div class="flex items-center justify-between mb-4">
				<div class="flex items-center gap-3">
					<div class="p-2 bg-amber-500/10 rounded-lg">
						<Save size={20} class="text-amber-400" />
					</div>
					<h2 class="text-xl font-semibold text-zinc-100">Database Backup</h2>
				</div>
				<button onclick={() => showBackupModal = false} class="text-zinc-500 hover:text-zinc-200 text-xl leading-none">&times;</button>
			</div>

			{#if backupDir}
				<p class="text-xs text-zinc-500 mb-4 font-mono truncate">{backupDir}</p>
			{/if}

			<button
				onclick={createBackup}
				disabled={backingUp}
				class="w-full py-2.5 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-medium text-sm transition-colors disabled:opacity-50 flex items-center justify-center gap-2 mb-3"
			>
				<Save size={14} />
				{backingUp ? 'Creating backup…' : 'Create Backup Now'}
			</button>

			{#if backupResult}
				<div class="mb-3 p-3 rounded-lg text-xs {backupResult.includes('saved') ? 'bg-emerald-500/10 text-emerald-400' : 'bg-red-500/10 text-red-400'}">
					{backupResult}
				</div>
			{/if}

			{#if restoreResult}
				<div class="mb-3 p-3 rounded-lg text-xs {restoreResult.includes('success') || restoreResult.includes('Restored') ? 'bg-emerald-500/10 text-emerald-400' : 'bg-red-500/10 text-red-400'}">
					{restoreResult}
				</div>
			{/if}

			<div class="flex-1 overflow-y-auto">
				<h3 class="text-sm font-medium text-zinc-400 mb-2">Available Backups</h3>
				{#if loadingBackups}
					<p class="text-xs text-zinc-500">Loading…</p>
				{:else if backups.length === 0}
					<p class="text-xs text-zinc-500">No backups found.</p>
				{:else}
					<div class="space-y-1.5">
						{#each backups as b}
							<div class="flex items-center justify-between bg-zinc-800 rounded-lg px-3 py-2">
								<div>
									<span class="text-sm text-zinc-200">{b.label}</span>
									<span class="ml-2 text-xs text-zinc-500">{b.size_kb.toLocaleString()} KB</span>
								</div>
								<button
									onclick={() => restoreBackup(b.path)}
									disabled={restoringPath === b.path}
									class="text-xs px-2.5 py-1 rounded bg-zinc-700 hover:bg-amber-700 text-zinc-300 hover:text-white transition-colors flex items-center gap-1 disabled:opacity-50"
								>
									<RotateCcw size={11} />
									{restoringPath === b.path ? 'Restoring…' : 'Restore'}
								</button>
							</div>
						{/each}
					</div>
				{/if}
			</div>
		</div>
	</div>
{/if}

{#if showImportModal}
	<div class="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4">
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 w-full max-w-md">
			<h2 class="text-xl font-semibold text-zinc-100 mb-4">Import Photos</h2>

			<div class="mb-4">
				<label for="import-path" class="block text-sm text-zinc-400 mb-2">Folder inside your library</label>
				<input
					id="import-path"
					type="text"
					bind:value={importPath}
					placeholder={libraryRoot || 'D:/Pictures and Videos'}
					class="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-4 py-2 text-zinc-100 focus:outline-none focus:border-emerald-500"
				/>
				<p class="mt-2 text-xs text-zinc-500">
					fernKam catalogues everything under {libraryRoot || 'LIBRARY_ROOT'}. To add photos from
					elsewhere (a card, a download folder), copy them into the library first, then import that folder.
				</p>
			</div>

			{#if importResult}
				<div class="mb-4 p-3 rounded-lg {importResult.startsWith('Import failed') ? 'bg-red-500/10 text-red-400' : 'bg-emerald-500/10 text-emerald-400'} text-sm">
					{importResult}
				</div>
			{/if}

			<div class="flex gap-3 justify-end">
				<button
					onclick={() => showImportModal = false}
					disabled={importing}
					class="px-4 py-2 rounded-lg text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 transition-colors disabled:opacity-50"
				>
					Cancel
				</button>
				<button
					onclick={startImport}
					disabled={importing || !importPath}
					class="px-4 py-2 rounded-lg bg-emerald-500 text-zinc-900 font-medium hover:bg-emerald-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
				>
					{importing ? 'Importing...' : 'Start Import'}
				</button>
			</div>
		</div>
	</div>
{/if}
