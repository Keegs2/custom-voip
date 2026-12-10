/**
 * First call — the shortest way to hear the product work: pick one of your
 * numbers, type your own phone number, and the platform calls it. What the
 * call does when you answer is a hosted greeting, a flow you built and
 * published, or your own server. The call page opens at once, while the
 * phone rings.
 */
import { useId, useMemo, useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { PhoneCall } from 'lucide-react';
import { createCall } from '../../../api/pv';
import { Button } from '../../../components/ui/Button';
import { Select, type SelectOption } from '../../../components/ui/Select';
import type { PvCallCreate, PvNumber } from '../../../types/pv';
import { phone, toE164, webUrlOrNull } from '../format';
import { useFlows } from '../flows/hooks';
import { useAccount, useIdempotencyKeys, useNumbers } from '../hooks';
import { callPath, usePvLink, usePvScope } from '../scope';
import { Notice, Panel, Problem, ReadState } from './bits';

interface FormProps {
  numbers: PvNumber[];
  /** The platform's hosted hello document; null when the API offers none. */
  helloUrl: string | null;
}

function FirstCallForm({ numbers, helloUrl }: FormProps) {
  const id = useId();
  const navigate = useNavigate();
  const link = usePvLink();
  const { apiCustomer } = usePvScope();
  const idempotency = useIdempotencyKeys();
  const [from, setFrom] = useState(numbers[0].did);
  const [to, setTo] = useState('');
  const flows = useFlows();
  const [what, setWhat] = useState<'hello' | 'flow' | 'server'>(helloUrl === null ? 'server' : 'hello');
  const [flowId, setFlowId] = useState('');
  // Until it is typed in, your own instructions are the chosen number's voice URL.
  const [typedUrl, setTypedUrl] = useState<string | null>(null);
  const [tried, setTried] = useState(false);
  const [placing, setPlacing] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);

  const options = useMemo<SelectOption[]>(
    () => numbers.map((number) => ({ value: number.did, label: phone(number.did), keywords: number.did })),
    [numbers],
  );
  const url = typedUrl ?? numbers.find((number) => number.did === from)?.voiceUrl ?? '';
  const toNumber = toE164(to);
  const ownUrl = what === 'server';
  const instructions = ownUrl ? webUrlOrNull(url) : helloUrl;
  // A call can only run a flow that is published.
  const flowOptions = useMemo<SelectOption[]>(
    () =>
      (flows.data ?? [])
        .filter((flow) => flow.liveVersion !== null || flow.status === 'live')
        .map((flow) => ({ value: flow.id, label: flow.name })),
    [flows.data],
  );
  const noFlows = flows.data !== undefined && flowOptions.length === 0;
  const toError = tried && toNumber === null ? 'Enter a phone number with its area code, for example +1 617 555 0100.' : null;
  const urlError = tried && ownUrl && instructions === null ? 'Enter the full web address, starting with https://.' : null;
  const flowError = tried && what === 'flow' && flowId === '' ? 'Choose the flow to run.' : null;

  async function submit(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (placing) return;
    setTried(true);
    if (toNumber === null) {
      document.getElementById(`${id}-to`)?.focus();
      return;
    }
    let body: PvCallCreate;
    if (what === 'flow') {
      if (flowId === '') {
        document.getElementById(`${id}-flow`)?.focus();
        return;
      }
      body = { from, to: toNumber, flow_id: flowId };
    } else {
      if (instructions === null) {
        document.getElementById(`${id}-url`)?.focus();
        return;
      }
      body = { from, to: toNumber, url: instructions };
    }
    setPlacing(true);
    setFailure(null);
    try {
      const call = await createCall(apiCustomer, body, idempotency.keyFor(body));
      idempotency.settle();
      navigate(link(callPath(call.callSid)));
    } catch (error) {
      idempotency.settle(error);
      setFailure(error);
      setPlacing(false);
    }
  }

  return (
    <form className="pv-fields" noValidate onSubmit={(event) => void submit(event)}>
      <div className="pv-field-row">
        <div className="pv-field">
          <label className="dl-flabel" htmlFor={`${id}-from`}>Call from</label>
          <Select id={`${id}-from`} className="dl-input" value={from} onChange={setFrom} options={options} />
          <p className="dl-help">One of your numbers. It is what your phone shows as the caller.</p>
        </div>
        <div className="pv-field">
          <label className="dl-flabel" htmlFor={`${id}-to`}>Your phone number</label>
          <input
            id={`${id}-to`}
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
      <fieldset className="pv-checks">
        <legend className="dl-flabel">What the call does when you answer</legend>
        {helloUrl !== null && (
          <label className="pv-check pv-check--block">
            <input type="radio" name={`${id}-what`} checked={what === 'hello'} onChange={() => setWhat('hello')} />
            <span>
              <strong>Say hello.</strong> The platform speaks a short greeting and hangs up. Nothing to set up.
            </span>
          </label>
        )}
        <label className="pv-check pv-check--block">
          <input type="radio" name={`${id}-what`} checked={what === 'flow'} disabled={noFlows} onChange={() => setWhat('flow')} />
          <span>
            <strong>Use a flow I built.</strong>{' '}
            {noFlows ? (
              <>
                You have no published flow yet. <Link to={link('/flows')} className="pv-link">Build a flow</Link> and
                publish it first.
              </>
            ) : (
              'The call follows one of your published flows.'
            )}
          </span>
        </label>
        <label className="pv-check pv-check--block">
          <input type="radio" name={`${id}-what`} checked={ownUrl} onChange={() => setWhat('server')} />
          <span>
            <strong>Follow my server&apos;s instructions.</strong> The platform asks your own URL what to do.
          </span>
        </label>
      </fieldset>
      {what === 'flow' && (
        <div className="pv-field">
          <label className="dl-flabel" htmlFor={`${id}-flow`}>Flow</label>
          <Select
            id={`${id}-flow`}
            className="dl-input"
            value={flowId}
            onChange={setFlowId}
            options={flowOptions}
            placeholder="Choose a flow"
            emptyText="No published flow yet"
            loading={flows.isPending}
            searchable="auto"
            invalid={flowError !== null}
            aria-describedby={`${id}-flow-help`}
          />
          <p id={`${id}-flow-help`} className={flowError !== null ? 'pv-field-error' : 'dl-help'} role={flowError !== null ? 'alert' : undefined}>
            {flowError ?? 'When you answer, the call runs the live version of this flow. To try changes you have not published, use “Call my phone with this flow” in the builder.'}
          </p>
        </div>
      )}
      {ownUrl && (
        <div className="pv-field">
          <label className="dl-flabel" htmlFor={`${id}-url`}>Instructions URL</label>
          <input
            id={`${id}-url`}
            className="dl-input dl-input-mono"
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            placeholder="https://your-app.example.com/voice"
            value={url}
            aria-invalid={urlError !== null}
            aria-describedby={`${id}-url-help`}
            onChange={(event) => setTypedUrl(event.target.value)}
          />
          <p id={`${id}-url-help`} className={urlError !== null ? 'pv-field-error' : 'dl-help'} role={urlError !== null ? 'alert' : undefined}>
            {urlError ??
              'When you answer, the platform asks this address what to do (say something, play audio, ask for a key press). It starts as the voice URL of the number you chose.'}
          </p>
        </div>
      )}
      {failure !== null && <Problem error={failure} lead="The call was not placed." />}
      <div className="pv-form-actions">
        <Button type="submit" loading={placing} icon={<PhoneCall size={14} aria-hidden="true" />}>
          Call my phone
        </Button>
        <span className="dl-help">The call page opens while your phone rings. The call is charged like any other.</span>
      </div>
    </form>
  );
}

export function FirstCallPanel() {
  // ALL hooks unconditionally at the top (React #310).
  const { mayWrite } = usePvScope();
  const link = usePvLink();
  const numbers = useNumbers();
  const account = useAccount();
  const usable = useMemo(() => (numbers.data ?? []).filter((number) => number.enabled), [numbers.data]);

  let body;
  if (numbers.data === undefined) {
    body = <ReadState read={numbers} hasData={false} loadingLabel="Loading your numbers…" subject="Your numbers" />;
  } else if (!mayWrite) {
    body = <Notice>Your sign-in is read-only, so it cannot place calls.</Notice>;
  } else if (numbers.data.length === 0) {
    body = (
      <Notice>
        A call needs one of your numbers to come from, and none is attached to Programmable Voice yet.{' '}
        <Link to={link('/numbers')} className="pv-link">Attach a number</Link> first.
      </Notice>
    );
  } else if (usable.length === 0) {
    body = (
      <Notice tone="warn">
        All of your numbers are switched off. <Link to={link('/numbers')} className="pv-link">Switch one on</Link> to
        place a call from it.
      </Notice>
    );
  } else {
    // The form opens once the account has answered (or failed), so it knows whether a hello message is on offer.
    body = account.isPending ? (
      <ReadState read={account} hasData={false} loadingLabel="Loading…" subject="The account" />
    ) : (
      <FirstCallForm numbers={usable} helloUrl={account.data?.helloUrl ?? null} />
    );
  }

  return (
    <Panel title="Make your first call" sub="Have the platform call your own phone, and watch every step as it happens.">
      {body}
    </Panel>
  );
}
