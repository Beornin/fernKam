<script lang="ts">
	// "Osprey (Pandion haliaetus)" with the Latin name in italics. One span, so a flex row's gap
	// does not open up inside the brackets.
	import { splitLatin } from '$lib/latin';
	let { name }: { name: string | null | undefined } = $props();
	const s = $derived(splitLatin(name));
</script>

<span>{#if s.latin}{s.common} (<i>{s.latin}</i>){:else}{name}{/if}</span>
