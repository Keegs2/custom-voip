/**
 * The builder's draft: loads one flow into the canvas store, saves the draft
 * by itself a moment after each change, says how that is going, and guards
 * against leaving while something is not saved.
 *
 * - The store is the shared canvas store (`src/flow/store/flowStore`). It is
 *   loaded when the builder mounts and emptied when it unmounts; the builder
 *   is keyed by customer and flow, so a change of either starts clean.
 * - A save sends only what changed (the graph, the name). What is compared is
 *   the blocks and their connections, so selecting or panning never saves.
 * - A change made while a save is in flight is saved right after it.
 * - Leaving the page with unsaved work: the browser asks first (reload, close),
 *   and a move inside the portal sends one last save on the way out.
 * - A read-only sign-in (`enabled` false) never saves anything.
 */
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { pvFlowIssues, saveFlow } from '../../../api/pv';
import { useFlowStore } from '../../../flow/store/flowStore';
import { PV_FLOW_LIMITS, type PvFlow, type PvFlowGraph, type PvFlowIssue } from '../../../types/pvFlow';
import { usePvScope } from '../scope';
import { textProblem } from './checks';
import { graphSignature, toCanvas, toGraph } from './graph';
import { useFlowAnswered } from './hooks';

const SAVE_AFTER_MS = 900;

export type SaveState = 'saved' | 'saving' | 'error';

export interface FlowDraft {
  save: SaveState;
  /** Why the last save failed; null when it did not. */
  saveError: unknown;
  /** The validation results a refused save came back with. */
  saveIssues: PvFlowIssue[];
  name: string;
  /** Why the name as typed cannot be saved; null when it can. */
  nameProblem: string | null;
  setName: (name: string) => void;
  /** Saves now whatever is not saved. Resolves true when the draft on the server is the one on screen. */
  flush: () => Promise<boolean>;
  /** Replaces the canvas with a flow the API answered with (a restored version). */
  reload: (flow: PvFlow) => void;
}

/** The graph on the canvas right now, as the API takes it. */
export function currentGraph(): PvFlowGraph {
  const { nodes, edges, doc } = useFlowStore.getState();
  return toGraph(nodes, edges, doc.viewport);
}

function nameProblemOf(name: string): string | null {
  const trimmed = name.trim();
  if (trimmed === '') return 'Give the flow a name.';
  if (trimmed.length > PV_FLOW_LIMITS.name) return `The name can be at most ${PV_FLOW_LIMITS.name} characters.`;
  return textProblem(trimmed);
}

function loadIntoStore(flow: PvFlow): void {
  const canvas = toCanvas(flow.graph);
  useFlowStore.getState().loadDoc({
    schemaVersion: 1,
    id: null,
    product: 'api',
    name: flow.name,
    customerId: null,
    entry: { kind: 'did', did: '' },
    nodes: canvas.nodes,
    edges: canvas.edges,
    viewport: canvas.viewport,
    status: 'draft',
    version: 1,
  });
}

interface Held {
  savedSignature: string;
  savedName: string;
  name: string;
  timer: number;
  inFlight: Promise<boolean> | null;
  alive: boolean;
}

export function useFlowDraft(initial: PvFlow, enabled: boolean): FlowDraft {
  const { apiCustomer } = usePvScope();
  const answered = useFlowAnswered();
  const [save, setSave] = useState<SaveState>('saved');
  const [saveError, setSaveError] = useState<unknown>(null);
  const [name, setNameState] = useState(initial.name);
  const held = useRef<Held>({ savedSignature: '', savedName: initial.name, name: initial.name, timer: 0, inFlight: null, alive: false });
  const flowId = initial.id;

  /** What a save would send now; null when everything is saved. */
  const pendingBody = useCallback((): { body: { name?: string; graph?: PvFlowGraph }; signature: string } | null => {
    const state = held.current;
    const graph = currentGraph();
    const signature = graphSignature(graph);
    const body: { name?: string; graph?: PvFlowGraph } = {};
    if (signature !== state.savedSignature) body.graph = graph;
    const typed = state.name.trim();
    if (typed !== state.savedName && nameProblemOf(typed) === null) body.name = typed;
    return body.graph === undefined && body.name === undefined ? null : { body, signature };
  }, []);

  const saveNow = useCallback(async (): Promise<boolean> => {
    const state = held.current;
    if (!enabled) return true;
    window.clearTimeout(state.timer);
    // One save at a time: whoever waited re-checks, so two waiters never send the same change twice.
    while (state.inFlight !== null) await state.inFlight;
    const pending = pendingBody();
    if (pending === null) {
      if (state.alive) {
        setSaveError(null);
        setSave('saved');
      }
      return true;
    }
    if (state.alive) setSave('saving');
    const attempt = (async (): Promise<boolean> => {
      try {
        const flow = await saveFlow(apiCustomer, flowId, pending.body);
        state.savedSignature = pending.signature;
        if (pending.body.name !== undefined) state.savedName = pending.body.name;
        if (state.alive) {
          answered(flow);
          setSaveError(null);
        }
        return true;
      } catch (error) {
        if (state.alive) {
          setSaveError(error);
          setSave('error');
        }
        return false;
      }
    })();
    state.inFlight = attempt;
    const ok = await attempt;
    if (state.inFlight === attempt) state.inFlight = null;
    if (ok && state.alive) {
      // Anything changed while the request was out is saved next.
      if (pendingBody() === null) setSave('saved');
      else state.timer = window.setTimeout(() => void saveNow(), SAVE_AFTER_MS);
    }
    return ok;
  }, [answered, apiCustomer, enabled, flowId, pendingBody]);

  const schedule = useCallback((): void => {
    if (!enabled) return;
    const state = held.current;
    window.clearTimeout(state.timer);
    state.timer = window.setTimeout(() => void saveNow(), SAVE_AFTER_MS);
  }, [enabled, saveNow]);

  // Load on mount, save and empty on unmount. Layout effect: the canvas never
  // paints whatever the store held before (the admin builder shares it).
  useLayoutEffect(() => {
    const state = held.current;
    state.alive = true;
    loadIntoStore(initial);
    state.savedSignature = graphSignature(currentGraph());

    const unsubscribe = useFlowStore.subscribe((now, before) => {
      if (now.nodes !== before.nodes || now.edges !== before.edges) schedule();
    });
    const guard = (event: BeforeUnloadEvent): void => {
      if (enabled && (state.inFlight !== null || pendingBody() !== null)) event.preventDefault();
    };
    window.addEventListener('beforeunload', guard);

    return () => {
      unsubscribe();
      window.removeEventListener('beforeunload', guard);
      window.clearTimeout(state.timer);
      state.alive = false;
      // Leaving inside the portal cannot be stopped, so the last changes go out now.
      const pending = enabled ? pendingBody() : null;
      if (pending !== null) void saveFlow(apiCustomer, flowId, pending.body).catch(() => undefined);
      useFlowStore.getState().newFlow('ivr');
    };
    // Mount and unmount only: the builder is keyed by customer and flow, and
    // `initial` is the flow as it was first read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const setName = useCallback(
    (next: string): void => {
      held.current.name = next;
      setNameState(next);
      schedule();
    },
    [schedule],
  );

  const flush = useCallback(async (): Promise<boolean> => {
    let ok = await saveNow();
    if (ok && pendingBody() !== null) ok = await saveNow();
    return ok && (!enabled || pendingBody() === null);
  }, [enabled, pendingBody, saveNow]);

  const reload = useCallback((flow: PvFlow): void => {
    const state = held.current;
    window.clearTimeout(state.timer);
    loadIntoStore(flow);
    state.savedSignature = graphSignature(currentGraph());
    state.savedName = flow.name;
    state.name = flow.name;
    setNameState(flow.name);
    setSaveError(null);
    setSave('saved');
  }, []);

  const saveIssues = useMemo(() => (saveError === null ? [] : (pvFlowIssues(saveError) ?? [])), [saveError]);

  return { save, saveError, saveIssues, name, nameProblem: nameProblemOf(name), setName, flush, reload };
}
