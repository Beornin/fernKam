<script lang="ts">
	import { onMount } from 'svelte';
	import { Database, HardDrive, RefreshCw, ArrowRight, CheckCircle, AlertCircle, Loader2, FolderSearch, Gauge, Wrench, Sparkles, Trash2 } from '@lucide/svelte';
	import { api } from '$lib/api';
	import { ask } from '$lib/dialog.svelte';
	import { formatBytes } from '$lib/format';

	let status = $state<{
		dirty_count: number;
		never_synced_count: number;
		last_sync: string | null;
	} | null>(null);

	let loadingStatus = $state(false);

	// ── Scan library ──
	let rescanning = $state(false);
	let rescanResult = $state<string | null>(null);

	async function pollRescanTask(taskId: string) {
		for (;;) {
			await new Promise(r => setTimeout(r, 1500));
			const t = await api.sync.task(taskId);
			if (!t) break;
			if (t.status === 'completed') { rescanResult = t.message; break; }
			if (t.status === 'failed') { rescanResult = `Failed: ${t.message}`; break; }
			rescanResult = t.message;
		}
		rescanning = false;
	}

	async function runRescanLibrary() {
		rescanning = true;
		rescanResult = null;
		try {
			const r = await api.sync.scanLibrary();
			rescanResult = r.message;
			if (r.task_id) pollRescanTask(r.task_id);
			else rescanning = false;
		} catch (e) {
			rescanResult = `Failed: ${e}`;
			rescanning = false;
		}
	}

	// ── Database stats + optimization ──
	let dbStats = $state<Awaited<ReturnType<typeof api.sync.dbStats>> | null>(null);
	let loadingDbStats = $state(false);
	let vacuuming = $state(false);
	let vacuumResult = $state<string | null>(null);
	let reindexing = $state(false);
	let reindexResult = $state<string | null>(null);
	let rebuildingIndexes = $state(false);
	let rebuildIndexesResult = $state<string | null>(null);

	async function loadDbStats() {
		loadingDbStats = true;
		try {
			dbStats = await api.sync.dbStats();
		} catch (e) {
			console.error('Failed to load db stats', e);
		} finally {
			loadingDbStats = false;
		}
	}

	async function pollBgTask(taskId: string, onDone: (message: string) => void) {
		for (;;) {
			await new Promise(r => setTimeout(r, 1500));
			const t = await api.sync.task(taskId);
			if (!t || (t.status !== 'running' && t.status !== 'pending')) {   // also cancelled
				onDone(t ? t.message : 'Done');
				break;
			}
		}
	}

	async function runVacuumAnalyze() {
		vacuuming = true;
		vacuumResult = null;
		try {
			const r = await api.sync.vacuumAnalyze();
			await pollBgTask(r.task_id, async (msg) => {
				vacuumResult = msg;
				vacuuming = false;
				await loadDbStats();
			});
		} catch (e) {
			vacuumResult = `Failed: ${e}`;
			vacuuming = false;
		}
	}

	async function runReindex() {
		reindexing = true;
		reindexResult = null;
		try {
			const r = await api.sync.reindex();
			await pollBgTask(r.task_id, (msg) => { reindexResult = msg; reindexing = false; });
		} catch (e) {
			reindexResult = `Failed: ${e}`;
			reindexing = false;
		}
	}

	async function runRebuildIndexes() {
		rebuildingIndexes = true;
		rebuildIndexesResult = null;
		try {
			await api.sync.rebuildIndexes();
			rebuildIndexesResult = 'Done';
		} catch (e) {
			rebuildIndexesResult = `Failed: ${e}`;
		} finally {
			rebuildingIndexes = false;
		}
	}

	let dbToFileSyncing = $state(false);
	// Off by default: a normal run writes only photos with unsaved changes, so
	// files that failed last time are all it retries.
	let rewriteAll = $state(false);
	let dbToFileResult = $state<string | null>(null);

	let fileToDbSyncing = $state(false);
	let fileToDbResult = $state<string | null>(null);

	let backfillThumbs = $state(false);
	let backfillThumbsResult = $state<string | null>(null);

	let backfillCrops = $state(false);
	let backfillCropsResult = $state<string | null>(null);

	let backfillDuration = $state(false);
	let backfillDurationResult = $state<string | null>(null);

	let archivingLowQuality = $state(false);
	let archiveLowQualityResult = $state<string | null>(null);

	let incrementalSweeping = $state(false);
	let incrementalSweepResult = $state<string | null>(null);

	async function loadStatus() {
		loadingStatus = true;
		try {
			const res = await fetch('/api/sync/status');
			status = await res.json();
		} catch (e) {
			console.error('Failed to load status', e);
		} finally {
			loadingStatus = false;
		}
	}

	async function syncDbToFile() {
		dbToFileSyncing = true;
		dbToFileResult = null;
		try {
			const r = await api.sync.writeMetadata({ dirty_only: !rewriteAll });
			if (!r.task_id) { dbToFileResult = r.message; dbToFileSyncing = false; return; }
			await pollBgTask(r.task_id, async (msg) => {
				dbToFileResult = msg;
				dbToFileSyncing = false;
				await loadStatus();
			});
		} catch (e) {
			dbToFileResult = `Failed: ${e}`;
			dbToFileSyncing = false;
		}
	}

	async function syncFileToDb() {
		fileToDbSyncing = true;
		fileToDbResult = null;
		try {
			const r = await api.sync.refreshMetadata();
			if (!r.task_id) { fileToDbResult = r.message; fileToDbSyncing = false; return; }
			await pollBgTask(r.task_id, async (msg) => {
				fileToDbResult = msg;
				fileToDbSyncing = false;
				await loadStatus();
			});
		} catch (e) {
			fileToDbResult = `Failed: ${e}`;
			fileToDbSyncing = false;
		}
	}

	async function runBackfillThumbs() {
		backfillThumbs = true;
		backfillThumbsResult = null;
		try {
			const r = await api.sync.backfillThumbnails();
			if (!r.task_id) { backfillThumbsResult = r.message; backfillThumbs = false; return; }
			await pollBgTask(r.task_id, (msg) => { backfillThumbsResult = msg; backfillThumbs = false; });
		} catch (e) {
			backfillThumbsResult = `Backfill failed: ${e}`;
			backfillThumbs = false;
		}
	}

	async function runBackfillDuration() {
		backfillDuration = true;
		backfillDurationResult = null;
		try {
			const res = await fetch('/api/sync/backfill-video-duration', { method: 'POST' });
			const data = await res.json();
			backfillDurationResult = `Started probing ${data.total} videos (task: ${data.task_id})`;
		} catch (e) {
			backfillDurationResult = `Failed: ${e}`;
		} finally {
			backfillDuration = false;
		}
	}

	async function runBackfillCrops() {
		backfillCrops = true;
		backfillCropsResult = null;
		try {
			const r = await api.sync.backfillCrops();
			if (!r.task_id) { backfillCropsResult = r.message; backfillCrops = false; return; }
			await pollBgTask(r.task_id, (msg) => { backfillCropsResult = msg; backfillCrops = false; });
		} catch (e) {
			backfillCropsResult = `Backfill failed: ${e}`;
			backfillCrops = false;
		}
	}

	// ── Search index: every model's vectors, in one place ──
	let index = $state<Awaited<ReturnType<typeof api.semantic.status>> | null>(null);
	let indexFolder = $state('');
	let indexing = $state(false);
	let indexResult = $state<string | null>(null);

	async function loadIndex() {
		try { index = await api.semantic.status(); } catch { /* advisory */ }
	}

	async function runIndex(params: { album_path?: string; redo?: boolean }) {
		if (params.redo && !params.album_path && !(await ask(
			`Index all ${index?.total.toLocaleString() ?? ''} photos again with ${index?.models.length ?? 'every'} models? ` +
			'This takes hours on the GPU. Only needed if pictures changed in ways a scan cannot see.'))) return;
		indexing = true;
		indexResult = null;
		try {
			const r = await api.semantic.embed(params);
			if (!r.task_id) { indexResult = r.message; return; }
			indexResult = 'Indexing… progress is in the status bar.';
			await pollBgTask(r.task_id, (msg) => { indexResult = msg; });
		} catch (e) {
			indexResult = `Failed: ${e}`;
		} finally {
			indexing = false;
			loadIndex();
		}
	}

	// ── Rebuild: redo chosen kinds of data. Listed in the order the backend runs them. ──
	const REBUILD: { key: string; label: string; help: string; whole?: boolean }[] = [
		{ key: 'files', label: 'Files', help: 'Walks the folder: imports new files, re-reads changed ones, matches files moved or renamed outside fernKam by content, removes entries for files that are gone. New photos outside the prep folders get faces, search vectors and place names.' },
		{ key: 'metadata', label: 'Metadata', help: "Re-reads each file's metadata with exiftool: date, camera, lens, GPS, orientation, size, rating, label, title, caption, tags. A value changed only in fernKam is kept; changed in both, the file's value wins. Files modified since the last read get a new fingerprint." },
		{ key: 'hashes', label: 'Fingerprints', help: "Recomputes the SHA-256 of files that are new or changed since fernKam last read them, used to find duplicates and to recognise files moved or renamed outside fernKam. A quick look at each file's modified time says which; the others keep their fingerprint and are not read." },
		{ key: 'thumbnails', label: 'Thumbnails', help: 'Remakes the cached thumbnails (4 sizes) of every photo, reading each original once. Not videos.' },
		{ key: 'vectors', label: 'Search vectors', help: '' },
		{ key: 'faces', label: 'Faces', help: 'Finds faces in photos not scanned yet, matches them to people and confirms the sure ones. Tick the box below to scan every photo again: faces already found keep their names, and a face you deleted can come back. Skips RAW files and the prep folders (AA_RAW, AB_TO_SORT, AC_SORTED unless changed in .env).' },
		{ key: 'crops', label: 'Face crops', help: "Re-cuts each face's small picture from the original file." },
		{ key: 'matching', label: 'Face matching', whole: true, help: "Recomputes each person's face model from their confirmed faces, then confirms, suggests or ignores unconfirmed faces by similarity. Always the whole library." },
		{ key: 'tags', label: 'Tag models', whole: true, help: 'Relearns every tag with enough approved photos from your Tag Review decisions and refreshes its suggestions. Also updates species status from GBIF (internet) and Camera tags. Always the whole library.' },
		{ key: 'places', label: 'Place names', help: "Looks up country, state, county and city again from each photo's GPS. Offline." },
		{ key: 'durations', label: 'Video lengths', help: "Reads each video's length again with ffprobe." },
		{ key: 'stacks', label: 'Stacks', help: 'Regroups each RAW in a RAW/ subfolder with the JPG, TIFF and edited versions in the folder above whose names start the same.' },
	];
	let rebuildFolder = $state('');
	let rebuildPick = $state<string[]>([]);
	let redoFaces = $state(false);
	let rebuilding = $state(false);
	let rebuildResult = $state<string | null>(null);
	const vectorsHelp = $derived(
		`Recomputes the vectors of ${index ? index.models.map(m => m.label).join(', ') : 'every model in use'}. ` +
		'Used by picture search, similar photos, tag suggestions and Cull.');

	async function runRebuild() {
		const folder = rebuildFolder.trim();
		const names = REBUILD.filter(s => rebuildPick.includes(s.key)).map(s => s.label).join(', ');
		if (!folder && !(await ask(`Rebuild ${names} for all ${index?.total.toLocaleString() ?? ''} photos? This can take hours.`))) return;
		rebuilding = true;
		rebuildResult = null;
		try {
			const r = await api.sync.rebuild(rebuildPick, folder, redoFaces);
			rebuildResult = 'Rebuilding… progress is in the status bar.';
			await pollBgTask(r.task_id, (msg) => { rebuildResult = msg; });
		} catch (e) {
			rebuildResult = `Failed: ${e instanceof Error ? e.message : e}`;
		} finally {
			rebuilding = false;
			loadIndex();
		}
	}

	// ── Indexing threads: how many photos every job works on at once; saved, applies to jobs running now ──
	let threadMax = $state(0);
	let threadCount = $state<number | null>(null);
	let threadNote = $state('');

	async function saveThreads() {
		if (!threadCount) return;
		try {
			const r = await api.sync.setIndexingThreads(threadCount);
			threadCount = r.threads;
			threadNote = `Saved: ${r.threads} of ${r.max}. Anything running now has switched.`;
		} catch (e) {
			threadNote = `Failed: ${e instanceof Error ? e.message : e}`;
		}
	}

	onMount(() => {
		loadStatus();
		loadDbStats();
		loadIndex();
		api.sync.indexingThreads().then(t => { threadCount = t.threads; threadMax = t.max; }).catch(() => {});
	});

	// ── Danger zone: Reset Database (moved here from Home, away from Scan library) ──
	let showResetModal = $state(false);
	let resetConfirmText = $state('');
	let resetting = $state(false);
	let resetResult = $state<string | null>(null);

	function openResetModal() {
		resetConfirmText = '';
		resetResult = null;
		showResetModal = true;
	}

	async function resetDatabase() {
		if (resetConfirmText !== 'DELETE') return;
		resetting = true;
		resetResult = null;
		try {
			const res = await fetch('/api/sync/reset-db', { method: 'POST' });
			const data = await res.json();
			if (data.ok) {
				resetResult = `Done — cleared: ${data.tables_cleared.join(', ')}`;
			} else {
				resetResult = `Error: ${JSON.stringify(data)}`;
			}
		} catch (e) {
			resetResult = `Failed: ${e}`;
		} finally {
			resetting = false;
		}
	}
</script>

<div class="p-8 max-w-6xl mx-auto">
	<div class="mb-8">
		<h1 class="text-3xl font-bold text-zinc-100 mb-2 flex items-center gap-3">
			<Wrench size={32} class="text-blue-400" />
			Maintenance
		</h1>
		<p class="text-zinc-400">Scan the library, sync data, and keep the database healthy</p>
	</div>

	<!-- Indexing threads -->
	<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 mb-6">
		<div class="flex flex-wrap items-center gap-x-4 gap-y-2">
			<div class="p-2 bg-sky-500/10 rounded-lg">
				<Gauge size={20} class="text-sky-400" />
			</div>
			<h2 class="text-lg font-semibold text-zinc-100">Indexing threads</h2>
			<input type="number" min="1" max={threadMax || undefined} bind:value={threadCount}
				onchange={saveThreads} onkeydown={(e) => e.key === 'Enter' && saveThreads()}
				disabled={!threadMax} aria-label="Indexing threads"
				class="w-20 px-3 py-1.5 text-sm bg-zinc-950 border border-zinc-800 rounded-lg text-zinc-200 focus:outline-none focus:border-sky-500 disabled:opacity-50" />
			<span class="text-sm text-zinc-500">of {threadMax || '…'}</span>
		</div>
		<p class="text-sm text-zinc-400 mt-3">
			How many photos scanning, thumbnails, fingerprints, faces and search vectors work on at once. Saved, and
			applied at once to a run in progress: use all of them overnight, a few while you play a game. They also
			run below normal priority, so a game or fernKam's own window wins any core they both want.
		</p>
		{#if threadNote}
			<div class="mt-2 text-xs {threadNote.startsWith('Failed') ? 'text-red-400' : 'text-emerald-400'}">{threadNote}</div>
		{/if}
	</div>

	<!-- Scan library -->
	<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 mb-6">
		<div class="flex items-center gap-3 mb-4">
			<div class="p-2 bg-amber-500/10 rounded-lg">
				<FolderSearch size={20} class="text-amber-400" />
			</div>
			<h2 class="text-lg font-semibold text-zinc-100">Scan library</h2>
		</div>
		<p class="text-sm text-zinc-400 mb-4">
			Walks the full library folder and reconciles it with the database: imports new files, refreshes
			changed ones, and removes entries for files that no longer exist on disk.
		</p>
		<button
			onclick={runRescanLibrary}
			disabled={rescanning}
			class="w-full px-4 py-2 rounded-lg bg-amber-500 text-zinc-900 font-medium hover:bg-amber-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
		>
			{#if rescanning}
				<Loader2 size={16} class="animate-spin" /> Scanning…
			{:else}
				<FolderSearch size={16} /> Scan library
			{/if}
		</button>
		{#if rescanResult}
			<div class="mt-3 text-xs {rescanResult.startsWith('Failed') ? 'text-red-400' : 'text-emerald-400'}">
				{rescanResult}
			</div>
		{/if}
	</div>

	<!-- Search index -->
	<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 mb-6">
		<div class="flex items-center gap-3 mb-4">
			<div class="p-2 bg-violet-500/10 rounded-lg">
				<Sparkles size={20} class="text-violet-400" />
			</div>
			<h2 class="text-lg font-semibold text-zinc-100">Search index</h2>
		</div>
		<p class="text-sm text-zinc-400 mb-4">
			What picture search, Tag Review and Cull compare pictures by, one set per model. Every scan indexes new
			and changed photos by itself; use this to fill gaps, or to redo a folder. To add a model, use
			Tag Review › Models.
		</p>
		{#if index}
			<div class="grid grid-cols-[auto_auto_auto] gap-x-6 gap-y-1 text-sm mb-4 w-fit">
				{#each index.models as m (m.key)}
					<span class="text-zinc-300">{m.label}{#if m.label === index.search_model} <span class="text-[11px] text-violet-400">picture search</span>{/if}</span>
					<span class="text-zinc-400 tabular-nums text-right">{m.indexed.toLocaleString()} indexed</span>
					<span class="tabular-nums text-right {m.missing ? 'text-amber-400' : 'text-zinc-600'}">{m.missing.toLocaleString()} missing</span>
				{/each}
			</div>
		{/if}
		<div class="flex flex-wrap gap-2">
			<button onclick={() => runIndex({})} disabled={indexing}
				class="px-4 py-2 rounded-lg bg-violet-500 text-white font-medium hover:bg-violet-400 transition-colors disabled:opacity-50 flex items-center gap-2">
				{#if indexing}<Loader2 size={16} class="animate-spin" />{:else}<Sparkles size={16} />{/if}
				Index missing photos
			</button>
			<input bind:value={indexFolder} placeholder="Folder, e.g. Portfolio/Birds"
				class="flex-1 min-w-48 px-3 py-2 text-sm bg-zinc-950 border border-zinc-800 rounded-lg text-zinc-200 placeholder-zinc-600 focus:outline-none focus:border-violet-500" />
			<button onclick={() => runIndex({ album_path: indexFolder.trim(), redo: true })} disabled={indexing || !indexFolder.trim()}
				title="Indexes every photo in this folder and the folders in it again, with every model"
				class="px-4 py-2 rounded-lg bg-zinc-800 text-zinc-200 hover:bg-zinc-700 transition-colors disabled:opacity-50">
				Re-index folder
			</button>
			<button onclick={() => runIndex({ redo: true })} disabled={indexing}
				class="px-4 py-2 rounded-lg bg-zinc-800 text-zinc-400 hover:bg-zinc-700 transition-colors disabled:opacity-50">
				Re-index everything
			</button>
		</div>
		{#if indexResult}
			<div class="mt-3 text-xs {indexResult.startsWith('Failed') ? 'text-red-400' : 'text-emerald-400'}">{indexResult}</div>
		{/if}
	</div>

	<!-- Rebuild -->
	<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 mb-6">
		<div class="flex items-center gap-3 mb-4">
			<div class="p-2 bg-emerald-500/10 rounded-lg">
				<RefreshCw size={20} class="text-emerald-400" />
			</div>
			<h2 class="text-lg font-semibold text-zinc-100">Rebuild</h2>
		</div>
		<p class="text-sm text-zinc-400 mb-4">
			Redoes what is ticked, top to bottom, for a folder and the folders in it, or the whole library. One
			task; cancel it from the status bar. Hover an item for what it does.
		</p>
		<input bind:value={rebuildFolder} placeholder="Folder, e.g. Portfolio/Birds (blank: whole library)"
			class="w-full mb-4 px-3 py-2 text-sm bg-zinc-950 border border-zinc-800 rounded-lg text-zinc-200 placeholder-zinc-600 focus:outline-none focus:border-emerald-500" />
		<div class="grid grid-cols-2 md:grid-cols-3 gap-x-6 gap-y-2 mb-4">
			{#each REBUILD as s (s.key)}
				<label title={s.key === 'vectors' ? vectorsHelp : s.help} class="flex items-center gap-2 text-sm text-zinc-300 cursor-pointer w-fit">
					<input type="checkbox" value={s.key} bind:group={rebuildPick} class="accent-emerald-500" />
					{s.label}
					{#if s.whole}<span class="text-[11px] text-zinc-500">whole library</span>{/if}
				</label>
			{/each}
		</div>
		{#if rebuildPick.includes('faces')}
			<label class="flex items-center gap-2 text-sm text-zinc-400 cursor-pointer w-fit mb-4">
				<input type="checkbox" bind:checked={redoFaces} class="accent-emerald-500" />
				Faces: scan photos again that were already scanned
			</label>
		{/if}
		<div class="flex gap-2">
			<button onclick={runRebuild} disabled={rebuilding || !rebuildPick.length}
				class="px-4 py-2 rounded-lg bg-emerald-500 text-zinc-900 font-medium hover:bg-emerald-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2">
				{#if rebuilding}<Loader2 size={16} class="animate-spin" />{:else}<RefreshCw size={16} />{/if}
				Rebuild
			</button>
			<button onclick={() => (rebuildPick = rebuildPick.length === REBUILD.length ? [] : REBUILD.map(s => s.key))}
				class="px-4 py-2 rounded-lg bg-zinc-800 text-zinc-300 hover:bg-zinc-700 transition-colors">
				{rebuildPick.length === REBUILD.length ? 'None' : 'All'}
			</button>
		</div>
		{#if rebuildResult}
			<div class="mt-3 text-xs {rebuildResult.startsWith('Failed') || rebuildResult.startsWith('Rebuild stopped') ? 'text-red-400' : 'text-emerald-400'}">{rebuildResult}</div>
		{/if}
	</div>

	<!-- Database Health -->
	<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 mb-6">
		<div class="flex items-center gap-3 mb-4">
			<div class="p-2 bg-indigo-500/10 rounded-lg">
				<Gauge size={20} class="text-indigo-400" />
			</div>
			<h2 class="text-lg font-semibold text-zinc-100">Database</h2>
		</div>

		{#if loadingDbStats && !dbStats}
			<div class="flex items-center gap-2 text-zinc-500 text-sm mb-4">
				<Loader2 size={16} class="animate-spin" /> Loading stats…
			</div>
		{:else if dbStats}
			<div class="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
				<div class="bg-zinc-800/50 rounded-lg p-4">
					<div class="text-sm text-zinc-400 mb-1">Database size</div>
					<div class="text-2xl font-bold text-zinc-100">{formatBytes(dbStats.db_size_bytes)}</div>
				</div>
				<div class="bg-zinc-800/50 rounded-lg p-4">
					<div class="text-sm text-zinc-400 mb-1">Dead rows</div>
					<div class="text-2xl font-bold {dbStats.dead_row_pct > 10 ? 'text-amber-400' : 'text-zinc-100'}">{dbStats.dead_row_pct}%</div>
				</div>
			</div>
			<div class="overflow-x-auto mb-4">
				<table class="w-full text-xs">
					<thead>
						<tr class="text-zinc-500 text-left">
							<th class="pb-2 pr-4">Table</th>
							<th class="pb-2 pr-4">Live rows</th>
							<th class="pb-2 pr-4">Dead rows</th>
							<th class="pb-2 pr-4">Size</th>
							<th class="pb-2">Last vacuum</th>
						</tr>
					</thead>
					<tbody>
						{#each dbStats.tables as t}
							<tr class="border-t border-zinc-800 text-zinc-300">
								<td class="py-1.5 pr-4 font-mono">{t.table_name}</td>
								<td class="py-1.5 pr-4">{t.live_rows.toLocaleString()}</td>
								<td class="py-1.5 pr-4 {t.dead_pct > 10 ? 'text-amber-400' : ''}">{t.dead_rows.toLocaleString()} ({t.dead_pct}%)</td>
								<td class="py-1.5 pr-4">{formatBytes(t.total_size)}</td>
								<td class="py-1.5 text-zinc-500">{t.last_vacuum ? new Date(t.last_vacuum).toLocaleString() : 'never'}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}

		<div class="grid grid-cols-1 md:grid-cols-3 gap-3">
			<div>
				<button
					onclick={runVacuumAnalyze}
					disabled={vacuuming}
					title="VACUUM (ANALYZE) — reclaims space from deleted/updated rows and refreshes the query planner's statistics. Safe to run anytime, doesn't lock tables for reads."
					class="w-full px-3 py-2 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2 text-sm"
				>
					{#if vacuuming}<Loader2 size={14} class="animate-spin" /> Running…{:else}Optimize (VACUUM){/if}
				</button>
				{#if vacuumResult}<div class="mt-2 text-xs {vacuumResult.startsWith('Failed') ? 'text-red-400' : 'text-indigo-400'}">{vacuumResult}</div>{/if}
			</div>
			<div>
				<button
					onclick={runReindex}
					disabled={reindexing}
					title="Rebuilds every index (71 today), smallest first, without locking the tables: fernKam stays usable. About 5 minutes; most of it is the face and image search indexes. Progress shows in the status bar."
					class="w-full px-3 py-2 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2 text-sm"
				>
					{#if reindexing}<Loader2 size={14} class="animate-spin" /> Running…{:else}Reindex{/if}
				</button>
				{#if reindexResult}<div class="mt-2 text-xs {reindexResult.startsWith('Failed') ? 'text-red-400' : 'text-indigo-400'}">{reindexResult}</div>{/if}
			</div>
			<div>
				<button
					onclick={runRebuildIndexes}
					disabled={rebuildingIndexes}
					title="Re-runs the same idempotent index setup that happens at every app startup — creates any missing indexes."
					class="w-full px-3 py-2 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2 text-sm"
				>
					{#if rebuildingIndexes}<Loader2 size={14} class="animate-spin" /> Running…{:else}Rebuild Missing Indexes{/if}
				</button>
				{#if rebuildIndexesResult}<div class="mt-2 text-xs {rebuildIndexesResult.startsWith('Failed') ? 'text-red-400' : 'text-indigo-400'}">{rebuildIndexesResult}</div>{/if}
			</div>
		</div>
	</div>

	<!-- Status Card -->
	<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6 mb-6">
		<h2 class="text-lg font-semibold text-zinc-100 mb-4 flex items-center gap-2">
			{#if loadingStatus}
				<Loader2 size={20} class="animate-spin text-zinc-400" />
			{:else}
				<CheckCircle size={20} class="text-emerald-400" />
			{/if}
			DB → File Write-Back Status
		</h2>
		<p class="text-xs text-zinc-500 mb-4">
			These numbers only track the DB → Files direction (writing tags/ratings/faces out to XMP). Files → DB
			just re-reads whatever's currently on disk each time it runs, so there's nothing to track as "pending" for it.
		</p>
		{#if status}
			<div class="grid grid-cols-1 md:grid-cols-3 gap-4">
				<div class="bg-zinc-800/50 rounded-lg p-4">
					<div class="text-sm text-zinc-400 mb-1">Pending (changed since last write)</div>
					<div class="text-2xl font-bold text-zinc-100">{status.dirty_count}</div>
				</div>
				<div class="bg-zinc-800/50 rounded-lg p-4">
					<div class="text-sm text-zinc-400 mb-1">Never Written to Files</div>
					<div class="text-2xl font-bold text-zinc-100">{status.never_synced_count}</div>
				</div>
				<div class="bg-zinc-800/50 rounded-lg p-4">
					<div class="text-sm text-zinc-400 mb-1">Last Write-Back</div>
					<div class="text-sm font-medium text-zinc-100">
						{status.last_sync ? new Date(status.last_sync).toLocaleString() : 'Never'}
					</div>
				</div>
			</div>
		{/if}
	</div>

	<div class="grid grid-cols-1 md:grid-cols-2 gap-6">
		<!-- DB to File -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-blue-500/10 rounded-lg">
					<Database size={20} class="text-blue-400" />
				</div>
				<ArrowRight size={20} class="text-zinc-600" />
				<div class="p-2 bg-orange-500/10 rounded-lg">
					<HardDrive size={20} class="text-orange-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">DB → Files</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-3">
				Write changes made in fernKam (tags, ratings, labels, captions, named faces) into the image files as XMP.
				Files another program changed since fernKam last read them are merged first. Files that can't be
				written stay pending and are retried next time.
			</p>
			<label class="flex items-center gap-2 text-xs text-zinc-400 mb-3 cursor-pointer">
				<input type="checkbox" bind:checked={rewriteAll} class="accent-blue-500" />
				Rewrite every photo, not just pending ones
			</label>
			<button
				onclick={syncDbToFile}
				disabled={dbToFileSyncing}
				class="w-full px-4 py-2 rounded-lg bg-blue-500 text-zinc-900 font-medium hover:bg-blue-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if dbToFileSyncing}
					<Loader2 size={16} class="animate-spin" />
					Syncing...
				{:else}
					<RefreshCw size={16} />
					{rewriteAll ? 'Rewrite all files' : status ? `Write ${status.dirty_count.toLocaleString()} pending` : 'Write pending changes'}
				{/if}
			</button>
			{#if dbToFileResult}
				<div class="mt-3 text-xs {dbToFileResult.startsWith('Failed') ? 'text-red-400' : dbToFileResult.includes('could not be written') ? 'text-amber-400' : 'text-emerald-400'}">
					{dbToFileResult}
				</div>
			{/if}
		</div>

		<!-- File to DB -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-orange-500/10 rounded-lg">
					<HardDrive size={20} class="text-orange-400" />
				</div>
				<ArrowRight size={20} class="text-zinc-600" />
				<div class="p-2 bg-blue-500/10 rounded-lg">
					<Database size={20} class="text-blue-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">Files → DB</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-4">Re-reads full metadata (EXIF, GPS, tags, rating, faces) from every image file and updates the database. Runs in the background over every photo — no need to click repeatedly.</p>
			<button
				onclick={syncFileToDb}
				disabled={fileToDbSyncing}
				class="w-full px-4 py-2 rounded-lg bg-orange-500 text-zinc-900 font-medium hover:bg-orange-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if fileToDbSyncing}
					<Loader2 size={16} class="animate-spin" />
					Syncing...
				{:else}
					<RefreshCw size={16} />
					Sync to DB
				{/if}
			</button>
			{#if fileToDbResult}
				<div class="mt-3 text-xs {fileToDbResult.startsWith('Failed') ? 'text-red-400' : 'text-emerald-400'}">
					{fileToDbResult}
				</div>
			{/if}
		</div>

		<!-- Backfill Thumbnails -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-emerald-500/10 rounded-lg">
					<Database size={20} class="text-emerald-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">Backfill Thumbnails</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-4">
				Generates sm/md/lg/xl WebP thumbnails stored in the database for any photos that are missing them.
				Only processes photos without existing thumbnails — safe to re-run. Runs in the background over the whole backlog.
			</p>
			<button
				onclick={runBackfillThumbs}
				disabled={backfillThumbs}
				title="Generates missing DB thumbnails (sm/md/lg/xl WebP) for photos imported before thumbnailing was added, or after failures. Skips photos that already have thumbnails."
				class="w-full px-4 py-2 rounded-lg bg-emerald-500 text-zinc-900 font-medium hover:bg-emerald-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if backfillThumbs}
					<Loader2 size={16} class="animate-spin" />
					Backfilling...
				{:else}
					<RefreshCw size={16} />
					Backfill Thumbnails
				{/if}
			</button>
			{#if backfillThumbsResult}
				<div class="mt-3 text-xs {backfillThumbsResult.startsWith('Backfill failed') ? 'text-red-400' : 'text-emerald-400'}">
					{backfillThumbsResult}
				</div>
			{/if}
		</div>

		<!-- Backfill Face Crops -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-purple-500/10 rounded-lg">
					<Database size={20} class="text-purple-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">Backfill Face Crops</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-4">
				Re-reads source images to generate 200×200 WebP face crop thumbnails for detected faces that are missing them.
				Requires source images on disk. Only processes faces without crops — safe to re-run. Runs in the background over the whole backlog.
			</p>
			<button
				onclick={runBackfillCrops}
				disabled={backfillCrops}
				title="Generates missing 200×200 WebP face crop thumbnails for faces detected before crop storage was added, or after failures. Reads source images from disk — file must still exist. Skips faces that already have crops."
				class="w-full px-4 py-2 rounded-lg bg-purple-500 text-zinc-900 font-medium hover:bg-purple-400 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if backfillCrops}
					<Loader2 size={16} class="animate-spin" />
					Backfilling...
				{:else}
					<RefreshCw size={16} />
					Backfill Crops
				{/if}
			</button>
			{#if backfillCropsResult}
				<div class="mt-3 text-xs {backfillCropsResult.startsWith('Backfill failed') ? 'text-red-400' : 'text-emerald-400'}">
					{backfillCropsResult}
				</div>
			{/if}
		</div>

		<!-- Backfill Video Duration -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-sky-500/10 rounded-lg">
					<Database size={20} class="text-sky-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">Backfill Video Duration</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-4">
				Probes all videos missing a <code class="text-sky-300">duration_secs</code> value using ffprobe. Runs as a background task — check Tasks for progress.
			</p>
			<button
				onclick={runBackfillDuration}
				disabled={backfillDuration}
				class="w-full px-4 py-2 rounded-lg bg-sky-600 text-white font-medium hover:bg-sky-500 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if backfillDuration}
					<Loader2 size={16} class="animate-spin" /> Starting…
				{:else}
					<RefreshCw size={16} /> Probe Video Durations
				{/if}
			</button>
			{#if backfillDurationResult}
				<div class="mt-3 text-xs {backfillDurationResult.startsWith('Failed') ? 'text-red-400' : 'text-sky-400'}">
					{backfillDurationResult}
				</div>
			{/if}
		</div>

		<!-- Archive Low-Quality Faces -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-rose-500/10 rounded-lg">
					<Database size={20} class="text-rose-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">Archive Low-Quality Faces</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-4">
				Marks unconfirmed faces with low detection score (&lt;0.5) or tiny bounding box (&lt;30 px) as ignored.
				Reduces review queue noise. Configurable via <code class="text-rose-300">MIN_DET_SCORE</code> / <code class="text-rose-300">MIN_FACE_PX</code> in backend/.env.
			</p>
			<button
				onclick={async () => {
					archivingLowQuality = true; archiveLowQualityResult = null;
					try {
						const { api } = await import('$lib/api');
						const r = await api.faces.archiveLowQuality();
						archiveLowQualityResult = `Archived ${r.archived.toLocaleString()} faces (det<${r.min_det_score}, px<${r.min_face_px})`;
					} catch(e: any) { archiveLowQualityResult = 'Failed: ' + (e.message ?? e); }
					finally { archivingLowQuality = false; }
				}}
				disabled={archivingLowQuality}
				class="w-full px-4 py-2 rounded-lg bg-rose-700 text-white font-medium hover:bg-rose-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if archivingLowQuality}
					<Loader2 size={16} class="animate-spin" /> Working…
				{:else}
					<RefreshCw size={16} /> Archive Low-Quality Faces
				{/if}
			</button>
			{#if archiveLowQualityResult}
				<div class="mt-3 text-xs {archiveLowQualityResult.startsWith('Failed') ? 'text-red-400' : 'text-emerald-400'}">
					{archiveLowQualityResult}
				</div>
			{/if}
		</div>

		<!-- Incremental Face Sweep -->
		<div class="bg-zinc-900 border border-zinc-800 rounded-xl p-6">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-violet-500/10 rounded-lg">
					<Database size={20} class="text-violet-400" />
				</div>
				<h2 class="text-lg font-semibold text-zinc-100">Incremental Face Sweep</h2>
			</div>
			<p class="text-sm text-zinc-400 mb-4">
				Runs the auto-confirm sweep only over faces added since the last completed sweep — much faster than a full pass after routine imports.
			</p>
			<button
				onclick={async () => {
					incrementalSweeping = true; incrementalSweepResult = null;
					try {
						const { api } = await import('$lib/api');
						const r = await api.faces.autoConfirmIncremental();
						incrementalSweepResult = r.since ? `Started since ${new Date(r.since).toLocaleString()}` : 'Started (full sweep — no prior run)';
					} catch(e: any) { incrementalSweepResult = 'Failed: ' + (e.message ?? e); }
					finally { incrementalSweeping = false; }
				}}
				disabled={incrementalSweeping}
				class="w-full px-4 py-2 rounded-lg bg-violet-700 text-white font-medium hover:bg-violet-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center gap-2"
			>
				{#if incrementalSweeping}
					<Loader2 size={16} class="animate-spin" /> Starting…
				{:else}
					<RefreshCw size={16} /> Incremental Sweep
				{/if}
			</button>
			{#if incrementalSweepResult}
				<div class="mt-3 text-xs {incrementalSweepResult.startsWith('Failed') ? 'text-red-400' : 'text-violet-400'}">
					{incrementalSweepResult}
				</div>
			{/if}
		</div>
	</div>

	<!-- Danger zone -->
	<div class="mt-10 rounded-xl border border-red-900/50 p-6">
		<h2 class="text-lg font-semibold text-red-400 mb-1">Danger zone</h2>
		<p class="text-sm text-zinc-400 mb-4">Things that cannot be undone. Your files on disk are never touched by these.</p>
		<div class="flex items-center justify-between gap-4 rounded-lg bg-zinc-900 border border-zinc-800 px-4 py-3">
			<div>
				<div class="text-sm font-medium text-zinc-100">Reset database</div>
				<div class="text-xs text-zinc-400">Delete every record from every table: photos, faces, tags, cameras and logs.</div>
			</div>
			<button onclick={openResetModal}
				class="shrink-0 px-3 py-1.5 rounded-lg border border-red-800 text-red-400 text-sm hover:bg-red-950/40 transition-colors flex items-center gap-1.5">
				<Trash2 size={14} /> Reset database…
			</button>
		</div>
	</div>
</div>

{#if showResetModal}
	<div class="fixed inset-0 bg-black/80 flex items-center justify-center z-50 p-4">
		<div class="bg-zinc-900 border border-red-900/60 rounded-xl p-6 w-full max-w-md">
			<div class="flex items-center gap-3 mb-4">
				<div class="p-2 bg-red-500/10 rounded-lg">
					<Trash2 size={20} class="text-red-400" />
				</div>
				<h2 class="text-xl font-semibold text-red-400">Reset database</h2>
			</div>

			<p class="text-sm text-zinc-400 mb-2">
				This will permanently delete <strong class="text-zinc-100">all photos, faces, tags, cameras, and logs</strong> from the database. The files on disk are untouched.
			</p>
			<p class="text-sm text-zinc-400 mb-4">Type <span class="font-mono font-bold text-red-400">DELETE</span> to confirm.</p>

			<input
				type="text"
				bind:value={resetConfirmText}
				placeholder="DELETE"
				class="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-4 py-2 text-zinc-100 font-mono focus:outline-none focus:border-red-500 mb-4"
			/>

			{#if resetResult}
				<div class="mb-4 p-3 rounded-lg {resetResult.startsWith('Done') ? 'bg-emerald-500/10 text-emerald-400' : 'bg-red-500/10 text-red-400'} text-sm">
					{resetResult}
				</div>
			{/if}

			<div class="flex gap-3 justify-end">
				<button
					onclick={() => { showResetModal = false; }}
					disabled={resetting}
					class="px-4 py-2 rounded-lg text-zinc-400 hover:text-zinc-100 hover:bg-zinc-800 transition-colors disabled:opacity-50"
				>
					Cancel
				</button>
				<button
					onclick={resetDatabase}
					disabled={resetting || resetConfirmText !== 'DELETE'}
					class="px-4 py-2 rounded-lg bg-red-600 text-white font-medium hover:bg-red-500 transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
				>
					{resetting ? 'Resetting…' : 'Reset database'}
				</button>
			</div>
		</div>
	</div>
{/if}
