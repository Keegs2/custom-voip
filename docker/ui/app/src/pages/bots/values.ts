/**
 * Build-a-Bot — value coercion and defaults for mold answers.
 *
 * An answer arrives from the server as `AnswerValue` (any JSON). Each editor
 * reads it through one of these `as*` coercers, so a missing, partial or
 * mis-shaped value renders as a sensible empty editor instead of throwing.
 * Nothing here knows any mold: it works from the field TYPE only.
 */
import type {
  AnswerValue,
  BotAnswers,
  BotRoute,
  CollectField,
  CollectFieldType,
  CollectGroup,
  DeveloperConfig,
  FaqEntry,
  HoursValue,
  IsoDay,
  Mold,
  MoldField,
  OnCallRoster,
  OnCallShift,
  OnCallTier,
  WeeklyHours,
} from '../../types/bots';
import { AUTO_URGENT_DETAIL, URGENT_DETAIL } from '../../types/bots';
import { browserTimeZone } from './format';

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown, fb = ''): string => (typeof v === 'string' ? v : typeof v === 'number' ? String(v) : fb);
const isDay = (v: unknown): v is IsoDay => typeof v === 'number' && v >= 1 && v <= 7 && Number.isInteger(v);

export function asString(v: AnswerValue | undefined): string {
  return str(v);
}

export function asBool(v: AnswerValue | undefined): boolean | null {
  return typeof v === 'boolean' ? v : null;
}

export function asStringArray(v: AnswerValue | undefined): string[] {
  return Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [];
}

export function asArray(v: AnswerValue | undefined): AnswerValue[] {
  return Array.isArray(v) ? (v as AnswerValue[]) : [];
}

export function asHours(v: AnswerValue | undefined): HoursValue {
  const o: Obj = isObj(v) ? v : {};
  const weekly: WeeklyHours[] = Array.isArray(o.weekly)
    ? o.weekly.filter(isObj).filter((r) => isDay(r.day)).map((r) => ({
        day: r.day as IsoDay,
        open: str(r.open, '09:00'),
        close: str(r.close, '17:00'),
      }))
    : [];
  return {
    time_zone: str(o.time_zone) || browserTimeZone(),
    weekly,
    holidays: Array.isArray(o.holidays) ? o.holidays.filter((d): d is string => typeof d === 'string') : [],
  };
}

export function asRoute(v: unknown): BotRoute | null {
  if (!isObj(v)) return null;
  return {
    id: str(v.id),
    label: str(v.label),
    kind: v.kind === 'number' ? 'number' : 'extension',
    target: str(v.target),
    ring_seconds: typeof v.ring_seconds === 'number' ? v.ring_seconds : 25,
  };
}

export function asRoutes(v: AnswerValue | undefined): BotRoute[] {
  return Array.isArray(v) ? v.map(asRoute).filter((r): r is BotRoute => r !== null) : [];
}

export function asFaq(v: AnswerValue | undefined): FaqEntry[] {
  return Array.isArray(v)
    ? (v as unknown[]).filter(isObj).map((e) => ({ question: str(e.question), answer: str(e.answer) }))
    : [];
}

const COLLECT_TYPES: readonly CollectFieldType[] = ['text', 'phone', 'email', 'date', 'time', 'number', 'choice', 'yes_no'];

export function asCollectField(v: unknown): CollectField | null {
  if (!isObj(v)) return null;
  const type = COLLECT_TYPES.includes(v.type as CollectFieldType) ? (v.type as CollectFieldType) : 'text';
  return {
    id: str(v.id),
    label: str(v.label),
    type,
    required: v.required === true,
    choices: Array.isArray(v.choices) ? v.choices.filter((c): c is string => typeof c === 'string') : null,
  };
}

export function asCollectFields(v: unknown): CollectField[] {
  return Array.isArray(v) ? v.map(asCollectField).filter((f): f is CollectField => f !== null) : [];
}

export function asRoster(v: AnswerValue | undefined): OnCallRoster {
  const o: Obj = isObj(v) ? v : {};
  const tiers: OnCallTier[] = Array.isArray(o.tiers)
    ? o.tiers.filter(isObj).map((t) => ({
        label: str(t.label),
        route_ids: Array.isArray(t.route_ids) ? t.route_ids.filter((x): x is string => typeof x === 'string') : [],
        ring_seconds: typeof t.ring_seconds === 'number' ? t.ring_seconds : 25,
      }))
    : [];
  const shifts: OnCallShift[] = Array.isArray(o.shifts)
    ? o.shifts.filter(isObj).map((s) => ({
        days: Array.isArray(s.days) ? s.days.filter(isDay) : [],
        start: str(s.start, '17:00'),
        end: str(s.end, '08:00'),
        tier_route_ids: Array.isArray(s.tier_route_ids)
          ? s.tier_route_ids.map((ids) =>
              Array.isArray(ids) ? ids.filter((x): x is string => typeof x === 'string') : [],
            )
          : [],
      }))
    : [];
  return { time_zone: str(o.time_zone) || browserTimeZone(), tiers, shifts };
}

/* ─── defaults ─────────────────────────────────────────────────────────── */

const WEEKDAYS: IsoDay[] = [1, 2, 3, 4, 5];

/** Mon–Fri 9 to 5 in the browser's time zone — the friendliest first guess. */
export function defaultHours(): HoursValue {
  return {
    time_zone: browserTimeZone(),
    weekly: WEEKDAYS.map((day) => ({ day, open: '09:00', close: '17:00' })),
    holidays: [],
  };
}

/**
 * The value a field starts with when the bot has no answer for it: the mold's
 * own default, else a sensible one for the type. Only types whose empty value
 * would be unhelpful get a filled default (hours, time zones, rosters).
 */
export function initialValue(field: MoldField): AnswerValue | undefined {
  if (field.default !== null && field.default !== undefined) return field.default;
  switch (field.type) {
    case 'hours':
      return defaultHours() as unknown as AnswerValue;
    case 'time_zone':
      return browserTimeZone();
    case 'on_call_roster':
      return { time_zone: browserTimeZone(), tiers: [], shifts: [] } as unknown as AnswerValue;
    default:
      return undefined;
  }
}

/** The empty value of a new list item of this field type. */
export function emptyValue(field: MoldField): AnswerValue {
  switch (field.type) {
    case 'yes_no':
      return field.default ?? null;
    case 'hours':
      return defaultHours() as unknown as AnswerValue;
    case 'time_zone':
      return browserTimeZone();
    case 'holidays':
    case 'routes':
    case 'faq_list':
    case 'collect_fields':
    case 'list':
      return [];
    case 'on_call_roster':
      return { time_zone: browserTimeZone(), tiers: [], shifts: [] } as unknown as AnswerValue;
    default:
      return field.default ?? '';
  }
}

/**
 * The bot's answers with a starting value for every field that has none.
 * Returns `changed` so the builder can save the filled-in defaults.
 */
export function withDefaults(mold: Mold | undefined, answers: BotAnswers): { answers: BotAnswers; changed: boolean } {
  if (!mold) return { answers, changed: false };
  const next: BotAnswers = { ...answers };
  let changed = false;
  for (const step of mold.steps) {
    for (const field of step.fields) {
      if (next[field.id] === undefined) {
        const v = initialValue(field);
        if (v !== undefined) {
          next[field.id] = v;
          changed = true;
        }
      }
    }
  }
  return { answers: next, changed };
}

/** All fields of a mold, flattened in step order. */
export function moldFields(mold: Mold | undefined): MoldField[] {
  return mold ? mold.steps.flatMap((s) => s.fields) : [];
}

/** Every route the bot defines in a `routes` field (for the on-call roster). */
export function routesInAnswers(mold: Mold | undefined, answers: BotAnswers): BotRoute[] {
  return moldFields(mold)
    .filter((f) => f.type === 'routes')
    .flatMap((f) => asRoutes(answers[f.id]));
}

/**
 * A route id changed (its label was edited): rewrite every on-call roster that
 * pointed at the old id, so the roster keeps meaning the same person.
 */
export function renameRouteInAnswers(
  mold: Mold | undefined,
  answers: BotAnswers,
  oldId: string,
  newId: string,
): BotAnswers {
  const next: BotAnswers = { ...answers };
  for (const f of moldFields(mold)) {
    if (f.type !== 'on_call_roster' || next[f.id] === undefined) continue;
    const r = asRoster(next[f.id]);
    const swap = (ids: string[]) => ids.map((x) => (x === oldId ? newId : x));
    next[f.id] = {
      ...r,
      tiers: r.tiers.map((t) => ({ ...t, route_ids: swap(t.route_ids) })),
      shifts: r.shifts.map((s) => ({ ...s, tier_route_ids: s.tier_route_ids.map(swap) })),
    } as unknown as AnswerValue;
  }
  return next;
}

/* ─── developer mode ───────────────────────────────────────────────────── */

export function defaultDeveloper(): DeveloperConfig {
  return {
    instructions: '',
    greeting: '',
    routes: [],
    collect: [],
    confirm_before_routing: true,
    allow_interrupt: true,
    hand_off_phrases: [],
    temperature: null,
    completion_webhook_url: null,
  };
}

export function asDeveloper(v: unknown): DeveloperConfig {
  const d = defaultDeveloper();
  if (!isObj(v)) return d;
  const groups: CollectGroup[] = Array.isArray(v.collect)
    ? v.collect.filter(isObj).map((g) => ({ id: str(g.id), label: str(g.label), fields: asCollectFields(g.fields) }))
    : [];
  return {
    instructions: str(v.instructions),
    greeting: str(v.greeting),
    routes: asRoutes(v.routes as AnswerValue),
    collect: groups,
    confirm_before_routing: typeof v.confirm_before_routing === 'boolean' ? v.confirm_before_routing : d.confirm_before_routing,
    allow_interrupt: typeof v.allow_interrupt === 'boolean' ? v.allow_interrupt : d.allow_interrupt,
    hand_off_phrases: Array.isArray(v.hand_off_phrases)
      ? v.hand_off_phrases.filter((x): x is string => typeof x === 'string')
      : [],
    temperature: typeof v.temperature === 'number' ? v.temperature : null,
    completion_webhook_url:
      typeof v.completion_webhook_url === 'string' && v.completion_webhook_url ? v.completion_webhook_url : null,
  };
}

/** Is an answer "filled in" (for the summary and required hints)? */
export function hasValue(v: AnswerValue | undefined): boolean {
  if (v === undefined || v === null) return false;
  if (typeof v === 'string') return v.trim().length > 0;
  if (Array.isArray(v)) return v.length > 0;
  return true;
}

/** Route ids defined by the bot's routes fields other than `fieldId`. */
export function routeIdsOutside(mold: Mold | undefined, answers: BotAnswers, fieldId: string): string[] {
  return moldFields(mold)
    .filter((f) => f.type === 'routes' && f.id !== fieldId)
    .flatMap((f) => asRoutes(answers[f.id]).map((r) => r.id));
}

/**
 * Does the bot add its own "Urgent" yes/no to this collect field? (After
 * hours: only when an urgent contact is set; On call: always.)
 */
export function autoUrgentFor(
  mold: Mold | undefined,
  answers: BotAnswers,
  fieldId: string,
): { id: string; label: string; note: string } | null {
  if (!mold) return null;
  const rule = AUTO_URGENT_DETAIL[mold.id];
  if (!rule || rule.collectField !== fieldId) return null;
  if (rule.whenRouteField && asRoutes(answers[rule.whenRouteField]).length === 0) return null;
  return {
    id: URGENT_DETAIL.id,
    label: URGENT_DETAIL.label,
    note: rule.whenRouteField
      ? 'Because you have an urgent contact, the bot also records whether each call is urgent (yes or no). This is always included.'
      : 'The bot also records whether each incident is urgent (yes or no). This is always included.',
  };
}
