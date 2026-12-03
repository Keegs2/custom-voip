/** The calls table: what the agent agreed to, what each call really cost, and what was paid. */
import type { CallRecord } from '../../../types/payphone';
import { clock, usd } from '../format';
import type { Loaded } from '../hooks';
import { MODE_SHORT, callStateLabel, settlementLabel } from '../labels';
import { Empty, PanelState, Pill } from './bits';

interface CallsTableProps {
  calls: Loaded<CallRecord[]>;
  onOpenCall: (callId: string) => void;
}

export function CallsTable({ calls, onOpenCall }: CallsTableProps) {
  const rows = calls.data ?? [];

  return (
    <section className="dl-panel pp-panel" aria-labelledby="pp-calls-title">
      <header className="dl-panel-head">
        <h2 id="pp-calls-title" className="dl-panel-title">
          Calls
        </h2>
        {rows.length > 0 && <span className="dl-count">{rows.length}</span>}
        <p className="dl-panel-sub">
          What the agent agreed to, what the call really cost, and what was paid. Choose a call to see the sums.
        </p>
      </header>
      {(rows.length === 0 || calls.error !== null) && (
        <div className="dl-panel-body pp-panel-body">
          <PanelState loading={calls.loading} error={calls.error} hasData={rows.length > 0} loadingLabel="Loading calls…" />
          {!calls.loading && calls.error === null && rows.length === 0 && (
            <Empty>No calls yet. Run a capped or an open-ended call above.</Empty>
          )}
        </div>
      )}
      {rows.length > 0 && (
        <div className="pp-table-wrap" role="region" aria-labelledby="pp-calls-title" tabIndex={0}>
          <table className="pp-table">
            <thead>
              <tr>
                <th scope="col" className="dl-th">Call</th>
                <th scope="col" className="dl-th">Type</th>
                <th scope="col" className="dl-th">State</th>
                <th scope="col" className="dl-th pp-num">Seconds</th>
                <th scope="col" className="dl-th pp-num">Agreed</th>
                <th scope="col" className="dl-th pp-num">Real cost</th>
                <th scope="col" className="dl-th pp-num">Credited</th>
                <th scope="col" className="dl-th">Payment</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((call) => {
                const state = callStateLabel(call);
                const settlement = settlementLabel(call);
                return (
                  <tr key={call.id} className="dl-row">
                    <th scope="row">
                      <button type="button" className="pp-row-btn" onClick={() => onOpenCall(call.id)}>
                        <span className="pp-mono">{call.to}</span>
                        <span className="pp-row-sub">{clock(call.created_at)}</span>
                        <span className="pp-sr">Show how this call was rated and paid</span>
                      </button>
                    </th>
                    <td>{MODE_SHORT[call.mode]}</td>
                    <td>
                      <Pill tone={state.tone}>{state.label}</Pill>
                    </td>
                    <td className="pp-num">{call.billsec}</td>
                    <td className="pp-num">{usd(call.authorized_usd)}</td>
                    <td className="pp-num pp-strong">{usd(call.rated_usd)}</td>
                    <td className="pp-num">{usd(call.credited_usd)}</td>
                    <td>
                      <Pill tone={settlement.tone}>{settlement.label}</Pill>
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
