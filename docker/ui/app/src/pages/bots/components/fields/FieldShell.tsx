/**
 * FieldShell — label, help, problems and counter around one editor.
 *
 * Simple inputs use a <label for>; group editors (hours, lists, rosters) use
 * <fieldset>/<legend> so screen readers announce the group. Problems are
 * always an icon plus words, linked to the control by aria-describedby.
 */
import type { ReactNode } from 'react';
import { ChevronDown, ChevronUp, Trash2 } from 'lucide-react';
import type { SubIssue } from '../../issues';
import { messages } from '../../issues';
import { IssueLine } from '../states';

export interface ShellA11y {
  /** Put on the control: aria-describedby. */
  describedBy: string | undefined;
  invalid: boolean;
}

interface FieldShellProps {
  id: string;
  label: string;
  help?: string | null;
  required?: boolean;
  issues?: readonly SubIssue[];
  /** Extra local problem (format check) shown like a server issue. */
  localIssue?: string | null;
  group?: boolean;
  counter?: { length: number; max: number | null };
  children: (a11y: ShellA11y) => ReactNode;
}

export function FieldShell({ id, label, help, required, issues = [], localIssue, group, counter, children }: FieldShellProps) {
  const msgs = [...messages(issues), ...(localIssue ? [localIssue] : [])];
  const helpId = help ? `${id}-help` : undefined;
  const errId = msgs.length ? `${id}-err` : undefined;
  const describedBy = [helpId, errId].filter(Boolean).join(' ') || undefined;
  const a11y: ShellA11y = { describedBy, invalid: msgs.length > 0 };
  const labelBody = (
    <>
      {label}
      {!required && <span className="bab-label-opt">(optional)</span>}
    </>
  );
  const body = (
    <>
      {help && <p className="bab-help" id={helpId}>{help}</p>}
      {children(a11y)}
      {counter && counter.max !== null && counter.max > 0 && (
        <span
          className={`bab-counter${counter.length > counter.max * 0.9 ? ' bab-counter--near' : ''}`}
          aria-live="polite"
        >
          {counter.length} / {counter.max}
        </span>
      )}
      {msgs.length > 0 && (
        <div id={errId}>
          {msgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
        </div>
      )}
    </>
  );
  if (group) {
    return (
      <fieldset className="bab-field" aria-describedby={describedBy}>
        <legend className="bab-label" style={{ marginBottom: 6 }}>{labelBody}</legend>
        {body}
      </fieldset>
    );
  }
  return (
    <div className="bab-field">
      <label className="bab-label" htmlFor={id}>{labelBody}</label>
      {body}
    </div>
  );
}

/** Move up / move down / remove for one item of a repeating list. */
export function ItemTools({
  index,
  count,
  noun,
  onMove,
  onRemove,
  disabled,
}: {
  index: number;
  count: number;
  noun: string;
  onMove: (from: number, to: number) => void;
  onRemove: (index: number) => void;
  disabled?: boolean;
}) {
  return (
    <span className="bab-row" style={{ gap: 2, marginLeft: 'auto' }}>
      <button
        type="button"
        className="bab-iconbtn"
        aria-label={`Move ${noun} ${index + 1} up`}
        disabled={disabled || index === 0}
        onClick={() => onMove(index, index - 1)}
      >
        <ChevronUp size={15} aria-hidden="true" />
      </button>
      <button
        type="button"
        className="bab-iconbtn"
        aria-label={`Move ${noun} ${index + 1} down`}
        disabled={disabled || index === count - 1}
        onClick={() => onMove(index, index + 1)}
      >
        <ChevronDown size={15} aria-hidden="true" />
      </button>
      <button
        type="button"
        className="bab-iconbtn bab-iconbtn--danger"
        aria-label={`Remove ${noun} ${index + 1}`}
        disabled={disabled}
        onClick={() => onRemove(index)}
      >
        <Trash2 size={15} aria-hidden="true" />
      </button>
    </span>
  );
}
