/**
 * CollectionsTab — everything the bot collected (`GET /bots/collections`),
 * newest first, with each detail labelled from the bot's own definition and
 * the email copy's state in words. Always the full record: nothing depends
 * on email.
 */
import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { ClipboardList } from 'lucide-react';
import { listCollections } from '../../../../api/bots';
import { Button } from '../../../../components/ui/Button';
import { friendlyError, useBotKeys } from '../../hooks';
import type { BotLabels } from '../../labels';
import { showValue } from '../../labels';
import { EMAIL_LABEL, fmtNumber, fmtWhen } from '../../format';
import { LoadError, Loading, StatePanel } from '../states';
import { ConversationModal } from './ConversationModal';

const PAGE = 25;

export function CollectionsTab({ botId, customerId, labels }: { botId: number; customerId: number; labels: BotLabels }) {
  const keys = useBotKeys();
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<number | string | null>(null);
  const list = useQuery({
    queryKey: keys.collections(customerId, botId, offset),
    queryFn: () => listCollections({ customerId, botId, limit: PAGE, offset }),
    placeholderData: keepPreviousData,
  });
  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;

  return (
    <div className="dl-panel">
      <div className="dl-panel-head">
        <span className="dl-panel-title">Collected details</span>
        {list.data && <span className="dl-count">{total.toLocaleString()}</span>}
        <p className="dl-panel-sub">
          Messages, incidents and answers your bot took down. A copy is emailed to the platform administrators when
          email is set up; everything is always kept here.
        </p>
      </div>
      {list.isLoading ? (
        <Loading label="Loading collected details…" />
      ) : list.isError ? (
        <LoadError message={friendlyError(list.error, 'collected details')} onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <StatePanel icon={<ClipboardList size={22} />} title="Nothing collected yet">
          When your bot takes a message or saves a caller&apos;s details, it appears here.
        </StatePanel>
      ) : (
        <div className="bab-tablewrap">
          <table className="bab-table">
            <caption className="bab-sr">Collected details</caption>
            <thead>
              <tr>
                <th className="dl-th" scope="col">When</th>
                <th className="dl-th" scope="col">What</th>
                <th className="dl-th" scope="col">Details</th>
                <th className="dl-th" scope="col">From</th>
                <th className="dl-th" scope="col">Email copy</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => (
                <tr key={c.id}>
                  <td>
                    <button type="button" className="bab-rowbtn" onClick={() => setOpenId(c.conversation_id)}>
                      {fmtWhen(c.created_at)}
                    </button>
                  </td>
                  <td className="bab-strong">{c.label || labels.group(c.collect_id)}</td>
                  <td>
                    <dl className="bab-kv">
                      {Object.entries(c.fields ?? {}).map(([k, v]) => (
                        <div key={k} style={{ display: 'contents' }}>
                          <dt>{labels.field(k)}</dt>
                          <dd>{showValue(v)}</dd>
                        </div>
                      ))}
                    </dl>
                  </td>
                  <td className="bab-mono">{fmtNumber(c.caller) || 'Unknown'}</td>
                  <td>
                    <span className={`bab-pill${c.emailed === 'failed' ? ' bab-pill--warn' : c.emailed === 'sent' ? ' bab-pill--ok' : ''}`}>
                      {EMAIL_LABEL[c.emailed] ?? c.emailed}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {total > PAGE && (
        <div className="bab-actions" style={{ justifyContent: 'center' }}>
          <Button variant="ghost" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
            Newer
          </Button>
          <span className="bab-help">
            {offset + 1}–{Math.min(offset + PAGE, total)} of {total.toLocaleString()}
          </span>
          <Button variant="ghost" size="sm" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
            Older
          </Button>
        </div>
      )}
      <ConversationModal conversationId={openId} labels={labels} onClose={() => setOpenId(null)} />
    </div>
  );
}
