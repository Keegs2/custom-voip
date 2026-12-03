import type { CallRecord } from '../api/types';
import type { Resource } from '../hooks/usePolling';
import { clock, usd } from '../lib/format';
import { MODE_SHORT, callStateBadge, settlementBadge } from './callLabels';
import { Badge, Empty, PanelState } from './ui';

interface CallsTableProps {
  calls: Resource<CallRecord[]>;
  onOpenCall: (callId: string) => void;
}

export function CallsTable({ calls, onOpenCall }: CallsTableProps) {
  const rows = calls.data ?? [];

  return (
    <section className="card panel" aria-labelledby="calls-title">
      <header className="panel-head">
        <div>
          <h2 id="calls-title">Calls</h2>
          <p className="panel-lede">
            What the agent agreed to, what the call really cost, and what was paid. Choose a call to see the sums.
          </p>
        </div>
      </header>
      <PanelState loading={calls.loading} error={calls.error} hasData={rows.length > 0} loadingLabel="Loading calls…" />
      {!calls.loading && calls.error === null && rows.length === 0 && (
        <Empty>No calls yet. Run a capped or an open-ended call above.</Empty>
      )}
      {rows.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Call</th>
                <th scope="col">Mode</th>
                <th scope="col">State</th>
                <th scope="col" className="num">
                  Seconds
                </th>
                <th scope="col" className="num">
                  Authorized
                </th>
                <th scope="col" className="num">
                  Rated
                </th>
                <th scope="col" className="num">
                  Credited
                </th>
                <th scope="col">Settlement</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((call) => {
                const state = callStateBadge(call);
                const settlement = settlementBadge(call);
                return (
                  <tr key={call.id}>
                    <th scope="row">
                      <button type="button" className="row-button" onClick={() => onOpenCall(call.id)}>
                        <span className="mono">{call.to}</span>
                        <span className="row-sub">{clock(call.created_at)}</span>
                        <span className="sr-only">Show the detail of this call</span>
                      </button>
                    </th>
                    <td>{MODE_SHORT[call.mode]}</td>
                    <td>
                      <Badge tone={state.tone}>{state.label}</Badge>
                    </td>
                    <td className="num">{call.billsec}</td>
                    <td className="num">{usd(call.authorized_usd)}</td>
                    <td className="num strong">{usd(call.rated_usd)}</td>
                    <td className="num">{usd(call.credited_usd)}</td>
                    <td>
                      <Badge tone={settlement.tone}>{settlement.label}</Badge>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
