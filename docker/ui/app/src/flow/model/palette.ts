/**
 * Per-product palette + presentation metadata for the builder.
 *
 * `NODE_META` gives each telephony node a stable accent colour, a short glyph
 * (rendered in the node header + palette), and a one-line blurb. `IVR_PALETTE`
 * is the ordered list of node types the IVR product exposes for dragging onto
 * the canvas — `entry` is created automatically (one per flow) so it is not in
 * the palette.
 */
import type { NodeType, ProductKind } from './types';

export interface NodeMeta {
  label: string;
  /** Accent colour (design tokens, docker/ui/CLAUDE.md §15). */
  accent: string;
  /** Single-character glyph shown in the node header + palette chip. */
  glyph: string;
  /** One-line description shown in the palette. */
  blurb: string;
}

export const NODE_META: Record<string, NodeMeta> = {
  entry: { label: 'Call Arrives', accent: 'var(--t-accent-line)', glyph: '●', blurb: 'Inbound call trigger' },
  say: { label: 'Say', accent: 'var(--t-accent)', glyph: 'A', blurb: 'Speak text (TTS)' },
  play: { label: 'Play Audio', accent: 'var(--t-violet)', glyph: '♪', blurb: 'Play an audio URL' },
  pause: { label: 'Pause', accent: 'var(--t-text-faint)', glyph: '⏸', blurb: 'Wait N seconds' },
  menu: { label: 'Menu', accent: 'var(--t-violet)', glyph: '#', blurb: 'Gather digits, branch per key' },
  dial: { label: 'Dial', accent: 'var(--t-ok-solid)', glyph: '☎', blurb: 'Forward to a destination' },
  ringGroup: { label: 'Ring Group', accent: 'var(--t-ok-solid)', glyph: '⇉', blurb: 'Ring several destinations' },
  schedule: { label: 'Schedule', accent: 'var(--t-warn-solid)', glyph: '◷', blurb: 'Branch by time of day' },
  condition: { label: 'Condition', accent: 'var(--t-warn-solid)', glyph: '⎇', blurb: 'Branch by caller ID' },
  route: { label: 'Route', accent: 'var(--t-warn-solid)', glyph: '⌥', blurb: 'Deliver to trunk PBX endpoints' },
  voicemail: { label: 'Voicemail', accent: 'var(--t-warn-solid)', glyph: '✉', blurb: 'Send caller to voicemail' },
  record: { label: 'Record', accent: 'var(--t-violet)', glyph: '⏺', blurb: 'Record the caller' },
  redirect: { label: 'Redirect', accent: 'var(--t-accent-line)', glyph: '↪', blurb: 'Hand control to another flow/URL' },
  reject: { label: 'Reject', accent: 'var(--t-danger-solid)', glyph: '⊘', blurb: 'Reject the call' },
  hangup: { label: 'Hangup', accent: 'var(--t-danger-solid)', glyph: '✕', blurb: 'End the call' },
  conference: { label: 'Conference', accent: 'var(--t-warn-solid)', glyph: '⊞', blurb: 'Join a conference room' },
};

/** Fallback accent for any node type without explicit metadata. */
export const DEFAULT_ACCENT = 'var(--t-accent)';

export function nodeAccent(type: NodeType | undefined): string {
  return (type && NODE_META[type]?.accent) || DEFAULT_ACCENT;
}

/**
 * Ordered IVR palette (entry excluded — auto-created, one per flow).
 *
 * `schedule` (time-of-day) and `condition` (caller-ID) are the two branch verbs
 * shared with rich-RCF/trunk. In the IVR product they compile to tree nodes whose
 * `branches` carry the two outcome sub-sequences the runtime resolves at render
 * time (see `compile/ivr.ts`).
 */
export const IVR_PALETTE: NodeType[] = [
  'say',
  'play',
  'pause',
  'menu',
  'schedule',
  'condition',
  'dial',
  'record',
  'redirect',
  'conference',
  'reject',
  'hangup',
];

/**
 * Conference palette (plan §3): a greeting then join a room. `entry` is
 * auto-created, so it is not listed here.
 */
export const CONFERENCE_PALETTE: NodeType[] = ['say', 'play', 'conference', 'hangup'];

/**
 * RCF palette — DUAL-MODE (plan §3 rich-RCF).
 *
 * RCF stays SIMPLE by default: a flow that is just `dial` + `hangup` compiles to
 * the flat `rcf_numbers` artifact (a single forward destination), exactly as
 * before. Adding any of the advanced verbs — `ringGroup` (multi-destination /
 * failover), `schedule` (time-of-day), `condition` (caller-ID), `voicemail`
 * (fallback) — flips the compiler into RICH mode and emits a `routing_plan`.
 * The palette IS the gate: these are the only verbs RCF can express.
 */
export const RCF_PALETTE: NodeType[] = ['dial', 'ringGroup', 'schedule', 'condition', 'voicemail', 'hangup'];

/**
 * UCaaS palette (plan §3, find-me/follow-me): an extension's ring plan — ring a
 * group of destinations, then fall back to voicemail / forward / hangup. `entry`
 * is auto-created (one per flow), so it is not listed here. Deliberately focused:
 * a ringGroup + the three terminal fallbacks, nothing else.
 */
export const UCAAS_PALETTE: NodeType[] = ['ringGroup', 'voicemail', 'dial', 'hangup'];

/**
 * SIP-trunk palette — DUAL-MODE (mirrors rich-RCF, plan §3 / §12).
 *
 * Trunk inbound stays SIMPLE by default: a flow that is just `route` + `hangup`
 * compiles to the flat `trunk_dids.route_plan` artifact (`{strategy,timeout,
 * endpoints}`), exactly as before. Adding either advanced verb — `schedule`
 * (time-of-day) or `condition` (caller-ID) — flips the compiler into RICH mode and
 * emits an ordered `{rules:[...]}` plan whose rule actions are `route` deliveries.
 * The palette IS the gate: these are the only verbs trunk inbound can express. No
 * say/menu/conference: trunk inbound is delivery, not programmable voice.
 */
export const TRUNK_PALETTE: NodeType[] = ['route', 'schedule', 'condition', 'hangup'];

/**
 * Per-product palette. The palette IS the product gate (plan §0.1 decision 2):
 * a product can only express what its palette exposes.
 *
 *  - `ivr` / `api`: the full IVR verb set (same palette + compiler).
 *  - `conference`: greeting + join a room.
 *  - `rcf`: forward + hangup only.
 *  - `ucaas`: find-me/follow-me ring plan (ringGroup + voicemail/forward/hangup).
 *  - `trunk`: SIP-trunk inbound delivery — a single `route` node + hangup.
 */
export const PALETTE_BY_PRODUCT: Record<ProductKind, NodeType[]> = {
  ivr: IVR_PALETTE,
  api: IVR_PALETTE,
  conference: CONFERENCE_PALETTE,
  rcf: RCF_PALETTE,
  trunk: TRUNK_PALETTE,
  ucaas: UCAAS_PALETTE,
};

/** The ordered palette a product exposes for dragging onto the canvas. */
export function paletteForProduct(product: ProductKind): NodeType[] {
  return PALETTE_BY_PRODUCT[product] ?? IVR_PALETTE;
}

/** Human-friendly product names for the toolbar + product selector. */
export const PRODUCT_LABELS: Record<ProductKind, string> = {
  ivr: 'IVR',
  api: 'API Calling',
  rcf: 'RCF',
  conference: 'Conference',
  trunk: 'SIP Trunk',
  ucaas: 'UCaaS',
};

/** Products offered when creating a NEW flow (Task 1). */
export const SELECTABLE_PRODUCTS: ProductKind[] = ['ivr', 'api', 'rcf', 'conference', 'trunk', 'ucaas'];
