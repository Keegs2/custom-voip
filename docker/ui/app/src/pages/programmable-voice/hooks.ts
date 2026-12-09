/**
 * Programmable Voice — server state (TanStack Query) and small behaviours.
 *
 * Query keys start with the scope's root (`['pv', <user id>, <customer>]`),
 * so one customer's data is never shown for another.
 *
 * Polled reads use `refetchInterval` (it stops while the tab is hidden),
 * `staleTime: 0` and no retry: the next poll is the retry.
 *
 * Secrets: a new API key or signing secret is created with a plain awaited
 * call in the component that shows it (never a mutation or a query, which
 * would keep it in a cache). Nothing here ever holds one.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  attachNumber,
  deleteRecording,
  detachNumber,
  getAccount,
  listAttachableNumbers,
  getCall,
  getDelivery,
  getUsage,
  listCallEvents,
  listCalls,
  listDeliveries,
  listKeys,
  listNumbers,
  listRecordings,
  listSigningSecrets,
  newIdempotencyKey,
  replayDelivery,
  retireSigningSecret,
  revokeKey,
  sendCallAction,
  updateNumber,
} from '../../api/pv';
import type { PvCall, PvCallAction, PvCallFilters, PvDeliveryFilters, PvNumberWrite } from '../../types/pv';
import { isNetworkFailure, isNotFound } from './errors';
import { isTerminal } from './labels';
import { usePvScope } from './scope';

const LIVE_MS = 2_000;
const SETTLING_MS = 5_000;
const PENDING_DELIVERY_MS = 15_000;
const LIST_LIVE_MS = 5_000;
/** After a call ends, its price, last events and callbacks arrive within this long. */
const SETTLING_WINDOW_MS = 3 * 60_000;

/* ─── Keys ─────────────────────────────────────────────────────────────── */

function usePvKeys() {
  const { queryRoot } = usePvScope();
  return useMemo(
    () => ({
      account: [...queryRoot, 'account'] as const,
      usage: [...queryRoot, 'usage'] as const,
      numbers: [...queryRoot, 'numbers'] as const,
      calls: [...queryRoot, 'calls'] as const,
      call: (callSid: string) => [...queryRoot, 'call', callSid] as const,
      deliveries: [...queryRoot, 'deliveries'] as const,
      keys: [...queryRoot, 'keys'] as const,
      secrets: [...queryRoot, 'secrets'] as const,
      recordings: [...queryRoot, 'recordings'] as const,
    }),
    [queryRoot],
  );
}

/** Reloads one family of reads after a change, without cancelling a read in flight. */
function useRefresh(): (key: readonly unknown[]) => void {
  const queryClient = useQueryClient();
  return useCallback(
    (key) => {
      void queryClient.invalidateQueries({ queryKey: key }, { cancelRefetch: false });
    },
    [queryClient],
  );
}

/* ─── Account, usage ───────────────────────────────────────────────────── */

export function useAccount() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({ queryKey: keys.account, queryFn: () => getAccount(apiCustomer) });
}

/** Today's calls and spend. The API counts usage by UTC day. */
export function useUsageToday() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: keys.usage,
    queryFn: () => {
      const today = new Date().toISOString().slice(0, 10);
      return getUsage(apiCustomer, today, today);
    },
    staleTime: 0,
    refetchInterval: 60_000,
  });
}

/* ─── Numbers ──────────────────────────────────────────────────────────── */

export function useNumbers() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({ queryKey: keys.numbers, queryFn: () => listNumbers(apiCustomer) });
}

/** Numbers assigned to the account that are not attached yet, for the Attach dialog. */
export function useAttachableNumbers(enabled: boolean) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.numbers, 'attachable'],
    queryFn: () => listAttachableNumbers(apiCustomer),
    enabled,
    staleTime: 0,
  });
}

export function useNumberChanges() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  const refresh = useRefresh();
  const done = (): void => refresh(keys.numbers);

  const attach = useMutation({
    mutationFn: (input: { did: string; fields: PvNumberWrite; idempotencyKey: string }) =>
      attachNumber(apiCustomer, input.did, input.fields, input.idempotencyKey),
    onSuccess: done,
  });
  const update = useMutation({
    mutationFn: (input: { did: string; fields: Partial<PvNumberWrite> }) => updateNumber(apiCustomer, input.did, input.fields),
    onSuccess: done,
  });
  const detach = useMutation({ mutationFn: (did: string) => detachNumber(apiCustomer, did), onSuccess: done });
  return { attach, update, detach };
}

/* ─── Calls ────────────────────────────────────────────────────────────── */

function anyLive(calls: PvCall[]): boolean {
  return calls.some((call) => !isTerminal(call.status));
}

/** The call list, newest first, a page at a time. Follows live calls on screen. */
export function useCalls(filters: PvCallFilters) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useInfiniteQuery({
    queryKey: [...keys.calls, 'list', filters],
    queryFn: ({ pageParam }) => listCalls(apiCustomer, filters, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => (anyLive(query.state.data?.pages.flatMap((page) => page.data) ?? []) ? LIST_LIVE_MS : false),
  });
}

/** The few newest calls, for the overview. */
export function useRecentCalls(limit: number) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.calls, 'recent', limit],
    queryFn: async () => (await listCalls(apiCustomer, {}, undefined, limit)).data,
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => (anyLive(query.state.data ?? []) ? LIST_LIVE_MS : 30_000),
  });
}

/**
 * How often a call's reads repeat: fast while it is live, slower for a few
 * minutes after it ends (the price, the last events and the callbacks follow
 * the hang-up), then not at all.
 */
function callPollMs(call: PvCall | undefined): number | false {
  if (call === undefined) return LIVE_MS;
  if (!isTerminal(call.status)) return LIVE_MS;
  const ended = Date.parse(call.endedAt ?? call.createdAt ?? '');
  return !Number.isNaN(ended) && Date.now() - ended < SETTLING_WINDOW_MS ? SETTLING_MS : false;
}

/** One call, followed while it is live. A call that does not exist is not asked for again. */
export function useCall(callSid: string) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: keys.call(callSid),
    queryFn: () => getCall(apiCustomer, callSid),
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => (isNotFound(query.state.error) ? false : callPollMs(query.state.data)),
  });
}

/** The call's events, followed for as long as the call is. */
export function useCallEvents(callSid: string, call: PvCall | undefined) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.call(callSid), 'events'],
    queryFn: () => listCallEvents(apiCustomer, callSid),
    enabled: call !== undefined,
    staleTime: 0,
    retry: false,
    refetchInterval: () => callPollMs(call),
  });
}

/** The call's callback deliveries; followed while the call is, and while any is still being tried. */
export function useCallDeliveries(callSid: string, call: PvCall | undefined) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.deliveries, 'call', callSid],
    queryFn: async () => (await listDeliveries(apiCustomer, { callSid }, undefined, 200)).data,
    enabled: call !== undefined,
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => {
      const following = callPollMs(call);
      if (following !== false) return following;
      return (query.state.data ?? []).some((delivery) => delivery.status === 'pending') ? PENDING_DELIVERY_MS : false;
    },
  });
}

/** The legs a call dialled. */
export function useChildCalls(callSid: string, call: PvCall | undefined) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.calls, 'legs', callSid],
    queryFn: async () => (await listCalls(apiCustomer, { parentCallSid: callSid }, undefined, 200)).data,
    enabled: call !== undefined,
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => (anyLive(query.state.data ?? []) ? LIVE_MS : callPollMs(call)),
  });
}

/** Hang up, redirect or send digits on a live call. */
export function useCallAction(callSid: string) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: (action: PvCallAction) => sendCallAction(apiCustomer, callSid, action, newIdempotencyKey()),
    onSettled: () => refresh(keys.call(callSid)),
  });
}

/* ─── Webhook deliveries ───────────────────────────────────────────────── */

export function useDeliveries(filters: PvDeliveryFilters) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useInfiniteQuery({
    queryKey: [...keys.deliveries, 'list', filters],
    queryFn: ({ pageParam }) => listDeliveries(apiCustomer, filters, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.nextCursor ?? undefined,
    staleTime: 0,
    retry: false,
  });
}

/** The few newest deliveries that were given up on, for the overview. */
export function useFailedDeliveries(limit: number) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.deliveries, 'failed', limit],
    queryFn: async () => (await listDeliveries(apiCustomer, { status: 'failed' }, undefined, limit)).data,
    staleTime: 0,
    retry: false,
  });
}

/** One delivery with what was sent and what came back. */
export function useDelivery(id: string | null) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.deliveries, 'detail', id],
    queryFn: () => getDelivery(apiCustomer, id ?? ''),
    enabled: id !== null,
    staleTime: 0,
    retry: false,
  });
}

export function useReplayDelivery() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: (id: string) => replayDelivery(apiCustomer, id, newIdempotencyKey()),
    onSuccess: () => refresh(keys.deliveries),
  });
}

/* ─── API keys, signing secrets ────────────────────────────────────────── */

export function useKeys() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  const refresh = useRefresh();
  const list = useQuery({ queryKey: keys.keys, queryFn: () => listKeys(apiCustomer) });
  const revoke = useMutation({
    mutationFn: (id: string) => revokeKey(apiCustomer, id),
    onSuccess: () => refresh(keys.keys),
  });
  return { list, revoke, reload: useCallback(() => refresh(keys.keys), [refresh, keys.keys]) };
}

export function useSigningSecrets() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  const refresh = useRefresh();
  const list = useQuery({ queryKey: keys.secrets, queryFn: () => listSigningSecrets(apiCustomer) });
  const retire = useMutation({
    mutationFn: (id: string) => retireSigningSecret(apiCustomer, id),
    onSuccess: () => refresh(keys.secrets),
  });
  return { list, retire, reload: useCallback(() => refresh(keys.secrets), [refresh, keys.secrets]) };
}

/* ─── Recordings ───────────────────────────────────────────────────────── */

export function useRecordings() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useInfiniteQuery({
    queryKey: [...keys.recordings, 'list'],
    queryFn: ({ pageParam }) => listRecordings(apiCustomer, undefined, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.nextCursor ?? undefined,
  });
}

/** The recordings of one call; followed with the call, because a recording is saved after it ends. */
export function useCallRecordings(callSid: string, call: PvCall | undefined) {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  return useQuery({
    queryKey: [...keys.recordings, 'call', callSid],
    queryFn: async () => {
      const page = await listRecordings(apiCustomer, callSid, undefined, 200);
      return page.data.filter((recording) => recording.callSid === callSid);
    },
    enabled: call !== undefined,
    staleTime: 0,
    retry: false,
    refetchInterval: () => callPollMs(call),
  });
}

export function useDeleteRecording() {
  const { apiCustomer } = usePvScope();
  const keys = usePvKeys();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: (id: string) => deleteRecording(apiCustomer, id),
    onSuccess: () => refresh(keys.recordings),
  });
}

/* ─── Small behaviours ─────────────────────────────────────────────────── */

/** The current time, refreshed every second while `ticking` (a live call's duration). */
export function useNow(ticking: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!ticking) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [ticking]);
  return now;
}

export interface IdempotencyKeys {
  /** The key to send with this body: the same key again only for the same body. */
  keyFor: (body: unknown) => string;
  /** Call once the API has answered (success or refusal): the next attempt is a new request. */
  settle: (error?: unknown) => void;
}

/**
 * Idempotency keys for a form. A request that never got an answer (the
 * network failed) is sent again with the same key, so the API cannot act on
 * it twice; anything the API answered ends that key.
 */
export function useIdempotencyKeys(): IdempotencyKeys {
  const held = useRef<{ fingerprint: string; key: string } | null>(null);
  return useMemo(
    () => ({
      keyFor: (body) => {
        const fingerprint = JSON.stringify(body);
        if (held.current?.fingerprint !== fingerprint) held.current = { fingerprint, key: newIdempotencyKey() };
        return held.current.key;
      },
      settle: (error) => {
        if (error === undefined || !isNetworkFailure(error)) held.current = null;
      },
    }),
    [],
  );
}
