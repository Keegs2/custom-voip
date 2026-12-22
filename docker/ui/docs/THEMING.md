# Portal reference: design conventions and theming

Part of the portal guide (`docker/ui/CLAUDE.md`). Holds §15 and §18.

## Start here

**What it covers**

- §15: which tool to use for layout, colour, status, elevation and fonts.
- §18: the light / dark theme: mechanism (18.1), every token (18.2), the rules (18.3), conversion checklists (18.4), page palettes (18.5), shared classes (18.6), rendering gotchas (18.7), the allowed literal colours (18.8).

**Rules** (the numbered rules in §18.3 are the full set)

| Rule | Why |
|---|---|
| No colour literals in page CSS or TSX: no hex, `rgb()`, `hsl()`, Tailwind palette colours. | They cannot follow the theme. |
| Every token resolves in BOTH themes. A new `--t-*` token goes in both blocks of `src/styles/theme.css` and in `THEME_TOKENS` in `src/styles/theme.ts`. | `node scripts/check-theme-tokens.mjs` fails otherwise. |
| Paint SVG through `style` or `currentColor`, not `fill=` / `stroke=` attributes. | The attributes do not reliably resolve `var()`. |
| Never feed `var()` strings to the Reporting PDF, a file or a `<canvas>`. | They cannot resolve them. Use the print hex twins or `useResolvedToken()`. |
| The landing page is always dark and keeps its own `--lg-*` palette. | It is theme-exempt by design. |
| A token that may sit under a `data-force-theme` pin is declared on `:root, [data-force-theme=…]`. | Scope-keyed tokens ignore the pin (§18.7). |
| Never remove a focus ring without a visible replacement. Hold WCAG AA in both themes. | Accessibility. |
| Fonts and layout do not change with the theme. | Only colour, elevation and glow do. |

**Read next**

| Task | Section |
|---|---|
| Which token for this colour | §18.2 |
| Convert a CSS or TSX file | §18.4 |
| A page needs its own colour | §18.3 rule 2, §18.5 |
| Charts, SVG | §18.3 rule 5 |
| Modals, portals | §18.3 rule 6 |
| PDF, print, canvas | §18.3 rule 8 |
| Something renders a pixel off, or a pinned subtree has the wrong colours | §18.7 |
| The literal scan reports a colour | §18.8 |

**What you can run** (from `docker/ui/app`, Node only, no install):

```bash
node scripts/check-theme-tokens.mjs                    # tokens in sync between theme.ts and both blocks of theme.css
node scripts/check-theme-tokens.mjs --literals <files> # list colour literals left in the given files
```

To look at a page in both themes, run `npm run dev` and use the sidebar's theme switch. The "screenshot harness" that older notes mention is not in this repository.

Verified 2026-12-22: every value in the §18.2 tables was compared with `src/styles/theme.css` (157 tokens, each in both themes) and matches. The contrast figures in §18.3 rule 10 were recomputed by hand from those values; no script in the repo computes contrast.

Section numbers are the ones code comments cite as "`docker/ui/CLAUDE.md` §N". Do not renumber them. The entry guide is `docker/ui/CLAUDE.md`.

Paths that start with `src/`, `scripts/` or `public/` are relative to `docker/ui/app/`. Paths that start with `pages/`, `components/`, `styles/`, `flow/`, `api/`, `types/` or `utils/` are relative to `docker/ui/app/src/`.

---

## 15. Design System Conventions

The code mixes Tailwind utility classes, page CSS files (`src/styles/*.css`, one prefix per page: `ad-`, `rcfd-`, `vm-`, `cq-`…) and inline styles.

| Concern | Use | Never |
|---|---|---|
| Structural layout (flex, grid, gap, margin, padding) | Tailwind classes through `cn()`, or page CSS. Load-bearing responsive layout is hand-written `@media` / container queries | Tailwind `md:*` for load-bearing layout |
| Colour, borders, shadows, glow | THEME TOKENS ONLY: a `--t-*` custom property from `src/styles/theme.css`, defined for light AND dark (§18) | Hex, `rgb()` / `rgba()`, or Tailwind palette colours (`text-red-400`, `bg-blue-500/10`…) in new or touched code. They cannot follow the theme |
| Colour in CSS | `var(--t-text-dim)` | |
| Colour in TSX | The typed `T.*` / `TONE.*` / `CHART.*` strings from `src/styles/theme.ts` (`style={{ color: T.textDim }}`) | A raw custom-property string |
| Colour in a Tailwind arbitrary value | `text-[color:var(--t-text-dim)]` (keep the `color:` hint) | |
| Brand blues | The `--brand-*` family (`src/index.css` `:root`: azure `#2f7df6`, azure-deep `#1d63dd`, azure-bright `#4f92ff`, cobalt `#113398`), reached through the accent roles: `--t-accent` (fills), `--t-accent-line` (indicators, rings), `--t-accent-text` (links, accent text), `--t-accent-tint` / `-wash` / `-border` | Tailwind blue `#3b82f6`. `src/styles/brand.ts` hex is print/PDF-only (§18) |
| Alpha variants of a token | `color-mix(in srgb, var(--t-accent) 12%, transparent)`; in TS `tMix('accent', 12)` | `${hex}22` suffixes |
| Status (good / warning / bad / info / neutral) | `--t-{ok,warn,danger,info,neutral}-{fg,bg,border,solid}`; in TS `TONE.ok.fg` … Grade *logic* stays in `pages/calls/quality.ts` | A threshold or status colour invented in a component |
| Elevation | canvas (`--t-canvas-bg`) → panel (`--t-panel-bg` + 1px `--t-line` + `--t-shadow-card`) → raised (`--t-surface-raised` + `--t-shadow-pop` / `--t-shadow-modal`). Inputs sit in wells (`--t-field-*`) | |
| Fonts | Display: Archivo. Body: Public Sans (daylight scope) / IBM Plex Sans (app default). Mono: IBM Plex Mono | Changing a font with the theme |

Sidebar active rows: a product-accent gradient wash + accent border + soft accent glow + dot. Accents are tokens per theme: `--t-sb-accent-azure` for products / dashboard / reporting, `-green` for Calls & Quality, `-amber` for Troubleshooting. The alpha steps live in `src/styles/app-shell.css`.

---

## 18. Theming (light / dark)

The signed-in app has two themes. Fonts and layout never change between them; only colour, elevation and glow do.

| Theme | Look |
|---|---|
| **Light** | The daylight console: paper `#f4f6f9`, white cards, ink text, a white sidebar in the same family |
| **Dark** | The landing page's granite (`#070c16`): raised panels with a hairline border and a soft inner top highlight, cloud / mist text, azure fills with azure-bright lines, links and glow. The sidebar keeps its original dark colour |

**Sources of truth**

| File | Role |
|---|---|
| `src/styles/theme.css` | The tokens |
| `src/styles/theme.ts` | Typed names + helpers (`T`, `TONE`, `CHART`, `tMix`, `THEME_TOKENS`) |
| `src/contexts/ThemeContext.tsx` | The provider (`useTheme`, `useResolvedToken`) |
| `src/components/layout/ThemeToggle.tsx` | The toggle |
| `src/styles/app-shell.css` | Shell chrome |
| `docker/ui/app/scripts/check-theme-tokens.mjs` | The sync check |

### 18.1 Mechanism

| Topic | How it works | Rule |
|---|---|---|
| Where it lives | `<html data-theme="light\|dark">` plus `style.colorScheme` (native controls, scrollbars and date pickers follow). Tokens are defined on `:root[data-theme=…]` | Portals, modals and toasts inherit them with no scope class |
| Choice + default | An explicit pick persists in `localStorage` **`crag_theme`** (`'light'` / `'dark'`; every access try/catch'd). With no pick, the OS `prefers-color-scheme` decides and is tracked live. Other tabs follow through the `storage` event | `useTheme()` → `{ theme, source: 'user'\|'system', setTheme, toggleTheme, followSystem }` |
| No flash | An inline script in `index.html` sets `data-theme` (+ `data-landing`, + `colorScheme`) before first paint; `ThemeProvider` takes over on mount | Keep the script and `src/styles/theme.ts` in step (same key, same rules). If a CSP is ever added, allow the script by hash |
| Switching | One cross-fade (View Transitions where supported; skipped under reduced motion). `.theme-switching` on `<html>` suspends per-element transitions for two frames | Nothing animates out of step |
| Landing exemption | The public landing (`/`, signed out: marketing page, auth splash and `SignInModal`) is dark whatever the theme. `<html data-landing>` forces the dark token set and a dark color-scheme while `/` is on screen (`index.html` sets it before paint; `AppLayout` keeps it in step) | `landing.css` keeps its own `--lg-*` palette. Nothing in the theme layer reaches into `.landing-root` |
| Toggle | `ThemeToggle`: a real button named "Switch to dark theme" / "Switch to light theme", a sun/moon icon showing the destination, a visible focus ring | Seats: the sidebar footer's action row (icon + "Switch to dark", beside Sign out), the mobile topbar (icon), and a slim icon tab under the collapse tab while the desktop sidebar is collapsed |
| Fallback | `:root` without the attribute resolves to light | |

**Pinning a subtree: `data-force-theme="light|dark"`**

- On any element it re-declares that theme's whole token set (and `color-scheme`), so the subtree renders in that theme whatever `<html>` says.
- Use it for surfaces that are one theme by design:
  - the granite `DashboardHeader` band's two content columns (`"dark"`). Its scope dropdown and every token-based child stay dark on the light theme. A `Select` menu, though portaled, carries the pin (§8);
  - a print / PDF preview (`"light"`).
- Re-declared under a pin: the `--rcf-*` aliases and the `:root`-declared page palettes (`--dl-*`, `--cq-*`… §18.5).
- NOT re-declared: scope-keyed palettes (`--vm-*`, `--dlx-*`). See §18.7.

### 18.2 Tokens

Naming: `--t-<role>[-<variant>]`; sidebar-only `--t-sb-*`. "Shorthand" =
a full `background` value (may carry gradients); "shadow" = a full
`box-shadow` list. `brand-*` = the `--brand-*` blues in index.css `:root`.
TS: `T.<camelCase>` (`T.textDim` = `'var(--t-text-dim)'`, `T.chart1` =
`'var(--t-chart-1)'`).

**Canvas, surfaces, lines**

| Token | Use | Light | Dark |
|---|---|---|---|
| `canvas` | page background colour | `#f4f6f9` | `#070c16` |
| `canvas-bg` | shorthand: the canvas incl. glow (`.dl-scope`, `.app-canvas`) | `#f4f6f9` | azure radial pool @ top-right + `#070c16` |
| `surface` | cards, panels, tables (a colour) | `#ffffff` | `#0f1727` |
| `panel-bg` | shorthand: a panel's full background | `#ffffff` | 5 % cloud sheen gradient + `#0f1727` |
| `surface-raised` | menus, popovers, tooltips, modals, toasts | `#ffffff` | `#151f33` |
| `surface-sunken` | wells, code blocks, inset areas | `#f7f9fc` | `#0a101c` |
| `tint` | subtle fill inside a panel (table heads, chips) | `#f7f9fc` | `#121b2d` |
| `tint-hover` | azure-leaning row/list hover | `#f2f7ff` | `#142036` |
| `hover` / `pressed` | neutral translucent state washes | ink 4 % / 7 % | cloud 8 % / 13 % |
| `scrim` | modal / drawer backdrop | `rgba(14,23,38,.34)` | `rgba(3,7,15,.72)` |
| `line` | borders, dividers | `#e2e8f2` | cloud 16 % (hairline) |
| `line-soft` | row rules, skeletons | `#edf1f7` | cloud 10 % |
| `line-strong` | emphasised borders, tracks, ghost buttons | `#cdd8e8` | cloud 28 % |

Surfaces are **opaque** in both themes (sticky headers and nested cards
must not show what scrolls beneath); lines are translucent hairlines on dark.

**Text**

| Token | Use | Light | Dark |
|---|---|---|---|
| `text` | body + headings | `#0e1726` | `#f2f6ff` |
| `text-strong` | display numerals, titles | `#0e1726` | `#ffffff` |
| `text-soft` | secondary text | `#46566f` | `#c6d3ea` |
| `text-dim` | labels, meta | `#5d6f8c` | `#97a8c6` |
| `text-faint` | decorative / disabled only (2.9:1 on light) | `#8b99b0` | `#6f7f9d` |
| `text-on-accent` | text on azure fills / solid status | `#ffffff` | `#ffffff` |

**Accent, focus, fields**

| Token | Use | Light | Dark |
|---|---|---|---|
| `accent` | fills: primary, selected, toggles, counts | brand-azure | brand-azure |
| `accent-hover` | fill hover/pressed; fills carrying small white text | brand-azure-deep | brand-azure-deep |
| `accent-line` | indicators, active borders, ticks, leading edges | brand-azure | brand-azure-bright |
| `accent-text` | links, accent text, accent icons | brand-azure-deep | brand-azure-bright |
| `accent-text-hover` | link hover | brand-cobalt | `#8ab6ff` |
| `accent-wash` | selected row / item background (opaque) | `#eef4fe` | `#172743` |
| `accent-tint` | chip / pill / active-tab fill | azure 9 % | azure-bright 14 % |
| `accent-border` | chip / pill / selected border | azure 24 % | azure-bright 36 % |
| `cobalt` | deep accent in gradients / secondary marks | brand-cobalt | `#6d8ff0` |
| `focus` | 2px focus outline colour (`--brand-focus-ring` aliases it) | brand-azure | brand-azure-bright |
| `focus-halo` | shadow: field focus halo | `0 0 0 3px` azure 16 % | `0 0 0 3px` azure-bright 30 % |
| `field-bg` | input / select background | `#ffffff` | `#0a101c` (well) |
| `field-border` / `-hover` | input border | `#c9d5e6` / `#a3b6d3` | cloud 28 % / 46 % |
| `field-placeholder` | placeholder text | `#9aa9c0` | `#6f7f9d` |
| `field-disabled-bg` | disabled field | `#f1f4f9` | `#0c1220` |
| `chevron` | `url()` select chevron in the accent-text colour | azure-deep svg | azure-bright svg |

**Status** — `fg` text/icon on a surface · `bg` + `border` pill/banner ·
`solid` dots, bars, accent edges. TS: `TONE.ok.fg` … (`StatusTone`).

| Tone | fg (L / D) | bg (L / D) | border (L / D) | solid (L / D) |
|---|---|---|---|---|
| `ok` | `#15803d` / `#6ee7b7` | green 10 % / emerald 12 % | 26 % / 34 % | `#16a34a` / `#34d399` |
| `warn` | `#b45309` / `#fbbf24` | amber-700 9 % / amber 12 % | 26 % / 36 % | `#d97706` / `#f59e0b` |
| `danger` | `#b91c1c` / `#f87171` | red 7 % / red-400 12 % | 26 % / 36 % | `#dc2626` / `#ef4444` |
| `info` | azure-deep / `#a9c8ff` | azure 9 % / azure-bright 13 % | 24 % / 38 % | azure / azure-bright |
| `neutral` | `#5d6f8c` / `#a9b6cf` | slate 8 % / cloud 8 % | 20 % / 24 % | `#8b99b0` / `#6f7f9d` |

Light values are exactly the `quality.ts` tones (`callOutcome.ts`'s
±0.02-alpha variants fold into them). Categorical hues for roles/tags:
`violet` (`#7c3aed` / `#b49cfc`) and `teal` (`#0e7490` / `#5eead4`) — use
`color-mix()` of them for washes.

**Elevation + glow**

| Token | Use | Light | Dark |
|---|---|---|---|
| `highlight` | shadow: inner top highlight alone | white 90 % | white 5 % |
| `shadow-xs` | shadow: hairline lift (inputs, chips) | ink 5 % | black 45 % |
| `shadow-card` | shadow: panels (`--ad-shadow` aliases it) | highlight + soft cool drop | highlight + deep drop |
| `shadow-card-hover` | shadow: interactive panel lift | + azure-deep tint | + azure tint |
| `shadow-pop` | shadow: menus, popovers, toasts | soft cool | highlight + deep |
| `shadow-modal` | shadow: dialogs | soft cool, large | highlight + very deep |
| `glow` | shadow layer: azure bloom for primary/active | transparent no-op | `0 0 24px -6px` azure-bright 55 % |
| `glow-text` | text-shadow for big accent numerals | `none` | azure 32 % bloom |
| `keyline` | shorthand: 1px top keyline (`height:1px; background: var(--t-keyline)`) | `none` | azure-bright fade |

Compose shadows: `box-shadow: var(--t-shadow-card), var(--t-glow);`.

**Inverse band** — the granite header strip (`DashboardHeader`): dark in
both themes; on dark it is lifted by an edge + azure pool instead. The
`band-*` set paints the band's own frame; `DashboardHeader` puts
`data-force-theme="dark"` on its two content columns so everything inside
uses ordinary dark tokens (and band-only constants are `--adh-*`, §18.5).
`band-bg` (shorthand), `band-edge`, `band-shadow`, `band-text`
(`#e8eef9`), `band-text-strong` (`#fff`), `band-text-soft` (`#b4c2d9`),
`band-text-dim` (`#93a4c0`), `band-line` / `band-tint` (white 10 % / 5 %),
`band-accent` (azure-bright). Text tokens are equal in both themes.

**Charts** (screen; the Reporting PDF keeps print hex — §18.3). TS: `CHART.*`.

| Token | Use | Light | Dark |
|---|---|---|---|
| `chart-1` | primary series | brand-azure | brand-azure-bright |
| `chart-2` | secondary series | brand-cobalt | `#a3c2ff` |
| `chart-3` | tertiary (dashed) | brand-azure-bright | brand-azure |
| `chart-neutral` | "didn't happen" (missed calls) | `#c3cede` | `#56647e` |
| `chart-grid` / `chart-axis` | gridlines / baseline + axis | ink 7 % / 16 % | cloud 10 % / 28 % |
| `chart-label` / `-strong` | tick labels / hovered label | `#5d6f8c` / `#0e1726` | `#97a8c6` / `#f2f6ff` |
| `chart-hover-band` | hovered-bucket band | azure 7 % | azure-bright 10 % |
| `chart-tooltip-bg` / `-border` / `-text` | tooltip card | `#fff` / `#e2e8f2` / ink | `#151f33` / cloud 22 % / `#f2f6ff` |

**Document chrome:** `selection-bg` / `selection-fg`, `scrollbar` /
`scrollbar-hover` (global rules in index.css).

**Sidebar (`--t-sb-*`)** — light: white panel; dark: the original shell.

| Token(s) | Use | Light | Dark |
|---|---|---|---|
| `sb-bg` / `sb-bg-solid` | panel (shorthand) / mobile topbar | `#fff` / `#fff` | `#0c0e16→#0a0c13` / `#0a0c12` |
| `sb-border` / `sb-divider` | right edge / zone hairlines | `#e2e8f2` | `rgba(42,47,69,.7)` / `.8` |
| `sb-glow` | brand-area radial | azure 6 % | azure 10 % |
| `sb-wordmark` / `-dim` | "CRAG" / "GRANITE" | ink / `#5d6f8c` | `#f2f6ff` / `#97a8c6` |
| `sb-mark-glow` | `filter` on the cube mark | soft drop shadow | azure glow |
| `sb-text` / `-hover` / `-active` | nav row label | `#46566f` / ink / ink | `#74839b` / `#b4c2d9` / `#f1f5f9` |
| `sb-hover` | neutral hover wash | ink 4 % | white 6 % |
| `sb-icon*` | resting icon swatch (+ `-bg`, `-border`, `-hover`, `-bg-hover`, `-border-hover`) | paper swatch, `#5d6f8c` glyph | white 4 %/6 %, `#64748b` glyph |
| `sb-head` / `-head-hover` / `sb-subhead` | group headers / "Support" sub-label | `#5d6f8c` / ink / `#8b99b0` | `#6e7d95` / `#b4c2d9` / `#56647b` |
| `sb-muted*`, `sb-pill-*` | Coming Soon rows, header, "Soon" pill (≥ 3:1 by design) | `#7d8ba3` family | `#56647b` family |
| `sb-accent-azure` / `-green` / `-amber` | per-row product accent (`--sb-accent`) | azure / `#15803d` / `#b45309` | azure / `#22c55e` / `#fbbf24` |
| `sb-card-*`, `sb-name`, `sb-meta`, `sb-avatar-*` | user footer | `#f7f9fc` card, ink name | white 2 % card, `#a3b0c4` name |
| `sb-btn-border` / `sb-btn-icon` | footer actions (theme switch, Sign out) + topbar icon buttons | `#e2e8f2` / `#5d6f8c` | `rgba(42,47,69,.55)` / `#74839b` |
| `sb-scrollbar`, `sb-field-*` | nav scrollbar; sidebar sign-in form | daylight | original dark |
| `sb-banner-*` | amber customer-view banner, View-as "ON", preview picker (`cvp--dark`) | `#fff6e5` bg, `#92400e` text | amber 12 % bg, `#f59e0b` text |

The dark sidebar's row, header, Coming Soon and footer-meta label colours are lighter than the rest of its original palette on purpose: they are the values that pass AA (`#74839b`, `#6e7d95`, `#56647b`, `#6e7d95`). Do not darken them.

### 18.3 Rules for page authors

Each rule: the rule, why, and where it is enforced or shown. "The literal scan" is `node scripts/check-theme-tokens.mjs --literals <files>`; "the sync check" is the same script with no arguments. Neither runs in CI.

1. **No colour literals in page CSS or TSX.**
   - No `#hex`, `rgb()` / `rgba()`, `hsl()` or Tailwind palette colours. Use `--t-*` tokens in CSS, and `T.*`, `TONE.*`, `CHART.*`, `tMix()` from `src/styles/theme.ts` in TSX.
   - Why: a literal cannot follow the theme.
   - Enforced by: the literal scan. Allowed exceptions: §18.8.

2. **A page-scoped token must resolve in BOTH themes.**
   - Page tokens (`--ad-*`, `--vm-*`…; full list in §18.5) are allowed in page CSS.
   - Prefer aliasing a theme token (`--ad-slate: var(--t-text-faint);`).
   - If a page truly needs its own colour, its LIGHT value may be a literal (the daylight value, kept for pixel parity) and its DARK value must point at a token.
   - Preferred shape, used by `--dl-*`, `--cq-*`, `--ts-*`, `--rpt-*`, `--ladder-*`, `--ad-*` and `--rcfd-*`:
     ```css
     :root,
     [data-force-theme='light'] { --x-ring: #c3d0e4; }          /* light value */
     :root[data-theme='dark'],
     [data-force-theme='dark']  { --x-ring: var(--t-line-strong); }
     ```
   - Why this shape: declared on `:root`, the token also reaches portals and modals outside the page scope, and it follows a `data-force-theme` pin.
   - The shorter scope-keyed form (`.x-scope { … }` + `:root[data-theme='dark'] .x-scope { … }`, used by `--vm-*` and `--dlx-*`) is fine only for content that is never pinned. It does NOT follow `data-force-theme` (§18.7).
   - A colour more than one page needs belongs in `src/styles/theme.css` (or the `--dl-*` palette in `src/index.css`). Add it to BOTH blocks, to `THEME_TOKENS` in `src/styles/theme.ts` when it is a `--t-*` token, and to the tables in §18.2.
   - Enforced by: the sync check (for `--t-*` tokens only).

3. **`--rcf-*` aliases still work; prefer `--t-*` in new code.**
   - `.rcf-scope` / `.dl-scope` declare them as aliases: `--rcf-ink` → `--t-text`, `--rcf-card` → `--t-surface`, `--rcf-azure` → `--t-accent`, `--rcf-azure-deep` → `--t-accent-text`, …
   - **`--rcf-azure-deep` is accent TEXT** (azure-bright on dark). A fill that carries white text must use `--t-accent-hover` instead.
   - Why: on dark, azure-bright under white text fails contrast.
   - Where: the alias block in `src/index.css`.

4. **Status colours come from the status tokens.**
   - `--t-{ok,warn,danger,info,neutral}-{fg,bg,border,solid}`; in TS `TONE`. A pill = `fg` on `bg` with a `border`. A dot or bar = `solid`.
   - Grade logic stays in `pages/calls/quality.ts`; only its colour constants are tokens. Its hex twin `QUALITY_PRINT_HEX` is for the PDF (rule 8).
   - Why: one meaning per colour in both themes.

5. **Charts and SVG paint through `style` or `currentColor`.**
   - Series from `CHART.*` / `--t-chart-*`. Gridlines, axes, labels, hover band and tooltip from the chart tokens.
   - Write `<rect style={{ fill: CHART.primary }} />`, not the `fill=` / `stroke=` attributes.
   - Never dim a series below 3:1 against the panel.
   - Why: the SVG attributes do not reliably resolve `var()`.
   - Examples: `pages/reporting/CallsTrendChart.tsx`, `flow/canvas/edges.tsx`, `components/sip-ladder/`.

6. **Modals, portals and overlays need no scope class for colour.**
   - Backdrop `--t-scrim`. Panel `--t-surface-raised` + 1px `--t-line` + `--t-shadow-modal`. Optional `--t-keyline` on the top edge.
   - A portal root may still carry `.rcf-scope` / `.dl-scope` for the daylight primitives' class rules.
   - Why: the tokens live on `<html>`, so a portal inherits them.
   - Example: `pages/voicemail/VmDialog.tsx`.

7. **Images and logos work on both grounds.**
   - Use transparent assets (`public/crag-mark.*`). Never the dark-square `public/crag.png` on a surface.
   - Raster art that only works on one ground needs a theme-aware swap or a token-coloured plate behind it.
   - Inline SVG icons use `currentColor`.

8. **The Reporting PDF stays light and takes hex, never `var()`.**
   - `pages/reporting/ReportPdfDocument.tsx` (@react-pdf) is print. It keeps its own hex palette (`INK`, `LINE`… in the file) and the print twins `GRADE_TONE_PRINT` (`pages/reporting/reportFormat.ts`) and `QUALITY_PRINT_HEX` (`pages/calls/quality.ts`). `src/styles/brand.ts` hex is the same kind of constant.
   - The same goes for anything rendered to a file or a `<canvas>`: resolve the colour first with `useResolvedToken()` / `readToken()`.
   - Why: react-pdf and canvas cannot resolve custom properties.

9. **Never remove a focus ring without a visible replacement.**
   - The ring: `outline: 2px solid var(--t-focus); outline-offset: 2px`. The global `:focus-visible` rule already does this. Fields add `box-shadow: var(--t-focus-halo)`.

10. **Contrast target: WCAG AA in BOTH themes.**
    - 4.5:1 for body and label text. 3:1 for large text, UI component boundaries, icons and chart marks.
    - No script in the repo computes contrast. The figures below were recomputed on 2026-12-22 from the values in `src/styles/theme.css`, with the WCAG relative-luminance formula, against `surface` (`#ffffff` light, `#0f1727` dark):

      | Token | Light | Dark |
      |---|---|---|
      | `text` / `text-soft` / `text-dim` | 18.0 / 7.4 / 5.1 | 16.6 / 11.9 / 7.4 |
      | `accent-text` | 5.4 | 5.9 |
      | status `fg` (lowest of the five) | 5.0 | 6.5 |

    - Known light values below target, kept on purpose:

      | Token | Light ratio | Rule that goes with it |
      |---|---|---|
      | `text-faint` | 2.9 | Decorative or disabled only. Never the only carrier of information |
      | `field-placeholder` | 2.4 | Hint only. Never the only carrier of information |
      | `chart-neutral` | 1.6 | The de-emphasised "missed" series. Pair it with a legend and value labels |

    - Light ok / warn pills (status `fg` on its translucent `bg`) sit at about the 4.5:1 line: keep pill text at weight ≥ 600. That ratio was not recomputed here, because it depends on the surface under the translucent fill.

11. **Fonts and layout are not theme-dependent.**
    - Do not fork markup per theme. A component reads `useTheme()` only for what CSS cannot express, such as which icon a toggle shows.

12. **Elevation recipe** (dark = the landing's panels).

    | Level | Recipe |
    |---|---|
    | Canvas | `--t-canvas-bg` |
    | Panel | `background: var(--t-panel-bg); border: 1px solid var(--t-line); box-shadow: var(--t-shadow-card)` |
    | Panel hover | `border-color: var(--t-accent-border); box-shadow: var(--t-shadow-card-hover)` |
    | Raised | `--t-surface-raised` + `--t-shadow-pop` |
    | Primary action | The `--brand-btn-*` recipe (same in both themes); add `var(--t-glow)` for the dark bloom |

**Foundation decisions that still bind**

| Area | State | Rule |
|---|---|---|
| Tailwind `@theme` `--color-*` / `--shadow*` | `@theme inline` aliases of `--t-*` (`bg-surface`, `text-muted`… flip with the theme). Nothing in `src/` uses them | Do not add hex there |
| `glass-*` classes (`.glass-surface`, `.glass-hover`, `.glass-header`, `.glass-row-hover`), `.form-control`, `.toggle` | Theme panels and fields (landing panel recipe, no backdrop blur) | |
| `src/styles/brand.ts` hex (`BRAND_*`, `brandAzureAlpha`, `CHART_SERIES`) | Print / theme-less only | Screen code uses `T` / `tMix` / `CHART` |
| Date inputs | Follow `<html>`'s color-scheme | Do not add a global `color-scheme` rule for them |

### 18.4 Checklists

**Converting a CSS file**
1. Replace every `--rcf-*` with its `--t-*` equivalent (rule 3) — optional
   but preferred; mandatory for `--rcf-azure-deep` used as a fill.
2. Map each literal to a token: paper → `canvas`, white card → `surface`
   (or `panel-bg` for a full panel background), `#f7f9fc`-ish fills →
   `tint`, hovers → `tint-hover`/`hover`, `#e2e8f2`/`#edf1f7`/`#cdd8e8` →
   `line`/`line-soft`/`line-strong`, ink ramp → `text`/`-soft`/`-dim`/
   `-faint`, azure washes → `accent-tint`/`accent-wash`/`accent-border` or
   `color-mix(in srgb, var(--t-accent) N%, transparent)`, status triples →
   `--t-<tone>-*`, shadows → `shadow-*`, input colours → `field-*`, modal
   backdrops → `scrim`, granite header → `band-*`.
3. Page-scoped colour variables: alias a `--t-*` token, or define both
   themes (rule 2).
4. Hard-coded white text on azure → `text-on-accent`; `#fff` backgrounds
   that are really "card" → `surface`.
5. `node scripts/check-theme-tokens.mjs --literals <file>` → zero left, or
   only the §18.8 exception kinds (a light-value page-token definition gets
   its dark twin and a comment). The scan strips comments first, so prose
   like "React #310" is ignored, and it does catch all-digit hex
   (`#475569`). Whole tree: `node scripts/check-theme-tokens.mjs --literals
   $(find src -name '*.css' -o -name '*.ts' -o -name '*.tsx')`.
6. Look at the page in BOTH themes (`npm run dev` + the sidebar toggle); check hover, focus, empty/error/loading states, a
   modal, and a 390px width.

**Converting a TSX file**
1. `import { T, TONE, CHART, tMix } from '…/styles/theme'`.
2. Inline colours → `T.*` (`color: T.textDim`); alpha suffixes
   (`${hex}22`) → `tMix(token, pct)`; status triples → `TONE.<tone>`.
3. SVG: move `fill`/`stroke` to `style` or use `currentColor` (rule 5).
4. Local palette modules export `var()` strings for screen use (all
   converted: `pages/rcf/theme.ts` `INK`… + `DL`, `docker/ui/app/src/pages/docs/tokens.ts` `C`,
   `sip-ladder/sipLadderUtils.ts` `LADDER_COLORS`,
   `stir/attestationColors.ts` `ATTEST_TONES`, `rcf/callOutcome.ts`,
   `calls/quality.ts`, `reporting/reportFormat.ts`); a separate hex export
   exists only where print/PDF needs it (`QUALITY_PRINT_HEX`,
   `GRADE_TONE_PRINT`). Reuse these before adding a new palette.
5. `onMouseEnter`/`onMouseLeave` colour hacks → a CSS `:hover` rule or
   Tailwind `hover:text-[color:var(--t-text)]`.
6. Need a resolved value (canvas, colour maths)? `useResolvedToken(name)`.
7. `npx tsc -p tsconfig.app.json --noEmit` (the app project by name — bare
   `tsc --noEmit` checks nothing, §14), `npx eslint <files>`, the
   `--literals` scan, then both themes visually.

### 18.5 Page-scoped palettes (what the page conversions built)

Every page token below is defined for BOTH themes (light = the exact old
daylight value; dark = a `--t-*` token or a recipe of them). Use the
existing name before inventing one.

| Family | Where | What it carries |
|---|---|---|
| `--dl-*` | `index.css` — the **DAYLIGHT PAGE PALETTE** block (on `:root` + `[data-force-theme]`) | The daylight console's own greys/washes/shadows that no `--t-*` token carries exactly: `slate-soft`/`-mute`, `ctl-border`(`-hover`), `field-hover`, `rule`, `th-hover`, `well`(`-soft`), `icon-wash`(`-strong`/`-mute`), `note-wash`, `btn-disabled`(`-fg`/`-ring`), `ghost-hover-bg/-border`, `panel-border-hover`, `switch-track/-border`, `amber`, `warn-ink`, `sky`(`-solid`), `select-chevron`, the panel/pop/tip/dialog/detail shadows, `dialog-scrim`(`-strong`), `tab-hover-from/-to`, `detail-line`. Used by the shared `dl-*`/`rcf-*` primitives, account-dashboard.css and rcf-dashboard.css. |
| `DL` (TS) | `pages/rcf/theme.ts` | Typed `var(--dl-*)` strings for TSX (`DL.slateSoft`, `DL.rule`, `DL.iconWash`, `DL.sky`…) next to `INK`/`INK_SOFT`/`INK_DIM`/`INK_FAINT`/`AZURE`/`AZURE_DEEP`/`GREEN`/`RED` — TSX never spells a raw custom property. |
| `--ad-*` | `account-dashboard.css` | Scope aliases on `.ad-scope` (`--ad-slate`, `--ad-shadow`…) + `:root` page tokens: card/KPI/action gradients (`--ad-card-bg`, `--ad-kpi-bg`, `--ad-action-hover-bg`), bar tops, search well, selected row. |
| `--adh-*` | `account-dashboard.css` (`.ad-header`) | Granite-band constants (live dot, inset shade, the three radial glows, active product pill). Theme-INDEPENDENT on purpose — the band is dark in both themes. |
| `--rcfd-*` | `rcf-dashboard.css` | Board/overlay elevation, open-route wash, paused-status bg, overlay scrim + shadow, search well, filament tail. |
| `--cq-*` | `dl-platform-b.css` (Calls & Quality; also read by Reporting) | Ghost/note/link-off greys, control borders, ghost hover, amber ink, card/strip/seg/pop/modal shadows, scrim, KPI tile bg, and the dark-only keyline switch (`--cq-keyline-content`, `--cq-strip-position`). |
| `--ts-*` (+ `--dlx5-accent*`) | `dl-troubleshoot.css` | Troubleshooting: ghost greys, control borders, ghost hover, seg shadow, scrim, cobalt accent wash, the CallTraceModal lift (`--ts-modal-shadow`). |
| `--rpt-*` | `dl-reporting.css`, `dl-trend-chart.css` | Skeleton highlight, popover shadow, the trend chart's tick + grid ink (`--rpt-chart-tick`/`-grid`, painted via `style`). |
| `--qtc-tip-shadow` | `dl-trend-chart.css` | The chart tooltip's lift. |
| `--ladder-*` | `components/sip-ladder/sipLadder.css` | BYE + loopback arrow hues, card + panel shadows (read by `LADDER_COLORS`). |
| `--ui-select-*` | `styles/select.css` (on `:root` + `[data-force-theme]`) | The `Select` menu's row highlight (`-hl`: `--t-tint-hover` on light, an azure-bright wash on dark, where tint-hover vanishes on the raised surface), selected wash (`-on`, `-on-hl`). All aliases / `color-mix()` of `--t-*`. Per-trigger knob (not a palette): `--ui-select-chevron-color`. |
| `--vm-*` | `dl-voicemail.css`, on `.vm-scope` (page root AND the `VmDialog` portal root) | Voicemail roles (select tint, amber, labels, thumb, dialog bg, player line/bg, danger fill/glow, elevation, scrim) + light-only shades re-pointed in the DARK block `:root[data-theme='dark'] .vm-scope`. |
| `--ivr-*` | `ivr.css` (on `:root` + `[data-force-theme]`) | One hue per IVR block (`--ivr-entry|play|menu|schedule|condition|dial|voicemail|goto|hangup`) and its text ink (`--ivr-<type>-ink`), canvas ground/dots, edge colours, keycap face/edge, `--ivr-key-on`. ALL aliases of `--t-*` tokens (voicemail = a `color-mix()` of violet + red), so there are no literals; dark marks ≥ 3:1, inks ≥ 4.5:1 in both themes. The MiniMap reads the same hues RESOLVED (`flow/canvas/useBlockHues.ts`). |
| `--dlx-*` | `dl-docs.css` (`.dlx-docs`: inline-code chip, admin tag line, warn ink; `.dlx-code`: the code theme), `dl-portal-pages.css` (`.dlx-trunks`: warn ink, disabled-DID dot) | Docs / code blocks / SIP Trunking page roles. The `--dlx-code-*` syntax colours are a code theme, the SAME in both themes (§18.8). |

**Consolidation candidate:** `--cq-*` and `--ts-*` duplicate `--dl-*`
value for value in BOTH themes — `#b6c2d4` (`--cq-ghost` = `--ts-ghost` =
`--dl-slate-soft`), `#d5deeb` / `#b7c7dd` (`--cq-`/`--ts-ctl-border(-hover)`
= `--dl-ctl-border(-hover)`), `#f2f6fc` / `#b5c4da` (`--cq-`/`--ts-ghost-hover-bg/-border`
= `--dl-ghost-hover-bg/-border`), `#92400e` (`--cq-amber-ink` = `--dl-warn-ink`,
also `--dlx-warn-ink`), with the same dark twins — so they could alias the
`--dl-*` names later with no visual change in either theme. A few others
share only the LIGHT value and chose a different dark twin
(`--dlx-dot-off` vs `--dl-slate-soft`, `--dlx-ic-bg` / `--vm-seg-bg` vs
`--dl-icon-wash-mute`, `--vm-iconbtn-hover-line` vs `--dl-field-hover`):
aliasing those would change dark slightly.

### 18.6 Shared opt-in modifiers and dialog classes (index.css)

- **`.dl-tabs-scroll`** (on a `.dl-tabs` rail): below 1024px the rail
  scrolls sideways inside itself instead of pushing the page wider; auto
  margins keep the tabs centred while they fit and never cut off the first
  one; the baseline becomes an inset shadow. Wide screens keep the plain
  rail on purpose (§18.7).
- **`.dl-metrics-wrap`** (on a `.dl-metrics` row): header metrics wrap
  instead of overflowing; a two-up grid below 560px.
  Both render exactly like the plain primitive where everything fits; opt
  in per page (MyAccountPage uses both).
- **`.rcf-dialog`** (+ `.rcf-dialog-strong`, `.rcf-dialog-scrim`,
  `.rcf-dialog-scrim-strong`): the DID-management confirmation dialogs — a
  raised card with the azure top edge over a dimmed page; `-strong` is the
  release dialog's heavier scrim + shadow.
- **`.rcf-didpick-*`** (`-menu`, `-opt`, `-opt-on`, `-opt-all`, `-clear`):
  the Call Activity DID picker popover (`ActivityDidPicker`) — raised menu,
  tint-on-hover options, a faint azure wash on the selected one.

### 18.7 Rendering gotchas (learned while keeping light pixel-identical)

- **A `color-mix()` stop inside a gradient changes Chrome's gradient
  interpolation** (it switches to float maths) and shifts the pixels by a
  level. Keep gradient stops as plain colours (`rgba()` light values, or a
  token that resolves to a plain colour); `color-mix()` is fine for flat
  fills, borders and shadows.
- **An `overflow: auto` scroller changes how Chrome rasterises the whole
  page**, so adding one can move pixels far from it. That is why
  `.dl-tabs-scroll` only scrolls below 1024px.
- **A visually-hidden `position: absolute` element inside a horizontal
  scroller needs a positioned ancestor** — otherwise it sits at its static
  x far past the viewport and widens the document. `.dlx4-tablewrap` /
  `.dlx5-tablewrap { position: relative }` fixed Reporting and
  Troubleshooting scrolling sideways at 390px.
- **Page tokens keyed on `:root[data-theme]` ignore `data-force-theme`
  pins.** `:root[data-theme='dark'] .vm-scope` (and the `.dlx-*` blocks)
  only look at `<html>`; a pinned subtree keeps the outer theme's values.
  Use the `:root, [data-force-theme=…]` shape of §18.3 rule 2 for anything
  that may sit under a pin.
- **Native range thumbs** paint on their own path: a `color-mix()` shadow
  there lands a few levels off at the anti-aliased edge, so
  `--vm-shadow-thumb` keeps a legacy `rgba()` on light.

### 18.8 Remaining colour literals — the allowed exceptions

`node scripts/check-theme-tokens.mjs --literals` over all of `src/` lists
only these kinds (anything else is a bug):
- **Theme and brand sources:** `styles/theme.css` (every token's values),
  the `:root` brand block in `index.css`, `styles/brand.ts`.
- **Light-value definitions of page tokens** (§18.5), each with a dark
  twin: `index.css` `--dl-*`, `account-dashboard.css`, `rcf-dashboard.css`,
  `dl-platform-b.css`, `dl-troubleshoot.css`, `dl-reporting.css`,
  `dl-voicemail.css`, `dl-portal-pages.css`, `dl-docs.css`,
  `sip-ladder/sipLadder.css`; plus the theme-independent `--adh-*` band
  constants.
- **Print / PDF hex:** `ReportPdfDocument.tsx`, `GRADE_TONE_PRINT`
  (`reportFormat.ts`), `QUALITY_PRINT_HEX` (`quality.ts`).
- **The code theme:** `--dlx-code-*` syntax colours (`dl-docs.css`).
- **The landing** (always dark, its own palette): `styles/landing.css`,
  `components/layout/HaArchitectureViz.tsx` (and `pages/DashboardPage.tsx`).
- **Not rendered, not converted** (convert before reviving any of them):
  `pages/TrunkCard.tsx`, `pages/ApiDidCard.tsx`, the orphaned `pages/LoginPage.tsx`
  + `components/layout/AnimatedGridBackground.tsx`, and the unimported
  `styles/onboarding-brief.css` / `styles/dl-customer360.css` / `src/App.css`;
  `styles/dl-api-calling.css` belongs to the retired `ApiDidsPage`
  (unreachable while `API_CALLING_ENABLED` is false).

---

## History

| Date | Change |
|---|---|
| 2026-10-24 | Theme foundation: tokens, toggle, themed sidebar and shell. `glass-*`, `.form-control`, `.toggle` became theme panels and fields; Tailwind `@theme` colours became aliases of `--t-*`; the global `color-scheme: dark` rule for date inputs was removed. |
| 2026-10-24/25 | Every signed-in page converted to tokens; the page palettes of §18.5 built. Dark sidebar labels that failed AA were lifted: rows `#64748b→#74839b`, headers `#475569→#6e7d95`, Coming Soon `#3f4b5e→#56647b`, footer meta `#334155→#6e7d95`. `--rcf-azure-deep` became accent text (azure-bright on dark). |
| 2026-10-25 | `--ivr-*` palette added with the IVR builder. |
| 2026-10-27 | `--ui-select-*` added with the themed `Select`. |
| 2026-12-22 | Moved here from `docker/ui/CLAUDE.md`; §15, §18.1 and §18.3 restructured. §18.2 values verified against `theme.css`; rule 10 ratios recomputed (dark `text-dim` 7.5 → 7.4). |
