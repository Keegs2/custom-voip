/**
 * JobFormModal — a new batch of calls for an Operations Worker bot
 * (`POST /bots/{id}/jobs`, contract B7): what the calls are for, which of
 * the customer's numbers to call from, who to call (pasted or typed), when
 * calling is allowed, and how hard to try. Contacts are parsed as you paste
 * with every unreadable line named, so nothing is silently dropped.
 */
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { BotJobDetail, IsoDay, JobContactInput, JobCreate } from '../../../../types/bots';
import { BOT_LIMITS } from '../../../../types/bots';
import { createJob, issuesFromError } from '../../../../api/bots';
import { listMyDids } from '../../../../api/didInventory';
import { Modal } from '../../../../components/ui/Modal';
import { Button } from '../../../../components/ui/Button';
import { Select } from '../../../../components/ui/Select';
import { useToast } from '../../../../components/ui/useToast';
import { BOTS_ROOT, stateError, useBotKeys } from '../../hooks';
import { DAYS, browserTimeZone, fmtNumber, forbiddenIn, hintedMessage, toE164 } from '../../format';
import { IssueLine, Notice } from '../states';
import { PhoneInput, Segmented, TimeZoneSelect } from '../fields/controls';

const MAX_CONTACTS = BOT_LIMITS.jobContacts;
const PURPOSE_MAX = BOT_LIMITS.jobPurpose;
const NOTES_MAX = BOT_LIMITS.jobNotes;
const NAME_MAX = BOT_LIMITS.jobContactName;
const MIDNIGHT = '24:00';

interface ParsedLine {
  line: number;
  contact: JobContactInput | null;
  problem: string | null;
}

/**
 * One contact per line: "name, number, notes" (tabs work too, so a column
 * copied from a spreadsheet pastes straight in). The server needs a name for
 * everyone, refuses the symbols $ { } [ ] | ` and drops repeated numbers
 * (keeping the first), so all three are checked here as you paste.
 */
function parseContacts(text: string): ParsedLine[] {
  return text
    .split(/\r?\n/)
    .map((raw, i) => ({ raw: raw.trim(), line: i + 1 }))
    .filter((l) => l.raw)
    .map(({ raw, line }) => {
      const parts = raw.split(/\t|,/).map((p) => p.trim());
      const numIdx = parts.findIndex((p) => toE164(p) !== null);
      if (numIdx < 0) return { line, contact: null, problem: 'no phone number we can read' };
      const number = toE164(parts[numIdx]) as string;
      const name = parts.slice(0, numIdx).join(' ').trim();
      const notes = parts.slice(numIdx + 1).join(', ').trim();
      if (!name) return { line, contact: null, problem: 'add the person’s name before the number' };
      if (name.length > NAME_MAX) return { line, contact: null, problem: `the name is longer than ${NAME_MAX} characters` };
      if (notes.length > NOTES_MAX) return { line, contact: null, problem: `the note is longer than ${NOTES_MAX} characters` };
      if (forbiddenIn(name) || forbiddenIn(notes)) {
        return { line, contact: null, problem: 'remove the symbols $ { } [ ] | or ` (write “dollars” for prices)' };
      }
      return { line, contact: { name, number, notes }, problem: null };
    });
}

interface JobFormModalProps {
  open: boolean;
  botId: number;
  customerId: number;
  onClose: () => void;
}

export function JobFormModal({ open, botId, customerId, onClose }: JobFormModalProps) {
  const keys = useBotKeys();
  const qc = useQueryClient();
  const { toastOk } = useToast();
  const [name, setName] = useState('');
  const [purpose, setPurpose] = useState('');
  const [callerId, setCallerId] = useState('');
  const [contactsText, setContactsText] = useState('');
  const [tz, setTz] = useState(browserTimeZone);
  const [start, setStart] = useState('09:00');
  const [end, setEnd] = useState('18:00');
  const [days, setDays] = useState<IsoDay[]>([1, 2, 3, 4, 5]);
  const [attempts, setAttempts] = useState('2');
  const [retry, setRetry] = useState('30');
  const [voicemail, setVoicemail] = useState<'yes' | 'no'>('no');
  const [tried, setTried] = useState(false);

  // Caller IDs: the customer's own assigned numbers (B7 rule). If the list
  // can't load, the number is typed instead.
  const numbers = useQuery({
    queryKey: keys.callerIds(customerId),
    queryFn: listMyDids,
    enabled: open,
    retry: false,
  });
  const callerIds = (numbers.data ?? []).filter(
    (n) => n.status === 'assigned' && (n.customer_id === undefined || n.customer_id === customerId),
  );

  const parsed = useMemo(() => parseContacts(contactsText), [contactsText]);
  const readable = parsed.filter((p) => p.contact).map((p) => p.contact as JobContactInput);
  // The server keeps the first of any repeated number; do the same, and say so.
  const good = readable.filter((c, i) => readable.findIndex((x) => x.number === c.number) === i);
  const repeats = readable.length - good.length;
  const bad = parsed.filter((p) => p.problem);

  const create = useMutation({
    mutationFn: (body: JobCreate) => createJob(botId, body),
    onSuccess: (job: BotJobDetail) => {
      void qc.invalidateQueries({ queryKey: [BOTS_ROOT] });
      const kept = job.contacts.length;
      const skipped = job.contacts.filter((c) => c.status === 'skipped_do_not_call').length;
      const queued = kept - skipped;
      toastOk(
        `Queued ${queued} ${queued === 1 ? 'call' : 'calls'}` +
          (skipped ? `; ${skipped} skipped (asked not to be called)` : '') +
          (repeats ? `; ${repeats} repeated ${repeats === 1 ? 'number' : 'numbers'} left out` : '') +
          '.',
      );
      onClose();
    },
  });
  const serverIssues = issuesFromError(create.error);

  const problems: string[] = [];
  if (!name.trim()) problems.push('Give the batch a name.');
  if (!purpose.trim()) problems.push('Say what the calls are for.');
  if (forbiddenIn(name) || forbiddenIn(purpose, true)) problems.push('Remove the symbols $ { } [ ] | or ` from the name or purpose (write “dollars” for prices).');
  if (!toE164(callerId)) problems.push('Pick the number to call from.');
  if (good.length === 0) problems.push('Add at least one person to call.');
  if (good.length > MAX_CONTACTS) problems.push(`One batch can hold ${MAX_CONTACTS} people; split the list.`);
  if (bad.length > 0) problems.push('Fix or remove the lines we couldn’t read.');
  if (days.length === 0) problems.push('Pick at least one day calls may be made.');
  if (end !== MIDNIGHT && start >= end) problems.push('The calling window must end after it starts, on the same day.');

  const submit = () => {
    setTried(true);
    if (problems.length) return;
    create.mutate({
      name: name.trim(),
      purpose: purpose.trim(),
      caller_id: toE164(callerId) as string,
      contacts: good,
      window: { time_zone: tz, start, end, days },
      max_attempts: Number(attempts),
      retry_minutes: Number(retry),
      leave_voicemail: voicemail === 'yes',
    });
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="New batch of calls"
      maxWidth="max-w-2xl"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button onClick={submit} loading={create.isPending}>
            {good.length ? `Queue ${good.length} ${good.length === 1 ? 'call' : 'calls'}` : 'Queue calls'}
          </Button>
        </>
      }
    >
      <div className="bab-scope bab-fields">
        <div className="bab-field">
          <label className="bab-label" htmlFor="bab-job-name">Name of this batch</label>
          <input id="bab-job-name" className="dl-input bab-input" value={name} maxLength={BOT_LIMITS.jobName} placeholder="Delivery confirmations, Dec 3" onChange={(e) => setName(e.target.value)} />
        </div>

        <div className="bab-field">
          <label className="bab-label" htmlFor="bab-job-purpose">What are the calls for?</label>
          <p className="bab-help" id="bab-job-purpose-help">
            In plain words, what the bot should tell or ask each person. For example: “Confirm tomorrow&apos;s
            delivery between 9 and 12, and ask if someone will be home.”
          </p>
          <textarea
            id="bab-job-purpose"
            className="dl-input bab-input"
            rows={3}
            value={purpose}
            maxLength={PURPOSE_MAX}
            aria-describedby="bab-job-purpose-help"
            onChange={(e) => setPurpose(e.target.value)}
          />
          <span className={`bab-counter${purpose.length > PURPOSE_MAX * 0.9 ? ' bab-counter--near' : ''}`}>{purpose.length} / {PURPOSE_MAX}</span>
        </div>

        <div className="bab-field">
          <label className="bab-label" htmlFor="bab-job-cid">Call from</label>
          <p className="bab-help">The number people see. It must be one of your account&apos;s numbers.</p>
          {callerIds.length > 0 ? (
            <Select
              id="bab-job-cid"
              className="dl-input bab-input"
              value={callerId}
              onChange={setCallerId}
              placeholder="Pick one of your numbers…"
              options={callerIds.map((n) => ({ value: n.did, label: fmtNumber(n.did), hint: n.product_type ?? undefined }))}
            />
          ) : (
            <>
              <PhoneInput id="bab-job-cid" value={callerId} onChange={setCallerId} />
              {numbers.isError && <p className="bab-help">Your numbers didn&apos;t load, so type the number instead.</p>}
            </>
          )}
        </div>

        <div className="bab-field">
          <label className="bab-label" htmlFor="bab-job-contacts">Who to call</label>
          <p className="bab-help" id="bab-job-contacts-help">
            One person per line: their name (needed), phone number, and an optional note the bot may mention. You can paste
            straight from a spreadsheet. Up to {MAX_CONTACTS}. People who asked not to be called are skipped
            automatically.
          </p>
          <textarea
            id="bab-job-contacts"
            className="dl-input bab-input bab-mono"
            rows={6}
            value={contactsText}
            placeholder={'Dana Lee, (617) 555-0111, order no. 4412\nSam Ortiz, 617-555-0123'}
            aria-describedby="bab-job-contacts-help"
            onChange={(e) => setContactsText(e.target.value)}
          />
          {parsed.length > 0 && (
            <p className="bab-help" role="status">
              {good.length} ready to call
              {repeats ? `, ${repeats} repeated ${repeats === 1 ? 'number' : 'numbers'} left out (we keep the first)` : ''}
              {bad.length ? `, ${bad.length} we couldn’t read` : ''}.
            </p>
          )}
          {bad.slice(0, 8).map((b) => (
            <IssueLine key={b.line}>Line {b.line}: {b.problem}.</IssueLine>
          ))}
          {bad.length > 8 && <IssueLine>…and {bad.length - 8} more lines.</IssueLine>}
          {good.length > 0 && (
            <div className="bab-paste-preview">
              <table className="bab-table">
                <caption className="bab-sr">People to call</caption>
                <thead>
                  <tr>
                    <th className="dl-th" scope="col">Name</th>
                    <th className="dl-th" scope="col">Number</th>
                    <th className="dl-th" scope="col">Note</th>
                  </tr>
                </thead>
                <tbody>
                  {good.slice(0, 50).map((c, i) => (
                    <tr key={i}>
                      <td>{c.name || '—'}</td>
                      <td className="bab-mono">{fmtNumber(c.number)}</td>
                      <td>{c.notes || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {good.length > 50 && <p className="bab-help" style={{ padding: '8px 16px' }}>…and {good.length - 50} more.</p>}
            </div>
          )}
        </div>

        <fieldset className="bab-field">
          <legend className="bab-label">When may the bot call?</legend>
          <div className="bab-input-row">
            <div>
              <label className="bab-sublabel" htmlFor="bab-job-tz">Time zone</label>
              <TimeZoneSelect id="bab-job-tz" value={tz} onChange={setTz} />
            </div>
          </div>
          <div className="bab-range">
            <label className="bab-sublabel" htmlFor="bab-job-start" style={{ margin: 0 }}>Between</label>
            <input id="bab-job-start" type="time" className="dl-input bab-input" value={start} onChange={(e) => setStart(e.target.value)} />
            <label className="bab-sublabel" htmlFor="bab-job-end" style={{ margin: 0 }}>and</label>
            <input
              id="bab-job-end"
              type="time"
              className="dl-input bab-input"
              value={end === MIDNIGHT ? '00:00' : end}
              onChange={(e) => setEnd(e.target.value === '00:00' ? MIDNIGHT : e.target.value)}
            />
            {end === MIDNIGHT && <span className="bab-faint bab-small">(midnight)</span>}
          </div>
          <div className="bab-presets" role="group" aria-label="Days calls may be made">
            {DAYS.map((d) => {
              const on = days.includes(d.day);
              return (
                <button
                  key={d.day}
                  type="button"
                  className="bab-chipbtn"
                  aria-pressed={on}
                  aria-label={d.long}
                  onClick={() => setDays(on ? days.filter((x) => x !== d.day) : [...days, d.day].sort((a, b) => a - b))}
                >
                  {d.short}
                </button>
              );
            })}
          </div>
        </fieldset>

        <div className="bab-input-row">
          <div>
            <label className="bab-sublabel" htmlFor="bab-job-attempts">If nobody answers, try</label>
            <Select
              id="bab-job-attempts"
              className="dl-input bab-input"
              value={attempts}
              onChange={setAttempts}
              options={[
                { value: '1', label: 'Once only' },
                { value: '2', label: 'Up to 2 times' },
                { value: '3', label: 'Up to 3 times' },
                { value: '5', label: 'Up to 5 times' },
              ]}
            />
          </div>
          <div>
            <label className="bab-sublabel" htmlFor="bab-job-retry">Wait between tries</label>
            <Select
              id="bab-job-retry"
              className="dl-input bab-input"
              value={retry}
              onChange={setRetry}
              disabled={attempts === '1'}
              options={[
                { value: '15', label: '15 minutes' },
                { value: '30', label: '30 minutes' },
                { value: '60', label: '1 hour' },
                { value: '120', label: '2 hours' },
                { value: '240', label: '4 hours' },
              ]}
            />
          </div>
        </div>

        <fieldset className="bab-field">
          <legend className="bab-label">If voicemail answers</legend>
          <Segmented
            name="bab-job-vm"
            value={voicemail}
            onChange={setVoicemail}
            options={[
              { value: 'no', label: 'Hang up, try again later' },
              { value: 'yes', label: 'Leave a short message' },
            ]}
          />
        </fieldset>

        {tried && problems.length > 0 && (
          <Notice tone="warn" live>
            {problems.map((p) => <div key={p}>{p}</div>)}
          </Notice>
        )}
        {create.isError && (
          <Notice tone="danger" live>
            {serverIssues.length
              ? serverIssues.map((i) => <div key={`${i.field}-${i.message}`}>{hintedMessage(i.code, i.message)}</div>)
              : stateError(create.error, 'these calls')}
          </Notice>
        )}
      </div>
    </Modal>
  );
}
