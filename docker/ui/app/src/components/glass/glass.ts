/**
 * Liquid-glass design tokens — the CANONICAL, app-wide glass design system.
 *
 * This is the single source of truth for every frosted-glass surface in the
 * SPA. It reuses the existing app palette (see UI CLAUDE.md §15) rather than
 * inventing a new scheme, and now resolves every colour to a production theme token.
 *
 * Theming model
 * -------------
 *  - `GLASS.accent` (blue) is the default for every primitive.
 *  - Every glass primitive (GlassPanel/GlassCard/GlassChip/GlassSheen/
 *    GlassBackground) accepts an optional `accent` prop so a single page could
 *    override the local hue without forking the kit. Pass `GLASS.green` (the
 *    legacy RCF hue) or any hex.
 *
 * Keep this module free of page-specific code so it stays portable.
 */

export const GLASS = {
  // Every value is a production theme token (src/styles/theme.css), so each
  // surface follows the light/dark theme. The names are kept from the old
  // liquid-glass kit so call sites did not have to change.

  // ── Base page background ─────────────────────────────────────────────────
  bg: 'var(--t-canvas)',

  // ── Accents (one blue family, as in production) ──────────────────────────
  /** Fills, borders, indicators. For accent TEXT use `accentText`. */
  accent: 'var(--t-accent)',
  /** Accent text / links / accent icons (AA on both themes). */
  accentText: 'var(--t-accent-text)',
  /** Secondary glow — the bright azure line colour (was cyan). */
  accentSecondary: 'var(--t-accent-line)',

  blue: 'var(--t-accent)',
  cyan: 'var(--t-accent-line)',
  green: 'var(--t-ok-solid)',
  /** Status fills / dots / bars. For status TEXT use the `*Text` twins. */
  success: 'var(--t-ok-solid)',
  warning: 'var(--t-warn-solid)',
  danger: 'var(--t-danger-solid)',
  successText: 'var(--t-ok-fg)',
  warningText: 'var(--t-warn-fg)',
  dangerText: 'var(--t-danger-fg)',

  // ── Text ─────────────────────────────────────────────────────────────────
  text: 'var(--t-text)',
  textMuted: 'var(--t-text-dim)',
  textFaint: 'var(--t-text-faint)',
  // NOTE: deliberately NOT `as const` — tokens must be typed `string` so helper
  // params that default to e.g. `GLASS.accent` infer `string`.
};

/**
 * Options for {@link glassSurface}. The frosted-surface fill + sheen are
 * centralised here so every glass element refracts light the same way.
 */
export interface GlassSurfaceOptions {
  /** Accent colour for the hover glow + active border. Defaults to app blue. */
  accent?: string;
  /** Whether the surface lifts + glows on hover. */
  interactive?: boolean;
  /** Hover state, owned by the calling component (kept controlled for #310). */
  hovered?: boolean;
  /** Corner radius. */
  radius?: number;
  /** backdrop blur strength in px (kept moderate for GPU cost). */
  blur?: number;
}

/**
 * The shared frosted-glass surface: translucent fill, 1px translucent border,
 * `backdrop-filter` blur+saturate, an inset top specular line, a layered drop
 * shadow, and (when interactive) a hover lift + accent glow.
 */
export function glassSurface(opts: GlassSurfaceOptions = {}): React.CSSProperties {
  // Production panel recipe (docker/ui/CLAUDE.md "Theming" rule 12): an opaque
  // panel with a hairline border and the card shadow; interactive panels take
  // the accent border + lifted shadow on hover. `accent` and `blur` are kept in
  // the signature for the existing call sites; the panel no longer blurs.
  const { accent, interactive = false, hovered = false, radius = 14 } = opts;
  const lifted = interactive && hovered;
  const tinted = accent !== undefined && accent !== GLASS.accent;
  return {
    position: 'relative',
    borderRadius: Math.min(radius, 14),
    background: 'var(--t-panel-bg)',
    border: `1px solid ${
      lifted ? (tinted ? hexToRgba(accent, 0.4) : 'var(--t-accent-border)') : 'var(--t-line)'
    }`,
    boxShadow: lifted ? 'var(--t-shadow-card-hover)' : 'var(--t-shadow-card)',
    transition: 'box-shadow 0.2s ease, border-color 0.2s ease',
    overflow: 'hidden',
  };
}

/**
 * A colour at the given opacity. Kept under its old name for the call sites;
 * it now accepts ANY CSS colour (a `var(--t-*)` token, a hex, an rgb()), which
 * is what lets every caller pass theme tokens.
 */
export function hexToRgba(color: string, alpha: number): string {
  const pct = Math.max(0, Math.min(100, Math.round(alpha * 1000) / 10));
  if (pct >= 100) return color;
  return `color-mix(in srgb, ${color} ${pct}%, transparent)`;
}

/** `${color}22`-style two-digit hex alpha suffix, for any CSS colour. */
export function alphaHex(color: string, hexAlpha: string): string {
  return hexToRgba(color, parseInt(hexAlpha, 16) / 255);
}

/**
 * The readable TEXT twin of a fill token: status `*-solid` → `*-fg`, accent
 * fills → accent text. Anything else is returned unchanged. Use it when one
 * colour value drives both a fill and the label on top of a tinted surface.
 */
export function textTone(color: string): string {
  switch (color) {
    case 'var(--t-ok-solid)': return 'var(--t-ok-fg)';
    case 'var(--t-warn-solid)': return 'var(--t-warn-fg)';
    case 'var(--t-danger-solid)': return 'var(--t-danger-fg)';
    case 'var(--t-info-solid)': return 'var(--t-info-fg)';
    case 'var(--t-neutral-solid)': return 'var(--t-neutral-fg)';
    case 'var(--t-accent)':
    case 'var(--t-accent-line)':
    case 'var(--t-accent-hover)': return 'var(--t-accent-text)';
    default: return color;
  }
}
