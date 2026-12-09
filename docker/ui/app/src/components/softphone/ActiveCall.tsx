import { useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, Grip, Mic, MicOff, Pause, Phone, Play, UserPlus } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import {
  setOwnConferenceState,
  softphoneCallError,
  type CallConference,
  type CallConferenceMember,
} from '../../api/softphoneCalls';
import { useToast } from '../ui/Toast';
import { AddPersonPanel } from './AddPersonPanel';
import { Avatar } from './HubParts';
import { callConferenceKey, useAddPersonStore, useCallConference } from './callConference';
import { callPartyName, formatCallClock } from './hubData';

export function ActiveCallView() {
  const {
    activeCall,
    hangupCall,
    holdCall,
    unholdCall,
    muteCall,
    unmuteCall,
    credentials,
  } = useSoftphone();
  const { toastErr } = useToast();
  const queryClient = useQueryClient();

  // Which panel is under the call header: the buttons, the keypad, or the
  // "add a person" picker.
  const [panel, setPanel] = useState<'controls' | 'dtmf' | 'add'>('controls');
  // Whether this call is a conference (somebody added a person), and who is
  // on it. Null for calls that cannot be one, and until the API has answered.
  const conference = useCallConference(activeCall);
  const pendingInvite = useAddPersonStore((s) => s.pending);
  // Extensions already on the call: never offered again in the picker.
  const otherParty = activeCall?.remoteNumber ?? '';
  const onCall = useMemo(() => {
    const set = new Set<string>();
    if (conference?.in_conference) {
      for (const m of conference.members) if (m.kind === 'extension' && m.number) set.add(m.number);
    } else if (otherParty) {
      set.add(otherParty);
    }
    return set;
  }, [conference, otherParty]);

  if (!activeCall) {
    return <div className="sp-empty">No active call</div>;
  }

  const { state, remoteName, remoteNumber, duration, muted } = activeCall;
  const callId = activeCall.id;

  const inConference = conference?.in_conference === true;
  const me = inConference ? conference.members.find((m) => m.is_me) ?? null : null;
  // In a conference "hold" is kept by the media server (I cannot hear or be
  // heard; nothing is played to the others). On a two-party call it is the
  // softphone's own hold.
  const conferenceHeld = me?.on_hold === true;
  const held = activeCall.held || conferenceHeld;
  const inviting = pendingInvite !== null && pendingInvite.callId === callId;
  const canAdd = state === 'active' && !held && conference !== null && conference.can_add;
  // While somebody's phone is ringing the picker shows "Calling …".
  const shownPanel = inviting ? 'add' : panel;

  /** Tell the conference about my microphone / hold; the roster follows. */
  const pushOwnState = (next: { muted: boolean; held: boolean }) => {
    queryClient.setQueryData<CallConference>(callConferenceKey(callId), (prev) =>
      prev
        ? {
            ...prev,
            members: prev.members.map((m) =>
              m.is_me ? { ...m, muted: next.muted || next.held, on_hold: next.held } : m,
            ),
          }
        : prev,
    );
    setOwnConferenceState(callId, next)
      .catch((err: unknown) => {
        toastErr(softphoneCallError(err, 'That could not be changed on the call.'));
      })
      .finally(() => {
        void queryClient.invalidateQueries({ queryKey: callConferenceKey(callId) });
      });
  };

  const toggleMute = () => {
    if (muted) unmuteCall();
    else muteCall();
    // The microphone itself is switched in the browser; this lets the others
    // see it in their participant list.
    if (inConference) pushOwnState({ muted: !muted, held: conferenceHeld });
  };

  const toggleHold = () => {
    if (activeCall.held) {
      unholdCall(); // a hold placed before the call became a conference
    } else if (inConference) {
      pushOwnState({ muted, held: !conferenceHeld });
    } else {
      holdCall();
    }
  };

  const ringingOut = state === 'dialing' || state === 'ringing' || state === 'early';
  const tone = state === 'ended' ? 'danger' : held ? 'warn' : state === 'active' ? 'ok' : 'accent';
  const kicker =
    state === 'ended' ? 'Call ended'
    : held ? 'On hold'
    : ringingOut ? 'Calling…'
    : inConference ? 'Conference call'
    : 'On call';
  const displayName = remoteName && remoteName !== remoteNumber ? remoteName : null;
  const partyName = callPartyName(activeCall);

  return (
    <div className="sp-call" data-tone={tone === 'danger' ? undefined : tone} data-compact={shownPanel !== 'controls'}>
      {/* Who and what: scrolls by itself, so the controls and Hang up below
          are always on screen (a long conference list, a short window). */}
      <div className="sp-call__top">
      <div className="sp-call__kicker" data-tone={tone} role="status">{kicker}</div>

      {/* Who: avatar with the ringing rings while the far end has not answered */}
      {/* In a conference the list of people is the picture. */}
      {!inConference && (
      <div className="sp-call__stage">
        {ringingOut && (
          <>
            <span className="sp-ripple" />
            <span className="sp-ripple" />
            <span className="sp-ripple" />
          </>
        )}
        <Avatar name={partyName} size="lg" />
        <span className="sp-call__state-dot" data-tone={tone === 'accent' ? undefined : tone} aria-hidden="true" />
      </div>
      )}

      <div className="sp-call__who">
        {inConference ? (
          <>
            <div className="sp-call__name">Conference call</div>
            <div className="sp-call__number">
              {conference.members.length} {conference.members.length === 1 ? 'person' : 'people'}
            </div>
          </>
        ) : (
          <>
            <div className="sp-call__name">{displayName ?? remoteNumber}</div>
            {displayName && <div className="sp-call__number">{remoteNumber}</div>}
          </>
        )}
        {(state === 'active' || state === 'held') && (
          <div className="sp-call__timer" data-tone={held ? 'warn' : 'ok'}>{formatCallClock(duration)}</div>
        )}
      </div>

      {/* Who is on the call (once it is a conference) */}
      {inConference && <ConferenceRoster members={conference.members} />}
      </div>

      {/* Control buttons */}
      {shownPanel === 'add' ? (
        <AddPersonPanel
          callId={callId}
          ownExtension={credentials?.extension ?? null}
          onCall={onCall}
          onClose={() => setPanel('controls')}
        />
      ) : shownPanel === 'controls' ? (
        <div className="sp-call__controls">
          {/* Mute */}
          <ActionButton
            onClick={toggleMute}
            label={muted ? 'Unmute' : 'Mute'}
            active={muted}
            tone="danger"
            disabled={state !== 'active' || conferenceHeld}
          >
            {muted ? <MicOff size={20} /> : <Mic size={20} />}
          </ActionButton>

          {/* Hold / Unhold */}
          <ActionButton
            onClick={toggleHold}
            label={held ? 'Resume' : 'Hold'}
            active={held}
            tone="warn"
            disabled={state !== 'active' && state !== 'held'}
          >
            {held ? <Play size={20} /> : <Pause size={20} />}
          </ActionButton>

          {/* Keypad toggle. Not in a conference: keypad tones are not passed
              between the people on it. */}
          {!inConference && (
            <ActionButton
              onClick={() => setPanel('dtmf')}
              label="Keypad"
              active={false}
              disabled={state !== 'active'}
            >
              <Grip size={20} />
            </ActionButton>
          )}

          {/* Add a person (three-way calling). Shown once the server has
              said this call can take one. */}
          {conference !== null && (
            <ActionButton
              onClick={() => setPanel('add')}
              label="Add"
              ariaLabel="Add a person to this call"
              active={false}
              disabled={!canAdd}
            >
              <UserPlus size={20} />
            </ActionButton>
          )}
        </div>
      ) : (
        <div className="sp-call__sub">
          <button type="button" onClick={() => setPanel('controls')} className="sp-back-btn sp-hl">
            <ChevronLeft size={15} aria-hidden="true" />
            Back to controls
          </button>
          <DtmfPad />
        </div>
      )}

      {/* Hangup button */}
      <button
        type="button"
        onClick={hangupCall}
        aria-label={inConference ? 'Leave the call' : 'Hang up'}
        disabled={state === 'ended'}
        className="sp-hangup-btn sp-hl sp-hl--solid"
      >
        <Phone size={24} fill="currentColor" strokeWidth={0} aria-hidden="true" />
      </button>
    </div>
  );
}

/* ─── Helper: action button ──────────────────────────────── */

interface ActionButtonProps {
  onClick: () => void;
  label: string;
  /** Accessible name when the visible label is too short to say it. */
  ariaLabel?: string;
  active: boolean;
  /** The colour of the button while it is on. */
  tone?: 'danger' | 'warn';
  disabled?: boolean;
  children: React.ReactNode;
}

function ActionButton({ onClick, label, ariaLabel, active, tone, disabled, children }: ActionButtonProps) {
  return (
    <div className="sp-action">
      <button
        type="button"
        onClick={onClick}
        aria-label={ariaLabel ?? label}
        aria-pressed={active}
        disabled={disabled}
        data-tone={tone}
        className="sp-action-btn sp-hl"
      >
        {children}
      </button>
      <span aria-hidden="true">{label}</span>
    </div>
  );
}

/* ─── Conference: who is on the call ─────────────────────── */

function memberLabel(m: CallConferenceMember): { title: string; detail: string | null } {
  if (m.is_me) return { title: 'You', detail: m.number ? `Ext. ${m.number}` : null };
  if (m.kind === 'extension') {
    return m.name ? { title: m.name, detail: `Ext. ${m.number}` } : { title: `Ext. ${m.number}`, detail: null };
  }
  if (m.kind === 'external' && m.number) return { title: m.number, detail: 'Phone' };
  return { title: 'Caller', detail: null };
}

function ConferenceRoster({ members }: { members: CallConferenceMember[] }) {
  return (
    <ul aria-label="People on this call" className="sp-roster">
      {members.map((m) => {
        const { title, detail } = memberLabel(m);
        const speaking = m.talking && !m.muted && !m.on_hold;
        return (
          <li key={m.id} data-speaking={speaking}>
            <span className="sp-dot" data-tone={speaking ? 'ok' : undefined} aria-hidden="true" />
            <span className="sp-roster__name">
              {title}
              {detail && <small>{detail}</small>}
            </span>
            {speaking && <span className="sr-only">speaking</span>}
            {m.on_hold ? (
              <span className="sp-roster__flag" data-tone="warn">
                <Pause size={12} aria-hidden="true" /> On hold
              </span>
            ) : m.muted ? (
              <span className="sp-roster__flag" data-tone="danger">
                <MicOff size={12} aria-hidden="true" /> Muted
              </span>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

/* ─── DTMF pad inline (during active call) ───────────────── */

const DTMF_KEYS = ['1','2','3','4','5','6','7','8','9','*','0','#'];

function DtmfPad() {
  const { sendDTMF } = useSoftphone();
  return (
    <div className="sp-dtmf-grid">
      {DTMF_KEYS.map((k) => (
        <button
          key={k}
          type="button"
          onClick={() => sendDTMF(k)}
          aria-label={`DTMF ${k}`}
          className="sp-dtmf-key sp-hl"
        >
          {k}
        </button>
      ))}
    </div>
  );
}
