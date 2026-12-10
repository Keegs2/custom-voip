/**
 * The call page (`/programmable-voice/calls/:callSid`) — everything about
 * one call on one screen: who, how it went, what it cost, every step of it,
 * the audio quality, recordings, connected legs, and control while it is
 * live. It follows the call by itself until it has ended and settled.
 */
import { useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ChevronLeft, PhoneOff } from 'lucide-react';
import type { PvCall } from '../../../types/pv';
import { describePvError, isNotFound } from '../errors';
import { dateTime, duration, phone, secondsBetween, span } from '../format';
import { useCall, useCallDeliveries, useCallEvents, useCallRecordings, useChildCalls, useNow } from '../hooks';
import {
  callStatusWords,
  directionLabel,
  directionMeaning,
  endedByWords,
  failureReasonWords,
  flowVersionWords,
  hangupCauseWords,
  isTerminal,
  priceWords,
} from '../labels';
import { usePvLink, usePvScope } from '../scope';
import { flowPath } from '../flows/paths';
import { buildTimeline } from '../timeline';
import { CallActions } from './CallActions';
import { CallLegs, CallProtocol, CallQuality, CallRecordings } from './CallSide';
import { CallTimeline } from './CallTimeline';
import { DeliveryDetailModal } from './DeliveryDetailModal';
import { CallStatusPill, Notice, Problem, Working } from './bits';

function headline(call: PvCall): string {
  if (call.direction === 'inbound') return `Call from ${phone(call.from)}`;
  return `Call to ${phone(call.to)}`;
}

/** How the call ended, in a sentence; null while it is live. */
function endingWords(call: PvCall, endedBy: string | null): string | null {
  if (!isTerminal(call.status)) return null;
  if (call.status === 'failed') {
    const cause = hangupCauseWords(call.hangupCause);
    return cause === null ? callStatusWords(call.status).meaning : `The call could not be completed: ${cause.toLowerCase()}.`;
  }
  if (call.status !== 'completed') return callStatusWords(call.status).meaning;
  return `${endedByWords(endedBy) ?? hangupCauseWords(call.hangupCause) ?? 'The call ended'}.`;
}

function Fact({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="dl-tile pv-fact">
      <span className="dl-tile-label">{label}</span>
      <span className="dl-tile-value">{value}</span>
      {hint !== undefined && hint !== '' && <span className="dl-tile-hint">{hint}</span>}
    </div>
  );
}

function CallHeader({ call, endedBy }: { call: PvCall; endedBy: string | null }) {
  const link = usePvLink();
  const live = !isTerminal(call.status);
  const talking = call.status === 'in-progress' && call.answeredAt !== null;
  const now = useNow(talking);
  const status = callStatusWords(call.status);
  const price = priceWords(call);
  const ending = endingWords(call, endedBy);

  // A call that was never answered has no duration (the API reports 0).
  const answeredSeconds = call.answeredAt === null ? null : call.durationSeconds;
  const seconds = talking ? secondsBetween(call.answeredAt, new Date(now).toISOString()) : answeredSeconds;
  let priceHint = 'Worked out when the call ends.';
  if (price.known) priceHint = 'What this call cost you.';
  else if (!live) {
    priceHint =
      call.answeredAt === null
        ? 'A call that is not answered has no per-minute charge.'
        : 'Pricing follows within a minute or two of the hang-up.';
  }

  return (
    <section className="dl-panel pv-panel pv-call-head" aria-label="The call">
      <div className="pv-call-title">
        <div>
          <h2 className="pv-call-name">{headline(call)}</h2>
          <p className="pv-call-route">
            <span title={directionMeaning(call.direction)}>{directionLabel(call.direction)}</span>
            <span aria-hidden="true">·</span>
            <span>
              {phone(call.from)} <span aria-hidden="true">→</span>
              <span className="pv-sr"> to </span> {phone(call.to)}
            </span>
            <span aria-hidden="true">·</span>
            <span>{dateTime(call.startedAt ?? call.queuedAt ?? call.createdAt)}</span>
          </p>
          {call.flow !== null && (
            <p className="pv-call-route">
              <span>
                Ran the flow{' '}
                <Link to={link(flowPath(call.flow.id))} className="pv-link">
                  {call.flow.name}
                </Link>
                , {flowVersionWords(call.flow.version)}
              </span>
            </p>
          )}
          {ending !== null && (
            <p className="pv-call-ending">
              {ending}
              {call.hangupCause !== null && (
                <span className="pv-mono pv-dim">
                  {' '}
                  {call.hangupCause}
                  {call.sipCode === null ? '' : ` · SIP ${call.sipCode}`}
                </span>
              )}
            </p>
          )}
        </div>
        <CallStatusPill status={call.status} />
      </div>

      <div className="pv-facts">
        <Fact label="Status" value={status.label} hint={status.meaning} />
        <Fact
          label={talking ? 'Talking for' : 'Duration'}
          value={seconds === null ? (live ? 'Not answered yet' : 'None') : duration(seconds)}
          hint={seconds === null && !live ? 'The call was never answered.' : 'From answer to hang-up.'}
        />
        <Fact label="Price" value={price.text} hint={priceHint} />
        <Fact
          label="Billed time"
          value={call.billedSeconds === null ? (live ? 'When it ends' : 'None') : span(call.billedSeconds)}
          hint="The time the price is charged on."
        />
      </div>

      {call.failureReason !== null && (
        <Notice tone={call.status === 'failed' ? 'danger' : 'warn'}>
          {call.status === 'failed' && <strong>This call failed. </strong>}
          {failureReasonWords(call.failureReason)}
        </Notice>
      )}
    </section>
  );
}

function BackLink() {
  const link = usePvLink();
  return (
    <Link to={link('/calls')} className="pv-back">
      <ChevronLeft size={15} strokeWidth={2.2} aria-hidden="true" />
      All calls
    </Link>
  );
}

export function CallPage() {
  // ALL hooks unconditionally at the top (React #310).
  const { callSid = '' } = useParams();
  const { mayWrite } = usePvScope();
  const call = useCall(callSid);
  const events = useCallEvents(callSid, call.data);
  const deliveries = useCallDeliveries(callSid, call.data);
  const recordings = useCallRecordings(callSid, call.data);
  const legs = useChildCalls(callSid, call.data);
  const [openDelivery, setOpenDelivery] = useState<string | null>(null);

  const entries = useMemo(
    () => buildTimeline(events.data ?? [], deliveries.data ?? null),
    [events.data, deliveries.data],
  );
  const endedBy = useMemo(() => {
    const completed = (events.data ?? []).findLast((event) => event.type === 'call.completed');
    const value = completed?.detail.ended_by;
    return typeof value === 'string' ? value : null;
  }, [events.data]);

  if (call.data === undefined) {
    return (
      <div className="dl-stack">
        <BackLink />
        {isNotFound(call.error) ? (
          <div className="pv-state">
            <div className="pv-state-icon" aria-hidden="true">
              <PhoneOff size={22} />
            </div>
            <h2 className="pv-state-title">This call was not found</h2>
            <p className="pv-state-body">
              There is no call <span className="pv-mono pv-break">{callSid}</span> on this account. Check the link, or
              find the call in the list.
            </p>
          </div>
        ) : call.error !== null ? (
          <Problem error={call.error} lead="The call could not be loaded." />
        ) : (
          <Working label="Loading the call…" />
        )}
      </div>
    );
  }

  const current = call.data;
  const live = !isTerminal(current.status);
  const stale = call.error ?? events.error;

  return (
    <div className="dl-stack">
      <BackLink />
      <CallHeader call={current} endedBy={endedBy} />

      <div className="pv-columns pv-columns--call">
        <CallTimeline
          call={current}
          entries={entries}
          loading={events.isPending}
          stale={stale === null ? null : describePvError(stale).message}
          onOpenDelivery={setOpenDelivery}
        />
        <div className="dl-stack">
          {live && mayWrite && <CallActions call={current} />}
          {live && !mayWrite && <Notice>Your sign-in is read-only, so it cannot control this call.</Notice>}
          {!live && <CallQuality call={current} />}
          <CallRecordings
            recordings={recordings.data}
            problem={recordings.error === null ? null : describePvError(recordings.error).message}
          />
          <CallLegs call={current} legs={legs.data} />
          <CallProtocol call={current} />
        </div>
      </div>

      {openDelivery !== null && <DeliveryDetailModal deliveryId={openDelivery} onClose={() => setOpenDelivery(null)} />}
    </div>
  );
}
