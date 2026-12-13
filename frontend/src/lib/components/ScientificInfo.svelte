<script lang="ts">
	// The species facts a photo carries beyond its tags: GBIF link and status of each species
	// tag, and the Darwin Core fields and research words written into the file
	// (Workflows > Portfolio keywords and tags). Shown under the Tags section.
	import type { PhotoDetail } from '$lib/api';

	let { detail, class: cls = 'px-3 py-2 border-b border-zinc-800', headerClass = 'text-[10px] text-zinc-500 uppercase tracking-wider mb-1.5' }:
		{ detail: PhotoDetail; class?: string; headerClass?: string } = $props();

	const gbif = $derived(detail.gbif ?? []);
	const dwc = $derived(Object.entries(detail.research?.dwc ?? {}));
	const words = $derived(detail.research?.keywords ?? []);
</script>

{#if gbif.length || dwc.length || words.length}
	<div class={cls}>
		<p class={headerClass}>Scientific and GBIF</p>
		{#each gbif as g (g.tag)}
			<div class="text-xs mb-1.5">
				<p class="text-zinc-300">{g.tag}</p>
				<div class="flex flex-wrap gap-1 mt-0.5">
					{#if g.taxon_key}
						<a href="https://www.gbif.org/species/{g.taxon_key}" target="_blank" rel="noopener noreferrer"
							class="text-[10px] px-1.5 py-0.5 rounded bg-zinc-800 text-amber-400 hover:underline"
							title="Open this species on gbif.org">GBIF {g.taxon_key}</a>
					{/if}
					{#if g.iucn}<span class="text-[10px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300">{g.iucn}</span>{/if}
					{#if g.introduced}<span class="text-[10px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300">Introduced to the US</span>{/if}
				</div>
			</div>
		{/each}
		{#if dwc.length}
			<table class="w-full text-xs text-zinc-400 mb-1.5">
				<tbody>
					{#each dwc as [k, v] (k)}
						<tr><td class="text-zinc-600 py-0.5 pr-3 w-1/2">{k.replace(/^(Taxon|DC)/, '').replace(/([a-z])([A-Z])/g, '$1 $2')}</td><td class="text-zinc-300 break-words">{v}</td></tr>
					{/each}
				</tbody>
			</table>
		{/if}
		{#if words.length}
			<p class="text-[10px] text-zinc-600 mb-1" title="Written into the file's keywords along with its tags">Keywords in the file</p>
			<div class="flex flex-wrap gap-1">
				{#each words as k (k)}
					<span class="text-[10px] px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-300">{k}</span>
				{/each}
			</div>
		{/if}
	</div>
{/if}
