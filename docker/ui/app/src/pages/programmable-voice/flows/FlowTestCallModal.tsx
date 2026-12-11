/**
 * "Call my phone with this flow" — rings your own phone and runs the draft
 * as it is on the canvas, so a flow can be heard before it is published.
 * The call is followed here; its page has every step.
 */
import { useId, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { PhoneCall } from 'lucide-react';
import { createCall } from '../../../api/pv';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { Select, type SelectOption } from '../../../components/ui/Select';
import type { PvCallCreate } from '../../../types/pv';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { CallStatusPill, Notice, Problem, ReadState } from '../components/bits';
import { phone, toE164 } from '../format';
import { useCall, useIdempotencyKeys, useNumbers } from '../hooks';
import { callStatusWords } from '../labels';
import { callPath, usePvLink, usePvScope } from '../scope';

/** The call that was placed, followed until it ends. */
function PlacedCall({ callSid, to }: { callSid: string; to: string }) {
  const link = usePvLink();
  const call = useCall(callSid);
  const status = call.data?.status ?? 'queued';
  return (
    <div className="pvf-placed" role="status">
      <div className="pvf-placed-line">
        <span className="pv-strong">Calling {phone(to)}</span>
        <CallStatusPill status={status} />
      </div>
      <p className="pv-text">{callStatusWords(status).meaning}</p>
      <Link to={link(callPath(callSid))} className="pv-link" target="_blank" rel="noreferrer">
        Open the call page in a new tab
      </Link>
    </div>
  );
}

interface FlowTestCallModalProps {
  flowId: string;
  /** How many things must be fixed before the flow can be published; a test call may stumble on them. */
  errors: number;
  /** Saves whatever is not saved; resolves false when that failed. */
  flush: () => Promise<boolean>;
  /** The phone number typed last time, so it is not typed again. */
  rememberedTo: string;
  onRemember: (to: string) => void;
  onClose: () => void;
}

export function FlowTestCallModal({ flowId, errors, flush, rememberedTo, onRemember, onClose }: FlowTestCallModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const { apiCustomer } = usePvScope();
  const link = usePvLink();
  const numbers = useNumbers();
  const idempotency = useIdempotencyKeys();
  const [from, setFrom] = useState('');
  const [to, setTo] = useState(rememberedTo);
  const [tried, setTried] = useState(false);
  const [placing, setPlacing] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [placed, setPlaced] = useState<{ callSid: string; to: string } | null>(null);
  useDialogFocus(contentRef);

  const usable = useMemo(() => (numbers.data ?? []).filter((number) => number.enabled), [numbers.data]);
  const options = useMemo<SelectOption[]>(
    () => usable.map((number) => ({ value: number.did, label: phone(number.did), keywords: number.did })),
    [usable],
  );
  const chosenFrom = from !== '' ? from : (usable[0]?.did ?? '');
  const toNumber = toE164(to);
  const toError = tried && toNumber === null ? 'Enter a phone number with its area code, for example +1 617 555 0100.' : null;
  const formId = `${id}-form`;
  const ready = numbers.data !== undefined && usable.length > 0;

  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (placing) return;
    setTried(true);
    if (toNumber === null || chosenFrom === '') {
      document.getElementById(`${id}-to`)?.focus();
      return;
    }
    setPlacing(true);
    setFailure(null);
    setPlaced(null);
    onRemember(to);
    try {
      if (!(await flush())) throw new Error('Your latest changes could not be saved, so the call was not placed. Try again.');
      const body: PvCallCreate = { from: chosenFrom, to: toNumber, flow_id: flowId, flow_draft: true };
      const call = await createCall(apiCustomer, body, idempotency.keyFor(body));
      idempotency.settle();
      setPlaced({ callSid: call.callSid, to: toNumber });
    } catch (error) {
      idempotency.settle(error);
      setFailure(error);
    } finally {
      setPlacing(false);
    }
  }

  return (
    <Modal
      open
      onClose={() => {
        if (!placing) onClose();
      }}
      title="Call my phone with this flow"
      maxWidth="max-w-xl"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={placing}>
            Close
          </Button>
          <Button type="submit" form={formId} loading={placing} disabled={!ready} icon={<PhoneCall size={14} aria-hidden="true" />}>
            {placed === null ? 'Call my phone' : 'Call again'}
          </Button>
        </>
      }
    >
      <div ref={contentRef} className="pv-fields">
        <p className="pv-text">
          Your phone rings, and when you answer, the flow runs as it is on the canvas now, published or not. Callers
          to your numbers are not affected. The call is charged like any other.
        </p>
        {errors > 0 && (
          <Notice tone="warn">
            {errors === 1 ? 'One thing' : `${errors} things`} under Checks still need fixing. The call may not get past
            the block that has the problem.
          </Notice>
        )}
        {numbers.data === undefined && (
          <ReadState read={numbers} hasData={false} loadingLabel="Loading your numbers…" subject="Your numbers" />
        )}
        {numbers.data !== undefined && usable.length === 0 && (
          <Notice>
            A call needs one of your numbers to come from, and none is attached and switched on.{' '}
            <Link to={link('/numbers')} className="pv-link" target="_blank" rel="noreferrer">Attach a number</Link>{' '}
            first.
          </Notice>
        )}
        <form id={formId} className="pv-fields" noValidate hidden={!ready} onSubmit={(event) => void submit(event)}>
          <div className="pv-field-row">
            <div className="pv-field">
              <label className="dl-flabel" htmlFor={`${id}-from`}>Call from</label>
              <Select id={`${id}-from`} className="dl-input" value={chosenFrom} onChange={setFrom} options={options} />
              <p className="dl-help">One of your numbers. It is what your phone shows as the caller.</p>
            </div>
            <div className="pv-field">
              <label className="dl-flabel" htmlFor={`${id}-to`}>Your phone number</label>
              <input
                id={`${id}-to`}
                data-autofocus
                className="dl-input"
                type="tel"
                inputMode="tel"
                autoComplete="tel"
                placeholder="+1 617 555 0100"
                value={to}
                aria-invalid={toError !== null}
                aria-describedby={`${id}-to-help`}
                onChange={(event) => setTo(event.target.value)}
              />
              <p id={`${id}-to-help`} className={toError !== null ? 'pv-field-error' : 'dl-help'} role={toError !== null ? 'alert' : undefined}>
                {toError ?? 'The phone that will ring.'}
              </p>
            </div>
          </div>
        </form>
        {failure !== null && <Problem error={failure} lead="The call was not placed." />}
        {placed !== null && <PlacedCall key={placed.callSid} callSid={placed.callSid} to={placed.to} />}
      </div>
    </Modal>
  );
}
