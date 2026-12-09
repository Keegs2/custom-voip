/**
 * DeliveriesTable — one row per webhook delivery: what, where, the result of
 * the last attempt, and a button that opens the whole delivery.
 */
import type { PvDelivery } from '../../../types/pv';
import { dateTime, hostOf } from '../format';
import { deliveryKindLabel, deliveryStatusWords } from '../labels';
import { Pill } from './bits';

interface DeliveriesTableProps {
  deliveries: PvDelivery[];
  caption: string;
  onOpen: (deliveryId: string) => void;
}

/** The last attempt in a few words: `HTTP 500 in 84 ms`, the error, or nothing yet. */
function lastAnswer(delivery: PvDelivery): string {
  const latency = delivery.lastLatencyMs === null ? '' : ` in ${delivery.lastLatencyMs} ms`;
  if (delivery.lastStatusCode !== null) return `HTTP ${delivery.lastStatusCode}${latency}`;
  return delivery.lastError ?? 'Not tried yet';
}

export function DeliveriesTable({ deliveries, caption, onOpen }: DeliveriesTableProps) {
  return (
    <div className="pv-table-wrap">
      <table className="pv-table">
        <caption className="pv-sr">{caption}</caption>
        <thead>
          <tr>
            <th scope="col" className="dl-th">Queued</th>
            <th scope="col" className="dl-th">What</th>
            <th scope="col" className="dl-th">Sent to</th>
            <th scope="col" className="dl-th">Status</th>
            <th scope="col" className="dl-th">Last answer</th>
            <th scope="col" className="dl-th pv-num">Attempts</th>
            <th scope="col" className="dl-th"><span className="pv-sr">Open</span></th>
          </tr>
        </thead>
        <tbody>
          {deliveries.map((delivery) => {
            const status = deliveryStatusWords(delivery.status);
            const what = deliveryKindLabel(delivery.kind, delivery.event);
            return (
              <tr key={delivery.id} className="dl-row">
                <td className="pv-nowrap">{dateTime(delivery.createdAt)}</td>
                <td>{what}</td>
                <td>
                  <span className="pv-clip pv-mono" title={delivery.url}>{hostOf(delivery.url)}</span>
                </td>
                <td>
                  <Pill tone={status.tone}>{status.label}</Pill>
                </td>
                <td className={delivery.status === 'failed' ? 'pv-danger-text' : undefined}>{lastAnswer(delivery)}</td>
                <td className="pv-num">{delivery.attempts}</td>
                <td className="pv-num">
                  <button type="button" className="pv-quiet-btn" onClick={() => onOpen(delivery.id)}>
                    Open<span className="pv-sr"> the {what.toLowerCase()} queued {dateTime(delivery.createdAt)}</span>
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
