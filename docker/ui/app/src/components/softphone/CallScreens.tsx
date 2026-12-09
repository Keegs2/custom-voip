import { ChevronRight, MicOff, Phone } from 'lucide-react';
import type { ActiveCall } from '../../types/softphone';
import { Avatar } from './HubParts';
import { callPartyName, formatCallClock } from './hubData';

/* ─── Incoming call: the whole screen, whatever tab was open ─ */

interface IncomingCallScreenProps {
  call: ActiveCall;
  onAnswer: () => void;
  onDecline: () => void;
}

export function IncomingCallScreen({ call, onAnswer, onDecline }: IncomingCallScreenProps) {
  const name = callPartyName(call);
  const hasName = name !== call.remoteNumber;
  return (
    <section className="sp-incoming" aria-label="Incoming call" role="alertdialog" aria-live="assertive">
      <div className="sp-call__kicker" data-tone="ok">Incoming call</div>
      <div className="sp-call__stage">
        <span className="sp-ripple" data-tone="ok" />
        <span className="sp-ripple" data-tone="ok" />
        <span className="sp-ripple" data-tone="ok" />
        <Avatar name={name} size="lg" tone="ok" />
      </div>
      <div className="sp-call__who">
        <div className="sp-call__name">{name}</div>
        {hasName && <div className="sp-call__number">{call.remoteNumber}</div>}
      </div>
      <div className="sp-incoming__actions">
        <div className="sp-action">
          <button type="button" onClick={onDecline} aria-label="Decline incoming call" className="sp-reject-btn sp-hl sp-hl--solid">
            <Phone size={24} fill="currentColor" strokeWidth={0} aria-hidden="true" />
          </button>
          <span aria-hidden="true">Decline</span>
        </div>
        <div className="sp-action">
          <button type="button" onClick={onAnswer} aria-label="Answer incoming call" className="sp-answer-btn sp-hl sp-hl--solid">
            <Phone size={24} fill="currentColor" strokeWidth={0} aria-hidden="true" />
          </button>
          <span aria-hidden="true">Answer</span>
        </div>
      </div>
    </section>
  );
}

/* ─── The bar that takes you back to the call ────────────────
 * Shown above every tab while a call is up and the user is looking at
 * something else (contacts, chat …). One tap returns to the call screen. */

interface InCallBarProps {
  call: ActiveCall;
  onReturn: () => void;
}

export function InCallBar({ call, onReturn }: InCallBarProps) {
  const name = callPartyName(call);
  const held = call.held || call.state === 'held';
  const status =
    call.state === 'ended' ? 'Call ended'
    : held ? 'On hold'
    : call.state === 'active' ? formatCallClock(call.duration)
    : 'Calling…';
  return (
    <button
      type="button"
      className="sp-callbar"
      data-tone={held ? 'warn' : undefined}
      onClick={onReturn}
      aria-label={`Return to the call with ${name}`}
    >
      <span className="sp-dot" data-tone={held ? 'warn' : 'ok'} data-pulse={!held} aria-hidden="true" />
      <span className="sp-callbar__name">{name}</span>
      {call.muted && <MicOff size={13} aria-label="Muted" />}
      <span className="sp-callbar__time">{status}</span>
      <span className="sp-callbar__cta" aria-hidden="true">
        Return
        <ChevronRight size={13} />
      </span>
    </button>
  );
}
