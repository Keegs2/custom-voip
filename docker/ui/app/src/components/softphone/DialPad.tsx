import { useState, useCallback, type KeyboardEvent } from 'react';
import { Delete, Phone, PhoneOff } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import { EmptyState } from './HubParts';

const KEYS: { label: string; sub?: string }[] = [
  { label: '1', sub: '' },
  { label: '2', sub: 'ABC' },
  { label: '3', sub: 'DEF' },
  { label: '4', sub: 'GHI' },
  { label: '5', sub: 'JKL' },
  { label: '6', sub: 'MNO' },
  { label: '7', sub: 'PQRS' },
  { label: '8', sub: 'TUV' },
  { label: '9', sub: 'WXYZ' },
  { label: '*', sub: '' },
  { label: '0', sub: '+' },
  { label: '#', sub: '' },
];

interface DialPadProps {
  /** The user has no extension: explain instead of offering a keypad. */
  noPhoneLine?: boolean;
}

export function DialPad({ noPhoneLine = false }: DialPadProps) {
  const { makeCall, activeCall, connectionState, sendDTMF } = useSoftphone();
  const [number, setNumber] = useState('');
  const [isDialing, setIsDialing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // During an active call, the dial pad sends DTMF instead of placing a new call
  const isInCall = activeCall !== null && activeCall.state === 'active';
  // Any call that has not ended: one call at a time, so no second one from here.
  const hasCall = activeCall !== null && activeCall.state !== 'ended';

  const handleKey = useCallback((digit: string) => {
    if (isInCall) {
      sendDTMF(digit);
      setNumber((prev) => prev + digit);
      return;
    }
    setNumber((prev) => prev + digit);
    setError(null);
  }, [isInCall, sendDTMF]);

  const handleBackspace = useCallback(() => {
    setNumber((prev) => prev.slice(0, -1));
  }, []);

  const handleCall = useCallback(async () => {
    const trimmed = number.trim();
    if (!trimmed || isDialing) return;
    if (connectionState !== 'registered') {
      setError('The softphone is not connected yet. Please wait.');
      return;
    }

    setIsDialing(true);
    setError(null);
    // makeCall never rejects: on failure it has rolled the call state back and
    // shown the reason; the number stays in the field so it can be retried.
    const callId = await makeCall(trimmed);
    if (callId) setNumber('');
    setIsDialing(false);
  }, [number, isDialing, connectionState, makeCall]);

  const handleInputKeyDown = useCallback((e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') void handleCall();
  }, [handleCall]);

  if (noPhoneLine) {
    return (
      <EmptyState icon={<PhoneOff size={24} />} title="No phone line">
        Your account can chat and see contacts, but it has no extension for
        calls. Ask your administrator to assign one.
      </EmptyState>
    );
  }

  const isCallable = connectionState === 'registered' && !isDialing && !hasCall;
  const canDial = isCallable && number.trim().length > 0;

  return (
    <div className="sp-dial">
      <div className="sp-dial-display">
        <input
          type="tel"
          className="sp-dial-input"
          value={number}
          onChange={(e) => setNumber(e.target.value)}
          onKeyDown={handleInputKeyDown}
          placeholder={isInCall ? 'Send tones to the call' : 'Enter a number or extension'}
          aria-label="Phone number input"
        />
        {number.length > 0 && (
          <button
            type="button"
            onClick={handleBackspace}
            aria-label="Delete last digit"
            className="sp-iconbtn sp-iconbtn--ghost sp-hl"
          >
            <Delete size={18} aria-hidden="true" />
          </button>
        )}
      </div>

      {error && <div className="sp-note" data-tone="danger" role="alert">{error}</div>}

      <div className="sp-dial-grid">
        {KEYS.map(({ label, sub }) => (
          <button
            key={label}
            type="button"
            onClick={() => handleKey(label)}
            aria-label={isInCall ? `Send tone ${label}` : `Dial ${label}`}
            className="sp-dial-key sp-hl"
          >
            <b>{label}</b>
            <small aria-hidden="true">{sub}</small>
          </button>
        ))}
      </div>

      {!hasCall && (
        <div className="sp-dial-foot">
          <button
            type="button"
            onClick={() => void handleCall()}
            disabled={!canDial}
            aria-label="Make call"
            className="sp-call-btn sp-hl sp-hl--solid"
          >
            <Phone size={19} aria-hidden="true" />
            {isDialing ? 'Calling…' : 'Call'}
          </button>
        </div>
      )}

      {connectionState !== 'registered' && (
        <div className="sp-note" role="status">
          {connectionState === 'connecting' || connectionState === 'connected'
            ? 'Connecting to the voice service…'
            : 'The voice service is not reachable. Retrying.'}
        </div>
      )}
    </div>
  );
}
