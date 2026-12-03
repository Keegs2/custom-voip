/**
 * HolidaysEditor — a list of closed dates. Type a date and add it, or add
 * the common US public holidays for the next twelve months in one click.
 */
import { useState } from 'react';
import { CalendarPlus, X } from 'lucide-react';
import { localIsoDate } from '../../format';

/** The n-th weekday (0 = Sunday) of a month; n = -1 for the last one. */
function nthWeekday(year: number, month: number, weekday: number, n: number): Date {
  if (n > 0) {
    const first = new Date(year, month, 1);
    const offset = (weekday - first.getDay() + 7) % 7;
    return new Date(year, month, 1 + offset + (n - 1) * 7);
  }
  const last = new Date(year, month + 1, 0);
  const back = (last.getDay() - weekday + 7) % 7;
  return new Date(year, month, last.getDate() - back);
}

function holidaysFor(year: number): { date: string; name: string }[] {
  return [
    { date: localIsoDate(new Date(year, 0, 1)), name: "New Year's Day" },
    { date: localIsoDate(nthWeekday(year, 4, 1, -1)), name: 'Memorial Day' },
    { date: localIsoDate(new Date(year, 6, 4)), name: 'Independence Day' },
    { date: localIsoDate(nthWeekday(year, 8, 1, 1)), name: 'Labor Day' },
    { date: localIsoDate(nthWeekday(year, 10, 4, 4)), name: 'Thanksgiving' },
    { date: localIsoDate(new Date(year, 11, 25)), name: 'Christmas Day' },
  ];
}

/** Common US public holidays from today through the next twelve months. */
function upcomingHolidays(): { date: string; name: string }[] {
  const today = localIsoDate(new Date());
  const year = new Date().getFullYear();
  const end = localIsoDate(new Date(year + 1, new Date().getMonth(), new Date().getDate()));
  return [...holidaysFor(year), ...holidaysFor(year + 1)].filter((h) => h.date >= today && h.date <= end);
}

function fmtDate(iso: string): string {
  const d = new Date(`${iso}T12:00:00`);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' });
}

interface HolidaysEditorProps {
  id: string;
  value: string[];
  onChange: (dates: string[]) => void;
  describedBy?: string;
  disabled?: boolean;
  max?: number | null;
}

export function HolidaysEditor({ id, value, onChange, describedBy, disabled, max }: HolidaysEditorProps) {
  const [pick, setPick] = useState('');
  const sorted = [...new Set(value)].sort();
  const full = max !== null && max !== undefined && sorted.length >= max;

  const add = (dates: string[]) => {
    const next = [...new Set([...sorted, ...dates.filter((d) => /^\d{4}-\d{2}-\d{2}$/.test(d))])].sort();
    onChange(max ? next.slice(0, max) : next);
  };

  return (
    <div className="bab-stack" style={{ gap: 10 }}>
      <div className="bab-row">
        <label className="bab-sr" htmlFor={`${id}-date`}>Closed date</label>
        <input
          id={`${id}-date`}
          type="date"
          className="dl-input bab-input"
          style={{ width: 'auto' }}
          value={pick}
          onChange={(e) => setPick(e.target.value)}
          aria-describedby={describedBy}
          disabled={disabled || full}
        />
        <button
          type="button"
          className="bab-add"
          disabled={disabled || full || !pick}
          onClick={() => {
            add([pick]);
            setPick('');
          }}
        >
          Add date
        </button>
        <button
          type="button"
          className="bab-chipbtn"
          disabled={disabled || full}
          onClick={() => add(upcomingHolidays().map((h) => h.date))}
          title="New Year's Day, Memorial Day, Independence Day, Labor Day, Thanksgiving and Christmas Day"
        >
          <CalendarPlus size={12} aria-hidden="true" style={{ verticalAlign: '-2px', marginRight: 4 }} />
          Add the usual US holidays
        </button>
      </div>
      {sorted.length === 0 ? (
        <p className="bab-help">No closed dates yet. On these dates callers are treated as calling outside opening hours.</p>
      ) : (
        <ul className="bab-chips" aria-label="Closed dates" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {sorted.map((d) => (
            <li key={d} className="bab-chip">
              {fmtDate(d)}
              <button
                type="button"
                aria-label={`Remove ${fmtDate(d)}`}
                disabled={disabled}
                onClick={() => onChange(sorted.filter((x) => x !== d))}
              >
                <X size={12} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
