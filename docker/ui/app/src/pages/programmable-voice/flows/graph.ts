/**
 * Programmable Voice flows — the graph adapter (docs/PV_FLOWS_CONTRACT.md F2).
 *
 * The canvas (`src/flow/**`) keeps its own model: block types `entry`, `say`,
 * `menu`, `schedule`, …, camelCase settings and its own handle names. The API
 * speaks the F2 graph. These two pure functions are the only place the two
 * meet:
 *
 *   toCanvas(graph)                   F2 → what the flow store loads
 *   toGraph(nodes, edges, viewport)   the flow store → F2, exactly
 *
 *   F2 type   canvas type   F2 handle → canvas handle
 *   start     entry         next → next
 *   say       say           next → next
 *   play      play          next → next
 *   pause     pause         next → next
 *   menu      menu          0-9 * # → same; timeout → timeout; invalid → noMatch
 *   hours     schedule      open → inWindow; closed → otherwise
 *   caller    condition     match → match; other → noMatch
 *   forward   ringGroup     unanswered → next
 *   message   record        next → next
 *   handoff   redirect      (none)
 *   hangup    hangup        (none)
 *
 * Nothing here touches React, the store or the network, so every block can be
 * followed through both directions by reading this file alone.
 */
import {
  COND_MATCH,
  COND_NOMATCH,
  IN_HANDLE,
  MENU_NOMATCH,
  MENU_TIMEOUT,
  NEXT_HANDLE,
  SCHEDULE_ELSE,
  SCHEDULE_IN,
} from '../../../flow/canvas/handles';
import type { ConfigForType, FlowEdge, FlowNode, NodeConfig, NodeType } from '../../../flow/model/types';
import {
  PV_FLOW_DAYS,
  PV_FLOW_LIMITS,
  PV_FLOW_MENU_KEYS,
  PV_FLOW_VOICES,
  type PvFlowBlockType,
  type PvFlowConfigs,
  type PvFlowDay,
  type PvFlowGraph,
  type PvFlowGraphEdge,
  type PvFlowGraphNode,
  type PvFlowViewport,
  type PvFlowVoice,
  type PvFlowWindow,
} from '../../../types/pvFlow';

/** The id the contract gives the one start block. */
export const START_ID = 'start';

/* ─── Types ────────────────────────────────────────────────────────────── */

const CANVAS_TYPE: Record<PvFlowBlockType, NodeType> = {
  start: 'entry',
  say: 'say',
  play: 'play',
  pause: 'pause',
  menu: 'menu',
  hours: 'schedule',
  caller: 'condition',
  forward: 'ringGroup',
  message: 'record',
  handoff: 'redirect',
  hangup: 'hangup',
};

const BLOCK_TYPE = new Map<string, PvFlowBlockType>(
  (Object.entries(CANVAS_TYPE) as [PvFlowBlockType, NodeType][]).map(([block, canvas]) => [canvas, block]),
);

export function canvasTypeOf(type: PvFlowBlockType): NodeType {
  return CANVAS_TYPE[type];
}

/** The F2 type a canvas block stands for; null for a block this product does not have. */
export function blockTypeOf(canvasType: string | undefined): PvFlowBlockType | null {
  return canvasType === undefined ? null : (BLOCK_TYPE.get(canvasType) ?? null);
}

/* ─── Handles ──────────────────────────────────────────────────────────── */

const MENU_KEYS: readonly string[] = PV_FLOW_MENU_KEYS;

/** F2 handle → canvas handle, per F2 type. Menu keys are added below. */
const HANDLE_TO_CANVAS: Record<PvFlowBlockType, Record<string, string>> = {
  start: { next: NEXT_HANDLE },
  say: { next: NEXT_HANDLE },
  play: { next: NEXT_HANDLE },
  pause: { next: NEXT_HANDLE },
  menu: { timeout: MENU_TIMEOUT, invalid: MENU_NOMATCH, ...Object.fromEntries(MENU_KEYS.map((key) => [key, key])) },
  hours: { open: SCHEDULE_IN, closed: SCHEDULE_ELSE },
  caller: { match: COND_MATCH, other: COND_NOMATCH },
  forward: { unanswered: NEXT_HANDLE },
  message: { next: NEXT_HANDLE },
  handoff: {},
  hangup: {},
};

const HANDLE_TO_GRAPH = Object.fromEntries(
  (Object.entries(HANDLE_TO_CANVAS) as [PvFlowBlockType, Record<string, string>][]).map(([type, handles]) => [
    type,
    Object.fromEntries(Object.entries(handles).map(([graph, canvas]) => [canvas, graph])),
  ]),
) as Record<PvFlowBlockType, Record<string, string>>;

/** The canvas handle an F2 handle is drawn as; null for a handle the block does not have. */
export function canvasHandleOf(type: PvFlowBlockType, handle: string): string | null {
  return HANDLE_TO_CANVAS[type][handle] ?? null;
}

/** The F2 handle a canvas handle is saved as; null for a handle the block does not have. */
export function graphHandleOf(type: PvFlowBlockType, canvasHandle: string | null | undefined): string | null {
  return HANDLE_TO_GRAPH[type][canvasHandle ?? NEXT_HANDLE] ?? null;
}

/* ─── Small readers ────────────────────────────────────────────────────── */

function voiceOf(value: unknown): PvFlowVoice {
  return typeof value === 'string' && (PV_FLOW_VOICES as readonly string[]).includes(value) ? (value as PvFlowVoice) : 'default';
}

function wholeOr(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.round(value) : fallback;
}

function coordinate(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.round(value) : 0;
}

/**
 * A phone number as typed, in the form the API takes (`+` and digits). A
 * 10-digit number, or 11 digits starting with 1, is read as a US number.
 * Anything else is returned trimmed, for the API to judge.
 */
export function normaliseNumber(value: string): string {
  const trimmed = value.trim();
  if (trimmed === '' || !/^\+?[\d\s().-]+$/.test(trimmed)) return trimmed;
  const digits = trimmed.replace(/\D/g, '');
  if (trimmed.startsWith('+')) return `+${digits}`;
  if (digits.length === 10) return `+1${digits}`;
  if (digits.length === 11 && digits.startsWith('1')) return `+${digits}`;
  return trimmed;
}

/** A full number or a prefix as typed: `+` and digits when it was written with a `+`. */
export function normalisePrefix(value: string): string {
  const trimmed = value.trim();
  if (/^\+[\d\s().-]+$/.test(trimmed)) return `+${trimmed.replace(/\D/g, '')}`;
  return normaliseNumber(trimmed);
}

function filled(values: readonly string[], normalise: (value: string) => string): string[] {
  return values.map(normalise).filter((value) => value !== '');
}

function isDay(value: string): value is PvFlowDay {
  return (PV_FLOW_DAYS as readonly string[]).includes(value);
}

function windowOf(window: { days: readonly string[]; start: string; end: string }): PvFlowWindow {
  return { days: PV_FLOW_DAYS.filter((day) => window.days.includes(day)), start: window.start, end: window.end };
}

/* ─── F2 → canvas ──────────────────────────────────────────────────────── */

const DEFAULT_WINDOW: PvFlowWindow = { days: ['mon', 'tue', 'wed', 'thu', 'fri'], start: '09:00', end: '17:00' };

/** The keys a menu shows: the ones that are wired, or 1 and 2 on a menu with none. */
function menuKeys(nodeId: string, edges: readonly PvFlowGraphEdge[]): string[] {
  const wired = new Set(edges.filter((edge) => edge.source === nodeId).map((edge) => edge.handle));
  const keys = MENU_KEYS.filter((key) => wired.has(key));
  return keys.length > 0 ? keys : ['1', '2'];
}

function canvasConfig(node: PvFlowGraphNode, edges: readonly PvFlowGraphEdge[]): NodeConfig {
  switch (node.type) {
    case 'start':
      return { type: 'entry' };
    case 'say':
      return { type: 'say', text: node.config.text, voice: node.config.voice };
    case 'play':
      return { type: 'play', url: node.config.url };
    case 'pause':
      return { type: 'pause', seconds: node.config.seconds };
    case 'menu':
      return {
        type: 'menu',
        prompt: node.config.prompt,
        voice: node.config.voice,
        digits: menuKeys(node.id, edges),
        numDigits: 1,
        timeout: node.config.timeout,
        repeat: node.config.repeat,
      };
    case 'hours': {
      const windows = node.config.windows.length > 0 ? node.config.windows.map(windowOf) : [DEFAULT_WINDOW];
      return { type: 'schedule', tz: node.config.tz, windows, days: windows[0].days, start: windows[0].start, end: windows[0].end };
    }
    case 'caller':
      return { type: 'condition', callerId: {}, numbers: node.config.numbers.length > 0 ? [...node.config.numbers] : [''] };
    case 'forward':
      return {
        type: 'ringGroup',
        strategy: node.config.ring === 'in_order' ? 'sequential' : 'parallel',
        ringTimeout: node.config.timeout,
        legs: node.config.numbers.length > 0 ? node.config.numbers.map((to) => ({ to })) : [{ to: '' }],
        callerId: node.config.caller_id,
        record: node.config.record,
        announceRecording: node.config.announce_recording,
      };
    case 'message':
      return {
        type: 'record',
        prompt: node.config.prompt,
        voice: node.config.voice,
        maxLength: node.config.max_seconds,
        playBeep: true,
      };
    case 'handoff':
      return { type: 'redirect', url: node.config.url, method: node.config.method };
    case 'hangup':
      return { type: 'hangup' };
  }
}

/** One F2 block as the canvas holds it. `edges` decide which keys a menu shows. */
export function toCanvasNode(node: PvFlowGraphNode, edges: readonly PvFlowGraphEdge[] = []): FlowNode {
  return {
    id: node.id,
    type: CANVAS_TYPE[node.type],
    position: { x: node.x, y: node.y },
    data: { label: node.label ?? '', config: canvasConfig(node, edges) },
  };
}

/** A new block of a type, with the settings it starts with. `timeZone` seeds a business-hours block. */
export function defaultBlock(type: PvFlowBlockType, id: string, position: { x: number; y: number }, timeZone: string): PvFlowGraphNode {
  const limits = PV_FLOW_LIMITS;
  const base = { id, x: position.x, y: position.y };
  switch (type) {
    case 'start':
      return { ...base, type, config: {} };
    case 'say':
      return { ...base, type, config: { text: '', voice: 'default' } };
    case 'play':
      return { ...base, type, config: { url: '' } };
    case 'pause':
      return { ...base, type, config: { seconds: 2 } };
    case 'menu':
      return { ...base, type, config: { prompt: '', voice: 'default', timeout: limits.menuTimeout.initial, repeat: limits.menuRepeat.initial } };
    case 'hours':
      return { ...base, type, config: { tz: timeZone, windows: [{ ...DEFAULT_WINDOW, days: [...DEFAULT_WINDOW.days] }] } };
    case 'caller':
      return { ...base, type, config: { numbers: [] } };
    case 'forward':
      return {
        ...base,
        type,
        config: { numbers: [], ring: 'all', timeout: limits.forwardTimeout.initial, caller_id: null, record: false, announce_recording: true },
      };
    case 'message':
      return { ...base, type, config: { prompt: '', voice: 'default', max_seconds: limits.messageSeconds.initial } };
    case 'handoff':
      return { ...base, type, config: { url: '', method: 'POST' } };
    case 'hangup':
      return { ...base, type, config: {} };
  }
}

export interface CanvasGraph {
  nodes: FlowNode[];
  edges: FlowEdge[];
  viewport: PvFlowViewport;
}

/**
 * The F2 graph as the canvas holds it. A graph with no start block gets one
 * (the canvas cannot make it, and the API requires exactly one). Edges with a
 * handle the block does not have, or to a block that is not there, are left
 * out: the canvas could not draw them.
 */
export function toCanvas(graph: PvFlowGraph): CanvasGraph {
  const seen = new Set<string>();
  const kept = graph.nodes.filter((node) => {
    if (seen.has(node.id) || (node.type === 'start' && node.id !== START_ID)) return false;
    seen.add(node.id);
    return true;
  });
  if (!seen.has(START_ID)) kept.unshift({ id: START_ID, type: 'start', x: 240, y: 80, config: {} });

  const typeOf = new Map(kept.map((node) => [node.id, node.type]));
  const nodes = kept.map((node) => toCanvasNode(node, graph.edges));

  const taken = new Set<string>();
  const edges: FlowEdge[] = [];
  for (const edge of graph.edges) {
    const sourceType = typeOf.get(edge.source);
    if (sourceType === undefined || !typeOf.has(edge.target) || edge.target === START_ID) continue;
    const handle = canvasHandleOf(sourceType, edge.handle);
    const key = `${edge.source}__${edge.handle}`;
    if (handle === null || taken.has(key)) continue;
    taken.add(key);
    edges.push({ id: key, source: edge.source, sourceHandle: handle, target: edge.target, targetHandle: IN_HANDLE });
  }
  return { nodes, edges, viewport: graph.viewport };
}

/* ─── Canvas → F2 ──────────────────────────────────────────────────────── */

/** A canvas block, as the flow store holds it (a React Flow node fits). */
export interface CanvasNodeLike {
  id: string;
  type?: string;
  position: { x: number; y: number };
  data: { label?: string; config: NodeConfig };
}

/** A canvas connection, as the flow store holds it (a React Flow edge fits). */
export interface CanvasEdgeLike {
  source: string;
  sourceHandle?: string | null;
  target: string;
}

function arm<T extends NodeType>(config: NodeConfig, type: T): ConfigForType<T> | null {
  return config.type === type ? (config as ConfigForType<T>) : null;
}

type GraphConfig = { [T in PvFlowBlockType]: { type: T; config: PvFlowConfigs[T] } }[PvFlowBlockType];

/** One block's F2 settings; null when the canvas block does not carry the settings of its type. */
function graphConfig(type: PvFlowBlockType, config: NodeConfig): GraphConfig | null {
  const limits = PV_FLOW_LIMITS;
  switch (type) {
    case 'start':
      return { type, config: {} };
    case 'hangup':
      return { type, config: {} };
    case 'say': {
      const say = arm(config, 'say');
      return say && { type, config: { text: say.text.trim(), voice: voiceOf(say.voice) } };
    }
    case 'play': {
      const play = arm(config, 'play');
      return play && { type, config: { url: play.url.trim() } };
    }
    case 'pause': {
      const pause = arm(config, 'pause');
      return pause && { type, config: { seconds: wholeOr(pause.seconds, limits.pause.min) } };
    }
    case 'menu': {
      const menu = arm(config, 'menu');
      return (
        menu && {
          type,
          config: {
            prompt: (menu.prompt ?? '').trim(),
            voice: voiceOf(menu.voice),
            timeout: wholeOr(menu.timeout, limits.menuTimeout.initial),
            repeat: wholeOr(menu.repeat, limits.menuRepeat.initial),
          },
        }
      );
    }
    case 'hours': {
      const hours = arm(config, 'schedule');
      if (hours === null) return null;
      const windows = hours.windows ?? [{ days: hours.days, start: hours.start, end: hours.end }];
      return { type, config: { tz: hours.tz.trim(), windows: windows.map((window) => windowOf({ ...window, days: window.days.filter(isDay) })) } };
    }
    case 'caller': {
      const caller = arm(config, 'condition');
      return caller && { type, config: { numbers: filled(caller.numbers ?? [], normalisePrefix) } };
    }
    case 'forward': {
      const forward = arm(config, 'ringGroup');
      return (
        forward && {
          type,
          config: {
            numbers: filled(
              forward.legs.map((leg) => leg.to),
              normaliseNumber,
            ),
            ring: forward.strategy === 'sequential' ? 'in_order' : 'all',
            timeout: wholeOr(forward.ringTimeout, limits.forwardTimeout.initial),
            caller_id: forward.callerId === undefined || forward.callerId === '' ? null : forward.callerId,
            record: forward.record === true,
            announce_recording: forward.announceRecording !== false,
          },
        }
      );
    }
    case 'message': {
      const message = arm(config, 'record');
      return (
        message && {
          type,
          config: {
            prompt: (message.prompt ?? '').trim(),
            voice: voiceOf(message.voice),
            max_seconds: wholeOr(message.maxLength, limits.messageSeconds.initial),
          },
        }
      );
    }
    case 'handoff': {
      const handoff = arm(config, 'redirect');
      return handoff && { type, config: { url: handoff.url.trim(), method: handoff.method === 'GET' ? 'GET' : 'POST' } };
    }
  }
}

/**
 * One canvas block as its F2 block; null for a block this product does not
 * have. The start block is always given the id `start`.
 */
export function toGraphNode(node: CanvasNodeLike): PvFlowGraphNode | null {
  const type = blockTypeOf(node.type);
  if (type === null) return null;
  const settings = graphConfig(type, node.data.config);
  if (settings === null) return null;
  const label = (node.data.label ?? '').trim().slice(0, PV_FLOW_LIMITS.label);
  // Keys in the order the contract writes them: id, type, x, y, label, config.
  return {
    id: type === 'start' ? START_ID : node.id,
    type: settings.type,
    x: coordinate(node.position.x),
    y: coordinate(node.position.y),
    ...(label === '' ? {} : { label }),
    config: singleLine(settings.config),
  } as PvFlowGraphNode;
}

/**
 * A line break or tab in any text is refused by the server (the whole save,
 * not one field), and a prompt typed over several lines is ordinary. They are
 * sent as single spaces; what is spoken is the same.
 */
function singleLine<T>(value: T): T {
  if (typeof value === 'string') return value.replace(/[\r\n\t]+/g, ' ') as T;
  if (Array.isArray(value)) return value.map((item) => singleLine(item)) as T;
  if (value !== null && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) out[key] = singleLine(item);
    return out as T;
  }
  return value;
}

/**
 * The canvas as the F2 graph. The start block is always saved with the id
 * `start`. A block of a type this product does not have is left out, with
 * its connections. Where two connections leave one handle, the last one
 * drawn is kept (the canvas itself replaces the earlier one).
 */
export function toGraph(
  canvasNodes: readonly CanvasNodeLike[],
  canvasEdges: readonly CanvasEdgeLike[],
  viewport: PvFlowViewport | undefined,
): PvFlowGraph {
  const idOf = new Map<string, string>();
  const typeOf = new Map<string, PvFlowBlockType>();
  const nodes: PvFlowGraphNode[] = [];
  let hasStart = false;

  for (const node of canvasNodes) {
    const block = toGraphNode(node);
    if (block === null || (block.type === 'start' && hasStart)) continue;
    if (block.type === 'start') hasStart = true;
    idOf.set(node.id, block.id);
    typeOf.set(block.id, block.type);
    nodes.push(block);
  }

  const byHandle = new Map<string, PvFlowGraphEdge>();
  for (const edge of canvasEdges) {
    const source = idOf.get(edge.source);
    const target = idOf.get(edge.target);
    if (source === undefined || target === undefined || target === START_ID || source === target) continue;
    const sourceType = typeOf.get(source);
    const handle = sourceType === undefined ? null : graphHandleOf(sourceType, edge.sourceHandle);
    if (handle === null) continue;
    const key = `${source}__${handle}`;
    byHandle.delete(key);
    byHandle.set(key, { source, handle, target });
  }

  return {
    schema: 1,
    nodes,
    edges: [...byHandle.values()],
    viewport: {
      x: viewport === undefined ? 0 : coordinate(viewport.x),
      y: viewport === undefined ? 0 : coordinate(viewport.y),
      zoom: viewport !== undefined && Number.isFinite(viewport.zoom) && viewport.zoom > 0 ? viewport.zoom : 1,
    },
  };
}

/**
 * What decides whether the draft changed: the blocks and their connections.
 * Moving around the canvas (the viewport) is not a change worth a save by
 * itself; it rides along with the next one.
 */
export function graphSignature(graph: PvFlowGraph): string {
  return JSON.stringify([graph.nodes, graph.edges]);
}
