/**
 * ConversationsTab — the bot's conversations with outcome, mood and length
 * (`GET /bots/{id}/conversations`), filterable by outcome and dates, paged.
 * A row opens the full conversation.
 */
import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { MessagesSquare } from 'lucide-react';
import type { ConversationOutcome, ConversationQuery } from '../../../../types/bots';
import { listConversations } from '../../../../api/bots';
import { Select } from '../../../../components/ui/Select';
import { Button } from '../../../../components/ui/Button';
import { friendlyError, useBotKeys } from '../../hooks';
import type { BotLabels } from '../../labels';
import { MOOD_LABEL, OUTCOME_LABEL, fmtCallLength, fmtNumber, fmtWhen, utcDateDaysAgo } from '../../format';
import { OutcomePill } from '../bits';
import { LoadError, Loading, StatePanel } from '../states';
import { ConversationModal } from './ConversationModal';

const PAGE = 25;

const OUTCOME_OPTIONS = [
  { value: '', label: 'Every outcome', pinned: true },
  ...(Object.keys(OUTCOME_LABEL) as ConversationOutcome[]).map((o) => ({ value: o, label: OUTCOME_LABEL[o] })),
];

interface ConversationsTabProps {
  botId: number;
  labels: BotLabels;
  /** The open conversation (from the URL, so an emailed link opens it). */
  openId: number | null;
  onOpen: (conversationId: number | null) => void;
}

export function ConversationsTab({ botId, labels, openId, onOpen }: ConversationsTabProps) {
  const keys = useBotKeys();
  const [outcome, setOutcome] = useState<string>('');
  const [from, setFrom] = useState(() => utcDateDaysAgo(29));
  const [to, setTo] = useState('');
  const [offset, setOffset] = useState(0);

  const q: ConversationQuery = {
    outcome: (outcome || undefined) as ConversationOutcome | undefined,
    from: from || undefined,
    to: to || undefined,
    limit: PAGE,
    offset,
  };
  const list = useQuery({
    queryKey: keys.conversations(botId, q),
    queryFn: () => listConversations(botId, q),
    placeholderData: keepPreviousData,
  });

  const items = list.data?.items ?? [];
  const total = list.data?.total ?? 0;
  const resetPage = () => setOffset(0);

  return (
    <div className="dl-panel">
      <div className="bab-filters" role="group" aria-label="Filter conversations">
        <div>
          <label className="dl-flabel" htmlFor="bab-cv-outcome">Outcome</label>
          <Select
            id="bab-cv-outcome"
            className="dl-input"
            value={outcome}
            onChange={(v) => {
              setOutcome(v);
              resetPage();
            }}
            options={OUTCOME_OPTIONS}
          />
        </div>
        <div>
          <label className="dl-flabel" htmlFor="bab-cv-from">From (UTC day)</label>
          <input id="bab-cv-from" type="date" className="dl-input" value={from} onChange={(e) => { setFrom(e.target.value); resetPage(); }} />
        </div>
        <div>
          <label className="dl-flabel" htmlFor="bab-cv-to">To (UTC day)</label>
          <input id="bab-cv-to" type="date" className="dl-input" value={to} onChange={(e) => { setTo(e.target.value); resetPage(); }} />
        </div>
        <span className="bab-spacer" />
        {list.data && <span className="dl-count">{total.toLocaleString()} {total === 1 ? 'conversation' : 'conversations'}</span>}
      </div>

      {list.isLoading ? (
        <Loading label="Loading conversations…" />
      ) : list.isError ? (
        <LoadError message={friendlyError(list.error, 'conversations')} onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <StatePanel icon={<MessagesSquare size={22} />} title="No conversations here yet">
          {outcome || to
            ? 'Nothing matches these filters. Try a wider date range or every outcome.'
            : 'When people talk to your bot (or you test it), each conversation shows up here.'}
        </StatePanel>
      ) : (
        <div className="bab-tablewrap">
          <table className="bab-table">
            <caption className="bab-sr">Conversations</caption>
            <thead>
              <tr>
                <th className="dl-th" scope="col">When</th>
                <th className="dl-th" scope="col">Who</th>
                <th className="dl-th" scope="col">Outcome</th>
                <th className="dl-th" scope="col">Caller seemed</th>
                <th className="dl-th" scope="col">Length</th>
                <th className="dl-th" scope="col">Details</th>
              </tr>
            </thead>
            <tbody>
              {items.map((c) => (
                <tr key={String(c.id)}>
                  <td>
                    <button type="button" className="bab-rowbtn" onClick={() => onOpen(Number(c.id))}>
                      {fmtWhen(c.started_at)}
                    </button>
                    {c.test && <span className="bab-pill bab-pill--info" style={{ marginLeft: 6 }}>Test</span>}
                  </td>
                  <td className="bab-mono">{fmtNumber(c.direction === 'outbound' ? c.called : c.caller) || 'Unknown'}</td>
                  <td>
                    <OutcomePill outcome={c.outcome} />
                    {c.routed_to && <div className="bab-faint bab-small">to {labels.route(c.routed_to)}</div>}
                  </td>
                  <td>{c.caller_mood ? (MOOD_LABEL[c.caller_mood] ?? c.caller_mood) : '—'}</td>
                  <td>{fmtCallLength(c.talk_seconds)}</td>
                  <td>{c.collections_count > 0 ? `${c.collections_count} saved` : '—'}</td>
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

      <ConversationModal conversationId={openId} labels={labels} onClose={() => onOpen(null)} />
    </div>
  );
}
