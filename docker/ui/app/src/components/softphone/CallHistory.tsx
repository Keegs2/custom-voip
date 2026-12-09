import { useMemo, useState } from 'react';
import { History, Phone, PhoneIncoming, PhoneMissed, PhoneOff, PhoneOutgoing } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import type { CallHistoryEntry } from '../../types/softphone';
import { EmptyState, Loading } from './HubParts';
import { useCallHistory } from './hubData';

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

const FILTERS: { id: CallFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'missed', label: 'Missed' },
  { id: 'inbound', label: 'Incoming' },
  { id: 'outbound', label: 'Outgoing' },
];

interface CallHistoryProps {
  /** The user has no extension: there is no call history to show. */
  noPhoneLine?: boolean;
}

export function CallHistory({ noPhoneLine = false }: CallHistoryProps) {
  const { credentials, makeCall, connectionState, activeCall } = useSoftphone();
  const [filter, setFilter] = useState<CallFilter>('all');

  // Shared with the widget's missed-call badge (one cache entry; the widget
  // also refreshes it after every call).
  const { data, isPending, isError } = useCallHistory({ enabled: !noPhoneLine });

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

  if (noPhoneLine) {
    return (
      <EmptyState icon={<PhoneOff size={24} />} title="No phone line">
        Call history appears here once your account has an extension.
      </EmptyState>
    );
  }

  const canCall =
    connectionState === 'registered' && credentials !== null && (activeCall === null || activeCall.state === 'ended');

  return (
    <>
      <div className="sp-seg" role="group" aria-label="Filter calls">
        {FILTERS.map((f) => (
          <button
            key={f.id}
            type="button"
            className="sp-seg__btn sp-hl"
            aria-pressed={filter === f.id}
            onClick={() => setFilter(f.id)}
          >
            {f.label}
          </button>
        ))}
      </div>

      <div className="sp-scroll">
        {isPending ? (
          <Loading label="Loading call history" />
        ) : filtered.length === 0 ? (
          <EmptyState icon={<History size={24} />} title={filter === 'all' ? 'No calls yet' : 'Nothing here'}>
            {isError && !data
              ? 'Your call history could not be loaded.'
              : filter === 'all'
                ? 'Calls you place and receive appear here.'
                : 'No calls match this filter.'}
          </EmptyState>
        ) : (
          filtered.map((entry) => {
            // Direction and the remote party are already from the signed-in
            // user's side.
            const isMissed = entry.missed;
            const remoteParty = entry.remote_number;
            const remoteLabel = formatParty(remoteParty);
            const remoteName = entry.remote_name || remoteLabel;
            const directionLabel = isMissed ? 'Missed call' : entry.direction === 'inbound' ? 'Incoming call' : 'Outgoing call';
            const canCallBack = canCall && remoteParty !== '';

            return (
              <div key={entry.uuid} className="sp-row">
                <span
                  role="img"
                  aria-label={directionLabel}
                  title={directionLabel}
                  className="sp-avatar"
                  data-size="sm"
                  data-shape="square"
                  data-tone={isMissed ? 'danger' : entry.direction === 'inbound' ? 'ok' : 0}
                >
                  {isMissed ? <PhoneMissed size={15} /> : entry.direction === 'inbound' ? <PhoneIncoming size={15} /> : <PhoneOutgoing size={15} />}
                </span>

                <div className="sp-row__body">
                  <div className="sp-row__title" data-tone={isMissed ? 'danger' : undefined}>
                    <span>{remoteName}</span>
                  </div>
                  <div className="sp-row__sub">
                    {remoteName !== remoteLabel ? `${remoteLabel} · ` : ''}{outcome(entry)}
                  </div>
                </div>

                <span className="sp-row__meta">{formatDate(entry.start_time)}</span>

                {canCallBack && (
                  <div className="sp-row__actions">
                    <button
                      type="button"
                      className="sp-act sp-hl"
                      data-kind="call"
                      // makeCall never rejects: a failed start is rolled back
                      // and toasted inside the softphone context.
                      onClick={() => void makeCall(remoteParty)}
                      aria-label={`Call back ${remoteName}`}
                      title="Call back"
                    >
                      <Phone size={15} aria-hidden="true" />
                    </button>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </>
  );
}
