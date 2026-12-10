/**
 * NumberModal — attach a number to Programmable Voice, or change how an
 * attached number behaves: what answers its calls (your own server, or a
 * flow you built and published), the fallback, and where status changes are
 * reported.
 */
import { useId, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import { Select, type SelectOption } from '../../../components/ui/Select';
import {
  PV_CALLBACK_EVENTS,
  type PvCallbackEvent,
  type PvHttpMethod,
  type PvNumber,
  type PvNumberCommonWrite,
  type PvNumberWrite,
} from '../../../types/pv';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { phone, webUrlOrNull } from '../format';
import { useAttachableNumbers, useIdempotencyKeys, useNumberChanges } from '../hooks';
import { useFlows } from '../flows/hooks';
import { CALLBACK_EVENT_WORDS } from '../labels';
import { usePvLink } from '../scope';
import { Empty, Notice, Problem, ReadState } from './bits';

const METHOD_OPTIONS: SelectOption<PvHttpMethod>[] = [
  { value: 'POST', label: 'POST', hint: 'Call details in the request body' },
  { value: 'GET', label: 'GET', hint: 'Call details in the address' },
];

function isCallbackEvent(value: string): value is PvCallbackEvent {
  return (PV_CALLBACK_EVENTS as readonly string[]).includes(value);
}

interface NumberModalProps {
  /** The number being changed; null to attach a new one. */
  number: PvNumber | null;
  onClose: () => void;
}

export function NumberModal({ number, onClose }: NumberModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const { attach, update } = useNumberChanges();
  const attachable = useAttachableNumbers(number === null);
  const idempotency = useIdempotencyKeys();
  const link = usePvLink();
  const flows = useFlows();
  const [answeredBy, setAnsweredBy] = useState<'server' | 'flow'>(number?.flow ? 'flow' : 'server');
  const [flowId, setFlowId] = useState(number?.flow?.id ?? '');
  const [did, setDid] = useState('');
  const [enabled, setEnabled] = useState(number?.enabled ?? true);
  const [voiceUrl, setVoiceUrl] = useState(number?.voiceUrl ?? '');
  const [voiceMethod, setVoiceMethod] = useState<PvHttpMethod>(number?.voiceMethod === 'GET' ? 'GET' : 'POST');
  const [fallbackUrl, setFallbackUrl] = useState(number?.fallbackUrl ?? '');
  const [statusCallback, setStatusCallback] = useState(number?.statusCallback ?? '');
  const [events, setEvents] = useState<PvCallbackEvent[]>(() => {
    const current = (number?.statusCallbackEvents ?? []).filter(isCallbackEvent);
    return current.length > 0 ? current : ['completed'];
  });
  const [tried, setTried] = useState(false);
  useDialogFocus(contentRef);

  // Only a published flow can answer a number. The flow already on the number stays choosable whatever the list says.
  const flowOptions = useMemo<SelectOption[]>(() => {
    const published = (flows.data ?? []).filter((flow) => flow.liveVersion !== null || flow.status === 'live');
    const options = published.map((flow) => ({ value: flow.id, label: flow.name }));
    const current = number?.flow ?? null;
    if (current !== null && !options.some((option) => option.value === current.id)) {
      options.unshift({ value: current.id, label: current.name });
    }
    return options;
  }, [flows.data, number]);
  const byFlow = answeredBy === 'flow';

  const attaching = number === null;
  const saving = attach.isPending || update.isPending;
  const failure = attach.error ?? update.error;
  const formId = `${id}-form`;
  const nothingToAttach = attaching && attachable.data?.length === 0;
  const formReady = !attaching || (attachable.data !== undefined && attachable.data.length > 0);

  const choices = attachable.data ?? [];
  const didOptions: SelectOption[] = choices.map((choice) => ({
    value: choice.did,
    label: phone(choice.did),
    hint: choice.label === choice.did ? undefined : choice.label,
    keywords: choice.did,
  }));
  const errors = {
    did: attaching && did === '' ? 'Choose the number to attach.' : null,
    voiceUrl: !byFlow && webUrlOrNull(voiceUrl) === null ? 'Enter the full web address, starting with https://.' : null,
    flow: byFlow && flowId === '' ? 'Choose the flow that answers this number.' : null,
    fallbackUrl:
      !byFlow && fallbackUrl.trim() !== '' && webUrlOrNull(fallbackUrl) === null
        ? 'Enter the full web address, or leave this empty.'
        : null,
    statusCallback:
      statusCallback.trim() !== '' && webUrlOrNull(statusCallback) === null
        ? 'Enter the full web address, or leave this empty.'
        : null,
    events: statusCallback.trim() !== '' && events.length === 0 ? 'Tick at least one status change to report.' : null,
  };
  const shown = (key: keyof typeof errors): string | null => (tried ? errors[key] : null);

  function close(): void {
    if (!saving) onClose();
  }

  function toggleEvent(event: PvCallbackEvent, on: boolean): void {
    setEvents((current) => PV_CALLBACK_EVENTS.filter((name) => (name === event ? on : current.includes(name))));
  }

  function submit(event: FormEvent): void {
    event.preventDefault();
    if (saving) return;
    setTried(true);
    const firstBad = (Object.keys(errors) as Array<keyof typeof errors>).find((key) => errors[key] !== null);
    if (firstBad !== undefined) {
      document.getElementById(`${id}-${firstBad}`)?.focus();
      return;
    }
    const common: PvNumberCommonWrite = {
      enabled,
      // A flow has no fallback address: the platform serves the flow itself.
      fallback_url: byFlow || fallbackUrl.trim() === '' ? null : fallbackUrl.trim(),
      status_callback: statusCallback.trim() === '' ? null : statusCallback.trim(),
      status_callback_events: events,
    };
    // One or the other, never both: choosing one clears the other on the number.
    const fields: PvNumberWrite = byFlow
      ? { ...common, flow_id: flowId }
      : { ...common, voice_url: voiceUrl.trim(), voice_method: voiceMethod };
    if (number !== null) {
      update.mutate({ did: number.did, fields }, { onSuccess: onClose });
      return;
    }
    attach.mutate(
      { did, fields, idempotencyKey: idempotency.keyFor({ did, fields }) },
      { onSuccess: onClose, onSettled: (_data, error) => idempotency.settle(error ?? undefined) },
    );
  }

  const urlField = (
    key: 'voiceUrl' | 'fallbackUrl' | 'statusCallback',
    label: string,
    value: string,
    onChange: (value: string) => void,
    help: string,
    placeholder: string,
  ) => {
    const error = shown(key);
    return (
      <div className="pv-field">
        <label className="dl-flabel" htmlFor={`${id}-${key}`}>{label}</label>
        <input
          id={`${id}-${key}`}
          data-autofocus={key === 'voiceUrl' && !attaching ? true : undefined}
          className="dl-input dl-input-mono"
          type="url"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          placeholder={placeholder}
          value={value}
          aria-invalid={error !== null}
          aria-describedby={`${id}-${key}-help`}
          onChange={(e) => onChange(e.target.value)}
        />
        <p id={`${id}-${key}-help`} className={error !== null ? 'pv-field-error' : 'dl-help'} role={error !== null ? 'alert' : undefined}>
          {error ?? help}
        </p>
      </div>
    );
  };

  return (
    <Modal
      open
      onClose={close}
      title={number === null ? 'Attach a number' : `Settings for ${phone(number.did)}`}
      maxWidth="max-w-2xl"
      footer={
        <>
          <Button variant="ghost" onClick={close} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form={formId} loading={saving} disabled={!formReady}>
            {attaching ? 'Attach number' : 'Save changes'}
          </Button>
        </>
      }
    >
      <div ref={contentRef}>
        {attaching && attachable.data === undefined && (
          <ReadState read={attachable} hasData={false} loadingLabel="Loading the numbers you can attach…" subject="The numbers" />
        )}
        {nothingToAttach && (
          <Empty>
            <strong>No numbers are assigned to this account yet.</strong>
            <span>An administrator assigns numbers to the account. Once one is assigned, it appears here to attach.</span>
          </Empty>
        )}
        <form id={formId} className="pv-fields" noValidate hidden={!formReady} onSubmit={submit}>
          {attaching && (
            <div className="pv-field">
              <label className="dl-flabel" htmlFor={`${id}-did`}>Number</label>
              <Select
                id={`${id}-did`}
                data-autofocus
                className="dl-input"
                value={did}
                onChange={setDid}
                options={didOptions}
                placeholder="Choose a number"
                invalid={shown('did') !== null}
                aria-describedby={`${id}-did-help`}
              />
              <p id={`${id}-did-help`} className={shown('did') !== null ? 'pv-field-error' : 'dl-help'} role={shown('did') !== null ? 'alert' : undefined}>
                {shown('did') ??
                  'The numbers assigned to this account that no product is using yet. Calls to the one you choose will be handled by your instructions.'}
              </p>
            </div>
          )}

          <fieldset className="pv-checks">
            <legend className="dl-flabel">What answers calls to this number</legend>
            <label className="pv-check pv-check--block">
              <input type="radio" name={`${id}-answered-by`} checked={!byFlow} onChange={() => setAnsweredBy('server')} />
              <span>
                <strong>My server.</strong> The platform asks your own web address what to do with each call.
              </span>
            </label>
            <label className="pv-check pv-check--block">
              <input type="radio" name={`${id}-answered-by`} checked={byFlow} onChange={() => setAnsweredBy('flow')} />
              <span>
                <strong>A flow I built.</strong> Calls follow a flow from the Flows tab. No server needed.
              </span>
            </label>
          </fieldset>

          {byFlow && (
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
                invalid={shown('flow') !== null}
                aria-describedby={`${id}-flow-help`}
              />
              <p id={`${id}-flow-help`} className={shown('flow') !== null ? 'pv-field-error' : 'dl-help'} role={shown('flow') !== null ? 'alert' : undefined}>
                {shown('flow') ?? (
                  <>
                    Only published flows are listed. The number always follows the flow&rsquo;s live version, so
                    publishing a change takes effect on the next call.{' '}
                    <Link to={link('/flows')} className="pv-link">Build a flow</Link>
                  </>
                )}
              </p>
              {flows.error !== null && <Notice tone="warn">Your flows could not be loaded. Close this and try again.</Notice>}
              {flows.data !== undefined && flowOptions.length === 0 && (
                <Notice>
                  You have no published flow yet. <Link to={link('/flows')} className="pv-link">Build one</Link>, publish
                  it, then choose it here.
                </Notice>
              )}
            </div>
          )}

          {!byFlow && (
          <div className="pv-field-row pv-field-row--wide-first">
            {urlField(
              'voiceUrl',
              'Voice URL',
              voiceUrl,
              setVoiceUrl,
              'When a call arrives, the platform asks this address what to do. Your server answers with a voice document.',
              'https://your-app.example.com/voice',
            )}
            <div className="pv-field">
              <label className="dl-flabel" htmlFor={`${id}-method`}>Method</label>
              <Select id={`${id}-method`} className="dl-input" value={voiceMethod} onChange={setVoiceMethod} options={METHOD_OPTIONS} />
            </div>
          </div>
          )}

          {!byFlow &&
            urlField(
              'fallbackUrl',
              'Fallback URL (optional)',
              fallbackUrl,
              setFallbackUrl,
              'Asked instead when the voice URL does not answer in time or answers with an error.',
              'https://backup.example.com/voice',
            )}

          {urlField(
            'statusCallback',
            'Status callback URL (optional)',
            statusCallback,
            setStatusCallback,
            'The platform reports the status changes ticked below to this address. Reports are queued and retried; each one is listed under Developers, Webhook deliveries.',
            'https://your-app.example.com/status',
          )}

          <fieldset className="pv-checks" disabled={statusCallback.trim() === ''}>
            <legend className="dl-flabel">Report when the call has</legend>
            <div className="pv-check-row">
              {PV_CALLBACK_EVENTS.map((event, index) => (
                <label key={event} className="pv-check">
                  <input
                    id={index === 0 ? `${id}-events` : undefined}
                    type="checkbox"
                    checked={events.includes(event)}
                    onChange={(e) => toggleEvent(event, e.target.checked)}
                  />
                  {CALLBACK_EVENT_WORDS[event]}
                </label>
              ))}
            </div>
            {shown('events') !== null && (
              <p className="pv-field-error" role="alert">{shown('events')}</p>
            )}
          </fieldset>

          <label className="pv-check pv-check--block">
            <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
            <span>
              <strong>Switched on.</strong> Calls to this number are handled, and calls can be placed from it. Switched
              off, callers are turned away.
            </span>
          </label>

          {failure !== null && <Problem error={failure} lead={attaching ? 'The number was not attached.' : 'The changes were not saved.'} />}
        </form>
      </div>
    </Modal>
  );
}
