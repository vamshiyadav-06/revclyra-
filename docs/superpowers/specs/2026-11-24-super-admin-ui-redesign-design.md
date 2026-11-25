# Super Admin UI/UX redesign: integration plan

Status: **approved by the owner and implemented (2026-11-24), uncommitted.** Defaults chosen: no audit-log page, browser testing on a throwaway database. Result: [implementation report](2026-11-24-super-admin-ui-redesign/REPORT.md).
Date: 2026-11-24. Branch: `security-remediation-20261109-hardening`. Scope: `frontend/` only.

This plan moves the existing Super Admin area into the approved reference layout. That means a dark sidebar, a white top bar, and page cards with stat tiles, filter pills and tables. Every existing feature, API call, permission check and security behaviour stays the same. It is a presentation and navigation change, not a rewrite.

Approved constraints (owner, 2026-11-24):

- Use the real logo. Keep the orange/black/charcoal/white palette.
- Buttons on orange use charcoal text (WCAG AA).
- Keep the existing font and theme system.
- Support light and dark mode.
- No mock data, placeholder pages or non-functional controls.
- Do not touch RAG, auth, billing, schemas, API contracts, business logic or uncommitted work.
- Do not commit and do not run destructive git commands.

---

## 1. Current Super Admin architecture

- **Routing:**
  - `App.tsx:56-63` maps one route, `/admin`, to `<AdminProtectedRoute><AdminDashboard/></AdminProtectedRoute>`.
  - `/admin/login` maps to `AdminLoginPage`.
  - `/app/documents` redirects to `/admin`.
- **Auth gate:** `layouts/AdminProtectedRoute.tsx`.
  - While loading, it shows a spinner.
  - With no session, it redirects to `/admin/login`.
  - For a user who is not an admin, it shows a 403 card.
  - `signInPathFor()` sends any path that starts with `/admin` to `/admin/login`, so nested `/admin/*` routes inherit this behaviour with no change.
- **`pages/admin/AdminDashboard.tsx`** (839 lines) is a single page with no sidebar. Navigation is React state only: `activeTab` + `openGroup` (L64-73), not in the URL, so a reload always returns to Organisations.
  - Header row 1 (L205-257): icon logo + "Clyptus.AI Enterprise" + SUPER ADMIN pill + email | `NewUserSignInToggle` | "User Chat Workspace" link | Sign Out.
  - Header row 2 (L260-338):
    - "Accounts" group: Organisations, Individual users.
    - "Knowledge base" group: Document Manager & Ingestion, Internal Sources & Repository, Retrieval & Chunk Sandbox, System & Security Policy.
  - Sources (L376-553), Sandbox (L556-743) and System (L746-835) are written inline. Each section owns its state (L75-121).
- **Styling:**
  - Tailwind v4.3 with `darkMode: 'class'`. The `orange`/`brand`/`sap` ramp is built on `#FF6600`.
  - `index.css` tokens: `--orange`, `--on-orange` (charcoal), `--ink`, `--text`, `--muted`, `--line`, `--surface` and others, with `.dark` overrides.
  - The admin UI mostly uses Tailwind `amber-*`, not the brand ramp.
  - The account panels use `components/organisation/organisation.css` (`.org-*`), which **the organisation portal shares**.
  - Known gotcha UI-001: unlayered `button{color:inherit}` / `a{color:inherit}` in `index.css` override Tailwind `text-*` utilities on buttons and links.
- **Theme:** `public/theme-init.js` applies `localStorage['clyptus-appearance']` before first render. `AppLayout.tsx:158-170` re-applies it on `storage`/`theme-change` events. The admin area has no appearance control today.

## 2. Inventory of existing features and API integrations

All endpoints are under `API_BASE_URL` (`settings.API_V1_STR`). Service file: `src/services/api.ts`.

| Feature | Component | Actions | API |
|---|---|---|---|
| Registration switch | `components/admin/NewUserSignInToggle.tsx` | toggle | GET `/admin/security-controls`, PUT `/admin/security-controls/registration` |
| Organisations | `components/admin/OrganisationsAdminPanel.tsx` (+ `OrganisationDetailPanel`, `OrgDialog`, `OneTimeSecret`) | Refresh, Create, 7 status filters, Details, Approve, Reject, Re-issue code, Suspend, Reactivate, Deactivate (confirm dialogs; codes shown once) | GET `/admin/organisations?status=`, POST `/admin/organisations`, POST `.../{id}/approve`, POST `.../{id}/reject`, POST `.../{id}/activation-codes`, PATCH `.../{id}/status`, GET `/admin/organisations/{id}` |
| Individual users | `components/admin/IndividualUsersAdminPanel.tsx` | Refresh, Create user (inline form), search (300 ms debounce), paging (25), Activate/Deactivate | GET `/admin/individual-users`, POST `/admin/individual-users`, PATCH `/admin/users/{id}/status` |
| Login lockouts | `components/admin/AuthenticationControls.tsx` (System tab today) | Refresh, list locked accounts, issue one-time unlock key (shown once) | GET `/admin/security-controls`, GET `/admin/login-lockouts`, POST `/admin/users/{id}/login-unlock-key` |
| Documents & ingestion | `pages/DocumentManagementPage.tsx` (own `is_admin` guard) | 6 stat cards, status tabs, search, upload (drag & drop), Process all, per-row Process/Inspect/Delete, bulk delete, live pipeline panel, logs drawer | GET `/documents`, GET `/documents/{id}`, POST `/documents/upload`, POST `/documents/process-all`, POST `/documents/{id}/process`, GET `/documents/processing-status`, SSE `/documents/processing-stream`, DELETE `/documents/{id}` |
| Sources & repository | inline in AdminDashboard | Refresh, Trigger ingestion, 4 tiles, search, table | GET `/rag-inspect/documents`, POST `/admin/documents/ingest` |
| Retrieval sandbox | inline in AdminDashboard | query, top-k, include web, sample prompts, run | POST `/rag-inspect/similarity-search` |
| System configuration | inline in AdminDashboard | read-only: embedding/LLM model, thresholds, access-control notes, signed-in admin | GET `/rag-inspect/system-config` |
| Workspace link | AdminDashboard header | navigate to `/app` | — |
| Sign out | AdminDashboard header | `logout()`, then `/admin/login` | POST `/auth/logout` (inside `logout()`) |

The backend has endpoints that **no frontend uses today**:

- `/admin/audit-events`: real, filterable, paginated. Offered as an optional page; see section 3.
- `/admin/system-health`: hard-codes `"status": "healthy"`, so it is not a real monitor.
- `/admin/users` + PATCH `/admin/users/{id}/groups` (access groups).
- PATCH `/documents/{id}/access|tier`.

Under the no-new-features scope, none of these is added unless the owner opts in.

## 3. Proposed sidebar hierarchy

Only features that exist appear. Every item maps to a real route.

```
Dashboard                         /admin                      (overview of real counts)
User & Access Management
  Organisations                   /admin/organisations
  Individual users                /admin/users
  Login lockouts                  /admin/lockouts             (AuthenticationControls, moved out of System)
Knowledge & AI
  Documents & ingestion           /admin/documents
  Sources & repository            /admin/sources
  Retrieval sandbox               /admin/sandbox
Platform Management
  System configuration            /admin/system               (read-only config + access-control notes)
  [Audit log                      /admin/audit-log]           OPTIONAL: only if the owner approves (real endpoint, read-only)
Reports & Analytics               omitted: no platform-level reporting feature exists
```

- Each category expands and collapses on its own. The category that holds the active page opens automatically. The open/closed state persists in `localStorage`.
- Exactly one item is highlighted: the current page, marked with `aria-current="page"`. The highlight is an orange tint plus a left indicator. Dashboard is no longer permanently orange.
- The old "Accounts / Knowledge base" toggle row in the content area is removed. That is the duplicate navigation.
- **Compact mode:** a 72 px rail with icons only and labelled tooltips on hover and keyboard focus. It persists in `localStorage`.
- **Mobile and tablet (<1024 px):** an off-canvas drawer with a scrim. Escape closes it. While closed it is hidden from keyboard and screen readers.

## 4. Existing components reused unchanged in logic

- `AdminProtectedRoute`, `AdminLoginPage`, `AuthContext` (`user`, `logout`).
- `OrganisationDetailPanel`, `OrgDialog` (`OrgModal`, `ConfirmDialog`), `OneTimeSecret`, `orgFormat` (`ORG_STATUS_LABELS`, `formatDate`, `isValidEmail`).
- `useRefreshSpinner`, `PageMeta`, `PasswordReveal`.
- `BrandLogo` (the pattern) and the real assets `clyptusap-logo.png` (white wordmark, byte-identical to `company-logo.png`) and `clyptusap-icon.png` (compact mode).
- Every function in `api.ts`. **No API function is added or changed** unless the optional audit log is approved.
- lucide-react icons, `clsx`, `tailwind-merge`. These are already dependencies.

## 5. Components requiring redesign (presentation only)

| Component | Change |
|---|---|
| `AdminDashboard.tsx` | Becomes `AdminLayout` (sidebar + header + `<Outlet/>`). Its inline sections move into their own page files with no change to their logic, state or API calls. |
| `NewUserSignInToggle.tsx` | Rendered as the reference pill with a `role="switch"`. Fetch/update logic and error overlay unchanged. Keeps `aria-label="Enable new user sign-in"` and "Loading sign-up…". |
| `OrganisationsAdminPanel.tsx` | Reference card header, 5 status tiles (Total/Active/Pending activation/Suspended/Rejected), filter pills, table, badges and row-action buttons. **Fetch change:** one unfiltered GET `/admin/organisations`, filtered on the client. The backend `?status=` is a plain equality filter (`admin_organisations.py:118-122`), so the rows match exactly, and the tiles and table always agree. Every action handler is unchanged. |
| `IndividualUsersAdminPanel.tsx` | Same card, toolbar, table and badge system; empty, loading and error states. Logic unchanged. |
| `AuthenticationControls.tsx` | Own page frame; table/list styling; empty state ("No locked accounts"). Logic unchanged. |
| `DocumentManagementPage.tsx` | Remove the duplicate heading: the dashboard banner and the page's own header become one. Remove double padding. Replace `amber-*` with the brand ramp. Logic, SSE and guard unchanged. |
| Sources / Sandbox / System (extracted) | Same card system. Sources gains an on-screen error state (today it is `console.error` only). |
| New header | Title "Super Admin" + subtitle; switch; "User Chat Workspace"; notifications; profile menu with Appearance (Light/Dark/System) and **Sign out** (same `logout()` + redirect). |
| Notifications (new, real data only) | Counts from existing calls: organisations with status `requested` (awaiting approval) and locked accounts. Each item links to its page. The badge appears only when there is something to act on; otherwise it shows "You're all caught up". No invented messages. |

Styling approach: a new **admin-scoped** stylesheet, `admin-shell.css`, with tokens built on the existing `index.css` variables and `.dark` overrides.

- Class selectors avoid gotcha UI-001, because a class beats the unlayered element rule.
- Account-panel restyling is scoped under `.adm-shell .org-*`, so `organisation.css` and the organisation portal stay **unchanged**.
- `amber-*` is replaced by the brand orange ramp.

## 6. Backend endpoints available for dashboard statistics (no backend change)

| Tile | Source | Notes |
|---|---|---|
| Organisations by status (all 6) | GET `/admin/organisations` (unfiltered) | Counted on the client. The list is unpaginated today. |
| Organisations awaiting approval | same | Status `requested`. Also feeds notifications. |
| Individual users | GET `/admin/individual-users?limit=1` | `total` field. |
| Documents (all/completed/pending/processing/failed) + total chunks | GET `/documents?page_size=1` | `counts` object. |
| Locked accounts | GET `/admin/login-lockouts` | List length (server cap 200). Also feeds notifications. |

- Each tile loads on its own (`Promise.allSettled`) with its own loading skeleton and error state. One failing endpoint never blanks the whole dashboard.
- Data refreshes on page load, with the Refresh button, and when the browser tab regains focus. There is no tight polling, to avoid load on the unpaginated organisations query.
- Per-organisation usage stays in the organisation Details panel (GET `/admin/organisations/{id}`). There is no platform-level usage endpoint, so no "usage report" is invented.

## 7. Proposed file-level changes

**New** (`frontend/src/`):

- `pages/admin/AdminLayout.tsx`: shell, `<Outlet/>`, mobile drawer state.
- `components/admin/shell/adminNav.ts`: single source of truth for categories, items, routes and icons, plus `groupForPath()`.
- `components/admin/shell/AdminSidebar.tsx`, `AdminHeader.tsx`, `AdminNotifications.tsx`, `AdminProfileMenu.tsx`.
- `components/admin/shell/admin-shell.css`
- `hooks/useAppearance.ts`: same `clyptus-appearance` key and `theme-change` event as `AppLayout`.
- `pages/admin/AdminOverviewPage.tsx` + `pages/admin/adminStats.ts` (pure counting helpers).
- `pages/admin/AdminSourcesPage.tsx`, `AdminSandboxPage.tsx`, `AdminSystemPage.tsx` (moved from AdminDashboard), `AdminLockoutsPage.tsx` (frame around `AuthenticationControls`).
- Tests: `adminNav.test.ts`, `adminStats.test.ts`, `AdminLayout.test.tsx`, `AdminOverviewPage.test.tsx`, `organisationCounts.test.ts`.

**Modified:**

- `App.tsx`: `/admin` becomes a layout route with nested children. The `AdminProtectedRoute` wrapper stays where it is. The `/app/documents` redirect now targets `/admin/documents`. Unknown `/admin/*` paths go to `/admin`.
- `components/admin/OrganisationsAdminPanel.tsx`, `IndividualUsersAdminPanel.tsx`, `AuthenticationControls.tsx`, `NewUserSignInToggle.tsx`: markup and classes only, plus the fetch-all change described above.
- `pages/DocumentManagementPage.tsx`: header de-duplication, padding, colours.
- `pages/admin/AdminDashboard.tsx`: its content is distributed into the files above. The file is then removed, or kept as a re-export of `AdminLayout` if anything still imports it (checked first).
- `pages/admin/AdminDashboard.test.tsx`: rewritten for the new layout. It currently asserts the old header markup through exact class and attribute regexes, so those assertions are expected to change by design. Its meaningful checks carry over: the switch's aria-label, "Organisation Management", "Create organisation", the 7 filter pills, and Knowledge content not rendered on the Organisations page.
- `docs/engineering-memory/NEXT_SESSION.md`, `CHANGELOG_ENGINEERING.md`, `IMPLEMENTATION_MAP.md`, as `AGENTS.md` requires.

**Not touched:**

- The backend, `api.ts` (except under the audit-log option), `AuthContext`, `AdminProtectedRoute`, `AdminLoginPage`.
- `organisation.css` and the organisation portal, `AppLayout` and the chat workspace, `index.css` global rules, `tailwind.config.js`.
- The owner's uncommitted files.

## 8. Regression risks and mitigations

| Risk | Mitigation |
|---|---|
| `organisation.css` is shared with the organisation portal | Do not edit it. Admin overrides are scoped under `.adm-shell`. `organisationTheme.test.ts` keeps passing unchanged. |
| UI-001: Tailwind text colours ignored on buttons and links | Shell controls are styled with admin-scoped class selectors. Verified in the browser, not only in markup. |
| Behaviour changes from moving to URL routes | Disclosed, intended changes: `/admin` now opens the Dashboard instead of Organisations; each page has a shareable URL and survives a reload; Sandbox results are cleared when you navigate away (today they survive tab switches). |
| Organisations fetch strategy | Same rows as the server filter (plain equality). Large-scale risk is unchanged, since the endpoint was already unpaginated. |
| Charcoal-on-orange differs from the reference | Approved accessibility decision. |
| Tests that assert exact markup | Only `AdminDashboard.test.tsx` is intentionally rewritten. `lightSurfaces.test.tsx` (login and route guard) is untouched and must stay green. |
| Hidden coupling (other imports of `AdminDashboard`) | Grep before removing; keep a re-export if needed. |
| Dark mode | `.dark` tokens; every page checked in a browser in both modes. |
| Overlap with uncommitted work | Run `git status` before every phase. Do not edit any file that already has uncommitted changes without asking. |

## 9. Implementation phases

1. **Baseline.** Run `git status`. Run `tsc --noEmit`, `vitest run src` and `npm run build`, and record the pre-existing failures before changing anything.
2. **Shell and routing.** `adminNav`, `AdminLayout`, sidebar (independent categories, auto-expand, single highlight, compact mode, mobile drawer), nested routes, page extraction with logic moved verbatim. Tests.
3. **Header controls.** Switch pill, workspace link, notifications from real data, profile menu with appearance and sign-out.
4. **Dashboard overview.** Real tiles with per-tile loading and error states.
5. **Page redesigns.** Organisations (tiles, pills, table, badges, dialogs), Individual users, Login lockouts, Documents (de-duplicate), Sources, Sandbox, System. Loading, empty and error states throughout.
6. **Responsive and accessibility pass.** Desktop, tablet, mobile; keyboard and focus; contrast.
7. **Verification and report.** Re-run the checks and diff against the baseline. Browser-test light and dark mode at three widths, with screenshots. Update engineering memory. Write the final report.
8. **Optional:** Audit log page, only if approved.

## 10. Testing and rollback strategy

- **Automated:**
  - `tsc --noEmit`, `vitest run src` (the repo's static-markup tests; `e2e/` Playwright is excluded as before), `npm run build`, `git diff --check`.
  - New unit tests cover nav config integrity (every item has a route and no route is a placeholder), `groupForPath`, the single active item, organisation status counting, notification derivation, and overview tiles in loading/error/data states.
  - Pre-existing failures are reported separately from new ones, against the Phase 1 baseline.
- **Browser:**
  - Run the real frontend and backend and sign in as a super admin.
  - Exercise every page and action that does not destroy data: filters, details, dialogs opened and cancelled, the switch round-trip, refresh, navigation, compact mode, the mobile drawer, Escape.
  - Screenshots in light and dark mode at about 1440, 1024 and 390 px.
  - Actions that change state (approve, suspend, create, delete, ingestion) are run only against a disposable test database, never the owner's data.
- **Rollback:**
  - All work stays uncommitted. At the end, a patch of exactly the changed and new files is saved, so `git apply -R` reverts it.
  - The changed files currently have no uncommitted edits, so `git restore <file>` (the owner's choice to run) also returns each one to HEAD.
  - New files can simply be deleted. No migrations, schema changes or backend changes are involved.
