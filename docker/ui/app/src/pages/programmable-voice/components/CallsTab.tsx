/**
 * Calls — every call of the account, newest first, with filters and
 * "show more" paging. Live calls on screen keep themselves up to date.
 */
import { useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../../../components/ui/Button';
import { Select, type SelectOption } from '../../../components/ui/Select';
import { PV_CALL_STATUSES, PV_DIRECTIONS, type PvCallFilters } from '../../../types/pv';
import { phone, toE164 } from '../format';
import { useCalls, useNumbers } from '../hooks';
import { callStatusWords, directionLabel } from '../labels';
import { usePvLink } from '../scope';
import { CallsTable } from './CallsTable';
import { Empty, Panel, ReadState } from './bits';

interface FilterDraft {
  status: string;
  direction: string;
  number: string;
  from: string;
  to: string;
  fromDay: string;
  toDay: string;
}

const NO_FILTERS: FilterDraft = { status: '', direction: '', number: '', from: '', to: '', fromDay: '', toDay: '' };

const STATUS_OPTIONS: SelectOption[] = [
  { value: '', label: 'Any status' },
  ...PV_CALL_STATUSES.map((status) => ({ value: status, label: callStatusWords(status).label })),
];

const DIRECTION_OPTIONS: SelectOption[] = [
  { value: '', label: 'Any direction' },
  ...PV_DIRECTIONS.map((direction) => ({ value: direction, label: directionLabel(direction) })),
];

/** The start (or the end) of a local calendar day as an ISO instant. */
function dayBoundary(day: string, end: boolean): string | undefined {
  if (day === '') return undefined;
  const date = new Date(`${day}T${end ? '23:59:59.999' : '00:00:00'}`);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

function toFilters(draft: FilterDraft): PvCallFilters {
  const party = (value: string): string | undefined => {
    const trimmed = value.trim();
    return trimmed === '' ? undefined : (toE164(trimmed) ?? trimmed);
  };
  return {
    status: draft.status || undefined,
    direction: draft.direction || undefined,
    number: draft.number || undefined,
    from: party(draft.from),
    to: party(draft.to),
    startedAfter: dayBoundary(draft.fromDay, false),
    startedBefore: dayBoundary(draft.toDay, true),
  };
}

export function CallsTab() {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const link = usePvLink();
  const [draft, setDraft] = useState<FilterDraft>(NO_FILTERS);
  const [applied, setApplied] = useState<FilterDraft>(NO_FILTERS);
  const numbers = useNumbers();

  // Typing does not ask the API on every key: the filters apply a moment after the last change.
  useEffect(() => {
    const timer = window.setTimeout(() => setApplied(draft), 400);
    return () => window.clearTimeout(timer);
  }, [draft]);

  const filters = useMemo(() => toFilters(applied), [applied]);
  const calls = useCalls(filters);
  const rows = useMemo(() => calls.data?.pages.flatMap((page) => page.data) ?? [], [calls.data]);
  const filtered = Object.values(filters).some((value) => value !== undefined);

  const numberOptions = useMemo<SelectOption[]>(
    () => [
      { value: '', label: 'Any number' },
      ...(numbers.data ?? []).map((number) => ({ value: number.did, label: phone(number.did), keywords: number.did })),
    ],
    [numbers.data],
  );

  const set = (patch: Partial<FilterDraft>): void => setDraft((current) => ({ ...current, ...patch }));

  return (
    <Panel
      title="Calls"
      sub="Every call on your numbers and every call placed through the API. Open one to see each step of it."
      actions={
        <Button variant="ghost" size="sm" loading={calls.isRefetching && !calls.isFetchingNextPage} onClick={() => void calls.refetch()}>
          Refresh
        </Button>
      }
      flush
    >
      <form className="pv-filters" role="search" aria-label="Filter calls" onSubmit={(e) => e.preventDefault()}>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-status`}>Status</label>
          <Select id={`${id}-status`} className="dl-input" value={draft.status} onChange={(status) => set({ status })} options={STATUS_OPTIONS} />
        </div>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-direction`}>Direction</label>
          <Select id={`${id}-direction`} className="dl-input" value={draft.direction} onChange={(direction) => set({ direction })} options={DIRECTION_OPTIONS} />
        </div>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-number`}>Your number</label>
          <Select id={`${id}-number`} className="dl-input" value={draft.number} onChange={(number) => set({ number })} options={numberOptions} loading={numbers.isPending} />
        </div>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-from`}>From</label>
          <input id={`${id}-from`} className="dl-input" type="tel" inputMode="tel" autoComplete="off" placeholder="+16175550100" value={draft.from} onChange={(e) => set({ from: e.target.value })} />
        </div>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-to`}>To</label>
          <input id={`${id}-to`} className="dl-input" type="tel" inputMode="tel" autoComplete="off" placeholder="+16175550199" value={draft.to} onChange={(e) => set({ to: e.target.value })} />
        </div>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-from-day`}>First day</label>
          <input id={`${id}-from-day`} className="dl-input" type="date" max={draft.toDay || undefined} value={draft.fromDay} onChange={(e) => set({ fromDay: e.target.value })} />
        </div>
        <div className="pv-filter">
          <label className="dl-flabel" htmlFor={`${id}-to-day`}>Last day</label>
          <input id={`${id}-to-day`} className="dl-input" type="date" min={draft.fromDay || undefined} value={draft.toDay} onChange={(e) => set({ toDay: e.target.value })} />
        </div>
        {filtered && (
          <Button variant="ghost" size="sm" className="pv-filter-clear" onClick={() => { setDraft(NO_FILTERS); setApplied(NO_FILTERS); }}>
            Clear filters
          </Button>
        )}
      </form>

      <div className="pv-panel-pad">
        <ReadState read={calls} hasData={rows.length > 0} loadingLabel="Loading calls…" subject="The calls" />
        {calls.isSuccess && rows.length === 0 && (
          <Empty>
            {filtered ? (
              'No call matches these filters.'
            ) : (
              <>
                No calls yet. Call one of your numbers, or place your first call from the{' '}
                <Link to={link()} className="pv-link">Overview</Link>.
              </>
            )}
          </Empty>
        )}
      </div>

      {rows.length > 0 && <CallsTable calls={rows} caption="Calls, newest first" />}

      {calls.hasNextPage && (
        <div className="pv-more">
          <Button variant="ghost" size="sm" loading={calls.isFetchingNextPage} onClick={() => void calls.fetchNextPage()}>
            Show earlier calls
          </Button>
        </div>
      )}
    </Panel>
  );
}
