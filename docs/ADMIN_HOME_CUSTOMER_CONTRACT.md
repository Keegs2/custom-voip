# Administrators with a home customer — contract and work orders

Date: 2026-12-09. Branch `feat/admin-home-customer` (base `unified`). Sandbox.

## Why

The owner is making the whole test team platform administrators and wants
**one login per person**. Today an administrator belongs to no customer
(`users.customer_id` null, enforced since #191), and the unified-comms
features are organised per customer: the softphone needs an extension, and
chat, meetings, presence, calendar, documents and voicemail live inside one
customer. So an administrator cannot really use them, and a second
customer login was the only way. The owner rejected two logins.

## The rule (binding)

A platform administrator MAY have a **home customer**: `role = 'admin'` with
`users.customer_id` set.

- **Powers come from the role, never from the customer.** An administrator
  with a home customer is exactly as powerful as one without: sees and
  changes every customer, every admin route, every product gate exempt.
  Nothing anywhere may treat "has a customer" as "is a tenant".
- **The home customer is only where their own unified-comms life is**: the
  customer their extension, softphone, chat, meetings, presence, calendar,
  documents and voicemail belong to, as if they were a user of that customer.
- An administrator **without** a home customer behaves exactly as today.
- `user` / `readonly` are unchanged: a customer is required.
- "View as Customer" (the admin preview) is unchanged and independent of the
  home customer.

## H1. API contract changes (team API)

`POST /auth/register`, `PUT /auth/users/{id}` (see `docs/PORTAL_USERS_CONTRACT.md`):
- `role: "admin"` now accepts `customer_id` null **or** an existing customer.
  `customer_not_allowed` is no longer returned for an administrator (the code
  is retired; remove it). `customer_not_found` (404) still applies.
- Changing a `user` to `admin` keeps their customer as the home customer
  unless the request sends `customer_id: null`.
- Everything else in that contract stands (password, guards, audit).

User payloads (`/auth/login`, `/auth/me`, `/auth/users…`) are unchanged in
shape: `customer_id`, `customer_name`, `account_type`, `ucaas_enabled` describe
the home customer for an administrator who has one. The session token already
carries `customer_id`.

Extensions: an administrator can link an extension of customer C to a user
only when that user belongs to C **or is an administrator whose home customer
is C**. State the route(s) that do this in your report; if no route links an
extension to a user today, add the smallest one that fits the existing
extensions router and say so.

## H2. The audit (team API, the main work)

Find every place that derives a tenant scope or a decision from the signed-in
user and make it follow the rule. At minimum, read and decide on each of:
`auth/dependencies.py` (every helper), `main.py` (WebSocket entitlement and
presence scoping), `routers/webrtc.py`, `chat.py`, `presence`/`conference.py`,
`calendar`, `documents.py`, `voicemail.py`, `recordings.py`, `extensions`,
`queues`, `media`, `call_flows.py`, `number_inventory.py`, `bots*`,
`services/bots/mailer.py` (collection emails go to "platform administrators":
that must mean `role = 'admin'`, with or without a home customer),
`services/storage.py`, and anything else `grep` shows using
`customer_id is None` / `IS NULL` as a stand-in for "is an administrator".

For each: is "administrator" decided by role (required)? Where a feature is
personal and per customer (my softphone, my chats, my meetings, my presence,
my calendar, my documents, my voicemail), an administrator with a home
customer acts inside the home customer like one of its users, and where the
route already lets an administrator name a `customer_id` to act on another
customer, that keeps working. An administrator with no home customer keeps
today's behaviour exactly.

Deliver in your report a table: file / function, what it assumed, what you
changed or why no change was needed.

Tests (real throwaway database, the existing harness): the user rules of H1;
an administrator with a home customer keeps every admin power (a sweep over
the admin-only and tenant-scoped routes comparing with an administrator
without one: same status codes, and the customer filter is "all customers" in
both cases); softphone credentials for an administrator with a home customer
and a linked extension; chat / presence / meetings / calendar / documents
scoped to the home customer; no cross-customer leak for a real tenant in any
route you touched; the Build-a-Bot mail recipients; the extension-linking
rule. The existing suites must still pass, including
`tests/test_portal_users.py` (update the cases that asserted
`customer_not_allowed`).

Docs: the two API CLAUDE.md files and `docs/PORTAL_USERS_CONTRACT.md` (you may
edit that file for H1 only).

## H3. UI (team UI)

Read first: `docker/ui/CLAUDE.md` (the Users section, hooks order, design
system), `src/pages/admin/user-detail/` (Add / Edit user), `src/contexts/`
(`AuthContext`, `useAuth`: `isAdmin`, `isActualAdmin`, `customerViewMode`),
`src/components/auth/entitlements.ts`, `Sidebar.tsx`, the softphone widget's
gating, and the extensions pages.

1. **Add user / Edit user**: when "Platform administrator" is chosen, show an
   optional **Home customer** picker with the help text "Optional. Gives this
   administrator a softphone, chat and meetings in that customer's account.
   They still see and change every customer." Default: none. The Users table,
   the user page and the customer page's Users section show an administrator's
   home customer plainly ("Platform administrator · home: Acme"), and the
   customer page lists administrators whose home is that customer.
2. **The portal for an administrator with a home customer**: every admin
   surface exactly as before (nav, guards, Payphone, customer management),
   **plus** the unified-comms surfaces a user of the home customer gets
   (softphone widget, Chat, Meetings, Calendar, Documents, Voicemail), driven
   by the same entitlement predicates as for a customer user. Audit every
   predicate and guard that reads `user.customer_id`, `isAdmin` or
   `isActualAdmin` and fix any that would hide an admin surface because a
   customer is present, or hide a comms surface because the role is admin.
   Deliver the list in your report.
3. **Linking an extension**: from the customer's extensions management, an
   administrator can link an extension to an administrator whose home is that
   customer, the same way as to one of its users (use the route team API
   names in its report; coordinate through the contract H1 wording, do not
   invent an endpoint — if you need the exact route before they report, say
   what you assumed).
4. **View as Customer** keeps working exactly as today for an administrator
   with or without a home customer.
5. `docker/ui/CLAUDE.md`: update the Users section.

Build and lint from `docker/ui/app` under the lock
(`TEDOS_HOLDER=ui tedos lock run heavy --wait -- npm run build`, `npx eslint src`:
0 errors, no new warnings beyond the one baseline warning in
`SoftphoneWidget.tsx`).

## Teams, paths, rules

| Team | Owns |
|---|---|
| **API** | `docker/api/**`, `tests/**`, `docs/PORTAL_USERS_CONTRACT.md` (H1 only) |
| **UI** | `docker/ui/**` |

One checkout, edit only what you own, never this file. Nobody commits,
pushes, runs docker, gcloud or ssh. No network in tests. Plain professional
code, no dead code. If a point cannot be met, or the audit finds a place where
the rule would open a cross-customer hole or needs a schema change, **stop
and report** rather than inventing a variant.

API tests: `TEDOS_HOLDER=api tedos lock run test-run --wait -- env TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin /private/tmp/claude-501/s/799222525731/scratchpad/venv/bin/python -m pytest tests -q -rs -p no:cacheprovider`
(whole directory at the end; a skipped test did not run, none of yours may skip).

## Reporting (both)

Work in the foreground and report once, when done or truly blocked: files,
the exact last lines of the test / build / lint run, each item done / not
done, the audit table, every assumption, anything you could not meet, and
anything only a running softphone on the sandbox can prove.
