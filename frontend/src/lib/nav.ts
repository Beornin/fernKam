// Where you can go: the rail, its Tools menu, and Ctrl+K all read these lists.
import {
	Activity, FolderOpen, FolderInput, Tags, ScanFace, Sparkles, Database, Copy, CalendarClock,
	CalendarDays, Layers, Workflow, FileDiff, RefreshCw, Bug, Settings, Wrench, Star, MapPin, Search, PawPrint,
} from '@lucide/svelte';

export interface NavItem { href: string; label: string; icon: typeof Activity; badge?: 'shoots' | 'unverified' | 'wildlife' | 'faces' | 'outside' }

/** Rail, top group. Library is the Photos page: its tabs (Albums, Tags, Search...) sit in its sidebar. */
export const railMain: NavItem[] = [
	{ href: '/', label: 'Home', icon: Activity },
	{ href: '/photos', label: 'Library', icon: FolderOpen },
];

/** Rail, second group: what there is to do, with the counts the app already knows. */
export const railQueues: NavItem[] = [
	{ href: '/file-shoots', label: 'File shoots', icon: FolderInput, badge: 'shoots' },
	{ href: '/tag-review', label: 'Tag review', icon: Tags, badge: 'unverified' },
	{ href: '/wildlife', label: 'Wildlife', icon: PawPrint, badge: 'wildlife' },
	{ href: '/review', label: 'Face review', icon: ScanFace, badge: 'faces' },
];

/** The Tools menu: less frequent, tool-like destinations. */
export const toolsItems: NavItem[] = [
	{ href: '/maintenance', label: 'Maintenance', icon: Database },
	{ href: '/duplicates', label: 'Duplicates', icon: Copy },
	{ href: '/date-inference', label: 'Date inference', icon: CalendarClock },
	{ href: '/stacks', label: 'Stacks', icon: Layers },
	{ href: '/workflows', label: 'Workflows', icon: Workflow },
	{ href: '/outside-changes', label: 'Changed outside fernKam', icon: FileDiff, badge: 'outside' },
	{ href: '/tasks', label: 'Tasks', icon: RefreshCw },
	{ href: '/logs', label: 'Logs', icon: Bug },
	// One-off tools kept on this machine only (git-ignored routes/local-*).
	...Object.keys(import.meta.glob('../routes/local-*/+page.svelte')).map(p => {
		const href = p.slice('../routes'.length, -'/+page.svelte'.length), name = href.slice('/local-'.length).replace(/-/g, ' ');
		return { href, label: name[0].toUpperCase() + name.slice(1), icon: Wrench };
	}),
];

/** At the foot of the rail, and in Ctrl+K. */
export const settingsItem: NavItem = { href: '/settings', label: 'Settings', icon: Settings };

/** Places Ctrl+K can open that are not in the rail: picture search, the Library's tabs and the map. */
export const libraryPlaces: NavItem[] = [
	{ href: '/discover', label: 'Picture search', icon: Sparkles },
	{ href: '/photos?tab=timeline', label: 'Timeline', icon: CalendarDays },
	{ href: '/photos?tab=labels', label: 'Labels (stars and colours)', icon: Star },
	{ href: '/photos?tab=search', label: 'Search filters', icon: Search },
	{ href: '/photos?view=map', label: 'Map', icon: MapPin },
	settingsItem,
];
