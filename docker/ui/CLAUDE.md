# UI Frontend — CLAUDE.md

Complete reference for the React SPA living under `docker/ui/app/`.
Read this before touching any frontend code. The product is **Granite CRAG**
("CRAG" for short) in every string a user can read.

---

## 1. Tech Stack

| Concern | Library / Tool |
|---|---|
| Framework | React 19, functional components + hooks only |
| Language | TypeScript 6, strict mode, `noUnusedLocals/Parameters` |
| Bundler | Vite 8 with `@vitejs/plugin-react` |
| Routing | React Router v7 (`BrowserRouter`) |
| Server state | TanStack React Query v5 |
| Styling | Tailwind CSS v4 (via `@tailwindcss/vite` plugin) + inline styles, colours from the theme tokens only (§15) |
| UI primitives | Hand-rolled components in `src/components/ui/` — no third-party UI library |
| Icons | `lucide-react` (product icons wrapped in `src/components/icons/ProductIcons.tsx`) |
| Flow builder canvas | `@xyflow/react` (React Flow) + `@dagrejs/dagre` (auto-layout) + `zustand`/`zundo` (graph state + undo/redo) + `nanoid` — powers the Call Flow Builder (`src/flow/`) |
| Calendar | `@fullcalendar/*` (read-only calendar views) |
| Softphone | `src/lib/verto.ts` — our own FreeSWITCH mod_verto JSON-RPC client over native `WebSocket` + `RTCPeerConnection` (no SIP.js / JsSIP) |
| Class merging | `clsx` + `tailwind-merge` via `src/utils/cn.ts` |

Path alias: `@/` resolves to `src/` (configured in `vite.config.ts`).

**The build check is `npm run build`** (`tsc -b && vite build`) — the command the
Docker image runs. **Never use `tsc --noEmit`**: `tsconfig.json` is a solution
file (`"files": []` + references), so that command type-checks zero files and
always passes. Lint with `npx eslint src` (0 errors).

---

## 2. Build Process

### Multi-Stage Dockerfile (`docker/ui/Dockerfile`)

**Stage 1 — build** (`node:20-alpine`): `npm ci` then `npm run build`
(`tsc -b && vite build`); output in `/app/dist`. TypeScript errors (including
unused imports) fail the image build.

**Stage 2 — nginx:alpine**
- Generates a self-signed TLS cert at build time (WebRTC `getUserMedia` needs
  HTTPS); ports 80 and 443 both serve the app.
- Copies `nginx-maps.conf` (WebSocket upgrade map) and `nginx.conf`
  (`conf.d/rcf-ui.conf`), then the React `dist/`.
- `entrypoint.sh` templates the conf at container start, then execs nginx.

### nginx routing (`docker/ui/nginx.conf`)

**No address is written in the file.** Two placeholders are filled by
`entrypoint.sh`: `__VERTO_PROXY_TARGET__` from the `VERTO_PROXY_TARGET` env var
(host:port of FreeSWITCH's plain-ws Verto listener; validated as host:port) and
`__NGINX_RESOLVER__` from the container's `/etc/resolv.conf` (override:
`NGINX_RESOLVER`).

| Path | Destination | Notes |
|---|---|---|
| `/grafana/*` | `grafana:3000` | SIP dashboard. Variable upstream, so nginx starts without grafana. |
| `/ws/verto/*` | `http://<VERTO_PROXY_TARGET>/` | mod_verto WebSocket (wss → ws). The ONLY client path to Verto. |
| `/api/ws/*` | `api:8000` with Upgrade headers | chat socket; strips `/api` |
| `/api/*` | `api:8000`, strips `/api` | every REST call, **including `/api/sipp/*`** and the API's own docs: `/api/docs`, `/api/redoc`, `/api/openapi.json` |
| `/health` (exact) | `api:8000/health` | load-balancer check |
| `/*` | React SPA (`try_files … /index.html`) | includes **`/docs`**, the SPA's guides hub |

Two things that are deliberately NOT there:
- **No `/docs`, `/redoc`, `/openapi.json` → API location.** `/docs` is the SPA.
- **No direct `/api/sipp/` → runner location.** The load-test runner is reached
  only through the API (admin-authenticated); a direct route would expose it to
  anyone who can reach the UI.

### Local development

```bash
cd docker/ui/app
npm run dev      # Vite on :5173 — proxies /api → localhost:8000
npm run build    # tsc -b && vite build  ← the type check
npx eslint src   # lint
```

---

## 3. App Entry Points

### `src/main.tsx`

Provider nesting order (outermost first):
```
StrictMode
  ErrorBoundary (root)
    ThemeProvider           (light/dark, §15)
      QueryClientProvider   (TanStack React Query)
        ToastProvider       (global toast notifications)
          App
```
and inside `App.tsx`:
```
BrowserRouter
  AuthProvider              (session, customer view, logout tasks)
    SoftphoneProvider       (Verto softphone — inert unless UCaaS-entitled)
      ChatProvider          (chat list + socket — inert unless UCaaS-entitled)
        Routes
```
`AuthProvider` is inside `BrowserRouter` (it navigates) and inside
`QueryClientProvider` (it clears the cache on login/logout).

QueryClient defaults: `staleTime: 30_000`, retry up to 2× but **never on 4xx**;
mutations never retry.

**StrictMode double-mounts every effect in development.** Anything that opens a
socket or a timer must own it in the effect's closure and ignore late events
from a superseded instance (see `ChatContext` and `VertoClient.start/stop`).

### `src/App.tsx` — Route Map

```
/login                    → redirect to /
── inside AppLayout, PUBLIC (no auth) ──
/                         DashboardPage            (public home; always dark)
/docs                     DocsHubPage              (guides hub)
/docs/rcf | programmable-voice | sip-trunking | unified-communications
     | build-a-bot | toll-free | billing | platform    one guide page each
/documentation, /docs/api, /docs/integration           → redirects into /docs
/docs/ai-agents                                       → /docs/build-a-bot (retired guide)

── inside AppLayout + RequireAuth ──
/rcf                      RcfPage                  RequireProduct(rcfEntitled)
/trunks                   TrunksPage               RequireProduct(trunksEntitled)
/api-dids                 → /programmable-voice
/programmable-voice/*     ProgrammableVoicePage    RequireProduct(programmableVoiceEntitled) — product home (§19);
                          its own nested routes: (index) | numbers | flows | calls | calls/:callSid | recordings | developers
/call-quality             CallQualityPage          RequireProduct(callQualityEntitled)
/billing                  PaymentsPage             RequireProduct(billingEntitled)
/bots, /bots/new, /bots/:id/edit, /bots/:id,
/bots/:id/conversations/:cid (email link)            RequireProduct(botsEntitled) — Build-a-Bot (§16)
/payphone                 PayphonePage             RequireProduct(payphoneEntitled) — admins only (§17)
/account                  AccountPage              (any signed-in user)
/communications, /calendar, /live-calls, /recordings, /queues,
/media-streams, /conferences/live                  RequireProduct(ucaasEntitled)
/admin …                  AdminPage shell          RequireAdmin
/admin/platform …         PlatformManagementPage   RequireAdmin
/admin/payments/control | dashboard                RequireAdmin

── full-screen, OUTSIDE AppLayout (each renders its own Sidebar) ──
/troubleshooting          TroubleshootingPage      RequireAuth → RequireAdmin
/flows                    CallFlowBuilderPage      RequireAuth → RequireAdmin (React.lazy)
/programmable-voice/flows/:flowId   the customer flow builder (§20)   RequireAuth → RequireProduct(programmableVoiceEntitled) (React.lazy)
/chat, /conference, /documents                     RequireAuth → RequireProduct(ucaasEntitled)
/voicemail                VoicemailPage            RequireAuth → RequireProduct(voicemailEntitled)

*                         → redirect to /
```

**Key facts that bite:**
- The home page and every `/docs/*` page are **public**. Public copy never names
  a carrier or a cloud vendor and never claims a product is live that is not.
- There is no login page: the sign-in form is in the sidebar on the home page.
  `RequireAuth` bounces to `/` with `state.from`, which the form honours
  (`components/auth/loginRedirect.ts`).
- Full-screen pages live outside `AppLayout`; putting one inside double-wraps it
  (second sidebar + the content gutters).
- Every product route has a guard, and the guard's predicate is the one the
  Sidebar uses for that product's nav item (§4). Add a route → add both.
- The two canvas builders (`/flows`, `/programmable-voice/flows/:flowId`) are
  `React.lazy` routes: nothing outside them may import `src/flow/**` at run
  time (types only), or the canvas library lands back in the main bundle.

---

## 4. Authentication, Entitlements and Guards

### `src/contexts/AuthContext.tsx` (hook + types in `./useAuth`)

```typescript
{
  user: User | null              // the person signed in (real identity)
  effectiveUser: User | null     // who the app renders FOR (see customer view)
  token: string | null
  isAuthenticated: boolean
  isAdmin: boolean               // role admin AND not in customer view
  isActualAdmin: boolean         // role admin, whatever the view
  customerViewMode: boolean
  viewCustomer: ViewCustomer | null
  enterCustomerView(customer): void   // a customer is REQUIRED
  exitCustomerView(): void
  isLoading: boolean
  login(email, password): Promise<void>
  logout(): void
  addLogoutTask(task): () => void      // work to do BEFORE the token goes
  refreshUser(): Promise<void>
}
```

- **Bootstrap:** a stored `auth_token` is validated with `GET /auth/me`; protected
  routes wait (`isLoading`). A 401 clears it. Session tokens carry `typ:
  "session"`; older tokens are rejected by the API and the user signs in again.
- **Login** stores the JWT and calls **`queryClient.clear()`** first, so nothing
  cached for a previous session is shown to the new account.
- **Logout** runs the registered logout tasks first, while the token still works
  (the softphone stops and sets presence offline), bounded to 2 s; THEN removes
  the token, clears the query cache and navigates to `/`. Never write presence
  (or anything) from an effect cleanup after logout: there is no token left.
- **Customer view** ("View as Customer"): entering it requires picking a
  customer (the sidebar banner's `CustomerViewPicker`, which shares
  `useCustomerOptions` with the page-level `AdminCustomerSelector`). From then on
  `isAdmin` is false and `effectiveUser` is the admin with role `user` and that
  customer's `customer_id`, `account_type`, `ucaas_enabled`, `voicemail_enabled`.
  The nav, the route guards and the pages all key on `effectiveUser`, so the
  admin sees one customer's app and that customer's data. Not persisted: a
  reload returns to the admin view.
  - Pages scope with
    `const customerId = isAdmin ? adminSelectedCustomer : effectiveUser?.customer_id ?? undefined;`
  - Use `user` only for the PERSON (profile, "is this my message", the
    softphone's own registration, the chat socket).
  - Never test `user.role === 'admin'` in a component: use `isAdmin`.
- **An administrator may have a home customer**
  (`docs/ADMIN_HOME_CUSTOMER_CONTRACT.md`): `user.role === 'admin'` with
  `user.customer_id` set. `customer_name`, `account_type` and the product
  flags then describe the home customer, which is only where the
  administrator's own softphone, chat, meetings, calendar, documents and
  voicemail live. Powers come from the role:
  - **Never read `customer_id == null` as "is an administrator"**, and never
    read `customer_id != null` as "is a tenant". Use `isAdmin` /
    `isActualAdmin`.
  - Page scope stays `isAdmin ? adminSelectedCustomer : effectiveUser?.customer_id`:
    an administrator's pages start on "all customers" with or without a home.
  - Personal comms surfaces (the softphone directory, new-conversation
    directory) pass `effectiveUser?.customer_id`, which is the home customer
    for such an administrator and undefined for one without.
  - Customer view replaces the role, the customer and every product flag in
    `effectiveUser`, so nothing of the home customer shows through a preview.
  - Where the customer is shown for the person (sidebar footer, My Account,
    the Users area) an administrator's is labelled "home".

### 401 handling — `src/api/client.ts`

**A 401 means "no valid session" and nothing else.** `handleUnauthorized()`
clears the session and redirects to `/` only when the request **carried a
token** and the path is **not `/auth/login`** (a 401 there is wrong
credentials). A signed-out visitor's 401 is just an error. Every raw `fetch` /
XHR that sends the Bearer token (uploads, blob downloads) calls the same
function. A wrong CURRENT password on `PUT /auth/me` is a 400, not a 401.

### `src/components/auth/entitlements.ts` — the ONE source of predicates

`rcfEntitled`, `trunksEntitled`, `programmableVoiceEntitled`, `ucaasEntitled`,
`voicemailEntitled`, `botsEntitled`, `payphoneEntitled` (administrators only), `billingEntitled`,
`callQualityEntitled` — each
`(user, isAdmin) => boolean`, mirroring the server's product gates (403
`product_not_enabled`; admins exempt, with or without a home customer: every
predicate tests `isAdmin` first, and "tenant" means a non-admin role with a
customer) — and **`canWrite(user)`** (false for
`readonly`). They are called with `effectiveUser` + `isAdmin` by:

- the route guard `<RequireProduct entitled={…}>` (`components/auth/RequireProduct.tsx`),
- the Sidebar (each nav item carries its `entitled` predicate),
- the UCaaS providers (with the REAL `user` + `isActualAdmin`: the socket is the
  person's own), and
- every write control (`canWrite(effectiveUser)` — never `role !== 'readonly'`
  inline).

Do not write an entitlement test anywhere else.

### Guards

- `RequireAuth` — layout route or wrapper; spinner while validating; redirects
  to `/` with `state.from`.
- `RequireAdmin` — `isAdmin` (so customer view cannot open admin pages). Must be
  inside `RequireAuth`.
- `RequireProduct` — see above. Must be inside `RequireAuth`.

### Tokens in URLs

The session JWT is **never** put in a URL. Only two purpose-built, short-lived
tokens are:
- **WebSocket tickets** — `POST /auth/ws-ticket` → `?ticket=` on `/api/ws/chat`
  (60 s, one per connection attempt).
- **Recording playback** — `POST /recordings/{id}/playback-token` → `stream_url`
  (120 s, one recording), minted when Play/Download is clicked
  (`pages/live/recordings/components/RecordingAudio.tsx`). Voicemail playback
  uses the same pattern.

---

## 5. API Client Layer

### `src/api/client.ts` — `apiRequest<T>()`

```typescript
apiRequest<T>(method, path, body?, extraHeaders?): Promise<T>
```

- **Base URL:** `/api` — relative, proxied by nginx (and by Vite in dev).
- **Auth header:** `Authorization: Bearer <auth_token>` when signed in. Helpers:
  `AUTH_TOKEN_KEY`, `getAuthToken()`, `handleUnauthorized()`.
- **204** returns `undefined as T`.
- **Errors:** throws `ApiError` (`status`, `message` extracted from FastAPI's
  `detail` or from the `/v2` envelope `{"error": {"message"}}`, `raw`).
  Callers branch on `err instanceof ApiError && err.status`.
- **`extraHeaders`** is for per-request headers such as the `/v2`
  `Idempotency-Key` (`src/api/pv.ts`).

### Write verbs follow the API, not habit

`PUT /customers/{id}`, `PUT /api-dids/{did}` (addressed by the **number**, e.g.
`+16175551234`, URL-encoded — not the row id), `PUT /chat/messages/{id}`,
`PUT /trunks/{id}`, `PUT /bots/{id}`. Carriers, rates, tiers, LCO decks and toll-free
numbers are `PATCH`. Check the router before adding a call.

### Normalisation pattern

List endpoints may return a plain array or `{ items, total }`; the API modules
normalise to `{ items, total }`.

### API modules (`src/api/`)

| Module | Notes |
|---|---|
| `auth.ts` | login, me, the administrator user routes (`listUsers(customerId?)`, `getUser`, `createUser`, `updateUser`, `deleteUser`) with **`userRouteError()`** for their error shape (§18), **`getWsTicket`** |
| `customers.ts` | CRUD (`PUT` update) |
| `tiers.ts` | tier CRUD + per-customer tiers: `getCustomerTier` → `{ trunk_tier, api_tier }`, `assignCustomerTier(id, 'trunk'\|'api', tierId)`, `removeCustomerTier(id, type)` |
| `rcf.ts`, `trunks.ts`, `apiDids.ts` | product CRUD (trunks: IPs, DIDs, delete). `apiDids.ts` is the legacy `/api-dids` client, used only by the admin customer page and the Call Flow Builder |
| `pv.ts` | Programmable Voice (§19): every route of the public `/v2` API, each response read field by field into `types/pv.ts`; `pvErrorCode()` / `pvRequestId()` read the error envelope |
| `didInventory.ts` | inventory, `requestDid(did, productType, notes?)` — a requested number is `reserved` ("Pending approval") until an admin assigns it; `requestDidRelease(did)` — a customer's release REQUEST (the number keeps working, shows "Release requested"); `unassignDid` is admin-only |
| `cdrs.ts`, `lco.ts`, `rates.ts`, `carriers.ts`, `sbc.ts`, `homer.ts`, `tollFree.ts`, `onboarding.ts` | admin / reporting |
| `bots.ts` | Build-a-Bot (§16): every `/bots` route of the contract, normalising each response |
| `sipp.ts` | `getSippStatus` (`{ configured }`), presets, run |
| `payphone.ts` | Payphone (§17): `GET /payphone/status` and the proxied `/payphone/demo/*` routes; `payphoneErrorCode()` reads the body's `error` code |
| `payments.ts` | billing reads + the simulated payment rails; **`getPaymentsStatus`** (`{ demo_mode, can_mutate }`) |
| `webrtc.ts`, `extensions.ts`, `presence.ts` | softphone credentials, directory, presence |
| `chat.ts` | conversations, messages, `editMessage(id, content)`, `uploadFile(conversationId, file, messageId?)` |
| `conference.ts`, `conferencesLive.ts`, `liveCalls.ts`, `queues.ts`, `mediaStreams.ts`, `recordings.ts` | UCaaS voice operations |

**Secrets the API does not hand out** — never build UI that expects them:
- No GET returns a voicemail PIN or a softphone (SIP) password. A new
  extension's PIN comes back once (`initial_voicemail_pin` on create /
  auto-provision) and is shown once (`CustomerUcaasSection`). The SIP password
  is only ever replaced (`POST /extensions/{id}/rotate-sip-password`, admin).
- A conference's `pin` / `moderator_pin` go only to its creator, moderators and
  admins; everyone else gets `has_pin` / `has_moderator_pin`. Use
  `conferenceHasPin()` / `pinDisplay()` (`pages/conference/helpers.ts`), and
  send a PIN on update only when the user edited it.
- A number that is `reserved` cannot be used by any product: voicemail's
  number claim answers 409 `number_pending_approval` (an outcome, not an
  error); other products answer 409 with a sentence to show as-is.
| `voicemail.ts`, `documents.ts`, `calendar.ts` | UCaaS / voicemail surfaces |
| `callFlows.ts`, `ivr.ts` | Call Flow Builder (+ legacy IVR import) |

---

## 6. State Management

### Server state — TanStack React Query

All remote data lives in React Query: `useQuery` for reads, `useMutation` for
writes, `invalidateQueries` after a write. Conditional queries use `enabled:`
(never a conditional hook, §13). The cache is cleared on login and logout, and
customer-scoped queries are dropped when customer view is entered or left.

### Client state

- Form state: local `useState`.
- Call Flow Builder graph: `zustand` + `zundo` (`src/flow/store/flowStore.ts`).
- Sidebar group open/close: `localStorage` `sidebar_groups_open`; collapse:
  `sidebar_collapsed`; theme: `crag_theme`.

### Contexts (`src/contexts/`)

Each provider lives in `XContext.tsx`; its context object, value type and hook
live in `useX.ts` (so component files export only components).

| Context | Purpose |
|---|---|
| `AuthContext` / `useAuth` | Session, roles, customer view, logout tasks (§4) |
| `SoftphoneContext` / `useSoftphone` | The Verto softphone (below) |
| `ChatContext` / `useChat` | Conversation list, unread counts, the chat socket (below) |
| `ThemeContext` | Light/dark theme (§15) |
| `components/ui/ToastContext` / `useToast` | Toasts |

### The softphone (`SoftphoneContext` + `src/lib/verto.ts`)

- **Inert unless `ucaasEntitled(user, isActualAdmin)`:** no credentials request,
  no socket, no microphone prompt, no presence writes.
- `phoneLine` (`pending | ready | none | unavailable`) keeps WHY there are no
  credentials: `none` is the API's 404, a chat-only user (`api/webrtc.ts`
  `getPhoneLine`).
- Credentials come from `GET /webrtc/credentials` (`login`, `password` — the
  extension's SIP password, never the voicemail PIN — `ws_url`, `ice_servers`).
  They are never logged; `verto.ts` logs no login, number, name or SDP.
- `VertoClient.start()` connects, logs in and **stays connected**: one reconnect
  path, capped backoff (1 → 30 s) with no attempt limit, an immediate retry on
  `online` / tab focus, and a reconnect after ANY close (1000 included). Only
  `stop()` ends it (logout task / provider cleanup). A refused login refetches
  the credentials before the next attempt.
- **One call at a time.** While a call that has not ended exists, a second
  inbound invite is answered busy (`USER_BUSY`) and never replaces `activeCall`.
  `incomingCall` is cleared when that call is answered or ends.
- `makeCall()` and `answerCall()` **never reject**: on failure the client has
  stopped the tracks and closed the peer, the context has rolled its state back
  and shown a toast, and the promise resolves `null` / `false`. `makeCall`
  resolves the new call's id.
- **Audio:** ONE remote-audio sink, a detached `<audio>` owned by `VertoClient`.
  The selected speaker is applied to it with `setSinkId`; the selected
  microphone is requested with `deviceId: { exact }`. Components render no
  `<audio>` for call audio, and `localVideoStream` / `remoteVideoStream` are for
  **muted** `<video>` only — a second sink plays the far end twice.

- **Add a person (three-way calling):** `components/softphone/ActiveCall.tsx`
  shows **Add** on a connected two-party call; `AddPersonPanel` picks a
  colleague (reachable people first) or a typed extension and calls
  `api/softphoneCalls.ts`. The request stays open while their phone rings; the
  call is untouched unless they answer. State is in
  `components/softphone/callConference.ts`:
  - `useCallConference(activeCall)` — one shared query of
    `GET /softphone/calls/{id}/conference` (2.5 s in a conference, 8 s on a
    two-party call so the OTHER party's softphone notices too), refetched at
    once on the push below. The member list only ever comes from the API.
  - push: `VertoClient.onCallConference` (mod_conference's private
    `channelPvtData` notice) → the provider dispatches the window event
    `CALL_CONFERENCE_EVENT` and toasts "This call is now a conference call."
    once, on every softphone but the one that added the person.
  - `useAddPersonStore` (zustand) holds the invitation in progress outside
    the tree, so "Calling …" survives collapsing the panel.
  - In a conference, Hold is `PUT …/conference/me {held}` (the media server
    stops my audio both ways; nothing is played to the others) and Mute also
    reports itself so the others' list shows it; the keypad is hidden.
    Hang up = leave; the call ends for the last person left.

### Chat (`ChatContext`)

- Inert unless UCaaS-entitled. Loads conversations, then opens `/api/ws/chat`
  with a fresh **ticket per attempt**; capped exponential backoff 1 → 30 s;
  stops on close code `4003` (not entitled); on `4001` fetches a new ticket.
- The socket, its timers and the attempt counter live in the effect's closure
  (StrictMode-safe: a superseded socket's late `onclose` does nothing).
- Events are re-dispatched on `window` for the open thread
  (`CHAT_WINDOW_EVENTS` in `types/chat.ts`): new / edited / deleted message and
  `resync` after a reconnect. A message for an unknown conversation reloads the
  list.

---

## 7. Pages

Each page is a thin composition file in `src/pages/`; its hooks, styles and
presentational components live in a folder of the same name
(`pages/rcf/`, `pages/trunks/`, …).

### Public
- **`DashboardPage`** (`/`) — the public home: the Granite CRAG lockup
  (`dashboard/components/Hero.tsx`, `/crag-mark.webp|png`), product grid and the
  `HaArchitectureViz` diagram. Always dark.
- **`pages/docs/`** — `DocsHubPage` plus one guide per product, driven by
  `docs/guides/registry.ts` (also the Sidebar's Documentation group).

### Customer products
- **`RcfPage`** (`/rcf`) — numbers (cards or table, inline `forward_to`), call
  activity, and number management: request a number (→ "Pending approval"),
  release one.
- **`TrunksPage`** (`/trunks`) — trunks, auth IPs, DIDs, stats.
- **`ProgrammableVoicePage`** (`/programmable-voice`) — the product home (§19):
  overview, numbers, calls with the call page, recordings, developers.
- **`PaymentsPage`** (`/billing`) — "Demo — simulated payments". Balance,
  ledger, invoices and usage for everyone; add-funds, cards, auto-recharge and
  the machine-payment simulators only when `GET /payments/status` says
  `can_mutate`.
- **`CallQualityPage`** (`/call-quality`) — the customer's own calls (admins:
  platform-wide, with a customer filter). Customers never see carrier, traffic
  grade, rate or cost; the API withholds them and the page does not render them.
- **`VoicemailPage`** (`/voicemail`) — the Visual Voicemail product.
- **`AccountPage`** (`/account`) — profile and password (`PUT /auth/me`).

### UCaaS
`CommunicationsPage`, `ChatPage`, `ConferencePage` (+ `components/conference/ConferenceRoom`,
which is "joined" only for the call id its own Join created), `CalendarPage`,
`DocumentsPage`, and Voice Operations: `LiveCallsPage`, `RecordingsPage`,
`QueuesPage`, `MediaStreamsPage`, `LiveConferencesPage` (`pages/live/`).

### Admin (`RequireAdmin`)
- **`AdminPage`** shell (`/admin`): onboarding, customers, customer 360
  (`CustomerAccountPage` — per-product sections, `CustomerEditForm` with the
  trunk and API CPS tiers, and that customer's users), customer trunks, and the
  **Users** tab (§18).
- **`PlatformManagementPage`** shell (`/admin/platform`): carriers, CDRs, rates,
  tiers, SIPp testing (shows "not configured" from `GET /sipp/status`), DID
  inventory, toll-free, least-cost outbound (`/admin/platform/ai-agents` now
  redirects to `/bots`: the AI Voice Agents page was retired).
- **Payments demo**: `/admin/payments/control`, `/admin/payments/dashboard`.
- **`TroubleshootingPage`** (`/troubleshooting`) — native SIP-trace search
  (`POST /homer/search`) with the `<SipLadder>` diagram. Admin only.
- **`CallFlowBuilderPage`** (`/flows`) — §11. Admin only.

---

## 8. Components

### Layout (`src/components/layout/`)

- **`AppLayout`** — the production shell: themed canvas, fixed `Sidebar` with its
  collapse tab, full-width content with fluid gutters, a per-route error
  boundary, and the `SoftphoneWidget` overlay.
- **`Sidebar`** — brand lockup, then (signed out) the sign-in form, access
  request form and Documentation; (signed in) Products, Voice Operations,
  Insights (customers: Call Quality), Documentation, Administration (admins
  only), the customer-view control and the user footer. Every item is shown by
  its `entitled` predicate (§4). All hooks are at the top of the component.
- **`CustomerViewPicker`** — the customer Select in the customer-view banner.
- **`PageHeader`**, **`ThemeToggle`**, **`SidebarCollapse`**, **`kit/`** (the
  production layout kit), **`AccessRequestForm`**, **`HaArchitectureViz`**.

### UI primitives (`src/components/ui/`)

`Button`, `Badge`, `Card`, `Modal`, `Pagination`, `Spinner`, `StatCard`,
`TabBar`, `Table`, **`Select`** (THE dropdown — themed, searchable; use it
instead of a native `<select>` in new code), `FormField`, and the toast files
(`useToast()` → `{ toast, toastOk, toastErr }`).

### Softphone hub (`src/components/softphone/`, `styles/softphone.css`)

`SoftphoneWidget` is a launcher pill that opens a phone-style screen for the
whole unified-communications suite. It renders no `<audio>` (§6).

- **Layout:** status header (name, extension + registration, own presence
  with a quick switch, Minimize; also the drag handle) → the return-to-call
  bar when relevant → one screen → the bottom tab bar. Tabs, in order:
  **Contacts** (where the phone opens), **Chat**, **Pad**, **History**,
  **Settings**. The phone is about 384 x 690, clamped to the viewport
  (`widgetGeometry.ts`); the launcher snaps to a side edge.
- **Calls and tabs:** a call that starts or rings takes the screen by itself
  (`ActiveCallView`). Choosing a tab during a call "browses": the call
  continues and `InCallBar` on top returns to it in one tap. This is one piece
  of state, `browsingCallId`; a new call has another id, so it takes the
  screen again with no effect. An incoming call (`IncomingCallScreen`) covers
  everything, tab bar included.
- **Who sees it:** nothing without the UCaaS entitlement (unless a call is
  up). `useSoftphone().phoneLine` says why there are no credentials: `none`
  (the API's 404: a chat-only user) still gets the hub with Contacts, Chat
  and a "No phone line" state on Pad / History; `unavailable` (403, errors)
  stays hidden.
- **Chat tab** (`ChatTab`): the Chat page's own `ConversationList`,
  `MessageThread` (`renderHeader` + `compact`), bubbles and composer on the
  same `ChatContext`. Never a second chat implementation or socket. Message
  from a contact row reopens the direct conversation or creates one.
- **Badges:** chat unread (`useChat().totalUnread`), voicemail
  (`unreadVoicemailCount`), missed calls not looked at yet (`hubData.ts`:
  the shared `useCallHistory` query + a per-user "seen" time in
  localStorage). Shortcuts (`HubShortcuts`) link only to pages the account
  is entitled to (the `entitlements.ts` predicates).
- **Files:** `PhoneHeader`, `PhoneTabBar` (WAI-ARIA tablist, arrow keys),
  `CallScreens` (incoming + return bar), `ActiveCall`, `AddPersonPanel`,
  `ContactList`, `ChatTab`, `DialPad`, `CallHistory`, `SettingsTab`,
  `DeviceSelector`, `HubParts` (Avatar, EmptyState, HubShortcuts),
  `PresenceIndicator`, `hubData.ts`, `widgetGeometry.ts`, `callConference.ts`.
- **Styling:** classes only (`sp-*` in `styles/softphone.css`, device tokens
  `--t-phone-*`). ONE hover language: add `sp-hl` to every interactive
  element (`sp-hl--solid` on filled buttons, `sp-row` for list rows): azure
  tint + border, lifted shadow, focus ring, pressed state; hover sits behind
  `@media (hover: hover)`. No JS hover state, no inline colours.
- All of `SoftphoneWidgetInner`'s hooks are above its early returns (§13).

### Chat (`src/components/chat/`), Conference (`src/components/conference/`)

`MessageThread` keeps its own message list and listens for the
`CHAT_WINDOW_EVENTS`. `ConferenceRoom` = lobby (camera/mic preview; the chosen
microphone, and "mic off" / "camera off", are carried into the call) + the
meeting.

**The meeting room shows ONE picture.** The media server composites every
camera into one canvas and sends that single stream to everyone
(`docker/freeswitch` conference profile `video`, mux mode), so
`remoteVideoStream` IS the whole meeting. Rules:
- Never put `remoteVideoStream` in more than one element, and never build
  per-person tiles from it. Who is in the picture comes from the live status
  (`LiveMember.on_canvas`); everybody else is listed in the strip under it.
- The picture is sized by `useContainedSize` to the largest box of the
  stream's own aspect ratio that fits between the header, the strip and the
  control bar (ResizeObserver). `object-fit: contain`, never `cover`; the
  overlay never scrolls.
- Mirror ONLY the viewer's own camera preview (`SelfView`, CSS). Never a
  shared screen, never the meeting picture.
- **Everyone once, the viewer included.** The picture is the same for
  everybody, so the viewer's own camera is in it. `SelfView` is rendered only
  while the viewer is NOT in the picture (`selfMember.on_canvas !== true`:
  camera off, or somebody else's screen fills it). Never show it next to a
  picture that already contains the viewer.
- **The sharer never sees the picture.** While `sharingScreen`, the stage is
  `SharingNotice` (no `<video>` at all): the picture IS their screen, and
  drawing it on that screen repeats it inside itself without end.
  `getDisplayMedia` is called with `selfBrowserSurface: 'exclude'`.
- **Room size:** `MEETING_MAX_MEMBERS` (`types/conference.ts`, 50) is the
  same number as the API's and the media server's. The lobby reads
  `is_full` / `max_members` from the live status and does not dial into a
  full room.
- A meeting call asks the camera for 640x360 at 15 fps (`MEETING_CAMERA` in
  `lib/verto.ts`): a tile is never larger than that once two people are in
  the room. One-to-one video calls keep HD.
- `VertoClient` answers `verto.attach` (the media server offering back a call
  after a reconnect) with `verto.bye`: the client never resumes a call, and
  the orphan would stay in its meeting until the server's detach timeout.
- The viewer's own microphone / camera / screen share: the browser first (the
  track), then `controlSelf()` → `POST /conferences/{id}/me` with the call's
  id. Muting is silent and changes nothing else. `muteMember` / `kickMember`
  are for moderators acting on OTHER participants
  (`ConferenceLiveStatus.viewer_is_moderator`; the server refuses the rest).
- `makeCall(dial, { video, meeting: true })`: `meeting` gives the remote video
  its own media-stream id (`separateVideoSync` in `lib/verto.ts`) so the
  browser does not lip-sync the room's mixed audio to the composited picture.
- `ConferencePage` does not render `SoftphoneWidget` while the user is in the
  meeting (it would cover the video; the room has its own controls).
- The softphone's actions (`muteCall`, …) are new functions every second (the
  call's duration tick). In an effect or a polling callback read them through
  a ref (`actionsRef` in `ConferenceRoom`), or the effect restarts each second.

### Other

- `components/glass/` — the old glass kit, now a thin adapter over the theme
  tokens (§15).
- `components/sip-ladder/` — the SIP ladder diagram used by Troubleshooting.
- `components/errors/` — `ErrorBoundary`, `RouteErrorBoundary`, fallbacks.
- `components/payments/` — `DemoBadge`, the shared payments query family.
- `AdminCustomerSelector` + `useCustomerOptions` — the admin "which customer?"
  dropdown on product pages, and the shared customer-list query.

---

## 9. Types

All types live in `src/types/`. They map 1:1 to FastAPI Pydantic schemas.

| File | Key types |
|---|---|
| `auth.ts` | `User`, `LoginResponse`, `PortalUser` (a user as the administrator routes return it), `UserRole`, `UserStatus`, `UserCreate`, `UserUpdate`, `UserDeleted` |
| `customer.ts` | `Customer`, `AccountType`, `CustomerStatus`, `TrafficGrade` |
| `rcf.ts` | `RcfEntry`, `RcfCreate`, `RcfUpdate` |
| `trunk.ts` | `Trunk`, `TrunkIp`, `TrunkDid`, `TrunkStats`, `CallPathPackage`, `TrunkCreate` |
| `apiDid.ts` | `ApiDid`, `ApiDidCreate`, `ApiDidUpdate` |
| `carrier.ts` | `Carrier`, `CarrierCreate`, `CarrierUpdate`, `CarrierTestResult`, `CarrierTransport`, `CarrierAuthType` |
| `cdr.ts` | `Cdr` (with full RTP/quality fields), `CdrSearchParams`, `CdrSearchResult`, `ProductType`, `CallDirection` |
| `rate.ts` | `Rate`, `RateCreate`, `RateUpdate`, `RatesResponse`, `MarginsData`, `CdrSummaryRow`, `CdrSummaryResponse` |
| `ivr.ts` | `IvrNode`, `IvrFlow`, `IvrFlowListItem`, `IvrFlowSave`, `IvrVerbType` |
| `tier.ts` | `Tier`, `TierType`, `CustomerTiers` (`{ trunk_tier, api_tier }`), `CustomerTierType` |
| `documents.ts` | `SharedDocument`, `DocumentFolder`, `DocumentStats`, `DocumentListResult`, `UploadProgress` |
| `sipp.ts` | `SippPreset`, `SippRunConfig`, `SippRunResponse`, `SippResults`, `SippVerdict`, `SippStatus` |
| `softphone.ts` | `ActiveCall`, `CallState`, `SoftphoneConnectionState`, `WebRTCCredentials`, `Extension`, `PresenceStatus` |
| `chat.ts` | `Conversation`, `Message`, `Attachment`, `ChatEvent`, `CHAT_WINDOW_EVENTS` (the thread's live-update events) |
| `recording.ts`, `conference.ts`, `voicemail.ts`, `calendar.ts`, `payments.ts`, `lco.ts`, `tollFree.ts`, `bots.ts`, `queue.ts`, `liveCall.ts`, `mediaStream.ts`, `callFlow.ts` | One file per product surface |
| `pv.ts` | Programmable Voice as the portal holds it (camelCase, read from `/v2` by `api/pv.ts`): `PvAccount`, `PvCall`, `PvCallEvent`, `PvNumber`, `PvApiKey`, `PvSigningSecret`, `PvDelivery`, `PvRecording`, `PvUsage` |
| `didInventory.ts` | `DidStatus`, `DidInventoryItem`, `DidStats`, `DidAssignRequest`, `DidInventoryListParams`, `DidInventoryListResponse`, `DidAvailableParams` |
| `onboarding.ts` | `OnboardingStatus`, `OnboardingRequest`, `DIDConfigEntry`, `OnboardingSubmitPayload`, `ApprovePayload`, `ApproveResponse` |

**`User.account_type`** controls what the authenticated user sees in the sidebar
and on their pages. It is a nullable union: `'rcf' | 'api' | 'trunk' | 'hybrid' | 'ucaas' | null`.

**`User.role`**: `'admin' | 'user' | 'readonly'`. `readonly` is a customer
user who may open every page their customer has but change nothing: the server
answers 403 to every write (`require_writer`), and the UI hides write controls
with `canWrite()` (§4). It is NOT a staff role and sees no admin tools.

---

## 10. Utilities

### `src/utils/cn.ts`
```typescript
cn(...inputs: ClassValue[]): string
```
`clsx` + `tailwind-merge`. Use this everywhere Tailwind classes are conditionally
composed so conflicting utilities are resolved correctly.

### `src/utils/format.ts`
- `fmt(phone)` — formats E.164 / 10-digit US numbers as `+1 (XXX) XXX-XXXX`
- `fmtMoney(amount, decimals?)` — USD with `Intl.NumberFormat`
- `fmtRate(ratePerMin)` — `$0.0124/min`, trims trailing zeros
- `fmtDuration(seconds)` — `"2m 30s"` or `"45s"`
- `escHtml(str)` — HTML-escapes for innerHTML interop (prefer JSX escaping instead)

### `src/utils/csv.ts`
- `exportCdrsCsv(cdrs)` — serialises CDR array to CSV and triggers a browser
  download via `URL.createObjectURL`. Admin CDR page only (it includes cost
  and carrier columns, which customers never receive).

### `src/utils/safeUrl.ts`
- `httpsUrl(value)` — the value as an absolute `https:` URL, or null. EVERY
  URL that comes from outside the app (a calendar provider's event link, a
  meeting join URL) goes through it before it becomes an `href`: React does
  not block `javascript:` URLs.

---

## 11. Call Flow Builder Internals (`src/flow/`)

The Universal Call Flow Builder is a React Flow node-graph editor at `/flows`
(`CallFlowBuilderPage`, admin-only). One product-agnostic graph drives every
product; per-product compilers emit each backend's native artifact. The legacy
`@dnd-kit` IVR tree builder (`src/pages/ivr/`) was **removed** — this is the single
flow/IVR editor.

### Architecture

```
CallFlowBuilderPage → FlowBuilderShell
  ├─ FlowToolbar          (product selector, Save/Publish, Simulate, History, Import IVR)
  ├─ NodePalette          (product-filtered node source — model/palette.ts)
  ├─ CallFlowCanvas       (@xyflow/react canvas; node renderers in canvas/nodes/)
  ├─ NodeConfigPanel      (selected-node editor — config/)
  └─ ValidationPanel      (per-product validation — validation/)
state: store/flowStore.ts (zustand + zundo undo/redo, loadDoc/serialize)
```

### Core model — `CallFlowDoc` (`model/types.ts`)

One portable JSON document is the source of truth: a flat `{ nodes[], edges[] }`
graph (Twilio-Studio style) plus an `entry` binding and `product` kind. Node
`config` is a discriminated union (`NodeConfig`) keyed by node type. `model/
defaults.ts` seeds new nodes; `model/palette.ts` exports `PALETTE_BY_PRODUCT` (the
allowed node set per product — this is how RCF stays simple: its palette only
exposes customer-allowed capabilities).

### Canvas (`canvas/`)

Custom React Flow node renderers in `canvas/nodes/`: `EntryFlowNode` (the call
entry point), `StepNode` (linear verbs: say/play/dial/record/…), `MenuNode`
(per-digit handles for IVR menus), `BranchNode` (schedule/condition with
in/out + match/nomatch source handles), and `GenericFlowNode` (fallback).
`canvas/handles.ts` + `nodeTypes.ts` register handle ids and node-type map.

### Compilers (`compile/`)

Each product has a pure `compile()` (`compile/{ivr,rcf,trunk,ucaas}.ts`,
dispatched by `compile/registry.ts`, shared types in `compile/types.ts`) that
turns the `CallFlowDoc` into the backend's native artifact written to the sink on
publish. Several are **dual-mode**: a simple flat shape when the graph is trivial,
or a rich rules/plan shape otherwise (RCF, trunk). `compile/fromLegacyIvr.ts` is
the **reverse** compiler: it converts a legacy `ivr_flows.flow_config` nested tree
back into a `CallFlowDoc` graph (with `@dagrejs/dagre` top-down auto-layout) for
the toolbar's **Import IVR** action — the source `ivr_flows` row is never mutated.

### Store (`store/flowStore.ts`)

`zustand` store wrapped in `zundo` temporal middleware: holds nodes/edges +
selection, exposes graph mutations, undo/redo, and `loadDoc()` (used by both an
existing-flow load and the legacy importer). `store/serialize.ts` converts between
the React Flow runtime graph and the persisted `CallFlowDoc`.

### Shared with the customer flow builder (§20)

`CallFlowCanvas` and `store/flowStore.ts` are also used by the Programmable
Voice flow builder. What is shared, and must stay true for both:

- `CallFlowCanvas` takes optional props — `nodeTypes` (block renderers),
  `createNode` (what a palette drop makes), `readOnly`, `focusNode` — and
  with none of them behaves as the admin builder always has. It follows the
  app theme (`colorMode={theme}`); nothing in `src/flow/**` hard-codes a
  colour.
- The start (`entry`) block cannot be deleted: the store drops `remove`
  changes for it and `removeNode` ignores it.
- A few config arms in `model/types.ts` have optional fields marked
  "Programmable Voice flows only" (`menu.repeat`, `schedule.windows`,
  `condition.numbers`, `ringGroup.callerId/record/announceRecording`,
  `record.prompt/voice`). The admin compilers never read them.
- The store is ONE module-level singleton. The customer builder loads it on
  mount and puts it back to an empty draft on unmount.

### Toolbar actions (`toolbar/`)

- **Save / Publish** — `callFlows.ts` create/update then `publishFlow`; publish
  compiles + writes the sink + (for DID-bound products) repoints the DID.
- **FlowSimulateModal** — `POST /call-flows/{id}/simulate` with a test caller-id /
  timestamp; renders `{ product, result, trace }` (the backend reuses the real
  schedule/caller matchers, so the dry-run matches live routing).
- **FlowHistoryModal** — lists published versions (`listFlowVersions`), views a
  snapshot (`getFlowVersion`), and restores one as a new draft (`restoreFlowVersion`,
  no sink write until re-published).
- **Import IVR** — lists legacy flows via `ivr.ts`, converts the chosen one through
  `fromLegacyIvr.ts`, and `loadDoc`s it as an unsaved draft.

---

## 12. Product Scope on This Branch

This is the **unified (sandbox / staging)** branch: it carries every product
page. It is not the production (`RCF-V1`) UI, which ships a smaller set.

- **RCF, SIP Trunks, Programmable Voice** — customer pages with real CRUD.
- **UCaaS** — softphone (Verto over `/ws/verto/`), chat, meetings, calendar,
  documents, voice operations.
- **Voicemail** — its own product (`voicemail_enabled`), also available to UCaaS.
- **Billing & Payments** — a DEMO: simulated providers, no real money. Always
  labelled "Demo — simulated payments".
- **Admin suite** — customers, trunks, CDRs, rates, tiers, carriers, SIPp, DID
  inventory, toll-free, least-cost outbound, payments demo,
  troubleshooting, the Call Flow Builder.

A product a customer is not entitled to is absent from their nav AND refused by
its route guard AND refused by the server. An `rcf`-only customer sees RCF,
Billing, Call Quality, the guides and their account — nothing else.

---

## 13. CRITICAL: React Hooks Ordering

**React error #310 ("rendered more hooks than during the previous render") has
occurred three times in this codebase, always from the same mistake.**

### The rule

**Every hook call must appear unconditionally at the top of the component function,
before any early returns, conditional renders, or derived values that depend on hooks.**

```typescript
// WRONG — useState after an early return
function MyComponent({ id }: { id: number | null }) {
  if (!id) return null;          // <-- early return
  const [value, setValue] = useState(''); // <-- hook after return = #310
}

// CORRECT
function MyComponent({ id }: { id: number | null }) {
  const [value, setValue] = useState(''); // hook first
  if (!id) return null;                   // early return after hooks
}
```

### Where this has bitten us

`SoftphoneWidget` (`components/softphone/SoftphoneWidget.tsx`) caused #310 three
times: it returns `null` for accounts without UCaaS and for users with no
extension, and hooks were added below those returns. `Sidebar`, `ConferenceRoom`
and `CustomerViewPicker` have the same shape (many hooks, then an early return).

### Checklist when adding hooks to an existing component

1. Scan for any `if (...) return ...` above the hook line.
2. Move the hook above all early returns.
3. If the hook needs the guard value (e.g., to skip a query), use the `enabled`
   option rather than a conditional hook call:
   ```typescript
   const { data } = useQuery({
     queryKey: ['foo', id],
     queryFn: () => fetchFoo(id!),
     enabled: id !== null,   // query skips if id is null
   });
   ```
4. Run `npx eslint src` — `eslint-plugin-react-hooks` catches most violations.

---

## 14. How to Add a New Page

1. **Types** in `src/types/yourThing.ts`; **API module** in `src/api/yourThing.ts`
   using `apiRequest` (check the router for the verb and the path parameter).

2. **Page** in `src/pages/YourThingPage.tsx` (hooks/styles/components in
   `src/pages/your-thing/`):
   ```typescript
   export function YourThingPage() {
     // ALL hooks unconditionally at the top
     const { effectiveUser, isAdmin } = useAuth();
     const customerId = isAdmin ? undefined : effectiveUser?.customer_id ?? undefined;
     const { data, isLoading, isError } = useQuery({
       queryKey: ['your-things', customerId],
       queryFn: () => listYourThings(customerId),
     });
     const mayWrite = canWrite(effectiveUser);

     // Early returns only after all hooks
     if (isLoading) return <Spinner />;
     if (isError) return <div>Failed to load</div>;
     return <PageHeader title="Your Things" subtitle="..." />;
   }
   ```

3. **Entitlement**: if the page belongs to a product, add (or reuse) a predicate
   in `components/auth/entitlements.ts` that mirrors the server's gate.

4. **Route** in `src/App.tsx` under `RequireAuth`, inside
   `<RequireProduct entitled={yourPredicate}>` (or `RequireAdmin`).

5. **Nav item** in `Sidebar.tsx` with the SAME predicate as `entitled`.

6. **Colours**: theme tokens only (§15). Write controls: `canWrite(effectiveUser)`.

7. **Check**: `npm run build` and `npx eslint src`. Never `tsc --noEmit`.

---

## 15. Design System Conventions

**This UI uses the PRODUCTION (RCF-V1) design system** (ported 2026-12-02):
the same theme tokens, light/dark themes, fonts, app shell, sidebar chrome,
layout kit and `Select`. The authoritative rulebook is production's
`docker/ui/CLAUDE.md` §15, §18 (theming) and §20 (layout) on `RCF-V1`
(`git show origin/RCF-V1:docker/ui/CLAUDE.md`). What matters day to day:

- **Colour = theme tokens only.** Every colour is a `--t-*` custom property
  from `src/styles/theme.css`, defined for light AND dark. CSS:
  `var(--t-text-dim)`. TSX: `T.*` / `TONE.*` / `CHART.*` / `tMix()` from
  `src/styles/theme.ts`. Tailwind arbitrary values:
  `text-[color:var(--t-text-dim)]`. **No hex, `rgb()`/`rgba()` or Tailwind
  palette colours in new or touched code** — they cannot follow the theme.
  `node scripts/check-theme-tokens.mjs` checks the token sets stay in sync.
- **Theme:** `<html data-theme="light|dark">`, stored in localStorage
  `crag_theme`, OS preference when unset (`contexts/ThemeContext.tsx`,
  `components/layout/ThemeToggle.tsx`; the no-flash script is in
  `index.html`). The public home (`/`) is always dark (`data-landing`).
- **Shell:** `components/layout/AppLayout.tsx` + `Sidebar.tsx` use the `sb-*`
  / `app-*` classes in `styles/app-shell.css`. The sidebar's CONTENT is this
  branch's own (every product); the few extra rules are the `sbx-*` classes
  in `styles/unified-extras.css`. Nav accents are production's three:
  azure (products), green (Call Quality), amber (Troubleshooting).
- **The old "glass" kit is now a thin adapter** (`components/glass/`):
  `GLASS.*` values are theme tokens, `GlassPanel`/`GlassCard` render the
  production panel recipe (opaque panel, hairline border, card shadow; no
  blur), `GlassBackground`/`GlassSheen` render nothing, and `hexToRgba()`
  accepts any CSS colour (it emits `color-mix()`). For TEXT use
  `GLASS.accentText` / `successText` / `warningText` / `dangerText` (or
  `textTone()`), never the fill tokens. New code should use `T.*` directly.
- **Primitives:** `components/ui/` Button, Badge, Card, Modal, Pagination,
  Spinner, StatCard, TabBar and Table are production's files. `FormField`
  and the toast files are this branch's (restyled).
- **SVG:** colours in `fill=` / `stroke=` attributes are `var(--t-*)` strings
  (verified to resolve in Chrome); prefer `style` for new code.

**Not at production page parity (by decision, 2026-12-02):** the
public home page and the pages production rebuilt on new APIs (dashboard,
RCF console, Calls & Quality, Reporting, voicemail, IVR, My Account, docs)
are this branch's own pages re-coloured, not production's page layouts;
`HaArchitectureViz` keeps its dark-only palette. The brand is **Granite
CRAG** in every user-visible string.

---

## 16. Build-a-Bot (`/bots`)

Contract: `docs/BUILD_A_BOT_CONTRACT.md` (Part 1 = the API shapes, Part 4 = this
UI). The older three-engine AI Voice Agents admin page, its client and types
were retired; `/admin/platform/ai-agents` and `/docs/ai-agents` redirect.

- **Gate:** `botsEntitled` (`User.bots_enabled`, admins exempt) on the route
  and the Sidebar row; `bots_enabled` also rides customer view
  (`ViewCustomer`). Every page reads `GET /bots/status` first (`StatusGate`):
  product off / not entitled → an explanation; `engine_ready: false` /
  `email_configured: false` / read-only → quiet notices, never blockers. The
  admin switch is the "Build-a-Bot" toggle in `customer-account/AccountActions`.
- **Files:** server shapes ONLY in `src/types/bots.ts` + `src/api/bots.ts`
  (which normalises every response). Pages and parts in `src/pages/bots/`
  (`BotsHomePage`, `BotBuilderPage`, `BotDetailPage`, `hooks.ts`, `values.ts`
  coercers/defaults, `issues.ts` validation-path mapping, `labels.ts`,
  `format.ts` plain-word labels). Styles: `src/styles/bab.css` (`bab-*`, on
  the daylight `dl-*` console; tokens only).
- **Molds are data.** `components/fields/FieldRenderer` renders any B2 field
  from its description (text, long_text, phone, email, choice, yes_no,
  time_zone, hours, holidays, routes, faq_list, collect_fields,
  on_call_roster, nested list). Never hard-code a mold's fields; the summary
  ("What callers will experience") is also built from field TYPES.
- **Builder:** the bot is created when the mold is picked; then
  `useBotDraft` autosaves (debounced `PUT`, localStorage backup restored
  only onto the same server `updated_at`, `beforeunload` guard, read-only
  mode never saves). Step/part live in the URL (`?step=&part=`). Server
  issues (`/validate`, 422 on save/publish) map onto fields by path
  (`answers.<id>[i].<key>`) with "Fix this" links.
- **Try it:** `GET /bots/{id}/test` → `*268<id>`; dialled with
  `useSoftphone().makeCall` only when the softphone is registered AND belongs
  to the bot's customer; otherwise the code and why.
- **Query keys** start `['bots', '<userId>:<viewed customer>']`; mutations
  invalidate `['bots']`.
- **Server rules the UI mirrors** (`services/bots/validation.py`, `store.py`,
  `outbound.py`; constants in `types/bots.ts` `BOT_LIMITS` etc.): the symbols
  `$ { } [ ] | \`` are refused in any text (save-blocking), checked as you
  type; route ids are unique across the whole bot and `on_call` is reserved;
  opening-hours rows close after they open (a 12:00 AM close is stored as
  `24:00`) and may not overlap; After hours / On call get an automatic
  "Urgent" detail (shown locked). A `PUT` refuses only save-blocking codes;
  everything else surfaces from `/validate` (never called for read-only users)
  or `/publish`.
- **State:** binding a number never makes a bot live; publishing (Go live) or
  resuming does, unbinding a live bot returns it to draft. A bot that places
  calls has no number step at all and goes live on publish; its batches can
  be queued only while it is live.

---

## 17. Payphone (`/payphone`)

Contract: `docs/PAYPHONE_TAB_CONTRACT.md`. The x402 payments demo
(`demos/x402`) inside the portal: a software agent pays for phone calls three
ways on the Base Sepolia test network (no real money). The page is a port of
the demo's own page; nothing is imported from `demos/x402/web`.

- **Gate:** `payphoneEntitled` = `isAdmin` (the server's routes are
  `require_admin`), on the route and the Products nav row. In customer view
  the row is gone and the route redirects, like every admin surface. Run
  buttons also need `canWrite(effectiveUser)`.
- **The page talks only to the platform API** (`src/api/payphone.ts`, types in
  `src/types/payphone.ts`) with the normal session. The API proxies the demo
  and holds its admin token; the UI never sees, asks for or stores a token.
- **States:** `GET /payphone/status` first (`usePayphoneStatus`, which keeps
  polling). Not configured → an explanation pointing at
  `demos/x402/DEPLOY.md`; configured but not reachable → a quiet "waiting"
  panel; once the dashboard has opened it stays through an outage, with a
  notice and polling paused. Error sentences: `pages/payphone/errors.ts`
  (409 `busy`, 502 `payphone_unreachable` / `payphone_misconfigured`, 503
  `payphone_not_configured`, network).
- **Polling** (`pages/payphone/hooks.ts`): React Query `refetchInterval` with
  `staleTime: 0` and `retry: false`; it stops while the tab is hidden and
  never overlaps (manual refreshes pass `cancelRefetch: false`). The event
  feed asks only for events after the last id it holds. A run this page
  starts is followed once a second until it ends.
- **Files:** `pages/payphone/PayphonePage.tsx` + `components/` (frame,
  status strip, the three scenario cards, timeline, calls table, rating
  drawer, billing), `format.ts` (money as decimal strings / BigInt, never
  floats), `labels.ts`. Styles: `src/styles/payphone.css` (`pp-*`, on the
  daylight `dl-*` console and the layout kit's `Disclosure`; tokens only).
- **Copy rules:** plain words first; scheme names, the 402 requirement and
  the wire JSON sit behind a disclosure or a "Detail" button. The test-network
  notice is always on screen. `stop_paying_after` is a number of extra blocks
  (0 = only the first block), not seconds. Transaction hashes link to
  `https://sepolia.basescan.org/tx/<hash>` (new tab, `rel="noreferrer"`).

---

## 18. Users (`/admin/customers/users`)

Contract: `docs/PORTAL_USERS_CONTRACT.md` (U1 rules, U2 routes and error
codes). The **Users** tab of Customer Management is the one place for portal
users; a customer's page lists that customer's users and opens the same Add
user form with the customer already chosen.

- **Routes:** `/admin/customers/users` (every user: search by name or email,
  filters for who they are and for the customer, **Add user**) and
  `/admin/customers/users/:userId` (one user and the actions on the account).
  Both render `pages/admin/UserDetailPage.tsx` under `RequireAdmin`, so the
  area is gone in customer view like every admin surface.
- **Files:** `pages/admin/user-detail/` — `hooks.ts` (queries, guards, dialog
  focus, copy), `rules.ts` (the U1 checks + `generatePassword()`),
  `errors.ts` (server error → field), `labels.ts`, and `components/`
  (`UsersPanel`, `UsersTable`, `UserDetailView`, `CustomerUsersSection`,
  `AddUserModal`, `EditUserModal`, `SetPasswordModal`, `ConfirmModal`,
  `PasswordIssued`, `fields.tsx`). Styles: `src/styles/users.css` (`usr-*`,
  tokens only).
- **Plain words, never role names.** `labels.ts` is the one place that turns
  `admin` / `user` / `readonly` into "Platform administrator", "Customer
  user", "Read-only customer user" and their meanings. Choosing Platform
  administrator shows a warning; the two customer kinds are sent with a
  customer.
- **Home customer** (`docs/ADMIN_HOME_CUSTOMER_CONTRACT.md`): a platform
  administrator may have one. `CustomerField` with `home` is the optional
  picker ("No home customer" + every customer, help text `HOME_CUSTOMER_HELP`).
  - Add user: its own state, none by default (the customer of the page when
    opened from a customer's page); `admin` is sent with that id or `null`.
  - Edit user: one customer value for both kinds, so a customer user made an
    administrator keeps their customer as the home unless it is cleared;
    `customer_id` is sent only when it changed (`null` = no home).
  - Shown as "home: <customer>" (`homeLabel`) in the Users table's Customer
    column, beside the kind on the user page and in a customer's Users
    section, which lists the administrators whose home it is. The Users
    page's "Platform administrators" filter is by role; a customer filter
    includes the administrators whose home it is.
  - Extensions: Auto-provision on the customer's page covers every user whose
    `customer_id` is that customer, administrators with that home included.
    "Use my softphone here" (`POST /extensions/staff-extension`) is hidden on
    other customers' pages for an administrator who has a home customer.
- **Passwords never leave component state.** Create and set-password are
  plain awaited calls, NOT `useMutation` (a mutation keeps its variables in
  the mutation cache). The password is never put in a query, the URL,
  storage, a toast or a log. After a save it is shown once
  (`PasswordIssued`) with a copy button; the first attempt to close before it
  was copied only warns. Rule: 6 to 72 characters (the server's bcrypt limit
  is 72 bytes, so `checkPassword` counts UTF-8 bytes); Generate makes 20
  random characters from `crypto.getRandomValues`.
- **Errors:** `userRouteError()` reads `{"detail": {"code", "field"?,
  "message"}}`, a plain-string `detail`, or FastAPI's validation list. A
  field error is shown on its field with the server's sentence and takes the
  focus; anything else is a form-level alert. 409 `user_in_use` on delete
  shows the server's sentence and offers Disable instead.
- **Guards** (`useUserGuards`): on the administrator's own account, and on
  the last active platform administrator, Disable, Delete and the
  who-they-are choice are disabled with the reason on screen. The server
  still enforces both (409 `cannot_change_self` / `last_admin`).
- **Dialogs** use the shared `Modal` with `useDialogFocus(ref)`: focus moves
  to the `[data-autofocus]` control, Tab stays inside, and focus returns to
  the opener on close. `Modal` sets its padding inline (the global `*` reset
  outranks Tailwind's padding utilities) and names the dialog with
  `aria-labelledby`.
- **Query keys** start `['portal-users', …]`; `useRefreshUsers()` invalidates
  them after any change.
- The former user "360" view was removed: it read `GET /search/user/{id}/360`,
  which the API does not have.

---

## 19. Programmable Voice (`/programmable-voice`)

Contract: `docs/PV_FOUNDATION_CONTRACT.md` (K10 = this UI; K1 ids, K3 timeline
events, K6 the `/v2` routes, K7 deliveries). The product home a developer
serves themselves from. The call page is the centre of it: everything about
one call on one screen, live while the call is.

- **Gate:** `programmableVoiceEntitled` (account type `api` / `hybrid`, admins
  exempt) on the route and the Products nav row. Write controls need
  `canWrite(effectiveUser)` (`usePvScope().mayWrite`).
- **The page talks only to the public `/v2` API** with the normal session
  (`src/api/pv.ts`; the browser asks for `/api/v2/...`). Shapes live only in
  `src/types/pv.ts`; every response is read field by field, so a missing field
  shows as "not available". Errors are the `/v2` envelope; `errors.ts` turns a
  code into a sentence and every error box shows the request id.
- **Whose data (`scope.ts`):** a customer's user sends no customer (the API
  scopes the session). A platform administrator picks a customer in the header
  (`?customer=<id>`, carried by every link through `usePvLink()`) and each
  request sends `?customer_id=`; until one is picked the page says so. "View
  as Customer" uses the previewed customer and also sends `?customer_id=`,
  because the session is still the administrator's. Query keys start
  `['pv', <user id>, <customer>]`; the nested `<Routes>` is keyed by customer.
- **Routes** (nested inside the page, tabs are links): `(index)` Overview,
  `numbers`, `flows` (§20), `calls`, `calls/:callSid` (the call page),
  `recordings`, `developers`.
- **Files:** `pages/ProgrammableVoicePage.tsx` + `pages/programmable-voice/`:
  `scope.ts`, `hooks.ts` (queries, polling, `useIdempotencyKeys`),
  `timeline.ts` (pure: events + deliveries → plain-worded steps), `labels.ts`
  (the one place API values become words), `format.ts`, `errors.ts`,
  `recipes.ts` (the signature samples), `shownOnce.ts`, and `components/`
  (`Frame`, `OverviewTab`, `FirstCallPanel`, `NumbersTab`, `NumberModal`,
  `CallsTab`, `CallsTable`, `CallPage`, `CallTimeline`, `CallActions`,
  `CallSide`, `RecordingsTab`, `RecordingPlayer`, `DevelopersTab`,
  `ApiKeysPanel`, `SigningSecretsPanel`, `DeliveriesTable`,
  `DeliveryDetailModal`, `bits`). Styles: `src/styles/pv.css` (`pv-*`, on the
  daylight `dl-*` console; tokens only; container queries on the shell).
- **Secrets never leave component state.** A new API key (`POST /v2/keys`) and
  a new signing secret (`POST /v2/signing-secrets`) are created with plain
  awaited calls, NOT `useMutation`, and shown once (`ShownOnce` +
  `useShownOnce`): never in a query or mutation cache, the URL, storage, a
  toast or a log. The first close before copying only warns.
- **Polling** (`hooks.ts`): a call, its events, deliveries, recordings and
  legs repeat every 2 s while the call is live, every 5 s for three minutes
  after it ends (the price, the last events and the callbacks follow the
  hang-up), then stop; deliveries keep going every 15 s while one is pending.
  Lists follow only while a live call is on screen.
- **Idempotency:** every POST sends an `Idempotency-Key`, except the two that
  return a secret (new key, new signing secret): the API does not keep those
  answers and refuses a repeat with 409 `response_not_stored`. A form keeps its key
  only while a request got no answer at all (`useIdempotencyKeys`), so a retry
  after a network failure cannot act twice, and a corrected form is a new
  request.
- **Timeline** (`timeline.ts`): one step per event; `verb.done` is folded into
  its `verb`; each callback delivery is a step with its result (the API's bare
  `callback` events are left out when the deliveries were read). "Detail"
  shows the protocol fields and the event as recorded; a callback opens its
  delivery (request, answer, every attempt, "Send again").
- **Copy rules:** plain words first (`labels.ts`), protocol values one click
  away. Never promise what the product does not do: emergency calls are "not
  offered"; a price is "worked out when the call ends".
- **Signature recipe** (`recipes.ts`): both samples were run against every
  case of `tests/fixtures/pv_signature_vectors.json`; change them only with
  that file.
- **Live Calls** (`/live-calls`, UCaaS) keeps hang-up, transfer and DTMF
  (`{action, target?, digits?}`); redirecting a call to new instructions
  lives on the Programmable Voice call page.

---

## 20. Programmable Voice flows (`/programmable-voice/flows`)

Contract: `docs/PV_FLOWS_CONTRACT.md` (F2 = the graph, F3 = the routes, F8 =
this UI). A customer builds how a call is handled from blocks, tries it on
their own phone, publishes it, and chooses it on a number. Portal-only: the
routes are under `/v2` but take the session, not an API key.

- **Where it lives:** `pages/programmable-voice/flows/`.
  - `FlowsTab` (+ `NewFlowModal`): the Flows tab, inside `ProgrammableVoicePage`
    (main bundle; imports nothing from `src/flow/**`).
  - `FlowBuilderPage` (default export, `React.lazy` in `App.tsx`): the
    full-screen builder at `/programmable-voice/flows/:flowId`, outside
    `AppLayout` with its own `Sidebar`, like `/flows`. It provides the
    Programmable Voice scope itself (`usePvScopeValue`) and is keyed by
    customer and flow. Below 900 px it shows a notice and the flow as a list.
  - `FlowPalette`, `FlowBlockNode` (the one renderer for every block),
    `BlockSettings`, `FlowIssuesPanel`, `FlowVersionsModal`,
    `FlowTestCallModal`, `useFlowDraft` (autosave), `hooks.ts` (queries).
  - Styles: `src/styles/pv-flow.css` (`pvf-*`, tokens only). Shapes:
    `src/types/pvFlow.ts`; the client is the "Flows" part of `src/api/pv.ts`.
- **The adapter (`graph.ts`) is the only place the canvas model meets the F2
  graph.** Pure functions: `toCanvas(graph)` and `toGraph(nodes, edges,
  viewport)`; the type and handle tables are at the top of the file. A graph
  that goes through both comes back byte-identical (block by block, every
  type). Rules it keeps: the start block is saved with the id `start`; one
  edge per `(source, handle)`; a menu's keys are its connected edges (a key
  switched on but not connected is not saved); nothing the contract does not
  name is ever sent. Change a block's settings → change `types/pvFlow.ts`,
  both directions in `graph.ts`, `checks.ts`, `blocks.ts` and
  `BlockSettings` together.
- **Words (`blocks.ts`) are the one place a block type becomes text:** title,
  one-sentence blurb, icon, exits, summary. Never write in the UI: a carrier
  or cloud vendor name, a cost or margin, routing internals, "TTS", "Gather",
  "DID", "node", "TwiML", a raw id or an internal URL. The product is
  "Programmable Voice"; the things on the canvas are "blocks".
- **Whose flow:** every request goes through `usePvScope().apiCustomer` and
  every query key starts with its `queryRoot` (`flows/hooks.ts`). Nothing
  here calls an admin-only route (no `listCustomers`): the builder has no
  customer picker, so an administrator in customer view, and one who picked
  a customer on the product page (`?customer=` rides the link), both work.
- **Draft and autosave (`useFlowDraft`):** the flow is loaded into the shared
  canvas store in a layout effect and the store is emptied on unmount. A
  change is saved ~1 s later with `PUT /v2/flows/{id}` (only what changed;
  selecting or panning never saves). "Saving… / Saved / Couldn't save" with
  Try again; `beforeunload` guards a reload, and leaving inside the portal
  sends one last save. A read-only sign-in never saves and gets a read-only
  canvas. `flush()` runs before Publish, a test call and a restore.
- **Checks:** `checks.ts` finds the obvious as you type, in the API's own
  issue shape and codes; the API's `issues` (on every save, and the 422
  `flow_invalid` of a publish, read by `pvFlowIssues`) are the authority and
  are merged in. An issue marks its block on the canvas, is listed under
  Checks (choosing it selects and centres the block and focuses the setting),
  and shows under its setting (`settingId(field)`).
- **Publish, versions, test call:** Publish posts and shows what was refused.
  Version history restores a version INTO THE DRAFT (nothing goes live).
  "Call my phone with this flow" places `POST /v2/calls` with `flow_id` +
  `flow_draft: true` and follows the call in the dialog.
- **Elsewhere in the product:** `NumberModal` offers "My server" or "A flow I
  built" (published flows only; `flow_id` and `voice_url` are never sent
  together), `NumbersTab` shows the flow's name, `FirstCallPanel` has "Use a
  flow I built", and the call page / calls table name the flow a call ran
  (`version` 0 = the draft).
- **Guide:** `pages/docs/programmable-voice/FlowsPage.tsx`
  (`/docs/programmable-voice/flows`, public: same copy rules).
