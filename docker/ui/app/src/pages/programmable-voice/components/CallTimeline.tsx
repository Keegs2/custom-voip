/**
 * The call timeline: every step of one call in plain words, oldest first —
 * status changes, each request to your server with its answer, each
 * instruction, recordings, refusals and callbacks. "Detail" opens the
 * protocol fields of a step; a callback opens its delivery.
 */
import { useId, useState } from 'react';
import type { PvCall } from '../../../types/pv';
import { clock, offset, secondsBetween } from '../format';
import { isTerminal } from '../labels';
import { LANE_LABEL, countProblems, waitingFor, type TimelineEntry } from '../timeline';
import { Empty, Notice, Pill, Working } from './bits';

interface StepProps {
  entry: TimelineEntry;
  /** When the call began, to show how long after it each step came. */
  startedAt: string | null;
  onOpenDelivery: (deliveryId: string) => void;
}

function Step({ entry, startedAt, onOpenDelivery }: StepProps) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const hasDetail = entry.facts.length > 0 || (entry.raw !== null && Object.keys(entry.raw.detail).length > 0);

  return (
    <li className={`pv-step pv-step--${entry.tone}`}>
      <div className="pv-step-when">
        <time dateTime={entry.at}>{clock(entry.at)}</time>
        <span>{offset(secondsBetween(startedAt, entry.at))}</span>
      </div>
      <span className="pv-step-dot" aria-hidden="true" />
      <div className="pv-step-main">
        <div className="pv-step-head">
          <span className={`pv-lane pv-lane--${entry.lane}`}>{LANE_LABEL[entry.lane]}</span>
          <p className="pv-step-title">{entry.title}</p>
          {entry.chips.map((chip) => (
            <Pill key={chip.text} tone={chip.tone}>
              {chip.text}
            </Pill>
          ))}
        </div>
        {entry.subject !== null && <p className="pv-step-subject pv-mono">{entry.subject}</p>}
        {entry.note !== null && <p className={`pv-step-note${entry.tone === 'danger' ? ' pv-step-note--danger' : ''}`}>{entry.note}</p>}
        {open && (
          <div id={detailId} className="pv-step-detail">
            {entry.facts.length > 0 && (
              <dl className="pv-kv pv-kv--tight">
                {entry.facts.map((fact) => (
                  <div key={fact.label}>
                    <dt>{fact.label}</dt>
                    <dd className="pv-mono pv-break">{fact.value}</dd>
                  </div>
                ))}
              </dl>
            )}
            {entry.raw !== null && (
              <>
                <h4 className="pv-detail-title">
                  As recorded: event <code className="pv-code">{entry.raw.type}</code>
                </h4>
                <pre className="pv-code-block" tabIndex={0} aria-label={`Recorded detail of ${entry.raw.type}`}>
                  {JSON.stringify(entry.raw.detail, null, 2)}
                </pre>
              </>
            )}
          </div>
        )}
      </div>
      <div className="pv-step-action">
        {entry.delivery !== null ? (
          <button type="button" className="pv-quiet-btn" onClick={() => entry.delivery !== null && onOpenDelivery(entry.delivery.id)}>
            Open<span className="pv-sr"> the delivery: {entry.title}</span>
          </button>
        ) : (
          hasDetail && (
            <button
              type="button"
              className="pv-quiet-btn"
              aria-expanded={open}
              aria-controls={detailId}
              onClick={() => setOpen((value) => !value)}
            >
              {open ? 'Hide detail' : 'Detail'}
              <span className="pv-sr"> for: {entry.title}</span>
            </button>
          )
        )}
      </div>
    </li>
  );
}

interface CallTimelineProps {
  call: PvCall;
  entries: TimelineEntry[];
  /** True until the events have been read once. */
  loading: boolean;
  /** Why the timeline is not updating, in a sentence; null when it is. */
  stale: string | null;
  onOpenDelivery: (deliveryId: string) => void;
}

export function CallTimeline({ call, entries, loading, stale, onOpenDelivery }: CallTimelineProps) {
  const live = !isTerminal(call.status);
  const waiting = waitingFor(call, entries);
  const problems = countProblems(entries);
  const startedAt = call.queuedAt ?? call.startedAt ?? call.createdAt ?? entries[0]?.at ?? null;

  return (
    <section className="dl-panel pv-panel" aria-labelledby="pv-timeline-title">
      <header className="dl-panel-head pv-panel-head">
        <h2 id="pv-timeline-title" className="dl-panel-title">
          What happened
        </h2>
        {live && (
          <span className="pv-live">
            <span className="pv-live-dot" aria-hidden="true" />
            Live
          </span>
        )}
        <p className="dl-panel-sub">
          {entries.length === 0
            ? 'Every step of the call appears here, oldest first.'
            : `${entries.length} ${entries.length === 1 ? 'step' : 'steps'}, oldest first${
                problems === 0 ? '' : ` · ${problems} went wrong`
              }. “Detail” shows the exact values of a step.`}
        </p>
      </header>
      <div className="dl-panel-body pv-panel-body">
        {stale !== null && <Notice tone="warn">Not updating: {stale}</Notice>}
        {loading && entries.length === 0 && <Working label="Loading the timeline…" />}
        {!loading && entries.length === 0 && !live && (
          <Empty>No steps were recorded for this call.</Empty>
        )}
        {entries.length > 0 && (
          <ol className="pv-steps" aria-label="Steps of the call">
            {entries.map((entry) => (
              <Step key={entry.key} entry={entry} startedAt={startedAt} onOpenDelivery={onOpenDelivery} />
            ))}
          </ol>
        )}
        {waiting !== null && !loading && <Working label={waiting} />}
      </div>
    </section>
  );
}
