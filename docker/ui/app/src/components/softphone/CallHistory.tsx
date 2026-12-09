import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getMyCallHistory } from '../../api/cdrs';
import { useSoftphone } from '../../contexts/useSoftphone';
import type { CallHistoryEntry } from '../../types/softphone';

/** Arrow into the phone (down-left): a call I received. */
const IconInbound = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 14, height: 14 }}>
    <path d="m19.5 4.5-15 15m0 0h11.25m-11.25 0V8.25" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

/** Arrow out of the phone (up-right): a call I placed. */
const IconOutbound = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 14, height: 14 }}>
    <path d="m4.5 19.5 15-15m0 0H8.25m11.25 0v11.25" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const IconMissed = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 14, height: 14 }}>
    <path d="M6 18 18 6M6 6l12 12" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

function formatDuration(seconds: number): string {
  if (seconds === 0) return '—';
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
}

function formatDate(isoString: string): string {
  const d = new Date(isoString);
  const now = new Date();
  const diffDays = Math.floor((now.getTime() - d.getTime()) / 86400000);

  if (diffDays === 0) {
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  if (diffDays === 1) return 'Yesterday';
  if (diffDays < 7) return d.toLocaleDateString([], { weekday: 'short' });
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

/** "+17743260301" → "+1 (774) 326-0301"; an extension is shown as dialled. */
function formatParty(number: string): string {
  const match = number.match(/^\+?1?(\d{3})(\d{3})(\d{4})$/);
  if (match) return `+1 (${match[1]}) ${match[2]}-${match[3]}`;
  return /^\d{2,6}$/.test(number) ? `Ext. ${number}` : number || 'Unknown';
}

/** What happened, in the second line of a row. */
function outcome(entry: CallHistoryEntry): string {
  if (entry.missed) return 'Missed';
  if (!entry.answered) return 'No answer';
  return formatDuration(entry.duration_seconds);
}

type CallFilter = 'all' | 'inbound' | 'outbound' | 'missed';

const HISTORY_QUERY_KEY = ['softphone', 'call-history'] as const;
/** The call record is written a moment after hangup. */
const AFTER_CALL_REFRESH_MS = [2_000, 8_000] as const;

export function CallHistory() {
  const { credentials, makeCall, connectionState, activeCall } = useSoftphone();
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<CallFilter>('all');

  // My own calls, with direction / missed / the other party already worked
  // out for ME by the API (GET /cdrs/my-history). The raw CDR list cannot be
  // used here: its `direction` is the platform's (an extension-to-extension
  // call is "inbound" for the caller too) and it lists the whole customer.
  const { data, isPending, isError } = useQuery({
    queryKey: HISTORY_QUERY_KEY,
    queryFn: () => getMyCallHistory(50),
    staleTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: true,
    refetchInterval: 30_000,
  });
  const isLoading = isPending;

  // A call that just ended should appear without reopening the tab.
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

  const filtered = useMemo(
    () =>
      (data?.items ?? []).filter((entry) => {
        if (filter === 'inbound') return entry.direction === 'inbound';
        if (filter === 'outbound') return entry.direction === 'outbound';
        if (filter === 'missed') return entry.missed;
        return true;
      }),
    [data, filter],
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', gap: 0 }}>
      {/* Filter tabs */}
      <div style={{ display: 'flex', gap: 4, padding: '0 0 10px', borderBottom: '1px solid var(--t-line-soft)' }}>
        {(['all', 'inbound', 'outbound', 'missed'] as CallFilter[]).map((f) => (
          <button
            key={f}
            type="button"
            onClick={() => setFilter(f)}
            className="sp-filter-btn"
            style={{
              flex: 1,
              padding: '5px 4px',
              borderRadius: 7,
              fontSize: '0.65rem',
              fontWeight: 600,
              textTransform: 'uppercase',
              letterSpacing: '0.06em',
              background: filter === f ? 'color-mix(in srgb, var(--t-accent) 15%, transparent)' : 'transparent',
              border: filter === f ? '1px solid color-mix(in srgb, var(--t-accent) 30%, transparent)' : '1px solid transparent',
              color: filter === f ? 'var(--t-accent-line)' : 'var(--t-line-strong)',
              cursor: 'pointer',
            }}
          >
            {f}
          </button>
        ))}
      </div>

      {/* List */}
      <div style={{ flex: 1, overflowY: 'auto', paddingTop: 6 }}>
        {isLoading ? (
          <div style={{ display: 'flex', justifyContent: 'center', padding: 24 }}>
            <div style={{ width: 20, height: 20, border: '2px solid var(--t-line)', borderTopColor: 'var(--t-accent-line)', borderRadius: '50%', animation: 'spin 0.8s linear infinite' }} />
          </div>
        ) : filtered.length === 0 ? (
          <div style={{ textAlign: 'center', color: 'var(--t-text-faint)', fontSize: '0.8rem', padding: '24px 16px' }}>
            {isError && !data ? 'Could not load call history' : 'No calls found'}
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            {filtered.map((entry) => {
              // Direction and the remote party are already from the
              // signed-in user's side.
              const isMissed = entry.missed;
              const remoteParty = entry.remote_number;
              const remoteLabel = formatParty(remoteParty);
              const remoteName = entry.remote_name || remoteLabel;
              const directionLabel = isMissed ? 'Missed call' : entry.direction === 'inbound' ? 'Incoming call' : 'Outgoing call';
              const canCallBack = connectionState === 'registered' && credentials !== null && remoteParty !== '';

              return (
                <div
                  key={entry.uuid}
                  className="sp-history-row"
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                    padding: '8px 6px',
                    borderRadius: 8,
                  }}
                >
                  {/* Direction icon */}
                  <div
                    role="img"
                    aria-label={directionLabel}
                    title={directionLabel}
                    style={{
                      width: 28,
                      height: 28,
                      borderRadius: 8,
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      flexShrink: 0,
                      background: isMissed ? 'color-mix(in srgb, var(--t-danger-solid) 10%, transparent)'
                        : entry.direction === 'inbound' ? 'color-mix(in srgb, var(--t-ok-solid) 10%, transparent)'
                        : 'color-mix(in srgb, var(--t-accent) 10%, transparent)',
                      color: isMissed ? 'var(--t-danger-fg)'
                        : entry.direction === 'inbound' ? 'var(--t-ok-solid)'
                        : 'var(--t-accent)',
                    }}
                  >
                    {isMissed ? <IconMissed /> : entry.direction === 'inbound' ? <IconInbound /> : <IconOutbound />}
                  </div>

                  {/* Details */}
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontSize: '0.8rem', fontWeight: 600, color: isMissed ? 'var(--t-danger-fg)' : 'var(--t-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {remoteName}
                    </div>
                    <div style={{ fontSize: '0.68rem', color: 'var(--t-text-faint)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {remoteName !== remoteLabel ? `${remoteLabel} · ` : ''}{outcome(entry)}
                    </div>
                  </div>

                  {/* Date + call back */}
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 4, flexShrink: 0 }}>
                    <div style={{ fontSize: '0.65rem', color: 'var(--t-text-faint)' }}>
                      {formatDate(entry.start_time)}
                    </div>
                    {canCallBack && (
                      <button
                        type="button"
                        // makeCall never rejects: a failed start is rolled back
                        // and toasted inside the softphone context.
                        onClick={() => void makeCall(remoteParty)}
                        aria-label={`Call back ${remoteName}`}
                        className="sp-callback-btn"
                        style={{
                          background: 'color-mix(in srgb, var(--t-ok-solid) 10%, transparent)',
                          border: '1px solid color-mix(in srgb, var(--t-ok-solid) 20%, transparent)',
                          borderRadius: 5,
                          color: 'var(--t-ok-fg)',
                          fontSize: '0.6rem',
                          fontWeight: 600,
                          padding: '2px 6px',
                          cursor: 'pointer',
                        }}
                      >
                        Call
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
