/** Programmable Voice — how times, durations, money and addresses are written. */
import { fmt } from '../../utils/format';

const CLOCK = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const DATE_TIME = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  second: '2-digit',
});
const DAY = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', year: 'numeric' });

function parse(iso: string | null): Date | null {
  if (iso === null) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** `14:02:07` in the viewer's time zone. */
export function clock(iso: string | null): string {
  const date = parse(iso);
  return date === null ? '' : CLOCK.format(date);
}

/** `Dec 9, 2:02:07 PM` in the viewer's time zone. */
export function dateTime(iso: string | null): string {
  const date = parse(iso);
  return date === null ? 'Not yet' : DATE_TIME.format(date);
}

export function day(iso: string | null): string {
  const date = parse(iso);
  return date === null ? '' : DAY.format(date);
}

/** Seconds between two instants; null when either is missing. */
export function secondsBetween(fromIso: string | null, toIso: string | null): number | null {
  const from = parse(fromIso);
  const to = parse(toIso);
  return from === null || to === null ? null : (to.getTime() - from.getTime()) / 1000;
}

/** `+0.42 s`, `+12.3 s`, `+2:05`: how long after the call began. */
export function offset(seconds: number | null): string {
  if (seconds === null || seconds < 0) return '';
  if (seconds < 10) return `+${seconds.toFixed(2)} s`;
  if (seconds < 60) return `+${seconds.toFixed(1)} s`;
  return `+${duration(Math.round(seconds))}`;
}

/** `0:42`, `3:05`, `1:02:09`. */
export function duration(totalSeconds: number | null): string {
  if (totalSeconds === null || totalSeconds < 0) return 'None';
  const whole = Math.round(totalSeconds);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const seconds = String(whole % 60).padStart(2, '0');
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, '0')}:${seconds}` : `${minutes}:${seconds}`;
}

/** `45 seconds`, `1 minute`, `2 min 30 s`, `4 hours`: a length of time in words. */
export function span(totalSeconds: number): string {
  const plural = (count: number, unit: string): string => `${count} ${unit}${count === 1 ? '' : 's'}`;
  if (totalSeconds < 60) return plural(totalSeconds, 'second');
  if (totalSeconds % 3600 === 0) return plural(totalSeconds / 3600, 'hour');
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return seconds === 0 ? plural(minutes, 'minute') : `${minutes} min ${seconds} s`;
}

/** `in 40 s`, `in 12 min`, `in 3 h`, or `now`. */
export function until(iso: string | null, nowMs: number): string {
  const date = parse(iso);
  if (date === null) return '';
  const seconds = Math.round((date.getTime() - nowMs) / 1000);
  if (seconds <= 0) return 'now';
  if (seconds < 90) return `in ${seconds} s`;
  if (seconds < 5400) return `in ${Math.round(seconds / 60)} min`;
  return `in ${Math.round(seconds / 3600)} h`;
}

/** `just now`, `5 min ago`, `3 h ago`, then the date. */
export function ago(iso: string | null, nowMs: number): string {
  const date = parse(iso);
  if (date === null) return 'Never';
  const seconds = Math.round((nowMs - date.getTime()) / 1000);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h ago`;
  return DAY.format(date);
}

/**
 * Money from the API's decimal string: `$0.0135`, `$1.50`. Call prices are
 * fractions of a cent, so up to six decimals are kept.
 */
export function money(amount: string | null, unit: string | null): string | null {
  if (amount === null) return null;
  const value = Number(amount);
  if (!Number.isFinite(value)) return null;
  try {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: unit ?? 'USD',
      minimumFractionDigits: 2,
      maximumFractionDigits: 6,
    }).format(value);
  } catch {
    return `${amount} ${unit ?? ''}`.trim();
  }
}

export function phone(number: string): string {
  return number === '' ? 'Unknown' : fmt(number);
}

/** The host of a URL, for a short mention; the URL itself when it does not parse. */
export function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

/** A call SID shortened for a table cell; the full value belongs in a tooltip. */
export function shortSid(sid: string): string {
  return sid.length > 14 ? `${sid.slice(0, 8)}…${sid.slice(-4)}` : sid;
}

/**
 * The web address typed in a field, trimmed, or null when it is not an
 * absolute http(s) URL. Whether plain http is accepted is the API's rule.
 */
export function webUrlOrNull(value: string): string | null {
  const trimmed = value.trim();
  try {
    const url = new URL(trimmed);
    return url.protocol === 'https:' || url.protocol === 'http:' ? trimmed : null;
  } catch {
    return null;
  }
}

/** A NANP or E.164 number as typed, in E.164; null when it is not one. */
export function toE164(value: string): string | null {
  const trimmed = value.trim();
  const digits = trimmed.replace(/\D/g, '');
  if (trimmed.startsWith('+')) return digits.length >= 8 && digits.length <= 15 ? `+${digits}` : null;
  if (digits.length === 10) return `+1${digits}`;
  if (digits.length === 11 && digits.startsWith('1')) return `+${digits}`;
  return null;
}
