import {
  BookOpen,
  Building2,
  Cpu,
  Database,
  FolderTree,
  Gauge,
  GitBranch,
  KeyRound,
  Layers,
  Minimize2,
  LayoutDashboard,
  Radar,
  Settings2,
  Sliders,
  UserRound,
  Users,
  type LucideIcon,
} from 'lucide-react';

/**
 * Single source of truth for Super Admin navigation. Every entry is an existing feature with a real
 * route (see pages/admin/adminRoutes.tsx, whose element map is typed by AdminPageId so a missing page
 * fails the type check). Do not add entries for features that do not exist.
 */
export type AdminPageId =
  | 'dashboard'
  | 'organisations'
  | 'users'
  | 'lockouts'
  | 'brim'
  | 'documents'
  | 'knowledge'
  | 'github'
  | 'sources'
  | 'sandbox'
  | 'system'
  | 'llmResources'
  | 'tokenOptimizer';

export interface AdminNavItem {
  id: AdminPageId;
  label: string;
  /** Absolute path under /admin. */
  to: string;
  icon: LucideIcon;
}

export interface AdminNavGroup {
  id: 'access' | 'knowledge' | 'platform';
  label: string;
  icon: LucideIcon;
  items: AdminNavItem[];
}

export const ADMIN_ROOT = '/admin';

export const ADMIN_HOME: AdminNavItem = { id: 'dashboard', label: 'Dashboard', to: ADMIN_ROOT, icon: LayoutDashboard };

export const ADMIN_NAV_GROUPS: AdminNavGroup[] = [
  {
    id: 'access',
    label: 'User & Access Management',
    icon: Users,
    items: [
      { id: 'organisations', label: 'Organisations', to: '/admin/organisations', icon: Building2 },
      { id: 'users', label: 'Individual users', to: '/admin/users', icon: UserRound },
      { id: 'lockouts', label: 'Login lockouts', to: '/admin/lockouts', icon: KeyRound },
    ],
  },
  {
    id: 'knowledge',
    label: 'Knowledge & AI',
    icon: BookOpen,
    items: [
      { id: 'brim', label: 'BRIM', to: '/admin/brim', icon: FolderTree },
      { id: 'documents', label: 'Documents & ingestion', to: '/admin/documents', icon: Database },
      { id: 'knowledge', label: 'Knowledge Intelligence', to: '/admin/knowledge', icon: Radar },
      { id: 'github', label: 'GitHub Knowledge Ingestion', to: '/admin/github', icon: GitBranch },
      { id: 'sources', label: 'Sources & repository', to: '/admin/sources', icon: Layers },
      { id: 'sandbox', label: 'Retrieval sandbox', to: '/admin/sandbox', icon: Sliders },
    ],
  },
  {
    id: 'platform',
    label: 'Platform Management',
    icon: Settings2,
    items: [
      { id: 'system', label: 'System configuration', to: '/admin/system', icon: Cpu },
      { id: 'llmResources', label: 'LLM resources & quotas', to: '/admin/llm-resources', icon: Gauge },
      { id: 'tokenOptimizer', label: 'Token Optimizer', to: '/admin/token-optimizer', icon: Minimize2 },
    ],
  },
];

export const ALL_ADMIN_PAGES: AdminNavItem[] = [ADMIN_HOME, ...ADMIN_NAV_GROUPS.flatMap((group) => group.items)];

const normalise = (pathname: string) => (pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname);

/** Pages with sub-pages (e.g. /admin/brim/ci): the entry stays selected inside them. */
export const PAGES_WITH_SUBPAGES: ReadonlySet<AdminPageId> = new Set<AdminPageId>(['brim']);

/** The page a path belongs to, or null for paths outside the admin area. */
export function findAdminPage(pathname: string): AdminNavItem | null {
  const path = normalise(pathname);
  return (
    ALL_ADMIN_PAGES.find((item) => item.to === path) ??
    ALL_ADMIN_PAGES.find((item) => PAGES_WITH_SUBPAGES.has(item.id) && path.startsWith(`${item.to}/`)) ??
    null
  );
}

/**
 * Account pages of the signed-in admin. They render the shared Settings and Profile pages inside the admin
 * shell (adminRoutes.tsx), so opening them never leaves the Super Admin portal.
 */
export const ADMIN_ACCOUNT_LINKS = { profile: '/admin/profile', settings: '/admin/settings' } as const;

const ACCOUNT_PAGE_LABELS: Record<string, string> = {
  [ADMIN_ACCOUNT_LINKS.profile]: 'Profile',
  [ADMIN_ACCOUNT_LINKS.settings]: 'Settings',
};

/** Browser title for an admin path. */
export function adminPageTitle(pathname: string): string {
  const label = findAdminPage(pathname)?.label ?? ACCOUNT_PAGE_LABELS[normalise(pathname)];
  return label ? `${label} · Super Admin` : 'Super Admin';
}

/** The sidebar category that contains the page at this path (null for Dashboard and unknown paths). */
export function groupForPath(pathname: string): AdminNavGroup['id'] | null {
  const page = findAdminPage(pathname);
  if (!page) return null;
  return ADMIN_NAV_GROUPS.find((group) => group.items.some((item) => item.id === page.id))?.id ?? null;
}
