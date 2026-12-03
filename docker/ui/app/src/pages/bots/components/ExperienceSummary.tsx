/**
 * ExperienceSummary — "What callers will experience", written from the
 * bot's current answers. It is generic: each line comes from a field TYPE
 * (hours → when it answers, routes → where it can send callers, …), never
 * from knowing a particular mold. The mold's sample conversation is shown
 * with `{field_id}` placeholders filled from the answers when present.
 */
import type { ReactNode } from 'react';
import { Circle, Ear, CheckCircle2 } from 'lucide-react';
import type { AnswerValue, Mold, MoldField } from '../../../types/bots';
import type { DraftState } from '../types';
import {
  asBool,
  asCollectFields,
  asFaq,
  asHours,
  asRoster,
  asRoutes,
  asString,
  asStringArray,
  autoUrgentFor,
  hasValue,
  moldFields,
} from '../values';
import { describeDays, fmtClock, fmtNumber, plural } from '../format';

interface Line {
  done: boolean;
  text: ReactNode;
}

function hoursLine(field: MoldField, v: AnswerValue | undefined): Line {
  const h = asHours(v);
  if (h.weekly.length === 0) return { done: false, text: `${field.label}: not set yet` };
  // Group days that share identical ranges: "Mon–Fri 9:00 AM–5:00 PM".
  const byRange = new Map<string, number[]>();
  for (const r of h.weekly) {
    const key = `${fmtClock(r.open)}–${fmtClock(r.close)}`;
    byRange.set(key, [...(byRange.get(key) ?? []), r.day]);
  }
  const parts = [...byRange.entries()].map(([range, days]) => `${describeDays(days)} ${range}`);
  const zone = h.time_zone.split('/').pop()?.replace(/_/g, ' ');
  const hol = h.holidays.length ? `, closed on ${plural(h.holidays.length, 'holiday')}` : '';
  return { done: true, text: `${field.label}: ${parts.join('; ')} (${zone} time)${hol}.` };
}

function lineFor(field: MoldField, v: AnswerValue | undefined, autoDetail: string | null): Line | null {
  switch (field.type) {
    case 'hours':
      return hoursLine(field, v);
    case 'routes': {
      const routes = asRoutes(v).filter((r) => r.label);
      if (!routes.length) return { done: false, text: `${field.label}: none added yet` };
      const names = routes.slice(0, 4).map((r) => r.label).join(', ');
      return { done: true, text: `Can put callers through to ${names}${routes.length > 4 ? ` and ${routes.length - 4} more` : ''}.` };
    }
    case 'collect_fields': {
      const f = asCollectFields(v).filter((x) => x.label);
      if (!f.length) return { done: false, text: `${field.label}: nothing yet` };
      const asks = f.map((x) => x.label.toLowerCase()).join(', ');
      return {
        done: true,
        text: `Asks for ${asks}${autoDetail ? `, and records whether it's ${autoDetail.toLowerCase()}` : ''}.`,
      };
    }
    case 'faq_list': {
      const n = asFaq(v).filter((e) => e.question && e.answer).length;
      return n
        ? { done: true, text: `Answers ${plural(n, 'question')} you wrote, and says so when it doesn't know.` }
        : { done: false, text: `${field.label}: no questions yet` };
    }
    case 'on_call_roster': {
      const r = asRoster(v);
      if (!r.tiers.length) return { done: false, text: `${field.label}: nobody on call yet` };
      return {
        done: true,
        text: `For urgent calls, rings ${plural(r.tiers.length, 'step')} of on-call people in order${r.shifts.length ? `, with ${plural(r.shifts.length, 'shift')}` : ''}.`,
      };
    }
    case 'holidays': {
      const n = asStringArray(v).length;
      return n ? { done: true, text: `Closed on ${plural(n, 'date')}.` } : null;
    }
    case 'yes_no': {
      const b = asBool(v);
      return b === null ? null : { done: true, text: `${field.label}: ${b ? 'yes' : 'no'}.` };
    }
    case 'choice': {
      const s = asString(v);
      const label = field.options?.find((o) => o.value === s)?.label;
      return label ? { done: true, text: `${field.label}: ${label}.` } : null;
    }
    default:
      return null;
  }
}

/** A text field whose id says it is the greeting is quoted, not listed. */
function greetingOf(mold: Mold | undefined, draft: DraftState): { text: string; fieldLabel: string | null } {
  if (draft.developer) return { text: draft.developer.greeting ?? '', fieldLabel: 'Greeting' };
  const f = moldFields(mold).find((x) => (x.type === 'text' || x.type === 'long_text') && /greet/i.test(x.id));
  return { text: f ? asString(draft.answers[f.id]) : '', fieldLabel: f ? f.label : null };
}

function fillPlaceholders(text: string, draft: DraftState): string {
  return text.replace(/\{([a-z0-9_]+)\}/g, (all, key: string) => {
    const v = draft.answers[key];
    return typeof v === 'string' && v.trim() ? v.trim() : all;
  });
}

interface ExperienceSummaryProps {
  mold: Mold | undefined;
  draft: DraftState;
  voiceName: string;
  number: string | null;
  /** Show the mold's sample conversation (aside: yes; Go live: no). */
  showSample?: boolean;
}

export function ExperienceSummary({ mold, draft, voiceName, number, showSample = true }: ExperienceSummaryProps) {
  const greeting = greetingOf(mold, draft);
  const lines: Line[] = [];
  lines.push(
    number
      ? { done: true, text: `Callers reach it at ${fmtNumber(number)}.` }
      : {
          done: false,
          text: mold?.direction === 'outbound' ? 'Places calls you queue for it.' : 'No phone number yet: it won’t take calls until it has one.',
        },
  );
  if (voiceName) lines.push({ done: true, text: `Speaks in the ${voiceName} voice.` });

  if (draft.developer) {
    const d = draft.developer;
    if (d.routes.length) lines.push({ done: true, text: `Can transfer to ${d.routes.map((r) => r.label || r.id).join(', ')}.` });
    if (d.collect.length) lines.push({ done: true, text: `Collects ${plural(d.collect.length, 'set')} of details.` });
    lines.push({ done: true, text: d.confirm_before_routing ? 'Checks with the caller before transferring.' : 'Transfers without asking first.' });
    lines.push({ done: hasValue(d.instructions), text: hasValue(d.instructions) ? 'Follows your own instructions.' : 'Instructions: not written yet' });
  } else {
    for (const f of moldFields(mold)) {
      const l = lineFor(f, draft.answers[f.id], autoUrgentFor(mold, draft.answers, f.id)?.label ?? null);
      if (l) lines.push(l);
    }
  }
  lines.push({ done: true, text: 'Callers can press 0 at any time to reach your fallback destination, when you have one.' });

  return (
    <div className="bab-xp">
      <div className="bab-xp-title">
        <Ear size={16} aria-hidden="true" />
        What callers will experience
      </div>
      {greeting.text ? (
        <p className="bab-quote">“{greeting.text}”</p>
      ) : (
        <p className="bab-help">
          {greeting.fieldLabel
            ? `Callers hear the standard opening line for this kind of bot (see “${greeting.fieldLabel}”).`
            : 'The bot greets each caller as soon as it answers.'}
        </p>
      )}
      <ul className="bab-xp-list">
        {lines.map((l, i) => (
          <li key={i} className={`bab-xp-item${l.done ? '' : ' bab-xp-item--todo'}`}>
            {l.done ? <CheckCircle2 size={14} aria-hidden="true" /> : <Circle size={14} aria-hidden="true" />}
            <span>
              {!l.done && <span className="bab-sr">To do: </span>}
              {l.text}
            </span>
          </li>
        ))}
      </ul>
      {showSample && mold && mold.sample_dialogue.length > 0 && (
        <div>
          <span className="bab-sublabel">A call might go like this</span>
          <SampleDialogue lines={mold.sample_dialogue.map((l) => ({ ...l, text: fillPlaceholders(l.text, draft) }))} />
        </div>
      )}
    </div>
  );
}

export function SampleDialogue({ lines }: { lines: readonly { speaker: string; text: string }[] }) {
  return (
    <div className="bab-dialogue">
      {lines.map((l, i) => (
        <div key={i} className={`bab-bubble ${l.speaker === 'caller' ? 'bab-bubble--caller' : 'bab-bubble--bot'}`}>
          <span className="bab-bubble-who">{l.speaker === 'caller' ? 'Caller' : 'Your bot'}</span>
          {l.text}
        </div>
      ))}
    </div>
  );
}
