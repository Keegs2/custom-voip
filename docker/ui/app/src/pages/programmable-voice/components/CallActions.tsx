/**
 * Control of a live call: hang up, send it to new instructions, or play key
 * tones into it. Shown only while the call is live.
 */
import { useId, useState, type FormEvent } from 'react';
import { PhoneOff } from 'lucide-react';
import { Button } from '../../../components/ui/Button';
import { Select, type SelectOption } from '../../../components/ui/Select';
import { useToast } from '../../../components/ui/useToast';
import type { PvCall, PvHttpMethod } from '../../../types/pv';
import { ConfirmModal } from '../../admin/user-detail/components/ConfirmModal';
import { describePvError } from '../errors';
import { webUrlOrNull } from '../format';
import { useCallAction } from '../hooks';
import { Panel, Problem } from './bits';

const METHOD_OPTIONS: SelectOption<PvHttpMethod>[] = [
  { value: 'POST', label: 'POST' },
  { value: 'GET', label: 'GET' },
];

/** Key tones the API accepts: 0 to 9, A to D, star and hash; at most 64. */
const DIGITS = /^[0-9A-D*#]{1,64}$/;

export function CallActions({ call }: { call: PvCall }) {
  // ALL hooks unconditionally at the top (React #310).
  const id = useId();
  const { toastOk } = useToast();
  const action = useCallAction(call.callSid);
  const [confirmHangup, setConfirmHangup] = useState(false);
  const [url, setUrl] = useState('');
  const [method, setMethod] = useState<PvHttpMethod>('POST');
  const [digits, setDigits] = useState('');
  const [fieldError, setFieldError] = useState<{ field: 'url' | 'digits'; message: string } | null>(null);

  // The API redirects and sends keys only on an answered call; a call that is still ringing can only be hung up.
  const answered = call.status === 'in-progress';
  const sending = action.isPending ? action.variables.action : null;
  // The hang-up's own failure is shown in its dialog.
  const failure = action.error !== null && action.variables?.action !== 'hangup' ? action.error : null;

  function redirect(event: FormEvent): void {
    event.preventDefault();
    const target = webUrlOrNull(url);
    if (target === null) {
      setFieldError({ field: 'url', message: 'Enter the full web address, starting with https://.' });
      document.getElementById(`${id}-url`)?.focus();
      return;
    }
    setFieldError(null);
    action.mutate(
      { action: 'redirect', url: target, method },
      {
        onSuccess: () => {
          setUrl('');
          toastOk('The call was sent to the new instructions.');
        },
      },
    );
  }

  function sendDigits(event: FormEvent): void {
    event.preventDefault();
    if (!DIGITS.test(digits)) {
      setFieldError({ field: 'digits', message: 'Use the keys 0 to 9, A to D, * and #.' });
      document.getElementById(`${id}-digits`)?.focus();
      return;
    }
    setFieldError(null);
    action.mutate(
      { action: 'send_digits', digits },
      {
        onSuccess: () => {
          setDigits('');
          toastOk('The key tones were sent.');
        },
      },
    );
  }

  const urlError = fieldError?.field === 'url' ? fieldError.message : null;
  const digitsError = fieldError?.field === 'digits' ? fieldError.message : null;

  return (
    <Panel title="Control this call" sub="These act on the call right now.">
      <div className="pv-fields">
        {!answered && (
          <p className="pv-text">
            Until the call is answered it can only be hung up. Sending it to new instructions and pressing keys
            appear here once it is answered.
          </p>
        )}
        {answered && (
          <>
            <form className="pv-field" noValidate onSubmit={redirect}>
              <label className="dl-flabel" htmlFor={`${id}-url`}>Send the call to new instructions</label>
              <div className="pv-inline-form pv-inline-form--stack">
                <input
                  id={`${id}-url`}
                  className="dl-input dl-input-mono"
                  type="url"
                  inputMode="url"
                  autoComplete="off"
                  spellCheck={false}
                  placeholder="https://your-app.example.com/next"
                  value={url}
                  aria-invalid={urlError !== null}
                  aria-describedby={`${id}-url-help`}
                  onChange={(e) => setUrl(e.target.value)}
                />
                <Select aria-label="Method" className="dl-input pv-method-select" value={method} onChange={setMethod} options={METHOD_OPTIONS} />
                <Button type="submit" variant="ghost" loading={sending === 'redirect'} disabled={action.isPending}>
                  Redirect
                </Button>
              </div>
              <p id={`${id}-url-help`} className={urlError !== null ? 'pv-field-error' : 'dl-help'} role={urlError !== null ? 'alert' : undefined}>
                {urlError ?? 'The call stops what it is doing and asks this address what to do next.'}
              </p>
            </form>

            <form className="pv-field" noValidate onSubmit={sendDigits}>
              <label className="dl-flabel" htmlFor={`${id}-digits`}>Press keys on the call</label>
              <div className="pv-inline-form">
                <input
                  id={`${id}-digits`}
                  className="dl-input dl-input-mono"
                  inputMode="tel"
                  autoComplete="off"
                  placeholder="1234#"
                  maxLength={64}
                  value={digits}
                  aria-invalid={digitsError !== null}
                  aria-describedby={`${id}-digits-help`}
                  onChange={(e) => setDigits(e.target.value.replace(/\s/g, '').toUpperCase())}
                />
                <Button type="submit" variant="ghost" loading={sending === 'send_digits'} disabled={action.isPending}>
                  Send
                </Button>
              </div>
              <p id={`${id}-digits-help`} className={digitsError !== null ? 'pv-field-error' : 'dl-help'} role={digitsError !== null ? 'alert' : undefined}>
                {digitsError ?? 'Plays these key tones into the call, as if they were pressed on a phone.'}
              </p>
            </form>
          </>
        )}

        {failure !== null && <Problem error={failure} lead="That did not go through." />}

        <div className="pv-form-actions">
          <Button variant="danger" icon={<PhoneOff size={14} aria-hidden="true" />} disabled={action.isPending} onClick={() => { action.reset(); setConfirmHangup(true); }}>
            Hang up
          </Button>
        </div>
      </div>

      {confirmHangup && (
        <ConfirmModal
          title="Hang up this call?"
          confirmLabel="Hang up"
          busy={sending === 'hangup'}
          error={action.error !== null && action.variables?.action === 'hangup' ? describePvError(action.error).message : null}
          onConfirm={() =>
            action.mutate(
              { action: 'hangup' },
              {
                onSuccess: () => {
                  setConfirmHangup(false);
                  toastOk('The call is being hung up.');
                },
              },
            )
          }
          onClose={() => setConfirmHangup(false)}
        >
          <p className="pv-text">Both sides are disconnected at once. This cannot be undone.</p>
        </ConfirmModal>
      )}
    </Panel>
  );
}
