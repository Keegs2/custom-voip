/**
 * The settings of the block that is selected on the canvas, in plain words.
 * Every control writes straight to the canvas store; the draft saves itself.
 * A problem with a setting (found here as you type, or by the API) is shown
 * under that setting.
 *
 * React #310: every hook is above any early return, in each component.
 */
import { createContext, useContext, useId, useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { Plus, Trash2, X } from 'lucide-react';
import { Select, type SelectOption } from '../../../components/ui/Select';
import type { ConfigForType, NodeConfig } from '../../../flow/model/types';
import { useFlowStore } from '../../../flow/store/flowStore';
import {
  PV_FLOW_DAYS,
  PV_FLOW_LIMITS,
  PV_FLOW_MENU_KEYS,
  type PvFlowDay,
  type PvFlowIssue,
  type PvFlowVoice,
  type PvFlowWindow,
} from '../../../types/pvFlow';
import { phone } from '../format';
import { useNumbers } from '../hooks';
import { usePvLink } from '../scope';
import { BLOCK_WORDS } from './blocks';
import { fieldKey, settingId, textProblem } from './checks';
import { blockTypeOf, canvasHandleOf, normaliseNumber, normalisePrefix } from './graph';

/* ─── Shared pieces ────────────────────────────────────────────────────── */

interface SettingsContextValue {
  /** Problems of the selected block, by setting. */
  problems: ReadonlyMap<string, string[]>;
  readOnly: boolean;
}

const SettingsContext = createContext<SettingsContextValue>({ problems: new Map(), readOnly: false });

function Problems({ field }: { field: string }) {
  const { problems } = useContext(SettingsContext);
  const messages = problems.get(field) ?? [];
  if (messages.length === 0) return null;
  return (
    <div className="pvf-setting-problems" role="alert">
      {messages.map((message) => (
        <p key={message} className="pv-field-error">{message}</p>
      ))}
    </div>
  );
}

function Setting({ field, label, help, children }: { field: string; label: string; help?: ReactNode; children: ReactNode }) {
  return (
    <div className="pv-field">
      <label className="dl-flabel" htmlFor={settingId(field)}>{label}</label>
      {children}
      <Problems field={field} />
      {help !== undefined && <p className="dl-help">{help}</p>}
    </div>
  );
}

interface TextSettingProps {
  field: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  help?: ReactNode;
  placeholder?: string;
  /** Rows of a multi-line box; a single line when left out. */
  rows?: number;
  maxLength: number;
  mono?: boolean;
}

function TextSetting({ field, label, value, onChange, help, placeholder, rows, maxLength, mono = false }: TextSettingProps) {
  const { problems, readOnly } = useContext(SettingsContext);
  const invalid = (problems.get(field) ?? []).length > 0;
  const shared = {
    id: settingId(field),
    className: `dl-input${mono ? ' dl-input-mono' : ''}${rows === undefined ? '' : ' pvf-textarea'}`,
    value,
    placeholder,
    maxLength,
    disabled: readOnly,
    'aria-invalid': invalid,
    spellCheck: !mono,
  };
  return (
    <Setting field={field} label={label} help={help}>
      {rows === undefined ? (
        <input {...shared} type="text" autoComplete="off" onChange={(event) => onChange(event.target.value)} />
      ) : (
        <>
          <textarea {...shared} rows={rows} onChange={(event) => onChange(event.target.value)} />
          <span className="pvf-count" aria-hidden="true">
            {value.length} / {maxLength}
          </span>
        </>
      )}
    </Setting>
  );
}

interface NumberSettingProps {
  field: string;
  label: string;
  value: number;
  onChange: (value: number) => void;
  range: { min: number; max: number };
  unit: string;
  help?: ReactNode;
}

/** A whole number. What is typed is kept as typed until it is a number. */
function NumberSetting({ field, label, value, onChange, range, unit, help }: NumberSettingProps) {
  const { problems, readOnly } = useContext(SettingsContext);
  const [typed, setTyped] = useState<string | null>(null);
  const invalid = (problems.get(field) ?? []).length > 0;
  return (
    <Setting field={field} label={label} help={help ?? `From ${range.min} to ${range.max} ${unit}.`}>
      <span className="pvf-number">
        <input
          id={settingId(field)}
          className="dl-input"
          type="number"
          inputMode="numeric"
          min={range.min}
          max={range.max}
          step={1}
          disabled={readOnly}
          aria-invalid={invalid}
          value={typed ?? String(value)}
          onChange={(event) => {
            setTyped(event.target.value);
            const parsed = Number(event.target.value);
            if (event.target.value.trim() !== '' && Number.isFinite(parsed)) onChange(Math.round(parsed));
          }}
          onBlur={() => setTyped(null)}
        />
        <span className="pvf-number-unit">{unit}</span>
      </span>
    </Setting>
  );
}

const VOICE_OPTIONS: SelectOption<PvFlowVoice>[] = [
  { value: 'default', label: 'Standard voice' },
  { value: 'female', label: 'Woman’s voice' },
  { value: 'male', label: 'Man’s voice' },
];

function VoiceSetting({ value, onChange }: { value: string | undefined; onChange: (voice: PvFlowVoice) => void }) {
  const { readOnly } = useContext(SettingsContext);
  const current = VOICE_OPTIONS.some((option) => option.value === value) ? (value as PvFlowVoice) : 'default';
  return (
    <Setting field="voice" label="Voice">
      <Select id={settingId('voice')} className="dl-input" value={current} onChange={onChange} options={VOICE_OPTIONS} disabled={readOnly} />
    </Setting>
  );
}

const METHOD_OPTIONS: SelectOption<'POST' | 'GET'>[] = [
  { value: 'POST', label: 'POST', hint: 'Call details in the request body' },
  { value: 'GET', label: 'GET', hint: 'Call details in the address' },
];

function MethodSetting({ value, onChange }: { value: 'POST' | 'GET'; onChange: (method: 'POST' | 'GET') => void }) {
  const { readOnly } = useContext(SettingsContext);
  return (
    <Setting field="method" label="How it is asked">
      <Select id={settingId('method')} className="dl-input" value={value} onChange={onChange} options={METHOD_OPTIONS} disabled={readOnly} />
    </Setting>
  );
}

interface NumberListProps {
  field: string;
  label: string;
  values: string[];
  onChange: (values: string[]) => void;
  max: number;
  placeholder: string;
  addLabel: string;
  normalise: (value: string) => string;
  help: ReactNode;
}

/** A list of phone numbers (or prefixes), one per line, tidied when a line is left. */
function NumberList({ field, label, values, onChange, max, placeholder, addLabel, normalise, help }: NumberListProps) {
  const { problems, readOnly } = useContext(SettingsContext);
  const rows = values.length === 0 ? [''] : values;
  const invalid = (problems.get(field) ?? []).length > 0;
  const set = (index: number, value: string): void => onChange(rows.map((row, at) => (at === index ? value : row)));

  return (
    <div className="pv-field" role="group" aria-label={label}>
      <span className="dl-flabel">{label}</span>
      <ul className="pvf-rows">
        {rows.map((row, index) => (
          <li key={index} className="pvf-row">
            <input
              id={index === 0 ? settingId(field) : undefined}
              className="dl-input"
              type="tel"
              inputMode="tel"
              autoComplete="off"
              aria-label={`${label} ${index + 1}`}
              aria-invalid={invalid && row.trim() !== '' ? true : undefined}
              placeholder={placeholder}
              disabled={readOnly}
              value={row}
              onChange={(event) => set(index, event.target.value)}
              onBlur={() => {
                if (normalise(row) !== row) set(index, normalise(row));
              }}
            />
            {rows.length > 1 && !readOnly && (
              <button type="button" className="pvf-icon-btn" aria-label={`Remove ${label.toLowerCase()} ${index + 1}`} onClick={() => onChange(rows.filter((_, at) => at !== index))}>
                <X size={14} aria-hidden="true" />
              </button>
            )}
          </li>
        ))}
      </ul>
      {!readOnly && rows.length < max && (
        <button type="button" className="pvf-add" onClick={() => onChange([...rows, ''])}>
          <Plus size={13} aria-hidden="true" />
          {addLabel}
        </button>
      )}
      <Problems field={field} />
      <p className="dl-help">{help}</p>
    </div>
  );
}

/* ─── Business hours ───────────────────────────────────────────────────── */

const DAY_LETTER: Record<PvFlowDay, string> = { mon: 'Mon', tue: 'Tue', wed: 'Wed', thu: 'Thu', fri: 'Fri', sat: 'Sat', sun: 'Sun' };
const DAY_NAME: Record<PvFlowDay, string> = {
  mon: 'Monday',
  tue: 'Tuesday',
  wed: 'Wednesday',
  thu: 'Thursday',
  fri: 'Friday',
  sat: 'Saturday',
  sun: 'Sunday',
};

const FALLBACK_ZONES = [
  'America/New_York',
  'America/Chicago',
  'America/Denver',
  'America/Phoenix',
  'America/Los_Angeles',
  'America/Anchorage',
  'Pacific/Honolulu',
  'UTC',
];

function timeZones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  try {
    const zones = intl.supportedValuesOf ? intl.supportedValuesOf('timeZone') : [];
    return zones.length > 0 ? zones : FALLBACK_ZONES;
  } catch {
    return FALLBACK_ZONES;
  }
}

function HoursSettings({ config, patch }: { config: ConfigForType<'schedule'>; patch: (change: Partial<NodeConfig>) => void }) {
  const { readOnly } = useContext(SettingsContext);
  const zoneOptions = useMemo<SelectOption[]>(() => {
    const zones = timeZones();
    const all = config.tz !== '' && !zones.includes(config.tz) ? [config.tz, ...zones] : zones;
    return all.map((zone) => ({ value: zone, label: zone.replace(/_/g, ' '), keywords: zone }));
  }, [config.tz]);
  const windows: PvFlowWindow[] = (config.windows ?? [{ days: config.days, start: config.start, end: config.end }]).map((window) => ({
    days: PV_FLOW_DAYS.filter((day) => window.days.includes(day)),
    start: window.start,
    end: window.end,
  }));

  const write = (next: PvFlowWindow[]): void => {
    const first = next[0];
    patch(first === undefined ? { windows: next } : { windows: next, days: first.days, start: first.start, end: first.end });
  };
  const change = (index: number, part: Partial<PvFlowWindow>): void => write(windows.map((window, at) => (at === index ? { ...window, ...part } : window)));

  return (
    <>
      <Setting field="tz" label="Time zone" help="The hours below are in this time zone, whatever time zone the caller is in.">
        <Select
          id={settingId('tz')}
          className="dl-input"
          value={config.tz}
          onChange={(tz) => patch({ tz })}
          options={zoneOptions}
          placeholder="Choose a time zone"
          searchable
          searchPlaceholder="Search time zones…"
          disabled={readOnly}
        />
      </Setting>

      <div className="pv-field" role="group" aria-label="Opening hours">
        <span className="dl-flabel" id={settingId('windows')} tabIndex={-1}>Opening hours</span>
        <ul className="pvf-windows">
          {windows.map((window, index) => (
            <li key={index} className="pvf-window">
              <div className="pvf-days" role="group" aria-label={`Days of opening hours ${index + 1}`}>
                {PV_FLOW_DAYS.map((day) => {
                  const on = window.days.includes(day);
                  return (
                    <button
                      key={day}
                      type="button"
                      className={`pvf-day${on ? ' pvf-day--on' : ''}`}
                      aria-pressed={on}
                      aria-label={DAY_NAME[day]}
                      disabled={readOnly}
                      onClick={() => change(index, { days: PV_FLOW_DAYS.filter((each) => (each === day ? !on : window.days.includes(each))) })}
                    >
                      {DAY_LETTER[day]}
                    </button>
                  );
                })}
              </div>
              <div className="pvf-times">
                <input
                  className="dl-input"
                  type="time"
                  aria-label={`Opens, opening hours ${index + 1}`}
                  disabled={readOnly}
                  value={window.start}
                  onChange={(event) => change(index, { start: event.target.value })}
                />
                <span aria-hidden="true">to</span>
                <input
                  className="dl-input"
                  type="time"
                  aria-label={`Closes, opening hours ${index + 1}`}
                  disabled={readOnly}
                  value={window.end}
                  onChange={(event) => change(index, { end: event.target.value })}
                />
                {windows.length > 1 && !readOnly && (
                  <button type="button" className="pvf-icon-btn" aria-label={`Remove opening hours ${index + 1}`} onClick={() => write(windows.filter((_, at) => at !== index))}>
                    <X size={14} aria-hidden="true" />
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
        {!readOnly && windows.length < PV_FLOW_LIMITS.windows.max && (
          <button
            type="button"
            className="pvf-add"
            onClick={() => write([...windows, { days: ['sat'], start: '10:00', end: '14:00' }])}
          >
            <Plus size={13} aria-hidden="true" />
            Add more hours
          </button>
        )}
        <Problems field="windows" />
        <p className="dl-help">
          During these hours the call leaves by <strong>Open</strong>; at any other time it leaves by <strong>Closed</strong>.
          Add another line for days with different hours.
        </p>
      </div>
    </>
  );
}

/* ─── Forward the call ─────────────────────────────────────────────────── */

const CALLED_NUMBER = 'called';

function ForwardSettings({ config, patch }: { config: ConfigForType<'ringGroup'>; patch: (change: Partial<NodeConfig>) => void }) {
  const id = useId();
  const { readOnly } = useContext(SettingsContext);
  const numbers = useNumbers();
  const link = usePvLink();
  const callerId = config.callerId ?? null;

  const callerOptions = useMemo<SelectOption[]>(() => {
    const own = (numbers.data ?? []).map((number) => ({ value: number.did, label: phone(number.did), keywords: number.did }));
    const options: SelectOption[] = [
      { value: CALLED_NUMBER, label: 'The number that was called', hint: 'Your number the call is on' },
      ...own,
    ];
    if (callerId !== null && !own.some((option) => option.value === callerId)) {
      options.push({ value: callerId, label: phone(callerId), hint: 'Not one of your numbers any more', keywords: callerId });
    }
    return options;
  }, [numbers.data, callerId]);

  return (
    <>
      <NumberList
        field="numbers"
        label="Phone number to ring"
        values={config.legs.map((leg) => leg.to)}
        onChange={(values) => patch({ legs: values.map((to) => ({ to })) })}
        max={PV_FLOW_LIMITS.forwardNumbers.max}
        placeholder="+1 617 555 0100"
        addLabel="Add another number"
        normalise={normaliseNumber}
        help={`Up to ${PV_FLOW_LIMITS.forwardNumbers.max} numbers, each with its area code. Emergency numbers cannot be dialled.`}
      />

      <fieldset className="pv-checks" disabled={readOnly}>
        <legend className="dl-flabel" id={settingId('ring')} tabIndex={-1}>With more than one number</legend>
        <label className="pv-check pv-check--block">
          <input type="radio" name={`${id}-ring`} checked={config.strategy !== 'sequential'} onChange={() => patch({ strategy: 'parallel' })} />
          <span>
            <strong>Ring all at once.</strong> The first to answer gets the call; the others stop ringing.
          </span>
        </label>
        <label className="pv-check pv-check--block">
          <input type="radio" name={`${id}-ring`} checked={config.strategy === 'sequential'} onChange={() => patch({ strategy: 'sequential' })} />
          <span>
            <strong>Ring in order.</strong> Each number is tried in turn, from the top.
          </span>
        </label>
        <Problems field="ring" />
      </fieldset>

      <NumberSetting
        field="timeout"
        label="Seconds to ring"
        value={config.ringTimeout}
        onChange={(ringTimeout) => patch({ ringTimeout })}
        range={PV_FLOW_LIMITS.forwardTimeout}
        unit="seconds"
        help={`How long to ring before giving up, from ${PV_FLOW_LIMITS.forwardTimeout.min} to ${PV_FLOW_LIMITS.forwardTimeout.max} seconds.`}
      />

      <Setting
        field="caller_id"
        label="Caller ID shown"
        help={
          <>
            What the person you forward to sees. Pick one of your own numbers, or leave it as the number the call is
            on. <Link to={link('/numbers')} className="pv-link" target="_blank" rel="noreferrer">Your numbers</Link>
          </>
        }
      >
        <Select
          id={settingId('caller_id')}
          className="dl-input"
          value={callerId ?? CALLED_NUMBER}
          onChange={(value) => patch({ callerId: value === CALLED_NUMBER ? null : value })}
          options={callerOptions}
          loading={numbers.isPending}
          disabled={readOnly}
        />
      </Setting>

      <fieldset className="pv-checks" disabled={readOnly}>
        <legend className="pv-sr">Recording</legend>
        <label className="pv-check pv-check--block">
          <input id={settingId('record')} type="checkbox" checked={config.record === true} onChange={(event) => patch({ record: event.target.checked })} />
          <span>
            <strong>Record this call.</strong> The recording appears under Recordings when the call ends.
          </span>
        </label>
        {config.record === true && (
          <label className="pv-check pv-check--block pvf-nested">
            <input
              id={settingId('announce_recording')}
              type="checkbox"
              checked={config.announceRecording !== false}
              onChange={(event) => patch({ announceRecording: event.target.checked })}
            />
            <span>
              <strong>Tell the caller the call may be recorded.</strong> They hear “This call may be recorded.” before
              anything rings. Whether you must tell people depends on where you and they are; leave this on unless you
              tell them another way.
            </span>
          </label>
        )}
        <Problems field="record" />
        <Problems field="announce_recording" />
      </fieldset>

      <ul className="pvf-facts">
        <li>A forwarded call is billed as a call your account places.</li>
        <li>When the person who answered hangs up, the flow ends.</li>
        <li>
          If nobody answers, the line is busy or the call cannot be completed, the call carries on from{' '}
          <strong>If nobody answers</strong>. Left unconnected, the call ends.
        </li>
      </ul>
    </>
  );
}

/* ─── Ask for a key press ──────────────────────────────────────────────── */

function MenuSettings({ nodeId, config, patch }: { nodeId: string; config: ConfigForType<'menu'>; patch: (change: Partial<NodeConfig>) => void }) {
  const { readOnly } = useContext(SettingsContext);

  const toggle = (key: string): void => {
    const on = config.digits.includes(key);
    if (on) {
      // A key that is switched off loses its connection.
      const handle = canvasHandleOf('menu', key);
      const { edges } = useFlowStore.getState();
      useFlowStore.setState({ edges: edges.filter((edge) => !(edge.source === nodeId && edge.sourceHandle === handle)) });
    }
    patch({ digits: PV_FLOW_MENU_KEYS.filter((each) => (each === key ? !on : config.digits.includes(each))) });
  };

  return (
    <>
      <TextSetting
        field="prompt"
        label="What to ask"
        value={config.prompt ?? ''}
        onChange={(prompt) => patch({ prompt })}
        rows={4}
        maxLength={PV_FLOW_LIMITS.text}
        placeholder="For sales, press 1. For support, press 2."
        help="Spoken to the caller. They can press a key while it is still being spoken."
      />
      <VoiceSetting value={config.voice} onChange={(voice) => patch({ voice })} />

      <div className="pv-field" role="group" aria-label="Keys the caller can press">
        <span className="dl-flabel">Keys the caller can press</span>
        <div className="pvf-keys">
          {PV_FLOW_MENU_KEYS.map((key) => {
            const on = config.digits.includes(key);
            return (
              <button key={key} type="button" className={`pvf-key${on ? ' pvf-key--on' : ''}`} aria-pressed={on} aria-label={`Key ${key}`} disabled={readOnly} onClick={() => toggle(key)}>
                {key}
              </button>
            );
          })}
        </div>
        <p className="dl-help">
          Each key you switch on gets a dot on the block: drag from it to what should happen next. A key with nothing
          connected counts as <strong>Any other key</strong>, and is not kept when you come back to the flow.
        </p>
      </div>

      <NumberSetting
        field="timeout"
        label="Seconds to wait for a key"
        value={config.timeout}
        onChange={(timeout) => patch({ timeout })}
        range={PV_FLOW_LIMITS.menuTimeout}
        unit="seconds"
      />
      <NumberSetting
        field="repeat"
        label="Times to repeat the question"
        value={config.repeat ?? PV_FLOW_LIMITS.menuRepeat.initial}
        onChange={(repeat) => patch({ repeat })}
        range={PV_FLOW_LIMITS.menuRepeat}
        unit="times"
        help="When no key is pressed and “No key pressed” is not connected (or another key and “Any other key” is not connected), the question is asked again, up to this many times in a row. Then the call ends."
      />
    </>
  );
}

/* ─── The panel ────────────────────────────────────────────────────────── */

function Fields({ nodeId, config, patch }: { nodeId: string; config: NodeConfig; patch: (change: Partial<NodeConfig>) => void }) {
  const limits = PV_FLOW_LIMITS;
  switch (config.type) {
    case 'entry':
      return (
        <p className="pv-text">
          This is where every call begins: a call to a number that uses this flow, or a call you place with it once
          it is answered. Drag from the dot under it to the first block.
        </p>
      );
    case 'say':
      return (
        <>
          <TextSetting
            field="text"
            label="What to say"
            value={config.text}
            onChange={(text) => patch({ text })}
            rows={5}
            maxLength={limits.text}
            placeholder="Thanks for calling."
            help="Read to the caller in a computer voice."
          />
          <VoiceSetting value={config.voice} onChange={(voice) => patch({ voice })} />
        </>
      );
    case 'play':
      return (
        <TextSetting
          field="url"
          label="Address of the audio file"
          value={config.url}
          onChange={(url) => patch({ url })}
          maxLength={limits.url}
          placeholder="https://example.com/greeting.mp3"
          mono
          help="A sound file (MP3 or WAV) at a public web address that starts with https://."
        />
      );
    case 'pause':
      return (
        <NumberSetting field="seconds" label="How long to wait" value={config.seconds} onChange={(seconds) => patch({ seconds })} range={limits.pause} unit="seconds" />
      );
    case 'menu':
      return <MenuSettings nodeId={nodeId} config={config} patch={patch} />;
    case 'schedule':
      return <HoursSettings config={config} patch={patch} />;
    case 'condition':
      return (
        <NumberList
          field="numbers"
          label="Number or prefix"
          values={config.numbers ?? []}
          onChange={(numbers) => patch({ numbers })}
          max={limits.callerNumbers.max}
          placeholder="+1 617 555 0100 or +1617"
          addLabel="Add another"
          normalise={normalisePrefix}
          help={
            <>
              A full number with its country code, or the start of one to match many: <span className="pv-mono">+1617</span> matches
              every number that begins that way. Calls from a number on the list leave by <strong>On the list</strong>; the
              rest by <strong>Anyone else</strong>. On a call you place, the number you called is what is checked.
            </>
          }
        />
      );
    case 'ringGroup':
      return <ForwardSettings config={config} patch={patch} />;
    case 'record':
      return (
        <>
          <TextSetting
            field="prompt"
            label="What to say first (optional)"
            value={config.prompt ?? ''}
            onChange={(prompt) => patch({ prompt })}
            rows={4}
            maxLength={limits.text}
            placeholder="Please leave a message after the beep."
            help="Spoken before the beep. Leave it empty to go straight to the beep."
          />
          <VoiceSetting value={config.voice} onChange={(voice) => patch({ voice })} />
          <NumberSetting
            field="max_seconds"
            label="Longest message"
            value={config.maxLength ?? limits.messageSeconds.initial}
            onChange={(maxLength) => patch({ maxLength })}
            range={limits.messageSeconds}
            unit="seconds"
          />
          <ul className="pvf-facts">
            <li>The caller hears a beep, speaks, and can press # to finish. Recording also stops after five seconds of silence, or when they hang up.</li>
            <li>Messages appear under Recordings.</li>
          </ul>
        </>
      );
    case 'redirect':
      return (
        <>
          <TextSetting
            field="url"
            label="Address of your server"
            value={config.url}
            onChange={(url) => patch({ url })}
            maxLength={limits.url}
            placeholder="https://your-app.example.com/voice"
            mono
            help="A public web address that starts with https://. It is asked what to do next, the same way as a number that uses your own server."
          />
          <MethodSetting value={config.method === 'GET' ? 'GET' : 'POST'} onChange={(method) => patch({ method })} />
          <ul className="pvf-facts">
            <li>From here on your server decides everything. The call does not come back to this flow.</li>
          </ul>
        </>
      );
    case 'hangup':
      return <p className="pv-text">The call ends here. There is nothing to set.</p>;
    default:
      return null;
  }
}


interface BlockSettingsProps {
  /** Every problem on screen; the ones on the selected block are shown on their settings. */
  issues: PvFlowIssue[];
  readOnly: boolean;
}

export function BlockSettings({ issues, readOnly }: BlockSettingsProps) {
  // ALL hooks unconditionally at the top (React #310).
  const selectedId = useFlowStore((state) => state.selectedId);
  const node = useFlowStore((state) => state.nodes.find((each) => each.id === state.selectedId));
  const updateNodeConfig = useFlowStore((state) => state.updateNodeConfig);
  const updateNodeLabel = useFlowStore((state) => state.updateNodeLabel);
  const removeNode = useFlowStore((state) => state.removeNode);

  const context = useMemo<SettingsContextValue>(() => {
    const problems = new Map<string, string[]>();
    for (const issue of issues) {
      if (issue.nodeId !== selectedId) continue;
      const key = fieldKey(issue.field) ?? '';
      const held = problems.get(key) ?? [];
      if (!held.includes(issue.message)) problems.set(key, [...held, issue.message]);
    }
    return { problems, readOnly };
  }, [issues, selectedId, readOnly]);

  const type = blockTypeOf(node?.type);
  if (node === undefined || type === null) {
    return (
      <section className="pvf-settings" aria-label="Block settings">
        <h2 className="pvf-side-title">Settings</h2>
        <p className="pvf-side-help">
          Select a block to set what it does. To connect two blocks, drag from a dot on one to the other. To remove a
          block or a connection, select it and press Delete.
        </p>
      </section>
    );
  }

  const words = BLOCK_WORDS[type];
  const label = node.data.label ?? '';
  const labelProblem = textProblem(label);
  const general = context.problems.get('') ?? [];

  return (
    <SettingsContext value={context}>
      {/* Keyed by block: what is being typed in one block never shows in another. */}
      <section key={node.id} className="pvf-settings" aria-label={`Settings of ${words.title}`}>
        <h2 className="pvf-side-title">{words.title}</h2>
        <p className="pvf-side-help">{words.blurb}</p>

        {general.length > 0 && (
          <div className="pvf-setting-problems" role="alert">
            {general.map((message) => (
              <p key={message} className="pv-field-error">{message}</p>
            ))}
          </div>
        )}

        <div className="pv-fields">
          <Fields nodeId={node.id} config={node.data.config} patch={(change) => updateNodeConfig(node.id, change)} />

          {type !== 'start' && (
            <div className="pv-field">
              <label className="dl-flabel" htmlFor={settingId('label')}>Name on the canvas (optional)</label>
              <input
                id={settingId('label')}
                className="dl-input"
                type="text"
                autoComplete="off"
                maxLength={PV_FLOW_LIMITS.label}
                placeholder={words.title}
                disabled={readOnly}
                aria-invalid={labelProblem !== null}
                value={label}
                onChange={(event) => updateNodeLabel(node.id, event.target.value)}
              />
              <Problems field="label" />
              <p className="dl-help">Your own name for this block, for example “Sales line”. Callers never hear it.</p>
            </div>
          )}

          {type !== 'start' && !readOnly && (
            <button type="button" className="pvf-remove" onClick={() => removeNode(node.id)}>
              <Trash2 size={13} aria-hidden="true" />
              Remove this block
            </button>
          )}
        </div>
      </section>
    </SettingsContext>
  );
}
