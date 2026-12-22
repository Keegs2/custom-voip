# Portal reference: API client, state, types, utilities

Part of the portal guide (`docker/ui/CLAUDE.md`). Holds §5, §6, §9 and §10.

## Start here

**What it covers**

- §5: the fetch wrapper `src/api/client.ts` and every module in `src/api/`.
- §6: React Query conventions, query key roots, browser storage keys, contexts.
- §9: every file in `src/types/` and the products catalog `src/config/products.ts`.
- §10: `src/utils/`.

**Rules**

| Rule | Why |
|---|---|
| Every call goes through `apiRequest` or one of its siblings in `src/api/client.ts`. | One place handles the token, 401 and `ApiError`. |
| Write paths as the API mounts them, without `/api` and without `/v1` (except the voicemail and IVR modules). | nginx and the dev proxy strip `/api`; the API mounts each router at both `/<name>` and `/v1/<name>`. |
| Put the customer or scope in the query key. | Keys without it served one tenant's data to the next login. |
| A query that depends on a nullable value uses `enabled:`. | A conditional hook breaks hook order (§13). |
| Staff and tenant endpoints differ. Branch in the page's data file, not in components. | An admin in "View as Customer" is staff to the API (§4). |
| New optional fields from the API are typed optional. | An older API omits them, and the UI must still render. |

**Read next**

| Task | Section |
|---|---|
| Add an endpoint call | §5 "API modules", then `docker/ui/CLAUDE.md` §14 |
| Upload or download a file | §5 "`src/api/client.ts`" siblings |
| Pick or invalidate a query key | §6 |
| Find or add a type | §9 |
| Name a product in the UI | §9 "Products catalog" |
| Format a phone number, a duration, money | §10 |

Section numbers are the ones code comments cite as "`docker/ui/CLAUDE.md` §N". Do not renumber them. The entry guide is `docker/ui/CLAUDE.md`.

Paths that start with `src/`, `scripts/` or `public/` are relative to `docker/ui/app/`. Paths that start with `pages/`, `components/`, `styles/`, `flow/`, `api/`, `types/` or `utils/` are relative to `docker/ui/app/src/`.

---

## 5. API Client Layer

### `src/api/client.ts` — `apiRequest<T>()`

```typescript
apiRequest<T>(method, path, body?): Promise<T>
```

| Aspect | Behaviour |
|---|---|
| Base URL | `/api`, always relative. nginx (production) and the Vite proxy (dev) strip it. |
| Auth | Reads `localStorage.getItem('auth_token')` and sends `Authorization: Bearer <token>`. |
| Body | `Content-Type: application/json` when a body is given. |
| 204 | Returns `undefined as T`. |
| 401 | Clears the token and replaces the location with `/`. |
| Errors | Throws `ApiError`: `status`, `message` (from FastAPI `{ detail: string }` or `{ detail: [{ msg, loc }] }`), `raw`. |

`ApiError` is the only error type the API layer throws. Check `err instanceof ApiError`, then `err.status`.

Siblings in the same file, with the same auth, 401 and `ApiError` handling:

| Function | Use |
|---|---|
| `apiRequestRaw<T>(method, path, body, contentType)` | A raw body. The voicemail greeting upload (`audio/wav` bytes, never multipart). |
| `apiRequestBlob(path)` | GET a file; returns `{ blob, filename }`. The Reporting CSV and the PCAP export. |
| `apiRequestForm<T>(method, path, FormData)` | Multipart. The IVR prompt upload. |
| `apiPostForBlob(path, body)` | JSON in, binary out. The IVR text-to-speech preview. |

### Normalisation pattern

Some list endpoints return a plain array, others `{ items, total }`. API modules normalise to `{ items: T[], total: number }` so callers never branch:

```typescript
const raw = await apiRequest<T[] | ListResponse<T>>('GET', '/foo');
if (Array.isArray(raw)) return { items: raw, total: raw.length };
return { items: raw.items ?? [], total: raw.total ?? raw.items?.length ?? 0 };
```

### API modules

Paths are written without `/v1`, except `ivr.ts` and `voicemail.ts`. The API mounts each router at both.

| Module (`src/api/`) | API prefix | Operations | Used by |
|---|---|---|---|
| `auth.ts` | `/auth` | `login`, `getMe`; also `listUsers`, `createUser` (`POST /auth/register`), `updateUser`, `deleteUser`, which no page calls | `AuthContext` |
| `account.ts` | `/customers/me`, `/auth/team`, `/search` | `getMyCustomer`, `getMyBilling`, `getCustomerBilling(id)`, `listMyTeam`, `listCustomerTeam(id)` (`GET /search/user/by-customer/{id}`) | Dashboard, My Account |
| `customers.ts` | `/customers` | `listCustomers`, `getCustomer`; also create / update / delete, which no page calls | Pickers, dashboards, Calls & Quality, My Account |
| `rcf.ts` | `/rcf` | `listRcf`, `createRcfEntry`, `updateRcfEntry`, `deleteRcfEntry` | `/rcf`, dashboards, My Account |
| `didInventory.ts` | `/numbers` | `listAvailableDids`, `listMyDids`, `listCustomerInventory`, `requestDid`, `requestDidRelease`, `cancelDidRelease` | DID management, dashboard |
| `trunks.ts` | `/trunks` | Trunk CRUD, IPs, DIDs, `getTrunkStats`, `listCallPathPackages`, `listCallPaths` | `/trunks`, Calls & Quality filter, My Account |
| `cdrs.ts` | `/cdrs` | `searchCdrs`, `getCdr`, `rateCdr`, `getCdrSummary`, `getCdrActivity`, `cdrSearchQuery`, customer-scoped helpers | Calls & Quality, dashboards, Call activity |
| `stir.ts` | `/cdrs/{call_id}/attestation` | `getCallAttestation` | `components/stir/AttestationChain.tsx` (CDR detail) |
| `reports.ts` | `/reports` | `getReportOverview`, `getReportTrend`, `getReportNumbers`, `getReportCalls`, `getMyNumbers`, `downloadReportCsv`, `reportQuery` | Reporting, dashboard, My Account |
| `voicemail.ts` | `/v1/voicemail` | Typed 1:1 to `docs/ENCRYPTED_VOICEMAIL_INTERFACES.md` §4.1–4.4: summary, mailboxes, available numbers, messages, playback tokens, greetings (raw-WAV upload), crypto-erase; transcription v1.1 (`getTranscript`, `retryTranscript`, `getTranscriptSnippets` ≤ 50 ids, `backfillTranscripts`) | `/voicemail` (§17), sidebar |
| `ivr.ts` | `/v1/ivr` | Typed 1:1 to `docs/IVR_INTERFACES.md` §8.2: summary, flows (CRUD, validate, publish, versions, restore, simulate), numbers, destinations, prompts (TTS, upload, rename, delete, tts-preview, playback URL), voices. Flow assistant (`docs/IVR_ASSIST_INTERFACES.md` §5): `startAssist`, `getAssistJob`, `postAssistOutcome`. `getIvrAdminOverview` | `/ivr` (§19), sidebar |
| `homer.ts` | `/homer` | `searchSipTraces` (`POST /homer/search` → `{ data, correlations, legs? }`), `downloadPcap` (`GET /homer/pcap`) | Troubleshooting, SIP ladder, PCAP export |
| `onboarding.ts` | `/onboarding` | `submitOnboardingRequest` | Landing intake form |
| `apiDids.ts` | `/api-dids` | API DID CRUD | My Account Products tab, only while `API_CALLING_ENABLED` |
| `documents.ts` | `/documents` | Folders and documents | Nothing. The API on this branch has no `/documents` router. Dead code. |
| `health.ts` | `/health` | `getHealth`, `getDetailedHealth` | Nothing. Dead code. |

Details worth knowing:

- **`cdrs.ts` product filter.** `product_type` may be `'all'` (no product filter). `/cdrs/activity` defaults to `rcf` when the parameter is omitted. `number` is one of the customer's own numbers (inbound destination or outbound caller ID) and is sent only when set.
- **`reports.ts` scope.** `getMyNumbers(customerId? | 'all')` returns the customer's numbers for every product; it also feeds the dashboard's numbers list. Staff "All customers" sets `ReportScope.all_customers`: `reportQuery` then sends `all_customers=true` and never `customer_id` or `numbers` (the API answers 422 to either). Rows then carry `customer_id` / `customer_name`, and the CSV gains a leading Customer column.
- **`ivr.ts` staff calls** pass `customer_id` on every route (§19), except `getIvrAdminOverview()` (`GET /v1/ivr/admin/overview`, admin only).
- **Some pages call `apiRequest` directly** for one-off reads: `pages/dashboard/adminData.ts` (`/numbers/owned`, `/numbers/stats`, `/numbers/inventory`), `pages/my-account/SecurityTab.tsx` (`PUT /auth/me`).
- **Stale modules are gone.** There is no `api/carriers.ts`, `api/rates.ts`, `api/sipp.ts` or `api/sbc.ts`. The admin pages that used them were removed (§22).

---

## 6. State Management

### Server state — TanStack React Query

- Reads use `useQuery`, writes use `useMutation`.
- After a successful mutation call `queryClient.invalidateQueries({ queryKey: ['...'] })`.
- A query that depends on a nullable value uses `enabled:`, never a conditional hook (§13).

Query key roots in use:

| Root | Where it is defined | Notes |
|---|---|---|
| `['customers-dropdown']` | `components/preview/usePreviewCustomers.ts`, `pages/dashboard/adminData.ts` | The shared staff customer list (`GET /customers?limit=500`), identity fields only |
| `['rcf', …]`, `['rcf-dids', …]`, `['rcf-activity', …]`, `['rcf-activity-calls', …]` | `pages/RcfPage.tsx`, `pages/rcf/` | The RCF console and Call activity; keys carry the scope |
| `['my-dids']`, `['available-dids', …]` | `pages/rcf/DidManagement.tsx` | DID management |
| `['account-numbers', id, 'staff' \| 'self']` | `pages/dashboard/accountData.ts` | Every product's numbers for one account |
| `['dash-activity', …]`, `['dash-recent-calls', …]`, `['dash-team', id]` | `pages/dashboard/accountData.ts` | Dashboard feeds |
| `['admin-dash', …]` | `pages/dashboard/adminData.ts` | Admin dashboard (`'owned-numbers'`, …) |
| `['my-customer', …]`, `['my-billing']`, `['my-team']`, `['my-account-rcf']`, `['my-account-trunks']` | `pages/my-account/myAccountData.ts` | Tenant keys. Not customer-scoped, which is why login clears the cache |
| `['reports', …]` | `pages/reporting/useReports.ts` | Reporting; `['reports', 'my-numbers']` is shared with the dashboard |
| `['cdrs', …]`, `['cdr', id]`, `['cdr-summary', …]`, `['attestation', …]`, `['trunks-for-cdr-filter']`, `['customers-all']` | `pages/calls/`, `components/stir/` | Calls & Quality |
| `['trunks', …]`, `['trunk-stats', id]`, `['trunk-ips', id]`, `['trunk-dids', id]` | `pages/TrunksPage.tsx` | SIP Trunking page |
| `['voicemail', <scope>, …]`, `['voicemail-transcript', …]` | `pages/voicemail/voicemailData.ts` | §17. Transcripts have their own root on purpose |
| `['ivr', <scope>, …]` | `pages/ivr/ivrData.ts` | §19 |

Scope keys for per-account products: tenant `self:<own id>`, staff `c:<id>`, console All `all`.

### Client state

- **Form state:** local `useState` in each page.
- **IVR builder:** one zustand store per mounted builder (`src/flow/store/flowStore.ts`, created in `FlowBuilder`). See §19.

### Browser storage keys

| Key | Storage | Holds |
|---|---|---|
| `auth_token` | `localStorage` | The JWT |
| `crag_theme` | `localStorage` | An explicit `'light'` / `'dark'` pick (§18.1) |
| `sidebar_groups_open` | `localStorage` | Which sidebar groups are open |
| `sidebar_collapsed` | `localStorage` | Desktop sidebar collapse (`components/layout/useSidebarCollapse.ts`) |
| `crag_open:<page>:<section>` | `localStorage` | Disclosure open state (§20.5). A convenience only |

Customer view and the preview customer are never stored. They reset on refresh, so an admin cannot leave customer view on between sessions.

### Global UI state — Contexts

| Context | File | Purpose |
|---|---|---|
| `AuthContext` | `src/contexts/AuthContext.tsx` | Auth state, login, logout (§4) |
| `ThemeContext` | `src/contexts/ThemeContext.tsx` | `useTheme()` → `{ theme, source, setTheme, toggleTheme, followSystem }`; `useResolvedToken()` (§18) |
| `ToastContext` | `src/components/ui/ToastContext.tsx` | `useToast()` → `{ toast, toastOk, toastErr }` |

---

## 9. Types

All types live in `src/types/`. They mirror the FastAPI response and request shapes.

| File | Key types |
|---|---|
| `auth.ts` | `User`, `LoginResponse`, `UserCreate`, `UserUpdate` |
| `account.ts` | `MyCustomer` (incl. optional `counts.numbers: { total, by_product }`), `BillingEstimate`, `BillingLineItem`, `TeamMember`, `TeamRole` |
| `customer.ts` | `Customer`, `AccountType`, `CustomerStatus`, `TrafficGrade`, `CdrTrafficGrade`, `CustomerCreate`, `CustomerUpdate` |
| `rcf.ts` | `RcfEntry`, `RcfCreate`, `RcfUpdate` |
| `trunk.ts` | `Trunk`, `TrunkAuthType`, `TrunkIp`, `TrunkDid`, `TrunkStats`, `CallPathPackage`, `TrunkCreate` |
| `apiDid.ts` | `ApiDid`, `ApiDidCreate`, `ApiDidUpdate` (retired product) |
| `cdr.ts` | `Cdr` (with RTP/quality fields), `CdrSearchParams`, `CdrSearchResult`, `ProductType`, `ProductFilter` (`ProductType \| 'all'`), `CallDirection`, `CdrZone`, `CdrLeg`, `CdrRowsMode`, `LegQuality`, `QualityByDirection`, `CdrSummaryRow`, `CdrSummaryResponse` |
| `cdrActivity.ts` | `CdrActivityParams` (`product_type?: ProductFilter`, `number?`), `CdrActivityResponse`, `CdrActivityKpis`, `CdrActivityPoint`, `ActivityRange`, `ActivityBucket` |
| `reports.ts` | `ReportScope`, `ReportOverview`, `ReportTrend`, `ReportNumbers`, `ReportCalls`, `ReportCallRow`, `ReportRowOwner`, `MyNumber` / `MyNumbers`, `ReportProduct` (open-ended: known ids or any string) |
| `stir.ts` | `CallAttestation`, `AttestationLevel`, `StirEffActual`, `StirBadgeFields`, `AttestationSummary` |
| `voicemail.ts` | `VoicemailSummary`, `Mailbox`, `VoicemailMessage`, `Greeting`, `PlaybackToken`, `Transcript`, `TranscriptSnippet`, `TRANSCRIPTION_LANGUAGES` |
| `ivr.ts` | `docs/IVR_INTERFACES.md` §2 graph (`IvrGraph`, `IvrNode` as a union discriminated on `type`, `IvrEdge`, per-block configs) and §8.2 shapes (`IvrSummary`, `IvrNumber`, `FlowSummary`, `Flow`, `Prompt`, `Issue`, `Destinations`, `SimulateResult`, …); Flow assistant shapes (`AssistJob`, `AssistProposal`, …) |
| `didInventory.ts` | `DidStatus`, `DidInventoryItem`, `DidStats`, `DidInventoryListParams`, `DidInventoryListResponse`, `DidAvailableParams` |
| `onboarding.ts` | `OnboardingSubmitPayload`, `OnboardingRequest`, `ProductsPayload`, `KycPayload`, per-product intake types, label maps (`PRODUCT_LABELS`, …) |
| `documents.ts`, `health.ts` | Types for the two dead API modules (§5) |

- Fields added for holistic numbers are optional, because an older API omits them: `MyNumber.enabled?` / `forwards_to?`, `ReportCallRow.product?`, `CdrSearchParams.number?`, `MyCustomer.counts.numbers?`.
- There are no `carrier.ts`, `rate.ts`, `tier.ts` or `sipp.ts` type files any more.
- `User.role` and `User.account_type`: see §4.

### Products catalog (`src/config/products.ts`)

The one place that names the product a customer's number belongs to: `rcf` · `api` (hidden while retired) · `trunk` · `voicemail` · `ivr`.

- Each entry: `label` ("Call forwarding"), `tag` ("RCF"), on/off words ("Forwarding" / "Paused", "Taking messages" / "Off"), `mixWord`, "where calls go" copy, `order`, `hidden`.
- Helpers: `productInfo`, `productLabel`, `productTag`, `isProductHidden`, `compareProducts`, `productMix`, `countByProduct`, `mixSentence`, `nameWithProduct`.
- **An unknown id still renders** (title-cased label "Fax Line", upper-case tag, Active / Off). So a new product, meaning a new `number_routing` arm on the API, appears on the dashboard, Reporting, My Account and the admin counts with no UI change. An entry here is optional polish.
- Not the dashboard header's product switcher. That is `pages/dashboard/products.ts`.

---

## 10. Utilities

All in `src/utils/`.

| File | Exports |
|---|---|
| `cn.ts` | `cn(...inputs)`: `clsx` + `tailwind-merge`. Use it wherever Tailwind classes are composed conditionally, so conflicting utilities resolve. |
| `format.ts` | `fmt(phone)` (E.164 or 10-digit US → `+1 (XXX) XXX-XXXX`), `fmtMoney(amount, decimals?)`, `fmtMoneySmart(value)`, `fmtRate(ratePerMin)` (`$0.0124/min`), `fmtDuration(seconds)` (`"2m 30s"`), `escHtml(str)` (prefer JSX escaping) |
| `callDuration.ts` | `fmtCallDuration`, `fmtAvgCallDuration`, `fmtMinutes`, `fmtAvgMinutes`, `hasExactDuration`, `hasTalkTime`. The one reader of a CDR's duration. It decides by field presence, not role: staff rows carry exact seconds, tenant rows only whole minutes. |
| `phone.ts` | `normalizeNumberInput`, `isEnterableNumber`; re-exports `fmt` |
| `ip.ts` | `validateIpOrCidr` (the landing intake form) |
| `csv.ts` | `exportCdrsCsv(cdrs, trunkNames?)`: CDR rows → CSV download (staff export on Calls & Quality) |
| `download.ts` | `saveBlob(blob, filename)` |
| `productHome.ts` | `productHome(user, effectiveAdmin)` (§4) |
| `reportingAccess.ts` | `canSeeReporting(user)` (§4) |

Money helpers are for staff views only. A tenant view shows no money (§4).

---

## History

| Date | Change |
|---|---|
| 2026-07-30 | `api/sipp.ts` and the multi-carrier rates client removed with the Testing and Rates pages. |
| 2026-08-20 | `api/carriers.ts`, `api/rates.ts`, `api/sbc.ts` and the `carrier` / `rate` / `tier` / `sipp` types removed with the admin UI tree. |
| 2026-10-20 | Login and logout clear the React Query cache. |
| 2026-10-23 | Holistic numbers: `getMyNumbers`, `product_type=all`, `number`, `counts.numbers`; the products catalog. |
| 2026-10-25 | `api/ivr.ts`, `types/ivr.ts`; `apiRequestForm`, `apiPostForBlob`. |
| 2026-12-22 | Moved here from `docker/ui/CLAUDE.md`; module and type tables corrected against the code. |
