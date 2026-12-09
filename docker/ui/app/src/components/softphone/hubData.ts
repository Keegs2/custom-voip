/**
 * Shared data and helpers of the softphone hub: the directory and call-history
 * queries (one cache entry each, whoever reads them), the "missed calls I have
 * not looked at" marker, and small formatting helpers. No components here.
 */
import { useEffect, useRef, useSyncExternalStore } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getDirectory } from '../../api/extensions';
import { getMyCallHistory } from '../../api/cdrs';
import type { ActiveCall, CallHistoryEntry, Extension, PresenceStatus } from '../../types/softphone';

/* ─── Presence ───────────────────────────────────────────── */

/** List order: people you can reach now first, offline last. */
export const PRESENCE_RANK: Record<PresenceStatus, number> = {
  available: 0,
  busy: 1,
  away: 2,
  dnd: 3,
  offline: 4,
};

export const PRESENCE_LABEL: Record<PresenceStatus, string> = {
  available: 'Available',
  busy: 'Busy',
  away: 'Away',
  dnd: 'Do not disturb',
  offline: 'Offline',
};

/** A presence value from anywhere (directory row, chat participant). */
export function toPresence(status: string | null | undefined): PresenceStatus {
  // An unknown status from a newer API sorts (and renders) as offline.
  return status != null && status in PRESENCE_RANK ? (status as PresenceStatus) : 'offline';
}

export function presenceOf(ext: Extension): PresenceStatus {
  return toPresence(ext.presence_status);
}

/** Presence group first, then name (A-Z, "Ext 2" before "Ext 10"), then extension. */
export function byPresenceThenName(a: Extension, b: Extension): number {
  return (
    PRESENCE_RANK[presenceOf(a)] - PRESENCE_RANK[presenceOf(b)] ||
    (a.display_name ?? '').localeCompare(b.display_name ?? '', undefined, { sensitivity: 'base', numeric: true }) ||
    a.extension.localeCompare(b.extension, undefined, { numeric: true })
  );
}

/* ─── Directory ──────────────────────────────────────────── */

/**
 * How often the directory (and with it everyone's presence) is re-read while
 * something on screen shows it. The server treats a user as offline 60 s after
 * their last heartbeat, so a 10 s poll shows a sign-in within seconds and a
 * closed tab within about a minute.
 */
export const DIRECTORY_REFRESH_MS = 10_000;

export function directoryKey(customerId: number | undefined) {
  return ['softphone', 'directory', customerId ?? null] as const;
}

/**
 * The extension directory of one customer. Presence is part of the rows, so
 * the list is only as live as this query: it polls while a component that
 * uses it is mounted, and again on window focus. Earlier rows stay on screen
 * during a refetch.
 */
export function useDirectory(customerId: number | undefined, enabled = true) {
  return useQuery({
    queryKey: directoryKey(customerId),
    queryFn: () => getDirectory(customerId),
    refetchInterval: DIRECTORY_REFRESH_MS,
    refetchOnWindowFocus: true,
    staleTime: 0,
    enabled,
  });
}

/* ─── Call history ───────────────────────────────────────── */

export const HISTORY_QUERY_KEY = ['softphone', 'call-history'] as const;
/** The call record is written a moment after hangup. */
const AFTER_CALL_REFRESH_MS = [2_000, 8_000] as const;
const HISTORY_REFRESH_MS = 30_000;
/** The slower pace of the widget's own reader (it only feeds the missed badge). */
export const HISTORY_BADGE_REFRESH_MS = 60_000;

/**
 * My own calls, with direction / missed / the other party already worked out
 * for ME by the API (GET /cdrs/my-history). The raw CDR list cannot be used
 * here: its `direction` is the platform's (an extension-to-extension call is
 * "inbound" for the caller too) and it lists the whole customer.
 */
export function useCallHistory(options: { enabled?: boolean; refetchInterval?: number } = {}) {
  return useQuery({
    queryKey: HISTORY_QUERY_KEY,
    queryFn: () => getMyCallHistory(50),
    staleTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: true,
    refetchInterval: options.refetchInterval ?? HISTORY_REFRESH_MS,
    enabled: options.enabled ?? true,
  });
}

/** A call that just ended (or rang out) should appear without reopening the tab. */
export function useRefreshHistoryAfterCall(activeCall: ActiveCall | null): void {
  const queryClient = useQueryClient();
  const hadCallRef = useRef(false);
  const onCall = activeCall !== null;
  useEffect(() => {
    if (onCall) {
      hadCallRef.current = true;
      return;
    }
    if (!hadCallRef.current) return;
    hadCallRef.current = false;
    const timers = AFTER_CALL_REFRESH_MS.map((ms) =>
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: HISTORY_QUERY_KEY }), ms),
    );
    return () => timers.forEach((t) => window.clearTimeout(t));
  }, [onCall, queryClient]);
}

/* ─── Missed calls not looked at yet ─────────────────────────
 * The time the user last had the History tab open, per user, in localStorage.
 * A tiny external store so every reader updates together and nothing needs a
 * setState in an effect. */

const SEEN_KEY_PREFIX = 'softphone-missed-seen:';
/** First use on this browser: only the last day's missed calls count as new. */
const FIRST_RUN_LOOKBACK_MS = 24 * 60 * 60 * 1000;
const seenListeners = new Set<() => void>();

function subscribeSeen(listener: () => void): () => void {
  seenListeners.add(listener);
  return () => seenListeners.delete(listener);
}

function readSeen(userId: number): number | null {
  try {
    const raw = localStorage.getItem(SEEN_KEY_PREFIX + userId);
    const value = raw === null ? NaN : Number(raw);
    return Number.isFinite(value) ? value : null;
  } catch {
    return null;
  }
}

function writeSeen(userId: number, at: number): void {
  try {
    localStorage.setItem(SEEN_KEY_PREFIX + userId, String(at));
  } catch {
    // storage unavailable: the badge simply does not persist
  }
  seenListeners.forEach((listener) => listener());
}

/** The user has looked at their call history now. */
export function markMissedSeen(userId: number | undefined): void {
  if (userId !== undefined) writeSeen(userId, Date.now());
}

/** When the user last looked at their history (null until known). */
export function useMissedSeenAt(userId: number | undefined): number | null {
  useEffect(() => {
    if (userId !== undefined && readSeen(userId) === null) {
      writeSeen(userId, Date.now() - FIRST_RUN_LOOKBACK_MS);
    }
  }, [userId]);
  return useSyncExternalStore(
    subscribeSeen,
    () => (userId === undefined ? null : readSeen(userId)),
    () => null,
  );
}

export function countUnseenMissed(items: readonly CallHistoryEntry[] | undefined, seenAt: number | null): number {
  if (!items || seenAt === null) return 0;
  return items.reduce(
    (n, entry) => (entry.missed && new Date(entry.start_time).getTime() > seenAt ? n + 1 : n),
    0,
  );
}

/* ─── Formatting ─────────────────────────────────────────── */

/** "+17743260301" → "+1 (774) 326-0301"; anything else as given. */
export function formatPhoneNumber(did: string): string {
  const match = did.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  if (match) return `+1 (${match[1]}) ${match[2]}-${match[3]}`;
  return did;
}

/** A call's clock: "02:14", or "1:02:14" past the hour. */
export function formatCallClock(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

/** The other party of a call: their name when we have one, else the number. */
export function callPartyName(call: Pick<ActiveCall, 'remoteName' | 'remoteNumber'>): string {
  return call.remoteName && call.remoteName !== call.remoteNumber ? call.remoteName : call.remoteNumber;
}

/** Up to two initials: "Dana Whitfield" → "DW", "1042" → "1". */
export function initialsOf(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return '?';
  if (words.length === 1 || !/^[a-z]/i.test(words[0])) return words[0].charAt(0).toUpperCase();
  return (words[0].charAt(0) + words[words.length - 1].charAt(0)).toUpperCase();
}

/** A stable avatar tone (0-3) for a name: the same person keeps their colour. */
export function avatarTone(name: string): 0 | 1 | 2 | 3 {
  let hash = 0;
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) | 0;
  return (Math.abs(hash) % 4) as 0 | 1 | 2 | 3;
}
