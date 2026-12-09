/**
 * Programmable Voice — small shared pieces: pills, notices, loading and empty
 * states, a panel, a copy button and the show-once box for a new secret.
 * Status is always words (plus a dot or an icon), never colour alone.
 */
import { useEffect, useRef, type ReactNode } from 'react';
import { AlertTriangle, Check, CheckCircle2, Copy, Info, XCircle } from 'lucide-react';
import { Button } from '../../../components/ui/Button';
import { Spinner } from '../../../components/ui/Spinner';
import { TONE, type StatusTone } from '../../../styles/theme';
import { useCopy } from '../../admin/user-detail/hooks';
import { describePvError } from '../errors';
import { callStatusWords, isTerminal } from '../labels';

export function Pill({ tone, live = false, children }: { tone: StatusTone; live?: boolean; children: ReactNode }) {
  const vars = TONE[tone];
  return (
    <span
      className={`pv-pill${live ? ' pv-pill--live' : ''}`}
      style={{ color: vars.fg, background: vars.bg, borderColor: vars.border }}
    >
      {children}
    </span>
  );
}

/** A call's status in words; the dot pulses while the call is live. */
export function CallStatusPill({ status }: { status: string }) {
  const words = callStatusWords(status);
  return (
    <Pill tone={words.tone} live={!isTerminal(status)}>
      {words.label}
    </Pill>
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
    <div className={`pv-notice pv-notice--${tone}`} role={live ? (tone === 'danger' ? 'alert' : 'status') : undefined}>
      {NOTICE_ICON[tone]}
      <div>{children}</div>
    </div>
  );
}

/** A failed request, in a sentence, with the request id to quote to support. */
export function Problem({ error, lead }: { error: unknown; lead?: string }) {
  const problem = describePvError(error);
  return (
    <Notice tone="danger" live>
      {lead !== undefined && <strong>{lead} </strong>}
      {problem.message}
      {problem.requestId !== null && (
        <span className="pv-request-id">
          Request ID <code className="pv-mono">{problem.requestId}</code>
        </span>
      )}
    </Notice>
  );
}

/** A spinner with the words that say what is being waited for. */
export function Working({ label }: { label: string }) {
  return (
    <p className="pv-working" role="status">
      <span aria-hidden="true" className="pv-working-spin">
        <Spinner size="sm" />
      </span>
      {label}
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="pv-empty">{children}</div>;
}

interface ReadStateProps {
  /** The read as React Query reports it. */
  read: { isPending: boolean; error: unknown; refetch: () => unknown };
  hasData: boolean;
  loadingLabel: string;
  /** What could not be loaded, e.g. "The calls". */
  subject: string;
}

/**
 * What a panel shows besides its data: loading, a failed first load with a
 * way to try again, or, with data on screen, a note that it stopped updating.
 */
export function ReadState({ read, hasData, loadingLabel, subject }: ReadStateProps) {
  if (read.error !== null && read.error !== undefined) {
    if (hasData) return <Notice tone="warn">Not updating: {describePvError(read.error).message}</Notice>;
    return (
      <div className="pv-read-error">
        <Problem error={read.error} lead={`${subject} could not be loaded.`} />
        <Button variant="ghost" size="sm" onClick={() => void read.refetch()}>
          Try again
        </Button>
      </div>
    );
  }
  if (!hasData && read.isPending) return <Working label={loadingLabel} />;
  return null;
}

interface PanelProps {
  title: string;
  /** One dim line under the title. */
  sub?: ReactNode;
  /** Controls on the title row. */
  actions?: ReactNode;
  /** Table panels have no inner padding. */
  flush?: boolean;
  children: ReactNode;
}

export function Panel({ title, sub, actions, flush = false, children }: PanelProps) {
  return (
    <section className="dl-panel pv-panel" aria-label={title}>
      <header className="dl-panel-head pv-panel-head">
        <h2 className="dl-panel-title">{title}</h2>
        {actions !== undefined && <div className="pv-panel-actions">{actions}</div>}
        {sub !== undefined && <p className="dl-panel-sub">{sub}</p>}
      </header>
      <div className={flush ? 'pv-panel-flush' : 'dl-panel-body pv-panel-body'}>{children}</div>
    </section>
  );
}

interface CopyButtonProps {
  text: string;
  /** What is copied, for the accessible name, e.g. "account SID". */
  what: string;
  onCopied?: () => void;
  prominent?: boolean;
}

export function CopyButton({ text, what, onCopied, prominent = false }: CopyButtonProps) {
  const { state, copy } = useCopy(onCopied);
  const label = state === 'copied' ? 'Copied' : state === 'failed' ? 'Could not copy' : 'Copy';
  return (
    <>
      {prominent ? (
        <Button data-autofocus size="sm" onClick={() => copy(text)}>
          {state === 'copied' ? 'Copied' : `Copy ${what}`}
        </Button>
      ) : (
        <button type="button" className="pv-copy" onClick={() => copy(text)} aria-label={`Copy ${what}`}>
          {state === 'copied' ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
          {label}
        </button>
      )}
      <span className="pv-sr" role="status">
        {state === 'copied' && `${what} copied.`}
        {state === 'failed' && `Could not copy the ${what}. Select it and copy it by hand.`}
      </span>
    </>
  );
}

/** Monospace text that can be long (a URL, an id): clipped to one line, the full value in the tooltip. */
export function Clip({ value }: { value: string }) {
  return (
    <span className="pv-clip pv-mono" title={value}>
      {value}
    </span>
  );
}

interface ShownOnceProps {
  /** What it is, e.g. "API key". */
  what: string;
  /** The secret. It lives in the calling component's state only. */
  value: string;
  summary: ReactNode;
  /** What to do with it, in a sentence or two. */
  advice: ReactNode;
  closeWarned: boolean;
  onCopied: () => void;
}

/** The show-once box of a new API key or signing secret. */
export function ShownOnce({ what, value, summary, advice, closeWarned, onCopied }: ShownOnceProps) {
  const rootRef = useRef<HTMLDivElement>(null);

  // The form this box replaced had the focus; take it.
  useEffect(() => {
    rootRef.current?.querySelector<HTMLElement>('[data-autofocus]')?.focus();
  }, []);

  return (
    <div ref={rootRef} className="pv-fields">
      <Notice tone="ok" live>
        {summary}
      </Notice>
      <div className="pv-secret">
        <span className="pv-secret-label">{what}</span>
        <code className="pv-secret-value">{value}</code>
        <CopyButton text={value} what={what} onCopied={onCopied} prominent />
      </div>
      <p className="pv-text">
        <strong>This is the only time it is shown.</strong> {advice}
      </p>
      {closeWarned && (
        <Notice tone="warn" live>
          You have not copied the {what}, and it cannot be shown again. Copy it now, or close again to leave without it.
        </Notice>
      )}
    </div>
  );
}
