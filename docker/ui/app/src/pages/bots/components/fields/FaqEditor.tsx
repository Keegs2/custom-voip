/**
 * FaqEditor — the customer's own questions and answers (contract B3 limits:
 * 60 entries, question ≤ 200, answer ≤ 800). The bot answers from these
 * only, so the help text nudges toward short, spoken-style answers.
 */
import { Plus } from 'lucide-react';
import type { FaqEntry } from '../../../../types/bots';
import { BOT_LIMITS } from '../../../../types/bots';
import { SYMBOLS_HELP, forbiddenIn } from '../../format';
import type { SubIssue } from '../../issues';
import { issuesAt, issuesKey, messages, wholeFieldIssues } from '../../issues';
import { moveItem, removeItem, replaceItem } from '../../list';
import { IssueLine } from '../states';
import { ItemTools } from './FieldShell';

const Q_MAX = BOT_LIMITS.faqQuestion;
const A_MAX = BOT_LIMITS.faqAnswer;

interface FaqEditorProps {
  id: string;
  value: FaqEntry[];
  onChange: (v: FaqEntry[]) => void;
  issues: readonly SubIssue[];
  max: number | null;
  disabled?: boolean;
}

function Counter({ n, max }: { n: number; max: number }) {
  return <span className={`bab-counter${n > max * 0.9 ? ' bab-counter--near' : ''}`}>{n} / {max}</span>;
}

export function FaqEditor({ id, value, onChange, issues, max, disabled }: FaqEditorProps) {
  const limit = max ?? 60;
  const whole = messages(wholeFieldIssues(issues));
  return (
    <div className="bab-items">
      {whole.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
      {value.length === 0 && (
        <p className="bab-help">
          Add the questions callers ask you most, with the answer you would give on the phone. Short, plain answers
          work best.
        </p>
      )}
      <p className="bab-help">{SYMBOLS_HELP}</p>
      {value.map((entry, i) => {
        const itemIssues = issuesAt(issues, i);
        const qLocal = forbiddenIn(entry.question);
        const aLocal = forbiddenIn(entry.answer, true);
        const qMsgs = [...messages(issuesKey(itemIssues, 'question')), ...(qLocal ? [qLocal] : [])];
        const aMsgs = [...messages(issuesKey(itemIssues, 'answer')), ...(aLocal ? [aLocal] : [])];
        const base = `${id}-${i}`;
        return (
          <div key={i} className={`bab-item${itemIssues.length ? ' bab-item--invalid' : ''}`}>
            <div className="bab-item-head">
              <span className="bab-item-title">Question {i + 1}</span>
              <ItemTools
                index={i}
                count={value.length}
                noun="question"
                disabled={disabled}
                onMove={(f, t) => onChange(moveItem(value, f, t))}
                onRemove={(idx) => onChange(removeItem(value, idx))}
              />
            </div>
            <div className="bab-field">
              <label className="bab-sublabel" htmlFor={`${base}-q`}>When a caller asks…</label>
              <input
                id={`${base}-q`}
                className="dl-input bab-input"
                value={entry.question}
                maxLength={Q_MAX}
                placeholder="Do you have parking?"
                disabled={disabled}
                aria-invalid={qMsgs.length > 0 || undefined}
                onChange={(e) => onChange(replaceItem(value, i, { ...entry, question: e.target.value }))}
              />
              <Counter n={entry.question.length} max={Q_MAX} />
              {qMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
            </div>
            <div className="bab-field">
              <label className="bab-sublabel" htmlFor={`${base}-a`}>…the bot answers</label>
              <textarea
                id={`${base}-a`}
                className="dl-input bab-input"
                value={entry.answer}
                maxLength={A_MAX}
                rows={3}
                placeholder="Yes — free parking right behind the building, entrance on Elm Street."
                disabled={disabled}
                aria-invalid={aMsgs.length > 0 || undefined}
                onChange={(e) => onChange(replaceItem(value, i, { ...entry, answer: e.target.value }))}
              />
              <Counter n={entry.answer.length} max={A_MAX} />
              {aMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
            </div>
          </div>
        );
      })}
      <button
        type="button"
        className="bab-add"
        disabled={disabled || value.length >= limit}
        onClick={() => onChange([...value, { question: '', answer: '' }])}
      >
        <Plus size={14} aria-hidden="true" />
        Add a question
      </button>
      {value.length >= limit && <p className="bab-help">That&apos;s the most a bot can hold ({limit}).</p>}
    </div>
  );
}
