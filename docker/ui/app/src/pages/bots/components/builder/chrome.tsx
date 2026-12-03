/**
 * Builder chrome: the stepper, the autosave indicator and the "needs fixing"
 * list. Keyboard: the stepper is a list of real buttons (Tab / Enter /
 * Space); the current one carries aria-current="step".
 */
import { Check, CloudOff, Loader, TriangleAlert, CircleCheck } from 'lucide-react';
import type { BuilderStepId } from '../../types';
import type { SaveState } from '../../hooks';
import { Button } from '../../../../components/ui/Button';

export interface StepperItem {
  id: BuilderStepId;
  label: string;
  done: boolean;
  attention: boolean;
  disabled: boolean;
}

export function Stepper({
  items,
  current,
  onGo,
}: {
  items: readonly StepperItem[];
  current: BuilderStepId;
  onGo: (id: BuilderStepId) => void;
}) {
  return (
    <nav aria-label="Build steps">
      <ol className="bab-stepper">
        {items.map((s, i) => {
          const isCurrent = s.id === current;
          const cls = [
            'bab-step',
            isCurrent && 'bab-step--current',
            !isCurrent && s.attention && 'bab-step--attention',
            !isCurrent && !s.attention && s.done && 'bab-step--done',
          ]
            .filter(Boolean)
            .join(' ');
          return (
            <li key={s.id}>
              <button
                type="button"
                className={cls}
                aria-current={isCurrent ? 'step' : undefined}
                disabled={s.disabled}
                onClick={() => onGo(s.id)}
              >
                <span className="bab-step-num" aria-hidden="true">
                  {!isCurrent && s.attention ? '!' : !isCurrent && s.done ? <Check size={13} /> : i + 1}
                </span>
                <span>
                  {s.label}
                  {s.attention && !isCurrent && (
                    <span className="bab-step-flag" style={{ display: 'block' }}>Needs a fix</span>
                  )}
                  {s.done && !s.attention && !isCurrent && <span className="bab-sr"> (done)</span>}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

export function SaveIndicator({
  state,
  error,
  issueCount,
  onRetry,
}: {
  state: SaveState;
  error: string | null;
  issueCount: number;
  onRetry: () => void;
}) {
  let body;
  switch (state) {
    case 'saved':
      body = (
        <>
          <CircleCheck size={13} aria-hidden="true" /> All changes saved
        </>
      );
      break;
    case 'pending':
      body = <>Unsaved changes…</>;
      break;
    case 'saving':
      body = (
        <>
          <Loader size={13} aria-hidden="true" /> Saving…
        </>
      );
      break;
    case 'invalid':
      body = (
        <>
          <TriangleAlert size={13} aria-hidden="true" />
          {issueCount === 1 ? 'One answer needs a fix before it can be saved.' : `${issueCount} answers need a fix before they can be saved.`}
        </>
      );
      break;
    case 'error':
      body = (
        <>
          <CloudOff size={13} aria-hidden="true" />
          {error ?? 'Not saved yet.'}
          <Button variant="ghost" size="xs" onClick={onRetry}>
            Save now
          </Button>
        </>
      );
      break;
  }
  return (
    <span
      className={`bab-save${state === 'error' ? ' bab-save--error' : state === 'invalid' ? ' bab-save--invalid' : ''}`}
      role="status"
      aria-live="polite"
    >
      {body}
    </span>
  );
}

export interface FixItem {
  key: string;
  message: string;
  where: string;
  onFix?: () => void;
}

export function FixList({ items, title }: { items: readonly FixItem[]; title: string }) {
  if (items.length === 0) return null;
  return (
    <div className="bab-notice bab-notice--warn" role="alert">
      <TriangleAlert size={15} aria-hidden="true" />
      <div style={{ flex: 1 }}>
        <strong>{title}</strong>
        <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
          {items.map((it) => (
            <li key={it.key} style={{ marginTop: 4 }}>
              <span className="bab-faint">{it.where}: </span>
              {it.message}{' '}
              {it.onFix && (
                <button type="button" className="bab-linkbtn" onClick={it.onFix}>
                  Fix this
                </button>
              )}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
