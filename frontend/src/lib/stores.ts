import { writable } from 'svelte/store';

export const thumbSizeStore = writable<number>(180);

export const statusCountStore = writable<string>('');

/** Bumped per photo when it is rotated or flipped, and added to its thumbnail
 * URL, so the grid fetches the redrawn thumbnail instead of reusing the old one. */
export const thumbVersion = writable<Record<number, number>>({});

/** Bumped per photo when an action (a right-click menu item, a Cull key) changed its tags, rating
 * or label, so an open side panel or viewer showing it reads it again. */
export const detailVersion = writable<Record<number, number>>({});

export function photosChanged(ids: number[]): void {
	detailVersion.update(v => { for (const id of ids) v[id] = (v[id] ?? 0) + 1; return v; });
}

/** The server's library version (see sync/library.py), updated by the status
 * bar's task poll. It changes when a scan adds, removes, moves or refreshes
 * photos, and views that list photos reload then. null until the first poll. */
export const libraryVersionStore = writable<number | null>(null);

const THEME_KEY = 'fernkam-theme';

export const THEMES = [
	{ id: 'amber', label: 'Amber' },
	{ id: 'ocean', label: 'Ocean' },
	{ id: 'forest', label: 'Forest' },
	{ id: 'grape', label: 'Grape' },
	{ id: 'sunset', label: 'Sunset' },
	{ id: 'lagoon', label: 'Lagoon' },
	{ id: 'crimson', label: 'Crimson' },
	{ id: 'twilight', label: 'Twilight' },
	{ id: 'citrus', label: 'Citrus' },
	{ id: 'copper', label: 'Copper' },
] as const;

export type Theme = typeof THEMES[number]['id'];

function loadTheme(): Theme {
	if (typeof localStorage === 'undefined') return 'amber';
	const v = localStorage.getItem(THEME_KEY);
	return THEMES.some(t => t.id === v) ? (v as Theme) : 'amber';
}

export const themeStore = writable<Theme>(loadTheme());

themeStore.subscribe(v => {
	if (typeof document === 'undefined') return;
	document.documentElement.setAttribute('data-theme', v);
	localStorage.setItem(THEME_KEY, v);
});

/** Background tints: the greys behind everything (app.css [data-surface]). Graphite is Tailwind's own zinc. */
export const SURFACES = [
	{ id: 'graphite', label: 'Graphite' }, { id: 'slate', label: 'Slate' }, { id: 'stone', label: 'Stone' },
	{ id: 'midnight', label: 'Midnight' }, { id: 'moss', label: 'Moss' }, { id: 'espresso', label: 'Espresso' },
	{ id: 'plum', label: 'Plum' }, { id: 'oled', label: 'True black' }, { id: 'paper', label: 'Paper (light)' },
	{ id: 'cream', label: 'Cream (light)' },
] as const;
export type Surface = typeof SURFACES[number]['id'];
const SURFACE_KEY = 'fernkam-surface';

export const surfaceStore = writable<Surface>(
	typeof localStorage !== 'undefined' && SURFACES.some(s => s.id === localStorage.getItem(SURFACE_KEY))
		? localStorage.getItem(SURFACE_KEY) as Surface : 'graphite');

surfaceStore.subscribe(v => {
	if (typeof document === 'undefined') return;
	document.documentElement.setAttribute('data-surface', v);
	localStorage.setItem(SURFACE_KEY, v);
});

/** Color profiles: a background tint and an accent, picked together; either can be changed after. */
export const PROFILES: { id: string; label: string; surface: Surface; theme: Theme }[] = [
	{ id: 'classic', label: 'Classic', surface: 'graphite', theme: 'amber' },
	{ id: 'darkroom', label: 'Darkroom', surface: 'oled', theme: 'crimson' },
	{ id: 'golden-hour', label: 'Golden Hour', surface: 'espresso', theme: 'sunset' },
	{ id: 'blue-hour', label: 'Blue Hour', surface: 'midnight', theme: 'ocean' },
	{ id: 'fern', label: 'Fern', surface: 'moss', theme: 'forest' },
	{ id: 'slate', label: 'Slate', surface: 'slate', theme: 'lagoon' },
	{ id: 'lightbox', label: 'Lightbox', surface: 'paper', theme: 'ocean' },
	{ id: 'proof-sheet', label: 'Proof Sheet', surface: 'paper', theme: 'crimson' },
	{ id: 'sepia', label: 'Sepia', surface: 'cream', theme: 'copper' },
	{ id: 'velvet', label: 'Velvet', surface: 'plum', theme: 'grape' },
	{ id: 'twilight', label: 'Twilight', surface: 'midnight', theme: 'twilight' },
	{ id: 'ember', label: 'Ember', surface: 'stone', theme: 'sunset' },
	{ id: 'citrine', label: 'Citrine', surface: 'graphite', theme: 'citrus' },
	{ id: 'glacier', label: 'Glacier', surface: 'slate', theme: 'twilight' },
	{ id: 'canopy', label: 'Canopy', surface: 'moss', theme: 'citrus' },
	{ id: 'mocha', label: 'Mocha', surface: 'espresso', theme: 'copper' },
	{ id: 'noir', label: 'Noir', surface: 'oled', theme: 'lagoon' },
	{ id: 'studio', label: 'Studio', surface: 'stone', theme: 'amber' },
	{ id: 'orchid', label: 'Orchid', surface: 'plum', theme: 'crimson' },
	{ id: 'field-guide', label: 'Field Guide', surface: 'cream', theme: 'forest' },
];

/** File types the photos grid leaves out (toolbar Show checkboxes); kept across albums and restarts. */
export const FILE_TYPES = [
	{ id: 'jpg', label: 'JPG', title: '.jpg .jpeg' },
	{ id: 'raw', label: 'RAW', title: 'NEF, CR2, CR3, ARW, DNG and other camera RAW files' },
	{ id: 'tiff', label: 'TIFF', title: '.tif .tiff' },
	{ id: 'other', label: 'Other', title: 'PNG, HEIC, GIF, WebP, BMP' },
	{ id: 'video', label: 'Video', title: 'MP4, MOV and other videos' },
] as const;
const HIDDEN_TYPES_KEY = 'fernkam-hidden-types';
export const hiddenTypesStore = writable<string[]>(
	typeof localStorage !== 'undefined' ? JSON.parse(localStorage.getItem(HIDDEN_TYPES_KEY) ?? '[]') : []);
hiddenTypesStore.subscribe(v => { if (typeof localStorage !== 'undefined') localStorage.setItem(HIDDEN_TYPES_KEY, JSON.stringify(v)); });
