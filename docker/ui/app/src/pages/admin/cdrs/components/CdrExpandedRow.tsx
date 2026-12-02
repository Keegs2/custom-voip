/**
 * Expanded CDR detail row — full record + SIP details + rate action. Rendered as
 * a frosted full-width table row. Mutation logic lives in `useRateCdr`.
 */

import { Button } from '../../../../components/ui/Button';
import { useRateCdr } from '../hooks';
import type { Cdr } from '../../../../types/cdr';

function fmtDateFull(iso: string | null | undefined): string {
  if (!iso) return '--';
  return new Date(iso).toLocaleString('en-US', {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
}

function DetailItem({ label, value, mono }: { label: string; value: React.ReactNode; mono?: boolean }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-[0.65rem] font-bold uppercase tracking-[0.7px] text-[color:var(--t-text-dim)]">{label}</span>
      <span className={'text-[0.82rem] text-[color:var(--t-text)] break-all' + (mono ? ' font-mono' : '')}>{value}</span>
    </div>
  );
}

interface CdrExpandedRowProps {
  cdr: Cdr;
  colSpan: number;
  onRated: (uuid: string) => void;
}

export function CdrExpandedRow({ cdr, colSpan, onRated }: CdrExpandedRowProps) {
  const { rate, isRating } = useRateCdr(cdr.uuid, onRated);

  return (
    <tr>
      <td
        colSpan={colSpan}
        style={{
          background: 'var(--t-hover)',
          borderBottom: '1px solid var(--t-line-soft)',
          padding: '18px 24px',
          backdropFilter: 'blur(10px)',
          WebkitBackdropFilter: 'blur(10px)',
        }}
      >
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-x-6 gap-y-3">
          <div className="col-span-2 sm:col-span-3 lg:col-span-4">
            <DetailItem label="UUID" value={cdr.uuid} mono />
          </div>
          <DetailItem label="Start Time" value={fmtDateFull(cdr.start_time)} />
          <DetailItem label="Answer Time" value={fmtDateFull(cdr.answer_time)} />
          <DetailItem label="End Time" value={fmtDateFull(cdr.end_time)} />
          <DetailItem label="Duration" value={cdr.duration_seconds != null ? `${cdr.duration_seconds}s` : '--'} />
          <DetailItem label="Billable" value={cdr.billable_seconds != null ? `${cdr.billable_seconds}s` : '--'} />
          <DetailItem label="Rate / Min" value={cdr.rate_per_min != null ? `$${cdr.rate_per_min.toFixed(4)}/min` : '--'} />
          <DetailItem label="SIP Code" value={cdr.sip_code != null ? String(cdr.sip_code) : '--'} />
          <DetailItem label="Traffic Grade" value={cdr.traffic_grade ?? '--'} />
          <DetailItem label="Fraud Score" value={cdr.fraud_score != null ? String(cdr.fraud_score) : '--'} />
        </div>

        {(cdr.sbc_id || cdr.sip_from_user || cdr.sip_to_user || cdr.sip_user_agent || cdr.network_addr) && (
          <div className="mt-4 pt-3 border-t border-white/10">
            <p className="text-[0.65rem] font-bold uppercase tracking-[0.7px] text-[color:var(--t-text-dim)] mb-3">SIP Details</p>
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-x-6 gap-y-3">
              {cdr.sbc_id && <DetailItem label="SBC" value={cdr.sbc_id} mono />}
              {cdr.network_addr && <DetailItem label="Network Addr" value={cdr.network_addr} mono />}
              {cdr.sip_from_user && <DetailItem label="SIP From" value={cdr.sip_from_user} mono />}
              {cdr.sip_to_user && <DetailItem label="SIP To" value={cdr.sip_to_user} mono />}
              {cdr.sip_user_agent && (
                <div className="col-span-2 sm:col-span-3 lg:col-span-4">
                  <DetailItem label="User Agent" value={cdr.sip_user_agent} mono />
                </div>
              )}
            </div>
          </div>
        )}

        {!cdr.rated_at && (
          <div className="mt-4 pt-3 border-t border-white/10">
            <Button variant="success" size="sm" loading={isRating} onClick={rate}>Rate CDR</Button>
          </div>
        )}
      </td>
    </tr>
  );
}
