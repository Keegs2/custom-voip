/**
 * OnCallRosterEditor — who the bot rings for an urgent call, in order
 * (contract B3 `on-call roster`).
 *
 *   Tiers  — "first ring these people; if nobody answers, these…". Each tier
 *            picks people from the bot's own destinations (routes).
 *   Shifts — optional: at certain days/times, different people fill each
 *            tier. With no matching shift the tier order applies.
 *
 * People are referred to by route id; the roster never holds a number.
 */
import { Plus, X } from 'lucide-react';
import type { BotRoute, IsoDay, OnCallRoster, OnCallShift, OnCallTier } from '../../../../types/bots';
import { BOT_LIMITS } from '../../../../types/bots';
import { DAYS, describeDays } from '../../format';
import type { SubIssue } from '../../issues';
import { issuesAt, issuesKey, messages } from '../../issues';
import { moveItem, removeItem, replaceItem } from '../../list';
import { IssueLine } from '../states';
import { ItemTools } from './FieldShell';
import { RingSelect, TimeZoneSelect } from './controls';

interface OnCallRosterEditorProps {
  id: string;
  value: OnCallRoster;
  onChange: (v: OnCallRoster) => void;
  issues: readonly SubIssue[];
  /** The bot's destinations — the people who can be on call. */
  routes: readonly BotRoute[];
  /** Where those are edited, for the "add people first" hint. */
  routesHint: string;
  disabled?: boolean;
}

const TIER_NAMES = ['First, ring', 'If nobody answers, ring', 'Then ring', 'Last, ring'];

function PeoplePicker({
  idBase,
  routes,
  selected,
  onChange,
  legend,
  disabled,
}: {
  idBase: string;
  routes: readonly BotRoute[];
  selected: readonly string[];
  onChange: (ids: string[]) => void;
  legend: string;
  disabled?: boolean;
}) {
  return (
    <fieldset className="bab-field">
      <legend className="bab-sublabel">{legend}</legend>
      <div className="bab-row" style={{ gap: 14 }}>
        {routes.map((r) => (
          <label key={r.id} className="bab-check" htmlFor={`${idBase}-${r.id}`}>
            <input
              id={`${idBase}-${r.id}`}
              type="checkbox"
              checked={selected.includes(r.id)}
              disabled={disabled}
              onChange={(e) =>
                onChange(e.target.checked ? [...selected, r.id] : selected.filter((x) => x !== r.id))
              }
            />
            {r.label || r.id}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function OnCallRosterEditor({ id, value, onChange, issues, routes, routesHint, disabled }: OnCallRosterEditorProps) {
  const known = new Set(routes.map((r) => r.id));
  const tierIssues = issuesKey(issues, 'tiers');
  const shiftIssues = issuesKey(issues, 'shifts');
  const otherMsgs = messages(issues.filter((s) => !/^\.(tiers|shifts)\b/.test(s.path)));

  const setTiers = (tiers: OnCallTier[]) => {
    // Shifts hold one list per tier position — keep them the same length.
    const shifts = value.shifts.map((s) => ({
      ...s,
      tier_route_ids: tiers.map((_, i) => s.tier_route_ids[i] ?? []),
    }));
    onChange({ ...value, tiers, shifts });
  };
  const setShifts = (shifts: OnCallShift[]) => onChange({ ...value, shifts });

  if (routes.length === 0) {
    return (
      <div className="bab-notice">
        <div>
          First add the people who can be on call, with their phone numbers or extensions, under{' '}
          <strong>{routesHint}</strong>. Then come back here to put them in order.
        </div>
      </div>
    );
  }

  return (
    <div className="bab-stack" style={{ gap: 16 }}>
      {otherMsgs.map((m) => <IssueLine key={m}>{m}</IssueLine>)}
      <div className="bab-input-row">
        <div>
          <label className="bab-sublabel" htmlFor={`${id}-tz`}>Time zone for the shifts</label>
          <TimeZoneSelect id={`${id}-tz`} value={value.time_zone} disabled={disabled} onChange={(time_zone) => onChange({ ...value, time_zone })} />
        </div>
      </div>

      <div>
        <h4 className="bab-section-title">Who to call, in order</h4>
        <p className="bab-help">The bot rings everyone in a step at once, and moves to the next step if nobody answers.</p>
      </div>
      <div className="bab-items">
        {messages(tierIssues.filter((s) => !s.path.startsWith('['))).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
        {value.tiers.length === 0 && <p className="bab-help">No steps yet. Add the first group of people to ring.</p>}
        {value.tiers.map((tier, i) => {
          const tIssues = issuesAt(tierIssues, i);
          const stale = tier.route_ids.filter((r) => !known.has(r));
          return (
            <div key={i} className={`bab-item${tIssues.length ? ' bab-item--invalid' : ''}`}>
              <div className="bab-item-head">
                <span className="bab-item-title">Step {i + 1}</span>
                <ItemTools
                  index={i}
                  count={value.tiers.length}
                  noun="step"
                  disabled={disabled}
                  onMove={(f, t) => setTiers(moveItem(value.tiers, f, t))}
                  onRemove={(idx) => {
                    const tiers = removeItem(value.tiers, idx);
                    onChange({
                      ...value,
                      tiers,
                      shifts: value.shifts.map((s) => ({ ...s, tier_route_ids: removeItem(s.tier_route_ids, idx) })),
                    });
                  }}
                />
              </div>
              <div className="bab-input-row">
                <div>
                  <label className="bab-sublabel" htmlFor={`${id}-t${i}-label`}>Name of this step</label>
                  <input
                    id={`${id}-t${i}-label`}
                    className="dl-input bab-input"
                    value={tier.label}
                    placeholder={i === 0 ? 'Primary' : 'Backup'}
                    maxLength={BOT_LIMITS.tierLabel}
                    disabled={disabled}
                    onChange={(e) => setTiers(replaceItem(value.tiers, i, { ...tier, label: e.target.value }))}
                  />
                </div>
                <div className="bab-shrink" style={{ minWidth: 220 }}>
                  <label className="bab-sublabel" htmlFor={`${id}-t${i}-ring`}>Ring for</label>
                  <RingSelect
                    id={`${id}-t${i}-ring`}
                    value={tier.ring_seconds}
                    disabled={disabled}
                    onChange={(ring_seconds) => setTiers(replaceItem(value.tiers, i, { ...tier, ring_seconds }))}
                  />
                </div>
              </div>
              <PeoplePicker
                idBase={`${id}-t${i}-p`}
                routes={routes}
                selected={tier.route_ids.filter((r) => known.has(r))}
                legend={TIER_NAMES[Math.min(i, TIER_NAMES.length - 1)]}
                disabled={disabled}
                onChange={(route_ids) => setTiers(replaceItem(value.tiers, i, { ...tier, route_ids }))}
              />
              {tier.route_ids.length === 0 && <p className="bab-help">Pick at least one person for this step.</p>}
              {stale.length > 0 && (
                <IssueLine>
                  {stale.length === 1 ? 'One person in this step was' : `${stale.length} people in this step were`} removed
                  from the destinations. Pick again.
                </IssueLine>
              )}
              {messages(tIssues).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
            </div>
          );
        })}
        <button
          type="button"
          className="bab-add"
          disabled={disabled || value.tiers.length >= BOT_LIMITS.tiers}
          onClick={() =>
            setTiers([...value.tiers, { label: value.tiers.length === 0 ? 'Primary' : 'Backup', route_ids: [], ring_seconds: 25 }])
          }
        >
          <Plus size={14} aria-hidden="true" />
          Add a step
        </button>
      </div>

      <details className="bab-item" open={value.shifts.length > 0}>
        <summary className="bab-strong" style={{ cursor: 'pointer' }}>
          Different people at different times (optional)
        </summary>
        <p className="bab-help">
          For example: Dana is first on weeknights, Sam at weekends. At any time no shift covers, the order above
          is used.
        </p>
        {messages(shiftIssues.filter((s) => !s.path.startsWith('['))).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
        <div className="bab-items">
          {value.shifts.map((shift, si) => {
            const sIssues = issuesAt(shiftIssues, si);
            return (
              <div key={si} className={`bab-item${sIssues.length ? ' bab-item--invalid' : ''}`}>
                <div className="bab-item-head">
                  <span className="bab-item-title">
                    Shift {si + 1}: {describeDays(shift.days)} {shift.start}–{shift.end === '24:00' ? 'midnight' : shift.end}
                  </span>
                  <button
                    type="button"
                    className="bab-iconbtn bab-iconbtn--danger"
                    style={{ marginLeft: 'auto' }}
                    aria-label={`Remove shift ${si + 1}`}
                    disabled={disabled}
                    onClick={() => setShifts(removeItem(value.shifts, si))}
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                </div>
                <fieldset className="bab-field">
                  <legend className="bab-sublabel">Days</legend>
                  <div className="bab-presets">
                    {DAYS.map((d) => {
                      const on = shift.days.includes(d.day);
                      return (
                        <button
                          key={d.day}
                          type="button"
                          className="bab-chipbtn"
                          aria-pressed={on}
                          aria-label={d.long}
                          disabled={disabled}
                          onClick={() => {
                            const days: IsoDay[] = on ? shift.days.filter((x) => x !== d.day) : [...shift.days, d.day].sort((a, b) => a - b);
                            setShifts(replaceItem(value.shifts, si, { ...shift, days }));
                          }}
                        >
                          {d.short}
                        </button>
                      );
                    })}
                  </div>
                </fieldset>
                <div className="bab-range">
                  <label className="bab-sublabel" htmlFor={`${id}-s${si}-start`} style={{ margin: 0 }}>From</label>
                  <input
                    id={`${id}-s${si}-start`}
                    type="time"
                    className="dl-input bab-input"
                    value={shift.start}
                    disabled={disabled}
                    onChange={(e) => setShifts(replaceItem(value.shifts, si, { ...shift, start: e.target.value }))}
                  />
                  <label className="bab-sublabel" htmlFor={`${id}-s${si}-end`} style={{ margin: 0 }}>until</label>
                  <input
                    id={`${id}-s${si}-end`}
                    type="time"
                    className="dl-input bab-input"
                    value={shift.end === '24:00' ? '00:00' : shift.end}
                    disabled={disabled}
                    onChange={(e) => setShifts(replaceItem(value.shifts, si, { ...shift, end: e.target.value }))}
                  />
                  {shift.end !== shift.start && shift.end < shift.start && (
                    <span className="bab-faint bab-small">ends the next morning</span>
                  )}
                </div>
                {shift.end === shift.start && <IssueLine>A shift must start and end at different times.</IssueLine>}
                {shift.days.length === 0 && <IssueLine>Pick at least one day for this shift.</IssueLine>}
                {value.tiers.length === 0 ? (
                  <p className="bab-help">Add a step above first.</p>
                ) : (
                  value.tiers.map((tier, ti) => (
                    <div key={ti}>
                    <PeoplePicker
                      idBase={`${id}-s${si}-t${ti}`}
                      routes={routes}
                      selected={(shift.tier_route_ids[ti] ?? []).filter((r) => known.has(r))}
                      legend={`${tier.label || `Step ${ti + 1}`} during this shift`}
                      disabled={disabled}
                      onChange={(ids) => {
                        const tier_route_ids = value.tiers.map((_, k) => (k === ti ? ids : (shift.tier_route_ids[k] ?? [])));
                        setShifts(replaceItem(value.shifts, si, { ...shift, tier_route_ids }));
                      }}
                    />
                    {(shift.tier_route_ids[ti] ?? []).filter((r) => known.has(r)).length === 0 && (
                      <p className="bab-help">Pick at least one person for this step during the shift.</p>
                    )}
                    </div>
                  ))
                )}
                {messages(sIssues).map((m) => <IssueLine key={m}>{m}</IssueLine>)}
              </div>
            );
          })}
          <button
            type="button"
            className="bab-add"
            disabled={disabled || value.tiers.length === 0 || value.shifts.length >= BOT_LIMITS.shifts}
            onClick={() =>
              setShifts([
                ...value.shifts,
                { days: [1, 2, 3, 4, 5], start: '17:00', end: '08:00', tier_route_ids: value.tiers.map((t) => [...t.route_ids]) },
              ])
            }
          >
            <Plus size={14} aria-hidden="true" />
            Add a shift
          </button>
        </div>
      </details>
    </div>
  );
}
