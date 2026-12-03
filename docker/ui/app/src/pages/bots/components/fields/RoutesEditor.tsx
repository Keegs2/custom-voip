/**
 * RoutesEditor — where the bot may send callers (contract B3 `route`).
 *
 * Each destination has a friendly name, a target (someone on the
 * customer's phone system, picked from their extension directory, or any
 * phone number) and how long to ring. The route id is derived from the
 * name and kept unique across the WHOLE bot (every routes field shares one
 * id space on the server, and `on_call` is reserved); it is shown (and
 * editable) only in developer mode. Names are at most 40 characters.
 * When the name — and so the id — changes, `onRename` lets the form update
 * anything that referred to the old id (the on-call roster).
 */
import { useQuery } from '@tanstack/react-query';
import { Plus } from 'lucide-react';
import type { BotRoute, RouteKind } from '../../../../types/bots';
import { BOT_LIMITS, RESERVED_ROUTE_IDS } from '../../../../types/bots';
import { getDirectory } from '../../../../api/extensions';
import { Select } from '../../../../components/ui/Select';
import { useBotKeys } from '../../hooks';
import { ID_PATTERN, forbiddenIn, slugId, uniqueId } from '../../format';
import type { SubIssue } from '../../issues';
import { issuesAt, issuesKey, messages, wholeFieldIssues } from '../../issues';
import { moveItem, removeItem, replaceItem } from '../../list';
import { IssueLine } from '../states';
import { ItemTools } from './FieldShell';
import { PhoneInput, RingSelect, Segmented } from './controls';

interface RoutesEditorProps {
  id: string;
  value: BotRoute[];
  onChange: (routes: BotRoute[]) => void;
  onRename?: (oldId: string, newId: string) => void;
  issues: readonly SubIssue[];
  customerId: number;
  /** Route ids used by the bot's OTHER routes fields (ids are unique per bot). */
  takenIds?: readonly string[];
  developer: boolean;
  max: number | null;
  disabled?: boolean;
  /** Singular noun for buttons, e.g. "destination" / "person". */
  noun?: string;
}

const KIND_OPTIONS: readonly { value: RouteKind; label: string }[] = [
  { value: 'extension', label: 'Someone on our phone system' },
  { value: 'number', label: 'A phone number' },
];

/** The id a route would get from its label, given every id already in use. */
function autoId(label: string, others: readonly BotRoute[], elsewhere: readonly string[], fallbackIndex: number): string {
  const taken = new Set([...others.map((r) => r.id), ...elsewhere, ...RESERVED_ROUTE_IDS]);
  return uniqueId(slugId(label, `route_${fallbackIndex}`), taken);
}

export function RoutesEditor({
  id,
  value,
  onChange,
  onRename,
  issues,
  customerId,
  takenIds = [],
  developer,
  max,
  disabled,
  noun = 'destination',
}: RoutesEditorProps) {
  const keys = useBotKeys();
  // The extension directory is a UCaaS read; an account without it gets a 403,
  // in which case the extension is simply typed in.
  const directory = useQuery({
    queryKey: keys.directory(customerId),
    queryFn: () => getDirectory(customerId),
    retry: false,
    staleTime: 5 * 60_000,
  });
  const extensions = directory.data ?? [];
  const limit = max ?? 20;

  const add = () => {
    const n = value.length + 1;
    const newId = uniqueId(`route_${n}`, new Set([...value.map((r) => r.id), ...takenIds, ...RESERVED_ROUTE_IDS]));
    onChange([...value, { id: newId, label: '', kind: extensions.length ? 'extension' : 'number', target: '', ring_seconds: 25 }]);
  };

  const setLabel = (i: number, label: string) => {
    const route = value[i];
    const others = value.filter((_, idx) => idx !== i);
    const previousAuto = autoId(route.label, others, takenIds, i + 1);
    // Keep the id tracking the name while it was derived from it.
    const tracks = !developer && (route.id === previousAuto || /^route_\d+$/.test(route.id));
    const nextId = tracks ? autoId(label, others, takenIds, i + 1) : route.id;
    onChange(replaceItem(value, i, { ...route, label, id: nextId }));
    if (nextId !== route.id) onRename?.(route.id, nextId);
  };

  const patch = (i: number, p: Partial<BotRoute>) => onChange(replaceItem(value, i, { ...value[i], ...p }));

  const whole = messages(wholeFieldIssues(issues));

  return (
    <div className="bab-items">
      {whole.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
      {value.length === 0 && (
        <p className="bab-help">Nothing here yet. Add the first {noun} your bot can send callers to.</p>
      )}
      {value.map((route, i) => {
        const itemIssues = issuesAt(issues, i);
        const base = `${id}-${i}`;
        const localLabel = forbiddenIn(route.label);
        const labelMsgs = [...messages(issuesKey(itemIssues, 'label')), ...(localLabel ? [localLabel] : [])];
        const targetMsgs = messages([...issuesKey(itemIssues, 'target'), ...issuesKey(itemIssues, 'kind')]);
        const idMsgs = messages(issuesKey(itemIssues, 'id'));
        const otherMsgs = messages(itemIssues.filter((s) => !/^\.(label|target|kind|id)\b/.test(s.path)));
        const extKnown = extensions.some((e) => e.extension === route.target);
        return (
          // Index key on purpose: the id follows the name while typing, and a
          // key that changed per keystroke would remount the input mid-word.
          <div key={i} className={`bab-item${itemIssues.length ? ' bab-item--invalid' : ''}`}>
            <div className="bab-item-head">
              <span className="bab-item-title">{route.label || `${noun[0].toUpperCase()}${noun.slice(1)} ${i + 1}`}</span>
              <ItemTools
                index={i}
                count={value.length}
                noun={noun}
                disabled={disabled}
                onMove={(f, t) => onChange(moveItem(value, f, t))}
                onRemove={(idx) => onChange(removeItem(value, idx))}
              />
            </div>

            <div className="bab-input-row">
              <div>
                <label className="bab-sublabel" htmlFor={`${base}-label`}>Name callers can ask for</label>
                <input
                  id={`${base}-label`}
                  className="dl-input bab-input"
                  value={route.label}
                  placeholder="Sales, Front desk, Dana…"
                  maxLength={BOT_LIMITS.routeLabel}
                  disabled={disabled}
                  aria-invalid={labelMsgs.length > 0 || undefined}
                  onChange={(e) => setLabel(i, e.target.value)}
                />
                {labelMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
              </div>
              {developer && (
                <div className="bab-shrink" style={{ maxWidth: 200 }}>
                  <label className="bab-sublabel" htmlFor={`${base}-id`}>Route id</label>
                  <input
                    id={`${base}-id`}
                    className="dl-input bab-input bab-mono"
                    value={route.id}
                    maxLength={24}
                    disabled={disabled}
                    aria-invalid={idMsgs.length > 0 || !ID_PATTERN.test(route.id) || undefined}
                    onChange={(e) => {
                      const next = e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, '');
                      patch(i, { id: next });
                    }}
                  />
                  {idMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
                  {!ID_PATTERN.test(route.id) && <IssueLine>Use 1–24 lowercase letters, digits or _.</IssueLine>}
                  {RESERVED_ROUTE_IDS.includes(route.id) && <IssueLine>“{route.id}” is reserved; pick another id.</IssueLine>}
                  {takenIds.includes(route.id) && <IssueLine>Another destination of this bot already uses “{route.id}”.</IssueLine>}
                </div>
              )}
            </div>

            <div>
              <span className="bab-sublabel">Where should the call go?</span>
              <Segmented
                name={`${base}-kind`}
                value={route.kind}
                options={KIND_OPTIONS}
                label={`Where ${route.label || `${noun} ${i + 1}`} rings`}
                disabled={disabled}
                onChange={(kind) => patch(i, { kind, target: '' })}
              />
            </div>

            <div className="bab-input-row">
              <div>
                {route.kind === 'extension' ? (
                  <>
                    <label className="bab-sublabel" htmlFor={`${base}-target`}>Extension</label>
                    {extensions.length > 0 ? (
                      <Select
                        id={`${base}-target`}
                        className="dl-input bab-input"
                        searchable="auto"
                        value={route.target}
                        invalid={targetMsgs.length > 0}
                        disabled={disabled}
                        placeholder="Pick a person or phone…"
                        onChange={(v) => patch(i, { target: v })}
                        options={[
                          ...(route.target && !extKnown
                            ? [{ value: route.target, label: `${route.target} (not in your directory)` }]
                            : []),
                          ...extensions.map((e) => ({
                            value: e.extension,
                            label: `${e.extension} · ${e.display_name || e.user_name || 'Unnamed'}`,
                            keywords: `${e.user_name ?? ''} ${e.display_name ?? ''}`,
                          })),
                        ]}
                      />
                    ) : (
                      <>
                        <input
                          id={`${base}-target`}
                          className="dl-input bab-input bab-mono"
                          value={route.target}
                          inputMode="numeric"
                          placeholder="101"
                          maxLength={10}
                          disabled={disabled}
                          aria-invalid={targetMsgs.length > 0 || undefined}
                          onChange={(e) => patch(i, { target: e.target.value.replace(/\D/g, '') })}
                        />
                        <p className="bab-help">
                          {directory.isLoading
                            ? 'Loading your directory…'
                            : 'Type the extension number (2 to 6 digits). It must be an active extension on your account.'}
                        </p>
                      </>
                    )}
                  </>
                ) : (
                  <>
                    <label className="bab-sublabel" htmlFor={`${base}-target`}>Phone number</label>
                    <PhoneInput
                      id={`${base}-target`}
                      value={route.target}
                      invalid={targetMsgs.length > 0}
                      disabled={disabled}
                      onChange={(v) => patch(i, { target: v })}
                    />
                  </>
                )}
                {targetMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
              </div>
              <div className="bab-shrink" style={{ minWidth: 220 }}>
                <label className="bab-sublabel" htmlFor={`${base}-ring`}>Ring for</label>
                <RingSelect
                  id={`${base}-ring`}
                  value={route.ring_seconds}
                  disabled={disabled}
                  onChange={(ring_seconds) => patch(i, { ring_seconds })}
                />
              </div>
            </div>
            {otherMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
          </div>
        );
      })}
      <button type="button" className="bab-add" onClick={add} disabled={disabled || value.length >= limit}>
        <Plus size={14} aria-hidden="true" />
        Add a {noun}
      </button>
      {value.length >= limit && <p className="bab-help">That&apos;s the most a bot can have ({limit}).</p>}
    </div>
  );
}
