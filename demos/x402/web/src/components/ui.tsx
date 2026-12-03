import type { ReactNode } from 'react';
import type { JsonValue } from '../api/types';
import { EXPLORER_TX, shortHex, transactionsIn } from '../lib/format';

export type Tone = 'ok' | 'warn' | 'danger' | 'info' | 'neutral';

export function Badge({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

/** A transaction hash, linked to the Base Sepolia explorer. */
export function TxLink({ hash, label }: { hash: string; label?: string }) {
  return (
    <a className="tx-link" href={`${EXPLORER_TX}${hash}`} target="_blank" rel="noreferrer" title={hash}>
      {label ?? shortHex(hash, 10, 6)}
      <span aria-hidden="true"> ↗</span>
      <span className="sr-only"> (opens the block explorer in a new tab)</span>
    </a>
  );
}

export function Hex({ value }: { value: string }) {
  return (
    <span className="mono" title={value}>
      {shortHex(value)}
    </span>
  );
}

export function Notice({ tone, children }: { tone: 'danger' | 'warn' | 'info'; children: ReactNode }) {
  return (
    <p className={`notice notice-${tone}`} role={tone === 'danger' ? 'alert' : 'status'}>
      {children}
    </p>
  );
}

export function Spinner({ label }: { label: string }) {
  return (
    <span className="spinner-row" role="status">
      <span className="spinner" aria-hidden="true" />
      {label}
    </span>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

/**
 * What a panel shows besides its data: loading, a failed first load, or,
 * with data already on screen, a note that it has stopped updating.
 */
export function PanelState({
  loading,
  error,
  hasData,
  loadingLabel,
}: {
  loading: boolean;
  error: string | null;
  hasData: boolean;
  loadingLabel: string;
}) {
  if (hasData) return error === null ? null : <Notice tone="warn">Not updating: {error}</Notice>;
  if (error !== null) return <Notice tone="danger">{error}</Notice>;
  if (loading) return <Spinner label={loadingLabel} />;
  return null;
}

/** Pretty-printed JSON with every transaction hash turned into an explorer link. */
export function JsonBlock({ value, label }: { value: JsonValue; label: string }) {
  const source = JSON.stringify(value, null, 2);
  const hashes = transactionsIn(value);
  const parts: ReactNode[] = [];
  let cursor = 0;
  while (cursor < source.length) {
    let next = -1;
    let found = '';
    for (const hash of hashes) {
      const at = source.indexOf(hash, cursor);
      if (at !== -1 && (next === -1 || at < next)) {
        next = at;
        found = hash;
      }
    }
    if (next === -1) break;
    parts.push(source.slice(cursor, next));
    parts.push(<TxLink key={next} hash={found} label={found} />);
    cursor = next + found.length;
  }
  parts.push(source.slice(cursor));
  return (
    <pre className="json" aria-label={label} tabIndex={0}>
      {parts}
    </pre>
  );
}
