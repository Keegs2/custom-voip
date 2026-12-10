/**
 * Programmable Voice flows — the shapes of docs/PV_FLOWS_CONTRACT.md.
 *
 * F2 is the graph the portal sends and receives (kept exactly as the
 * contract writes it: snake_case config keys, `x` / `y`, one edge per
 * `(source, handle)`). F3 is what the routes answer; those are held in
 * camelCase like the rest of `types/pv.ts` and read by `api/pv.ts`.
 */

/* ─── F2: the graph ────────────────────────────────────────────────────── */

export const PV_FLOW_BLOCK_TYPES = [
  'start',
  'say',
  'play',
  'pause',
  'menu',
  'hours',
  'caller',
  'forward',
  'message',
  'handoff',
  'hangup',
] as const;
export type PvFlowBlockType = (typeof PV_FLOW_BLOCK_TYPES)[number];

export const PV_FLOW_VOICES = ['default', 'female', 'male'] as const;
export type PvFlowVoice = (typeof PV_FLOW_VOICES)[number];

export const PV_FLOW_DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const;
export type PvFlowDay = (typeof PV_FLOW_DAYS)[number];

/** The keys a menu can branch on, in keypad order. */
export const PV_FLOW_MENU_KEYS = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '0', '#'] as const;

export interface PvFlowWindow {
  days: PvFlowDay[];
  /** 24-hour `HH:MM`. */
  start: string;
  end: string;
}

export interface PvFlowConfigs {
  start: Record<string, never>;
  say: { text: string; voice: PvFlowVoice };
  play: { url: string };
  pause: { seconds: number };
  menu: { prompt: string; voice: PvFlowVoice; timeout: number; repeat: number };
  hours: { tz: string; windows: PvFlowWindow[] };
  caller: { numbers: string[] };
  forward: {
    numbers: string[];
    ring: 'all' | 'in_order';
    timeout: number;
    caller_id: string | null;
    record: boolean;
    announce_recording: boolean;
  };
  message: { prompt: string; voice: PvFlowVoice; max_seconds: number };
  handoff: { url: string; method: 'POST' | 'GET' };
  hangup: Record<string, never>;
}

export type PvFlowGraphNode = {
  [T in PvFlowBlockType]: {
    id: string;
    type: T;
    x: number;
    y: number;
    /** At most 60 characters; left out when the block has no name of its own. */
    label?: string;
    config: PvFlowConfigs[T];
  };
}[PvFlowBlockType];

export interface PvFlowGraphEdge {
  source: string;
  handle: string;
  target: string;
}

export interface PvFlowViewport {
  x: number;
  y: number;
  zoom: number;
}

export interface PvFlowGraph {
  schema: 1;
  nodes: PvFlowGraphNode[];
  edges: PvFlowGraphEdge[];
  viewport: PvFlowViewport;
}

/** The limits the contract states; the portal checks them as you type. */
export const PV_FLOW_LIMITS = {
  nodes: 100,
  flows: 50,
  name: 100,
  label: 60,
  text: 1000,
  url: 2000,
  pause: { min: 1, max: 30 },
  menuTimeout: { min: 2, max: 30, initial: 5 },
  menuRepeat: { min: 0, max: 5, initial: 2 },
  windows: { min: 1, max: 14 },
  callerNumbers: { min: 1, max: 50 },
  forwardNumbers: { min: 1, max: 10 },
  forwardTimeout: { min: 5, max: 120, initial: 25 },
  messageSeconds: { min: 5, max: 600, initial: 120 },
} as const;

/* ─── Validation results ───────────────────────────────────────────────── */

export interface PvFlowIssue {
  nodeId: string | null;
  field: string | null;
  code: string;
  /** `error` blocks publishing; `warning` does not. */
  level: 'error' | 'warning';
  message: string;
}

/* ─── F3: what the routes answer ───────────────────────────────────────── */

export interface PvFlowSummary {
  id: string;
  name: string;
  /** `live` once a version is published; otherwise `draft`. */
  status: string;
  liveVersion: number | null;
  hasUnpublishedChanges: boolean;
  /** The numbers that use the flow, in E.164. */
  numbers: string[];
  updatedAt: string | null;
}

export interface PvFlow extends PvFlowSummary {
  graph: PvFlowGraph;
  issues: PvFlowIssue[];
}

export interface PvFlowTemplate {
  key: string;
  name: string;
  description: string;
}

export interface PvFlowVersion {
  version: number;
  publishedAt: string | null;
  /** Who published it, as the API names them; null when it did not say. */
  publishedBy: string | null;
  isLive: boolean;
}

/** A flow named on a number. */
export interface PvFlowRef {
  id: string;
  name: string;
}

/** The flow a call ran. `version` 0 is the draft; null when the API did not say. */
export interface PvCallFlowRef extends PvFlowRef {
  version: number | null;
}
