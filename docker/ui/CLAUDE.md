# Portal (React SPA) — `docker/ui/`

The customer and staff web portal: a React single-page app built by Vite and served by nginx, which also proxies `/api/` to the FastAPI backend.

## Start here

**What it does**

- Serves the public landing page (`/`) with sign-in and the "request access" form.
- Gives customers their account home, call forwarding (RCF) numbers, Reporting, Visual Voicemail, Visual IVR, SIP trunk details, Guides and an API reference.
- Gives staff (admin, support) a cross-customer dashboard, the RCF console, Calls & Quality and SIP-trace Troubleshooting.
- Holds no admin CRUD for customers, trunks, carriers, rates or tiers. That lives in TED (the CRAG console), not in this repo.
- Runs only on the East `services` VM as container `voip-ui` (`docker-compose.services.yml`). LIVE.

**Key files**

| Path | What it is |
|---|---|
| `docker/ui/Dockerfile`, `docker/ui/nginx.conf`, `docker/ui/nginx-maps.conf` | The image and every proxied path (§2) |
| `docker/ui/app/package.json`, `docker/ui/app/vite.config.ts` | Stack, scripts, dev server and its `/api/` proxy |
| `docker/ui/app/src/App.tsx` | The route map and every route guard (§3) |
| `docker/ui/app/src/contexts/AuthContext.tsx`, `docker/ui/app/src/components/auth/` | Auth state, roles, "View as Customer", guards (§4) |
| `docker/ui/app/src/components/layout/Sidebar.tsx` | Navigation per role and account (§8) |
| `docker/ui/app/src/api/client.ts`, `docker/ui/app/src/api/*.ts` | The one fetch wrapper and one module per API area (§5) |
| `docker/ui/app/src/styles/theme.css`, `docker/ui/app/src/styles/theme.ts` | Light and dark colour tokens (§18) |
| `docker/ui/app/src/components/ui/Select.tsx`, `docker/ui/app/src/components/layout/kit/` | The only dropdown (§8); the layout kit (§20) |
| `docker/ui/docs/*.md` | The deep reference for the sections stubbed below |

**Commands** (run from `docker/ui/app`)

```bash
npm ci                                                   # install exactly package-lock.json
npm run dev                                              # dev server on :5173, proxying /api/ to the compose API on :8088
npm run build                                            # THE check: tsc -b && vite build (Docker and CI run this)
node scripts/check-theme-tokens.mjs                      # every --t-* token defined in both themes
```

More checks, and what each needs: §21. Deploy (owner runs it): `docs/agents/DEPLOY.md`.

**Rules**

| Rule | Why |
|---|---|
| Every React hook sits above every early `return`. | React error #310 has hit this code three times (§13). |
| Colours are theme tokens only (`--t-*`, `T.*`). Check light and dark. | A literal colour cannot follow the theme (§15, §18). |
| Every dropdown is the themed `<Select>`, never a native `<select>`. | The OS draws native menus and ignores the theme (§8). |
| A customer never sees staff-only data: money, rates, carriers, routing, fleet views. | The API redacts tenant data; the UI must not add it back (§4). |
| Customer pages read `effectiveCustomer`, never `user.customer_id`. Test the admin "View as Customer" path. | The admin user has `customer_id = null`; the owner tests the customer UI this way (§4). |
| Public and customer copy names no cloud provider, carrier, vendor, region or IP, and claims only what is live. | Owner rules for the landing page, Guides and API reference (§7). |
| RCF customers never see UCaaS features. A product appears only for accounts that have it. | No cross-product leakage (§12). |
| Check with `npm run build`, never `tsc --noEmit`. | `tsconfig.json` is a solution file (`"files": []`), so `tsc --noEmit` checks zero files and always passes. |

**Read next**

| Task | Go to |
|---|---|
| Add a page, a route, an API call or a product | §14 |
| Change who can see a page | §3 (routes and guards), §4 (roles), §8 (Sidebar) |
| Change what a page shows | `docker/ui/docs/PAGES.md` |
| Add or restyle a component, a dropdown, a customer picker | `docker/ui/docs/THEMING.md`, `docker/ui/docs/COMPONENTS.md` |
| Lay out a page | `docker/ui/docs/LAYOUT.md` |
| Run the stack locally; products; CI | `docs/agents/LOCAL_DEV.md`, `docs/agents/PRODUCTS.md`, `docs/agents/TESTING.md` |

## How this guide is split

This file holds the rules and the map. The deep reference lives in `docker/ui/docs/`. Every section keeps its number in both places, so a citation such as "`docker/ui/CLAUDE.md` §18.3" resolves in one hop: the stub here names the file, and the file has the same §18.3 heading.

| § | Section | Lives in |
|---|---|---|
| 1–4 | Tech stack · Build, nginx, local dev · Entry points and route table · Auth, roles, guards | this file |
| 5, 6, 9, 10 | API client · State · Types and products catalog · Utilities | `docker/ui/docs/DATA.md` |
| 7, 12, 16, 17, 19 | Pages · Product scope · Voice-quality grades · Visual Voicemail · Visual IVR | `docker/ui/docs/PAGES.md` |
| 8 | Components: layout, Sidebar, primitives, `Select`, SIP ladder, customer pickers | `docker/ui/docs/COMPONENTS.md` |
| 11 | IVR Builder Internals (moved to §19) | this file |
| 13, 14 | React hooks ordering · How to add a page | this file |
| 15, 18 | Design system conventions · Theming (light / dark) | `docker/ui/docs/THEMING.md` |
| 20 | Layout (balanced, compact, expandable) | `docker/ui/docs/LAYOUT.md` |
| 21, 22 | Checks and self-tests · History | this file |

- Do not renumber a section. About 100 code comments cite these numbers. Add new sections at the end.
- Paths that start with `src/`, `scripts/` or `public/` are relative to `docker/ui/app/`. Paths that start with `pages/`, `components/`, `styles/`, `flow/`, `api/`, `types/` or `utils/` are relative to `docker/ui/app/src/`.

---

## 1. Tech Stack

Source: `docker/ui/app/package.json`.

| Concern | Library / Tool |
|---|---|
| Framework | React 19, functional components and hooks only |
| Language | TypeScript 6: `strict`, `noEmit`, `noUnusedLocals`, `noUnusedParameters`, `erasableSyntaxOnly`, `verbatimModuleSyntax` (`tsconfig.app.json`) |
| Bundler | Vite 8 with `@vitejs/plugin-react` |
| Routing | React Router v7 (`react-router-dom`, `BrowserRouter`) |
| Server state | TanStack React Query v5 |
| Styling | Tailwind CSS v4 (`@tailwindcss/vite` plugin), page CSS files in `src/styles/`, inline styles |
| UI primitives | Hand-rolled, no third-party UI library (§8) |
| Icons | `lucide-react`; product icons wrapped in `src/components/icons/ProductIcons.tsx` |
| Flow canvas | `@xyflow/react` 12 (React Flow), `zustand` 5, `nanoid` 5. Visual IVR builder only, in its own lazy chunk (§19) |
| PDF | `@react-pdf/renderer` 4. Reporting's PDF summary only, lazily imported |
| Class merging | `clsx` + `tailwind-merge` through `src/utils/cn.ts` |
| Lint | ESLint 9 flat config (`eslint.config.js`): `typescript-eslint` recommended, `react-hooks`, `react-refresh`, and the no-native-`<select>` rule |

- Path alias: `@/` resolves to `src/` (`vite.config.ts`).
- `class-variance-authority` is in `package.json` but imported nowhere. Variants are hand-rolled.
- There is no JS test runner. Self-tests are plain modules that throw (§21).

---

## 2. Build Process

### Multi-Stage Dockerfile (`docker/ui/Dockerfile`)

| Stage | Base | What happens |
|---|---|---|
| 1. build | `node:20-alpine` | `npm ci`, then `npm run build` (`tsc -b && vite build`). Output in `/app/dist`. A TypeScript error fails the image build. |
| 2. serve | `nginx:alpine` | Removes the stock `default.conf`. Generates a self-signed TLS certificate (10 years, CN `voiceplatform.local`). Copies `nginx-maps.conf` to `conf.d/00-maps.conf`, `nginx.conf` to `conf.d/rcf-ui.conf`, and `dist/` to `/usr/share/nginx/html`. Exposes 80 and 443. |

- The compose files publish the container as host `8080` (HTTP) and `8443` (HTTPS): `docker-compose.services.yml` and `docker-compose.yml`.
- No Homer frontend is built or bundled. SIP traces are a native React page (`TroubleshootingPage`, §7).

### nginx routing (`docker/ui/nginx.conf`)

One `server` block listens on 80 and 443 with no redirect between them. nginx picks the longest matching prefix, so file order does not decide between the `/api/...` rows.

| Path | Goes to | What is behind it today |
|---|---|---|
| `/grafana/` | `grafana:3000` | Grafana on the services VM (SIP dashboards). `X-Frame-Options` is stripped for embedding. Upstream is a variable, so nginx starts when Grafana is down. LIVE. |
| `/ws/verto/` | `http://10.142.0.100:8082/` | Nothing on RCF-V1. A FreeSWITCH `mod_verto` WebSocket for a softphone that is not in this branch. The IP is hardcoded (East SBC-1). |
| `/api/ws/` | `api:8000`, `/api` stripped, WebSocket headers | Nothing on RCF-V1. The API has no WebSocket routes on this branch. |
| `/api/v1/voicemail/` | `api:8000`, `/api` stripped | Visual Voicemail. Unbuffered in both directions (see below). LIVE. |
| `/api/v1/ivr/prompts/` | `api:8000`, `/api` stripped | Visual IVR prompt uploads and audio (see below). LIVE. |
| `/api/sipp/` | `sipp:8001`, rewritten to `/sipp/` | Nothing in `docker-compose.services.yml` or `docker-compose.yml`: there is no `sipp` service. No UI code calls it. |
| `/api/` | `api:8000`, `/api` stripped | Every other API call. Uses `$http_host` so the port is preserved. Timeouts: connect 5 s, read 30 s, send 10 s. LIVE. |
| `/docs`, `/redoc`, `/openapi.json` (exact) | `api:8000` | FastAPI's own docs. These are not the SPA's `/docs/guides` and `/docs/api` pages, which fall through to the SPA. |
| `= /health` | `api:8000/health` | Load-balancer health check, not logged. |
| `/` | `try_files $uri $uri/ /index.html` | The SPA and its static files. |

Rules that must survive any edit:

- **Voicemail audio never touches disk in nginx.** `/api/v1/voicemail/` sets `client_max_body_size 6m`, `client_body_buffer_size 6m`, `proxy_request_buffering off`, `proxy_buffering off`, `proxy_max_temp_file_size 0`. Reason: plaintext audio stays in RAM (voicemail build plan D8).
- **Playback tokens are never logged.** The voicemail and IVR prompt locations use `access_log ... vm_noquery`. That format (`nginx-maps.conf`) logs the request path without the query string, because playback URLs carry `?t=<token>`.
- **IVR prompt uploads need the 3 MB cap.** A 2-minute 8 kHz mono PCM16 WAV is about 1.92 MB, over nginx's 1 MB default (`docs/IVR_INTERFACES.md` §4). The read timeout is 60 s because text-to-speech renders take a few seconds.
- **The API serves routes at the root, not under `/api`.** `docker/api/src/main.py` mounts each router at both `/<name>` and `/v1/<name>`. The UI calls `/api/<name>`; nginx strips `/api`.

### Local development

- `npm run dev` serves `http://localhost:5173` and proxies `/api/` to `http://localhost:8088`, the API from `docker compose up`.
- Another API: `VITE_API_PROXY_TARGET=http://localhost:8000 npm run dev` (for example a bare uvicorn).
- The proxy always strips `/api`, as production nginx does.
- The proxy key is `/api/` with the trailing slash, so the SPA route `/api-dids` is not captured (`vite.config.ts`).
- Full detail: `docs/agents/LOCAL_DEV.md` → "UI dev server".

---

## 3. App Entry Points

### `src/main.tsx`

Provider nesting, outermost first:

```
StrictMode
  ThemeProvider           (light / dark, §18)
    QueryClientProvider   (TanStack React Query)
      ToastProvider       (global toasts)
        App               (BrowserRouter > AuthProvider > Routes)
```

Global CSS, in import order:

| Order | File | Carries |
|---|---|---|
| 1 | `src/index.css` | Tailwind, `@theme`, brand tokens, base rules, the daylight console primitives and their `--dl-*` palette (§18.5) |
| 2 | `src/styles/theme.css` | The `--t-*` theme tokens |
| 3 | `src/styles/app-shell.css` | Canvas, sidebar, collapse tab, theme toggle |
| 4 | `src/styles/layout-kit.css` | The layout kit (§20) |
| 5 | `src/styles/select.css` | The `Select` dropdown. Last on purpose (§8) |

- `App` is imported before these sheets, so CSS of eagerly imported pages loads first and loses ties (§20.8).
- `index.html` has a small inline script that sets the theme before first paint (§18.1).
- QueryClient defaults: queries `staleTime: 30_000`, up to 2 retries, no retry on a 4xx. Mutations never retry.

### `src/App.tsx` — Route Map

`AuthProvider` sits inside `BrowserRouter` so it can call `useNavigate`.

**Guards used below** (all in `src/components/auth/`):

| Guard | Lets through | Everyone else |
|---|---|---|
| none | anyone | |
| `RequireAuth` | a signed-in user (any role) | `/` with `state.from`; a full-page spinner while the token is validated |
| `RequireSupportOrAdmin` | `isAdmin` or `isSupport`. An admin in "View as Customer" is not `isAdmin` | `/` |
| `RequireReportingAccess` | `canSeeReporting(user)`: role `admin`, or `user` / `readonly` on an `rcf`, `trunk` or `hybrid` account | `/` |
| in-page | a check inside the page component, listed per row | |

`/` forwards a signed-in user to `productHome()` (§4), so a redirect to `/` lands on the user's own home.

**Routes inside `AppLayout`** (sidebar + content column)

| Path | Page component | Guard today | Sidebar entry (who sees it) | API modules |
|---|---|---|---|---|
| `/` | `pages/DashboardPage.tsx` (public landing) | none. Signed-in users are redirected to `productHome` | Brand lockup | `api/onboarding.ts`, `api/auth.ts` (sign-in) |
| `/dashboard` | `pages/dashboard/AccountDashboard.tsx` | `RequireAuth`. In-page: support and logins with no account go to `productHome` | **Dashboard**: admin; every non-support user with an `effectiveCustomer` | `api/account.ts`, `api/cdrs.ts`, `api/customers.ts`, `api/didInventory.ts`, `api/rcf.ts`, `api/reports.ts`, `api/voicemail.ts` (summary) |
| `/rcf` | `pages/RcfPage.tsx` | `RequireAuth`. No role check in the page: a viewer without an `effectiveCustomer` gets the console, and the API scopes the data | **Products › RCF**: admin; accounts of type `rcf` or `hybrid` | `api/rcf.ts`, `api/cdrs.ts`, `api/didInventory.ts`, `api/customers.ts`, `api/reports.ts` |
| `/api-dids` | `pages/ApiDidsPage.tsx` | `RequireAuth`. Retired: renders `ProductHomeRedirect` while `API_CALLING_ENABLED` is false | none while the flag is false | none while retired |
| `/trunks` | `pages/TrunksPage.tsx` | `RequireAuth`. In-page: `account_type` `trunk` or `hybrid`, or role `admin`; others see "SIP Trunking isn't part of your plan" | **Coming Soon › SIP Trunking**: a link for admin and `trunk` / `hybrid` accounts, a dead row for other customers | `api/trunks.ts` |
| `/voicemail` | `pages/VisualVoicemailPage.tsx` (lazy) | `RequireAuth`. In-page: support goes to `productHome` | **Products › Visual Voicemail** for admin and accounts with voicemail on; otherwise **Coming Soon › Visual Voicemail** | `api/voicemail.ts`, `api/customers.ts` |
| `/reporting` | `pages/reporting/ReportingPage.tsx` (lazy) | `RequireAuth` + `RequireReportingAccess` | **Insights › Reporting**: same rule as the guard | `api/reports.ts`, `api/customers.ts` |
| `/docs/guides/:product?` | `pages/docs/GuidesPage.tsx` | `RequireAuth` | **Coming Soon › Guides**: every non-support user | none |
| `/docs/api/:product?` | `pages/docs/ApiDocsPage.tsx` | `RequireAuth` | **Coming Soon › API Reference**: every non-support user | none |
| `/call-quality` | `pages/calls/CallsPage.tsx` | `RequireAuth` only. The page hides cost and fleet UI unless `isAdmin` or `isSupport` | **Administration › Support › Call Quality**: role `readonly` only | `api/cdrs.ts`, `api/customers.ts`, `api/trunks.ts`, `api/stir.ts` |
| `/cdrs` | `pages/calls/CallsPage.tsx` | `RequireAuth` + `RequireSupportOrAdmin` | **Calls & Quality**: admin (under Administration › Support) and support (under Support) | same as `/call-quality` |
| `/my-account` | `pages/MyAccountPage.tsx` | `RequireAuth` | The user card in the sidebar footer: everyone | `api/account.ts`, `api/customers.ts`, `api/rcf.ts`, `api/reports.ts`, `api/trunks.ts`, `api/apiDids.ts` (only while the flag is true); `PUT /auth/me` through `api/client.ts` |

**Full-screen routes outside `AppLayout`** (each renders its own `Sidebar`)

| Path | Page component | Guard today | Sidebar entry (who sees it) | API modules |
|---|---|---|---|---|
| `/troubleshooting` | `pages/TroubleshootingPage.tsx` | `RequireAuth` only. No role check in the route or the page. The API requires support or admin on `/homer/*` | **Troubleshooting**: admin and support | `api/homer.ts` |
| `/ivr`, `/ivr/flows/:id` (route `ivr/*`) | `pages/IvrPage.tsx` (lazy); the builder is a second lazy chunk, `flow/FlowBuilderRoute.tsx` | `RequireAuth`. In-page: support goes to `productHome` | **Products › IVR** for admin and accounts with IVR on; otherwise **Coming Soon › IVR** | `api/ivr.ts`, `api/customers.ts` |

**Redirects**

| From | To |
|---|---|
| `/login` | `/` |
| `/documentation` | `/docs/guides` |
| `/docs/rcf` | `/docs/guides/rcf` |
| `/docs/integration` | `/docs/api` |
| `/account` | `/my-account` |
| `/admin/platform/cdrs` | `/cdrs` |
| anything else | `/` |

**Staff scope in the URL** (admin in normal view)

| Page | No `?customer` | `?customer=all` | `?customer=<id>` |
|---|---|---|---|
| `/dashboard` | All customers (the default) | All customers | that customer |
| `/rcf`, `/voicemail`, `/reporting`, `/ivr` | a "Select a customer" prompt; nothing loads | every customer | that customer |
| `/cdrs` | no customer filter | not used | pre-selects the Customer filter |

**Facts that bite**

- The landing page is public. Sign-in is the sidebar form (`SidebarLoginForm` in `Sidebar.tsx`) or the landing `pages/landing/SignInModal.tsx`. `pages/LoginPage.tsx` is imported nowhere.
- `RequireAdmin.tsx` exists but no route or component uses it. Do not document a route as admin-only because the file exists.
- A route guard is a convenience. The API is the security boundary: it scopes and redacts by role (§4).

---

## 4. Authentication Flow

### Roles

`User.role` is `'admin' | 'user' | 'readonly' | 'support'` (`src/types/auth.ts`). `User.account_type` is `'rcf' | 'api' | 'trunk' | 'hybrid' | 'ucaas' | null`.

| Viewer | Flags from `useAuth()` | Signed-in home (`productHome`) | Sidebar | Can change data |
|---|---|---|---|---|
| **admin** (normal view) | `isAdmin`, `isActualAdmin`; `effectiveCustomer` null | `/dashboard` (All customers) | Dashboard · Products (RCF, Visual Voicemail, IVR, always) · Insights (Reporting) · Administration › Support (Calls & Quality, Troubleshooting) · Coming Soon (SIP Trunking linked, Guides, API Reference) · "View as Customer" toggle | Yes, staff fields included |
| **admin in "View as Customer"** | `isAdmin` false, `isActualAdmin` true, `customerViewMode` true; `effectiveCustomer` = the picked preview customer, or null until one is picked | `/dashboard` (asks for a preview customer) | The previewed customer's nav, plus the amber banner with the customer picker. Reporting stays (the rule reads the real role). No Administration group | Staff to the API: voicemail and IVR staff controls stay; tenant-only actions (number requests) are hidden |
| **support** | `isSupport` | `/troubleshooting` | One group, "Support": Troubleshooting, Calls & Quality. No Dashboard, Products, Insights or Coming Soon | No. Platform-wide read only |
| **user** (tenant) | `effectiveCustomer` = own account | by account type, below | Dashboard · Products for what the account has · Insights (Reporting) on `rcf` / `trunk` / `hybrid` · Coming Soon | Yes, on its own account |
| **readonly** (tenant) | same as user | same as user | Same as user, plus Administration › Support › Call Quality (`/call-quality`) | No. Same pages, view only |

`productHome()` (`src/utils/productHome.ts`) for tenants: `trunk` → `/trunks`; `api` → `/my-account` (API Calling retired); a login with no customer → `/my-account`; everything else (`rcf`, `hybrid`, `ucaas`, unknown) → `/dashboard`.

Rules that follow from the table:

- **`isAdmin` is false in customer view.** Use `isAdmin` to hide admin UI. Use `isActualAdmin` only where the real role matters (the toggle itself, choosing staff endpoints).
- **Customer pages never read `user.customer_id`.** The admin user has `customer_id = null` and `account_type = null`. Read `effectiveCustomer` (`{ id, name, account_type }`).
- **An admin previewing is still staff to the API.** Customer pages swap self-scoped endpoints for the staff ones (see `pages/dashboard/accountData.ts`).
- **Tenant redaction is the API's job** (`docker/api/src/services/tenant_redaction.py`): no rates, costs, billable seconds, exact durations, routing internals or traffic grade. The UI must not show placeholders or labels for fields a tenant never receives.

### `src/contexts/AuthContext.tsx`

One context owns all auth state, exposed through `useAuth()`.

```typescript
{
  user: User | null
  token: string | null
  isAuthenticated: boolean
  isAdmin: boolean           // role === 'admin' AND not in customer view
  isActualAdmin: boolean     // role === 'admin' regardless of customer view
  isSupport: boolean         // role === 'support'
  customerViewMode: boolean  // admin "View as Customer" (memory only; resets on refresh)
  toggleCustomerView(): void // turning it on navigates to / → productHome → /dashboard
  previewCustomer: EffectiveCustomer | null      // memory only; cleared on logout
  setPreviewCustomer(c): void                    // the sidebar picker sets it
  effectiveCustomer: EffectiveCustomer | null    // tenant → own account; admin in customer view →
                                                 // previewCustomer; admin (normal) / support → null
  isLoading: boolean         // true while a stored token is validated on mount
  login(email, password): Promise<void>
  logout(): void
  refreshUser(): Promise<void>  // re-fetches /auth/me; use after profile edits
}
```

| Step | What happens |
|---|---|
| Bootstrap | Reads `auth_token` from `localStorage`. If present, calls `GET /auth/me`. On 401 it clears the token. `isLoading` turns false either way. |
| Login | Calls `POST /auth/login`, clears the React Query cache, stores the JWT in `localStorage`, sets the user. |
| Logout | Clears `localStorage`, the user, customer view and the preview customer; clears the React Query cache; navigates to `/`. |
| Any 401 | `src/api/client.ts` clears the token and calls `window.location.replace('/')`. |

- **Why login clears the cache:** tenant query keys such as `['my-customer', …]` and `['my-team']` are not customer-scoped. Without the clear, a second login in the same tab was served the previous tenant's data.
- There is no login page. The form is in the sidebar on the public home, and in the landing `SignInModal`.

### Customer preview (admin "View as Customer")

- The toggle is in the sidebar footer, for `isActualAdmin` only.
- The amber banner holds `components/preview/CustomerPreviewPicker.tsx`: the shared `AdminCustomerPicker` without "All customers" (§8). It reads `GET /customers`, key `['customers-dropdown']`.
- **Default pick** (`components/preview/usePreviewCustomers.ts`). Entering customer view with nothing picked, the hook picks one as soon as the customer list loads: the admin's own account if the admin user has a `customer_id`; else the first `rcf` / `hybrid` customer by name; else the first customer in the list. A pick made earlier in the session is kept.
- While no customer is picked (the list is still loading, failed, or is empty), `/dashboard`, `/rcf`, `/voicemail`, `/ivr` and `/reporting` show `pages/dashboard/PreviewPrompt.tsx` (the same picker).
- Customer pages key their view component on `effectiveCustomer.id`. A switch remounts the view, so hook order never changes.

### Guard components (`src/components/auth/`)

- The guards and what each lets through are in the table in §3.
- `RequireAuth.tsx` works as a layout route (`<Outlet />`) or as a wrapper (`children`).
- `productHome` must receive the customer-view-aware `isAdmin`, never `user.role === 'admin'`. Otherwise an admin in customer view loops between `/` and the home.

---

## 5. API Client Layer

- Every call goes through `apiRequest<T>(method, path, body?)` in `src/api/client.ts`. It adds the bearer token, throws `ApiError` (`status`, `message`, `raw`), and on any 401 clears the token and reloads `/`.
- Paths are written as the API mounts them: no `/api`, and no `/v1` except in `api/voicemail.ts` and `api/ivr.ts`.
- One module per API area. There is no `carriers`, `rates`, `sipp` or `sbc` module. `api/documents.ts` and `api/health.ts` are dead code.
- Staff "All customers" on `/reports/*` sends `all_customers=true` and never `customer_id` or `numbers` (the API answers 422).

Full reference (client siblings, the module table, who uses each): `docker/ui/docs/DATA.md` §5.

---

## 6. State Management

- Server data lives in TanStack React Query. Put the customer or scope in the query key. Login and logout clear the whole cache because some tenant keys are not customer-scoped.
- Skip a query with `enabled:`, never with a conditional hook (§13).
- Customer view and the preview customer are never stored; they reset on refresh.
- Browser storage keys: `auth_token`, `crag_theme`, `sidebar_groups_open`, `sidebar_collapsed`, `crag_open:<page>:<section>`.

Full reference (key roots, storage, contexts): `docker/ui/docs/DATA.md` §6.

---

## 7. Pages

- A route entry only picks a view per persona. Each view is its own component, keyed on the customer id or scope.
- Customer pages read `effectiveCustomer`. As staff they call the staff endpoint with `customer_id`.
- Landing, Guides and API Reference copy follows the owner's copy rules: only what is live, and no cloud, carrier, vendor, region, IP, price or staff tool.
- No tenant view shows money, rates, routing or fleet data. Calls & Quality has no charts (owner decision).
- There are no admin pages in this SPA.

Full reference (every page, including "Guides" and "ApiDocsPage"): `docker/ui/docs/PAGES.md` §7.

---

## 8. Components

- **`Select` (all dropdowns):** never a native `<select>`; pass the page's full trigger skin in `className`; inside the IVR builder add the class `nokey`.
- **Admin customer pickers:** every staff picker is `src/components/AdminCustomerPicker.tsx` with "All customers" pinned on top. The "View as Customer" picker never offers it.
- **Sidebar:** group order Dashboard → Products → Insights → Administration → Coming Soon. Pre-launch items go in `COMING_SOON_ITEMS` only.
- Several older primitives in `src/components/ui/` (`Modal`, `Card`, `FormField`, `Table`, `TabBar`, `StatCard`, `Pagination`) and `PageHeader` are imported nowhere. Check them in both themes before use.

Full reference (Sidebar item table, primitives, `Select` contract, SIP ladder, pickers): `docker/ui/docs/COMPONENTS.md` §8.

---

## 9. Types

- Types live in `src/types/`, one file per API area, mirroring the API's shapes. Fields an older API omits are optional.
- `src/config/products.ts` is the one catalog that names a number's product. An unknown product id still renders, so a new `number_routing` arm needs no UI change.

Full reference: `docker/ui/docs/DATA.md` §9.

---

## 10. Utilities

- `src/utils/cn.ts` composes Tailwind classes. `format.ts`, `callDuration.ts` and `phone.ts` format numbers, durations and phone numbers. `productHome.ts` and `reportingAccess.ts` hold the access rules of §4.
- Read a CDR's duration only through `callDuration.ts`: staff rows carry exact seconds, tenant rows whole minutes.

Full reference: `docker/ui/docs/DATA.md` §10.

---

## 11. IVR Builder Internals

Moved to §19 (Visual IVR). The old `@dnd-kit` builder (`IvrBuilderPage`, TwiML XML generation) was deleted when the product shipped; its save dropped every branch and prompt and could not be revived.

---

## 12. RCF-V1 Product Scope

- RCF is LIVE. SIP Trunking and Visual Voicemail are early access. Visual IVR is built and entitled per account. Administration is in TED. UCaaS is not on this branch.
- API Calling is retired with its code kept. Every surface is gated on `API_CALLING_ENABLED` in `src/config/features.ts` (`false`). It mirrors the backend and FreeSWITCH env var; restoring the product means flipping both.
- RCF customers see Dashboard, Products › RCF, Insights › Reporting and Coming Soon. They never see UCaaS, trunk or staff features.

Full reference (surface per product, every API Calling gate): `docker/ui/docs/PAGES.md` §12. Platform-wide product state: `docs/agents/PRODUCTS.md`.

---

## 13. CRITICAL: React Hooks Ordering

**React error #310 ("rendered more hooks than during the previous render") has occurred three times in this codebase, always from the same mistake.**

### The rule

**Every hook call must appear unconditionally at the top of the component function, before any early return, conditional render, or derived value that depends on hooks.**

This is the React rules-of-hooks invariant. Breaking it makes React lose track of hook call order between renders.

### What triggers the bug

```typescript
// WRONG — hook after an early return = #310
function MyComponent({ id }: { id: number | null }) {
  if (!id) return null;
  const [value, setValue] = useState('');
}

// CORRECT — hook first, early return after
function MyComponent({ id }: { id: number | null }) {
  const [value, setValue] = useState('');
  if (!id) return null;
}
```

### Where this has bitten us

- The SoftphoneWidget (on the `Full-System` branch, not in this one) caused #310 three separate times with hooks placed after conditional early returns.
- `Sidebar`, `SidebarLoginForm`, `ComingSoonNavItem` and `Select` each carry a comment marking their hooks block for this reason.

### How pages avoid it by design

- **Persona switches are separate components.** A route entry (`RcfPage`, `AccountDashboard`, `VisualVoicemailPage`, `IvrPage`) only picks which view to render. Each view owns its hooks.
- **Views are keyed** on the customer id or scope (`key={effectiveCustomer.id}`). A switch remounts the view instead of changing which hooks run.

### Checklist when adding hooks to an existing component

1. Scan for any `if (...) return ...` above the hook line.
2. Move the hook above all early returns.
3. If the hook needs the guard value (for example to skip a query), use the `enabled` option, not a conditional hook call:
   ```typescript
   const { data } = useQuery({
     queryKey: ['foo', id],
     queryFn: () => fetchFoo(id!),
     enabled: id !== null,   // the query skips while id is null
   });
   ```
4. Run `npx eslint <files>`. `eslint-plugin-react-hooks` catches most violations statically.

---

## 14. How to Add a New Page

1. **Create the type** in `src/types/yourThing.ts`.

2. **Create the API module** in `src/api/yourThing.ts`: one exported function per call, each `return apiRequest('GET', '/your-things')`. Use the path the API mounts, without `/api`. Normalise list shapes (`docker/ui/docs/DATA.md` §5).

3. **Create the page component** in `src/pages/YourThingPage.tsx`:
   ```typescript
   export function YourThingPage() {
     // ALL hooks unconditionally at the top
     const { data, isLoading, isError } = useQuery({ queryKey: ['your-things'], queryFn: listYourThings });

     // Early returns only after all hooks
     if (isLoading) return <Spinner />;
     if (isError) return <div>Failed to load</div>;

     return <CompactHeader title="Your Things" subtitle="..." />;  // from components/layout/kit
   }
   ```
   - Lay it out with the kit (§20) and colour it with theme tokens only (§15, §18).
   - Every async read needs loading, error and empty states.
   - A customer page reads `effectiveCustomer` and is keyed on its id (§4, §13).

4. **Register the route** in `src/App.tsx`, inside the `<Route element={<RequireAuth />}>` group under `AppLayout`.
   - Staff only: wrap the element in `RequireSupportOrAdmin`.
   - A heavy page: `lazy()` + `<Suspense fallback={<RouteFallback />}>`, like Reporting.
   - A guard only hides the page. The API must enforce the same rule.

5. **Add a nav item** in `src/components/layout/Sidebar.tsx` if the page needs one: `allProductNavItems` (with `accountTypes`) for a live product, the Administration block for a staff tool, `COMING_SOON_ITEMS` for anything pre-launch.

6. **Add the row** to the route table in §3 and the Sidebar table in `docker/ui/docs/COMPONENTS.md` §8.

7. **Check** (CI runs the first on every PR):
   ```bash
   cd docker/ui/app && npm run build        # tsc -b && vite build
   npx eslint src/pages/YourThingPage.tsx   # hooks, native <select>
   node scripts/check-theme-tokens.mjs --literals src/pages/YourThingPage.tsx
   ```
   Not `npx tsc --noEmit`: it type-checks nothing here. `npx tsc -b` alone is the type-check without the Vite bundle.

8. **Look at it** as tenant `user`, tenant `readonly`, admin, and admin in "View as Customer", in both themes, at 1440, 820 and 390 px wide (§20.9).

### Add an API call to an existing page

1. Add the function to the module in `src/api/` and its types in `src/types/` (§5, §9).
2. Call it through `useQuery` / `useMutation` with a key under the page's root (§6). Put the customer or scope in the key.
3. If staff and tenants use different endpoints, branch in the page's data file (pattern: `pages/dashboard/accountData.ts`), not in components.
4. Invalidate the affected roots after a mutation.

### Add a product

1. **Numbers appear by themselves** once the API's `number_routing` view has the product's arm (checklist: `docker/api/src/CLAUDE.md` → Customer numbers). Add an entry to `src/config/products.ts` for proper words.
2. **Route:** a lazy route in `src/App.tsx`. The route entry branches by persona: tenant, admin preview (`PreviewPrompt` until picked), admin console (prompt-first with `AdminCustomerPicker`, §8), support → `productHome`. Copy `pages/VisualVoicemailPage.tsx`.
3. **Sidebar:** a per-account-type product goes in `allProductNavItems` with `accountTypes`. A per-account entitlement follows the voicemail / IVR pattern: a summary query, a nav item added to Products when `enabled`, and a linked Coming Soon row until then.
4. **Dashboard:** the header switcher (`pages/dashboard/products.ts`) and quick actions (`pages/dashboard/quickActions.tsx`).
5. **Icon:** `src/components/icons/ProductIcons.tsx`.
6. **Customer docs:** a Guides tab or API reference section only for what a tenant can use today (copy rules in §7).
7. **`productHome`** only if an account type should land on the new page.

---

## 15. Design System Conventions

- Colour, borders, shadows and glow are theme tokens only: `var(--t-*)` in CSS, `T.*` / `TONE.*` / `CHART.*` from `src/styles/theme.ts` in TSX.
- No hex, `rgb()` or Tailwind palette colours in new or touched code. Alpha variants use `color-mix()` or `tMix()`.
- Load-bearing responsive layout is hand-written container queries, not Tailwind `md:*`.

Full reference: `docker/ui/docs/THEMING.md` §15.

---

## 16. Voice-Quality Grades — ONE owner (`pages/calls/quality.ts`)

- Every grade, threshold and grade colour comes from `src/pages/calls/quality.ts`. Never hard-code a MOS, R or loss threshold in a component.
- One-way audio (`no_rtp`) is a red "One-way", never a score. `no_media` is ungraded, never "One-way".
- No averages of MOS, loss or jitter. Shares and percentiles only.

Full reference: `docker/ui/docs/PAGES.md` §16.

---

## 17. Visual Voicemail (`/voicemail`, encrypted voicemail v1)

- Nothing mints a playback token until Play (minting marks the message read). Tokens live 120 s.
- Transcripts live under their own query root. A general voicemail invalidate must never refetch them: each fetch is a KMS decrypt and an audit row.
- Transcription settings are admin-only. Greeting uploads are raw `audio/wav`, never multipart.
- Copy promises only what ships: no transcript search, notifications, voicemail API or prices.

Full reference: `docker/ui/docs/PAGES.md` §17.

---

## 18. Theming (light / dark)

- Two themes on `<html data-theme>`. Every token is defined for both in `src/styles/theme.css` and listed in `THEME_TOKENS` (`src/styles/theme.ts`). `node scripts/check-theme-tokens.mjs` must pass.
- §18.3 holds the twelve numbered rules for page authors. The most cited: rule 5 (paint SVG through `style` or `currentColor`) and rule 8 (the Reporting PDF and any file or canvas output get hex, never `var()`).
- The landing page is always dark. `data-force-theme` pins a subtree to one theme.
- Sub-sections 18.1–18.8 keep their numbers in the reference file.

Full reference: `docker/ui/docs/THEMING.md` §18.

---

## 19. Visual IVR (`/ivr`)

- The server compiles the flow and gates publish. The browser edits the graph and sends only that; its own compile is a mirror for instant feedback, never sent.
- All graph edits go through the store's `commit()`. One edge per exit, nothing into Start, no cycles.
- Staff pass `customer_id` on every IVR route except the admin overview.
- The Flow assistant never publishes, and the UI never names a model or vendor.

Full reference (files, personas, page layout, builder, Flow assistant, checks): `docker/ui/docs/PAGES.md` §19.

---

## 20. Layout — balanced, compact, expandable

- Header in one row; cards side by side are one height; a card body caps at ~440px or 8 rows, then scrolls inside or shows "Show all N".
- A `MasterDetail` page ends with it and is bounded to the first screen.
- Breakpoints are container queries. No horizontal page scroll at 390px.
- Use the kit in `src/components/layout/kit/` (import from the barrel). Sub-sections 20.1–20.9 keep their numbers in the reference file.

Full reference: `docker/ui/docs/LAYOUT.md` §20.

---

## 21. Checks and self-tests

Run everything from `docker/ui/app`. There is no JS test runner; each self-test is a plain module that throws on the first failure.

| Check | Command | Needs | In CI |
|---|---|---|---|
| Type-check + bundle | `npm run build` | `npm ci` | Yes (`ui-build`, Node 20) |
| Type-check only | `npx tsc -b` | `npm ci` | Part of the build |
| Lint | `npx eslint <files>` (or `npm run lint` for everything) | `npm ci` | No |
| Theme tokens in sync | `node scripts/check-theme-tokens.mjs` | Node only | No |
| Colour literals in files | `node scripts/check-theme-tokens.mjs --literals <files>` | Node only | No |
| Voicemail WAV transcoder | `node src/pages/voicemail/audio/wav.assert.ts` | A Node that strips types | No |
| IVR builder suites | `node scripts/run-ivr-tests.mjs` | `npm ci`; a Node that strips types | No |
| SIP ladder layout fixture | `node scripts/run-layout-test.mjs` | `npm ci`. Fails today (1 of 24) | No |
| Grade boundaries, call grouping, ladder column order, ladder fidelity | `npm run dev`, then open the page (table below) and read the browser console | `npm ci`, a browser | No |

What ran on 2026-12-22 (Node 24.22, after `npm ci`, from `docker/ui/app`):

| Command | Result |
|---|---|
| `npm run build` | Passes (one chunk-size warning) |
| `npm run lint` | **Fails: 13 errors, 0 warnings.** None is in code a live page renders (below) |
| `node scripts/check-theme-tokens.mjs` | Passes: 157 tokens, 0 problems |
| `node scripts/run-ivr-tests.mjs` | Passes: 50 + 30 + 140 + 113 checks |
| `node scripts/run-layout-test.mjs` | **Fails: 23 passed, 1 failed** ("rows are in seq order") |
| `node src/pages/voicemail/audio/wav.assert.ts` | Passes: 43 checks |

The 13 lint errors:

| File | Errors | Rule | Note |
|---|---|---|---|
| `docker/ui/app/scripts/sipLadderLayout.fixture.test.ts` | 3 | `no-loss-of-precision` | Nanosecond timestamps in the fixture |
| `src/components/layout/AnimatedGridBackground.tsx` | 9 | react-hooks purity ("Cannot call impure function during render") | Used only by the orphaned `pages/LoginPage.tsx` |
| `src/pages/TrunkCard.tsx:136` | 1 | `react-hooks/rules-of-hooks` (a `useState` called conditionally) | Imported nowhere. Fix it before reviving the file (§13) |

What an agent can run:

- **With Node alone:** the two `check-theme-tokens.mjs` commands.
- **With a type-stripping Node** (Node 24 works; Node 20, which the Docker image and CI use, cannot run `.ts` files directly): `wav.assert.ts`.
- **After `npm ci`:** everything else in the first table. Lint the files you touch with `npx eslint <files>` and add no new errors.
- **Dev-only asserts have no command-line runner in this repo.** They load through a dynamic import guarded by `import.meta.env.DEV`, so they run in the browser under `npm run dev` and are removed from production builds. Their file headers suggest `npx esbuild <file> --bundle --format=cjs | node`, but esbuild is not in `package-lock.json`: that command downloads it from the npm registry, so it needs network access and is not a pinned tool. They were not run for this guide.

| Dev-only assert | Loads when |
|---|---|
| `src/pages/calls/quality.assert.ts` | A CDR detail opens on `/cdrs` or `/call-quality` (`CdrDetailModal.tsx`) |
| `src/pages/troubleshooting/callGrouping.assert.ts` | `/troubleshooting` loads |
| `src/components/sip-ladder/ladderOrder.assert.ts`, `sipLadderFidelity.assert.ts` | The SIP ladder module loads (`SipLadder.tsx`) |

- **There is no visual harness in this repository.** Older notes mention a screenshot harness and its slugs; it was a scratch tool and cannot be run. Check pages by hand with `npm run dev`: both themes; tenant, readonly, admin and admin "View as Customer"; 1440, 820 and 390 px wide.
- **CI runs only `npm ci && npm run build`** for the portal (`.github/workflows/ci.yml`, job `ui-build`).
- **`npm run lint` is not in CI** because it fails on the three files above.
- `docker/ui/app/scripts/sipLadderLayout.fixture.test.ts` replays a real production call (`tests/fixtures/homer_ground_truth_20260610.md`) through `computeLayout`.

---

## 22. History

Each reference file in `docker/ui/docs/` ends with its own dated list. Guide-wide changes:

| Date | Change |
|---|---|
| 2026-07-30 | Testing (SIPp) pages, the carrier modal and multi-carrier Rates removed from the UI. |
| 2026-08-20 | The admin UI tree (`pages/admin/*`) removed. Administration moved to TED. |
| 2026-09-23 | API Calling retired (flag off, code kept). Payments demo removed. |
| 2026-10-15 → 10-27 | Portal refresh, Visual Voicemail, themes, Visual IVR, layout pass, themed `Select`. Details in the reference files. |
| 2026-10-20, 10-25 | nginx: playback tokens no longer logged; `/api/v1/ivr/prompts/` added. |
| Earlier (undated here) | The 3-stage Docker build that bundled the Homer web app (`/homer/`, `/api/v3`) was replaced by the native Troubleshooting page. |
| 2026-12-22 | This guide restructured and split: rules and map here, deep reference in `docker/ui/docs/`. Stale module, type and component lists corrected against the code. |
