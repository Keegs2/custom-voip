/**
 * Payphone — small shared pieces: status pill, transaction link, notices,
 * loading / empty states and the wire-detail block. Status is always words
 * (plus a dot or an icon), never colour alone.
 */
import type { ReactNode } from 'react';
import { AlertTriangle, CheckCircle2, ExternalLink, Info, XCircle } from 'lucide-react';
import { Spinner } from '../../../components/ui/Spinner';
import { TONE, type StatusTone } from '../../../styles/theme';
import type { JsonValue } from '../../../types/payphone';
import { explorerTxUrl, shortHex, transactionsIn } from '../format';

export function Pill({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  const vars = TONE[tone];
  return (
    <span className="pp-pill" style={{ color: vars.fg, background: vars.bg, borderColor: vars.border }}>
      {children}
    </span>
  );
}

/** A transaction hash, linked to the Base Sepolia block explorer in a new tab. */
export function TxLink({ hash, full = false }: { hash: string; full?: boolean }) {
  const text = full ? hash : shortHex(hash, 10, 6);
  const url = explorerTxUrl(hash);
  if (url === null) return <span className="pp-mono">{text}</span>;
  return (
    <a className="pp-tx" href={url} target="_blank" rel="noreferrer" title={hash}>
      {text}
      <ExternalLink size={11} aria-hidden="true" />
      <span className="pp-sr"> (opens the block explorer in a new tab)</span>
    </a>
  );
}

/** A long hexadecimal value (an address, a channel id), shortened; the full value is the tooltip. */
export function Hex({ value }: { value: string }) {
  return (
    <span className="pp-mono" title={value}>
      {shortHex(value)}
    </span>
  );
}

export type NoticeTone = 'info' | 'warn' | 'danger' | 'ok';

const NOTICE_ICON: Record<NoticeTone, ReactNode> = {
  info: <Info size={15} aria-hidden="true" />,
  warn: <AlertTriangle size={15} aria-hidden="true" />,
  danger: <XCircle size={15} aria-hidden="true" />,
  ok: <CheckCircle2 size={15} aria-hidden="true" />,
};

/** A message in a box. `live` announces it to screen readers when it appears. */
export function Notice({ tone = 'info', live = false, children }: { tone?: NoticeTone; live?: boolean; children: ReactNode }) {
  return (
    <div className={`pp-notice pp-notice--${tone}`} role={live ? (tone === 'danger' ? 'alert' : 'status') : undefined}>
      {NOTICE_ICON[tone]}
      <div>{children}</div>
    </div>
  );
}

/** A spinner with the words that say what is being waited for. */
export function Working({ label }: { label: string }) {
  return (
    <p className="pp-working" role="status">
      <span aria-hidden="true" className="pp-working-spin">
        <Spinner size="sm" />
      </span>
      {label}
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="pp-empty">{children}</p>;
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
  if (loading) return <Working label={loadingLabel} />;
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
    parts.push(<TxLink key={next} hash={found} full />);
    cursor = next + found.length;
  }
  parts.push(source.slice(cursor));
  return (
    <pre className="pp-json" aria-label={label} tabIndex={0}>
      {parts}
    </pre>
  );
}
