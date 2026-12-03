/**
 * The rating drawer: one call in plain sentences, then the money, the
 * arithmetic of the rating, the settlement and the call record.
 */
import { useLayoutEffect, useRef } from 'react';
import type { MouseEvent, ReactNode, SyntheticEvent } from 'react';
import { Button } from '../../../components/ui/Button';
import type { CallRecord } from '../../../types/payphone';
import { atomicToUsd, dateTime, hangupCause, plural, usd, usdToAtomic } from '../format';
import { MODE_LABEL, callStateLabel, settlementLabel } from '../labels';
import { Notice, Pill, TxLink } from './bits';

/** The whole call in two or three plain sentences. */
function story(call: CallRecord): string {
  const promise =
    call.mode === 'capped'
      ? `The agent agreed to pay up to ${usd(call.authorized_usd)} for this call.`
      : `The agent paid for ${usd(call.authorized_usd)} of talk time with signed vouchers.`;

  if (call.state === 'ringing') return `${promise} The phone is ringing.`;
  if (call.state === 'active') return `${promise} The call is in progress; it is rated when it ends.`;
  if (call.answered_at === null) return `${promise} The call was not answered, so nothing was charged.`;

  const rated = `It lasted ${plural(call.billsec, 'second', 'seconds')} and was rated at ${usd(call.rated_usd)}.`;
  if (call.mode === 'capped') {
    if (call.settlement.status === 'settled') return `${promise} ${rated} Only that amount was settled.`;
    if (call.settlement.status === 'failed') return `${promise} ${rated} The settlement did not go through.`;
    return `${promise} ${rated}`;
  }
  const credit = `${usd(call.credited_usd)} of unused talk time was credited back.`;
  if (call.settlement.status === 'settled') return `${promise} ${rated} ${credit} The bill was claimed in a billing run.`;
  if (call.settlement.status === 'pending') return `${promise} ${rated} ${credit} The bill waits for the next billing run.`;
  return `${promise} ${rated} ${credit}`;
}

function Row({ label, children, note }: { label: string; children: ReactNode; note?: string }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>
        {children}
        {note !== undefined && <span className="pp-kv-note">{note}</span>}
      </dd>
    </div>
  );
}

function RatingArithmetic({ call }: { call: CallRecord }) {
  const { rating } = call;
  const rate = usdToAtomic(rating.rate_per_minute_usd);
  // The service guarantees this divides exactly (demo contract C2).
  const perIncrement = rate === null ? null : (rate * BigInt(rating.increment_seconds)) / 60n;
  const perIncrementUsd = perIncrement === null ? null : atomicToUsd(perIncrement);
  const tariff = `${rating.label}: ${usd(rating.rate_per_minute_usd)} per minute, charged in steps of ${rating.increment_seconds} seconds, plus a ${usd(rating.connect_fee_usd)} connection fee.`;

  if (call.state !== 'ended') {
    return <p className="pp-muted">{tariff} The call has not ended, so it has not been rated yet.</p>;
  }
  if (call.answered_at === null) {
    return <p className="pp-muted">{tariff} The call was not answered, so it is rated at {usd('0.000000')}.</p>;
  }

  const talkCost =
    perIncrement === null || rating.increments === null ? null : atomicToUsd(perIncrement * BigInt(rating.increments));

  return (
    <>
      <p className="pp-muted">{tariff}</p>
      <dl className="pp-sums">
        <Row label="Talk time">{plural(call.billsec, 'second', 'seconds')}</Row>
        {rating.increments !== null && (
          <Row label={`Steps of ${rating.increment_seconds} seconds, rounded up`}>
            {plural(rating.increments, 'step', 'steps')}
          </Row>
        )}
        {perIncrementUsd !== null && (
          <Row label="Price of one step">
            {usd(rating.rate_per_minute_usd)} × {rating.increment_seconds} ÷ 60 = {usd(perIncrementUsd)}
          </Row>
        )}
        {talkCost !== null && perIncrementUsd !== null && (
          <Row label="Talk time cost">
            {rating.increments} × {usd(perIncrementUsd)} = {usd(talkCost)}
          </Row>
        )}
        <Row label="Connection fee">{usd(rating.connect_fee_usd)}</Row>
        <div className="pp-sums-total">
          <dt>Rated: the bill</dt>
          <dd>{usd(call.rated_usd)}</dd>
        </div>
      </dl>
    </>
  );
}

interface CallDrawerProps {
  call: CallRecord;
  onClose: () => void;
}

export function CallDrawer({ call, onClose }: CallDrawerProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);

  // A modal <dialog> keeps focus inside and, closed while still in the page
  // (hence a layout effect), gives focus back to whatever opened it.
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (dialog === null) return;
    if (!dialog.open) dialog.showModal();
    return () => dialog.close();
  }, []);

  const closeOnEscape = (event: SyntheticEvent<HTMLDialogElement>): void => {
    event.preventDefault();
    onClose();
  };

  // The dialog element itself is the scrim around the panel.
  const closeOnScrim = (event: MouseEvent<HTMLDialogElement>): void => {
    if (event.target === dialogRef.current) onClose();
  };

  const state = callStateLabel(call);
  const settlement = settlementLabel(call);
  const capped = call.mode === 'capped';

  return (
    <dialog ref={dialogRef} className="pp-drawer" aria-labelledby="pp-drawer-title" onCancel={closeOnEscape} onClick={closeOnScrim}>
      <div className="pp-drawer-panel">
        <header className="pp-drawer-head">
          <div>
            <p className="pp-eyebrow">{MODE_LABEL[call.mode]}</p>
            <h2 id="pp-drawer-title" className="pp-drawer-title">
              Call to <span className="pp-mono">{call.to}</span>
            </h2>
          </div>
          <Button variant="ghost" size="sm" onClick={onClose}>
            Close
          </Button>
        </header>

        <p className="pp-drawer-story">{story(call)}</p>
        <p className="pp-pill-row">
          <Pill tone={state.tone}>{state.label}</Pill>
          <Pill tone={settlement.tone}>Payment: {settlement.label}</Pill>
        </p>

        <h3 className="dl-section-title">The money</h3>
        <dl className="pp-kv pp-kv--money">
          <Row
            label="Authorized"
            note={
              capped
                ? 'The ceiling the agent signed: the most this call could cost.'
                : 'The blocks of talk time the agent has signed vouchers for.'
            }
          >
            {usd(call.authorized_usd)}
          </Row>
          <Row
            label="Charged"
            note={capped ? 'What was taken once the call was rated.' : 'The blocks committed to this call in the channel.'}
          >
            {usd(call.charged_usd)}
          </Row>
          <Row label="Rated" note="The bill: what the call record says the call cost.">
            {usd(call.rated_usd)}
          </Row>
          <Row
            label="Credited back"
            note={
              capped
                ? 'Not used for a capped call: only the real cost is ever taken.'
                : 'Paid for but not used; returned to the channel before anything is claimed.'
            }
          >
            {usd(call.credited_usd)}
          </Row>
        </dl>

        <h3 className="dl-section-title">How the call was rated</h3>
        <RatingArithmetic call={call} />

        <h3 className="dl-section-title">Settlement</h3>
        {call.settlement.error !== null && <Notice tone="danger">{call.settlement.error}</Notice>}
        <dl className="pp-kv">
          <Row label="Status">{settlement.label}</Row>
          {call.settlement.transaction !== null && (
            <Row label="Transaction">
              <TxLink hash={call.settlement.transaction} />
            </Row>
          )}
          {call.settlement.billing_run_id !== null && <Row label="Billing run">{call.settlement.billing_run_id}</Row>}
          {call.settlement.settled_at !== null && <Row label="Settled at">{dateTime(call.settlement.settled_at)}</Row>}
        </dl>

        <h3 className="dl-section-title">The call record</h3>
        <dl className="pp-kv">
          <Row label="Call id">
            <span className="pp-mono">{call.id}</span>
          </Row>
          <Row label="Paid by">
            <span className="pp-mono">{call.payer}</span>
          </Row>
          <Row label="Scheme">
            <code className="pp-code">{call.scheme}</code>
          </Row>
          {call.channel_id !== null && (
            <Row label="Channel">
              <span className="pp-mono">{call.channel_id}</span>
            </Row>
          )}
          <Row label="Placed by">{call.driver === 'simulated' ? 'Simulated call' : call.driver}</Row>
          <Row label="Started">{dateTime(call.created_at)}</Row>
          <Row label="Answered">{dateTime(call.answered_at)}</Row>
          <Row label="Ended">{dateTime(call.ended_at)}</Row>
          {call.state === 'ended' && <Row label="How it ended">{hangupCause(call.hangup_cause)}</Row>}
          {call.max_seconds !== null && <Row label="Paid for up to">{plural(call.max_seconds, 'second', 'seconds')}</Row>}
          {call.paid_through !== null && <Row label="Paid through">{dateTime(call.paid_through)}</Row>}
        </dl>
      </div>
    </dialog>
  );
}
