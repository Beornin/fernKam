/** "Osprey (Pandion haliaetus)" -> the common name and the Latin name. The Latin name is a capital
 * genus and a lowercase species (or subspecies) in the last brackets; "(aka Other)" is not one. */
export function splitLatin(name: string | null | undefined): { common: string; latin: string | null } {
	const m = (name ?? '').match(/^([\s\S]*?)\s*\(([A-Z][a-z]+(?: [a-z][a-z-]+){1,2})\)\s*$/);
	return m ? { common: m[1], latin: m[2] } : { common: name ?? '', latin: null };
}
