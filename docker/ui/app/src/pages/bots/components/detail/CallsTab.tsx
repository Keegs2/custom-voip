/**
 * CallsTab — "Calls to make" for an Operations Worker bot (contract B7):
 * batches of calls with their progress, one batch's per-person results with
 * cancel, a new-batch form, and the do-not-call list.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { PhoneOutgoing, Plus } from 'lucide-react';
import type { BotJob, JobContactStatus } from '../../../../types/bots';
import { cancelJob, getJob, listDoNotCall, listJobs, removeDoNotCall } from '../../../../api/bots';
import { Button } from '../../../../components/ui/Button';
import { Modal } from '../../../../components/ui/Modal';
import { useToast } from '../../../../components/ui/useToast';
import { BOTS_ROOT, friendlyError, stateError, useBotKeys } from '../../hooks';
import type { BotLabels } from '../../labels';
import { CONTACT_STATUS_LABEL, MOOD_LABEL, describeDays, fmtNumber, fmtWhen } from '../../format';
import { OutcomePill } from '../bits';
import { LoadError, Loading, StatePanel } from '../states';
import { JobFormModal } from './JobFormModal';
import { ConversationModal } from './ConversationModal';

/** Job statuses that mean "still working" (the API's word, plus synonyms). */
const ACTIVE_JOB = ['active', 'queued', 'running'];

const FINISHED: ReadonlySet<JobContactStatus> = new Set(['done', 'no_answer', 'busy', 'failed', 'skipped_do_not_call', 'cancelled']);

function jobStatusWords(status: string): string {
  switch (status) {
    case 'queued': return 'Waiting to start';
    case 'active':
    case 'running': return 'In progress';
    case 'completed':
    case 'done': return 'Finished';
    case 'cancelled': return 'Cancelled';
    default: return status ? status[0].toUpperCase() + status.slice(1).replace(/_/g, ' ') : 'Unknown';
  }
}

function JobProgress({ job }: { job: BotJob }) {
  if (!job.counts) return null;
  const total = job.total_contacts ?? Object.values(job.counts).reduce((n, x) => n + (x ?? 0), 0);
  if (!total) return null;
  const done = job.counts.done ?? 0;
  const other = Object.entries(job.counts)
    .filter(([k]) => k !== 'done' && FINISHED.has(k as JobContactStatus))
    .reduce((n, [, v]) => n + (v ?? 0), 0);
  return (
    <div style={{ minWidth: 160 }}>
      <div className="bab-progress" aria-hidden="true">
        <span className="bab-progress-done" style={{ width: `${(done / total) * 100}%` }} />
        <span className="bab-progress-other" style={{ width: `${(other / total) * 100}%` }} />
      </div>
      <span className="bab-faint bab-small">
        {done} done, {other} not reached, {total - done - other} to go
      </span>
    </div>
  );
}

function JobDetailModal({
  jobId,
  labels,
  mayWrite,
  onClose,
}: {
  jobId: number | null;
  labels: BotLabels;
  mayWrite: boolean;
  onClose: () => void;
}) {
  const keys = useBotKeys();
  const qc = useQueryClient();
  const { toastOk, toastErr } = useToast();
  const [convId, setConvId] = useState<number | string | null>(null);
  const job = useQuery({
    queryKey: keys.job(jobId ?? 0),
    queryFn: () => getJob(jobId as number),
    enabled: jobId !== null,
    refetchInterval: (q) => (q.state.data && ACTIVE_JOB.includes(q.state.data.status) ? 10_000 : false),
  });
  const cancel = useMutation({
    mutationFn: () => cancelJob(jobId as number),
    onSuccess: () => {
      toastOk('Batch cancelled. Calls already in progress finish normally.');
      void qc.invalidateQueries({ queryKey: [BOTS_ROOT] });
    },
    onError: (e) => toastErr(stateError(e, 'cancelling this batch')),
  });
  const j = job.data;
  const active = j ? ACTIVE_JOB.includes(j.status) : false;

  return (
    <Modal
      open={jobId !== null}
      onClose={onClose}
      title={j?.name ?? 'Batch of calls'}
      maxWidth="max-w-3xl"
      footer={
        <>
          {active && mayWrite && (
            <Button
              variant="danger"
              loading={cancel.isPending}
              onClick={() => {
                if (window.confirm('Cancel the calls that haven’t been made yet?')) cancel.mutate();
              }}
            >
              Cancel remaining calls
            </Button>
          )}
          <Button variant="ghost" onClick={onClose}>Close</Button>
        </>
      }
    >
      <div className="bab-scope bab-stack">
        {job.isLoading && <Loading label="Loading the batch…" />}
        {job.isError && <LoadError message={friendlyError(job.error, 'this batch')} onRetry={() => void job.refetch()} />}
        {j && (
          <>
            <dl className="bab-kv">
              <dt>Status</dt>
              <dd>{jobStatusWords(j.status)}</dd>
              <dt>For</dt>
              <dd>{j.purpose}</dd>
              <dt>Calling from</dt>
              <dd className="bab-mono">{fmtNumber(j.caller_id)}</dd>
              {j.window && (
                <>
                  <dt>Calls allowed</dt>
                  <dd>
                    {describeDays(j.window.days)} {j.window.start}–{j.window.end} ({j.window.time_zone.replace(/_/g, ' ')})
                  </dd>
                </>
              )}
              {j.max_attempts !== undefined && (
                <>
                  <dt>Tries</dt>
                  <dd>Up to {j.max_attempts}{j.retry_minutes ? `, ${j.retry_minutes} minutes apart` : ''}</dd>
                </>
              )}
            </dl>
            {j.contacts.length === 0 ? (
              <p className="bab-help">No people in this batch.</p>
            ) : (
              <div className="bab-tablewrap">
                <table className="bab-table">
                  <caption className="bab-sr">People in this batch</caption>
                  <thead>
                    <tr>
                      <th className="dl-th" scope="col">Person</th>
                      <th className="dl-th" scope="col">Status</th>
                      <th className="dl-th" scope="col">Tries</th>
                      <th className="dl-th" scope="col">Result</th>
                      <th className="dl-th" scope="col">Details</th>
                    </tr>
                  </thead>
                  <tbody>
                    {j.contacts.map((c, i) => (
                      <tr key={c.id ?? i}>
                        <td>
                          <div>{c.name || '—'}</div>
                          <div className="bab-mono bab-faint bab-small">{fmtNumber(c.number)}</div>
                        </td>
                        <td>
                          {CONTACT_STATUS_LABEL[c.status] ?? c.status}
                          {c.next_attempt_at && (
                            <div className="bab-faint bab-small">next try {fmtWhen(c.next_attempt_at)}</div>
                          )}
                          {!c.next_attempt_at && c.last_attempt_at && (
                            <div className="bab-faint bab-small">last tried {fmtWhen(c.last_attempt_at)}</div>
                          )}
                        </td>
                        <td>{c.attempts}</td>
                        <td>
                          {c.outcome ? <OutcomePill outcome={c.outcome} /> : '—'}
                          {c.caller_mood && <div className="bab-faint bab-small">{MOOD_LABEL[c.caller_mood]}</div>}
                        </td>
                        <td>
                          {c.conversation_id !== null && c.conversation_id !== undefined ? (
                            <button type="button" className="bab-rowbtn" onClick={() => setConvId(c.conversation_id)}>
                              {c.collections.length ? `${c.collections.length} saved · open` : 'Open conversation'}
                            </button>
                          ) : (
                            '—'
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
      <ConversationModal conversationId={convId} labels={labels} onClose={() => setConvId(null)} />
    </Modal>
  );
}

function DoNotCallPanel({ customerId, mayWrite }: { customerId: number; mayWrite: boolean }) {
  const keys = useBotKeys();
  const qc = useQueryClient();
  const { toastOk, toastErr } = useToast();
  const list = useQuery({ queryKey: keys.dnc(customerId), queryFn: () => listDoNotCall(customerId) });
  const remove = useMutation({
    mutationFn: (id: number) => removeDoNotCall(id),
    onSuccess: () => {
      toastOk('Removed from the do-not-call list');
      void qc.invalidateQueries({ queryKey: keys.dnc(customerId) });
    },
    onError: (e) => toastErr(friendlyError(e, 'that change')),
  });
  return (
    <div className="dl-panel">
      <div className="dl-panel-head">
        <span className="dl-panel-title">Do not call</span>
        {list.data && <span className="dl-count">{list.data.length}</span>}
        <p className="dl-panel-sub">
          People who asked not to be called again. They are skipped in every batch, for every bot on your account.
        </p>
      </div>
      <div className="dl-panel-body">
        {list.isLoading && <p className="bab-help">Loading…</p>}
        {list.isError && <LoadError message={friendlyError(list.error, 'the do-not-call list')} onRetry={() => void list.refetch()} />}
        {list.data && list.data.length === 0 && <p className="bab-help">Nobody yet.</p>}
        {list.data && list.data.length > 0 && (
          <ul className="bab-xp-list">
            {list.data.map((e) => (
              <li key={e.id} className="bab-xp-item" style={{ alignItems: 'center' }}>
                <span className="bab-mono" style={{ minWidth: 150 }}>{fmtNumber(e.number)}</span>
                <span className="bab-faint">
                  {e.created_at ? `since ${fmtWhen(e.created_at)}` : ''}
                  {e.bot_name ? ` · asked ${e.bot_name}` : ''}
                </span>
                {mayWrite && (
                  <Button
                    variant="ghost"
                    size="xs"
                    style={{ marginLeft: 'auto' }}
                    loading={remove.isPending && remove.variables === e.id}
                    onClick={() => {
                      if (window.confirm(`Allow calls to ${fmtNumber(e.number)} again? Only do this if they asked you to.`)) remove.mutate(e.id);
                    }}
                  >
                    Allow calls again
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

export function CallsTab({
  botId,
  customerId,
  labels,
  mayWrite,
  isLive,
}: {
  botId: number;
  customerId: number;
  labels: BotLabels;
  mayWrite: boolean;
  isLive: boolean;
}) {
  const keys = useBotKeys();
  const [formOpen, setFormOpen] = useState(false);
  const [jobId, setJobId] = useState<number | null>(null);
  const jobs = useQuery({
    queryKey: keys.jobs(botId),
    queryFn: () => listJobs(botId),
    refetchInterval: (q) => (q.state.data?.some((j) => ACTIVE_JOB.includes(j.status)) ? 15_000 : false),
  });
  const list = [...(jobs.data ?? [])].sort((a, b) => (b.created_at ?? '').localeCompare(a.created_at ?? ''));

  return (
    <div className="bab-stack">
      <div className="dl-panel">
        <div className="dl-panel-head">
          <span className="dl-panel-title">Batches of calls</span>
          <span className="bab-spacer" />
          {mayWrite && (
            <Button
              size="sm"
              icon={<Plus size={14} aria-hidden="true" />}
              disabled={!isLive}
              title={isLive ? undefined : 'The bot must be live first'}
              onClick={() => setFormOpen(true)}
            >
              New batch of calls
            </Button>
          )}
          {!isLive && (
            <p className="dl-panel-sub">
              Calls can be queued only while the bot is live. Publish it (Edit → Go live), or resume it if it is
              paused, then come back here.
            </p>
          )}
        </div>
        {jobs.isLoading ? (
          <Loading label="Loading batches…" />
        ) : jobs.isError ? (
          <LoadError message={friendlyError(jobs.error, 'the batches of calls')} onRetry={() => void jobs.refetch()} />
        ) : list.length === 0 ? (
          <StatePanel icon={<PhoneOutgoing size={22} />} title="No calls queued yet">
            Paste a list of people, say what the calls are for, and pick when calling is allowed. The bot works
            through the list and records each outcome.
          </StatePanel>
        ) : (
          <div className="bab-tablewrap">
            <table className="bab-table">
              <caption className="bab-sr">Batches of calls</caption>
              <thead>
                <tr>
                  <th className="dl-th" scope="col">Batch</th>
                  <th className="dl-th" scope="col">Status</th>
                  <th className="dl-th" scope="col">Progress</th>
                  <th className="dl-th" scope="col">Created</th>
                </tr>
              </thead>
              <tbody>
                {list.map((j) => (
                  <tr key={j.id}>
                    <td>
                      <button type="button" className="bab-rowbtn" onClick={() => setJobId(j.id)}>
                        {j.name || `Batch ${j.id}`}
                      </button>
                      <div className="bab-faint bab-small" style={{ maxWidth: 360 }}>{j.purpose}</div>
                    </td>
                    <td>{jobStatusWords(j.status)}</td>
                    <td><JobProgress job={j} /></td>
                    <td>{fmtWhen(j.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <DoNotCallPanel customerId={customerId} mayWrite={mayWrite} />

      {formOpen && <JobFormModal open botId={botId} customerId={customerId} onClose={() => setFormOpen(false)} />}
      <JobDetailModal jobId={jobId} labels={labels} mayWrite={mayWrite} onClose={() => setJobId(null)} />
    </div>
  );
}
