import { useId, useMemo, useState } from 'react';
import type { Actor, CallRecord, DemoEvent, JsonObject, JsonValue } from '../api/types';
import type { EventFeed } from '../hooks/useEvents';
import { atomicToUsd, clock, shortHex, transactionsIn, usd } from '../lib/format';
import { MODE_LABEL, callStateBadge } from './callLabels';
import { Badge, Empty, JsonBlock, PanelState, TxLink } from './ui';

const GROUPS_PER_PAGE = 8;

const ACTOR_LABEL: Record<Actor, string> = {
  agent: 'Agent',
  service: 'Service',
  facilitator: 'Payment facilitator',
  chain: 'Blockchain',
  switch: 'Phone switch',
};

const SCHEME_LABEL: Record<string, string> = {
  exact: 'exact (a fixed price)',
  upto: 'upto (a ceiling; the real cost is settled later)',
  'batch-settlement': 'batch-settlement (a payment channel with vouchers)',
};

interface EventGroup {
  key: string;
  callId: string | null;
  events: DemoEvent[];
}

/**
 * Events of one call stay together. Events that belong to no call (top-ups,
 * billing runs, the first request of a call before it has an id) are kept in
 * the run they arrived in.
 */
function groupEvents(events: DemoEvent[]): EventGroup[] {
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
    [
      'Valid for',
      typeof requirement.maxTimeoutSeconds === 'number' ? `${requirement.maxTimeoutSeconds} seconds` : null,
    ],
  ];
  return (
    <dl className="kv">
      {rows.map(([label, value]) =>
        value === null ? null : (
          <div key={label}>
            <dt>{label}</dt>
            <dd className="mono">{value}</dd>
          </div>
        ),
      )}
    </dl>
  );
}

function EventLine({ event }: { event: DemoEvent }) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const transactions = useMemo(() => transactionsIn(event.data), [event.data]);
  const requirement = useMemo(() => findRequirement(event.data), [event.data]);

  return (
    <li className="event">
      <div className="event-row">
        <time className="event-time" dateTime={event.at}>
          {clock(event.at)}
        </time>
        <div className="event-main">
          <span className={`actor actor-${event.actor}`}>{ACTOR_LABEL[event.actor] ?? event.actor}</span>
          <p className="event-summary">
            {event.summary}
            {transactions.map((hash) => (
              <span key={hash} className="event-tx">
                <TxLink hash={hash} />
              </span>
            ))}
          </p>
        </div>
        <button
          type="button"
          className="btn btn-quiet"
          aria-expanded={open}
          aria-controls={detailId}
          onClick={() => setOpen((value) => !value)}
        >
          {open ? 'Hide detail' : 'Detail'}
          <span className="sr-only"> for: {event.summary}</span>
        </button>
      </div>
      {open && (
        <div id={detailId} className="event-detail">
          <p className="event-kind">
            Protocol event <code>{event.kind}</code>
            {event.payer !== null && (
              <>
                {' · payer '}
                <span className="mono" title={event.payer}>
                  {shortHex(event.payer)}
                </span>
              </>
            )}
          </p>
          {requirement !== null && (
            <>
              <h5>What the service asked for (the 402 payment requirement)</h5>
              <Requirement requirement={requirement} />
            </>
          )}
          {Object.keys(event.data).length > 0 ? (
            <>
              <h5>On the wire</h5>
              <JsonBlock value={event.data} label={`Wire detail of ${event.kind}`} />
            </>
          ) : (
            <p className="muted">This event carries no further detail.</p>
          )}
        </div>
      )}
    </li>
  );
}

interface TimelineProps {
  feed: EventFeed;
  calls: Map<string, CallRecord>;
  onOpenCall: (callId: string) => void;
}

export function Timeline({ feed, calls, onOpenCall }: TimelineProps) {
  const [pages, setPages] = useState(1);
  const groups = useMemo(() => groupEvents(feed.events), [feed.events]);
  const visible = groups.slice(0, pages * GROUPS_PER_PAGE);

  return (
    <section className="card panel" aria-labelledby="timeline-title">
      <header className="panel-head">
        <div>
          <h2 id="timeline-title">What is happening</h2>
          <p className="panel-lede">Every step, newest activity first. Open “Detail” to see the protocol messages.</p>
        </div>
        <span className="live" aria-hidden="true">
          <span className="live-dot" />
          Live
        </span>
      </header>
      <PanelState
        loading={feed.loading}
        error={feed.error}
        hasData={feed.events.length > 0}
        loadingLabel="Loading the timeline…"
      />
      {!feed.loading && feed.error === null && feed.events.length === 0 && (
        <Empty>Nothing has happened yet. Run one of the three scenarios above and the steps will appear here.</Empty>
      )}
      <div className="groups">
        {visible.map((group) => {
          const call = group.callId === null ? undefined : calls.get(group.callId);
          const state = call === undefined ? null : callStateBadge(call);
          return (
            <section key={group.key} className="group" aria-label={group.callId ?? 'Requests and payments'}>
              <header className="group-head">
                {group.callId === null ? (
                  <h3>Requests and payments</h3>
                ) : (
                  <>
                    <h3>
                      {call === undefined ? (
                        <>
                          Call <span className="mono">{shortHex(group.callId, 10, 4)}</span>
                        </>
                      ) : (
                        <>
                          {MODE_LABEL[call.mode]} to <span className="mono">{call.to}</span>
                        </>
                      )}
                    </h3>
                    {state !== null && <Badge tone={state.tone}>{state.label}</Badge>}
                    {call !== undefined && (
                      <button type="button" className="btn btn-quiet" onClick={() => onOpenCall(call.id)}>
                        Open the call<span className="sr-only"> to {call.to}</span>
                      </button>
                    )}
                  </>
                )}
              </header>
              <ol className="events">
                {group.events.map((event) => (
                  <EventLine key={event.id} event={event} />
                ))}
              </ol>
            </section>
          );
        })}
      </div>
      {groups.length > visible.length && (
        <button type="button" className="btn btn-secondary btn-block" onClick={() => setPages((value) => value + 1)}>
          Show earlier activity
        </button>
      )}
    </section>
  );
}
