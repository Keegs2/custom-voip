# Portal reference: layout

Part of the portal guide (`docker/ui/CLAUDE.md`). Holds §20.

## Start here

**What it covers**

- How every signed-in page is organised: one-row header, optional scope bar, balanced rows of cards, expandable detail.
- The layout kit in `src/components/layout/kit/` and its CSS, `src/styles/layout-kit.css` (`lk-` classes).
- This governs organisation only. Colours, type, surfaces, radii and shadows stay as `docker/ui/docs/THEMING.md` defines them.

**Rules**

| Rule | Why |
|---|---|
| The header is ONE row at desktop (`CompactHeader`, or the dashboard's granite band). | The page's main content must be on the first screen. |
| Cards side by side are one height. Pick a leader; the others grow (`.lk-grow`) or follow (`.lk-follow`). | No short card beside a tall one. Followers without a leader collapse. |
| A card body caps at ~440px or 8 table rows, then scrolls inside or shows "Show all N". | A long card pushes everything else below the fold. |
| A `MasterDetail` page ends with it, and the shell's bottom padding equals `bottomGap`. | Otherwise the page scrolls by the difference (§20.8). |
| Breakpoints are container queries, never viewport media queries or Tailwind `md:*`. | The content column sits beside a 240px sidebar. |
| Never collapse the primary content, an error or warning, or copy a contract says to show. | §20.4. |
| No horizontal page scroll at 390px. | Tables pan inside their panel instead. |
| A page that `App.tsx` imports eagerly overrides kit rules with one more class. | Its CSS loads before the kit's and loses ties (§20.8). |

**Read next**

| Task | Section |
|---|---|
| Structure a new page | §20.1, §20.2 |
| A row of cards has uneven heights | §20.3 |
| Decide what to hide behind "Show all" or a disclosure | §20.4 |
| Look up a kit component's props | §20.5 |
| Make it work at 820 and 390 px | §20.6 |
| Accessibility of the kit | §20.7 |
| Something overflows, collapses or loses a CSS tie | §20.8 |
| Convert an existing page | §20.9 |
| How a specific page is laid out | `docker/ui/docs/PAGES.md` |

**What you can run.** There is no visual harness in this repository. Check a page with `npm run dev` (from `docker/ui/app`) at 1440 × 900, 820 × 1180 and 390 × 844 in both themes, using the browser's device toolbar. The scratch screenshot tool that older notes call "the harness" is not available.

Verified 2026-12-22 against `src/styles/layout-kit.css` and the kit components: the kit variables (`--lk-gap` 16px, `--lk-card-cap` 440px, `--lk-follow-min` 200px), the `BalancedGrid` stack widths (560 / 760 / 960px), the `CompactHeader` wrap points (760 / 420px), and the `MasterDetail` defaults (list `minmax(280px, 360px)`, min height 460px, bottom gap 24px, stacks below 720px with the list capped at `min(50vh, 440px)`). The height budgets in §20.2 (header ≤ 110px, scope bar ≤ 56px, tabs ≤ 48px, KPI row ≤ 140px) and the content-column widths in §20.6 are design targets, not values in the code; they can only be checked in a browser.

Section numbers are the ones code comments cite as "`docker/ui/CLAUDE.md` §N". Do not renumber them. The entry guide is `docker/ui/CLAUDE.md`.

Paths that start with `src/`, `scripts/` or `public/` are relative to `docker/ui/app/`. Paths that start with `pages/`, `components/`, `styles/`, `flow/`, `api/`, `types/` or `utils/` are relative to `docker/ui/app/src/`.

---

## 20. Layout — balanced, compact, expandable

Owner direction: every signed-in page is **even and compact** —
a user sees everything that matters at a glance, and opens expandable areas
for more detail. This section governs **organisation only**: colours, type,
surfaces, radii and shadows stay exactly as §15/§18 define them. The kit is
structure; the page keeps its own surfaces (`.dl-panel`, the dashboard
`Card`, `components/ui` Card).

### 20.1 Page skeleton

```
.dl-scope (canvas) › shell
 1. Header ............ ONE row at desktop: <CompactHeader> (or the dashboard's granite band)
 2. Scope bar ......... optional, ONE slim row (≤ 56px): pickers + key facts (e.g. voicemail's mailbox bar)
 3. Tabs .............. optional rail (`dl-tabs`), margin-bottom 14px
 4. Body .............. rows of cards, each row ONE height (BalancedGrid / a page grid with kit classes)
                        OR a <MasterDetail> (list | open item), bounded to the first screen
 5. Secondary ......... expandable rows (<Disclosure>): rarely-changed settings, glossaries, staff blocks
```

Importance runs top to bottom. Nothing a user needs for the page's main task
sits below the fold.

### 20.2 Above the fold at 1440 × 900

- Header ≤ 110px tall (crumb, title + inline badges, ≤ 2-line subtitle on
  the left; tools · stats · primary action on the right, all one row).
  Scope bar ≤ 56px. Tabs ≤ 48px. A KPI row is ONE row (≤ 140px).
- The page's primary content must be visible without scrolling: the list
  and the open item (master–detail), the KPIs and the first card row
  (dashboards), the first rows of the main table.
- Primary actions must be visible without scrolling: the page's primary
  button, the open item's actions (pin them in the pane's footer), the Save
  of the main form.
- A MasterDetail page fits the screen exactly: the panes end 24px above the
  bottom edge and the page does not scroll (§20.8).

### 20.3 How tall a card may run

- Cards side by side are **one height** (grid stretch). Never a short card
  beside a tall one — if their natural heights differ by more than ~25 %,
  give the row a leader and make the others grow or follow:
  - **leader** — the card whose content sets the row height (usually the
    widest / most important: a table, the greeting card);
  - **`.lk-grow`** — absorbs spare height (a chart whose bars can grow; the
    last card of a stacked column);
  - **`.lk-follow`** — takes the row's height and scrolls inside (lists:
    team, requests, paused numbers). Never make every card of a row a
    follower — followers need a leader.
- A card body runs at most ~440px (`--lk-card-cap`) or **8 table rows**
  before it caps (`.lk-cap`, scroll inside) or collapses behind
  "Show all N" (`useShowMore`). Short lists: 4–6 items, then "Show all N".
  Inside a follower: every item, scrolling.
- "Show all" on a card beside other cards expands **inside a capped scroll**
  (sticky column heads), so the card never pushes its row taller
  (dashboard numbers / customers tables: `.ad-tablewrap-cap`).
- Put the Save button on the same line as short forms (fields + submit in
  one row, `align-items: flex-end`) rather than on a row of its own.

### 20.4 What collapses by default

| Content | How |
|---|---|
| Glossaries, "What does this mean?", "How is this worked out?" | `<Disclosure variant="bare">` (or `row`) |
| Tables beyond ~8 rows, lists beyond 4–6 items | `useShowMore` + `<ShowMoreButton>` ("Show all N …" / "Show less") |
| Long text (transcripts, notes, descriptions) | `<ClampText lines={4}>` ("Show full transcript") |
| Secondary metadata (ids, extra timestamps, technical fields) | a one-line inline meta row; the rest in `title` tooltips or a Disclosure |
| Rarely-changed settings (PIN, storage limits) | `<Disclosure variant="row">` with the current value as `summary` |
| Admin-only blocks (staff tools, suspend / delete) | `<Disclosure variant="row">` + the amber Staff tag as `badge`; destructive actions KEEP their typed confirmation dialog |

**Never collapse:** the page's primary content and action; errors, warnings
and "full" / "paused" states (show them in the row's `summary`, toned);
privacy or legal copy a contract or plan says to show (e.g. the
transcription disclosure, §17 / plan §11.4).

### 20.5 The kit — `src/components/layout/kit` (import from the barrel)

CSS: `src/styles/layout-kit.css` (`lk-`), loaded once in `main.tsx`. Every
colour is a `--t-*` token; nothing to add for dark mode.

| Primitive | Use | API |
|---|---|---|
| `<CompactHeader>` | The page header, one row at desktop | `crumb?`, `title`, `titleAside?` (badges inline with the h1), `subtitle?` (≤ 2 lines, clamped), `tools?` (scope pickers / filters), `stats?: {label, value, title?}[]` (a `<dl>`, figure over label, hairline dividers), `statsLabel?`, `actions?` (primary, last), `className?` |
| `<Disclosure>` | An expandable section: summary row → content | `title`, `summary?` (one line, open or closed), `count?`, `badge?`, `icon?`, `actions?` (on the row, OUTSIDE the toggle), `headingLevel?` (default 3), `variant?: 'card' \| 'row' \| 'bare'`, `defaultOpen?` / `open?` + `onOpenChange?`, `persistKey?` (`<page>:<section>`), `lazy?` (mount on first open), `className?`, `contentClassName?` |
| `useShowMore(items, limit, resetKey?)` + `<ShowMoreButton>` | First N rows, then expand | hook → `{ visible, expanded, needed, total, hiddenCount, toggle, setExpanded, listId, buttonProps }`; put `id={listId}` on the `<tbody>`/`<ul>`, render `<ShowMoreButton {...buttonProps} noun="numbers" />` only when `needed`. Button: `noun?`, `moreLabel?`, `lessLabel?`, `variant?: 'link' \| 'bar'`. A new `resetKey` (filter / search) collapses |
| `<ClampText>` | First lines of a long text | `lines?` (4), `moreLabel?`, `lessLabel?`, `className?` (the text), `wrapperClassName?` (the box — put padding/tint HERE, not on the clamped text). Toggle appears only when the text is really cut |
| `<BalancedGrid>` | Side-by-side cards, one height per row | `columns?` (grid-template-columns, default 2 equal), `stackBelow?: 'sm' \| 'md' \| 'lg'` (container 560 / 760 / 960px), `gap?`, `followMin?`, `label?`. Children are the cells: a card (stretches) or a `<div className="lk-col">` stacking cards |
| `.lk-col` · `.lk-grow` · `.lk-follow` · `.lk-cap` | Structure classes for any grid (page grids too) | `.lk-col` = a cell stacking cards (flex column, `--lk-gap`); `.lk-grow` = absorbs slack inside a `.lk-col`; `.lk-follow` = height follows the row (CSS `contain: var(--lk-follow)`, active only where a grid sets `--lk-follow: size`; floor `--lk-follow-min`), must be a flex column whose scrolling part has `min-height: 0`; `.lk-cap` = body capped at `--lk-cap` |
| `<ScrollArea>` (`.lk-scroll`) | The scrolling part of a bounded pane / follower | `label?` (→ region), `focusable?` (tab stop when it holds no focusable children), `maxHeight?` (`--lk-scroll-max`, for stacked layouts), `className?`, `id?` |
| `<MasterDetail>` | A list and the open item, equal-height panes bounded to the first screen | `list`, `detail`, `listLabel`, `detailLabel`, `listWidth?` (default `minmax(280px, 360px)`), `listClassName?` / `detailClassName?` (surfaces, e.g. `dl-panel`), `minHeight?` (460), `bottomGap?` (24). Each pane is a flex column: wrap the scrolling part in `<ScrollArea>`, keep tabs / toolbars / an action footer outside it |
| `useViewportFit(ref)` | Writes `--lk-md-top` (document offset, layout position — ignores entry-animation transforms) | used by MasterDetail; re-measures on resize and when anything above changes size |
| `useOpenState` / `readOpen` / `writeOpen` | Disclosure state + its optional memory | localStorage key `crag_open:<persistKey>`, every access try/catch'd; storage is a convenience only — the page renders the same without it |

Page grids that are not a `BalancedGrid` (the dashboard's 12-column
`.ad-grid`) opt in with the classes: set `--lk-follow: size` on the grid
where it is multi-column and `none` where it stacks (§20.6). A `.lk-col`
follower shares out the row height only where the grid also sets
`--lk-follow-flex: 1 1 0` (BalancedGrid does, side by side); unset, it is
its natural height, so a stacked column never collapses it.

### 20.6 Responsive (1440 / 820 / 390)

All layout breakpoints are **container** queries on the kit's hosts (or the
page's own container), so they follow the space beside the 240px sidebar —
never viewport media queries, never Tailwind `md:*`.

| Width | Content column | Behaviour |
|---|---|---|
| 1440 × 900 | ~1100px | Multi-column rows, followers active, MasterDetail side by side and bounded to the screen, header one row, KPI rows of 6 |
| 820 × 1180 | ~520px (sidebar still shown) | `BalancedGrid` (md) stacks; MasterDetail stacks (list first, its ScrollArea capped at `min(50vh, 440px)`, detail at natural height, actions under it); CompactHeader's right side wraps under the title; the dashboard drops to 2 → 1 columns, `.ad-col` dissolves (`display: contents`, dense flow), followers go natural with a 420px cap |
| 390 × 844 | ~340px | One column everywhere; header tools / actions full width, stats spread across (four or more figures go two per row, labels may wrap); KPIs 2-up; no horizontal page scroll |

### 20.7 Accessibility

- **Disclosure** — a real `<button>` inside a heading (`headingLevel` keeps
  the outline right), `aria-expanded` + `aria-controls`; the content is a
  `role="region"` labelled by the button; closed content is
  `visibility: hidden` (not focusable, not read). Never put buttons or
  links inside the toggle — use `actions`.
- **ShowMoreButton** — `aria-expanded` + `aria-controls` = the list's id;
  "Show less" scrolls the button back into view.
- **ClampText** — the full text is always in the DOM (find, copy, screen
  readers); the toggle has `aria-expanded` / `aria-controls`.
- **ScrollArea** — a meaningful region gets `label`; one that may hold only
  text gets `focusable` (keyboard scrolling, WCAG 2.1.1).
- **MasterDetail** — two labelled sections, list before detail in the DOM;
  pinned action footers stay inside the detail section.
- **CompactHeader** — one `h1`; stats are a `<dl>` (read "Unread 5").
- Motion: only the disclosure height and chevrons animate, never under
  `prefers-reduced-motion`. Focus rings follow §18.3 rule 9.

### 20.8 Gotchas (learned in the pilots)

- **A MasterDetail page must end with it**, and the shell's bottom padding
  must equal `bottomGap` (voicemail: `.dl-shell.vm-shell { padding-bottom:
  24px }`). Otherwise the page scrolls by the difference. (In a full-page
  screenshot the viewport grows to the document height, which grows the
  panes with it: a capture taller than 900px means this.)
- **Followers need a leader.** `contain: size` gives a follower no height of
  its own (only `--lk-follow-min`); a row of followers collapses to the
  floor. Turn followers off where the layout stacks (`--lk-follow: none`).
- **Nested auto-fit grids inside a Disclosure** overflow the row unless the
  disclosure's column is pinned (an implicit `auto` grid column sizes to the
  content's min-content). The kit pins it to `minmax(0, 1fr)` — keep it.
- **Clamp padding:** padding on a `-webkit-line-clamp` element lets the next
  line peek out; pad the wrapper (`ClampText wrapperClassName`).
- **Class names:** kit classes are `lk-*`; page classes keep their page
  prefix. Check for an existing class before naming a new one (voicemail
  already had `.vm-more` for "Load more").
- Spans (`ad-span-*`) are ignored inside a flex `.lk-col` / `.ad-col` —
  put the span on the column, not on the cards in it.
- `useShowMore(items, Number.POSITIVE_INFINITY)` = "show everything" (a
  follower lists every item); `needed` is then false.
- **CSS order:** `main.tsx` imports `App` before the global sheets, so the
  CSS of pages `App.tsx` imports EAGERLY (dashboard, RCF, My Account,
  Guides…) is injected BEFORE `index.css` / `layout-kit.css` and loses
  every equal-specificity tie to `dl-*` / `lk-*` rules. Tune a kit or
  `dl-*` rule from such a page with one more class (`.gd-scope .lk-…`,
  `.ma-head .lk-stats`). Lazy pages load later and win ties.
- **A stacked `.lk-col` follower** keeps its natural height: the kit only
  gives it `flex: 1 1 0` through `--lk-follow-flex`, which BalancedGrid sets
  side by side. A page grid that wants `.lk-col` followers to share the row
  sets both `--lk-follow: size` and `--lk-follow-flex: 1 1 0` in its
  multi-column query.

### 20.9 Roll-out checklist (per page)

1. Capture the BEFORE (1440 wide, dark + light) and note: header rows,
   short-beside-tall cards, columns that run long, page height.
2. Header → `<CompactHeader>` (or confirm the existing band is one row).
3. Scope / filter bars → one slim row.
4. Each row of cards: pick the leader; others `.lk-grow` / `.lk-follow`;
   cap bodies at 8 rows / ~440px; "Show all N" on long lists.
5. A list + item page → `<MasterDetail>`; pin the item's actions in its
   footer; end the page with it (§20.8).
6. Glossaries, rarely-changed settings, staff blocks → `<Disclosure>` with
   a `summary` of the current value; persist with `<page>:<section>` keys.
7. Every persona (tenant, readonly, admin console, admin `?customer=`,
   admin View as Customer) and every empty / loading / error state.
8. At 1440×900, 820×1180, 390×844, dark + light (`npm run dev`): no
   sideways page scroll, no new console errors; `npm run build`, `npx eslint <files>`,
   `node scripts/check-theme-tokens.mjs`.

---

## History

| Date | Change |
|---|---|
| 2026-10 | Owner direction: every signed-in page even and compact, with expandable detail. |
| 2026-10-26 | The layout kit and this rulebook. Pilots: Visual Voicemail and the dashboards. Then every signed-in page (RCF, Reporting, My Account, Calls & Quality, Troubleshooting, Guides, API Reference, IVR). |
| 2026-12-22 | Moved here from `docker/ui/CLAUDE.md`; harness wording replaced with what can be run; kit values verified against the CSS. |
