/**
 * Small controls the field editors share: time-zone picker, segmented
 * choice, yes/no, phone input, ring-time picker.
 */
import { useMemo, useState } from 'react';
import { Select, type SelectOption } from '../../../../components/ui/Select';
import { RING_SECONDS, fmtNumber, toE164 } from '../../format';

/* ─── time zones ───────────────────────────────────────────────────────── */

const US_ZONES: readonly [string, string][] = [
  ['America/New_York', 'Eastern (New York)'],
  ['America/Chicago', 'Central (Chicago)'],
  ['America/Denver', 'Mountain (Denver)'],
  ['America/Phoenix', 'Arizona (Phoenix)'],
  ['America/Los_Angeles', 'Pacific (Los Angeles)'],
  ['America/Anchorage', 'Alaska (Anchorage)'],
  ['Pacific/Honolulu', 'Hawaii (Honolulu)'],
  ['America/Puerto_Rico', 'Atlantic (Puerto Rico)'],
];

function allZones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  try {
    return intl.supportedValuesOf ? intl.supportedValuesOf('timeZone') : [];
  } catch {
    return [];
  }
}

export function TimeZoneSelect({
  id,
  value,
  onChange,
  describedBy,
  invalid,
  disabled,
}: {
  id: string;
  value: string;
  onChange: (tz: string) => void;
  describedBy?: string;
  invalid?: boolean;
  disabled?: boolean;
}) {
  const options = useMemo<SelectOption[]>(() => {
    const us = US_ZONES.map(([v, label]) => ({ value: v, label, group: 'United States', keywords: v }));
    const usSet = new Set(US_ZONES.map(([v]) => v));
    const rest = allZones()
      .filter((z) => !usSet.has(z))
      .map((z) => ({ value: z, label: z.replace(/_/g, ' '), group: 'Everywhere else' }));
    const known = new Set([...usSet, ...rest.map((r) => r.value)]);
    const extra = value && !known.has(value) ? [{ value, label: value.replace(/_/g, ' '), group: 'Current' }] : [];
    return [...extra, ...us, ...rest];
  }, [value]);
  return (
    <Select
      id={id}
      className="dl-input bab-input"
      searchable
      value={value}
      onChange={onChange}
      options={options}
      placeholder="Pick a time zone…"
      aria-describedby={describedBy}
      invalid={invalid}
      disabled={disabled}
    />
  );
}

/* ─── segmented radio ──────────────────────────────────────────────────── */

export function Segmented<V extends string>({
  name,
  value,
  options,
  onChange,
  label,
  disabled,
}: {
  name: string;
  value: V | null;
  options: readonly { value: V; label: string }[];
  onChange: (v: V) => void;
  /** Accessible group name when there is no visible legend. */
  label?: string;
  disabled?: boolean;
}) {
  return (
    <div className="bab-seg" role="radiogroup" aria-label={label}>
      {options.map((o) => {
        const on = value === o.value;
        return (
          <label key={o.value} className={`bab-seg-opt${on ? ' bab-seg-opt--on' : ''}`}>
            <input
              type="radio"
              name={name}
              value={o.value}
              checked={on}
              disabled={disabled}
              onChange={() => onChange(o.value)}
            />
            {o.label}
          </label>
        );
      })}
    </div>
  );
}

/* ─── phone ────────────────────────────────────────────────────────────── */

/**
 * A phone number field that is forgiving while typing and tidies up on
 * leaving: "(617) 555-0123" becomes +16175550123 underneath, shown back as
 * +1 (617) 555-0123. A number it can't understand stays as typed with a
 * hint saying what it expects.
 */
export function PhoneInput({
  id,
  value,
  onChange,
  describedBy,
  invalid,
  disabled,
  placeholder = '(617) 555-0123',
  onLocalIssue,
}: {
  id: string;
  value: string;
  onChange: (v: string) => void;
  describedBy?: string;
  invalid?: boolean;
  disabled?: boolean;
  placeholder?: string;
  onLocalIssue?: (issue: string | null) => void;
}) {
  const [text, setText] = useState<string | null>(null);
  const shown = text ?? (value ? fmtNumber(value) || value : '');
  return (
    <input
      id={id}
      type="tel"
      inputMode="tel"
      autoComplete="off"
      className="dl-input bab-input"
      value={shown}
      placeholder={placeholder}
      aria-describedby={describedBy}
      aria-invalid={invalid || undefined}
      disabled={disabled}
      onChange={(e) => {
        setText(e.target.value);
        onChange(e.target.value);
        onLocalIssue?.(null);
      }}
      onBlur={() => {
        if (text === null) return;
        const e164 = toE164(text);
        if (e164) {
          onChange(e164);
          onLocalIssue?.(null);
        } else if (text.trim()) {
          onLocalIssue?.('Enter a 10-digit US number like (617) 555-0123, or an international number starting with +.');
        }
        setText(null);
      }}
    />
  );
}

/* ─── ring time ────────────────────────────────────────────────────────── */

export function RingSelect({
  id,
  value,
  onChange,
  disabled,
}: {
  id: string;
  value: number;
  onChange: (v: number) => void;
  disabled?: boolean;
}) {
  const values = RING_SECONDS.includes(value as (typeof RING_SECONDS)[number]) ? [...RING_SECONDS] : [...RING_SECONDS, value].sort((a, b) => a - b);
  return (
    <Select
      id={id}
      className="dl-input bab-input"
      value={String(value)}
      onChange={(v) => onChange(Number(v))}
      options={values.map((s) => ({ value: String(s), label: `${s} seconds (about ${Math.max(1, Math.round(s / 5))} rings)` }))}
      disabled={disabled}
    />
  );
}
