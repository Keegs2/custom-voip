/**
 * GlassBackground — retired.
 *
 * The app canvas is now the production one (`.app-canvas` in
 * styles/app-shell.css: `--t-canvas-bg`, paper on light, granite with the
 * azure pool on dark), so this renders nothing. It is kept as a component so
 * the pages that mounted their own backdrop keep compiling; the shared
 * keyframes it used to inject live in styles/unified-extras.css.
 */

export interface GlassBackgroundProps {
  /** Unused — kept for the existing call sites. */
  accent?: string;
  /** Unused — kept for the existing call sites. */
  secondary?: string;
}

export function GlassBackground(_props: GlassBackgroundProps = {}) {
  return null;
}
