/**
 * CallsTable — one row per call: when, which way, from, to, status, duration
 * and price. The time is the link to the call page.
 */
import { Link } from 'react-router-dom';
import { ArrowDownLeft, ArrowUpRight, CornerDownRight } from 'lucide-react';
import type { PvCall } from '../../../types/pv';
import { dateTime, duration, phone, shortSid } from '../format';
import { directionLabel, priceWords } from '../labels';
import { callPath, usePvLink } from '../scope';
import { CallStatusPill } from './bits';

function DirectionCell({ direction }: { direction: string }) {
  const Icon = direction === 'inbound' ? ArrowDownLeft : direction === 'outbound-dial' ? CornerDownRight : ArrowUpRight;
  return (
    <span className="pv-direction">
      <Icon size={14} aria-hidden="true" />
      {directionLabel(direction)}
    </span>
  );
}

interface CallsTableProps {
  calls: PvCall[];
  /** Table caption for assistive technology. */
  caption: string;
}

export function CallsTable({ calls, caption }: CallsTableProps) {
  const link = usePvLink();
  return (
    <div className="pv-table-wrap">
      <table className="pv-table">
        <caption className="pv-sr">{caption}</caption>
        <thead>
          <tr>
            <th scope="col" className="dl-th">Started</th>
            <th scope="col" className="dl-th">Direction</th>
            <th scope="col" className="dl-th">From</th>
            <th scope="col" className="dl-th">To</th>
            <th scope="col" className="dl-th">Status</th>
            <th scope="col" className="dl-th pv-num">Duration</th>
            <th scope="col" className="dl-th pv-num">Price</th>
          </tr>
        </thead>
        <tbody>
          {calls.map((call) => {
            const price = priceWords(call);
            return (
              <tr key={call.callSid} className="dl-row">
                <td>
                  <Link to={link(callPath(call.callSid))} className="pv-link">
                    {dateTime(call.startedAt ?? call.queuedAt ?? call.createdAt)}
                  </Link>
                  <span className="pv-cell-sub pv-mono" title={call.callSid}>
                    {shortSid(call.callSid)}
                  </span>
                </td>
                <td>
                  <DirectionCell direction={call.direction} />
                </td>
                <td className="pv-nowrap">{phone(call.from)}</td>
                <td className="pv-nowrap">
                  {phone(call.to)}
                  {call.flow !== null && <span className="pv-cell-sub">Flow: {call.flow.name}</span>}
                </td>
                <td>
                  <CallStatusPill status={call.status} />
                </td>
                <td className="pv-num">
                  {call.answeredAt === null || call.durationSeconds === null ? '' : duration(call.durationSeconds)}
                </td>
                <td className={`pv-num${price.known ? '' : ' pv-dim'}`}>{price.text}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
