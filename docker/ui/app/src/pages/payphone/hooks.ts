/**
 * Payphone — server state (TanStack Query).
 *
 * Everything on the page is a polled read. Polling uses React Query's
 * `refetchInterval`, which stops while the tab is hidden, refetches when it
 * is shown again (`staleTime: 0`), and never starts a request for a query
 * that is still in flight. Manual refreshes pass `cancelRefetch: false` for
 * the same reason: two requests for one read never overlap. Polled reads do
 * not retry; the next poll is the retry.
 *
 * Query keys start with `['payphone', <user id>]` (the cache is also cleared
 * on login and logout).
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query';
import { useAuth } from '../../contexts/useAuth';
import {
  getAgentRun,
  getAgentStatus,
  getPayphoneCall,
  getPayphoneHealth,
  getPayphoneInfo,
  getPayphoneStatus,
  getPayphoneSummary,
  getPrepaidAccount,
  listBillingRuns,
  listPaymentChannels,
  listPayphoneCalls,
  listPayphoneEvents,
  runBillingNow,
  startAgentRun,
} from '../../api/payphone';
import type { AgentRun, AgentStatus, PayphoneEvent, RunRequest, Scenario } from '../../types/payphone';
import { describeError, isNotFound, type ErrorSubject } from './errors';

const CALLS_SHOWN = 50;
const EVENTS_PAGE_SIZE = 500;
const EVENTS_KEPT = 3000;

const STATUS_RETRY_MS = 5_000;
const STATUS_IDLE_MS = 30_000;
const RUN_FOLLOW_MS = 1_000;

/* ─── keys ─────────────────────────────────────────────────────────────── */

function usePayphoneKeys() {
  const { user } = useAuth();
  const userId = user?.id ?? 'anon';
  return useMemo(() => {
    const root = ['payphone', userId] as const;
    const data = [...root, 'data'] as const;
    return {
      status: [...root, 'status'] as QueryKey,
      events: [...root, 'events'] as QueryKey,
      run: (runId: string) => [...root, 'run', runId] as QueryKey,
      call: (callId: string) => [...root, 'call', callId] as QueryKey,
      /** Prefix of every polled read a run or a billing run can change. */
      data: data as QueryKey,
      info: [...data, 'info'] as QueryKey,
      health: [...data, 'health'] as QueryKey,
      agent: [...data, 'agent'] as QueryKey,
      account: (address: string) => [...data, 'account', address] as QueryKey,
      calls: [...data, 'calls'] as QueryKey,
      channels: [...data, 'channels'] as QueryKey,
      billingRuns: [...data, 'billing-runs'] as QueryKey,
      summary: [...data, 'summary'] as QueryKey,
    };
  }, [userId]);
}

/* ─── status gate ──────────────────────────────────────────────────────── */

/**
 * `GET /payphone/status`, read before anything else. It keeps polling: fast
 * while the service is not answering, slowly otherwise, so the page opens
 * by itself once Payphone is set up or comes back.
 */
export function usePayphoneStatus() {
  const keys = usePayphoneKeys();
  return useQuery({
    queryKey: keys.status,
    queryFn: getPayphoneStatus,
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => {
      const status = query.state.data;
      return status !== undefined && (status.reachable || !status.configured) ? STATUS_IDLE_MS : STATUS_RETRY_MS;
    },
  });
}

/* ─── polled reads ─────────────────────────────────────────────────────── */

/** A polled read as the panels use it. `error` is a plain sentence; earlier data is kept. */
export interface Loaded<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
}

function usePolled<T>(
  queryKey: QueryKey,
  queryFn: () => Promise<T>,
  intervalMs: number,
  enabled: boolean,
  subject: ErrorSubject = 'service',
): Loaded<T> {
  const query = useQuery({ queryKey, queryFn, enabled, refetchInterval: intervalMs, staleTime: 0, retry: false });
  return {
    data: query.data ?? null,
    error: query.error === null ? null : describeError(query.error, subject),
    loading: enabled && query.isPending,
  };
}

interface EventFeedData {
  events: PayphoneEvent[];
  lastId: number;
}

const NO_EVENTS: EventFeedData = { events: [], lastId: 0 };

/** The live timeline: each poll asks only for events after the last one it has seen. */
function useEventFeed(enabled: boolean): Loaded<PayphoneEvent[]> {
  const keys = usePayphoneKeys();
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: keys.events,
    queryFn: async (): Promise<EventFeedData> => {
      let feed = queryClient.getQueryData<EventFeedData>(keys.events) ?? NO_EVENTS;
      // A full page means more are waiting, so keep reading until one is short.
      for (;;) {
        const { lastId } = feed;
        const page = await listPayphoneEvents(lastId, EVENTS_PAGE_SIZE);
        const fresh = page.events.filter((event) => event.id > lastId);
        const newest = fresh.at(-1);
        if (newest === undefined) break;
        feed = { events: [...feed.events, ...fresh].slice(-EVENTS_KEPT), lastId: newest.id };
        if (page.events.length < EVENTS_PAGE_SIZE) break;
      }
      return feed;
    },
    enabled,
    refetchInterval: 1_500,
    staleTime: 0,
    retry: false,
    // The feed object is reused when nothing arrived; comparing 3000 events on every poll would be waste.
    structuralSharing: false,
  });
  return {
    data: query.data?.events ?? null,
    error: query.error === null ? null : describeError(query.error),
    loading: enabled && query.isPending,
  };
}

/**
 * Every polled read of the page. `live` is false while the service is not
 * answering: polling pauses and what is on screen stays.
 */
export function usePayphoneData(live: boolean) {
  const keys = usePayphoneKeys();
  const info = usePolled(keys.info, getPayphoneInfo, 60_000, live);
  const health = usePolled(keys.health, getPayphoneHealth, 10_000, live);
  const agent = usePolled(keys.agent, getAgentStatus, 4_000, live, 'agent');
  const calls = usePolled(keys.calls, () => listPayphoneCalls(CALLS_SHOWN, 0), 3_000, live);
  const channels = usePolled(keys.channels, listPaymentChannels, 5_000, live);
  const billingRuns = usePolled(keys.billingRuns, listBillingRuns, 5_000, live);
  const summary = usePolled(keys.summary, getPayphoneSummary, 6_000, live);
  const events = useEventFeed(live);

  const agentAddress = agent.data?.address ?? null;
  const account = usePolled(
    keys.account(agentAddress ?? ''),
    () => getPrepaidAccount(agentAddress ?? ''),
    6_000,
    live && agentAddress !== null,
  );

  return { info, health, agent, calls, channels, billingRuns, summary, events, account };
}

/** Reloads what a run or a billing run changes, without waiting for the next poll. */
function useRefreshData(): () => void {
  const keys = usePayphoneKeys();
  const queryClient = useQueryClient();
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: keys.data }, { cancelRefetch: false });
  }, [queryClient, keys.data]);
}

/** One call record, for a call that is past the newest calls on screen (linked from an old billing run). */
export function usePayphoneCall(callId: string | null) {
  const keys = usePayphoneKeys();
  return useQuery({
    queryKey: keys.call(callId ?? ''),
    queryFn: () => getPayphoneCall(callId ?? ''),
    enabled: callId !== null,
  });
}

/* ─── agent runs ───────────────────────────────────────────────────────── */

export interface RunProblem {
  scenario: Scenario;
  message: string;
}

export interface AgentRunControl {
  /** The run this page started, or the agent's last one when it has started none. */
  run: AgentRun | null;
  /** True while the agent cannot take another run. */
  busy: boolean;
  /** True when the agent is busy with a run this page did not start. */
  busyElsewhere: boolean;
  /** Why the last attempt to start or follow a run failed. */
  problem: RunProblem | null;
  start: (request: RunRequest) => void;
}

/**
 * Which run the page shows. The run this page started wins until it has
 * ended and the agent reports a later one; for one and the same run, the
 * copy that has ended wins.
 */
function shownRun(own: AgentRun | null, reported: AgentRun | null): AgentRun | null {
  if (own === null || reported === null) return own ?? reported;
  if (own.id === reported.id) return own.state === 'running' ? reported : own;
  return own.state !== 'running' && reported.started_at > own.started_at ? reported : own;
}

/**
 * Starts an agent scenario and follows it, once a second, until it is done
 * or has failed; then reloads what the run changed.
 */
export function useAgentRun(status: AgentStatus | null, live: boolean): AgentRunControl {
  const keys = usePayphoneKeys();
  const refresh = useRefreshData();
  const [started, setStarted] = useState<AgentRun | null>(null);
  const [startProblem, setStartProblem] = useState<RunProblem | null>(null);

  const startedId = started?.id ?? null;
  const follow = useQuery({
    queryKey: keys.run(startedId ?? ''),
    queryFn: () => getAgentRun(startedId ?? ''),
    enabled: live && startedId !== null,
    staleTime: 0,
    retry: false,
    refetchInterval: (query) => {
      const ended = query.state.data !== undefined && query.state.data.state !== 'running';
      return ended || isNotFound(query.state.error) ? false : RUN_FOLLOW_MS;
    },
  });

  let own: AgentRun | null = follow.data ?? started;
  if (started !== null && follow.data === undefined && isNotFound(follow.error)) {
    own = { ...started, state: 'failed', error: 'The agent no longer has a record of this run. It may have restarted.' };
  }
  const run = shownRun(own, status?.last_run ?? null);
  const ownRunning = own !== null && own.state === 'running';

  const endedRunId = own !== null && own.state !== 'running' ? own.id : null;
  useEffect(() => {
    if (endedRunId !== null) refresh();
  }, [endedRunId, refresh]);

  const mutation = useMutation({
    mutationFn: startAgentRun,
    onMutate: () => setStartProblem(null),
    onSuccess: (accepted, request) => {
      setStarted({
        id: accepted.run_id,
        scenario: request.scenario,
        state: 'running',
        started_at: new Date().toISOString(),
        finished_at: null,
        result: null,
        error: null,
      });
      refresh();
    },
    onError: (failure, request) => {
      setStartProblem({ scenario: request.scenario, message: describeError(failure, 'agent') });
    },
  });

  const followProblem: RunProblem | null =
    ownRunning && own !== null && follow.error !== null
      ? { scenario: own.scenario, message: describeError(follow.error, 'agent') }
      : null;

  const reportedBusy = status?.busy === true;
  const starting = mutation.isPending;
  return {
    run,
    busy: starting || ownRunning || reportedBusy,
    busyElsewhere: reportedBusy && !starting && !ownRunning,
    problem: startProblem ?? followProblem,
    start: mutation.mutate,
  };
}

/* ─── billing ──────────────────────────────────────────────────────────── */

/** `POST /payphone/demo/billing-runs`; reloads channels, runs and calls when it returns. */
export function useRunBilling() {
  const refresh = useRefreshData();
  return useMutation({ mutationFn: runBillingNow, onSettled: refresh });
}
