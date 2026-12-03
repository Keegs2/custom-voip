/**
 * StepDeveloper — the custom bot's "Set it up" (contract B3 `developer`),
 * in four parts: instructions + greeting, routes, details to collect, and
 * behaviour + completion webhook (with the result payload reference).
 * Only developer-mode bots ever render this; guided bots never see it.
 */
import { useState } from 'react';
import { Plus, X } from 'lucide-react';
import type { CollectGroup, DeveloperConfig, ValidationIssue } from '../../../../types/bots';
import type { DeveloperPartId, DraftState } from '../../types';
import { issuesAt, issuesFor, issuesKey, messages } from '../../issues';
import { ID_PATTERN, SYMBOLS_HELP, forbiddenIn, isHttpsUrl, slugId, uniqueId } from '../../format';
import { BOT_LIMITS } from '../../../../types/bots';
import { moveItem, removeItem, replaceItem } from '../../list';
import { defaultDeveloper } from '../../values';
import { FieldShell, ItemTools } from '../fields/FieldShell';
import { RoutesEditor } from '../fields/RoutesEditor';
import { CollectFieldsEditor } from '../fields/CollectFieldsEditor';
import { IssueLine } from '../states';

interface StepDeveloperProps {
  part: DeveloperPartId;
  draft: DraftState;
  issues: readonly ValidationIssue[];
  customerId: number;
  readOnly: boolean;
  update: (patch: Partial<DraftState> | ((prev: DraftState) => Partial<DraftState>)) => void;
  onFieldEdited: (root: string, key: string) => void;
}

const MAX_INSTRUCTIONS = BOT_LIMITS.instructions;
const MAX_GREETING = BOT_LIMITS.greeting;
const MAX_PHRASES = BOT_LIMITS.handOffPhrases;
const MAX_GROUPS = BOT_LIMITS.collectGroups;

const RESULT_SAMPLE = `{
  "call_uuid": "…",
  "bot_id": 12,
  "bot_version": 3,
  "customer_id": 1,
  "direction": "inbound",
  "test": false,
  "caller": "+16175550111",
  "called": "+16175550100",
  "started_at": "2026-12-03T15:04:05Z",
  "ended_at": "2026-12-03T15:05:28Z",
  "talk_seconds": 83,
  "outcome": "routed",            // routed | collected | completed | caller_hangup | fallback
                                  // | failed | no_answer | busy | do_not_call | voicemail
  "routed_to": "sales",           // a route id, or null
  "route_result": "answered",     // answered | no_answer | busy | failed | null
  "caller_mood": "neutral",       // positive | neutral | negative | frustrated
  "collections": [
    { "collect_id": "message", "fields": { "caller_name": "Dana" } }
  ],
  "transcript": [ … ]             // only when "Include the transcript" is on
}`;

function PhraseEditor({
  value,
  onChange,
  disabled,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  disabled: boolean;
}) {
  const [text, setText] = useState('');
  const problem = forbiddenIn(text);
  const add = () => {
    const t = text.trim();
    if (!t || problem || value.includes(t) || value.length >= MAX_PHRASES) return;
    onChange([...value, t]);
    setText('');
  };
  return (
    <div className="bab-stack" style={{ gap: 8 }}>
      <div className="bab-row">
        <label className="bab-sr" htmlFor="bab-dev-phrase">New hand-off phrase</label>
        <input
          id="bab-dev-phrase"
          className="dl-input bab-input"
          style={{ maxWidth: 320 }}
          value={text}
          maxLength={BOT_LIMITS.handOffPhrase}
          placeholder="representative"
          disabled={disabled || value.length >= MAX_PHRASES}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              e.preventDefault();
              add();
            }
          }}
        />
        <button type="button" className="bab-add" disabled={disabled || !text.trim() || Boolean(problem) || value.length >= MAX_PHRASES} onClick={add}>
          <Plus size={14} aria-hidden="true" /> Add
        </button>
        <span className="bab-faint bab-small">{value.length} / {MAX_PHRASES}</span>
      </div>
      {problem && <IssueLine>{problem}</IssueLine>}
      {value.length > 0 && (
        <ul className="bab-chips" aria-label="Hand-off phrases" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {value.map((p) => (
            <li key={p} className="bab-chip">
              {p}
              <button type="button" aria-label={`Remove “${p}”`} disabled={disabled} onClick={() => onChange(value.filter((x) => x !== p))}>
                <X size={12} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function StepDeveloper({ part, draft, issues, customerId, readOnly, update, onFieldEdited }: StepDeveloperProps) {
  const dev = draft.developer ?? defaultDeveloper();
  const set = (patch: Partial<DeveloperConfig>, key: string) => {
    update((prev) => ({ developer: { ...(prev.developer ?? defaultDeveloper()), ...patch } }));
    onFieldEdited('developer', key);
  };
  const sub = (key: string) => issuesFor(issues, 'developer', key);

  if (part === 'instructions') {
    return (
      <div className="bab-fields">
        <div data-field="name">
          <FieldShell
            id="bab-f-name"
            label="Bot name"
            help="Only you see this name."
            required
            issues={issuesFor(issues, 'name', '')}
            counter={{ length: draft.name.length, max: 80 }}
            localIssue={forbiddenIn(draft.name)}
          >
            {(a) => (
              <input
                id="bab-f-name"
                className="dl-input bab-input"
                value={draft.name}
                maxLength={80}
                disabled={readOnly}
                aria-describedby={a.describedBy}
                aria-invalid={a.invalid || undefined}
                onChange={(e) => {
                  update({ name: e.target.value });
                  onFieldEdited('name', '');
                }}
              />
            )}
          </FieldShell>
        </div>
        <div data-field="instructions">
          <FieldShell
            id="bab-f-instructions"
            label="Instructions"
            help={`How the bot should behave: its role, tone, what it may and may not say, when to transfer or collect details. Your instructions always run inside a fixed safety layer; the route and detail ids you define are what the bot can act on. ${SYMBOLS_HELP}`}
            required
            issues={sub('instructions')}
            localIssue={forbiddenIn(dev.instructions, true)}
            counter={{ length: dev.instructions.length, max: MAX_INSTRUCTIONS }}
          >
            {(a) => (
              <textarea
                id="bab-f-instructions"
                className="dl-input bab-input bab-mono"
                rows={14}
                value={dev.instructions}
                maxLength={MAX_INSTRUCTIONS}
                disabled={readOnly}
                aria-describedby={a.describedBy}
                aria-invalid={a.invalid || undefined}
                onChange={(e) => set({ instructions: e.target.value }, 'instructions')}
              />
            )}
          </FieldShell>
        </div>
        <div data-field="greeting">
          <FieldShell
            id="bab-f-greeting"
            label="Greeting"
            help="The first thing callers hear. Leave empty for a standard greeting."
            issues={sub('greeting')}
            localIssue={forbiddenIn(dev.greeting)}
            counter={{ length: dev.greeting.length, max: MAX_GREETING }}
          >
            {(a) => (
              <input
                id="bab-f-greeting"
                className="dl-input bab-input"
                value={dev.greeting}
                maxLength={MAX_GREETING}
                placeholder="Thanks for calling Acme, how can I help?"
                disabled={readOnly}
                aria-describedby={a.describedBy}
                aria-invalid={a.invalid || undefined}
                onChange={(e) => set({ greeting: e.target.value }, 'greeting')}
              />
            )}
          </FieldShell>
        </div>
      </div>
    );
  }

  if (part === 'routes') {
    return (
      <div className="bab-fields" data-field="routes">
        <FieldShell
          id="bab-f-routes"
          label="Routes"
          help="Each route is a fixed destination the bot may transfer to with route_call(route_id). Nothing a caller says can add a destination. Up to 20; ids are 1–24 of a–z, 0–9 and _, and on_call is reserved."
          group
          issues={[]}
        >
          {() => (
            <RoutesEditor
              id="bab-f-routes"
              value={dev.routes}
              onChange={(routes) => set({ routes }, 'routes')}
              issues={sub('routes')}
              customerId={customerId}
              developer
              max={20}
              disabled={readOnly}
              noun="route"
            />
          )}
        </FieldShell>
      </div>
    );
  }

  if (part === 'collect') {
    const groups = dev.collect;
    const groupIssues = sub('collect');
    const setGroups = (collect: CollectGroup[]) => set({ collect }, 'collect');
    return (
      <div className="bab-fields" data-field="collect">
        <p className="bab-help">
          Each group is one save_details(collect_id, fields) action: a set of fields the bot gathers together (for
          example a message, or an order). Up to {MAX_GROUPS} groups of 15 fields.
        </p>
        {messages(groupIssues.filter((s) => !s.path.startsWith('['))).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
        <div className="bab-items">
          {groups.map((g, i) => {
            const gi = issuesAt(groupIssues, i);
            const base = `bab-f-collect-${i}`;
            const others = groups.filter((_, k) => k !== i);
            return (
              <div key={i} className={`bab-item${gi.length ? ' bab-item--invalid' : ''}`}>
                <div className="bab-item-head">
                  <span className="bab-item-title">{g.label || `Group ${i + 1}`}</span>
                  <ItemTools
                    index={i}
                    count={groups.length}
                    noun="group"
                    disabled={readOnly}
                    onMove={(f, t) => setGroups(moveItem(groups, f, t))}
                    onRemove={(idx) => setGroups(removeItem(groups, idx))}
                  />
                </div>
                <div className="bab-input-row">
                  <div>
                    <label className="bab-sublabel" htmlFor={`${base}-label`}>Label</label>
                    <input
                      id={`${base}-label`}
                      className="dl-input bab-input"
                      value={g.label}
                      maxLength={BOT_LIMITS.groupLabel}
                      placeholder="Take a message"
                      disabled={readOnly}
                      onChange={(e) => setGroups(replaceItem(groups, i, { ...g, label: e.target.value }))}
                      onBlur={() => {
                        if (!g.id && g.label) {
                          const id = uniqueId(slugId(g.label, `group_${i + 1}`), new Set(others.map((o) => o.id)));
                          setGroups(replaceItem(groups, i, { ...g, id }));
                        }
                      }}
                    />
                    {messages(issuesKey(gi, 'label')).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
                    {forbiddenIn(g.label) && <IssueLine>{forbiddenIn(g.label)}</IssueLine>}
                  </div>
                  <div className="bab-shrink" style={{ maxWidth: 200 }}>
                    <label className="bab-sublabel" htmlFor={`${base}-id`}>collect_id</label>
                    <input
                      id={`${base}-id`}
                      className="dl-input bab-input bab-mono"
                      value={g.id}
                      maxLength={24}
                      disabled={readOnly}
                      aria-invalid={!ID_PATTERN.test(g.id) || undefined}
                      onChange={(e) =>
                        setGroups(replaceItem(groups, i, { ...g, id: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '') }))
                      }
                    />
                    {messages(issuesKey(gi, 'id')).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
                    {!ID_PATTERN.test(g.id) && <IssueLine>Use 1–24 lowercase letters, digits or _.</IssueLine>}
                  </div>
                </div>
                <CollectFieldsEditor
                  id={`${base}-fields`}
                  value={g.fields}
                  onChange={(fields) => setGroups(replaceItem(groups, i, { ...g, fields }))}
                  issues={issuesKey(gi, 'fields')}
                  developer
                  max={15}
                  disabled={readOnly}
                />
              </div>
            );
          })}
          <button
            type="button"
            className="bab-add"
            disabled={readOnly || groups.length >= MAX_GROUPS}
            onClick={() =>
              setGroups([
                ...groups,
                { id: uniqueId(`group_${groups.length + 1}`, new Set(groups.map((g) => g.id))), label: '', fields: [] },
              ])
            }
          >
            <Plus size={14} aria-hidden="true" /> Add a group
          </button>
        </div>
      </div>
    );
  }

  // part === 'behaviour'
  const urlBad = dev.completion_webhook_url !== null && dev.completion_webhook_url !== '' && !isHttpsUrl(dev.completion_webhook_url);
  return (
    <div className="bab-fields">
      <fieldset className="bab-field" data-field="confirm_before_routing">
        <legend className="bab-label">Behaviour</legend>
        <label className="bab-check">
          <input
            type="checkbox"
            checked={dev.confirm_before_routing}
            disabled={readOnly}
            onChange={(e) => set({ confirm_before_routing: e.target.checked }, 'confirm_before_routing')}
          />
          Confirm with the caller before transferring (the first route_call for a route is held until they agree)
        </label>
        <label className="bab-check" data-field="allow_interrupt">
          <input
            type="checkbox"
            checked={dev.allow_interrupt}
            disabled={readOnly}
            onChange={(e) => set({ allow_interrupt: e.target.checked }, 'allow_interrupt')}
          />
          Let callers interrupt the bot while it is speaking
        </label>
        {messages([...sub('confirm_before_routing'), ...sub('allow_interrupt')]).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
      </fieldset>

      <div data-field="hand_off_phrases">
        <FieldShell
          id="bab-f-phrases"
          label="Hand-off phrases"
          help="Words that mean “get me a person”. Up to 30."
          group
          issues={sub('hand_off_phrases')}
        >
          {() => (
            <PhraseEditor value={dev.hand_off_phrases} disabled={readOnly} onChange={(hand_off_phrases) => set({ hand_off_phrases }, 'hand_off_phrases')} />
          )}
        </FieldShell>
      </div>

      <div data-field="temperature">
        <FieldShell
          id="bab-f-temp"
          label="Temperature"
          help="Leave on the default unless you know you need it. Lower is more predictable."
          issues={sub('temperature')}
        >
          {(a) => (
            <div className="bab-row">
              <label className="bab-check">
                <input
                  type="checkbox"
                  checked={dev.temperature === null}
                  disabled={readOnly}
                  onChange={(e) => set({ temperature: e.target.checked ? null : 0.7 }, 'temperature')}
                />
                Use the default
              </label>
              {dev.temperature !== null && (
                <input
                  id="bab-f-temp"
                  type="number"
                  min={0}
                  max={2}
                  step={0.1}
                  className="dl-input bab-input"
                  style={{ width: 110 }}
                  value={dev.temperature}
                  disabled={readOnly}
                  aria-describedby={a.describedBy}
                  onChange={(e) => {
                    const n = Number(e.target.value);
                    set({ temperature: Number.isFinite(n) ? Math.min(2, Math.max(0, n)) : null }, 'temperature');
                  }}
                />
              )}
            </div>
          )}
        </FieldShell>
      </div>

      <div data-field="completion_webhook_url">
        <FieldShell
          id="bab-f-webhook"
          label="Completion webhook"
          help="After each conversation we POST the result here, signed with your account's existing webhook signing secret in the X-Revup-Signature header. https:// only."
          issues={sub('completion_webhook_url')}
          localIssue={urlBad ? 'Use a full https:// address.' : null}
        >
          {(a) => (
            <input
              id="bab-f-webhook"
              type="url"
              className="dl-input bab-input bab-mono"
              value={dev.completion_webhook_url ?? ''}
              placeholder="https://example.com/hooks/bot-result"
              disabled={readOnly}
              aria-describedby={a.describedBy}
              aria-invalid={a.invalid || undefined}
              onChange={(e) => set({ completion_webhook_url: e.target.value.trim() ? e.target.value.trim() : null }, 'completion_webhook_url')}
            />
          )}
        </FieldShell>
        <label className="bab-check" style={{ marginTop: 10 }}>
          <input
            type="checkbox"
            checked={draft.include_transcript}
            disabled={readOnly}
            onChange={(e) => {
              update({ include_transcript: e.target.checked });
              onFieldEdited('include_transcript', '');
            }}
          />
          Include the transcript in the webhook
        </label>
      </div>

      <details className="bab-item">
        <summary className="bab-strong" style={{ cursor: 'pointer' }}>Result payload reference</summary>
        <p className="bab-help">
          One POST per finished conversation. Test calls carry <code>&quot;test&quot;: true</code> and{' '}
          <code>&quot;bot_version&quot;: 0</code>. Verify the signature before trusting the body.
        </p>
        <pre className="bab-mono bab-small" style={{ whiteSpace: 'pre', overflowX: 'auto', margin: 0, padding: 12, borderRadius: 8, background: 'var(--t-surface-sunken)', color: 'var(--t-text)' }}>
          {RESULT_SAMPLE}
        </pre>
      </details>
    </div>
  );
}
