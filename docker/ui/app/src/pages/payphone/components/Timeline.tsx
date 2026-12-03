/**
 * The live timeline: every step in a plain sentence, grouped by call, newest
 * activity first. "Detail" opens the protocol messages of one step.
 */
import { useId, useMemo, useState } from 'react';
import { Button } from '../../../components/ui/Button';
import type { CallRecord, JsonObject, JsonValue, PayphoneEvent } from '../../../types/payphone';
import { atomicToUsd, clock, shortHex, transactionsIn, usd } from '../format';
import type { Loaded } from '../hooks';
import { ACTOR_LABEL, MODE_LABEL, SCHEME_LABEL, callStateLabel } from '../labels';
import { Empty, JsonBlock, PanelState, Pill, TxLink } from './bits';

const GROUPS_PER_PAGE = 8;
const NO_EVENTS: PayphoneEvent[] = [];

interface EventGroup {
  key: string;
  callId: string | null;
  events: PayphoneEvent[];
}

/**
 * Events of one call stay together. Events that belong to no call (top-ups,
 * billing runs, the first request of a call before it has an id) are kept in
 * the run they arrived in.
 */
function groupEvents(events: PayphoneEvent[]): EventGroup[] {
  const groups: EventGroup[] = [];
  const byCall = new Map<string, EventGroup>();
  let general: EventGroup | null = null;

  for (const event of events) {
    if (event.call_id === null) {
      if (general === null) {
        general = { key: `general-${event.id}`, callId: null, events: [] };
        groups.push(general);
      }
      general.events.push(event);
      continue;
    }
    let group = byCall.get(event.call_id);
    if (group === undefined) {
      group = { key: event.call_id, callId: event.call_id, events: [] };
      byCall.set(event.call_id, group);
      groups.push(group);
      general = null;
    }
    group.events.push(event);
  }
  return groups.sort((a, b) => (b.events.at(-1)?.id ?? 0) - (a.events.at(-1)?.id ?? 0));
}

function isObject(value: JsonValue | undefined): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The decoded 402 requirement, wherever the event carries it. */
function findRequirement(data: JsonObject): JsonObject | null {
  const candidates: JsonValue[] = [data, ...Object.values(data)];
  return candidates.filter(isObject).find((candidate) => typeof candidate.scheme === 'string') ?? null;
}

function requirementAmount(amount: JsonValue | undefined): string | null {
  if (typeof amount !== 'string' || !/^\d+$/.test(amount)) return null;
  return `${usd(atomicToUsd(BigInt(amount)))} (${amount} units of the token)`;
}

function Requirement({ requirement }: { requirement: JsonObject }) {
  const scheme = typeof requirement.scheme === 'string' ? requirement.scheme : null;
  const rows: Array<[string, string | null]> = [
    ['Scheme', scheme === null ? null : (SCHEME_LABEL[scheme] ?? scheme)],
    ['Network', typeof requirement.network === 'string' ? requirement.network : null],
    ['Amount', requirementAmount(requirement.amount)],
    ['Token', typeof requirement.asset === 'string' ? requirement.asset : null],
    ['Pay to', typeof requirement.payTo === 'string' ? requirement.payTo : null],
    ['Valid for', typeof requirement.maxTimeoutSeconds === 'number' ? `${requirement.maxTimeoutSeconds} seconds` : null],
  ];
  return (
    <dl className="pp-kv">
      {rows.map(([label, value]) =>
        value === null ? null : (
          <div key={label}>
            <dt>{label}</dt>
            <dd className="pp-mono">{value}</dd>
          </div>
        ),
      )}
    </dl>
  );
}

function EventLine({ event }: { event: PayphoneEvent }) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const transactions = useMemo(() => transactionsIn(event.data), [event.data]);
  const requirement = useMemo(() => findRequirement(event.data), [event.data]);

  return (
    <li className="pp-event">
      <div className="pp-event-row">
        <time className="pp-event-time" dateTime={event.at}>
          {clock(event.at)}
        </time>
        <div className="pp-event-main">
          <span className={`pp-actor pp-actor--${event.actor}`}>{ACTOR_LABEL[event.actor] ?? event.actor}</span>
          <p className="pp-event-summary">
            {event.summary}
            {transactions.map((hash) => (
              <span key={hash} className="pp-event-tx">
                <TxLink hash={hash} />
              </span>
            ))}
          </p>
        </div>
        <button
          type="button"
          className="pp-quiet-btn"
          aria-expanded={open}
          aria-controls={detailId}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? 'Hide detail' : 'Detail'}
          <span className="pp-sr"> for: {event.summary}</span>
        </button>
      </div>
      {open && (
        <div id={detailId} className="pp-event-detail">
          <p className="pp-event-kind">
            Protocol event <code className="pp-code">{event.kind}</code>
            {event.payer !== null && (
              <>
                {' · payer '}
                <span className="pp-mono" title={event.payer}>
                  {shortHex(event.payer)}
                </span>
              </>
            )}
          </p>
          {requirement !== null && (
            <>
              <h4 className="pp-detail-title">What the service asked for (the 402 payment requirement)</h4>
              <Requirement requirement={requirement} />
            </>
          )}
          {Object.keys(event.data).length > 0 ? (
            <>
              <h4 className="pp-detail-title">On the wire</h4>
              <JsonBlock value={event.data} label={`Wire detail of ${event.kind}`} />
            </>
          ) : (
            <p className="pp-muted">This event carries no further detail.</p>
          )}
        </div>
      )}
    </li>
  );
}

interface TimelineProps {
  feed: Loaded<PayphoneEvent[]>;
  calls: Map<string, CallRecord>;
  onOpenCall: (callId: string) => void;
}

export function Timeline({ feed, calls, onOpenCall }: TimelineProps) {
  const [pages, setPages] = useState(1);
  const events = feed.data ?? NO_EVENTS;
  const groups = useMemo(() => groupEvents(events), [events]);
  const visible = groups.slice(0, pages * GROUPS_PER_PAGE);

  return (
    <section className="dl-panel pp-panel" aria-labelledby="pp-timeline-title">
      <header className="dl-panel-head">
        <h2 id="pp-timeline-title" className="dl-panel-title">
          What is happening
        </h2>
        <span className="pp-live" aria-hidden="true">
          <span className="pp-live-dot" />
          Live
        </span>
        <p className="dl-panel-sub">Every step, newest activity first. Open “Detail” to see the protocol messages.</p>
      </header>
      <div className="dl-panel-body pp-panel-body">
        <PanelState loading={feed.loading} error={feed.error} hasData={events.length > 0} loadingLabel="Loading the timeline…" />
        {!feed.loading && feed.error === null && events.length === 0 && (
          <Empty>Nothing has happened yet. Run one of the three scenarios above and the steps will appear here.</Empty>
        )}
        {visible.length > 0 && (
          <div className="pp-groups">
            {visible.map((group) => {
              const call = group.callId === null ? undefined : calls.get(group.callId);
              const state = call === undefined ? null : callStateLabel(call);
              return (
                <section key={group.key} className="pp-group" aria-label={group.callId ?? 'Requests and payments'}>
                  <header className="pp-group-head">
                    {group.callId === null ? (
                      <h3 className="pp-group-title">Requests and payments</h3>
                    ) : (
                      <>
                        <h3 className="pp-group-title">
                          {call === undefined ? (
                            <>
                              Call <span className="pp-mono">{shortHex(group.callId, 10, 4)}</span>
                            </>
                          ) : (
                            <>
                              {MODE_LABEL[call.mode]} to <span className="pp-mono">{call.to}</span>
                            </>
                          )}
                        </h3>
                        {state !== null && <Pill tone={state.tone}>{state.label}</Pill>}
                        {call !== undefined && (
                          <button type="button" className="pp-quiet-btn" onClick={() => onOpenCall(call.id)}>
                            Open the call<span className="pp-sr"> to {call.to}</span>
                          </button>
                        )}
                      </>
                    )}
                  </header>
                  <ol className="pp-events">
                    {group.events.map((event) => (
                      <EventLine key={event.id} event={event} />
                    ))}
                  </ol>
                </section>
              );
            })}
          </div>
        )}
        {groups.length > visible.length && (
          <Button variant="ghost" size="sm" className="pp-block-btn" onClick={() => setPages((value) => value + 1)}>
            Show earlier activity
          </Button>
        )}
      </div>
    </section>
  );
}
