/**
 * What Face Review and Wildlife Review share: a grid of things to say yes or no to, under headings, with selecting,
 * keys and undo. ReviewTool.svelte shows it; each page says what a view holds and what its buttons send.
 *
 * Every save teaches, so the answer is asked for again after each. Nothing you are looking at moves meanwhile: a tile
 * keeps its place while it is under the same heading, newcomers join the end of theirs, headings stay in their order.
 */
import { tick } from 'svelte';
import type { ReviewAnswer, ReviewTile } from '$lib/api';
import { notify } from '$lib/dialog.svelte';
import { refreshWaiting } from '$lib/waiting';

export interface Block<T extends ReviewTile> { name: string; who: number | null; from: number; tiles: T[] }

interface Page<T extends ReviewTile> {
	/** What a view holds: "p:<id>" (one person or species), "f:<folder>", or one of the page's own. */
	ask: (view: string, skipped: number) => Promise<ReviewAnswer<T>>;
	/** Load the lists beside the grid again. */
	lists: () => unknown;
	/** The view whose headings are judged whole: keys act on the one under the pointer. */
	whole?: string;
}

export class Review<T extends ReviewTile> {
	view = $state('');                         // '': nothing opened yet
	tiles = $state.raw<T[]>([]);
	totals = $state.raw<Record<string, number>>({});
	loading = $state(false);
	busy = $state(false);
	focus = $state(0);
	threshold = $state(0.8);
	scroller = $state<HTMLElement>();
	picked = $state.raw(new Set<string>());    // by click or drag (lib/dragSelect.ts): the buttons and the keys act on them
	seen = $state.raw(new Set<string>());      // views opened since you came to this page: "Next" goes on from there
	undos = $state.raw<Array<{ did: string; back: () => Promise<unknown>; view: string; before: T[] }>>([]);
	skipped = new Set<string>();               // set aside for this visit: a refresh must not bring them back
	#asked = 0;                                // the latest request: an older answer is dropped
	#pause: ReturnType<typeof setTimeout> | undefined;
	#back = new Set<string>();                 // put back by an undo: kept until the answer has caught up with that
	#page: Page<T>;

	pickedTiles = $derived(this.tiles.filter(t => this.picked.has(t.id)));
	left = $derived(Object.values(this.totals).reduce((a, b) => a + b, 0));
	blocks = $derived.by(() => {
		const out: Block<T>[] = [];
		this.tiles.forEach((t, i) => {
			if (out.at(-1)?.name !== t.block) out.push({ name: t.block, who: t.who, from: i, tiles: [] });
			out.at(-1)!.tiles.push(t);
		});
		return out;
	});
	focusBlock = $derived(this.blocks.findLast(b => b.from <= this.focus));

	constructor(page: Page<T>) {
		this.#page = page;
	}

	get whole() { return this.view === this.#page.whole; }
	/** At or above the slider. */
	over = (t: T) => (t.score ?? 0) >= this.threshold;

	open(view: string) {
		this.view = view;
		this.seen = new Set(this.seen).add(view);
		this.tiles = [];
		this.totals = {};
		this.picked = new Set();
		this.skipped.clear();
		this.focus = 0;
		this.scroller?.scrollTo(0, 0);
		return this.refresh(true);
	}

	/** After a save, once you pause: an answer takes a second or two, and one per click would hold up the next save. */
	#refreshSoon() {
		this.#asked++;   // one on its way is from before this save
		clearTimeout(this.#pause);
		this.#pause = setTimeout(() => this.refresh(), this.tiles.length ? 1000 : 0);
	}

	async refresh(opening = false) {
		clearTimeout(this.#pause);
		if (!this.view) {
			await this.#page.lists();
			return refreshWaiting(true);
		}
		const n = ++this.#asked;
		if (opening || !this.tiles.length) this.loading = true;
		try {
			const r = await this.#page.ask(this.view, this.skipped.size);
			if (n !== this.#asked) return;
			if (!r.behind) this.#back.clear();
			const got = new Set(r.tiles.map(t => t.id));
			this.#count(r.totals, this.tiles.filter(t => this.#back.has(t.id) && !got.has(t.id)), 1);
			this.#count(r.totals, r.tiles.filter(t => this.skipped.has(t.id)), -1);
			const fresh = r.tiles.filter(t => !this.skipped.has(t.id));
			this.tiles = opening ? fresh : this.#merged(fresh);
			this.totals = r.totals;
			this.focus = Math.max(0, Math.min(this.focus, this.tiles.length - 1));
			this.#page.lists();
			refreshWaiting(true);   // now, for the badge to agree
			if (r.behind) setTimeout(() => { if (n === this.#asked) this.refresh(); }, 5000);
		} catch (e) {
			if (n === this.#asked) notify(`Could not load these: ${e}`);
		} finally {
			if (n === this.#asked) this.loading = false;
		}
	}

	#count(totals: Record<string, number>, ts: T[], by: 1 | -1) {
		for (const t of ts) totals[t.block] = (totals[t.block] ?? 0) + by;
		return totals;
	}

	#merged(fresh: T[]) {
		const one = this.view.startsWith('p:');   // its headings have an order of their own
		const now = new Map(fresh.map(t => [t.id, t]));
		const kept = this.tiles.map(t => ({ was: t.block, t: now.get(t.id) ?? (this.#back.has(t.id) ? t : undefined) }))
			.flatMap(({ was, t }) => t?.block === was ? [t] : []);
		const have = new Set(kept.map(t => t.id));
		const order = [...new Set([...(one ? [] : this.tiles), ...fresh].map(t => t.block))];
		const at = (t: T) => order.indexOf(t.block) + (!one && t.who === 0 ? order.length : 0);   // "No one you know" last
		return [...kept, ...fresh.filter(t => !have.has(t.id))].sort((a, b) => at(a) - at(b));
	}

	/** Save (`send`), take these tiles off the grid, and keep how to put it back (`back`). */
	async save(did: string, gone: T[], send: () => Promise<unknown>, back?: () => Promise<unknown>) {
		if (!gone.length || this.busy) return;
		this.busy = true;
		const { view, tiles: before } = this;
		try {
			await send();
			if (back) this.undos = [...this.undos, { did, back, view, before }];
			const out = new Set(gone.map(t => t.id));
			this.totals = this.#count({ ...this.totals }, this.tiles.filter(t => out.has(t.id)), -1);
			this.tiles = this.tiles.filter(t => !out.has(t.id));
			this.picked = new Set();
		} catch (e) {
			notify(`Could not save: ${e instanceof Error ? e.message : e}`);
		} finally {
			this.busy = false;
		}
		this.#refreshSoon();
	}

	async undo() {
		const u = this.undos.at(-1);
		if (this.busy || !u) return;
		this.busy = true;
		this.undos = this.undos.slice(0, -1);
		try {
			await u.back();
			if (u.view === this.view) {
				const here = new Set(this.tiles.map(t => t.id));
				const back = u.before.filter(t => !here.has(t.id));
				this.#back = new Set(back.map(t => t.id));
				this.totals = this.#count({ ...this.totals }, back, 1);
				this.tiles = u.before;
				this.picked = new Set();
			}
		} catch (e) {
			notify(`Could not undo: ${e instanceof Error ? e.message : e}`);
		} finally {
			this.busy = false;
		}
		this.#refreshSoon();
	}

	/** Out of the way for this visit only. */
	skip(ts: T[]) {
		return this.save(`${ts.length} skipped`, ts, async () => ts.forEach(t => this.skipped.add(t.id)), async () => ts.forEach(t => this.skipped.delete(t.id)));
	}

	pickBlock(b: Block<T>) {
		const all = b.tiles.every(t => this.picked.has(t.id));
		const set = new Set(this.picked);
		for (const t of b.tiles) if (all) set.delete(t.id); else set.add(t.id);
		this.picked = set;
	}

	async #move(step: 1 | -1) {
		if (this.whole && this.focusBlock) this.focus = this.blocks[this.blocks.indexOf(this.focusBlock) + step]?.from ?? this.focus;
		else this.focus = Math.max(0, Math.min(this.tiles.length - 1, this.focus + step));
		await tick();
		this.scroller?.querySelector(`[data-tile="${this.tiles[this.focus]?.id}"]`)?.scrollIntoView({ block: 'nearest' });
	}

	/** `act`: what each key does with the picked tiles, or else with the one under the pointer. Enter on an empty grid: `next`. */
	keydown(e: KeyboardEvent, act: Record<string, (ts: T[]) => unknown>, next?: () => unknown) {
		const target = e.target as HTMLElement | null;
		if (e.defaultPrevented || document.querySelector('[role="alertdialog"], [role="dialog"]') || target?.matches?.('textarea, select, input:not([type="range"])')) return;
		const k = e.key.toLowerCase();
		const run = () => {
			if (e.ctrlKey || e.metaKey) {   // Ctrl+A selects all; it must not act as the plain A
				if (k === 'z' && this.undos.length) return () => this.undo();
				if (k === 'a' && this.view) return () => { this.picked = new Set(this.tiles.map(t => t.id)); };
				return;
			}
			if (!this.view || this.loading) return;
			if (!this.tiles.length) return k === 'enter' ? next : undefined;
			if (k === 'escape') return () => { this.picked = new Set(); };
			const step = { arrowright: 1, arrowleft: -1 }[k] as 1 | -1 | undefined;
			if (step) return target?.matches?.('input') ? undefined : () => this.#move(step);   // the slider keeps its arrows
			const ts = this.picked.size ? this.pickedTiles : this.whole ? this.focusBlock?.tiles ?? [] : this.tiles.slice(this.focus, this.focus + 1);
			return act[k] && (() => act[k](ts));
		};
		const found = run();
		if (found) { e.preventDefault(); found(); }
	}
}
