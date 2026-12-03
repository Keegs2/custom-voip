/**
 * CollectFieldsEditor — the details the bot asks a caller for (contract B3
 * `collect field`, ≤ 15 per group). Each detail has a plain name, a kind
 * (words, phone, date…), whether the bot must get it, and for "pick from a
 * list" the choices. The id is derived from the name (shown in developer
 * mode only), so collected details read naturally everywhere.
 */
import { useState } from 'react';
import { Lock, Plus } from 'lucide-react';
import type { CollectField, CollectFieldType } from '../../../../types/bots';
import { BOT_LIMITS } from '../../../../types/bots';
import { Select } from '../../../../components/ui/Select';
import { COLLECT_TYPE_LABEL, ID_PATTERN, forbiddenIn, slugId, uniqueId } from '../../format';
import type { SubIssue } from '../../issues';
import { issuesAt, issuesKey, messages, wholeFieldIssues } from '../../issues';
import { moveItem, removeItem, replaceItem } from '../../list';
import { IssueLine } from '../states';
import { ItemTools } from './FieldShell';

const TYPES = Object.keys(COLLECT_TYPE_LABEL) as CollectFieldType[];

interface CollectFieldsEditorProps {
  id: string;
  value: CollectField[];
  onChange: (v: CollectField[]) => void;
  issues: readonly SubIssue[];
  developer: boolean;
  max: number | null;
  disabled?: boolean;
  /** Ids the bot adds by itself here (e.g. `urgent`); never generated for a customer's detail. */
  reservedIds?: readonly string[];
  /** A detail the bot always adds, shown locked at the end of the list. */
  autoDetail?: { label: string; note: string } | null;
}

function autoId(label: string, others: readonly CollectField[], reserved: readonly string[], n: number): string {
  return uniqueId(slugId(label, `detail_${n}`), new Set([...others.map((f) => f.id), ...reserved]));
}

/** Choices are typed as one comma-separated line; kept as typed until blur. */
/** Choices: at most 10, each at most 40 characters, typed as one comma-separated line. */
function ChoicesInput({
  id,
  value,
  onChange,
  disabled,
  invalid,
}: {
  id: string;
  value: string[];
  onChange: (v: string[]) => void;
  disabled?: boolean;
  invalid?: boolean;
}) {
  const [text, setText] = useState<string | null>(null);
  const parse = (t: string) => t.split(',').map((s) => s.trim()).filter(Boolean).slice(0, BOT_LIMITS.choices);
  return (
    <input
      id={id}
      className="dl-input bab-input"
      value={text ?? value.join(', ')}
      placeholder="Small, Medium, Large"
      disabled={disabled}
      aria-invalid={invalid || undefined}
      onChange={(e) => {
        setText(e.target.value);
        onChange(parse(e.target.value));
      }}
      onBlur={() => setText(null)}
    />
  );
}

export function CollectFieldsEditor({
  id,
  value,
  onChange,
  issues,
  developer,
  max,
  disabled,
  reservedIds = [],
  autoDetail = null,
}: CollectFieldsEditorProps) {
  const limit = max ?? BOT_LIMITS.collectFields;
  const whole = messages(wholeFieldIssues(issues));

  const setLabel = (i: number, label: string) => {
    const f = value[i];
    const others = value.filter((_, idx) => idx !== i);
    const tracks = !developer && (f.id === autoId(f.label, others, reservedIds, i + 1) || /^detail_\d+$/.test(f.id));
    onChange(replaceItem(value, i, { ...f, label, id: tracks ? autoId(label, others, reservedIds, i + 1) : f.id }));
  };
  const patch = (i: number, p: Partial<CollectField>) => onChange(replaceItem(value, i, { ...value[i], ...p }));

  return (
    <div className="bab-items">
      {whole.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
      {value.length === 0 && <p className="bab-help">Nothing to ask yet. Add the first detail the bot should get from callers.</p>}
      {value.map((f, i) => {
        const itemIssues = issuesAt(issues, i);
        const base = `${id}-${i}`;
        const localLabel = forbiddenIn(f.label);
        const labelMsgs = [...messages(issuesKey(itemIssues, 'label')), ...(localLabel ? [localLabel] : [])];
        const localChoice = (f.choices ?? []).map((c) => forbiddenIn(c)).find(Boolean) ??
          ((f.choices ?? []).some((c) => c.length > BOT_LIMITS.choice) ? `Each choice can be at most ${BOT_LIMITS.choice} characters.` : null);
        const idMsgs = messages(issuesKey(itemIssues, 'id'));
        const choiceMsgs = messages(issuesKey(itemIssues, 'choices'));
        const otherMsgs = messages(itemIssues.filter((s) => !/^\.(label|id|choices)\b/.test(s.path)));
        return (
          <div key={i} className={`bab-item${itemIssues.length ? ' bab-item--invalid' : ''}`}>
            <div className="bab-item-head">
              <span className="bab-item-title">{f.label || `Detail ${i + 1}`}</span>
              <ItemTools
                index={i}
                count={value.length}
                noun="detail"
                disabled={disabled}
                onMove={(from, to) => onChange(moveItem(value, from, to))}
                onRemove={(idx) => onChange(removeItem(value, idx))}
              />
            </div>
            <div className="bab-input-row">
              <div>
                <label className="bab-sublabel" htmlFor={`${base}-label`}>Ask the caller for</label>
                <input
                  id={`${base}-label`}
                  className="dl-input bab-input"
                  value={f.label}
                  placeholder="Their name, Account number, Best time to call back…"
                  maxLength={BOT_LIMITS.collectLabel}
                  disabled={disabled}
                  aria-invalid={labelMsgs.length > 0 || undefined}
                  onChange={(e) => setLabel(i, e.target.value)}
                />
                {labelMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
              </div>
              <div className="bab-shrink" style={{ minWidth: 190 }}>
                <label className="bab-sublabel" htmlFor={`${base}-type`}>Kind of answer</label>
                <Select
                  id={`${base}-type`}
                  className="dl-input bab-input"
                  value={f.type}
                  disabled={disabled}
                  onChange={(type) => patch(i, { type, choices: type === 'choice' ? (f.choices ?? []) : null })}
                  options={TYPES.map((t) => ({ value: t, label: COLLECT_TYPE_LABEL[t] }))}
                />
              </div>
              {developer && (
                <div className="bab-shrink" style={{ maxWidth: 190 }}>
                  <label className="bab-sublabel" htmlFor={`${base}-id`}>Field id</label>
                  <input
                    id={`${base}-id`}
                    className="dl-input bab-input bab-mono"
                    value={f.id}
                    maxLength={24}
                    disabled={disabled}
                    aria-invalid={idMsgs.length > 0 || !ID_PATTERN.test(f.id) || undefined}
                    onChange={(e) => patch(i, { id: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '') })}
                  />
                  {idMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
                  {!ID_PATTERN.test(f.id) && <IssueLine>Use 1–24 lowercase letters, digits or _.</IssueLine>}
                  {reservedIds.includes(f.id) && <IssueLine>“{f.id}” is added by the bot itself; pick another id.</IssueLine>}
                </div>
              )}
            </div>
            {f.type === 'choice' && (
              <div className="bab-field">
                <label className="bab-sublabel" htmlFor={`${base}-choices`}>
                  Choices (separate with commas, up to {BOT_LIMITS.choices})
                </label>
                <ChoicesInput
                  id={`${base}-choices`}
                  value={f.choices ?? []}
                  disabled={disabled}
                  invalid={choiceMsgs.length > 0}
                  onChange={(choices) => patch(i, { choices })}
                />
                {choiceMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
                {localChoice && <IssueLine>{localChoice}</IssueLine>}
                {(f.choices ?? []).length < 2 && <p className="bab-help">Give at least two choices.</p>}
              </div>
            )}
            <label className="bab-check">
              <input
                type="checkbox"
                checked={f.required}
                disabled={disabled}
                onChange={(e) => patch(i, { required: e.target.checked })}
              />
              The bot must get this before it finishes
            </label>
            {otherMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
          </div>
        );
      })}
      {autoDetail && (
        <div className="bab-item" style={{ borderStyle: 'dashed' }}>
          <div className="bab-item-head">
            <span className="bab-item-title">{autoDetail.label}</span>
            <span className="bab-pill" style={{ marginLeft: 'auto' }}>
              <Lock size={11} aria-hidden="true" /> Added by the bot
            </span>
          </div>
          <p className="bab-help">{autoDetail.note}</p>
        </div>
      )}
      <button
        type="button"
        className="bab-add"
        disabled={disabled || value.length >= limit}
        onClick={() =>
          onChange([
            ...value,
            { id: uniqueId(`detail_${value.length + 1}`, new Set([...value.map((x) => x.id), ...reservedIds])), label: '', type: 'text', required: true, choices: null },
          ])
        }
      >
        <Plus size={14} aria-hidden="true" />
        Add a detail
      </button>
      {value.length >= limit && <p className="bab-help">That&apos;s the most one group can hold ({limit}).</p>}
    </div>
  );
}
