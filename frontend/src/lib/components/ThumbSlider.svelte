<script lang="ts">
	// The thumbnail size, shared by every page that shows a grid (they read thumbSizeStore).
	import { ZoomIn } from '@lucide/svelte';
	import { thumbSizeStore } from '$lib/stores';
</script>

<div class="flex items-center gap-1.5 shrink-0" title="Thumbnail size">
	<ZoomIn size={13} class="text-zinc-400" />
	<input type="range" min="80" max="400" step="20" value={$thumbSizeStore}
		oninput={(e) => thumbSizeStore.set(Number(e.currentTarget.value))}
		aria-label="Thumbnail size" class="w-20 accent-amber-500 cursor-pointer h-1" />
	<span class="text-xs text-zinc-400 w-9 text-right">{$thumbSizeStore}px</span>
</div>
