/**
 * Billing: the payment channels, "Run billing now", and past billing runs.
 * A billing run turns the bills of every finished open-ended call into one
 * payment on the chain.
 */
import { useState } from 'react';
import { Button } from '../../../components/ui/Button';
import { Disclosure } from '../../../components/layout/kit';
import type { BillingRun, PaymentChannel } from '../../../types/payphone';
import { describeError } from '../errors';
import { dateTime, plural, shortHex, usd } from '../format';
import { useRunBilling, type Loaded } from '../hooks';
import { Empty, Hex, Notice, PanelState, Pill, TxLink, type NoticeTone } from './bits';

function ChannelState({ channel }: { channel: PaymentChannel }) {
  if (channel.closed) return <Pill tone="neutral">Closed</Pill>;
  if (channel.active_call_id !== null) return <Pill tone="ok">In a call</Pill>;
  return <Pill tone="info">Open</Pill>;
}

function Channels({ channels }: { channels: Loaded<PaymentChannel[]> }) {
  const rows = channels.data ?? [];
  return (
    <>
      <h3 id="pp-channels-title" className="dl-section-title">
        Payment channels
      </h3>
      <PanelState loading={channels.loading} error={channels.error} hasData={rows.length > 0} loadingLabel="Loading channels…" />
      {!channels.loading && channels.error === null && rows.length === 0 && (
        <Empty>No channel yet. The first open-ended call opens one with a deposit.</Empty>
      )}
      {rows.length > 0 && (
        <div className="pp-table-wrap pp-table-wrap--inset" role="region" aria-labelledby="pp-channels-title" tabIndex={0}>
          <table className="pp-table">
            <thead>
              <tr>
                <th scope="col" className="dl-th">Channel</th>
                <th scope="col" className="dl-th pp-num">Deposit</th>
                <th scope="col" className="dl-th pp-num">Charged</th>
                <th scope="col" className="dl-th pp-num">Claimed</th>
                <th scope="col" className="dl-th pp-num">Unclaimed</th>
                <th scope="col" className="dl-th pp-num">Remaining</th>
                <th scope="col" className="dl-th">Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((channel) => (
                <tr key={channel.channel_id} className="dl-row">
                  <th scope="row">
                    <Hex value={channel.channel_id} />
                    <span className="pp-row-sub">
                      payer <Hex value={channel.payer} />
                    </span>
                  </th>
                  <td className="pp-num">{usd(channel.deposit_usd)}</td>
                  <td className="pp-num">{usd(channel.charged_usd)}</td>
                  <td className="pp-num">{usd(channel.claimed_usd)}</td>
                  <td className="pp-num pp-strong">{usd(channel.unclaimed_usd)}</td>
                  <td className="pp-num">{usd(channel.remaining_usd)}</td>
                  <td>
                    <ChannelState channel={channel} />
                  </td>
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
  const failed = run.error !== null;
  return (
    <Disclosure
      variant="row"
      headingLevel={4}
      title={dateTime(run.at)}
      summary={failed ? 'Did not complete' : `${usd(run.total_usd)} claimed for ${plural(callCount, 'call', 'calls')}`}
      badge={<Pill tone={failed ? 'danger' : 'neutral'}>{run.trigger === 'manual' ? 'Run by hand' : 'On schedule'}</Pill>}
    >
      <div className="pp-run-body">
        {run.error !== null && <Notice tone="danger">{run.error}</Notice>}
        {run.claims.length === 0 ? (
          <p className="pp-muted">Nothing was waiting to be claimed.</p>
        ) : (
          <ul className="pp-claims">
            {run.claims.map((claim) => (
              <li key={claim.channel_id}>
                <span>
                  <strong>{usd(claim.amount_usd)}</strong> from channel <Hex value={claim.channel_id} />
                </span>
                <span className="pp-claim-calls">
                  {claim.call_ids.map((callId) => (
                    <button key={callId} type="button" className="pp-quiet-btn pp-mono" onClick={() => onOpenCall(callId)}>
                      {shortHex(callId, 10, 4)}
                      <span className="pp-sr"> (open this call)</span>
                    </button>
                  ))}
                </span>
              </li>
            ))}
          </ul>
        )}
        <dl className="pp-kv">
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
              <dd>{plural(run.skipped.length, 'channel', 'channels')} with a call still in progress</dd>
            </div>
          )}
        </dl>
      </div>
    </Disclosure>
  );
}

function runOutcome(run: BillingRun): { tone: NoticeTone; text: string } {
  if (run.error !== null) return { tone: 'warn', text: `The billing run reported a problem: ${run.error}` };
  if (run.claims.length === 0) return { tone: 'info', text: 'The billing run finished. Nothing was waiting to be claimed.' };
  return {
    tone: 'ok',
    text: `The billing run finished: ${usd(run.total_usd)} claimed from ${plural(run.claims.length, 'channel', 'channels')} in one payment.`,
  };
}

interface BillingProps {
  channels: Loaded<PaymentChannel[]>;
  runs: Loaded<BillingRun[]>;
  /** The total that finished calls have billed and no run has claimed yet. */
  unclaimedUsd: string | null;
  /** False for a read-only sign-in, or while the service is not answering. */
  canRun: boolean;
  onOpenCall: (callId: string) => void;
}

export function Billing({ channels, runs, unclaimedUsd, canRun, onOpenCall }: BillingProps) {
  const billing = useRunBilling();
  const [outcome, setOutcome] = useState<{ tone: NoticeTone; text: string } | null>(null);
  const pastRuns = [...(runs.data ?? [])].sort((a, b) => b.at.localeCompare(a.at));

  const runNow = (): void => {
    setOutcome(null);
    billing.mutate(undefined, {
      onSuccess: (run) => setOutcome(runOutcome(run)),
      onError: (failure) => setOutcome({ tone: 'danger', text: describeError(failure) }),
    });
  };

  return (
    <section className="dl-panel pp-panel" aria-labelledby="pp-billing-title">
      <header className="dl-panel-head">
        <h2 id="pp-billing-title" className="dl-panel-title">
          Billing
        </h2>
        {unclaimedUsd !== null && <span className="dl-count">{usd(unclaimedUsd)} waiting to be claimed</span>}
        <span className="pp-head-action">
          <Button size="sm" onClick={runNow} loading={billing.isPending} disabled={!canRun}>
            {billing.isPending ? 'Running…' : 'Run billing now'}
          </Button>
        </span>
        <p className="dl-panel-sub">
          Vouchers are signed promises. A billing run turns the bills of every finished open-ended call into one payment
          on the chain.
        </p>
      </header>
      <div className="dl-panel-body pp-panel-body">
        <div aria-live="polite">{outcome !== null && <Notice tone={outcome.tone}>{outcome.text}</Notice>}</div>

        <Channels channels={channels} />

        <h3 className="dl-section-title">Past billing runs</h3>
        <PanelState loading={runs.loading} error={runs.error} hasData={pastRuns.length > 0} loadingLabel="Loading billing runs…" />
        {!runs.loading && runs.error === null && pastRuns.length === 0 && (
          <Empty>No billing run yet. Finish an open-ended call, then run billing.</Empty>
        )}
        {pastRuns.length > 0 && (
          <div className="pp-runs">
            {pastRuns.map((run) => (
              <RunDetail key={run.id} run={run} onOpenCall={onOpenCall} />
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
