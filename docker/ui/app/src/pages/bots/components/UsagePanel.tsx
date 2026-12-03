/**
 * UsagePanel — conversations, talk time and outbound calls per day and in
 * total (`GET /bots/usage`, contract B4). Days are UTC days (the server counts
 * them that way), so the range is computed in UTC and the view says so. An
 * admin with no customer picked sees the whole platform. There are no usage
 * limits; this is what was measured. The bars are decoration.
 */
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { BarChart3 } from 'lucide-react';
import { getUsage } from '../../../api/bots';
import { Select } from '../../../components/ui/Select';
import { friendlyError, useBotKeys } from '../hooks';
import { fmtDay, fmtTalk, utcDateDaysAgo } from '../format';
import { LoadError, Loading } from './states';

const RANGES: readonly { value: string; label: string }[] = [
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
  { value: '90', label: 'Last 90 days' },
];

export function UsagePanel({ customerId, allCustomers }: { customerId: number | undefined; allCustomers: boolean }) {
  const keys = useBotKeys();
  const [days, setDays] = useState<string>('30');
  const from = utcDateDaysAgo(Number(days) - 1);
  const to = utcDateDaysAgo(0);
  const usage = useQuery({
    queryKey: keys.usage(customerId, from, to),
    queryFn: () => getUsage({ customerId, from, to }),
  });

  const rows = usage.data ? [...usage.data.days].sort((a, b) => b.day.localeCompare(a.day)) : [];
  const peak = Math.max(1, ...rows.map((r) => r.conversations));

  return (
    <div className="dl-panel">
      <div className="dl-panel-head">
        <BarChart3 size={15} aria-hidden="true" className="bab-muted" />
        <span className="dl-panel-title">Usage{allCustomers ? ': all customers' : ''}</span>
        <span className="bab-faint bab-small">Days are in UTC. Test calls are included.</span>
        <span className="bab-spacer" />
        <label className="bab-sr" htmlFor="bab-usage-range">Period</label>
        <Select id="bab-usage-range" className="dl-input" value={days} onChange={setDays} options={RANGES} size="sm" />
      </div>
      <div className="dl-panel-body bab-stack">
        {usage.isLoading && <Loading label="Loading usage…" />}
        {usage.isError && <LoadError message={friendlyError(usage.error, 'usage')} onRetry={() => void usage.refetch()} />}
        {usage.data && (
          <>
            <div className="bab-tiles">
              <div className="dl-tile">
                <span className="dl-tile-label">Conversations</span>
                <span className="dl-tile-value">{usage.data.totals.conversations.toLocaleString()}</span>
              </div>
              <div className="dl-tile">
                <span className="dl-tile-label">Talk time</span>
                <span className="dl-tile-value">{fmtTalk(usage.data.totals.talk_seconds)}</span>
              </div>
              <div className="dl-tile">
                <span className="dl-tile-label">Calls placed</span>
                <span className="dl-tile-value">{usage.data.totals.outbound_calls.toLocaleString()}</span>
                <span className="dl-tile-hint">By Operations Worker bots</span>
              </div>
            </div>
            {rows.length === 0 ? (
              <p className="bab-help">No bot conversations in this period yet.</p>
            ) : (
              <div className="bab-tablewrap">
                <table className="bab-table">
                  <caption className="bab-sr">Usage per day</caption>
                  <thead>
                    <tr>
                      <th className="dl-th" scope="col">Day</th>
                      <th className="dl-th" scope="col">Conversations</th>
                      <th className="dl-th" scope="col" aria-hidden="true" />
                      <th className="dl-th" scope="col">Talk time</th>
                      <th className="dl-th" scope="col">Calls placed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((r) => (
                      <tr key={r.day}>
                        <td>{fmtDay(r.day)}</td>
                        <td style={{ fontVariantNumeric: 'tabular-nums' }}>{r.conversations.toLocaleString()}</td>
                        <td aria-hidden="true" style={{ width: '30%' }}>
                          <div className="bab-bar">
                            <span style={{ width: `${Math.round((r.conversations / peak) * 100)}%` }} />
                          </div>
                        </td>
                        <td>{fmtTalk(r.talk_seconds)}</td>
                        <td style={{ fontVariantNumeric: 'tabular-nums' }}>{r.outbound_calls.toLocaleString()}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
