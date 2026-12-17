<script lang="ts">
	import { ask } from '$lib/dialog.svelte';
	import { Workflow, Play, CheckCircle, XCircle, Loader, ChevronDown, ChevronUp, Eye, Layers, HeartPulse } from '@lucide/svelte';
	import { onMount } from 'svelte';
	import { libraryVersionStore } from '$lib/stores';

	// ---------------------------------------------------------------------------
	// Types
	// ---------------------------------------------------------------------------
	type WorkflowStatus = 'idle' | 'running' | 'completed' | 'failed';

	interface WorkflowCard {
		id: string;
		label: string;
		description: string;
		color: string;
		fields: { key: string; label: string; placeholder: string }[];
		values: Record<string, string>;
		status: WorkflowStatus;
		taskId: string | null;
		lines: string[];
		expanded: boolean;
		lastDryRun?: boolean;
	}

	// ---------------------------------------------------------------------------
	// State
	// ---------------------------------------------------------------------------
	let workflows = $state<WorkflowCard[]>([
		{
			id: 'remove-nonkeep-raw',
			label: 'Remove Non-Keep RAW',
			description: 'Walks the RAW folder, finds RAW files that have no matching picture (JPG/TIF/etc.), and moves them to the system Trash.',
			color: 'amber',
			fields: [
				{ key: 'starting_folder', label: 'Starting Folder', placeholder: 'blank = <library>\\AA_RAW' },
			],
			values: {
				starting_folder: '',
			},
			status: 'idle',
			taskId: null,
			lines: [],
			expanded: false,
		},
		{
			id: 'sorting',
			label: 'Sort by Date',
			description: "Pulls everything in AA_RAW into SORT ME, then moves SORT ME into AC_SORTED by the date taken (Pixel file names, else the camera date via exiftool). A shoot folder moves whole, jpg/ and all, to AC_SORTED/YYYY/MM/<shoot>/, dated by the month most of it was taken in. Loose files go to AC_SORTED/YYYY/MM/ each by its own date. Anything with no camera date waits in SORT ME and is listed, so it can be dated by hand. Emptied shoot folders are removed. Blank fields use the library's folders.",
			color: 'violet',
			fields: [
				{ key: 'raw_dir',      label: 'Pull from',   placeholder: 'blank = <library>\\AA_RAW' },
				{ key: 'sort_me_dir',  label: 'Sort me',     placeholder: 'blank = <library>\\AB_TO_SORT\\SORT ME' },
				{ key: 'export_root',  label: 'Sorted into', placeholder: 'blank = <library>\\AC_SORTED' },
			],
			values: { raw_dir: '', sort_me_dir: '', export_root: '' },
			status: 'idle',
			taskId: null,
			lines: [],
			expanded: false,
		},
		{
			id: 'move-raws-to-folders',
			label: 'Move RAWs to Folders',
			description: 'Finds RAW files not yet inside a RAW/ subfolder and moves them there (e.g. Album/photo.NEF → Album/RAW/photo.NEF). Updates the catalog automatically.',
			color: 'emerald',
			fields: [
				{ key: 'starting_folder', label: 'Starting Folder (blank = full library)', placeholder: '' },
			],
			values: { starting_folder: '' },
			status: 'idle',
			taskId: null,
			lines: [],
			expanded: false,
		},
		{
			id: 'sync-stack-tags',
			label: 'Sync Stack Tags',
			description: "Detects RAW+JPG stacks across the library, then unions tags, rating, and color label across every stack's members and writes the merged metadata back to each file.",
			color: 'sky',
			fields: [
				{ key: 'album_path', label: 'Album Path (blank = full library)', placeholder: 'Portfolio/Birds' },
			],
			values: { album_path: '' },
			status: 'idle',
			taskId: null,
			lines: [],
			expanded: false,
		},
		{
			id: 'export-web',
			label: 'Export for Web (Flickr)',
			description: "Makes web-sized JPEG copies of one picture or a folder of pictures; originals are never touched. Each copy is at most 2048 px on its long side and carries what a researcher searches for: title and caption from fernKam (an edited copy like edited_DSC6748.jpg borrows its original's), common and Latin name, genus, family, order, group, conservation status and state, plus the camera, model and lens. Your rights notice, copyright and 'no AI data mining' come from Settings (EXPORT_*), with a Ref: line naming the original. Tags go out as plain names, never paths; people and EXPORT_EXCLUDE_TAGS stay off. GPS is kept unless you ask. Flickr reads the title, description and tags when you upload the copy.",
			color: 'rose',
			fields: [
				{ key: 'path',       label: 'Picture or folder', placeholder: 'D:\\Photos\\…\\edited_DSC6748.jpg' },
				{ key: 'out_dir',    label: 'Save copies to',    placeholder: 'blank = Pictures\\fernKam export (must be outside the library)' },
				{ key: 'max_edge',   label: 'Longest side (px)', placeholder: 'blank = 2048' },
				{ key: 'remove_gps', label: 'Remove GPS',        placeholder: 'blank = keep location; type yes to strip it' },
			],
			values: { path: '', out_dir: '', max_edge: '', remove_gps: '' },
			status: 'idle',
			taskId: null,
			lines: [],
			expanded: false,
		},
		{
			id: 'portfolio-keywords',
			label: 'Portfolio Keywords and Tags',
			description: "Keeps wildlife folders and their pictures in step, in one pass. 1) Species folders named 'Common (Latin)' are the record: every picture in one (and in its RAW/dng subfolders) gets that species tag, approved; a missing tag is found through GBIF (merged or older names) or made next to its neighbours. 2) Species tags are linked to GBIF with their IUCN status and whether they were introduced to the US, and every picture gets its camera tag, as Learn all does. 3) Research words (common and Latin name, genus to class, reptile / herps ..., threat level, state and county, camera and lens or 'film') and Darwin Core fields are refreshed, and once the run ends they are written into the files (a second task in Tasks), as plain keywords that never come back as tags. Latin names GBIF doesn't know, folders without a Latin name and pictures approved as another species are listed, not changed. Only what's missing changes, so run it after new shoots or folder moves.",
			color: 'rose',
			fields: [
				{ key: 'paths', label: 'Folders', placeholder: 'blank = your usual folders (PORTFOLIO_FOLDERS); or D:\\Photos\\Portfolio; another' },
			],
			values: { paths: '' },
			status: 'idle',
			taskId: null,
			lines: [],
			expanded: false,
		},
	]);

	// ---------------------------------------------------------------------------
	// Helpers
	// ---------------------------------------------------------------------------
	function colorClasses(color: string, part: 'border' | 'icon-bg' | 'icon' | 'btn' | 'badge') {
		const map: Record<string, Record<string, string>> = {
			violet: {
				border:  'border-violet-500/50',
				'icon-bg': 'bg-violet-500/10',
				icon:    'text-violet-400',
				btn:     'bg-violet-600 hover:bg-violet-500',
				badge:   'bg-violet-500/20 text-violet-300',
			},
			amber: {
				border:  'border-amber-500/50',
				'icon-bg': 'bg-amber-500/10',
				icon:    'text-amber-400',
				btn:     'bg-amber-600 hover:bg-amber-500',
				badge:   'bg-amber-500/20 text-amber-300',
			},
			emerald: {
				border:  'border-emerald-500/50',
				'icon-bg': 'bg-emerald-500/10',
				icon:    'text-emerald-400',
				btn:     'bg-emerald-600 hover:bg-emerald-500',
				badge:   'bg-emerald-500/20 text-emerald-300',
			},
			sky: {
				border:  'border-sky-500/50',
				'icon-bg': 'bg-sky-500/10',
				icon:    'text-sky-400',
				btn:     'bg-sky-600 hover:bg-sky-500',
				badge:   'bg-sky-500/20 text-sky-300',
			},
			rose: {
				border:  'border-rose-500/50',
				'icon-bg': 'bg-rose-500/10',
				icon:    'text-rose-400',
				btn:     'bg-rose-600 hover:bg-rose-500',
				badge:   'bg-rose-500/20 text-rose-300',
			},
		};
		return map[color]?.[part] ?? '';
	}

	let pollTimers: Record<string, ReturnType<typeof setInterval>> = {};


	// ── Pipeline stages (3.1) + RAW health (3.4) ────────────────────────────
	interface Stage {
		folder: string; kind: string; blurb: string;
		catalogued: number; videos: number; rated: number; bytes: number;
		on_disk: number | null;
	}
	let stages = $state<Stage[]>([]);
	let health = $state<{ raw_total: number; orphan_raw: number; unstacked_pairs: number; lone_pics: number } | null>(null);
	let loadingOverview = $state(true);

	const fmtGB = (b: number) => b >= 1e12 ? `${(b / 1e12).toFixed(1)} TB` : `${(b / 1e9).toFixed(0)} GB`;

	async function loadOverview() {
		try {
			const [p, h] = await Promise.all([
				fetch('/api/workflows/pipeline').then(r => r.json()),
				fetch('/api/workflows/raw-health').then(r => r.json()),
			]);
			stages = p.stages ?? [];
			health = h;
		} catch { /* overview is advisory; the workflows below still work */ }
		finally { loadingOverview = false; }
	}

	// On open, after every workflow finishes (below), and when a scan or another page changes
	// the library, so the counts never show what was there before a run.
	onMount(loadOverview);
	let seenVersion: number | null = null;
	$effect(() => {
		const v = $libraryVersionStore;
		if (v === null) return;
		if (seenVersion !== null && v !== seenVersion) loadOverview();
		seenVersion = v;
	});

	async function runWorkflow(wf: WorkflowCard, dryRun = true) {
		// These workflows trash and relocate originals, so Apply is a separate,
		// explicit action and Preview is what the plain button does.
		// Export only writes new copies outside the library, so it needs no warning.
		if (!dryRun && wf.id !== 'export-web' && !(await ask(`${wf.label}: this modifies files on disk. Run for real?`))) return;
		wf.status = 'running';
		wf.lines = [];
		wf.taskId = null;
		wf.expanded = true;
		wf.lastDryRun = dryRun;

		const endpoint = `/api/workflows/run/${wf.id}`;
		try {
			const res = await fetch(endpoint, {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ ...wf.values, dry_run: dryRun }),
			});
			const data = await res.json();
			if (!res.ok) throw new Error(data.detail ?? JSON.stringify(data));
			wf.taskId = data.task_id;
			// Start polling
			pollTimers[wf.id] = setInterval(() => pollTask(wf), 1500);
		} catch (e) {
			wf.status = 'failed';
			wf.lines = [`ERROR: ${e}`];
		}
	}

	async function pollTask(wf: WorkflowCard) {
		if (!wf.taskId) return;
		try {
			const res = await fetch(`/api/workflows/task/${wf.taskId}`);
			if (!res.ok) return;
			const data = await res.json();
			// While it runs, show the task's live message.
			wf.lines = data.lines?.length ? data.lines : data.message ? [data.message] : [];
			if (data.status === 'completed' || data.status === 'failed') {
				wf.status = data.status;
				clearInterval(pollTimers[wf.id]);
				delete pollTimers[wf.id];
				loadOverview();
			}
		} catch { /* ignore transient errors */ }
	}
</script>

<div class="p-8 max-w-4xl mx-auto">
	<div class="mb-8">
		<h1 class="text-3xl font-bold text-zinc-100 mb-2 flex items-center gap-3">
			<Workflow size={32} class="text-violet-400" />
			Workflows
		</h1>
		<p class="text-zinc-400">File-system automation workflows</p>
	</div>

	<!-- 3.1 pipeline stages: where everything currently sits -->
	<section class="mb-6">
		<h2 class="text-sm font-semibold text-zinc-300 flex items-center gap-2 mb-3">
			<Layers size={15} class="text-amber-400" /> Pipeline
		</h2>
		{#if loadingOverview}
			<p class="text-xs text-zinc-600">Loading…</p>
		{:else}
			<div class="grid gap-2" style="grid-template-columns: repeat(auto-fit, minmax(170px, 1fr))">
				{#each stages as st}
					<!-- Clicking a stage opens its album, which is where the cull
					     keys live — otherwise you read a count here and then go
					     hunt for the folder in the tree. -->
					<a
						href="/photos?tab=albums&album_path={encodeURIComponent(st.folder)}"
						title="Open {st.folder} to review and cull"
						class="block text-left bg-zinc-900 border rounded-lg p-3 hover:border-amber-600 transition-colors
						{st.catalogued > 0 && (st.kind === 'intake' || st.kind === 'staging')
							? 'border-amber-700/60' : 'border-zinc-800'}">
						<div class="text-[11px] uppercase tracking-wider text-zinc-500">{st.kind}</div>
						<div class="text-sm font-semibold text-zinc-200 truncate" title={st.folder}>{st.folder}</div>
						<div class="text-lg font-semibold text-zinc-100 mt-1">{st.catalogued.toLocaleString()}</div>
						<div class="text-[11px] text-zinc-500">
							{fmtGB(st.bytes)}{#if st.videos > 0} · {st.videos.toLocaleString()} video{/if}
						</div>
						{#if st.on_disk !== null && st.on_disk !== st.catalogued}
							<div class="text-[11px] text-amber-500 mt-1">{st.on_disk.toLocaleString()} on disk — catalogue drift</div>
						{/if}
					</a>
				{/each}
			</div>
		{/if}
	</section>

	<!-- 3.4 RAW/JPEG pairing health -->
	{#if health}
		<section class="mb-8">
			<h2 class="text-sm font-semibold text-zinc-300 flex items-center gap-2 mb-3">
				<HeartPulse size={15} class="text-amber-400" /> RAW health
			</h2>
			<div class="grid gap-2" style="grid-template-columns: repeat(auto-fit, minmax(170px, 1fr))">
				<div class="bg-zinc-900 border border-zinc-800 rounded-lg p-3">
					<div class="text-lg font-semibold text-zinc-100">{health.raw_total.toLocaleString()}</div>
					<div class="text-[11px] text-zinc-500">RAW files</div>
				</div>
				<div class="bg-zinc-900 border {health.orphan_raw > 0 ? 'border-amber-700/60' : 'border-zinc-800'} rounded-lg p-3">
					<div class="text-lg font-semibold text-zinc-100">{health.orphan_raw.toLocaleString()}</div>
					<div class="text-[11px] text-zinc-500">orphan RAW — derivative already culled</div>
				</div>
				<div class="bg-zinc-900 border {health.unstacked_pairs > 0 ? 'border-amber-700/60' : 'border-zinc-800'} rounded-lg p-3">
					<div class="text-lg font-semibold text-zinc-100">{health.unstacked_pairs.toLocaleString()}</div>
					<div class="text-[11px] text-zinc-500">unstacked RAW+JPEG pairs</div>
				</div>
				<div class="bg-zinc-900 border border-zinc-800 rounded-lg p-3">
					<div class="text-lg font-semibold text-zinc-100">{health.lone_pics.toLocaleString()}</div>
					<div class="text-[11px] text-zinc-500">pictures in RAW/ with no RAW</div>
				</div>
			</div>
		</section>
	{/if}

	<div class="space-y-6">
		{#each workflows as wf}
			<div class="bg-zinc-900 border border-zinc-800 rounded-xl overflow-hidden hover:{colorClasses(wf.color, 'border')} transition-all">
				<!-- Header -->
				<div class="p-6">
					<div class="flex items-start justify-between gap-4">
						<div class="flex items-start gap-4 flex-1 min-w-0">
							<div class="p-3 {colorClasses(wf.color, 'icon-bg')} rounded-lg shrink-0">
								<Workflow size={20} class={colorClasses(wf.color, 'icon')} />
							</div>
							<div class="min-w-0">
								<div class="flex items-center gap-2 mb-1">
									<h2 class="text-lg font-semibold text-zinc-100">{wf.label}</h2>
									{#if wf.status === 'running'}
										<span class="text-xs px-2 py-0.5 rounded-full bg-blue-500/20 text-blue-300 flex items-center gap-1">
											<Loader size={10} class="animate-spin" /> Running
										</span>
									{:else if wf.status === 'completed'}
										<span class="text-xs px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-300 flex items-center gap-1">
											<CheckCircle size={10} /> Done
										</span>
									{:else if wf.status === 'failed'}
										<span class="text-xs px-2 py-0.5 rounded-full bg-red-500/20 text-red-300 flex items-center gap-1">
											<XCircle size={10} /> Failed
										</span>
									{/if}
								</div>
								<p class="text-sm text-zinc-400">{wf.description}</p>
							</div>
						</div>

						<div class="flex items-center gap-2 shrink-0">
							<button
								onclick={() => runWorkflow(wf, true)}
								disabled={wf.status === 'running'}
								class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-sm font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed bg-zinc-800 hover:bg-zinc-700 text-zinc-200"
							>
								{#if wf.status === 'running'}
									<Loader size={14} class="animate-spin" />
									Running…
								{:else}
									<Eye size={14} />
									Preview
								{/if}
							</button>
							<button
								onclick={() => runWorkflow(wf, false)}
								disabled={wf.status === 'running'}
								title="Modifies files on disk"
								class="flex items-center gap-1.5 px-4 py-2 rounded-lg text-white text-sm font-medium transition-colors disabled:opacity-40 disabled:cursor-not-allowed {colorClasses(wf.color, 'btn')}"
							>
								<Play size={14} />
								Apply
							</button>
							{#if wf.lines.length > 0}
								<button
									onclick={() => wf.expanded = !wf.expanded}
									class="p-2 rounded-lg text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800 transition-colors"
									title={wf.expanded ? 'Collapse output' : 'Expand output'}
								>
									{#if wf.expanded}
										<ChevronUp size={16} />
									{:else}
										<ChevronDown size={16} />
									{/if}
								</button>
							{/if}
						</div>
					</div>

					<!-- Config fields -->
					<div class="mt-5 grid gap-3 {wf.fields.length > 1 ? 'grid-cols-1' : 'grid-cols-1'}">
						{#each wf.fields as field}
							<div>
								<label for="{wf.id}-{field.key}" class="block text-xs text-zinc-500 mb-1 font-medium">{field.label}</label>
								<input id="{wf.id}-{field.key}"
									type="text"
									bind:value={wf.values[field.key]}
									placeholder={field.placeholder}
									disabled={wf.status === 'running'}
									class="w-full bg-zinc-800 border border-zinc-700 rounded-lg px-3 py-2 text-sm text-zinc-100 font-mono focus:outline-none focus:border-violet-500 disabled:opacity-50"
								/>
							</div>
						{/each}
					</div>
				</div>

				<!-- Output log -->
				{#if wf.lines.length > 0 && wf.expanded}
					<div class="border-t border-zinc-800 bg-zinc-950 px-6 py-4">
						<div class="font-mono text-xs text-zinc-300 space-y-0.5 max-h-64 overflow-y-auto">
							{#each wf.lines as line}
								<div class="{line.startsWith('ERROR') || line.startsWith('Failed') ? 'text-red-400' : line.startsWith('Moving') || line.startsWith('Video') || line.startsWith('Total') || line.startsWith('Process') ? 'text-emerald-400' : ''}">{line}</div>
							{/each}
						</div>
					</div>
				{/if}
			</div>
		{/each}
	</div>
</div>
