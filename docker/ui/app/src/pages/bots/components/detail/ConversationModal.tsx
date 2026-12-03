/**
 * ConversationModal — one conversation: what happened, what was collected,
 * and the transcript (or why there is none: removed after 90 days).
 */
import { useQuery } from '@tanstack/react-query';
import type { BotLabels } from '../../labels';
import { showValue } from '../../labels';
import { getConversation } from '../../../../api/bots';
import { Modal } from '../../../../components/ui/Modal';
import { friendlyError, useBotKeys } from '../../hooks';
import {
  EMAIL_LABEL,
  MOOD_LABEL,
  ROUTE_RESULT_LABEL,
  fmtCallLength,
  fmtNumber,
  fmtWhen,
} from '../../format';
import { OutcomePill } from '../bits';
import { LoadError, Loading, Notice } from '../states';

interface ConversationModalProps {
  conversationId: number | string | null;
  labels: BotLabels;
  onClose: () => void;
}

function fmtOffset(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

export function ConversationModal({ conversationId, labels, onClose }: ConversationModalProps) {
  const keys = useBotKeys();
  const detail = useQuery({
    queryKey: keys.conversation(conversationId ?? ''),
    queryFn: () => getConversation(conversationId as number | string),
    enabled: conversationId !== null,
  });
  const c = detail.data;

  return (
    <Modal open={conversationId !== null} onClose={onClose} title="Conversation" maxWidth="max-w-2xl">
      <div className="bab-scope bab-stack">
        {detail.isLoading && <Loading label="Loading the conversation…" />}
        {detail.isError && <LoadError message={friendlyError(detail.error, 'this conversation')} onRetry={() => void detail.refetch()} />}
        {c && (
          <>
            <div className="bab-row">
              <OutcomePill outcome={c.outcome} />
              {c.test && <span className="bab-pill bab-pill--info">Test call</span>}
              <span className="bab-pill">{c.direction === 'outbound' ? 'Call the bot made' : 'Call to the bot'}</span>
            </div>
            <dl className="bab-kv">
              <dt>When</dt>
              <dd>{fmtWhen(c.started_at)}</dd>
              <dt>{c.direction === 'outbound' ? 'Called' : 'Caller'}</dt>
              <dd className="bab-mono">{fmtNumber(c.direction === 'outbound' ? c.called : c.caller) || 'Unknown'}</dd>
              <dt>Length</dt>
              <dd>{fmtCallLength(c.talk_seconds)}</dd>
              {c.routed_to && (
                <>
                  <dt>Transferred to</dt>
                  <dd>
                    {labels.route(c.routed_to)}
                    {c.route_result ? ` (${ROUTE_RESULT_LABEL[c.route_result] ?? c.route_result})` : ''}
                  </dd>
                </>
              )}
              {c.caller_mood && (
                <>
                  <dt>Caller seemed</dt>
                  <dd>{MOOD_LABEL[c.caller_mood] ?? c.caller_mood}</dd>
                </>
              )}
              <dt>Version</dt>
              <dd>{c.bot_version === 0 ? 'Draft (test)' : `Version ${c.bot_version}`}</dd>
            </dl>

            <div>
              <h3 className="bab-section-title" style={{ marginBottom: 8 }}>Collected details</h3>
              {c.collections.length === 0 ? (
                <p className="bab-help">Nothing was collected on this call.</p>
              ) : (
                <div className="bab-stack" style={{ gap: 10 }}>
                  {c.collections.map((col, i) => (
                    <div key={col.id ?? i} className="bab-item" style={{ gap: 8 }}>
                      <div className="bab-row">
                        <span className="bab-strong">{col.label || labels.group(col.collect_id)}</span>
                        {col.emailed && <span className="bab-pill">{EMAIL_LABEL[col.emailed] ?? col.emailed}</span>}
                      </div>
                      <dl className="bab-kv">
                        {Object.entries(col.fields).map(([k, v]) => (
                          <div key={k} style={{ display: 'contents' }}>
                            <dt>{labels.field(k)}</dt>
                            <dd>{showValue(v)}</dd>
                          </div>
                        ))}
                      </dl>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <h3 className="bab-section-title" style={{ marginBottom: 8 }}>Transcript</h3>
              {c.transcript === null ? (
                <Notice>
                  {c.has_transcript
                    ? 'The transcript is not available right now.'
                    : 'Transcripts are kept for 90 days, and this one has been removed. The summary and collected details above stay.'}
                </Notice>
              ) : c.transcript.length === 0 ? (
                <p className="bab-help">Nobody spoke on this call.</p>
              ) : (
                <div className="bab-transcript" tabIndex={0} aria-label="Transcript">
                  {c.transcript.map((l, i) => (
                    <div key={i} className={`bab-bubble ${l.speaker === 'caller' ? 'bab-bubble--caller' : 'bab-bubble--bot'}`}>
                      <span className="bab-bubble-who">
                        {l.speaker === 'caller' ? 'Caller' : l.speaker === 'bot' ? 'Your bot' : l.speaker}
                        <span className="bab-bubble-time">{fmtOffset(l.at_ms)}</span>
                      </span>
                      {l.text}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
