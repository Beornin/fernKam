// One colour scheme for how sure the app is who a face is, wherever that is shown: green is sure,
// amber more likely than not (suggested), grey less than that.
export function scoreBadgeClass(score: number): string {
	if (score >= 0.9) return 'bg-emerald-500/90 text-emerald-950';
	if (score >= 0.5) return 'bg-amber-400/90 text-amber-950';
	return 'bg-zinc-600/90 text-zinc-100';
}

