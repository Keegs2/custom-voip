/**
 * FieldRenderer — renders ANY mold field (contract B2) from its description
 * alone. It knows field TYPES, never a mold's fields: the five molds (and any
 * future one) come from `GET /bots/molds`.
 *
 *   text · long_text · phone · email · choice · yes_no · time_zone   simple
 *   hours · holidays · routes · faq_list · collect_fields
 *   · on_call_roster · list (nested, recursive)                      editors
 *
 * Unknown types fall back to a plain text box rather than disappearing.
 */
import { useState } from 'react';
import { Plus } from 'lucide-react';
import type { AnswerValue, BotRoute, MoldField } from '../../../../types/bots';
import { Select } from '../../../../components/ui/Select';
import type { FieldContext } from '../../types';
import type { SubIssue } from '../../issues';
import { issuesAt, messages, wholeFieldIssues } from '../../issues';
import { moveItem, removeItem, replaceItem } from '../../list';
import {
  asArray,
  asBool,
  asCollectFields,
  asFaq,
  asHours,
  asRoster,
  asRoutes,
  asString,
  asStringArray,
  emptyValue,
} from '../../values';
import { SYMBOLS_HELP, forbiddenIn, isEmail } from '../../format';
import { IssueLine } from '../states';
import { FieldShell, ItemTools } from './FieldShell';
import { PhoneInput, Segmented, TimeZoneSelect } from './controls';
import { HoursEditor } from './HoursEditor';
import { HolidaysEditor } from './HolidaysEditor';
import { RoutesEditor } from './RoutesEditor';
import { FaqEditor } from './FaqEditor';
import { CollectFieldsEditor } from './CollectFieldsEditor';
import { OnCallRosterEditor } from './OnCallRosterEditor';

export interface RendererContext extends FieldContext {
  /** Every route the bot defines (people for the on-call roster). */
  routes: readonly BotRoute[];
  /** Where those routes are edited, e.g. "Where calls go → People on call". */
  routesHint: string;
  /** A route id changed because its name changed. */
  onRenameRoute?: (oldId: string, newId: string) => void;
  /** Route ids used by the bot's routes fields other than `fieldId` (ids are unique per bot). */
  routeIdsOutside?: (fieldId: string) => string[];
  /** A detail the bot adds by itself to this collect field, if any. */
  autoDetailFor?: (fieldId: string) => { id: string; label: string; note: string } | null;
}

interface FieldRendererProps {
  field: MoldField;
  value: AnswerValue | undefined;
  onChange: (v: AnswerValue) => void;
  issues: readonly SubIssue[];
  ctx: RendererContext;
  /** Element id base, unique in the page. */
  idBase: string;
}

const GROUP_TYPES = new Set(['hours', 'holidays', 'routes', 'faq_list', 'collect_fields', 'on_call_roster', 'list', 'yes_no']);

export function FieldRenderer({ field, value, onChange, issues, ctx, idBase }: FieldRendererProps) {
  // All hooks first (docker/ui/CLAUDE.md §13).
  const [localIssue, setLocalIssue] = useState<string | null>(null);
  const id = `${idBase}-${field.id}`;
  const disabled = ctx.readOnly;
  const isGroup = GROUP_TYPES.has(field.type) || (field.type === 'choice' && (field.options?.length ?? 0) <= 4);
  const text = asString(value);
  const counter =
    (field.type === 'text' || field.type === 'long_text') && field.max_length
      ? { length: text.length, max: field.max_length }
      : undefined;
  // List editors place item problems themselves; the shell shows the rest.
  const listLike = ['routes', 'faq_list', 'collect_fields', 'list'].includes(field.type);
  const shellIssues = listLike ? [] : issues;
  // The server refuses some symbols in any text (and line breaks in one-line text).
  const charIssue =
    field.type === 'text' || field.type === 'long_text' ? forbiddenIn(text, field.type === 'long_text') : null;
  const help =
    field.type === 'long_text' ? [field.help, SYMBOLS_HELP].filter(Boolean).join(' ') : field.help;
  const autoDetail = field.type === 'collect_fields' ? (ctx.autoDetailFor?.(field.id) ?? null) : null;

  return (
    <FieldShell
      id={id}
      label={field.label}
      help={help}
      required={field.required}
      issues={shellIssues}
      localIssue={localIssue ?? charIssue}
      group={isGroup}
      counter={counter}
    >
      {(a11y) => {
        switch (field.type) {
          case 'long_text':
            return (
              <textarea
                id={id}
                className="dl-input bab-input"
                rows={4}
                value={text}
                maxLength={field.max_length ?? 300}
                disabled={disabled}
                aria-describedby={a11y.describedBy}
                aria-invalid={a11y.invalid || undefined}
                aria-required={field.required || undefined}
                onChange={(e) => onChange(e.target.value)}
              />
            );

          case 'phone':
            return (
              <PhoneInput
                id={id}
                value={text}
                onChange={onChange}
                describedBy={a11y.describedBy}
                invalid={a11y.invalid}
                disabled={disabled}
                onLocalIssue={setLocalIssue}
              />
            );

          case 'email':
            return (
              <input
                id={id}
                type="email"
                autoComplete="off"
                className="dl-input bab-input"
                value={text}
                maxLength={field.max_length ?? 254}
                placeholder="name@example.com"
                disabled={disabled}
                aria-describedby={a11y.describedBy}
                aria-invalid={a11y.invalid || undefined}
                onChange={(e) => {
                  onChange(e.target.value);
                  setLocalIssue(null);
                }}
                onBlur={() => setLocalIssue(text && !isEmail(text) ? 'That doesn’t look like an email address (name@example.com).' : null)}
              />
            );

          case 'choice': {
            const options = field.options ?? [];
            if (options.length <= 4) {
              return (
                <div className="bab-choices" role="radiogroup" aria-label={field.label}>
                  {options.map((o) => {
                    const on = text === o.value;
                    return (
                      <label key={o.value} className={`bab-choice${on ? ' bab-choice--on' : ''}`}>
                        <input
                          type="radio"
                          name={id}
                          value={o.value}
                          checked={on}
                          disabled={disabled}
                          onChange={() => onChange(o.value)}
                        />
                        <span className="bab-radio-dot" aria-hidden="true" />
                        <span className="bab-choice-title">{o.label}</span>
                      </label>
                    );
                  })}
                </div>
              );
            }
            return (
              <Select
                id={id}
                className="dl-input bab-input"
                value={text}
                onChange={(v) => onChange(v)}
                options={options}
                placeholder="Choose one…"
                aria-describedby={a11y.describedBy}
                invalid={a11y.invalid}
                disabled={disabled}
              />
            );
          }

          case 'yes_no': {
            const b = asBool(value);
            return (
              <Segmented
                name={id}
                value={b === null ? null : b ? 'yes' : 'no'}
                options={[
                  { value: 'yes', label: 'Yes' },
                  { value: 'no', label: 'No' },
                ]}
                label={field.label}
                disabled={disabled}
                onChange={(v) => onChange(v === 'yes')}
              />
            );
          }

          case 'time_zone':
            return (
              <TimeZoneSelect
                id={id}
                value={text}
                onChange={onChange}
                describedBy={a11y.describedBy}
                invalid={a11y.invalid}
                disabled={disabled}
              />
            );

          case 'hours':
            return (
              <HoursEditor
                id={id}
                value={asHours(value)}
                onChange={(v) => onChange(v as unknown as AnswerValue)}
                describedBy={a11y.describedBy}
                invalid={a11y.invalid}
                disabled={disabled}
              />
            );

          case 'holidays':
            return (
              <HolidaysEditor
                id={id}
                value={asStringArray(value)}
                onChange={(v) => onChange(v)}
                describedBy={a11y.describedBy}
                disabled={disabled}
                max={field.max_items}
              />
            );

          case 'routes':
            return (
              <RoutesEditor
                id={id}
                value={asRoutes(value)}
                onChange={(v) => onChange(v as unknown as AnswerValue)}
                onRename={ctx.onRenameRoute}
                issues={issues}
                customerId={ctx.customerId}
                takenIds={ctx.routeIdsOutside?.(field.id) ?? []}
                developer={ctx.mode === 'developer'}
                max={field.max_items}
                disabled={disabled}
              />
            );

          case 'faq_list':
            return (
              <FaqEditor
                id={id}
                value={asFaq(value)}
                onChange={(v) => onChange(v as unknown as AnswerValue)}
                issues={issues}
                max={field.max_items}
                disabled={disabled}
              />
            );

          case 'collect_fields':
            return (
              <CollectFieldsEditor
                id={id}
                value={asCollectFields(value)}
                onChange={(v) => onChange(v as unknown as AnswerValue)}
                issues={issues}
                developer={ctx.mode === 'developer'}
                max={field.max_items}
                disabled={disabled}
                reservedIds={autoDetail ? [autoDetail.id] : []}
                autoDetail={autoDetail}
              />
            );

          case 'on_call_roster':
            return (
              <OnCallRosterEditor
                id={id}
                value={asRoster(value)}
                onChange={(v) => onChange(v as unknown as AnswerValue)}
                issues={issues}
                routes={ctx.routes}
                routesHint={ctx.routesHint}
                disabled={disabled}
              />
            );

          case 'list':
            return (
              <ListEditor field={field} value={asArray(value)} onChange={onChange} issues={issues} ctx={ctx} idBase={id} />
            );

          case 'text':
          default:
            return (
              <input
                id={id}
                className="dl-input bab-input"
                value={text}
                maxLength={field.max_length ?? 300}
                disabled={disabled}
                aria-describedby={a11y.describedBy}
                aria-invalid={a11y.invalid || undefined}
                aria-required={field.required || undefined}
                onChange={(e) => onChange(e.target.value)}
              />
            );
        }
      }}
    </FieldShell>
  );
}

/**
 * ListEditor — a repeating list whose items are described by `field.item`
 * (any field type, rendered by FieldRenderer — so lists may nest).
 */
function ListEditor({
  field,
  value,
  onChange,
  issues,
  ctx,
  idBase,
}: {
  field: MoldField;
  value: AnswerValue[];
  onChange: (v: AnswerValue) => void;
  issues: readonly SubIssue[];
  ctx: RendererContext;
  idBase: string;
}) {
  const item = field.item;
  const max = field.max_items ?? 50;
  const min = field.min_items ?? 0;
  const noun = (item?.label || 'item').toLowerCase();
  const whole = messages(wholeFieldIssues(issues));
  if (!item) {
    return <p className="bab-help">This list can&apos;t be edited here yet.</p>;
  }
  return (
    <div className="bab-items">
      {whole.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
      {value.map((v, i) => (
        <div key={i} className="bab-item">
          <div className="bab-item-head">
            <span className="bab-item-title">{`${item.label} ${i + 1}`}</span>
            <ItemTools
              index={i}
              count={value.length}
              noun={noun}
              disabled={ctx.readOnly}
              onMove={(f, t) => onChange(moveItem(value, f, t))}
              onRemove={(idx) => onChange(removeItem(value, idx))}
            />
          </div>
          <FieldRenderer
            field={{ ...item, label: item.label }}
            value={v}
            onChange={(nv) => onChange(replaceItem(value, i, nv))}
            issues={issuesAt(issues, i)}
            ctx={ctx}
            idBase={`${idBase}-${i}`}
          />
        </div>
      ))}
      {value.length < min && (
        <p className="bab-help">Add at least {min} {min === 1 ? noun : `${noun}s`}.</p>
      )}
      <button
        type="button"
        className="bab-add"
        disabled={ctx.readOnly || value.length >= max}
        onClick={() => onChange([...value, emptyValue(item)])}
      >
        <Plus size={14} aria-hidden="true" />
        Add {/^[aeiou]/.test(noun) ? 'an' : 'a'} {noun}
      </button>
    </div>
  );
}
