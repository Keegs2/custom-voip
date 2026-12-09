/**
 * One webhook delivery: where it went, how each attempt ended, exactly what
 * was sent and what your server answered, and a replay.
 */
import { useRef } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { useToast } from '../../../components/ui/useToast';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { dateTime, shortSid, until } from '../format';
import { useDelivery, useNow, useReplayDelivery } from '../hooks';
import { deliveryKindLabel, deliveryStatusWords } from '../labels';
import { callPath, usePvLink, usePvScope } from '../scope';
import { Notice, Pill, Problem, ReadState } from './bits';

interface DeliveryDetailModalProps {
  deliveryId: string;
  onClose: () => void;
}

export function DeliveryDetailModal({ deliveryId, onClose }: DeliveryDetailModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const contentRef = useRef<HTMLDivElement>(null);
  const { mayWrite } = usePvScope();
  const link = usePvLink();
  const { toastOk } = useToast();
  const read = useDelivery(deliveryId);
  const replay = useReplayDelivery();
  const now = useNow(read.data?.status === 'pending');
  useDialogFocus(contentRef);

  const delivery = read.data;
  const status = delivery === undefined ? null : deliveryStatusWords(delivery.status);

  function replayNow(): void {
    replay.mutate(deliveryId, {
      onSuccess: () => {
        toastOk('Queued again as a new delivery.');
        onClose();
      },
    });
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={delivery === undefined ? 'Webhook delivery' : deliveryKindLabel(delivery.kind, delivery.event)}
      maxWidth="max-w-3xl"
      footer={
        <>
          {mayWrite && delivery !== undefined && (
            <Button variant="ghost" loading={replay.isPending} onClick={replayNow}>
              Send again
            </Button>
          )}
          <Button data-autofocus onClick={onClose}>
            Close
          </Button>
        </>
      }
    >
      <div ref={contentRef} className="pv-fields">
        <ReadState read={read} hasData={delivery !== undefined} loadingLabel="Loading the delivery…" subject="The delivery" />
        {delivery !== undefined && status !== null && (
          <>
            <div className="pv-delivery-head">
              <Pill tone={status.tone}>{status.label}</Pill>
              <span className="pv-mono pv-break">{delivery.url}</span>
            </div>

            {delivery.status === 'pending' && (
              <Notice tone="warn">
                {delivery.attempts === 0
                  ? 'Waiting for its first attempt.'
                  : `Your server has not accepted it yet. Next attempt ${until(delivery.nextAttemptAt, now) || 'soon'}.`}{' '}
                The platform tries up to 8 times over about a day.
              </Notice>
            )}
            {delivery.status === 'failed' && (
              <Notice tone="danger">
                The platform gave up after {delivery.attempts} {delivery.attempts === 1 ? 'attempt' : 'attempts'}. Fix
                your server, then use “Send again”: the same content is queued as a new delivery.
              </Notice>
            )}

            <dl className="pv-kv">
              <div>
                <dt>Attempts</dt>
                <dd>{delivery.attempts}</dd>
              </div>
              <div>
                <dt>Last answer</dt>
                <dd>
                  {delivery.lastStatusCode !== null
                    ? `HTTP ${delivery.lastStatusCode}`
                    : (delivery.lastError ?? 'None yet')}
                  {delivery.lastLatencyMs !== null && ` in ${delivery.lastLatencyMs} ms`}
                </dd>
              </div>
              {delivery.lastStatusCode !== null && delivery.lastError !== null && (
                <div>
                  <dt>Last error</dt>
                  <dd>{delivery.lastError}</dd>
                </div>
              )}
              <div>
                <dt>Queued</dt>
                <dd>{dateTime(delivery.createdAt)}</dd>
              </div>
              {delivery.replayOf !== null && (
                <div>
                  <dt>Sent again from</dt>
                  <dd className="pv-mono">{delivery.replayOf}</dd>
                </div>
              )}
              {delivery.deliveredAt !== null && (
                <div>
                  <dt>Delivered</dt>
                  <dd>{dateTime(delivery.deliveredAt)}</dd>
                </div>
              )}
              {delivery.callSid !== null && (
                <div>
                  <dt>Call</dt>
                  <dd>
                    <Link to={link(callPath(delivery.callSid))} className="pv-link pv-mono" title={delivery.callSid} onClick={onClose}>
                      {shortSid(delivery.callSid)}
                    </Link>
                  </dd>
                </div>
              )}
              <div>
                <dt>Delivery ID</dt>
                <dd className="pv-mono">{delivery.id}</dd>
              </div>
            </dl>

            {delivery.attemptLog.length > 0 && (
              <section aria-label="Attempts">
                <h3 className="pv-detail-title">Each attempt</h3>
                <ol className="pv-attempts">
                  {delivery.attemptLog.map((attempt) => (
                    <li key={attempt.attempt}>
                      <span className="pv-dim">{attempt.attempt}.</span>
                      <span>{dateTime(attempt.at)}</span>
                      <span className={attempt.statusCode !== null && attempt.statusCode >= 200 && attempt.statusCode < 300 ? undefined : 'pv-danger-text'}>
                        {attempt.statusCode !== null ? `HTTP ${attempt.statusCode}` : (attempt.error ?? 'No answer')}
                      </span>
                      <span className="pv-dim">{attempt.latencyMs === null ? '' : `${attempt.latencyMs} ms`}</span>
                    </li>
                  ))}
                </ol>
              </section>
            )}

            <section aria-label="What was sent">
              <h3 className="pv-detail-title">
                What was sent to your server{delivery.method === null ? '' : ` (${delivery.method}, form-encoded)`}
              </h3>
              {delivery.requestBody === null ? (
                <p className="pv-text pv-dim">The API did not include the request body.</p>
              ) : (
                <pre className="pv-code-block" tabIndex={0}>{delivery.requestBody}</pre>
              )}
            </section>
            <section aria-label="What your server answered">
              <h3 className="pv-detail-title">What your server answered (first 2 KB)</h3>
              {delivery.responseBody === null || delivery.responseBody === '' ? (
                <p className="pv-text pv-dim">
                  {delivery.attempts === 0 ? 'Nothing yet: it has not been tried.' : 'No answer body was received.'}
                </p>
              ) : (
                <pre className="pv-code-block" tabIndex={0}>{delivery.responseBody}</pre>
              )}
            </section>
          </>
        )}
        {replay.error !== null && <Problem error={replay.error} lead="It was not queued again." />}
      </div>
    </Modal>
  );
}
