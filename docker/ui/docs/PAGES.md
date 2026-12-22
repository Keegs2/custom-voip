# Portal reference: pages and products

Part of the portal guide (`docker/ui/CLAUDE.md`). Holds §7, §12, §16, §17 and §19.

## Start here

**What it covers**

- §7: every page: who sees what, its files, its data, its layout facts.
- §12: what the portal shows of each product, and the retired API Calling surfaces.
- §16: voice-quality grades (one owner: `src/pages/calls/quality.ts`).
- §17: Visual Voicemail (`/voicemail`).
- §19: Visual IVR (`/ivr`), the flow builder and the Flow assistant.

Routes, guards and roles are not repeated here: `docker/ui/CLAUDE.md` §3 and §4.

**Rules**

| Rule | Why |
|---|---|
| A route entry only picks a view per persona; each view is a separate component keyed on the customer or scope. | A persona or scope switch must remount, never change hook order (§13). |
| Customer pages read `effectiveCustomer`. As staff they call the staff endpoint with `customer_id`. | The admin user has no customer; an admin previewing is still staff to the API. |
| Landing, Guides and API Reference copy follows the owner's copy rules (§7). | Public and customer text must be true and name no vendor, cloud, carrier, region or IP. |
| No money, rates, routing or fleet data on a tenant view. | Tenant redaction. |
| Grade thresholds come only from `quality.ts`. No averages of MOS, loss or jitter. | Python, SQL and Grafana use the same cut points (§16). |
| Voicemail: nothing mints a playback token until Play; transcripts are never refetched by a general invalidate. | Minting marks read; each transcript fetch is a KMS decrypt and an audit row (§17). |
| IVR: the server compiles and gates publish. The browser's compile is a mirror, never sent. | Plan decision D2 (§19). |
| The Flow assistant never publishes and the UI never names a model or vendor. | Owner rule; public repo (§19). |
| Calls & Quality has no charts. | Owner decision. |

**Read next**

| Task | Section |
|---|---|
| Landing page copy or art | §7 `DashboardPage` |
| Dashboard cards, data sources, admin dashboard | §7 `AccountDashboard` |
| RCF numbers, console, Call activity, DID management | §7 `RcfPage` |
| Reporting | §7 `ReportingPage` |
| My Account | §7 `MyAccountPage` |
| SIP trunk page | §7 `TrunksPage` |
| Guides or API Reference content | §7 "Guides", §7 "ApiDocsPage" |
| Calls & Quality table or filters | §7 `CallsPage`, §16 |
| SIP trace search, call grouping | §7 `TroubleshootingPage` |
| What a product shows; API Calling flag | §12 |
| Voicemail | §17 |
| IVR page, builder, assistant | §19 |

**What you can run.** Self-tests for these pages are listed in `docker/ui/CLAUDE.md` §21. There is no visual harness in this repository: check pages with `npm run dev`.

Verified 2026-12-22: the breakpoints, caps, row counts and timings in this file were compared with the page CSS (`src/styles/*.css`) and the constants in the components, and corrected where they differed (History, last row). Two kinds of statement cannot be checked from the repo and are left as the authors wrote them: that a view "fits 1440 × 900" or is "on the first screen", and visual descriptions of the look. Both need a browser.

Section numbers are the ones code comments cite as "`docker/ui/CLAUDE.md` §N". Do not renumber them. The entry guide is `docker/ui/CLAUDE.md`.

Paths that start with `src/`, `scripts/` or `public/` are relative to `docker/ui/app/`. Paths that start with `pages/`, `components/`, `styles/`, `flow/`, `api/`, `types/` or `utils/` are relative to `docker/ui/app/src/`.

---

## 7. Pages

One entry per page: what it shows, to whom, where its data comes from, and the layout facts that are easy to break. Routes and guards: `docker/ui/CLAUDE.md` §3. Roles: §4.

### Customer-facing pages (inside AppLayout)

#### `DashboardPage` (`/`) — the public landing

| What | Detail |
|---|---|
| File | `pages/DashboardPage.tsx`; styles `styles/landing.css` |
| Audience | Signed-out visitors. Signed-in users are redirected to `productHome` |
| API calls | Only the intake form: `POST /onboarding` (`pages/landing/RequestAccessSection.tsx` → `api/onboarding.ts`), and sign-in |
| Structure | One continuous granite canvas. Every section sits on `.landing-grid12` and opens on a hairline + split head |
| Content | Every list (KPIs, pillars, products, capabilities) is data at the top of `DashboardPage.tsx`; the layouts take any count |

**Copy rules (owner).** The copy was fact-checked against the code. Keep it that way.

| Never claim or name | Why |
|---|---|
| AI voice agents | No code exists |
| API Calling | Retired. Nothing on the page reads `API_CALLING_ENABLED` |
| DNS steering | Not built |
| STIR/SHAKEN on "every call" | Signing fails open |
| A "nationwide network" of Granite's own | Not true |
| The cloud provider, any carrier, any PoP city | Owner rule |
| A follow-up SLA | None exists |

| Say it this way | |
|---|---|
| Availability | 99.999% is the availability DESIGN target. The paging SLO is 99.95% |
| Design figures (~10 s SBC failover, up to 8 routes) | Carry a note that they are design figures |
| Products | RCF generally available; SIP Trunking and Visual Voicemail early access |
| TED | Described neutrally: no "AI", no "verifies" |

**Hero**

- The H1 is the CRAG acrostic, one word per line (`ACROSTIC`). Initials are coloured with `::first-letter`, so the DOM text stays plain.
- Each initial has a per-letter `margin-left` in `landing.css` that cancels its side bearing, measured for Archivo 900 at `font-stretch: 104%`. Re-measure if the H1 font, weight or width changes.
- Art: `public/crag-cube.{webp,png}`. Nav and viz: `public/crag-mark.{webp,png}`. Both are transparent cut-outs of `public/crag.png`, which stays for the favicon.
- `index.html` loads Archivo as a variable font (`wdth 62..125`) for the wide wordmarks.
- The tag and proof strip respond to the copy column's width (container `lg-hero-copy`).

**Theme-exempt**

- The landing and its `SignInModal` are dark whatever the user's theme. `<html data-landing>` forces the dark token set while `/` is on screen (§18.1).
- `landing.css` keeps its own `--lg-*` palette.

**Architecture animation** (`components/layout/HaArchitectureViz.tsx`, landing only)

- Models the real inbound path: PSTN → three regions, each a health-checked load balancer → active/standby SBC pair → FS-1 active / FS-2 hot standby → termination routes A/B.
- Four scripted failover scenarios drive the status chip and the numbered timeline: standby SBC lost; region drained by its health check; route lost; active SBC flip (~10 s).
- Generic labels only (copy rules above).
- Below 760px the SVG scrolls sideways inside its frame.

**Intake form** (`pages/landing/RequestAccessSection.tsx`): six numbered groups (`GroupHead`).

#### `AccountDashboard` (`/dashboard`, `pages/dashboard/`)

The account home: everything at a glance, as cards. No money anywhere.

`AccountDashboard.tsx` is only the route entry. Every view is keyed (customer id or `all`), so a scope switch remounts instead of changing hook order.

| Viewer | View |
|---|---|
| Tenant | `AccountDashboardView viewer="tenant"` |
| Admin in customer view | `viewer="preview"` on the preview customer; `PreviewPrompt` until one is picked |
| Admin, normal view | `AdminDashboard` |
| Support, or no account | redirect to `productHome` |

**Files**

| File | Holds |
|---|---|
| `DashboardHeader.tsx` | The granite header band (also used by the admin `/rcf` console) |
| `KpiCards.tsx` | `KpiRow`: the six KPI cards |
| `NumbersCard.tsx` | The numbers table |
| `CallCards.tsx` | Call volume, Call quality, Recent calls, Busiest numbers; `CustomerName` (shared with the admin cards) |
| `AccountCards.tsx` | Team, Number requests, `QuickActionsCard` |
| `quickActions.tsx` | `customerQuickActions`, `adminCustomerActions`, `adminPlatformActions` |
| `AdminDashboard.tsx`, `AdminCards.tsx`, `AdminScopeSelect.tsx` | The admin dashboard |
| `adminLinks.ts` | `parseCustomerParam`, `dashboardHref`, `rcfConsoleHref`, `voicemailConsoleHref`, `callsHref`, `reportingHref`, `READS_CUSTOMER_PARAM` |
| `accountData.ts`, `adminData.ts` | Data hooks (tables below) |
| `products.ts` | The header's product switcher (not the catalog in `config/products.ts`) |
| `styles/account-dashboard.css` | `ad-` classes |

**`DashboardHeader`**

- Left: kicker + amber tag ("Staff preview" / "Staff" / "Support"), name, status word + dot, "Customer since", optional meta.
- Tools row: optional scope dropdown (`AdminScopeSelect`), optional product switcher, a quiet glass secondary action, the azure-glow primary action.
- Product switcher (`products.ts`):
  - RCF is live.
  - SIP Trunking is dimmed "Soon", `aria-disabled`.
  - Visual Voicemail is dimmed "Soon" unless the account has it on. Then `ProductSwitch.links` makes it a plain link to `/voicemail` (admin one-customer view: `/voicemail?customer=ID`). It uses the same `/v1/voicemail/summary` query and cache key as the sidebar. There is no voicemail dashboard panel.
- **Dark in both themes.** The band's frame reads `--t-band-*`. Its two content columns (`.ad-header-id`, `.ad-header-tools`) carry `data-force-theme="dark"`, so every token inside is the dark set on the light theme too. The scope picker's menu follows, because a themed `Select` carries the pin into its portal. Band-only constants are `--adh-*` (§18.5).

**Holistic: every product**

- The numbers card, the Numbers KPI, every call card and the Call activity overlay cover every product on the account (call forwarding, voicemail, SIP trunk, any future product through `config/products.ts`).
- Numbers = `GET /reports/my-numbers` (the Reporting picker's list) merged with the editable `/rcf` entries (`accountData.toNumberRows`).
- Calls = `/cdrs/activity?product_type=all`, and `/cdrs` with no product filter.
- A call-forwarding-only account renders as it always did: header "Forwards to", chips All / Forwarding / Paused, same KPI values.
- Fallback: if my-numbers fails, or an older API answers without `enabled` (`isHolisticNumbers`), the card and KPIs fall back to the `/rcf` entries.
- **Deploy the API first.** An older `/cdrs/activity` reads `product_type=all` literally and returns 0 calls.

**Cards**

| Card | Facts |
|---|---|
| `KpiRow`, account scope | Numbers (every product; with 2+ products the context line is the mix, "3 forwarding · 2 SIP trunk · 2 voicemail") · Forwarding (call forwarding only; "No call forwarding numbers" when none) · Calls 7d · Answered · Sounded good (`quality.ts` tone + word) · Team |
| `KpiRow`, `scope="platform"` | Customers leads; Team is dropped |
| KPI look and links | 3px tone edge, icon chip, 7-day sparklines. `numbersHref`: tenant `/rcf`, admin `/rcf?customer=…`. Call cards open Call activity. Team links My account (tenant, preview) or nothing (admin) |
| `NumbersCard` | A table of 8 `NumberRow`s with search + chips: All · Forwarding · Paused (when there are rcf numbers) · one chip per other product. Column 2 reads "Forwards to" when every row is rcf, else "Where calls go". Footer: "View all N numbers" (rcf only) or "Manage call forwarding" (mixed) → `allHref` |
| `NumbersCard` rows | rcf row → the shared `RowEditor` inline (`isAdmin` = admin fields such as max channels, admin dashboard only). Past the 100-row `/rcf` cap: a read-only row with "Manage in call forwarding". Voicemail row → a link (`ad-row-link`, chevron) to `/voicemail` (admin: `/voicemail?customer=ID`). SIP trunk and other products → plain rows (`ad-row-static`) with catalog words |
| Call volume | Daily answered / missed bars |
| Call quality | Good-share ring + one-way / poor / graded |
| Recent calls | Last 6; outcome + quality words from `pages/rcf/callOutcome.ts`. Optional Customer column through `customerNames`; names are buttons to that customer's dashboard |
| Busiest numbers | Top 5 (`BUSIEST`). Non-forwarding numbers name their product ("Front desk · Voicemail") |
| Team | First 4 (`TEAM_PREVIEW`); every member when it is a follower. Header link optional |
| Number requests | First 4 (`REQUEST_PREVIEW`); every request when it is a follower. Optional footer action; optional customer names |
| `QuickActionsCard` | Renders the list built by `quickActions.tsx` (below) |

A call that voicemail answered reads **Voicemail** (INFO tone, `callOutcome.callStatusInfo`) on the dashboard and in the Call activity table. It counts as answered.

**Quick actions**

| Builder | Actions |
|---|---|
| `customerQuickActions` | Request / Manage numbers → `DidManagement` overlay · Open call activity → `CallActivityTab` overlay (`scope="account"`) · Open voicemail (while voicemail is on) · Download a report · Manage all numbers ("Manage call forwarding" once other products share the account) |
| `adminCustomerActions` | View as this customer · Numbers console · Call activity · Calls & Quality (`/cdrs?customer=ID`) · Reporting (`/reporting?customer=ID`) · Troubleshooting · "Voicemail console" → `voicemailConsoleHref(id)` while voicemail is on. No "Request numbers" |
| `adminPlatformActions` | Numbers console (`/rcf?customer=all`) · Call activity overlay for all customers (`scope="account"`, static "All Numbers") · Calls & Quality · Reporting · Troubleshooting |

**Admin dashboard** (`AdminDashboard.tsx`, admin in normal view)

- Same look. A "Viewing" dropdown in the header: `AdminScopeSelect` = the shared `AdminCustomerPicker` in the band's dark-glass `.ad-scope-select` skin (§8). All customers is pinned on top and is the default; then each call forwarding customer. A deep-linked customer of another type is added.
- Scope is in the URL: `?customer=<id>`; absent = All customers. It pushes history, so Back works. An unknown id shows "We couldn't find customer #id".

| Scope | What shows |
|---|---|
| All customers (`AdminOverview`) | KPIs platform-wide: Customers · Numbers (every product, exact, with the mix) · Forwarding / paused · Calls 7d · Answered · Sounded good (calls of every product) |
| | `CustomersCard`: name / since · type · status · numbers (every product, hover = mix) · paused. A row opens that customer. Search. The admin dashboard shows the first 5 (`preview={5}`; the component default is 8), then "Show all" |
| | Call volume, Call quality, Recent calls (+ Customer column) |
| | Number requests across customers (waiting approval / release pending): the admin's to-dos |
| | `PausedCard`; `InventoryCard` (pool: available · assigned · one line per visible product · waiting · releasing); admin quick actions |
| One customer | `AccountDashboardView viewer="admin"`: the customer cards with admin actions |
| | Header "View as customer": sets `previewCustomer` and turns on customer view, landing on that customer's dashboard as the customer sees it |
| | Header "Manage numbers": the DID management overlay |
| | `RowEditor` admin fields; numbers links → `/rcf?customer=ID`; read-only team |

How other pages read the scope: `/cdrs` reads `?customer=<id>` (pre-selects the Customer filter). `/reporting`, `/voicemail` and `/ivr` read `?customer=all|<id>`; absent = the "Select a customer" prompt. `voicemailConsoleHref('all')` = `/voicemail?customer=all`; the sidebar's plain `/voicemail` lands on the prompt.

**Data: tenant vs staff** (`accountData.ts`)

| Data | Tenant | Staff (admin one-customer view, preview) |
|---|---|---|
| Account | `GET /customers/me` | `GET /customers/{id}`: identity fields only. The admin row carries financials; they are never copied |
| Team | `GET /auth/team` | `GET /search/user/by-customer/{id}` (`is_self` false) |
| Number requests | `GET /numbers/my` | `GET /numbers/inventory?customer_id=` |
| RCF entries, activity (7d), per-number report (7d), recent calls | `GET /rcf`, `/cdrs/activity`, `/reports/numbers`, `/cdrs` | The same, with `customer_id` |
| Every-product numbers | `GET /reports/my-numbers` | The same + `customer_id` |

- Key for the numbers list: `['account-numbers', id, 'staff'|'self']`. Number counts are exact from that list. Only the fallback reads the `/rcf` list (100-row cap → "100+").
- `useWeekActivity(null)` / `useRecentCalls(null)` = every customer.
- All-products feed keys: `['dash-activity','all-products',…]`, `['dash-recent-calls','all-products',…]`.
- `invalidateAccountNumbers(qc)` refreshes `['account-numbers']` + `['reports','my-numbers']`. Voicemail mailbox create / delete / suspend / resume / relabel call it. It is NOT inside `invalidateVoicemail()`.

**Admin data** (`adminData.ts`, admin-only endpoints)

| Data | Endpoint | Notes |
|---|---|---|
| Customers | `GET /customers?limit=500` | Shared key `['customers-dropdown']`; `select` maps to identity fields, no money |
| Platform numbers + per-customer counts | `GET /numbers/owned` | Every product, exact. Key `['admin-dash','owned-numbers']` |
| Fallback for the above (older API) | `GET /numbers/inventory?product_type=rcf&limit=1000` | Statuses on an account; "1,000+" past one page |
| Paused list | `GET /rcf?enabled=false` | Server cap 100 → "+". The per-customer Paused column is exact from `/numbers/owned` |
| Open requests | `GET /numbers/inventory?status=reserved` and `?status=release_requested` | |
| Pool | `GET /numbers/stats` | |

Not available without a backend change: per-customer call counts, and a cross-customer "busiest numbers" (there is no cross-customer per-number or per-customer roll-up).

**Layout (§20)**.

| View | Rows |
|---|---|
| Any | KPIs in ONE row of six (≥ 980px of content). Every grid row is one height |
| Account | Numbers (8 rows; "Show all N" scrolls inside a capped table with sticky heads) beside an `.ad-col` of Call volume (absorbs slack) + Call quality. Recent calls beside Team (`follow`). Busiest · Requests · Quick actions |
| Admin, one customer (seven quick actions) | Recent calls beside Requests + Team (`follow`); then Busiest beside two-column Quick actions. The requests card has no footer button there: the header's "Manage numbers" opens the same overlay |
| Admin, All customers | Customers (first 5, "Show all") + Number requests (`follow`, two columns) beside Volume + Quality. Recent calls beside Paused (`follow`). Inventory (tight rows) beside two-column Quick actions |
| Below 1100px | The columns dissolve (`display: contents`, dense flow) and followers go natural |

Styles: a 12-column card grid (8/4 spans) → 2 columns → 1 column by CONTENT width (container queries). Balanced rows use the kit classes (`.ad-col`, `.lk-follow`, `.ad-tablewrap-cap`). One load-in stagger; reduced motion respected. Colour: theme tokens + the `--ad-*` page tokens (§18.5).

**`RcfPage`** (`/rcf`, `pages/RcfPage.tsx`)

Picks one of three views. They are separate components, so toggling customer view or the preview cannot change hook order.

| Viewer | View |
|---|---|
| `effectiveCustomer` set and not `isAdmin` (tenant, or admin preview) | `pages/rcf/CustomerNumbersPage.tsx`, keyed by customer id |
| Admin in customer view, no preview picked | `PreviewPrompt` |
| Everyone else (admin in normal view, support) | `RcfConsole`, the Administrative Call Forwarding Console |

`GET /rcf` is capped at 100 rows by the server and ignores limit/offset. Both views fetch once, page in the browser, and say so at 100.

Customer view (`CustomerNumbersPage`), layout per §20:

- **Header:** a one-row kit `CompactHeader`.
  - Crumb "Dashboard / <account>", plus an amber "Staff preview" tag for the admin preview.
  - Title "Call forwarding numbers". Subtitle includes "Select a number to change where it rings." (readonly: "…see its settings.").
  - Figures Numbers / Forwarding / Paused. Numbers is the account total past the 100-row cap; the others count the rows listed, and say so in their `title`.
  - Request / Manage / View numbers opens `DidManagement` in `DashboardOverlay`.
- **Board (`RoutingBoard`):** one toolbar row (search · All/Forwarding/Paused chips · sort), the "first 100 of N" notice as a slim info line under it (never hidden), sticky column heads, the rows, the pager pinned at the bottom.
- **Bounded to the first screen** above 480px: the board ends 24px above the bottom (`useViewportFit` → `--lk-md-top`, `.rcfd-board-host` container query) and the rows scroll inside. Search, chips, sort, paging and an open `RowEditor` stay on screen at 100+ numbers. The shell's bottom padding is 24px, so the page itself does not scroll.
- An opened row scrolls itself into view. Paging and filtering return to the top.
- **Phones:** natural height; each route is two lines (destination and week figures share line 2).
- Data: the same `pages/dashboard/accountData.ts` hooks as the dashboard. Styles: `styles/rcf-dashboard.css` (`rcfd-` / `rcfn-`).

Console (`RcfConsole`), in the dashboard's look (`.rcf-scope.ad-scope.rcfc` + `.ad-shell`):

- **Header:** the granite `DashboardHeader` in one row. Left: kicker + Staff/Support tag, title, "Viewing X". Right: the `AdminScopeSelect` dropdown (All customers pinned on top) and "Open dashboard" (→ `/dashboard?customer=…`).
- **Tab rail:** Numbers / Call activity / DID management (WAI-ARIA tabs, arrow keys). It shares its row with the view's figures: Forwards ("100+" at the cap) / Forwarding / Paused (`.rcfc-railrow`, `.rcfc-figures`).
- **Numbers:** a dashboard `Card` whose header row carries the toolbar (search incl. customer, area-code filter, Clear filters).
  - `.ad-table` look: sortable header buttons, sticky, Forwarding/Paused words + dot, a Customer column on All customers.
  - Rows open `RowEditor` with admin fields. Browser paging in the pinned footer.
  - Above 480px the card is bounded to the first screen like the board (`.rcfc-fit`) and its table scrolls inside.
- **Scope is in the URL:** `?customer=all|<id>`. Absent = nothing chosen: the prompt shows and nothing loads. Numbers / Activity / DID state is keyed per scope.
- DID management on All customers asks for one customer.
- `.rcfc .rcf-panel` re-skins the Call activity / DID panels as cards, console only. The shared `.rcf-panel` / `.dl-panel` rule is untouched. Styles: `rcfc-` in `styles/rcf-dashboard.css`.

Shared pieces in `pages/rcf/` (used by the console, the dashboard overlays and the customer page; keep their props and behaviour compatible):

| Component | Facts |
|---|---|
| `CallActivityTab.tsx` | `scope` prop. `'rcf'` (default, the console): `GET /rcf` picker, `product_type=rcf` + `destination`. `'account'` (the dashboard overlay): `numbers` prop picker, any product, `ad-prodtag` on non-forwarding options; `product_type=all` + `number` on the activity feed, no product + `number` on the table; `GET /rcf` disabled through `enabled:`. Query keys carry the scope. |
| `RecentCallsTable.tsx` | The call log. Scrolls inside a 482px cap, about 9 rows, with sticky heads (`.rcf-act-tablecap`); the pager sits under it. |
| `DidManagement.tsx` (`DIDManagementTab`) | My Numbers and Available Numbers show 8 rows, then "Show all N numbers" (`useShowMore`) opens the rest inside a capped scroll with sticky heads (`.rcf-didwrap-cap`). A new filter collapses it. |
| `RowEditor.tsx` | Validates ring timeout 5–120 s, the API's own bounds (`docker/api/src/routers/rcf.py`). `isAdmin` shows admin fields such as max channels. |

**Who may request numbers:** Request (Available Numbers) and Request Release / Cancel Request (My Numbers) render only for the tenant `user` role. Readonly tenants and staff, including an admin in customer view, never see them. The API answers 403 to anyone else.

**`ReportingPage`** (`/reporting`, lazy, `pages/reporting/`)

Design: `docs/CUSTOMER_REPORTING_DESIGN.md`.

Scope:

- **Staff** pick in the header's Customer menu (`AdminCustomerPicker`, §8: reportable accounts, All customers pinned on top). The pick is the URL: `?customer=<id>` or `?customer=all`. Absent = the `AdminScopePrompt` "Select a customer to see their report"; nothing loads.
- The number pick and call-list filters are stored with the scope they were made in. A new customer (picker, Back, a link) starts from "all numbers".
- **An admin in customer view** reports on the sidebar's preview customer: no page picker, the page is keyed on the customer, `PreviewPrompt` until one is picked.
- **Tenants** see their own account.

All customers (`?customer=all`):

- Every `/reports/*` call sends `all_customers=true` and no `customer_id`.
- Crumb "All customers". KPIs, trend and missed reasons are unchanged. The summary sentence reads "All customers together had …".
- The Numbers picker is replaced by "All · pick one customer to filter by number". The API answers 422 to `numbers` there, and `/my-numbers` is not called.
- "Numbers, every customer" and Every call gain a compact Customer column (`CustomerCell`, clipped + tooltip).
- The CSV comes with the server's Customer column. The PDF is titled "All customers – calls" and its numbers table gains a Customer column.

Every product:

- "Your numbers" and the number picker list every product's numbers (`/reports/my-numbers`, `/reports/numbers`).
- The picker tags each option with its product when the list spans more than one.
- The table and PDF sub-line add the product for non-forwarding numbers ("Front desk · Voicemail").
- The call list shows the server's `outcome_label` ("Answered by voicemail"). The glossary explains it.

Layout (§20):

- **Header:** `CompactHeader` in one row. Crumb (the preview customer's name + amber "Staff preview" / "Staff" tag), title, subtitle. The staff Customer picker as `tools` (not while previewing). Downloads **Spreadsheet (CSV)** and **PDF summary** as `actions` (accessible names "Download …"), shown once a customer is in scope.
- **Scope bar (`ReportControls`):** one slim row. Period presets · Numbers picker (label inline) · "Oct 1 – Oct 22, 2026 · New York time" (full zone in the tooltip). Custom dates open From/To inline in the same bar, which then wraps to a second line.
- **Summary | Calls over time:** one `BalancedGrid` row, 1 : 1.6. The summary leads. The chart's `fill` mode takes the row's height (min 190px); its frame is absolutely placed so the SVG never feeds back into the row height.
- **Busiest · Missed · Quality:** three equal columns, one height. Busiest shares its height between day and hour.
- **Your numbers:** 8 rows (`INITIAL_ROWS`), then "Show all N numbers" opens the rest inside a scroll capped at 482px, about 8 rows, with sticky heads (`useShowMore`, `.rpt-tablewrap-cap`).
- **Every call:** filters, the page's rows in a capped scroll (~440px) with sticky heads, one pager under it. A page change scrolls the box to its first row.
- **Words on this page:** a `Disclosure` card, collapsed, key `reporting:glossary`. Every card's "What does this mean?" is a kit `Disclosure variant="bare"` (`Explainer` in `ReportBits.tsx`).
- **Breakpoints** are container queries on `.rpt-body`: both grids stack below 960px of content; the bar's range line drops under the pickers below 900px; everything is full width below 560px.
- At 1440 × 900 the header, bar, summary, chart and the three insight cards' figures are on the first screen.
- The PDF (`ReportPdfDocument.tsx`) renders from data, not from the page, and stays light (§18.3 rule 8).

**`MyAccountPage`** (`/my-account`)

| Part | File |
|---|---|
| Route entry, header, tab rail | `pages/MyAccountPage.tsx` |
| Tabs | `pages/my-account/OverviewTab.tsx`, `TeamTab.tsx`, `ProductsTab.tsx`, `SecurityTab.tsx` |
| Shared parts, formatting, data | `pages/my-account/parts.tsx`, `format.ts`, `myAccountData.ts` |
| Styles | `styles/my-account.css` (`ma-`) on the daylight `dl-*` primitives |

Whose account:

| Viewer | Shows | Endpoints and keys |
|---|---|---|
| Tenant | Its own account | Self-scoped endpoints; keys `['my-customer']`, `['my-billing']`, `['my-team']`, `['my-account-rcf']`, `['my-account-trunks']` |
| Admin in "View as Customer" with a preview picked | That customer, with an amber "Staff preview" tag. "Your Account" is still the admin's own profile | Staff endpoints: `GET /customers/{id}` (identity fields only), counts from `/reports/my-numbers?customer_id` and `/trunks?customer_id`, `/customers/{id}/billing`, the dashboard's `['dash-team', id]`, `/rcf?customer_id`. Keys suffixed with the customer |
| Staff with no customer (admin normal view, support) | "No customer account" with an "Open Your Account" button | |

Layout (§20):

- **Header:** one-row `CompactHeader`: crumb, account name, one figure per product from `counts.numbers` (catalog order) plus SIP trunks. Two per row on a phone.
- **Tab rail:** `dl-tabs` (WAI-ARIA tabs, arrow keys; `.dl-tabs-scroll` below 1024px).
- **Overview:** one balanced row.
  - Account card: identity + tags; Account type · Member since · Account ID in one row; "Products on this account", a line per product with numbers. Call forwarding is always listed; SIP trunks sit on the SIP trunk line; links go to `/rcf` and `/voicemail`.
  - Estimated Monthly Bill: one line per product; the trunk breakdown behind "Line details" (`account:bill-details`); total and the server disclaimer pinned to the card's foot, never collapsed.
- **Users & Access:** active users (8, then "Show all N" in a capped scroll) with an "Inactive users N" expandable row (`account:inactive-users`).
- **Products:** the Remote Call Forwarding table (Number · Forwards to + ring / caller ID / channels · Status) beside SIP Trunks + Voicemail (stacked, the last grows).
  - 6 rows beside other products, 8 alone, then "Show all". "Manage call forwarding →" goes to `/rcf`. Past the cap: "first 100 of N".
  - The API section renders only while `API_CALLING_ENABLED`, tenant only. UCaaS never renders for `rcf` accounts.
- **Your Account:** Profile (facts in one row, display name + Save inline) and "Change Password" as an expandable card (closed every visit; fields + submit in one row). Both call `PUT /auth/me`, then `refreshUser()`.

#### `TrunksPage` (`/trunks`, `pages/TrunksPage.tsx`)

The customer SIP Trunking portal: read + self-serve. Trunk creation and administration are admin-only, in TED.

| What | Detail |
|---|---|
| Gate | `user.account_type` is `trunk` or `hybrid`, or the user is a platform admin (`isActualAdmin`). Everyone else sees "SIP Trunking isn't part of your plan" |
| Preview caveat | The gate reads `user`, not `effectiveCustomer`. An admin in "View as Customer" still sees the admin list, not the preview customer's trunks |
| Who may change | `canManage` is false for roles `readonly` and `support`: they view only |
| Data | `listTrunks({ limit: 200 })` (owner-scoped by the API; admins get every trunk), key `['trunks', { scope: 'portal' }]`. Per trunk: `getTrunkStats` (`['trunk-stats', id]`, polls every 15 s), `getTrunkIps`, `getTrunkDids` |
| Per trunk (`TrunkPanel`) | Live activity tiles (channels in use vs max, answer rate 1 h, calls today, minutes today) · plan summary (CPS tier, call paths) · connection / setup details for the PBX · authorized source IPs (add with IPv4 validation, remove) · its DIDs |
| States | Loading; error + retry; "not provisioned yet" |
| Styles | The daylight `dl-*` primitives + `.dlx-trunks` page tokens in `styles/dl-portal-pages.css` |
| Reached from | The sidebar's Coming Soon group (a link only for admins and `trunk` / `hybrid` accounts). `productHome` sends `trunk` accounts here |

#### `ApiDidsPage` (`/api-dids`, `pages/ApiDidsPage.tsx`)

API Calling showcase. Retired: the page is kept in code, and the route redirects to the user's product home while `API_CALLING_ENABLED` is false.

#### `IvrPage` (`/ivr`, `/ivr/flows/:id`, lazy)

Visual IVR: see §19.

#### `GuidesPage` (`/docs/guides/:product?`, content in `pages/docs/guides/`) — Guides

The CUSTOMER help hub. Staff and admin guides live elsewhere; nothing here may describe staff tools. No API calls; it reads the same for every persona.

**Routes**

| URL | Shows |
|---|---|
| `/docs/guides` | The overview |
| `/docs/guides/rcf`, `/voicemail`, `/ivr` | A product guide |
| Any other slug (incl. the old `trunking`, `calling`) | Redirect to `/docs/guides` |
| `/docs/rcf` | Redirect to `/docs/guides/rcf` |
| `#<task id>` | Deep-links one task: opens it and scrolls to it |

Slugs and content types are in `pages/docs/guides/guideTopics.ts`. The page does not read `GUIDE_PRODUCTS` from `pages/docs/docProducts.ts`.

**Content = files of data**

- `RcfGuide.tsx`, `VoicemailGuide.tsx`, `IvrGuide.tsx`, `OverviewGuide.tsx`: each exports one component over a `ProductGuideContent` constant.
- Helpers in `GuideKit.tsx`: `<Ui>` (an on-screen label, spelled EXACTLY as the app spells it), `<Path>` (`Products › RCF`), `<Steps>`, `<Bullets>`, `<Para>`, `<Note>`, `<Terms>`.
- Styles: `styles/dl-guides.css` (`gd-`, tokens only).

**Copy rules (owner)**

- Describe only what a tenant `user` / `readonly` can see and do today, verified against the code. Each guide's header comment lists its sources.
- Never mention:
  - carrier, cloud or vendor names, regions, IPs, internal components;
  - prices, CPS or other limits not shown to customers;
  - staff pages (troubleshooting, admin console, View as Customer, mailbox suspend / delete / crypto-erase);
  - key or algorithm names. Voicemail is "encrypted at rest"; the in-app Transcription card carries the processing disclosure, and the guide points to it;
  - env flags, migrations, error codes.
- API Calling is not documented (switched off). If ever mentioned: "on our roadmap".
- Reliability: "redundant regions with automatic failover" only.

**Deliberately not documented** (re-check before adding)

| Topic | Reason |
|---|---|
| The RCF editor's "Failover destination" | Stored, but call routing does not use it |
| The IVR Flow assistant | Off unless enabled per account |
| SIP Trunking | Early access; not in the owner's scope for this hub |

**Layout (§20)**.

- `CompactHeader`, then `GuideSwitcher`: one row of four link cards (Overview, RCF, Visual Voicemail, IVR) with `aria-current`; 2 × 2 below ~860px of content. Then the guide.
- A product guide is ONE `BalancedGrid` row (`GuideKit.ProductGuide`): "How to" (tasks as `Disclosure` rows + Expand all) leads; "At a glance" + "Questions & fixes" stack beside it; the FAQ is a `.lk-follow` that scrolls inside.
- The overview is two rows: three product cards, then "Find your way around the sidebar" + "Access & help".
- All three guides fit 1440 × 900 closed.

**Gotcha.** `App.tsx` imports this page statically, so its CSS loads BEFORE `layout-kit.css`. Overrides of kit rules carry the `.gd-scope` prefix (§20.8).

**Docs helpers.** `GuidesPage` and `ApiDocsPage` are static. `Callout` and `CodeBlock` live in `pages/docs/shared.tsx` (used by the API reference). There is no single `DocsPage`.

#### `ApiDocsPage` (`/docs/api/:product?`) — the customer API Reference

Route entry: `pages/docs/ApiDocsPage.tsx`. Body and content: `pages/docs/api/`. Owner's rule: "customers only, accurate to our current status, nothing we don't want customers to know".

**Sections** (`pages/docs/docProducts.ts`: `API_SECTIONS`, `apiSectionHref`)

| URL | Section |
|---|---|
| `/docs/api` | Getting started: base URL, sign-in, roles, errors, conventions, the account endpoints |
| `/docs/api/numbers` | Numbers & call forwarding |
| `/docs/api/calls` | CDRs + Reporting |
| `/docs/api/voicemail` | Visual Voicemail |
| `/docs/api/trunking` | SIP Trunking ("Early access") |
| Old slugs (`apiSectionForLegacySlug`) | `rcf` → numbers, `telemetry` → calls |
| Any other slug, `calling` included | → `/docs/api` |
| `#<entry-id>` | Deep-links an entry: opened and scrolled into view on arrival. A Contents click writes it |

**Truth contract** (header of `pages/docs/api/types.ts`)

- Document ONLY routes a tenant `user` / `readonly` can call today, with the fields a tenant actually gets.
- CDR fields follow the `docker/api/src/services/tenant_redaction.py` allowlist: whole minutes, answer/end to the minute, no money, rating, fraud or routing fields. Examples show documented fields only, and the page says unlisted fields may appear.
- Never document:
  - admin or staff-only routes or fields;
  - ingest, FreeSWITCH, carrier, Homer, SBC, rates, tiers, onboarding or inventory-admin routes;
  - vendor, cloud, region, host, IP or component names; env flags; migration numbers; signing details;
  - rate limits that are not enforced for tenants.
- API Calling (`/v1/calls`) is switched off: mentioned once, as "on our roadmap".
- No IVR section. The `/v1/ivr` routes serve the builder; the product is still rolling out.
- Base URL is the placeholder `https://<your portal host>/api/v1`. Paths are relative to it. curl examples use `$BASE` and `$TOKEN`, defined in Getting started.
- A write that a `readonly` user may not make carries `roles: WRITE_ROLES` → an "Edit access" tag.
- **When an API changes, re-verify the affected `pages/docs/api/sections/*.ts` entry against its router.**

**Content is data**

- `pages/docs/api/sections/{start,numbers,calls,voicemail,trunking}.ts` each export a `SectionDoc`: groups → `TopicDoc` prose blocks or `EndpointDoc` (method, path, title, summary, roles, params, returns + fields, statuses, example).
- They are registered in `sections/index.ts`, which is exhaustive over `ApiSection`.
- Text is plain; a `` `code` `` span renders as inline code (`RichText`).
- Shared status lines, `BASE_URL` and the auth header: `pages/docs/api/common.ts`.

**Layout (§20)** — `pages/docs/api/ApiReference.tsx`.

- `CompactHeader`: crumb Docs / API Reference; stats Endpoints · Token life · Format.
- Section rail: links in `dl-tabs dl-tabs-scroll`. The current tab scrolls into view on phones.
- `MasterDetail` Contents | reference, bounded to the first screen. The shell ends with it: `.dl-shell.dxa-shell { padding-bottom: 24px }`.
- Contents = groups → entries (method chip + task name). A click opens the entry, scrolls it to the top of its pane and focuses its toggle.
- Endpoints are `Disclosure` rows (`EndpointCard.tsx`), collapsed by default. Open: description, "Who can call it", parameters, response fields (first 8 + "Show all N" when a table has more than 10 rows), status codes, then a collapsed, lazily mounted "Example request and response".
- "Expand all / Collapse all" in the pane head. Getting started topics (`TopicSection.tsx`) are always open.
- Below 720px of content the panes stack; Contents is capped at `min(36vh, 300px)`.
- Styles: `pages/docs/api/apiReference.css` (`dxa-`) over the docs `dlx-` primitives. Theme tokens only.
- The page is static, so tenant, readonly, admin and admin "View as Customer" see the same thing. The view is keyed by section: fresh state on a switch.

#### `CallsPage` (`/call-quality` and `/cdrs`, `pages/calls/`) — Calls & Quality

The merged CDR search + voice-quality page. Staff = `isAdmin || isSupport`. Grades: §16.

**No charts.** The Quality Trends section was removed at the owner's request. Do not re-add graphs to this page.

Top to bottom:

| Block | File | Facts |
|---|---|---|
| Header | kit `CompactHeader` | One row: crumb Support/Voice, title, role-aware subtitle |
| Search row | `CallsFilterBar.tsx` | ONE centred flex row (`.cqf-row`, `styles/dl-platform-b.css`); it fits one line at 1440px for staff and wraps into centred rows when narrower, with no fixed breakpoint (fields below). The Call-ID chip and range errors sit on a slim line below, only when present |
| KPI row | `CallsKpiStrip.tsx` | ONE row of equal tiles, staff 8, tenant 7: Calls on page · ASR · Avg duration · Graded calls · Good or better · Poor calls (incl. one-way) · Median call MOS · Cost (staff only). Shares and medians only. Wraps 4-up below ~1040px |
| Records row | `.cq-recordsbar` | ONE slim row: the Records / Summary switch (staff; Summary is tabular and staff-only) with the top pager beside it. Tenants get the pager alone. The pager repeats under the table. The results block is the pagination scroll target |
| Table | `CallsTable.tsx` | Below |
| Detail | `CdrDetailModal.tsx` | Row click opens it. Holds everything moved out of the row: status, per-direction loss, full timestamps |

**Search row fields**

- Order: Customer (staff) · Trunk · Product · Direction · Dest. prefix · Time range · **More** · Search · Export (staff).
- Every dropdown is a themed `Select` wearing `dl-input`.
- Customer = `AdminCustomerPicker`; All customers pinned on top = `customer_id: ''`.
- Trunk, Product, Direction, Time range and Zone are non-searchable `Select`s.
- Product includes Voicemail: always for staff; for others while Visual Voicemail is on (the sidebar's summary key).
- Time range is a select. From / To appear inline only for "Custom range".
- **More** popover (staff): Zone, Rows = Calls / All legs / Carrier legs, Rated only. The button turns blue with a count when any is non-default. A Zone pick inside "More" leaves the popover open.
- `.cqf-field .dl-input.ui-select-trigger` keeps the 10px chevron inset.

**`CallsTable`** fits the content column at 1440 × 900 for staff and tenant (11px cell sides, `.cq-table`).

| Column | Who | Notes |
|---|---|---|
| Time | all | "10-22 15:16:00"; the year only when not the current one. Full stamp in the tooltip |
| Leg | staff | All / Carrier legs modes only |
| Customer | staff | Clipped + title |
| Call | all | Phone-in / phone-out icon (inbound azure, outbound slate; the word for screen readers and in the tooltip) + the product tag |
| From, To | all | NANP without "+1 ". Full number in the tooltip and the modal |
| Duration | all | A red "N/A" pill when not answered (this replaced the old Status column) |
| Quality | all | Pill; packet loss in its tooltip |
| Loss % | all | Only where the panel has room: container query on `.cq-records`, tenants from 860px, staff from 1200px of panel |
| Carrier | staff | |
| Trunk | all | Clipped + title |
| Cost Est. | staff | |

- Narrower (820 / 390, or with the Leg column) the table pans INSIDE its panel (`.dlx4-tablewrap`) with a soft edge shade where there is more (`.cq-panwrap.is-left/.is-right`, set by `usePanEdges`). The page never scrolls sideways.
- Rows stay `tr.dl-row`.
- Page CSS: `cq-` / `cqf-` / `cqk-` classes in `styles/dl-platform-b.css` (+ `--cq-pan-shade`).

#### `TroubleshootingPage` (`/troubleshooting`, `pages/TroubleshootingPage.tsx`)

A native React SIP-trace search page. Full-screen: outside `AppLayout`, with its own `Sidebar`. There is no Homer iframe.

**Access.** The route has `RequireAuth` only, and the page has no role check. The sidebar shows the entry to admin and support, and the API requires support or admin on `/homer/search` and `/homer/pcap` (`docker/api/src/routers/homer.py`). A tenant who types the URL sees the empty search form and gets 403 on search.

**Search**

- The form (number or Call-ID, time range, optional From / To / Call-ID) calls `searchSipTraces()` (`POST /homer/search`, `api/homer.ts`) through a React Query `useMutation`.
- The header has an "Open SIP Dashboard" link to `/grafana/`.

**Grouping: one row per call** (`pages/troubleshooting/callGrouping.ts`, `groupMessagesByCall`)

| Rule | Detail |
|---|---|
| Inputs | The flat `data` (`HomerSearchResult[]`), the `correlations` map (Call-ID → related Call-IDs) and the additive `legs` map (`legs[cid].a_callid`) |
| Method | Union-find, so A-leg and B-leg messages merge into one call. Without `legs` (an older API) it uses correlations only |
| RESULT | The final response to the A leg's INITIAL INVITE. A failed failover attempt (503 / 487 / 481) can never override an answered 200 |
| Duration | A-leg answer → A-leg BYE |
| Attempts | B-leg bridge attempts are `group.attempts`, shown as a quiet "2 att · 503 → 200" badge |
| Warnings | A `correlation_status` of partial / degraded, or `correlation_truncated`, shows a warning banner |
| Ladder input | The ladder receives the group-scoped `ladderCorrelations` |
| Self-test | `pages/troubleshooting/callGrouping.assert.ts` (`docker/ui/CLAUDE.md` §21) |

**The call panel** (`pages/troubleshooting/CallTraceModal.tsx`)

- Clicking a row opens it. Enter / Space also open; ↑ / ↓ move between rows. There is no inline expanded row.
- A portal modal: z 1200, 2px cobalt outline + azure-bright ring, blurred backdrop.
- It holds everything for that call: summary facts (start / last message, result + attempts, STIR attestation, duration, zone, orig / term, legs), "Open in Grafana" (`buildGrafanaLink` in `callDisplay.ts`), PCAP export, network path, correlation notice, and the full `<SipLadder>` with its packet inspector.
- Prev / Next buttons and ← / → step through the page's calls. Not while typing, and not inside the packet panel, which marks itself `data-trace-keys="local"`.
- Esc or the backdrop closes it; focus returns to the row.
- The selection is bound to the exact `callGroups` array, so paging or a new search closes it.
- Shared pills and banners: `pages/troubleshooting/CallBadges.tsx`.

**Layout (§20)**.

- A one-row `CompactHeader`: crumb · SIP Trace Search · "Open SIP Dashboard".
- The search form is ONE row at desktop: omnibox · time-range presets · Search / Clear (all 40px). The live hint sits under the omnibox; the resolved window ("Oct 21, 3:21 PM → Oct 22, 3:21 PM (local)") under the presets.
- Start / End appear only for **Custom** (one slim row, labels inline).
- Advanced (From · To · Call-ID) is a kit `Disclosure` (bare) whose row shows "N active". The criteria apply while it is closed.
- The form restacks by the PANEL's width (container `tssearch`): presets + buttons under the omnibox below 980px; one column below 640px.
- **The results panel is bounded to the first screen** (`useViewportFit` → `--ts-res-top`, container `tsres` ≥ 480px): head on one line (Results · what was searched · count); the table scrolls inside under sticky column heads; the pager is pinned under it. `.dl-shell.dlx5-shell` ends 24px under it, so the page itself does not scroll.
- Columns drop out by priority as the panel narrows (`dlx5-c-*`). The call panel always has all of them.

  | Panel narrower than | Drops |
  |---|---|
  | 1080px | The "Ladder" word |
  | 960px | Orig / Term |
  | 760px | Attestation / Zone (parties stack; the date sits over the clock) |
  | 520px | Duration + the open column (the row itself opens the call) |

- No sideways page scroll at 390px.

**`/account`** redirects to `/my-account`. The profile (display name + password) is My Account's "Your Account" tab (`pages/my-account/SecurityTab.tsx`).

### Admin pages

None. All admin pages (customers, trunks, carriers, rates, tiers, SIPp, DID search, onboarding review, user lookup, Homer tab) were removed from this SPA; administration lives in TED. Staff-facing pages here are the admin dashboard (`/dashboard`), the `/rcf` console, the voicemail and IVR consoles, staff Reporting, Calls & Quality (`/cdrs`) and Troubleshooting.

---

## 12. RCF-V1 Product Scope

What a product is, and its state platform-wide, lives in `docs/agents/PRODUCTS.md`. This section says what the portal shows.

| Product | Portal surface | State in the portal |
|---|---|---|
| RCF (`account_type` `rcf`, `hybrid`) | `/dashboard`, `/rcf`, Reporting, Call activity | LIVE. Customers edit forwarding per number and request or release numbers. |
| SIP Trunking (`trunk`, `hybrid`) | `/trunks` | Early access. Self-serve read + authorized IPs. Listed under Coming Soon. Trunk creation and administration are in TED. |
| Visual Voicemail (per-account flag) | `/voicemail` (§17) | Early access, enabled per account. In Products once on for the account. |
| Visual IVR (per-account flag) | `/ivr` (§19) | Built. Per-account entitlement set in TED. Calls reach it only where FreeSWITCH runs with `IVR_ENABLED=true` and a number is assigned. |
| Reporting | `/reporting` | LIVE for `rcf` / `trunk` / `hybrid` customers and admins. |
| Calls & Quality | `/call-quality` (tenant-reachable), `/cdrs` (staff) | LIVE (§16). |
| Troubleshooting | `/troubleshooting` | LIVE for staff. Native SIP-trace search with the `<SipLadder>` and packet inspector. `/grafana/` is the optional deep-link dashboard. No Homer iframe. |
| API Calling (`api`) | `/api-dids` | Retired, code kept (below). |
| UCaaS (`ucaas`) | none | Not on this branch. No softphone, no extensions UI. |
| Administration | none | In TED. |

**API Calling: retired, code kept.** Every surface is gated on `API_CALLING_ENABLED` in `src/config/features.ts` (currently `false`). It mirrors the backend and FreeSWITCH env var of the same name. To restore the product, flip both.

| Surface | While the flag is false |
|---|---|
| `/api-dids` route | Redirects to the product home |
| Sidebar "Coming Soon › API Calling" | Not listed |
| My Account API DID section | Not rendered; nothing calls `/api-dids` |
| Calls & Quality "API" product filter | Not offered |
| Products catalog entry `api` | `hidden` |
| Landing page | No API Calling copy at all, flag or not. Restoring means writing fact-checked copy again |
| Guides | No API Calling guide; `/docs/guides/calling` lands on the overview |
| API Reference | Names programmable voice once, as "on our roadmap"; `/docs/api/calling` lands on Getting started |
| `productHome` | Sends `api` accounts to `/my-account` |

**Hybrid** means RCF + SIP Trunking (it meant API + Trunk before the retirement). Granite Telephony, the primary customer, is hybrid.

### RCF customers specifically

- Land on **Dashboard** (`/dashboard`).
- See **Products › RCF** (`/rcf`) and **Insights › Reporting**.
- See Coming Soon, last and darkened: SIP Trunking as a dead row (not a link for them), Visual Voicemail and IVR until enabled on the account (then they move to Products), Guides, API Reference.
- Never see UCaaS, trunk, or staff features.
- An admin previewing an RCF customer in "View as Customer" sees exactly this nav, scoped to that customer.

---

---

## 16. Voice-Quality Grades — ONE owner (`pages/calls/quality.ts`)

Contract: `docs/CALL_QUALITY_ACCURACY_PLAN.md` (§B.3 column semantics, §C.3 `quality_by_direction`, §D grade definition).

**What the fields mean** (since migration 50)

| Field | Meaning |
|---|---|
| `mos`, `r_factor` | Our ITU-T G.107 E-model values from TRUE RTP sequence loss. Clean G.711 = 4.41, the ceiling. Non-NULL only when `quality_status === 'rated'` |
| `jitter_*` | RFC 3550 |
| `quality_pct`, `jitter_min_ms` | Always NULL |
| `fs_*` | FreeSWITCH's own values. Staff only |

**Rules**

| Rule | Detail | Why |
|---|---|---|
| `quality.ts` is the single UI grade source | `gradeForMos` (great ≥ 4.34 · good ≥ 4.02 · fair ≥ 3.60 · poor), `gradeLabel`, `gradeColor` / `gradeTone`, `qualityStatusReason` / `qualityStatusShort` (why a call is not graded, in customer or staff wording), `summarizeCallQuality`, `percentileCont`, and the colour-only thresholds (R 80/70, loss 4/8 %, jitter 20/50 ms) | Python (`docker/api/src/services/call_quality.py`), SQL (`cq_grade`) and Grafana use the same cut points and must agree on every stored row |
| Never hard-code a MOS, R or loss threshold in a component | Import from `quality.ts` | Same |
| Call vs leg | Call-level surfaces (tables, KPIs, RCF activity) read the CALL grade: `call_quality_grade` / `call_quality_status` / `call_mos`, the worse of the two audio directions. Leg-level `quality_status` / `quality_grade` / `mos` describe ONE direction (A row = caller's audio) | A call is as good as its worse direction |
| One-way audio is never a score | `no_rtp` renders as a red "One-way" (graded poor, MOS NULL) | Honesty |
| Ungraded is said plainly | "—" / "Not rated" with the reason | Honesty |
| `no_media` is not one-way | No audio in EITHER direction (failed or test call, both parties silent; migration 51). Ungraded. Customer reason: "No audio either way — the call never carried sound" | It is not a quality fault |
| No averages of MOS, loss or jitter anywhere | Shares and percentiles only | Averages hide bad calls |
| Tenants keep the redaction | No FS raw values, no packet or byte counters, no money | Tenant redaction |

**Colour constants (theming, §18)**

| Constant | Where | Use |
|---|---|---|
| `GOOD` / `WARN` / `BAD` / `INK_FAINT`, and what `gradeColor` / `gradeTone` return | `pages/calls/quality.ts` | Theme `var()` strings (light = the old `#15803d` / `#b45309` / `#b91c1c` / `#8b99b0`). Callers may still compare them by identity |
| `QUALITY_PRINT_HEX` | `pages/calls/quality.ts` | The same four as fixed hex, for print and file output only |
| `GRADE_TONE` (screen), `GRADE_TONE_PRINT` (the PDF), `TREND_SERIES` (screen chart roles, `CHART.*`) | `pages/reporting/reportFormat.ts` | Reporting's mirror. The hex `TREND_COLORS` is legacy and imported by nothing |
| `ATTEST_TONES` | `components/stir/attestationColors.ts` | STIR/SHAKEN pills: attestation label → `{ text, bg, border }` theme tokens. Shared by `AttestationChain` and the troubleshooting `CallBadges` |

**Self-test.** `pages/calls/quality.assert.ts` pins the boundaries (4.34/4.33, 4.02/4.01, 3.60/3.59), identical to the Python tests. It runs in the browser under `npm run dev` when `CdrDetailModal.tsx` loads (`docker/ui/CLAUDE.md` §21).

---

## 17. Visual Voicemail (`/voicemail`, encrypted voicemail v1)

| Document | What |
|---|---|
| `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` §4, §7 | The API and UI contract |
| `docs/ENCRYPTED_VOICEMAIL_BUILD_PLAN.md` | The plan (decisions D3, D5, D7, D8 cited below) |
| `docs/VOICEMAIL_TRANSCRIPTION_PLAN.md` §10–§11, §0.1 | Transcription v1.1 and the owner decisions (O1, O2) |

**Copy is trimmed to what ships.** No transcript search, notifications, voicemail API or prices (D3/D5). Web retrieval only (D7); the PIN is stored for a future dial-in.

**Files**

| File | Holds |
|---|---|
| `pages/VisualVoicemailPage.tsx` | Route entry (lazy) |
| `pages/voicemail/VoicemailWorkspace.tsx` | The page body |
| `pages/voicemail/voicemailData.ts` | Scope, query keys, hooks |
| `pages/voicemail/InboxView.tsx`, `MessageList.tsx`, `ReadingPane.tsx`, `Player.tsx`, `TranscriptPanel.tsx` | Messages tab |
| `pages/voicemail/MailboxSettings.tsx`, `GreetingsPanel.tsx`, `GreetingDialog.tsx` | Greeting & settings tab |
| `pages/voicemail/NewMailboxDialog.tsx`, `VmDialog.tsx` | Admin create; the dialog shell |
| `pages/voicemail/useAudioPlayer.ts`, `useAudioCapture.ts`, `AudioCapturePanel.tsx`, `audio/` | Playback and capture |
| `pages/voicemail/VoicemailIntro.tsx`, `EncryptionBadge.tsx`, `format.ts` | Intro for accounts without it; badge; mailbox-timezone formatting |
| `styles/dl-voicemail.css` | `vm-` classes; container queries on `.vm-body` |

**Route entry.** Views are keyed by scope.

| Viewer | View |
|---|---|
| Tenant | `CustomerVoicemail` on its own account. `readonly` = play + download only |
| Admin in customer view | The same view on the PREVIEW customer, with staff controls. `PreviewPrompt` until one is picked |
| Admin, normal view | `AdminVoicemailConsole`, prompt-first like RCF / Reporting / IVR |
| Support | Redirected to `productHome` |

Admin console scope:

| URL | Shows |
|---|---|
| no `?customer` | The header ("Viewing" `AdminCustomerPicker` on its placeholder) + the `AdminScopePrompt` "Select a customer to see their voicemail". Nothing loads |
| `?customer=all` | Every customer's mailboxes (`staffScope('all')`) |
| `?customer=<id>` | That customer |

**Body** (`VoicemailWorkspace.tsx`, layout kit §20).

- **Header:** `CompactHeader` in one row: crumb · Voicemail + `EncryptionBadge` · admin "Viewing" picker · Unread / Messages / Mailboxes · New mailbox for staff.
- **Mailbox bar:** one slim row, a `Select`. Rows read "Front desk · (617) 555-0134" with "3 new" / "Suspended" as the row hint, grouped under each customer's name on All customers. A suspended banner sits under it.
- **Messages tab** (`InboxView` = `MasterDetail`): Inbox / Saved / Trash with counts over the scrolling `MessageList` | `ReadingPane`.
  - `ReadingPane`: caller + Played/New badge, ONE inline meta row Received · Length · Mailbox, a one-row `Player`, the transcript clamped to 4 lines with "Show full transcript".
  - Actions + the retention line are pinned in the pane footer. Both panes end at the bottom of the first screen.
- **Greeting & settings tab** (`MailboxSettings`): `BalancedGrid` Greeting | Details + Transcription in one equal-height row.
  - Then expandable rows PIN · Storage · staff Administration (suspend / resume / delete, still with typed-number confirmation), placed under the shorter column.
  - Open state is remembered as `vm:pin` / `vm:storage` / `vm:admin`.
- **States:** loading; 503 → "temporarily unavailable"; tenant not enabled → `VoicemailIntro`; no mailboxes (staff get the create CTA).
- Times render in the MAILBOX timezone (`format.ts`).

**Scope + cache** (`voicemailData.ts`)

| Viewer | Scope key | Sends `customer_id` |
|---|---|---|
| Tenant | `self:<own id>` | No |
| Staff, one customer | `c:<id>` | Yes |
| Console, All | `all` | not applicable (every customer) |

- Every mutation invalidates `['voicemail']`.
- The sidebar shares the summary key.

**Playback** (`useAudioPlayer.ts`)

| Rule | Why |
|---|---|
| Nothing is minted until Play | Minting a token marks the message read |
| The `{url}` from `POST …/playback-token` is used verbatim as `<audio src>` | The token is in the URL |
| Re-mint when the token is ~100 s old | A token lives 120 s |
| A media error is recovered once by minting again and seeking back | A Range request after expiry returns 401 |
| Download = a token with `download: true` + an `<a download>` | |

**Greetings** (`GreetingDialog.tsx` + `pages/voicemail/audio/`)

1. Record (Web Audio PCM through an AudioWorklet, ScriptProcessor fallback; auto-stop at 2:00) or upload any audio file (`decodeAudioData`).
2. Convert: mono → 16 kHz (`OfflineAudioContext`) → PCM16 WAV.
3. Check limits: ≤ 120 s, ≤ 5,000,000 bytes.
4. Preview locally.
5. POST raw `audio/wav` (`?label=&activate=`). Never multipart.

- The capture itself is the shared `useAudioCapture` + `AudioCapturePanel`, also used by the IVR prompt dialog at 8 kHz (§19).
- `audio/wav.ts` is pure. Its self-test: `node src/pages/voicemail/audio/wav.assert.ts` (`docker/ui/CLAUDE.md` §21).

**Admin create** (`NewMailboxDialog.tsx`)

- The customer is fixed (preview or console customer) or picked. The pick is the mailbox's OWNER: a searchable `Select` of single customers, autofocused, with NO "All customers" row. Non-active customers carry their status as the hint.
- The DID comes from `GET /available-numbers?q=`. Then name, timezone, optional PIN.
- 409 = number taken (the list refreshes). 503 = nothing was created.

**Transcription (v1.1)**

Everything keys off `summary.transcription_available` (platform flag on + valid config), read once in `VoicemailWorkspace`.

| Topic | Rule |
|---|---|
| Who switches it (owner decision O2) | On/off, language and "Transcribe earlier messages" (backfill) are editable ONLY when `canManage`: a platform admin, including "View as Customer" with `customer_id = null`. `MailboxSettings` → `TranscriptionPanel` |
| What tenants see | `user` / `readonly` get a read-only "Transcription: On — English (US)" line while it is on, and no panel while it is off |
| New mailbox | `NewMailboxDialog` (admin) offers "Transcribe new messages", unchecked by default (O1), only while available |
| Intro | `VoicemailIntro` mentions optional transcripts only while available |

Cache rules (each `done` transcript fetch = a KMS decrypt + an audit row, so never refetch by accident):

- Transcripts live under their OWN root `['voicemail-transcript']` (`vmTranscriptKeys`). `invalidateVoicemail()` must never refetch them.
- `useTranscript`: `staleTime: Infinity`; polls every 5 s while pending / processing; stops after 3 min ("Still transcribing — check back shortly."). Refetched only after a retry, or when the list's status for that message changes.
- `useTranscriptSnippets`: per-id cache (`staleTime` / `gcTime: Infinity`); ids batched ≤ 50 per request through a per-mailbox loader.
- Folders poll every 10 s while a loaded message is pending / processing. Never Trash.
- Never persisted (D8).

UI:

- `MessageList` third line (`vm-row-snippet`).
- `TranscriptPanel` sits in `ReadingPane` between `Player` and the actions, with every state of plan §11.4.
- "Disabled, mailbox off" shows the "Turn it on" link to admins only (O2).
- Retry buttons follow the API's `can_retry` (admins: a forced re-run on `done`).
- A rendered `done` transcript marks the message read once, for writers.

**Theming**

- Colour: theme tokens + the `--vm-*` roles on `.vm-scope` (§18.5).
- Dialogs are `VmDialog`: a portal to `<body>` that follows the theme like the page (the `--t-*` tokens inherit from `<html>`). Its root carries `.dl-scope.vm-scope` for the `dl-*` primitive rules and the `--vm-*` roles.

---

## 19. Visual IVR (`/ivr`)

Contract: `docs/IVR_INTERFACES.md` (§2 the draft graph, §8.2 the API this
page consumes); plan `docs/IVR_PRODUCT_PLAN.md` §6. **The server compiles.**
The browser edits the §2 graph and sends only that (autosave) and
`{ revision }` (publish); its own compile is a mirror for instant
validation and the "what callers hear" preview, never sent (plan D2).

### Files

| Where | What |
|---|---|
| `pages/IvrPage.tsx` | Route entry (lazy). Picks the persona, provides `IvrWorkspaceContext`, holds the inner routes |
| `pages/ivr/IvrAllCustomers.tsx` | The admin "All customers" view (`/ivr?customer=all`) |
| `pages/ivr/IvrContext.ts` | The workspace context every IVR component reads |
| `pages/ivr/ivrData.ts` | Scope, query keys, hooks, error parsing |
| `pages/ivr/IvrHome.tsx`, `IvrIntro.tsx`, `IvrDialogs.tsx`, `format.ts` | The `/ivr` page |
| `pages/ivr/prompts/PromptManager.tsx`, `PromptDialog.tsx` | Messages (prompts) |
| `flow/model/` (pure) | The working graph: blocks, exits, undo, layout, wording |
| `flow/compile/` (pure) | The compile mirror and the dial policy mirror |
| `flow/store/flowStore.ts` | The builder's zustand store |
| `flow/FlowBuilder.tsx`, `flow/canvas/`, `flow/panels/`, `flow/config/` | The builder UI (see "The builder") |
| `flow/useAutosave.ts`, `flow/useFlowAnalysis.ts` | Autosave under the revision lock; client mirror + debounced server `/validate` |
| `flow/assist/` | The Flow assistant (see "Flow assistant") |
| `styles/ivr.css` | The page and shared pieces. Prefix `ivr-` |
| `styles/ivr-builder.css` | The builder; loaded with its chunk |
| `styles/ivr-assist.css` | The assistant. Prefixes `ivr-asst-`, `ivr-asg-`, `ivr-prop-` |

**`pages/IvrPage.tsx`**

- Full-bleed, OUTSIDE `AppLayout`, with its own `Sidebar` + `SidebarCollapseTab`, like Troubleshooting. Root `.dl-scope.ivr-canvas`.
- Inner routes: `/ivr` and `/ivr/flows/:id`. The builder is a second lazy chunk (`flow/FlowBuilderRoute.tsx`).
- Admin console: no `?customer` → header + `AdminScopePrompt`; `?customer=all` → `IvrAllCustomers`; `?customer=<id>` → the workspace.
- Any inner path without a customer redirects to `/ivr`; with `all`, to `/ivr?customer=all`.
- **Focus mode:** inside the builder the app sidebar starts collapsed. That is session-only state; the saved `sidebar_collapsed` preference is never touched.

**`pages/ivr/IvrAllCustomers.tsx`**

- Data: `GET /v1/ivr/admin/overview`, key `['ivr','admin-overview']`.
- `CompactHeader` stats: Customers · IVR on · Flows · Numbers on IVR.
- ONE compact table: Customer (+ an amber status tag when not active) · IVR On/Off · Flows "2 of 3 published" · Numbers on IVR · Last published (relative; absolute in the tooltip).
- The name is a link and the row a click target to `?customer=<id>`.
- 10 rows (`ROW_LIMIT`), then "Show all N" in a capped scroll with sticky heads.
- States: loading, error (403 wording), empty. Styles: `ivr-ov-*` in `styles/ivr.css`.

**`pages/ivr/IvrContext.ts`**

- Shape: `{ scope, viewer: tenant|preview|admin, staff, canEdit, customerName, href() }`.
- No IVR component reads `user` or `effectiveCustomer` itself.
- `href()` keeps the admin console's `?customer=`.

**`pages/ivr/ivrData.ts`**

- Scope: tenant `self:<id>`, staff `c:<id>`, like voicemail. Query keys `['ivr', key, …]`.
- `readIvrError` / `ivrErrorText` flatten the API's error shapes, whether FastAPI puts them top-level or under `detail`: `stale_revision` + `current_revision`, `invalid_flow` + `errors`, `prompt_in_use` + `flows`, `flow_in_use`, `ivr_not_enabled`.

**The `/ivr` page states** (`IvrHome.tsx`, `IvrIntro.tsx`)

| Account state | Shows |
|---|---|
| Not entitled | `IvrIntro` |
| Entitled, no numbers | Build now + "ask for a number" |
| Otherwise | Numbers (flow, live / not published, last publish; choose flow / rename), flows (status, used by, open, rename, delete → `flow_in_use`), messages |

**Messages** (`pages/ivr/prompts/`)

- `PromptManager`: play through a minted URL, rename, delete. `prompt_in_use` names the flows.
- `PromptDialog`: Type text → voice + Preview (`tts-preview`, not stored) → save. Or Record / Upload through the SHARED voicemail capture (`useAudioCapture` + `AudioCapturePanel`) at **8 kHz** mono PCM16 (`PROMPT_SAMPLE_RATE`), then a multipart upload with an additive `kind` field.

**`flow/model/`** (pure)

| File | Holds |
|---|---|
| `blocks.ts` | The block catalog and exits. §2 handles: `next`, `d:<key>`, `noInput`, `noMatch`, `open`, `closed`, `match`, `noAnswer` |
| `graph.ts` | §2 graph ⇄ working graph. Unknown fields are kept in `keep*` and re-emitted. A Start is guaranteed and undeletable |
| `history.ts` | Undo |
| `layout.ts` | Tidy up |
| `summary.ts` | The wording |

**`flow/compile/`** (pure)

- `ivr.ts`: the compile mirror + `describePlan` (the transcript).
- `policy.ts`: the US-only outside-number rule, a mirror of the server's `docker/api/src/services/ivr/policy.py`.

**`flow/store/flowStore.ts`**

- ONE zustand store per mounted builder, created in `FlowBuilder` and keyed by flow id. The page is keyed by customer, so a customer switch or logout drops it.
- All graph edits go through `commit()`: history + `changeSeq` (for autosave) + `contentSeq` (for analysis). Pure moves do not bump `contentSeq`.

**`flow/assist/`**

| File | Holds |
|---|---|
| `model.ts` (pure) | Job parsing, §5.3 texts, placeholder substitution, accept planning, Tidy-up positions, New / Changed marks |
| `conversation.ts` (pure) | The state machine |
| `guide.ts` | §6 wording, verbatim |
| `useFlowAssistant.ts` | The hook + `AssistProvider` |
| `useListen.ts`, `AssistPanel.tsx`, `KeywordGuide.tsx`, `ProposalBanner.tsx` | Listen, the panel, the phrase guide, the proposal banner |

### Personas

| Viewer | Gets |
|---|---|
| Tenant `user` | The page and the builder, editable |
| Tenant `readonly` | The same page and a VIEW-ONLY builder: no palette, no publish, Outline tab first. Test calls are disabled (`/simulate` is a POST) |
| Admin in "View as Customer" | Works on the preview customer as staff. `PreviewPrompt` until one is picked, same as voicemail |
| Admin, normal view | A console with the **Customer** picker (`AdminCustomerPicker`, All customers pinned on top), prompt-first |
| Support | Redirected to the product home |

Admin console scope:

| URL | Shows |
|---|---|
| no `?customer` | "Select a customer to see their IVR" |
| `?customer=all` | The All customers overview (`IvrAllCustomers`). It is the one admin roll-up route: every other §8.2 route still needs a customer (400 `customer_id required`) |
| `?customer=<id>` | That customer's IVR, builder included (`/ivr/flows/:id?customer=`) |

### The /ivr page (layout, §20)

- **Header:** `CompactHeader` in one row: crumb (customer / IVR + amber Staff tag) · IVR · the admin console's **Customer** picker inline (`.lk-head .ivr-scope-pick`) · stats IVR numbers | Flows | Live · **New flow** (writers). New flow is the page's primary action; the Flows card has no button of its own.
- **Your IVR numbers | Flows:** ONE row of equal-height cards (`BalancedGrid`, stacks below 960px of content).
  - Each row is two lines: number + name (or flow name + "Edited …") with the actions on the right; then the status word and the facts (answers with / used by, published, "Draft has unpublished changes"), wrapping when narrow.
  - 6 rows, then "Show all N" opens the rest inside a capped scroll (`.lk-cap`, 400px).
  - The numbers card's foot (`.ivr-card-foot`) says who assigns numbers and sits on the card's bottom edge.
- **Messages** (`PromptManager`), full width: one compact row per message.
  - Name; kind · length · date; the spoken text on ONE clamped line (full text in the tooltip and DOM); the one-row player and actions on the right.
  - The first 4, then "Show all N messages".
  - Below 720px of content the player drops under the text.
- **Breakpoints** are container queries on `.ivr-sections` (`ivrpage`) and `.ivr-intro-host` (`ivrintro`), not the window.
- The shell ends 24px under the last card (`.dl-shell.ivr-shell`).

### The builder

**Layout:**

- Top bar: ← IVR, name, live version, save state, undo / redo / Tidy up, Flow assistant (when available), Test call, History, Publish. Below 1100 px the middle buttons go icon-only.
- Left: Blocks | Outline. Centre: the React Flow canvas. Right: the settings panel, or a sheet (Publish / Test call / History).
- It opens at a readable zoom anchored at Start when the whole flow would not fit legibly (the MiniMap shows the rest). A saved viewport wins.

**Panels (§20 — the canvas gets the room):**

- Widths are `--ivr-left-w` / `--ivr-right-w` on `.ivr-work`.
- The LEFT panel folds (button beside the Blocks | Outline tabs) into a 56px rail of block icons. They are the SAME palette buttons (`Palette rail`): same drag and click-to-add, same accessible names, the hint in the tooltip.
- The RIGHT panel can be made wider (`clamp(344px, 33vw, 480px)`) from any panel's head. While it only shows the checklist it folds into a rail whose button carries the status (✓ or the error count).
- Selecting a block or opening a sheet always brings the panel back. "Selecting a block opens its panel" never changes.
- The head controls are `PanelChromeButtons` (`flow/panels/panelChrome.ts` context, provided by `BuilderShell` on the desktop only; phone sheets have none). They render in the `SideSheet` head and both Inspector heads.
- Choices are remembered in `localStorage` through the kit's `useOpenState`: `crag_open:ivr:blocks-panel`, `ivr:checklist`, `ivr:panel-wide`. A convenience only.

**Keyboard:**

- Blocks are focusable (Tab). Enter / Space selects. Selecting a block opens its panel, whether by click, keyboard, Outline or an issue link.
- Every exit has a "Where each choice goes" `Select`: an existing block, a NEW block of any type, or nothing. A choice that would loop is listed disabled with the reason as its hint. Searchable past 10 choices.
- **Every builder dropdown carries `nokey`** (§8 "`Select`"), so Delete / Backspace on it never deletes the block.
- ⌘Z / Ctrl+Z, ⇧⌘Z / Ctrl+Y; Esc deselects; Delete removes (never Start).
- Focus rings are restored on React Flow nodes.

**Rules kept by the store:**

- One edge per exit.
- Nothing into Start.
- No cycles. Loops are Go to blocks, drawn as dashed return lines and compiled away.
- A removed menu key takes its edge with it.
- Deleting a Go to's target clears it.

**Behaviour by feature**

| Feature | How it works |
|---|---|
| Validation | The mirror runs on every content change. `POST /validate` runs 2.5 s later. Server findings win at the same block / exit. Publish is gated by the SERVER only |
| Autosave | 1.2 s after the last edit: `PUT {draft_graph, name?, revision}`. Retries at 2 / 5 / 15 / 30 s with "Save now". 409 `stale_revision` → `ConflictDialog` (load the latest, or keep mine at `current_revision`). `beforeunload` warns while anything is unsaved; leaving the builder flushes |
| Publish panel | Saves, server-checks, shows errors (click → block), who hears it, changes since the live version, the transcript; then `POST /publish {revision}`. 422 `invalid_flow` errors are shown; 409 → conflict |
| History | View = the version read-only on the canvas (the draft is untouched). Restore = confirm → `…/restore {revision}` → loaded as an undoable edit. Nothing publishes |
| Test call | Caller (number / withheld), time in the flow's time zone (first Business hours block), keys. `POST /simulate` with the CURRENT draft. Steps one at a time; the canvas follows each step |
| Transfer (`TransferPicker`) | The account's numbers from `GET /ivr/destinations`, grouped Call forwarding (RCF) / Voicemail / Other IVRs / SIP trunk, with name + what it does, filter chips, search. This IVR's own numbers are shown but disabled. Or an outside US number, checked as you type. Caller-ID choice, ring time, a visible "No answer or busy" exit. The Voicemail block picks from the voicemail group |
| Phone width (< 768 px) | Read-only diagram + the outline, "edit on a larger screen". The Flow assistant still works there: a full-screen sheet that steps aside when a proposal lands; the banner sits above the diagram. The canvas column never collapses to 0 px (React Flow warns while a window narrows into the phone view) |

### Flow assistant (`docs/IVR_ASSIST_INTERFACES.md` §5–§7)

A customer describes a flow in plain English. The API returns a proposal: it calls the separate AI step, aliases numbers first and compiles the result itself. The builder draws it read-only. The customer accepts, refines or discards it.

| Rule | Why |
|---|---|
| Nothing publishes | Publishing is always the customer's own step |
| The UI says "Flow assistant" and never names a model or vendor | Public repo and owner rule |
| Failed jobs show CRAG's own §5.3 text for the code, never a server-passed message | No upstream text reaches the customer |
| A leftover placeholder id throws on Accept | A placeholder can never be saved |

**Availability:** `summary.assist.available` (absent on an older API = hidden) AND the viewer can edit. Readonly users never see it. An admin in "View as Customer" with no pick still gets `PreviewPrompt` (no builder).

**State** (`flow/assist/useFlowAssistant.ts`, `conversation.ts`)

- `useFlowAssistant` is created once in `BuilderShell` and shared through `AssistProvider`. Closing the panel keeps the conversation, a running job and the proposal.
- `conversation.ts` is the state machine. One `conversation_id` per builder, sent with every later message.
- While a proposal is on the canvas the message box stays closed until Accept, Discard or **Refine**. After Refine, the next message carries `refine_job_id` and no `draft_graph`. Otherwise a message carries the in-memory draft.
- A newer proposal marks the older turn "Replaced". A question or refusal leaves the proposal and Refine mode as they were.

**Jobs**

- POST, then poll every 1.5 s; give up after 300 s.
- Transient poll failures keep polling. 400 / 403 / 404 stop.
- Start errors have their own wording: 403 `ivr_assist_not_enabled`, 409 `assist_busy`, 429 `assist_rate_limited` (with `retry_after_s`), 429 `assist_daily_limit`.
- `AssistAnnouncer` (a polite live region, keyed by `announceSeq`) is mounted whenever the assistant is available, so status is read out even with the panel closed.

**Panel** (`AssistPanel`, a `SideSheet`; full screen + modal on a phone)

- Intro.
- Voice picker (`GET /ivr/voices`): the voice new messages are read in.
- "What can I say?" (`KeywordGuide`): the §6 table as phrase chips, the account's number names, the limits, three examples. A click fills the box.
- The transcript.
- The §6 disclosure, verbatim, above the message box (1–2000 chars; ⌘/Ctrl+Enter sends).
- Sending folds the guide away.

**Proposal on the canvas** (`store.showProposal()`)

- The store's `proposal` overlay holds it. It never touches the draft.
- Tidy-up positions. Blocks are revealed one at a time in calling order (`layout.callingOrder` = Tidy up's own walk; `revealNext()` on a ~2.4 s budget; all at once under `prefers-reduced-motion`).
- Unrevealed blocks are laid out but invisible (`ivr-rf-pending`), so the first framing fits the whole flow.
- New messages (negative placeholder ids) are named on the blocks (`proposalPromptName`). Blocks carry New / Changed marks against the draft (`proposalChanges`).
- The canvas is in `preview` mode: the palette, undo / redo / tidy (buttons and shortcuts), History and Publish are off. Test call tests the proposal.
- The Outline follows any overlay (version or proposal).

**Proposal banner** (`ProposalBanner`)

- Docked above the canvas (the canvas shrinks below it); inline above the phone diagram. It collapses, and does so by itself when a test call opens.
- Content: summary, assumptions, new messages with **Listen** (`tts-preview`, chosen voice, cached per voice + text), issues / warnings (click → centre the block).
- Buttons, in this order: **Accept · Refine · Discard · Try a test call** (`SimulatorPanel` with a `target` → `simulate { assist_job_id }`, no `draft_graph`).
- Docked, it is capped at 48% of the canvas column. Details scroll inside; the buttons stay pinned underneath.
- From 680px of banner width (container `ivrprop`) the details sit in two balanced columns: what the flow does (summary, assumptions, still to fix, worth a look) beside the new messages with Listen.

**Accept**

1. `createMissingPrompts` makes each new message the graph uses (`POST /ivr/prompts/tts`, chosen voice), one at a time, recording each real id at once.
2. The first failure stops with the error and keeps the mapping, so "Try again" creates only what is missing.
3. `acceptedGraph`: placeholders → real ids, plus Tidy-up positions, no viewport.
4. `store.replaceDraft()`: ONE undoable edit that autosave WRITES (`changeSeq` moves, `savedSeq` does not). This differs from `load()`, which takes server content as already saved.
5. `outcome: accepted` is posted, fire-and-forget. A toast offers Undo while the accept is still the latest edit.

- Undo restores the previous draft. The new messages stay in the account.
- **Discard** clears the overlay and posts `outcome: discarded`.

### Theming

- React Flow `colorMode` follows `useTheme()`.
- Every `--xy-*` variable is mapped to a `--t-*` token in `styles/ivr-builder.css`.
- The MiniMap gets RESOLVED colours (`flow/canvas/useBlockHues.ts`, `useResolvedToken`).
- Block hues are the `--ivr-*` palette (§18.5).
- `--literals` over `pages/ivr`, `flow`, `ivr*.css` reports 0.

### Checks

`node scripts/run-ivr-tests.mjs` (from `docker/ui/app`, after `npm ci`, on a Node that strips types; `docker/ui/CLAUDE.md` §21) runs every builder self-test:

| Suite | Runs through | Covers |
|---|---|---|
| `src/flow/compile/ivr.assert.ts` | Node | The compile mirror's fixtures: prompt order, Go to loops, removed keys, transfer policy, hours, transcript |
| `src/flow/model/model.assert.ts` | Node | The model: §2 round trip with unknown fields, undo coalescing, layout |
| `src/flow/assist/assist.assert.ts` | Node | The assistant's pure logic: placeholder substitution, accept-retry mapping reuse, Tidy-up positions, calling order, job parsing + §5.3 texts, the conversation state machine. It also checks the guide's examples, disclosure and phrases against `docs/IVR_ASSIST_INTERFACES.md` word for word when the doc is in the checkout |
| `src/flow/assist/assistUi.assert.ts` | Vite SSR (imports `.tsx` and the store) | The proposal overlay never touches the draft; the reveal steps; `replaceDraft` is one undoable dirty edit and undo restores the draft; `load()` is not dirty; the guide, panel and banner rendered to strings |

Visual checks: there is no visual harness in this repository. Check by hand with `npm run dev` against an API that has IVR data. The sessions that built this used a scratch screenshot harness with an §8.2 mock (2 IVR numbers, 3 flows including one with errors and one that always 409s) and a Flow assistant §5 mock; its slugs (`ivr*`, `state-ivr-assist`, `-assist-proposal`, `-panels-folded`, `-panel-wide`, `-menu-panel`, `-publish-errors`) appear in older notes.

---

## History

| Date | Change |
|---|---|
| 2026-08-10 | RCF daylight console: expandable-row editor, release requests. |
| 2026-08-20 | All admin pages removed; administration moved to TED. |
| 2026-09-01 | CDR Search and Call Quality merged into Calls & Quality (`/cdrs`, `/call-quality`). |
| 2026-09 | Troubleshooting grouping also unions through the API's `legs` map. Migration 50 quality fields (our G.107 MOS); migration 51 `no_media`. |
| 2026-09-23 | API Calling retired (flag off, code kept). Payments demo removed. "Hybrid" now means RCF + SIP Trunking. |
| 2026-10 | Landing copy fact-checked against the code. |
| 2026-10-15 → 10-19 | Admin RCF console; account Dashboard and admin dashboard; Calls & Quality reworked into single rows, its Quality Trends charts (`QualityTrendsSection`, `components/charts/QualityTrendChart`) removed at the owner's request; Troubleshooting's inline expanded row replaced by `CallTraceModal`. |
| 2026-10-20 → 10-23 | Visual Voicemail UI, then transcription v1.1. Voicemail dialogs stopped being a light-only portal with the theming work. Holistic numbers on the dashboard, Reporting and My Account. |
| 2026-10-24 | Landing redesign: CRAG acrostic hero, architecture animation. The old "LANDING PAGE" block of `index.css` moved to `styles/landing.css`. |
| 2026-10-25 | Visual IVR page, builder, prompt manager and Flow assistant. The old `@dnd-kit` builder deleted. |
| 2026-10-26 | Layout pass on every page (Reporting went from about 5,500px to about 2,500px tall at 1440 wide). Guides rewritten as the customer hub. API Reference rewritten; its product-card rail (`ProductSelector`, `ApiProduct`, `API_PRODUCTS`, `isApiProduct`) removed. My Account's "Your Numbers" tile row folded into the Account card; the standalone Account Settings page retired. |
| 2026-10-27 | Voicemail console prompt-first; Reporting gains All customers. |
| 2026-12-22 | Moved here from `docker/ui/CLAUDE.md` and restructured. Values verified against the code; corrected: the Calls search row has no 1366px breakpoint (it is a wrapping flex row); the admin dashboard's customers card previews 5 rows, not 8; Reporting's numbers cap and the Call activity cap are 482px. |
