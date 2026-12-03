import { useState } from 'react';
import { describeError } from '../api/client';
import type { Api, BillingRun, Channel } from '../api/types';
import type { Resource } from '../hooks/usePolling';
import { dateTime, plural, shortHex, usd } from '../lib/format';
import { Badge, Empty, Hex, Notice, PanelState, TxLink } from './ui';

function channelBadge(channel: Channel) {
  if (channel.closed) return <Badge tone="neutral">Closed</Badge>;
  if (channel.active_call_id !== null) return <Badge tone="ok">In a call</Badge>;
  return <Badge tone="info">Open</Badge>;
}

function Channels({ channels }: { channels: Resource<Channel[]> }) {
  const rows = channels.data ?? [];
  return (
    <>
      <h3>Payment channels</h3>
      <PanelState
        loading={channels.loading}
        error={channels.error}
        hasData={rows.length > 0}
        loadingLabel="Loading channels…"
      />
      {!channels.loading && channels.error === null && rows.length === 0 && (
        <Empty>No channel yet. The first open-ended call opens one with a deposit.</Empty>
      )}
      {rows.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Channel</th>
                <th scope="col" className="num">
                  Deposit
                </th>
                <th scope="col" className="num">
                  Charged
                </th>
                <th scope="col" className="num">
                  Claimed
                </th>
                <th scope="col" className="num">
                  Unclaimed
                </th>
                <th scope="col" className="num">
                  Remaining
                </th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((channel) => (
                <tr key={channel.channel_id}>
                  <th scope="row">
                    <Hex value={channel.channel_id} />
                    <span className="row-sub">
                      payer <Hex value={channel.payer} />
                    </span>
                  </th>
                  <td className="num">{usd(channel.deposit_usd)}</td>
                  <td className="num">{usd(channel.charged_usd)}</td>
                  <td className="num">{usd(channel.claimed_usd)}</td>
                  <td className="num strong">{usd(channel.unclaimed_usd)}</td>
                  <td className="num">{usd(channel.remaining_usd)}</td>
                  <td>{channelBadge(channel)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function RunDetail({ run, onOpenCall }: { run: BillingRun; onOpenCall: (callId: string) => void }) {
  const callCount = run.claims.reduce((count, claim) => count + claim.call_ids.length, 0);
  return (
    <details className="run">
      <summary>
        <span className="run-when">{dateTime(run.at)}</span>
        <span className="run-what">
          {run.error !== null
            ? 'Did not complete'
            : `${usd(run.total_usd)} claimed for ${plural(callCount, 'call', 'calls')}`}
        </span>
        <Badge tone={run.error !== null ? 'danger' : 'neutral'}>
          {run.trigger === 'manual' ? 'Run by hand' : 'On schedule'}
        </Badge>
      </summary>
      <div className="run-body">
        {run.error !== null && <Notice tone="danger">{run.error}</Notice>}
        {run.claims.length === 0 ? (
          <p className="muted">Nothing was waiting to be claimed.</p>
        ) : (
          <ul className="claims">
            {run.claims.map((claim) => (
              <li key={claim.channel_id}>
                <span>
                  <strong>{usd(claim.amount_usd)}</strong> from channel <Hex value={claim.channel_id} />
                </span>
                <span className="claim-calls">
                  {claim.call_ids.map((callId) => (
                    <button key={callId} type="button" className="btn btn-quiet mono" onClick={() => onOpenCall(callId)}>
                      {shortHex(callId, 10, 4)}
                      <span className="sr-only"> (open this call)</span>
                    </button>
                  ))}
                </span>
              </li>
            ))}
          </ul>
        )}
        <dl className="kv">
          <div>
            <dt>Claim transaction</dt>
            <dd>{run.claim_transaction === null ? 'None' : <TxLink hash={run.claim_transaction} />}</dd>
          </div>
          <div>
            <dt>Settle transaction</dt>
            <dd>{run.settle_transaction === null ? 'None' : <TxLink hash={run.settle_transaction} />}</dd>
          </div>
          {run.skipped.length > 0 && (
            <div>
              <dt>Left for the next run</dt>
              <dd>
                {plural(run.skipped.length, 'channel', 'channels')} with a call still in progress
              </dd>
            </div>
          )}
        </dl>
      </div>
    </details>
  );
}

interface BillingProps {
  api: Api;
  channels: Resource<Channel[]>;
  runs: Resource<BillingRun[]>;
  onOpenCall: (callId: string) => void;
  /** Reloads what a billing run changes: channels, runs and calls. */
  onRan: () => void;
}

export function Billing({ api, channels, runs, onOpenCall, onRan }: BillingProps) {
  const [running, setRunning] = useState(false);
  const [outcome, setOutcome] = useState<{ tone: 'info' | 'warn' | 'danger'; text: string } | null>(null);
  const pastRuns = [...(runs.data ?? [])].sort((a, b) => b.at.localeCompare(a.at));

  const runNow = async (): Promise<void> => {
    setRunning(true);
    setOutcome(null);
    try {
      const run = await api.runBilling();
      if (run.error !== null) {
        setOutcome({ tone: 'warn', text: `The billing run reported a problem: ${run.error}` });
      } else if (run.claims.length === 0) {
        setOutcome({ tone: 'info', text: 'The billing run finished. Nothing was waiting to be claimed.' });
      } else {
        setOutcome({
          tone: 'info',
          text: `The billing run finished: ${usd(run.total_usd)} claimed from ${plural(run.claims.length, 'channel', 'channels')} in one payment.`,
        });
      }
      onRan();
    } catch (failure) {
      setOutcome({ tone: 'danger', text: describeError(failure) });
    } finally {
      setRunning(false);
    }
  };

  return (
    <section className="card panel" aria-labelledby="billing-title">
      <header className="panel-head">
        <div>
          <h2 id="billing-title">Billing</h2>
          <p className="panel-lede">
            Vouchers are signed promises. A billing run turns the bills of every finished open-ended call into one
            payment on the chain.
          </p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => void runNow()} disabled={running}>
          {running ? 'Running…' : 'Run billing now'}
        </button>
      </header>
      <div aria-live="polite">{outcome !== null && <Notice tone={outcome.tone}>{outcome.text}</Notice>}</div>

      <Channels channels={channels} />

      <h3>Past billing runs</h3>
      <PanelState
        loading={runs.loading}
        error={runs.error}
        hasData={pastRuns.length > 0}
        loadingLabel="Loading billing runs…"
      />
      {!runs.loading && runs.error === null && pastRuns.length === 0 && (
        <Empty>No billing run yet. Finish an open-ended call, then run billing.</Empty>
      )}
      <div className="runs">
        {pastRuns.map((run) => (
          <RunDetail key={run.id} run={run} onOpenCall={onOpenCall} />
        ))}
      </div>
    </section>
  );
}
