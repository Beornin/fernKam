/**
 * Multi-select for a grid of tiles marked data-tile="<id>": a click toggles one; press and drag selects
 * the run from the first tile to the one under the pointer (or clears it, if the first was selected);
 * Shift-click extends from the last tile pressed. A drag near the top or bottom scrolls the page.
 * Buttons inside a tile marked data-act keep their own click.
 */
type Selection = { get: () => Set<string>; set: (next: Set<string>) => void };

const EDGE = 48; // px from the top or bottom of the scrolling area where a drag scrolls it

export function dragSelect(node: HTMLElement, sel: Selection) {
	let anchor = '';
	let drag: { from: string; add: boolean; base: Set<string>; x0: number; y0: number; x: number; y: number; moved: boolean; timer: number } | null = null;

	const tileOf = (el: EventTarget | null) => (el as Element | null)?.closest<HTMLElement>('[data-tile]')?.dataset.tile;
	const onButton = (el: EventTarget | null) => !!(el as Element).closest('[data-act]');

	function apply(from: string, to: string, add: boolean, base: Set<string>) {
		const ids = [...node.querySelectorAll<HTMLElement>('[data-tile]')].map((t) => t.dataset.tile!);
		const [a, b] = [ids.indexOf(from), ids.indexOf(to)].sort((x, y) => x - y);
		if (a < 0) return;
		const next = new Set(base);
		for (const id of ids.slice(a, b + 1)) {
			if (add) next.add(id);
			else next.delete(id);
		}
		sel.set(next);
	}

	// Stretch the run to the tile under the pointer; also called on a timer, for scrolling under a still pointer.
	function follow() {
		const box = node.closest('.overflow-y-auto');
		let y = drag!.y;
		if (box) {
			const { top, bottom } = box.getBoundingClientRect();
			if (drag!.moved) box.scrollTop += y > bottom - EDGE ? 16 : y < top + EDGE ? -16 : 0;
			y = Math.min(Math.max(y, top + 1), bottom - 1); // past the edge still reaches the last row shown
		}
		// elementsFromPoint, so a tile under a floating bar still counts
		const to = document.elementsFromPoint(drag!.x, y).map(tileOf).find(Boolean);
		if (to) apply(drag!.from, to, drag!.add, drag!.base);
	}

	function move(e: PointerEvent) {
		if (!(e.buttons & 1)) return end(); // released where we could not see it
		drag!.x = e.clientX;
		drag!.y = e.clientY;
		drag!.moved ||= Math.hypot(e.clientX - drag!.x0, e.clientY - drag!.y0) > 6;
		follow();
	}

	function end() {
		if (!drag) return;
		clearInterval(drag.timer);
		drag = null;
		removeEventListener('pointermove', move);
		removeEventListener('pointerup', end);
		removeEventListener('pointercancel', end);
	}

	function down(e: PointerEvent) {
		const id = tileOf(e.target);
		if (e.button !== 0 || !id || onButton(e.target)) return;
		e.preventDefault(); // no image drag or text selection
		// only while the last tile pressed is still in the grid (it may have been confirmed or skipped)
		if (e.shiftKey && node.querySelector(`[data-tile="${anchor}"]`)) return apply(anchor, id, true, sel.get());
		anchor = id;
		const { clientX: x, clientY: y } = e;
		drag = { from: id, add: !sel.get().has(id), base: sel.get(), x0: x, y0: y, x, y, moved: false, timer: window.setInterval(follow, 40) };
		apply(id, id, drag.add, drag.base);
		addEventListener('pointermove', move);
		addEventListener('pointerup', end);
		addEventListener('pointercancel', end);
	}

	// Space on a focused tile (a mouse click has detail >= 1 and is handled by `down`)
	function press(e: MouseEvent) {
		const id = tileOf(e.target);
		if (e.detail === 0 && id && !onButton(e.target)) apply(id, id, !sel.get().has(id), sel.get());
	}

	node.addEventListener('pointerdown', down);
	node.addEventListener('click', press);
	return {
		destroy() {
			end();
			node.removeEventListener('pointerdown', down);
			node.removeEventListener('click', press);
		}
	};
}
