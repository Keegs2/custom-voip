# Portal reference: components

Part of the portal guide (`docker/ui/CLAUDE.md`). Holds §8.

## Start here

**What it covers**

- The app shell and the Sidebar: which nav item shows to whom.
- The UI primitives in `src/components/ui/`, and which of them live pages actually use.
- `Select`, the only dropdown: contract, look, menu behaviour, keyboard.
- The SIP ladder, icons, and the staff customer pickers.

**Rules**

| Rule | Why |
|---|---|
| Never render a native `<select>`. Use `src/components/ui/Select.tsx`. | The OS draws the native popup and ignores the theme. ESLint errors on it. |
| Pass `Select` the page's FULL trigger skin in `className`. | `className` replaces the default skin. |
| A `Select` inside the IVR builder carries the class `nokey`. | Without it Backspace on the dropdown deletes the selected block. |
| Every staff customer picker is `AdminCustomerPicker`, with "All customers" pinned on top. | One behaviour everywhere. |
| The "View as Customer" picker never offers "All customers". | A preview is always one customer. |
| New pre-launch nav items go in `COMING_SOON_ITEMS`, never in the live groups. | Coming Soon is always last and darkened. |
| Reuse `ThemeToggle`. Never write a second theme switch. | One switch, three seats. |
| Before using a primitive marked "imported nowhere", check it in both themes. | No live page exercises it. |

**Read next**

| Task | Go to |
|---|---|
| Change who sees a nav item | "Layout" → `Sidebar` |
| Add a dropdown, or convert a native one | "`Select` (all dropdowns)" |
| Add a staff customer picker or a prompt-first page | "Admin customer pickers" |
| Change the SIP ladder | "SIP Ladder" |
| Colours and tokens | `docker/ui/docs/THEMING.md` |
| Page structure, the layout kit | `docker/ui/docs/LAYOUT.md` §20 |

Verified 2026-12-22 against `src/components/ui/Select.tsx` and `src/styles/select.css`: menu z-index 1300, max height 320px, max width 420px, 8px viewport margin, 10px radius, 4px padding, 40px rows on touch, search box past 10 options, PageUp / PageDown step 10. Also verified: sidebar width 240px and the 768px mobile breakpoint (`src/index.css`, `src/styles/app-shell.css`), toast lifetime 4 s.

Section numbers are the ones code comments cite as "`docker/ui/CLAUDE.md` §N". Do not renumber them. The entry guide is `docker/ui/CLAUDE.md`.

Paths that start with `src/`, `scripts/` or `public/` are relative to `docker/ui/app/`. Paths that start with `pages/`, `components/`, `styles/`, `flow/`, `api/`, `types/` or `utils/` are relative to `docker/ui/app/src/`.

---

## 8. Components

### Layout (`src/components/layout/`)

| File | What it is |
|---|---|
| `AppLayout.tsx` | `Sidebar` on the left (fixed, 240px) and `<Outlet />` in the content area. Root is `.app-canvas` (`--t-canvas-bg`: paper on light, granite + a faint azure pool on dark). Also flips `<html data-landing>` on `/` (the theme-exempt landing, §18). |
| `Sidebar.tsx` | Navigation, sign-in form, customer-view banner, user footer. Details below. |
| `SidebarCollapse.tsx`, `useSidebarCollapse.ts` | The desktop collapse tab and its state (`sidebar_collapsed` in `localStorage`). Used by `AppLayout`, `TroubleshootingPage` and `IvrPage`. |
| `ThemeToggle.tsx` | The one theme switch. Reuse it, never re-implement it. |
| `kit/` | The layout kit: `CompactHeader`, `Disclosure`, `useShowMore` + `ShowMoreButton`, `ClampText`, `BalancedGrid` (+ `.lk-col` / `.lk-grow` / `.lk-follow` / `.lk-cap`), `ScrollArea`, `MasterDetail`. The rulebook is §20. |
| `HaArchitectureViz.tsx` | The landing page's architecture animation (§7). Landing only. |
| `PageHeader.tsx` | An older title block (title, subtitle, actions). Imported nowhere; pages use the kit's `CompactHeader`. |
| `AnimatedGridBackground.tsx` | Used only by the orphaned `pages/LoginPage.tsx`. |

**`Sidebar`**

Group order for a signed-in user: **Dashboard → Products → Insights → Administration (or "Support") → Coming Soon**. Who sees which group is in the roles table in §4.

| Item | Route | Shown when |
|---|---|---|
| Dashboard (top level) | `/dashboard` | Not support, and admin or an `effectiveCustomer` exists |
| Products › RCF | `/rcf` | Admin, or effective account type `rcf` / `hybrid` |
| Products › Visual Voicemail | `/voicemail` | Admin always. Others when `GET /v1/voicemail/summary` says `enabled`. Carries an unread badge for non-admins |
| Products › IVR | `/ivr` | Admin always. Others when `GET /v1/ivr/summary` says `enabled` |
| Insights › Reporting | `/reporting` | `canSeeReporting(user)` |
| Administration › Support › Calls & Quality | `/cdrs` | Admin |
| Administration › Support › Call Quality | `/call-quality` | Role `readonly` |
| Administration › Support › Troubleshooting | `/troubleshooting` | Admin |
| Support › Troubleshooting, Calls & Quality | `/troubleshooting`, `/cdrs` | Support (its whole nav) |
| Coming Soon › SIP Trunking | `/trunks` | Every non-support user. A link only for admin and `trunk` / `hybrid` accounts (`linkAccountTypes`); a dead row for others |
| Coming Soon › API Calling | `/api-dids` | Only while `API_CALLING_ENABLED` |
| Coming Soon › Visual Voicemail, IVR | `/voicemail`, `/ivr` | Every non-support user for whom the product is not live. Linked |
| Coming Soon › Guides, API Reference | `/docs/guides`, `/docs/api` | Every non-support user. Linked |

Rules:

- **Effective account type.** The customer nav follows `effectiveCustomer.account_type`, falling back to `user.account_type`. An admin in normal view sees everything. An admin previewing an RCF customer sees that customer's nav.
- **Products holds only live products.** The whole group, header included, is hidden when the filtered list is empty (for example a `trunk`-only account).
- **Coming Soon is always last and darkened**: muted header, dim slate rows, a "Soon" pill, no product accent even when active. New pre-launch or de-prioritised items go in `COMING_SOON_ITEMS`, never in the live groups.
- **Coming Soon rows keep working routes.** A row may carry `isActiveFn` (the docs rows prefix-match `/docs/guides/:product`, `/docs/api/:product`). The same `isSoonItemActive()` drives the row's muted active style and the group's auto-open.
- **Per-account products.** Visual Voicemail and IVR move from Coming Soon into Products per account, not per account type. The sidebar uses the same summary query and cache key as the page. A failed summary call leaves the item in Coming Soon, still linked.
- **Summary scope.** Tenant: no `customer_id` (the API scopes it). Admin preview: the preview customer. Admins in normal view and support never ask.
- **Customer view.** The amber "Viewing as Customer" banner holds the preview-customer picker. Admins get the "View as Customer" toggle above the user footer.
- **Hooks.** All of `Sidebar`'s hooks sit at the top, with a comment saying so (§13).

Look:

- Themed (§18): a white daylight panel on light, the original dark shell on dark. Every colour is a `--t-sb-*` token through the `sb-*` classes in `styles/app-shell.css`.
- The only inline colour is each row's product accent (`--sb-accent` = `--t-sb-accent-azure|green|amber`, typed `SidebarAccent`).
- Brand: the landing nav lockup (cube `crag-mark` + "GRANITE CRAG").
- Footer card, two rows: avatar + name/email (the link to `/my-account`), then the action row with `ThemeToggle` (accessible name "Switch to dark theme") and "Sign out".
- Collapsed (desktop): the theme switch rides a slim icon tab under the collapse tab.
- Mobile (< 768px): a topbar (menu · lockup · icon switch) opens the drawer. Esc or the scrim closes it.
- Sidebar blues are the brand family through tokens (`--t-sb-accent-azure`; the sign-in button uses `--brand-btn-*`).
- Group open state persists in `localStorage` (`sidebar_groups_open`). A group opens by itself when the current route is inside it.

### Auth (`src/components/auth/`)

See §4.

### UI primitives (`src/components/ui/`)

All of them draw from theme tokens only (no hex), so they read right in both themes.

| Component | Summary | Used today |
|---|---|---|
| `Select` | The dropdown. Every select in the app. See "`Select` (all dropdowns)" below | Everywhere |
| `Spinner` / `CenteredSpinner` | Animated SVG ring, sizes `xs`, `sm`, `md` (default), `lg` | Everywhere |
| `Toast` / `ToastContext` | `useToast()` → `{ toast, toastOk, toastErr }`. Variants success / error / warning / info. Auto-dismiss after 4 s. Bottom-right stack | Everywhere |
| `Button` | `variant: 'primary' \| 'ghost' \| 'danger' \| 'success'`, `size: 'xs' \| 'sm' \| 'default'`, `loading`, `icon` | Only `Pagination` and the unrendered `ApiDidCard` |
| `Badge` | `variant`: statuses, account types, directions, traffic grades | Only the unrendered `TrunkCard` / `ApiDidCard` |
| `FormField` | `as: 'input' \| 'select' \| 'textarea'`: label, field, hint, error. `as="select"` is the themed `Select` (`value`, `onChange(value)`, `options`, not `<option>` children) | Imported nowhere |
| `Modal` | `open`, `onClose`, `title`, `children`, `footer`, `maxWidth`. Closes on Escape, traps body scroll. Elevation 2 (`--t-shadow-modal`, `--t-scrim`) | Imported nowhere |
| `Card` / `CardTitle` | Raised theme panel (`.glass-surface`) | Imported nowhere |
| `StatCard`, `TabBar`, `Table` family, `Pagination` | Older primitives | Imported nowhere |

Live pages build on the daylight `dl-*` classes (`src/index.css`), the dashboard's own `pages/dashboard/Card.tsx`, the layout kit (§20) and page dialogs (`VmDialog`, the `.rcf-dialog` classes). Before using an unused primitive above, check it in both themes: it has not been exercised by a live page.

```typescript
const { toastOk, toastErr } = useToast();
toastOk('Number updated');
toastErr(err.message);
```

### `Select` (all dropdowns)

Files: `src/components/ui/Select.tsx` + `src/styles/select.css` (`ui-select-*`).

**Rule: never render a native `<select>`.**

- Why: its popup is drawn by the OS (macOS paints its own light menu over the dark theme) and no CSS reaches it.
- Enforced: ESLint errors on `<select>` (`no-restricted-syntax` in `docker/ui/app/eslint.config.js`). Exempt: `Select.tsx` and the landing's own `pages/landing/LandingSelect.tsx`.

**Contract** (`V extends string`; numbers go in as `String(id)` and come back out with `Number(v)`):

```ts
interface SelectOption<V> {
  value: V; label: string;   // label = trigger text + row
  hint?: string;             // dimmer text on the row ("Suspended", "SIP Trunking")
  disabled?: boolean;        // shown, never picked, skipped by the keyboard
  group?: string;            // consecutive options sharing it go under one uppercase header
  keywords?: string;         // extra text for search + type-ahead (e.g. bare digits)
  pinned?: boolean;          // stays at the top while searching ("All customers")
  divider?: boolean;         // hairline AFTER this row
}
<Select
  value={v /* V | '' */} onChange={(v: V) => …} options={opts}
  placeholder id aria-label aria-labelledby aria-describedby
  disabled invalid required name        // name → a hidden <input> (FormData)
  searchable /* 'auto' (> 10 options) | true | false */ searchPlaceholder emptyText loading
  className /* TRIGGER class */ menuClassName size /* 'sm' | 'md' */ menuMinWidth align /* 'start' | 'end' */
  style title data-*                    // extensions: trigger inline style, tooltip, data-* (e.g. data-autofocus)
/>
```

| Prop behaviour | Detail |
|---|---|
| `value` is `''` or matches no option | Shows the placeholder (in `--t-field-placeholder`) |
| An option whose value IS `''` ("All products") | A real option; shows its label |
| `onChange` | Fires only when the value changes, like a native change event |
| `required` | Sets `aria-required` only. It does not block native form submission; every form here validates in JS |
| `size="sm"` | Only shrinks the default skin and the menu rows |
| `loading` | Adds a "Loading…" row under whatever options are already there |

**Converting a native select**

| Native | Becomes |
|---|---|
| `<option value="" disabled>Pick…</option>` | `placeholder` |
| `<optgroup label>` | `group` on its options |
| Option text | `label`. Move a " · SIP Trunking" / "(suspended)" suffix into `hint` |
| A big option list | Memoise it (`useMemo`) |

**Keeping the page's closed look — `className`**

- Pass the class the native select had (`className="dl-input vm-scope-select"`). The closed control then looks as before: border, background, padding, radius, font, height. Verified equal for `dl-input`, `dl-input vm-scope-select`, `rcf-input`, `ad-scope-select` in both themes.
- `className` REPLACES the default skin (`.ui-select-default` = the `.dl-input` look, used only when no class is passed). So pass the full skin, never just a layout class.
- The trigger's own reset sits in `@layer components`, so any page class or Tailwind utility wins.

What changes because the trigger is a `<button>`:

| Area | What breaks or changes | Do this |
|---|---|---|
| Element-keyed selectors | `select.dl-input`, `select.rcf-input`, `select.form-control`, `.cqf-field select.dl-input`, `.rcfd-sort select`, `.x option` / `optgroup` no longer match | Re-key them on the class (`.cqf-field .dl-input.ui-select-trigger`). `select.dl-input`'s `appearance`, `cursor`, `padding-right: 32px` and chevron are rebuilt by the component, so it needs nothing |
| Chevron | It is the component's: a flex child (the `--dl-select-chevron` glyph, `--t-text-dim`) on the trigger's right padding, 12px in on `.dl-input`, exactly where the native one sat | A class that reserved room for a background chevron (`padding-right: 28–38px`, inline `padding: '4px 28px 4px 8px'`) sets its right padding to the old `background-position` offset. Remove the class's `background-image` chevron (`.cvp-select`) and any sibling caret element (`.ad-scope-caret`), or there will be two. Recolour with `--ui-select-chevron-color` on the class (e.g. `var(--t-accent-text)` for the `--t-chevron` look) |
| Width | Like a native select: as wide as its longest option (hidden sizer copies of the longest labels + the placeholder) | The page's width rules win; the label truncates with an ellipsis |
| Disabled | `:disabled` | Page `.x:disabled` rules apply |
| Invalid | `aria-invalid` + a `--t-danger-solid` border (beats `.dl-input` hover / focus) | |
| Focus while a SEARCHABLE menu is open | Focus is in the search box, so the trigger shows the field focus look through `.ui-select-trigger--open` | A page with its own focus look (the granite band, the amber banner) overrides `.its-class.ui-select-trigger--open` |

**The menu**

- Look: a raised panel (`--t-surface-raised`, 1px `--dl-ctl-border`, `--dl-pop-shadow`, 10px radius, 4px padding). Rows in `--t-text` at the body size (14px); hints `--t-text-dim`; highlight `--ui-select-hl`; selected = the `.rcf-didpick-opt-on` accent-line wash + a `Check`; disabled `--t-text-faint`; group headers and dividers are `--t-line` hairlines.
- Rows truncate, with the full text in `title`. Rows are ≥ 40px on phones and touch.

| Behaviour | Detail | Why |
|---|---|---|
| Portal | `position: fixed`, z-index 1300 (above every dialog at ≤ 1200, below toasts at 9999), portaled to `<body>`. When the trigger is inside an `aria-modal="true"` dialog, it is portaled INTO that dialog | An aria-modal dialog hides everything outside it from assistive tech |
| Position | Placed from the trigger's rect: at least the trigger's width, up to 420px for long labels (`menuMinWidth` raises the floor; `align="end"` lines up the right edges); ≤ 320px tall with the highlighted row kept in view; flipped up when there is more room above; clamped 8px inside the viewport | |
| Following | It follows scroll (any scroller) and resize, re-places after a dialog's entry animation (a transformed host is corrected for), and closes once the trigger scrolls out of the viewport or out of its card / `ScrollArea` | |
| Forced theme | The menu carries the trigger's nearest `data-force-theme` (the granite `DashboardHeader` columns pin `dark`), so a menu opened from the band is dark on the light theme. It also copies the trigger's font family | The menu is outside the pinned subtree |
| Tokens it may use | ONLY tokens declared on `:root` + `[data-force-theme]` (`--t-*`, `--dl-*`, its own `--ui-select-*`). `menuClassName` rules must not use scope-keyed page tokens (`--vm-*`, `--dlx-*`) | Those do not exist out in the portal (§18.7) |
| Presses inside the menu never reach the page | pointerdown / mousedown / click stop at the menu. An enclosing popover's outside-click handler (CallsFilterBar's "More") does not close; a clickable card does not fire. Focus never moves into the list | Same as a native select's OS menu |
| Esc in a dialog | With the menu open, Esc closes only the menu (stopped before `Modal` / `VmDialog` / overlay `document` listeners). With it closed, Esc reaches the dialog | |
| Tab in a dialog | Tab from the search box puts focus back on the trigger first | The dialog's Tab trap then sees focus inside the dialog |
| Autofocus | `data-autofocus` is forwarded, so `VmDialog` autofocuses the trigger | |

**Keyboard (ARIA APG select-only combobox)**

The trigger is `<button role="combobox" aria-haspopup="listbox">`. Focus stays on it, with `aria-activedescendant`.

| State | Keys |
|---|---|
| Closed | ↓ / ↑ / Enter / Space / Alt+↓ open on the selected option. Home / End open on the first / last. A printable key opens on its type-ahead match |
| Open | ↑ / ↓ (no wrap; disabled rows skipped), Home / End, PageUp / PageDown (10). Enter / Space pick (a Space inside a type-ahead word is part of it). Alt+↑ picks. Esc closes (focus stays). Tab closes and moves on. Letters type-ahead (label or keyword prefix; "ccc" cycles) |
| Pointer | Click toggles; a row click picks; an outside press closes |

**Searchable** (`searchable`, default `'auto'` = more than 10 options; the 500-customer list stays smooth)

- Opening moves focus into a search box (`role="combobox"`, `aria-controls` the listbox, `aria-activedescendant`).
- Typing filters label + hint + keywords: case-insensitive substring.
- **Pinned** options stay at the top while searching; then the matches, in the list's own order.
- "No matches" (`emptyText`) shows when none match, under any pinned rows. The match count is announced.
- The first real (non-pinned) match is highlighted, so Enter picks it. ↑ / ↓ / PageUp / PageDown move.
- Typing on a closed searchable trigger opens it with that key in the box.
- On close (pick, Esc, Tab, outside press) focus returns to the trigger.

**Action menus** (a pick DOES something instead of setting a value; the IVR "Add a message…" list)

- `value=""` + `placeholder` = the prompt. Every pick fires `onChange` and the trigger reads the prompt again.
- Give its placeholder the trigger's own colour (`.ivr-add-select .ui-select-placeholder { color: inherit }`), so it reads as a label like the native first option did.

**Inside the IVR builder (React Flow): add `nokey`** to the trigger's class (`"dl-input vm-input-full nokey"`).

- What breaks without it: Backspace on a focused dropdown deletes the block whose panel it sits in.
- Why: React Flow's document-level Delete / Backspace (delete the selected block) and Space / Shift handlers skip inputs, selects and `.nokey` elements. A native `<select>` was skipped as an input; a `<button>` trigger is not.
- The builder's own shortcuts (Esc deselect, ⌘Z) skip `role="combobox"` (`isTyping` in `flow/FlowBuilder.tsx`).
- Searchable menus need nothing more: focus is in their search `<input>`.

**CSS order (§20.8)**

- `select.css` is imported once in `src/main.tsx`, after the other global sheets, so the menu wins ties against them on every page (eager or lazy).
- The trigger's reset is layered, so the page class wins whatever the order.
- A `menuClassName` rule in EAGER page CSS needs one class more than the rule it overrides (`.ui-select-menu.x-menu`).

### SIP Ladder (`src/components/sip-ladder/`)

The SIP ladder diagram that `TroubleshootingPage` uses to draw one correlated call's signaling. Public surface (through `index.ts`): the `<SipLadder>` component plus the `LadderLayout`, `LadderMessage`, `LadderNode` types.

| File | What |
|---|---|
| `SipLadder.tsx` | Main component. Props: `{ messages: HomerSearchResult[], correlations: Record<string, string[]> }`. Renders endpoint columns (carrier / load balancer / SBC / media server) and time-ordered message arrows. Owns selected-packet state and node role labels and colours. |
| `SipMessageRow.tsx` | One message row: arrow between source and destination columns, method/status label, retransmission and time-delta markers. Exports `TIMESTAMP_COL_WIDTH`. |
| `PacketDetailPanel.tsx` | Inline packet inspector for the selected message. Parses `raw_msg` into start line, headers (highlighting Via, Record-Route, Contact, From/To, Call-ID, CSeq, Session-Expires…) and SDP (c=, m=, codecs, ports). |
| `sipLadderLayout.ts` | `computeLayout()`: raw `HomerSearchResult[]` + correlations → `LadderLayout` (ordered nodes, processed messages, A-leg/B-leg Call-ID sets, duration). Handles node ordering and B-leg column splitting. |
| `ladderOrder.ts` | `orderLadderColumns()`: the canonical column ordering that `computeLayout` uses. |
| `sipLadderTypes.ts` | `NodeRole`, `LadderNode`, `LadderMessage`, `LadderLayout` types. |
| `sipLadderUtils.ts` | `LADDER_COLORS`: the ladder's one colour object. Every value is a `var()` string (`--t-*` theme tokens + the `--ladder-*` page tokens), so the ladder follows light/dark with no re-render. `ladderMix(color, pct)` builds translucent variants (`color-mix()`, never a hex-alpha suffix). Plus `classifyNodeRole`, `formatTimeDelta` and related helpers. |
| `sipLadder.css` | The `--ladder-*` page tokens (§18.5), scrollbar pseudo-elements and the opaque sticky-header paint: what inline styles cannot express. |
| `sipUtils.ts` | SIP parsing helpers (method/status extraction, leg detection, retransmission detection). |
| `ladderOrder.assert.ts`, `sipLadderFidelity.assert.ts` | Dev-only self-tests (§21). |
| `index.ts` | Barrel export. |

- Node names are pre-aliased by heplify-server (for example "BW-NY", "SBC-1", "FreeSWITCH"). The frontend resolves no IPs.
- Theming: arrows, heads and markers paint through `style={{ fill, stroke }}` or `currentColor`, never the SVG `fill=` / `stroke=` attributes (§18.3 rule 5).
- Message hues keep their meaning in both themes: A-leg INVITE azure, B-leg amber, 1xx violet, 2xx green, 4xx/5xx red, ACK teal, BYE slate.

Related: `src/components/pcap/PcapExportControl.tsx` (PCAP download in the call panel) and `src/components/stir/` (`AttestationChain.tsx`, `attestationColors.ts`).

### Icons (`src/components/icons/ProductIcons.tsx`)

Named wrappers around `lucide-react` icons. All accept `size?: number` (default 18): `IconRCF`, `IconTrunk`, `IconAPI`, `IconIVR`, `IconDocs`, `IconAdmin`, `IconSignal`, `IconTroubleshoot`, `IconVoicemail`, `IconMyAccount`.

### Entity cards

| Component | File | State |
|---|---|---|
| `TrunkCard` | `pages/TrunkCard.tsx` | Imported nowhere (`TrunksPage` does not use it). Not converted to theme tokens (§18.8). |
| `ApiDidCard` | `pages/ApiDidCard.tsx` | Imported nowhere (`ApiDidsPage` does not use it). Not converted to theme tokens (§18.8). |

These files do not exist: `pages/RcfCard.tsx`, and everything under `pages/admin/` (`CarrierCard`, `TierCard`, `CustomerExpandedView`, `SbcDistribution`, `CustomerUcaasSection`, the SIPp pages). Do not reference them.

### Admin customer pickers (`AdminCustomerPicker`)

**Every staff customer picker is `src/components/AdminCustomerPicker.tsx`.**

- It is the themed `Select` with **"All customers" pinned on top** (it stays while searching, with a hairline under it).
- Then the customers, sorted by name (case-insensitive). The account type is the row hint ("SIP Trunking"; "SIP Trunking · Suspended" when not active). The id is a search keyword.
- `searchable='auto'`: a search box past 10 rows.

**Contract**

| Prop | Meaning |
|---|---|
| `value: number \| 'all' \| null` | `null` = the placeholder "Select a customer…" |
| `onChange(next: number \| 'all')` | |
| `customers` | The page's own list: `useAdminCustomers().data`, or a subset. The dashboard and RCF console list call forwarding customers; Reporting lists the reportable ones. The raw `Customer` type fits too |
| `loading` | A "Loading…" row |
| `error` | A disabled "Customers couldn't load" row. All still works |
| `includeAll` | Default true. False ONLY where "all" means nothing, e.g. a new mailbox's owner |
| `valueLabel` | Names a value that is not in the list. Default "Customer #<id>", so `?customer=999` stays selectable |
| `id`, `className`, `title`, aria | The `Select` trigger props. `className` is the page's FULL trigger skin. The visible label stays the page's own (`<label htmlFor={id}>`) |

**Where it is used**

| Page | Trigger class | Label | Note |
|---|---|---|---|
| Dashboard + RCF console band (`AdminScopeSelect`) | `.ad-scope-select` | "Viewing" | |
| Calls & Quality | `dl-input` | "Customer" | All = `customer_id: ''` |
| Reporting | `dl-input rpt-headpick-select` | "Customer" | |
| Voicemail | `dl-input vm-scope-select` | "Viewing" | |
| IVR | `dl-input ivr-scope-select` | "Customer" | |

**Prompt-first pages** (RCF console, Voicemail, Reporting, IVR)

| URL | Shows |
|---|---|
| no `?customer` | The header with the picker on its placeholder, and a "Select a customer to see their …" card. Nothing loads |
| `?customer=all` | The All customers view |
| `?customer=<id>` | That customer |

- Voicemail, Reporting and IVR share `src/components/AdminScopePrompt.tsx`: the daylight `dl-panel` + `dl-center` page state (`asp-` in `styles/admin-scope.css`). It names the page's picker label.
- The RCF console keeps its `ad-prompt` card (the granite dashboard family).
- The dashboard has no prompt: All customers is its default.

**The "View as Customer" picker** (`src/components/preview/CustomerPreviewPicker.tsx`; sidebar banner `cvp--dark`, `PreviewPrompt` `cvp--light`)

- The same component with `includeAll={false}` and `searchable`.
- Previewing is always ONE customer. Never add "All customers" there.

**Trigger skins re-keyed for the `<button>`**

| Skin | Padding | Chevron | Removed |
|---|---|---|---|
| `.ad-scope-select` | `0 14px` | `--t-band-text-soft` | The old `.ad-scope-caret` |
| `.cvp-select` | `0 9px` | Banner: `--t-sb-banner-field-focus`. Light: `--t-accent-text` | Its background chevron |

Both override `.x.ui-select-trigger--open` with their own focus look, using one class more than `select.css`, which loads after them.

---

## History

| Date | Change |
|---|---|
| 2026-08-10 | `RcfCard` removed (RCF daylight console). |
| 2026-08-20 | `pages/admin/*` components removed (`CarrierCard`, `TierCard`, `CustomerExpandedView`, `SbcDistribution`, …). |
| 2026-10 | SIP Trunking moved from Products to Coming Soon. The sidebar's Documentation group removed. |
| 2026-10-19 | Sidebar reorganised: Dashboard top-level, Insights group. |
| 2026-10-24 | Sidebar themed. The mobile topbar, hidden by an inline `display:none` since April, works again. |
| 2026-10-27 | One themed `Select` for every dropdown, with the ESLint guard. One `AdminCustomerPicker` with "All customers" on top. |
| 2026-12-22 | Moved here from `docker/ui/CLAUDE.md`; `Select` and picker text restructured; primitive usage checked against imports; `Select` sizes verified against the code. |
