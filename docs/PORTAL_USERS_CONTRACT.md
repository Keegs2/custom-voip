# Portal user management — contract and work orders

Date: 2026-12-09. Branch `feat/portal-add-user` (base `unified`). Sandbox.

The owner needs to give teammates logins to test the products, **from the
portal**, without a terminal. Today the API can create users
(`POST /auth/register`, admin only) but no page calls it, and the route has no
password rule, no check that the customer exists, and no audit record.

Deliver: a platform administrator can add a user in the portal (a platform
administrator, or a user / read-only user of a customer), see every user, set
a new password for one, disable or re-enable one, and delete one.

Two teams, ONE checkout, edit only what you own. Nobody commits, pushes, runs
docker, gcloud or ssh. If a contract point cannot be met, stop and report.

| Team | Owns |
|---|---|
| **API** | `docker/api/**`, `tests/**` |
| **UI** | `docker/ui/**` |

Nobody edits this file.

## U1. Rules (API enforces; UI mirrors them for early feedback)

- **Who**: every route below is platform-administrator only (`require_admin`),
  behind the standing writer gate. Unchanged.
- **Email**: the existing pattern, lower-cased, ≤ 254 characters, unique
  (case-insensitive).
- **Name**: 1–100 characters after trimming, no control characters.
- **Password**: 6–72 characters (72 bytes is the most the password hasher stores). No other rule (owner decision 2026-12-09:
  this is a sandbox). Applies wherever an administrator sets a password
  (create and update). A user changing their own password (`PUT /auth/me`) is
  out of scope.
- **Role and customer** (changed 2026-12-09 by
  `docs/ADMIN_HOME_CUSTOMER_CONTRACT.md` H1):
  - `admin` → `customer_id` is null **or** an existing customer, the
    administrator's **home customer**: where their own softphone, chat,
    meetings, presence, calendar, documents and voicemail live. It changes
    nothing about what they may see or change.
  - `user` / `readonly` → `customer_id` is required and must be an existing
    customer.
  - Changing a `user` to `admin` keeps their customer as the home customer
    unless the request sends `customer_id: null`.
- **Status**: `active` | `disabled`.
- **Guards on change and delete**:
  - an administrator cannot delete, disable, or change the role of their own
    account through these routes;
  - the last active platform administrator cannot be deleted, disabled or
    demoted.
- **Audit**: create, update (which fields, never the password or its hash) and
  delete are written to the existing admin audit log with the acting admin.
- A password or hash never appears in a response, a log line or an audit row.

## U2. API (paths unchanged; behaviour tightened)

Errors use the API's existing shape `{"detail": …}`. Where a field is at
fault the detail is `{"code": "<code>", "field": "<field>", "message": "<plain sentence>"}`.

| Route | Request | Success | Errors |
|---|---|---|---|
| `POST /auth/register` | `{email, name, password, role, customer_id?}` | **201**, the user (shape below) | 422 `invalid_email` / `invalid_name` / `weak_password` / `invalid_role` / `customer_required`; 404 `customer_not_found`; 409 `email_taken` (`customer_not_allowed` is retired) |
| `GET /auth/users` | optional `?customer_id=<int>` filter | 200, list (shape below), newest first | — |
| `GET /auth/users/{id}` | — | 200, the user | 404 `user_not_found` |
| `PUT /auth/users/{id}` | any of `{email, name, password, role, customer_id, status}`; `customer_id: null` is meaningful (it removes an administrator's home customer; send it with `role: "admin"` to make a user an administrator without one) | 200, the user | the create errors, plus 404 `user_not_found`, 409 `cannot_change_self`, 409 `last_admin`, 422 `invalid_status`, 422 `nothing_to_change` |
| `DELETE /auth/users/{id}` | — | 200 `{"deleted": true, "id": n}` | 404 `user_not_found`, 409 `cannot_change_self`, 409 `last_admin` |

User shape (every route): `{id, email, name, role, customer_id, customer_name,
account_type, status, created_at, last_login}`. `GET /auth/users` keeps its
existing extra fields (`ucaas_enabled`, `has_ucaas`) so current callers keep
working.

Role/customer consistency on update is checked on the **resulting** record
(what the row will be after the change), in one transaction with the
last-admin check so two concurrent requests cannot remove the last admin.

Existing behaviour that must not regress: `POST /auth/register` already
answers 409 for a duplicate email and 400 for a bad role in current code;
409 stays, the bad role becomes 422 `invalid_role` (check nothing else in the
repo depends on the 400). The readonly sweep in `tests/test_remediation_unit.py`
must still pass.

## Work order: API

Read first: `docker/api/CLAUDE.md`, `docker/api/src/CLAUDE.md`,
`docker/api/src/routers/auth.py`, `docs/UNIFIED_REMEDIATION_CONTRACTS.md`
(auth, roles, validators, audit), and how another router writes the admin
audit log.

1. U1/U2 in `routers/auth.py` (and a small service module if it keeps the
   router readable). Reuse the existing validators and audit helper.
2. Tests in `tests/` (the existing harness with a real throwaway database):
   every rule of U1 and every row and error code of U2; tenant and readonly
   and anonymous callers refused on every route; the last-admin guard
   including the concurrent case; no password or hash in any response, log
   record or audit row; the existing callers of these routes still work.
3. The two API CLAUDE.md files: the user-management rules.

Run: `TEDOS_HOLDER=api tedos lock run test-run --wait -- env TEST_PG_BIN=/opt/homebrew/opt/postgresql@16/bin /private/tmp/claude-501/s/799222525731/scratchpad/venv/bin/python -m pytest tests -q -rs -p no:cacheprovider`
(that virtualenv already has `tests/requirements.txt`). Run the whole `tests`
directory at the end. A skipped test did not run: say which and why; none of
yours may skip.

## Work order: UI

Read first: `docker/ui/CLAUDE.md` (hooks order, design system, theming: theme
tokens only, both themes, existing primitives such as the themed `Select`,
`Button`, the modal and form patterns), the admin customers area
(`src/pages/admin/CustomersAdminPage.tsx`, `UserDetailPage.tsx`,
`CustomerAccountPage.tsx`, `customer-account/`, `customers/`), and
`src/api/auth.ts` (`createUser` exists and is unused).

1. **Users page** in the administration area (where an administrator already
   looks for users: extend the existing users view rather than adding a second
   one): every user with name, email, role, customer, status, last sign-in;
   search by name or email; filter by role and by customer (including "All
   customers" and "Platform administrators"); a prominent **Add user** button.
2. **Add user** (a modal or panel in the portal's existing pattern): name,
   email, **who they are** as a plain choice, not a raw role list:
   "Platform administrator — sees and changes everything, including every
   customer" / "Customer user — works in one customer's account" /
   "Read-only customer user — can look, cannot change"; the customer picker
   appears only for the two customer choices; a starting password with a
   **Generate** button (a strong random password from `crypto.getRandomValues`,
   at least 16 characters), show/hide, and copy. After creating: a
   confirmation that shows the email and the password **once** with a copy
   button and the sentence that they should change it under Account after
   signing in; the password is not kept anywhere after the panel closes.
   Client-side checks mirror U1; server errors of U2 map to the field at
   fault with the server's message.
3. **Add user from a customer's page**: the customer account page gets an
   "Add user" action that opens the same form with that customer preselected,
   and lists that customer's users.
4. **Manage a user** (from the Users page / user detail): set a new password
   (same generate / show-once behaviour), disable / re-enable, change who they
   are (role and customer), delete with a confirmation that names the user.
   The actions an administrator may not take on their own account, and on the
   last administrator, are disabled with the reason shown; the server's 409s
   are still handled.
5. States: loading, empty, error everywhere; `readonly` administrators do not
   exist, so no special case; nothing secret logged or kept in query caches
   (the generated password lives only in component state); accessible
   (labels, focus management in the modal, keyboard); both themes; laptop
   width. Hooks above every early return; no `any`.
6. `docker/ui/CLAUDE.md`: a short section for the Users page.

Keep edits to shared files (`App.tsx`, `Sidebar.tsx`) minimal and additive.
The owner tests the customer UI as an administrator in "View as Customer":
the Users page is an admin surface and is hidden there like the others; make
sure nothing breaks in that mode.

Build and lint from `docker/ui/app` under the lock:
`TEDOS_HOLDER=ui tedos lock run heavy --wait -- npm run build` (`npm ci` first
if `node_modules` is missing) and `npx eslint src` (0 errors, no new
warnings; the baseline has one warning in `SoftphoneWidget.tsx`).

## Reporting (both)

Work in the foreground and report once, when done or truly blocked: files,
the exact last lines of the test / build / lint run, each item done / not
done, every assumption, and anything in the contract you could not meet.
