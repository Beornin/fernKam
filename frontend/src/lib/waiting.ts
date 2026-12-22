import { writable } from 'svelte/store';
import { api, type Waiting } from '$lib/api';

/** The counts behind the rail's badges and Home (null until the first answer). */
export const waitingStore = writable<Waiting | null>(null);

let last = 0;
let busy = false;

/** Ask again, but not more than once every 10 s unless forced: the query takes about a second. */
export async function refreshWaiting(force = false): Promise<void> {
	if (busy || (!force && Date.now() - last < 10_000)) return;
	busy = true;
	try { waitingStore.set(await api.summary()); last = Date.now(); }
	catch { /* the backend is busy or an older one: badges stay as they were */ }
	finally { busy = false; }
}
