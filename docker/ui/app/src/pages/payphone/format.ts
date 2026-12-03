/**
 * Payphone display helpers. Money is handled as decimal strings and BigInt
 * atomic units only: never as a floating-point number.
 */
import type { JsonValue } from '../../types/payphone';

const DECIMAL = /^(-?)(\d+)(?:\.(\d+))?$/;
const ATOMIC_PER_USD = 1_000_000n;
const USDC_DECIMALS = 6;

const EXPLORER_TX = 'https://sepolia.basescan.org/tx/';
const TX_HASH = /^0x[0-9a-fA-F]{64}$/;
const TX_KEY = /transaction|tx/i;

/** The block-explorer page of a transaction, or null when the value is not a transaction hash. */
export function explorerTxUrl(hash: string): string | null {
  return TX_HASH.test(hash) ? `${EXPLORER_TX}${hash}` : null;
}

/**
 * Every transaction hash in a JSON value. A channel id is 32 bytes too, so
 * the shape alone does not make a hash: the field's name must say so.
 */
export function transactionsIn(value: JsonValue, key = ''): string[] {
  if (typeof value === 'string') return TX_KEY.test(key) && TX_HASH.test(value) ? [value] : [];
  if (Array.isArray(value)) return [...new Set(value.flatMap((item) => transactionsIn(item, key)))];
  if (typeof value === 'object' && value !== null) {
    return [...new Set(Object.entries(value).flatMap(([name, item]) => transactionsIn(item, name)))];
  }
  return [];
}

/** "0.130000" → "$0.13", "0.052500" → "$0.0525". Missing → an em dash. */
export function usd(value: string | null | undefined): string {
  if (value === null || value === undefined) return '—';
  const match = DECIMAL.exec(value);
  if (!match) return value;
  const [, sign = '', whole = '0', fraction = ''] = match;
  const cents = fraction.replace(/0+$/, '').padEnd(2, '0');
  return `${sign}$${whole}.${cents}`;
}

/** Decimal dollars → atomic units, or null when the text is not a decimal. */
export function usdToAtomic(value: string): bigint | null {
  const match = DECIMAL.exec(value);
  if (!match) return null;
  const [, sign = '', whole = '0', fraction = ''] = match;
  if (fraction.length > USDC_DECIMALS) return null;
  const atomic = BigInt(whole) * ATOMIC_PER_USD + BigInt(fraction.padEnd(USDC_DECIMALS, '0'));
  return sign === '-' ? -atomic : atomic;
}

/** Atomic units → decimal dollars with 6 places, the service's own format. */
export function atomicToUsd(atomic: bigint): string {
  const negative = atomic < 0n;
  const digits = (negative ? -atomic : atomic).toString().padStart(USDC_DECIMALS + 1, '0');
  const split = digits.length - USDC_DECIMALS;
  return `${negative ? '-' : ''}${digits.slice(0, split)}.${digits.slice(split)}`;
}

export function shortHex(value: string, head = 6, tail = 4): string {
  return value.length <= head + tail + 1 ? value : `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function clock(iso: string | null): string {
  if (iso === null) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function dateTime(iso: string | null): string {
  if (iso === null) return '—';
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function networkName(caip2: string | null): string {
  if (caip2 === null) return 'Not reported';
  return caip2 === 'eip155:84532' ? 'Base Sepolia test network' : caip2;
}

const HANGUP_CAUSES: Record<string, string> = {
  caller_hangup: 'The agent hung up',
  callee_hangup: 'The other side hung up',
  max_duration: 'The call reached the time that was paid for',
  payment_lapsed: 'Payment stopped, so the service ended the call',
  no_answer: 'Nobody answered',
  busy: 'The line was busy',
  failed: 'The call could not be completed',
  service_restart: 'The service restarted during the call',
};

export function hangupCause(cause: string | null): string {
  if (cause === null) return '—';
  return HANGUP_CAUSES[cause] ?? cause;
}
