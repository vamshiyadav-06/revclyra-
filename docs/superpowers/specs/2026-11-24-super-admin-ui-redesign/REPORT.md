# Super Admin UI/UX redesign: implementation report

Date: 2026-11-24 · Branch: `security-remediation-20261109-hardening` · Status: **implemented, uncommitted**
Plan: [2026-11-24-super-admin-ui-redesign-design.md](../2026-11-24-super-admin-ui-redesign-design.md) (approved by the owner).

## Summary

The existing Super Admin area now uses the approved reference layout:

- a dark sidebar with the original Clyptus logo;
- a white top bar;
- page cards with status tiles, filter pills and tables.

This is a presentation and navigation change only. The backend, API contracts, authentication, permissions, RAG, billing and database schema are unchanged. No existing feature was removed.

![Organisations at the reference size (1717 × 916)](screenshots/00-organisations-light-1717x916.png)

## What changed

**Navigation**

- Each section has its own URL under `/admin`, so pages survive a reload and can be linked.
- The sidebar contains only existing features:

| Category | Pages |
|---|---|
| Dashboard | Platform overview (`/admin`) |
| User & Access Management | Organisations · Individual users · Login lockouts |
| Knowledge & AI | Documents & ingestion · Sources & repository · Retrieval sandbox |
| Platform Management | System configuration |

- Reports & Analytics is omitted because no such feature exists.
- Categories expand and collapse independently. The category of the current page opens automatically. Exactly one page is highlighted.
- Compact icon mode with tooltips. A mobile and tablet drawer below 1024 px.
- The old "Accounts / Knowledge base" toggle row, the duplicate navigation, is gone.

**Header**

- The sign-in switch (same server setting) and the User Chat Workspace link.
- Notifications, built only from real counts: organisation requests awaiting approval and locked accounts. Each item links to its page.

**Account menu (bottom of the sidebar, like the chat workspace)**

- An avatar, name and email row at the bottom of the sidebar, as in the chat sidebar. It opens upward.
- In compact mode it shows only the avatar (with a tooltip) and opens beside the rail. In the mobile drawer it sits at the bottom of the drawer.
- It contains Appearance (Light / Dark / System, shared with Settings) and **Sign out**, which uses the same logout and redirect as before.

**Pages**

- **Dashboard (new):** live counts from existing endpoints only. Each tile has its own loading and error state. Also includes a "Needs attention" list and organisations by status.
- **Organisations:**
  - 5 status tiles; filter pills synced to the URL;
  - restyled table with one-line actions on wide screens;
  - all actions (approve, reject, codes, suspend, reactivate, deactivate, details) work as before.
- **Login lockouts:** now its own page, with a table and a "Locked since" time shown in the viewer's time zone.
- **Documents:** one heading instead of two; brand tiles.
- **Sources, Sandbox, System:** the same logic, moved into their own pages. Sources now shows load errors on screen.

**Design.** After the owner's review, the admin area was restyled to match the existing chat workspace, so the product looks like one hand-made app:

- The light grey sidebar (`#f9f9f9`, dark `#171717`), with plain 13px text rows and a grey background for the selected page.
- Small uppercase category labels, like "CHATS".
- A 55px top bar with a small title and tag.
- Flat white pages separated by hairlines (no shadowed cards).
- Statistics as one plain strip, with a small status dot.
- Compact controls: 32px buttons, 28px in tables, 12–13px text.
- Charcoal text on orange buttons (WCAG AA). The existing fonts and theme tokens. Light and dark mode.

## Intended behaviour changes

- `/admin` opens the Dashboard (it used to open Organisations).
- Retrieval sandbox results are cleared when you navigate away (they used to survive tab switches).
- `/app/documents` now opens the documents page directly.

## Verification

| Check | Before | After |
|---|---|---|
| `tsc -b --noEmit` | clean | clean |
| `vitest run src` | 52 files, 299 passed | 55 files, **319 passed** |
| `vite build` | passed | passed |
| oxlint (changed files) | 10 warnings in the original code | 9 warnings, **all pre-existing**, 0 errors |
| `git diff --check` | — | clean |
| Browser (Edge), real backend + throwaway database | — | **69 / 69 checks passed**, 0 console errors (including: page buttons 32px, row buttons 28px, row actions on one line at 1440 px, account menu at the bottom of the sidebar and on screen in full, compact and mobile layouts) |

The browser run signed in through the real admin login. Data was created through the real API in a separate throwaway database (`sap_brim_redesign_test`), never in the owner's data. It checked:

- tiles, dashboard and notification counts against the server;
- one highlight per page and the category behaviour;
- filters and the URL;
- details, suspend (cancel and confirm) and reactivate;
- the sign-in switch round trip;
- issuing a one-time key;
- sandbox and system configuration;
- redirects;
- compact mode;
- dark mode on every page;
- tablet and mobile layouts, with no horizontal scroll;
- sign-out.

Pre-existing failures: none in the baseline. Newly introduced failures: none.

## Screenshots

| | Light | Dark |
|---|---|---|
| Dashboard | ![](screenshots/01-dashboard-light-1440.png) | ![](screenshots/16-dashboard-dark-1440.png) |
| Organisations | ![](screenshots/03-organisations-light-1440.png) | ![](screenshots/17-organisations-dark-1440.png) |
| Login lockouts | ![](screenshots/08-lockouts-light-1440.png) | ![](screenshots/19-lockouts-dark-1440.png) |
| System configuration | ![](screenshots/12-system-light-1440.png) | ![](screenshots/23-system-dark-1440.png) |

More in [`screenshots/`](screenshots/):

- notifications, organisation details, the confirm dialog;
- individual users, documents, the sandbox run;
- compact sidebar, the account menu (full, compact and mobile drawer);
- tablet (1024 px) and mobile (390 px) views, including the drawer.

## Not verified / follow-ups

- Checked only with an unprocessed corpus (64 documents, 0 chunks). Not checked in Safari or Firefox, or with a screen reader beyond the ARIA attributes the tests assert.
- **ADMIN-001** (KNOWN_ISSUES): the login-lockouts endpoint sends UTC times without an offset. The page corrects for it; the proper backend fix is optional.
- The throwaway database `sap_brim_redesign_test` is still on the local Postgres. To remove it: `docker exec sap_assistant_postgres psql -U postgres -c "DROP DATABASE sap_brim_redesign_test"`.

## Rollback

**The owner committed this work on 2026-11-25** (`ff06325`, `58cecd4`). The patches below are relative to `2946a21`.

- **System configuration fix and Settings sizing (2026-11-25).** Branch `feature/admin-settings-system-config`, with a PR to `target/main`. The changes:
  - System configuration now shows the retrieval embedding profile, the ordered answer models, the real answer grounding threshold and corrected access-control text;
  - `/admin/settings` is sized like the chat Settings page;
  - Question language is shown above Answer language.

  Revert the commit to undo it.
- **Since 2026-11-24 the BRIM knowledge folders sit on top of the redesign.** Revert in this order:
  1. Downgrade any database at migration 0020 (see the BRIM REPORT §12).
  2. `git apply -R docs/superpowers/specs/2026-11-24-brim-knowledge-folders/brim-knowledge-folders.patch`
  3. `git apply -R docs/superpowers/specs/2026-11-24-super-admin-ui-redesign/redesign.patch`
- **What `redesign.patch` covers:** the redesign, including the account pages inside the portal (`/admin/settings`, `/admin/profile`, 2026-11-25).
- **Verification (2026-11-25):** on a copy outside the repo, both reversals apply and every frontend file is byte-identical to HEAD.
