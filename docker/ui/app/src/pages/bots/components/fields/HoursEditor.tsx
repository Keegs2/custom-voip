/**
 * HoursEditor — weekly opening hours (contract B3 `hours`): ONE value holding
 * the time zone, the weekly rows and the closed dates.
 *
 * Server rules mirrored here (services/bots/validation.py `check_hours`):
 * closing must be after opening on the same day (no overnight rows), rows of
 * one day may not overlap, at most 21 rows, and a close of "24:00" means
 * midnight. A time box can't show 24:00, so closing at 12:00 AM is stored as
 * "24:00" and shown back as 12:00 AM.
 */
import { Plus, X } from 'lucide-react';
import type { HoursValue, IsoDay, WeeklyHours } from '../../../../types/bots';
import { BOT_LIMITS } from '../../../../types/bots';
import { DAYS } from '../../format';
import { IssueLine } from '../states';
import { HolidaysEditor } from './HolidaysEditor';
import { TimeZoneSelect } from './controls';

const MIDNIGHT = '24:00';

/** The close time as the time box shows it. */
const shownClose = (close: string) => (close === MIDNIGHT ? '00:00' : close);
/** A close time picked in the time box: 12:00 AM means midnight at the end of the day. */
const storedClose = (picked: string) => (picked === '00:00' ? MIDNIGHT : picked);

/** Problems with one day's rows, by row index. */
function rowProblems(rows: readonly WeeklyHours[]): Map<number, string> {
  const out = new Map<number, string>();
  rows.forEach((r, i) => {
    if (r.open && r.close && r.close <= r.open) out.set(i, 'Closing time must be after opening time. To stay open past midnight, close at 12:00 AM and open again the next day.');
  });
  const ordered = rows.map((r, i) => ({ ...r, i })).sort((a, b) => a.open.localeCompare(b.open));
  for (let k = 1; k < ordered.length; k += 1) {
    if (ordered[k].open < ordered[k - 1].close && !out.has(ordered[k].i)) {
      out.set(ordered[k].i, 'These hours overlap the other hours for this day.');
    }
  }
  return out;
}

interface HoursEditorProps {
  id: string;
  value: HoursValue;
  onChange: (v: HoursValue) => void;
  describedBy?: string;
  invalid?: boolean;
  disabled?: boolean;
}

const range = (days: IsoDay[], open: string, close: string): WeeklyHours[] =>
  days.map((day) => ({ day, open, close }));

const PRESETS: { label: string; make: () => WeeklyHours[] }[] = [
  { label: 'Weekdays 9 to 5', make: () => range([1, 2, 3, 4, 5], '09:00', '17:00') },
  { label: 'Weekdays 8 to 6', make: () => range([1, 2, 3, 4, 5], '08:00', '18:00') },
  {
    label: 'Weekdays + Saturday morning',
    make: () => [...range([1, 2, 3, 4, 5], '09:00', '17:00'), ...range([6], '09:00', '12:00')],
  },
  { label: 'Every day 8 to 8', make: () => range([1, 2, 3, 4, 5, 6, 7], '08:00', '20:00') },
  { label: 'Open around the clock', make: () => range([1, 2, 3, 4, 5, 6, 7], '00:00', MIDNIGHT) },
];

export function HoursEditor({ id, value, onChange, describedBy, invalid, disabled }: HoursEditorProps) {
  const setWeekly = (weekly: WeeklyHours[]) =>
    onChange({ ...value, weekly: [...weekly].sort((a, b) => a.day - b.day || a.open.localeCompare(b.open)) });

  const rowsFor = (day: IsoDay) => value.weekly.filter((r) => r.day === day);
  const others = (day: IsoDay) => value.weekly.filter((r) => r.day !== day);

  const toggleDay = (day: IsoDay, open: boolean) => {
    if (open) {
      const template = value.weekly.find((r) => r.day !== day);
      setWeekly([...value.weekly, { day, open: template?.open ?? '09:00', close: template?.close ?? '17:00' }]);
    } else {
      setWeekly(others(day));
    }
  };

  const updateRange = (day: IsoDay, i: number, patch: Partial<WeeklyHours>) => {
    const rows = rowsFor(day).map((r, idx) => (idx === i ? { ...r, ...patch } : r));
    setWeekly([...others(day), ...rows]);
  };

  const removeRange = (day: IsoDay, i: number) => setWeekly([...others(day), ...rowsFor(day).filter((_, idx) => idx !== i)]);

  const addRange = (day: IsoDay) => {
    const rows = rowsFor(day);
    const last = rows[rows.length - 1];
    const open = last?.close && last.close !== MIDNIGHT ? last.close : '13:00';
    setWeekly([...value.weekly, { day, open, close: open < '17:00' ? '17:00' : MIDNIGHT }]);
  };
  const full = value.weekly.length >= BOT_LIMITS.weeklyRows;

  const copyMondayToWeekdays = () => {
    const monday = rowsFor(1);
    const kept = value.weekly.filter((r) => r.day > 5);
    const copies = ([1, 2, 3, 4, 5] as IsoDay[]).flatMap((day) => monday.map((r) => ({ ...r, day })));
    setWeekly([...kept, ...copies]);
  };

  return (
    <div className="bab-stack" style={{ gap: 14 }}>
      <div className="bab-input-row">
        <div>
          <label className="bab-sublabel" htmlFor={`${id}-tz`}>Time zone</label>
          <TimeZoneSelect
            id={`${id}-tz`}
            value={value.time_zone}
            onChange={(tz) => onChange({ ...value, time_zone: tz })}
            describedBy={describedBy}
            invalid={invalid}
            disabled={disabled}
          />
        </div>
      </div>

      <div>
        <span className="bab-sublabel" id={`${id}-presets`}>Quick start</span>
        <div className="bab-presets" role="group" aria-labelledby={`${id}-presets`}>
          {PRESETS.map((p) => (
            <button key={p.label} type="button" className="bab-chipbtn" disabled={disabled} onClick={() => setWeekly(p.make())}>
              {p.label}
            </button>
          ))}
          <button
            type="button"
            className="bab-chipbtn"
            disabled={disabled || rowsFor(1).length === 0}
            onClick={copyMondayToWeekdays}
            title={rowsFor(1).length === 0 ? 'Open Monday first' : undefined}
          >
            Copy Monday to Tue–Fri
          </button>
        </div>
      </div>

      <div className="bab-hours">
        {DAYS.map(({ day, long }) => {
          const rows = rowsFor(day);
          const open = rows.length > 0;
          const problems = rowProblems(rows);
          return (
            <div key={day} className="bab-hours-row">
              <label className="bab-check">
                <input
                  type="checkbox"
                  checked={open}
                  disabled={disabled || (!open && full)}
                  onChange={(e) => toggleDay(day, e.target.checked)}
                />
                {long}
              </label>
              {open ? (
                <div className="bab-ranges">
                  {rows.map((r, i) => (
                    <div key={`${day}-${i}`} className="bab-range">
                      <label className="bab-sr" htmlFor={`${id}-${day}-${i}-o`}>{`${long} opens at`}</label>
                      <input
                        id={`${id}-${day}-${i}-o`}
                        type="time"
                        className="dl-input bab-input"
                        value={r.open}
                        disabled={disabled}
                        onChange={(e) => updateRange(day, i, { open: e.target.value })}
                      />
                      <span className="bab-muted bab-small">to</span>
                      <label className="bab-sr" htmlFor={`${id}-${day}-${i}-c`}>{`${long} closes at`}</label>
                      <input
                        id={`${id}-${day}-${i}-c`}
                        type="time"
                        className="dl-input bab-input"
                        value={shownClose(r.close)}
                        disabled={disabled}
                        aria-invalid={problems.has(i) || undefined}
                        onChange={(e) => updateRange(day, i, { close: storedClose(e.target.value) })}
                      />
                      {r.close === MIDNIGHT && <span className="bab-faint bab-small">(midnight)</span>}
                      {rows.length > 1 && (
                        <button
                          type="button"
                          className="bab-iconbtn bab-iconbtn--danger"
                          aria-label={`Remove ${long} hours ${i + 1}`}
                          disabled={disabled}
                          onClick={() => removeRange(day, i)}
                        >
                          <X size={14} aria-hidden="true" />
                        </button>
                      )}
                      {i === rows.length - 1 && r.close !== MIDNIGHT && (
                        <button
                          type="button"
                          className="bab-iconbtn"
                          aria-label={`Add more ${long} hours (for example after a lunch break)`}
                          title="Add a second set of hours (for example after lunch)"
                          disabled={disabled || full}
                          onClick={() => addRange(day)}
                        >
                          <Plus size={14} aria-hidden="true" />
                        </button>
                      )}
                      {problems.has(i) && <IssueLine>{problems.get(i)}</IssueLine>}
                    </div>
                  ))}
                </div>
              ) : (
                <span className="bab-closed">Closed all day</span>
              )}
            </div>
          );
        })}
      </div>

      <div>
        <span className="bab-sublabel" id={`${id}-hol`}>Closed dates (holidays)</span>
        <div role="group" aria-labelledby={`${id}-hol`}>
          <HolidaysEditor
            id={`${id}-hol`}
            value={value.holidays}
            onChange={(holidays) => onChange({ ...value, holidays })}
            disabled={disabled}
            max={BOT_LIMITS.holidays}
          />
        </div>
      </div>
    </div>
  );
}
