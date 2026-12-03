/**
 * Build-a-Bot — plain-word labels and small pure helpers (no React).
 * Every label a customer reads for a server enum lives here, so the wording
 * is one decision, made once.
 */
import type {
  BotStatus,
  CallerMood,
  CollectFieldType,
  ConversationOutcome,
  EmailState,
  IsoDay,
  JobContactStatus,
  RouteResult,
} from '../../types/bots';
import { FORBIDDEN_TEXT_CHARS } from '../../types/bots';
import { fmt } from '../../utils/format';

/* ─── enums → words ────────────────────────────────────────────────────── */

export const STATUS_LABEL: Record<BotStatus, string> = {
  live: 'Live',
  paused: 'Paused',
  draft: 'Draft',
};

/**
 * What the bot's state means and what to do next — the server's rules
 * (services/bots/store.py): an inbound bot is live only with a number AND a
 * publish (or resume); a bot that places calls goes live on publish; removing
 * the number from a live bot puts it back to draft.
 */
export function statusSentence(
  bot: { status: BotStatus; number: string | null; published_version: number | null },
  placesCalls: boolean,
): string {
  const v = bot.published_version;
  if (bot.status === 'live') {
    return placesCalls
      ? `Live with version ${v}: you can queue calls for it.`
      : `Live with version ${v}: answering calls to ${fmtNumber(bot.number)}.`;
  }
  if (bot.status === 'paused') {
    if (v === null) return 'Paused and never published. Publish it to switch it on.';
    if (!placesCalls && !bot.number) return 'Paused, and it has no number. Pick a number, then resume it.';
    return placesCalls
      ? 'Paused: no new calls are placed until you resume it.'
      : 'Paused: callers to its number are turned away until you resume it.';
  }
  if (placesCalls) return 'Not live yet. Go live (the last step of Edit) to start placing calls.';
  if (!bot.number) return 'Not taking calls. Pick a number, then go live.';
  return `Not taking calls yet. Go live to start answering ${fmtNumber(bot.number)}.`;
}

export const OUTCOME_LABEL: Record<ConversationOutcome, string> = {
  routed: 'Transferred',
  collected: 'Details taken',
  completed: 'Handled by the bot',
  caller_hangup: 'Caller hung up',
  fallback: 'Sent to fallback',
  failed: 'Did not complete',
  no_answer: 'No answer',
  busy: 'Line busy',
  do_not_call: 'Asked not to be called',
  voicemail: 'Reached voicemail',
};

/** Outcomes worth a second look get the warning tone (always with words too). */
export const OUTCOME_TONE: Record<ConversationOutcome, 'ok' | 'warn' | 'neutral' | 'danger'> = {
  routed: 'ok',
  collected: 'ok',
  completed: 'ok',
  caller_hangup: 'neutral',
  fallback: 'warn',
  failed: 'danger',
  no_answer: 'neutral',
  busy: 'neutral',
  do_not_call: 'warn',
  voicemail: 'neutral',
};

export const ROUTE_RESULT_LABEL: Record<RouteResult, string> = {
  answered: 'answered',
  no_answer: 'no answer',
  busy: 'busy',
  failed: 'could not connect',
};

export const MOOD_LABEL: Record<CallerMood, string> = {
  positive: 'Happy',
  neutral: 'Calm',
  negative: 'Unhappy',
  frustrated: 'Frustrated',
};

export const EMAIL_LABEL: Record<EmailState, string> = {
  sent: 'Emailed',
  pending: 'Email on its way',
  not_configured: 'Saved here (email not set up)',
  failed: 'Email failed, saved here',
};

export const CONTACT_STATUS_LABEL: Record<JobContactStatus, string> = {
  queued: 'Waiting',
  calling: 'Calling now',
  done: 'Done',
  no_answer: 'No answer',
  busy: 'Busy',
  failed: 'Could not call',
  skipped_do_not_call: 'Skipped: asked not to be called',
  cancelled: 'Cancelled',
};

export const COLLECT_TYPE_LABEL: Record<CollectFieldType, string> = {
  text: 'Words',
  phone: 'Phone number',
  email: 'Email address',
  date: 'Date',
  time: 'Time',
  number: 'Number',
  choice: 'Pick from a list',
  yes_no: 'Yes or no',
};

export const DAYS: readonly { day: IsoDay; short: string; long: string }[] = [
  { day: 1, short: 'Mon', long: 'Monday' },
  { day: 2, short: 'Tue', long: 'Tuesday' },
  { day: 3, short: 'Wed', long: 'Wednesday' },
  { day: 4, short: 'Thu', long: 'Thursday' },
  { day: 5, short: 'Fri', long: 'Friday' },
  { day: 6, short: 'Sat', long: 'Saturday' },
  { day: 7, short: 'Sun', long: 'Sunday' },
];

export const RING_SECONDS = [15, 20, 25, 30, 40, 60] as const;

/** "Mon–Fri", "Mon, Wed, Fri", "Every day". */
export function describeDays(days: readonly number[]): string {
  const set = [...new Set(days)].sort((a, b) => a - b);
  if (set.length === 7) return 'Every day';
  if (set.length === 0) return 'No days';
  const isRun = set.every((d, i) => i === 0 || d === set[i - 1] + 1);
  const short = (d: number) => DAYS.find((x) => x.day === d)?.short ?? String(d);
  if (isRun && set.length >= 3) return `${short(set[0])}–${short(set[set.length - 1])}`;
  return set.map(short).join(', ');
}

/* ─── numbers, times, durations ────────────────────────────────────────── */

export function fmtNumber(e164: string | null | undefined): string {
  if (!e164) return '';
  return fmt(e164);
}

/** "45 sec", "3 min", "1 h 12 min" — talk time, rounded for reading. */
export function fmtTalk(seconds: number | null | undefined): string {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  if (s < 60) return `${s} sec`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  return rest ? `${h} h ${rest} min` : `${h} h`;
}

/** "2m 05s" style for one call. */
export function fmtCallLength(seconds: number | null | undefined): string {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  const m = Math.floor(s / 60);
  return m ? `${m}m ${String(s % 60).padStart(2, '0')}s` : `${s}s`;
}

export function fmtWhen(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

export function fmtDay(isoDay: string): string {
  const d = new Date(`${isoDay}T12:00:00`);
  if (Number.isNaN(d.getTime())) return isoDay;
  return d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
}

/** "9:00 AM" from "09:00". */
export function fmtClock(hhmm: string): string {
  const m = /^(\d{1,2}):(\d{2})$/.exec(hhmm);
  if (!m) return hhmm;
  const h = Number(m[1]);
  const suffix = h >= 12 && h < 24 ? 'PM' : 'AM';
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:${m[2]} ${suffix}`;
}

/** YYYY-MM-DD for `n` days before today, local time. */
export function isoDateDaysAgo(n: number): string {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return localIsoDate(d);
}

export function localIsoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

/** The browser's IANA time zone, or New York when it cannot tell. */
export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'America/New_York';
  } catch {
    return 'America/New_York';
  }
}

/* ─── phone + email + url ──────────────────────────────────────────────── */

/**
 * A typed phone number as E.164, or null when it is not one we understand.
 * "(617) 555-0123" / "617.555.0123" / "1 617 555 0123" → "+16175550123";
 * "+44 20 7946 0958" → "+442079460958" (international stays as typed).
 */
export function toE164(input: string): string | null {
  const trimmed = input.trim();
  if (!trimmed) return null;
  const digits = trimmed.replace(/\D/g, '');
  if (trimmed.startsWith('+')) {
    return digits.length >= 8 && digits.length <= 15 ? `+${digits}` : null;
  }
  if (digits.length === 10) return `+1${digits}`;
  if (digits.length === 11 && digits.startsWith('1')) return `+${digits}`;
  return null;
}

export function isNanp(e164: string): boolean {
  return /^\+1[2-9]\d{2}[2-9]\d{6}$/.test(e164);
}

export function isEmail(v: string): boolean {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v.trim());
}

export function isHttpsUrl(v: string): boolean {
  try {
    const u = new URL(v.trim());
    return u.protocol === 'https:' && Boolean(u.hostname);
  } catch {
    return false;
  }
}

/* ─── ids ──────────────────────────────────────────────────────────────── */

/** "Sales & Billing" → "sales_billing" (≤ 24, `[a-z0-9_]`). */
export function slugId(label: string, fallback: string): string {
  const s = label
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 24)
    .replace(/_+$/g, '');
  return s || fallback;
}

/** `base`, or `base_2`, `base_3` … — whichever is not taken (≤ 24 chars). */
export function uniqueId(base: string, taken: ReadonlySet<string>): string {
  if (!taken.has(base)) return base;
  for (let n = 2; n < 1000; n += 1) {
    const suffix = `_${n}`;
    const candidate = `${base.slice(0, 24 - suffix.length)}${suffix}`;
    if (!taken.has(candidate)) return candidate;
  }
  return base;
}

export const ID_PATTERN = /^[a-z0-9_]{1,24}$/;

/** Plural helper: plural(3, 'call') → "3 calls". */
export function plural(n: number, word: string, many = `${word}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? word : many}`;
}

/* ─── characters the server refuses ────────────────────────────────────── */

/** The symbols, in words, for help text. */
export const SYMBOLS_HELP =
  'Avoid the symbols $ { } [ ] | and ` (for prices, write “50 dollars” instead of the dollar sign).';

/**
 * A plain-words problem when `text` holds a character the server refuses
 * (contract B3 "character rules"), else null. `multiline` text may hold line
 * breaks; single-line text may not.
 */
export function forbiddenIn(text: string | null | undefined, multiline = false): string | null {
  if (!text) return null;
  const bad = FORBIDDEN_TEXT_CHARS.filter((c) => text.includes(c));
  const breaks = !multiline && /[\r\n]/.test(text);
  if (!bad.length && !breaks) return null;
  const parts: string[] = [];
  if (bad.length) parts.push(`the symbol${bad.length > 1 ? 's' : ''} ${bad.join(' ')}`);
  if (breaks) parts.push('line breaks');
  const dollars = bad.includes('$') ? ' Write “dollars” instead of $.' : '';
  return `Please remove ${parts.join(' and ')}: they can’t be used here.${dollars}`;
}

/* ─── issue codes → what to do ─────────────────────────────────────────── */

/**
 * A short "how to fix it" for the issue codes whose server message says what
 * is wrong but not what to do (services/bots/validation.py).
 */
export const ISSUE_HINTS: Readonly<Record<string, string>> = {
  invalid_characters: 'Remove the symbols $ { } [ ] | and ` (write “dollars” for prices).',
  too_long: 'Shorten it a little.',
  too_many: 'Remove a few entries.',
  too_few: 'Add another entry.',
  extension_not_found: 'Check the extension in your phone directory, or choose “A phone number” instead.',
  international_not_enabled:
    'Use a US or Canadian number, or ask your Granite administrator to turn on international calling.',
  number_not_allowed: 'Emergency, information and premium numbers (like 911, 411, 900 or 976) can’t be used.',
  reserved_id: 'That id is used by the bot itself; give this one another name.',
  duplicate_id: 'Two entries share a name. Give each its own name.',
  unknown_route: 'That person is no longer in the list of people. Pick again.',
  invalid_time: 'Closing must be after opening. To stay open until midnight, choose 12:00 AM as the closing time.',
  invalid_time_zone: 'Pick a time zone from the list.',
  invalid_date: 'Pick the date from the calendar.',
  invalid_url: 'Use a public https:// address.',
  invalid_voice: 'Pick one of the listed voices.',
  invalid_format: '',
  unknown_field: 'Reload the page; this setting is not used any more.',
  not_applicable: 'Reload the page; this setting does not apply to this kind of bot.',
  invalid_mold: 'Reload the page.',
  invalid_type: 'Reload the page and enter it again.',
};

/** The server's message plus our hint, when it adds something. */
export function hintedMessage(code: string, message: string): string {
  const hint = ISSUE_HINTS[code];
  if (!hint) return message;
  if (code === 'invalid_characters' && /dollars/i.test(message)) return message;
  return `${message} ${hint}`;
}

/** Today (or `n` days before) as a UTC date, YYYY-MM-DD — usage days are UTC. */
export function utcDateDaysAgo(n: number): string {
  const d = new Date(Date.now() - n * 86_400_000);
  return d.toISOString().slice(0, 10);
}
