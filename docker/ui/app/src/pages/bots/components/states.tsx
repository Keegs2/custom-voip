/**
 * Build-a-Bot — empty / error / notice building blocks. Every state names
 * what happened and what to do next; nothing is a dead end.
 */
import type { ReactNode } from 'react';
import { AlertTriangle, Info, CheckCircle2, XCircle } from 'lucide-react';
import { Button } from '../../../components/ui/Button';
import { CenteredSpinner } from '../../../components/ui/Spinner';

export type NoticeTone = 'info' | 'warn' | 'danger' | 'ok';

const NOTICE_ICON: Record<NoticeTone, ReactNode> = {
  info: <Info size={15} aria-hidden="true" />,
  warn: <AlertTriangle size={15} aria-hidden="true" />,
  danger: <XCircle size={15} aria-hidden="true" />,
  ok: <CheckCircle2 size={15} aria-hidden="true" />,
};

export function Notice({ tone = 'info', children, live = false }: { tone?: NoticeTone; children: ReactNode; live?: boolean }) {
  return (
    <div
      className={`bab-notice${tone === 'info' ? '' : ` bab-notice--${tone}`}`}
      role={live ? (tone === 'danger' ? 'alert' : 'status') : undefined}
    >
      {NOTICE_ICON[tone]}
      <div>{children}</div>
    </div>
  );
}

interface StatePanelProps {
  icon: ReactNode;
  tone?: 'accent' | 'warn' | 'danger';
  title: string;
  children?: ReactNode;
  actions?: ReactNode;
}

export function StatePanel({ icon, tone = 'accent', title, children, actions }: StatePanelProps) {
  return (
    <div className="bab-state">
      <div className={`bab-state-icon${tone === 'accent' ? '' : ` bab-state-icon--${tone}`}`} aria-hidden="true">
        {icon}
      </div>
      <h2 className="bab-state-title">{title}</h2>
      {children && <div className="bab-state-body">{children}</div>}
      {actions && <div className="bab-row" style={{ justifyContent: 'center', marginTop: 6 }}>{actions}</div>}
    </div>
  );
}

/** A load failure with a retry. */
export function LoadError({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <StatePanel
      icon={<AlertTriangle size={22} />}
      tone="warn"
      title="Something didn't load"
      actions={onRetry ? <Button variant="ghost" size="sm" onClick={onRetry}>Try again</Button> : undefined}
    >
      {message}
    </StatePanel>
  );
}

export function Loading({ label }: { label: string }) {
  return <CenteredSpinner label={label} />;
}

/** A field-level problem, always icon + words (never colour alone). */
export function IssueLine({ id, children }: { id?: string; children: ReactNode }) {
  return (
    <p className="bab-issue" id={id}>
      <AlertTriangle size={13} aria-hidden="true" />
      <span>{children}</span>
    </p>
  );
}
