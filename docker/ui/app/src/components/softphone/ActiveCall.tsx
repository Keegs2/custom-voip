import { useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { MicOff, Pause, UserPlus, Users } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import {
  setOwnConferenceState,
  softphoneCallError,
  type CallConference,
  type CallConferenceMember,
} from '../../api/softphoneCalls';
import { useToast } from '../ui/Toast';
import { AddPersonPanel } from './AddPersonPanel';
import { callConferenceKey, useAddPersonStore, useCallConference } from './callConference';

const IconMic = ({ muted }: { muted: boolean }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 18, height: 18 }}>
    {muted ? (
      <>
        <path d="M12 18.75a6 6 0 0 0 6-6v-1.5m-6 7.5a6 6 0 0 1-6-6v-1.5m6 7.5v3.75m-3.75 0h7.5M12 15.75a3 3 0 0 1-3-3V4.5a3 3 0 1 1 6 0v8.25a3 3 0 0 1-3 3Z" strokeLinecap="round" strokeLinejoin="round" />
        <path d="m3 3 18 18" strokeLinecap="round" />
      </>
    ) : (
      <>
        <path d="M12 18.75a6 6 0 0 0 6-6v-1.5m-6 7.5a6 6 0 0 1-6-6v-1.5m6 7.5v3.75m-3.75 0h7.5M12 15.75a3 3 0 0 1-3-3V4.5a3 3 0 1 1 6 0v8.25a3 3 0 0 1-3 3Z" strokeLinecap="round" strokeLinejoin="round" />
      </>
    )}
  </svg>
);

const IconPause = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 18, height: 18 }}>
    <path d="M15.75 5.25v13.5m-7.5-13.5v13.5" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const IconPlay = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 18, height: 18 }}>
    <path d="M5.25 5.653c0-.856.917-1.398 1.667-.986l11.54 6.347a1.125 1.125 0 0 1 0 1.972l-11.54 6.347a1.125 1.125 0 0 1-1.667-.986V5.653Z" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const IconKeypad = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 18, height: 18 }}>
    <path d="M3.75 6A2.25 2.25 0 0 1 6 3.75h2.25A2.25 2.25 0 0 1 10.5 6v2.25a2.25 2.25 0 0 1-2.25 2.25H6a2.25 2.25 0 0 1-2.25-2.25V6ZM3.75 15.75A2.25 2.25 0 0 1 6 13.5h2.25a2.25 2.25 0 0 1 2.25 2.25V18a2.25 2.25 0 0 1-2.25 2.25H6A2.25 2.25 0 0 1 3.75 18v-2.25ZM13.5 6a2.25 2.25 0 0 1 2.25-2.25H18A2.25 2.25 0 0 1 20.25 6v2.25A2.25 2.25 0 0 1 18 10.5h-2.25a2.25 2.25 0 0 1-2.25-2.25V6ZM13.5 15.75a2.25 2.25 0 0 1 2.25-2.25H18a2.25 2.25 0 0 1 2.25 2.25V18A2.25 2.25 0 0 1 18 20.25h-2.25A2.25 2.25 0 0 1 13.5 18v-2.25Z" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

const IconPhone = () => (
  <svg viewBox="0 0 24 24" fill="currentColor" style={{ width: 20, height: 20 }}>
    <path fillRule="evenodd" d="M1.5 4.5a3 3 0 0 1 3-3h1.372c.86 0 1.61.586 1.819 1.42l1.105 4.423a1.875 1.875 0 0 1-.694 1.955l-1.293.97c-.135.101-.164.249-.126.352a11.285 11.285 0 0 0 6.697 6.697c.103.038.25.009.352-.126l.97-1.293a1.875 1.875 0 0 1 1.955-.694l4.423 1.105c.834.209 1.42.959 1.42 1.82V19.5a3 3 0 0 1-3 3h-2.25C8.552 22.5 1.5 15.448 1.5 6.75V4.5Z" clipRule="evenodd" />
  </svg>
);

function formatDuration(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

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
    return (
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', height: 200, color: 'var(--t-text-faint)', fontSize: '0.875rem' }}>
        No active call
      </div>
    );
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

  const STATE_LABELS: Record<string, string> = {
    idle:    'Idle',
    dialing: 'Dialing...',
    ringing: 'Ringing...',
    early:   'Connecting...',
    active:  conferenceHeld ? `On Hold — ${formatDuration(duration)}` : formatDuration(duration),
    held:    `On Hold — ${formatDuration(duration)}`,
    ended:   'Call ended',
  };
  const stateLabel = STATE_LABELS[state] ?? state;

  const displayName = remoteName && remoteName !== remoteNumber ? remoteName : null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', padding: '16px 0', gap: 20 }}>
      {/* Caller avatar */}
      <div style={{ position: 'relative' }}>
        <div
          style={{
            width: 72,
            height: 72,
            borderRadius: '50%',
            background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 25%, transparent) 0%, color-mix(in srgb, var(--t-violet) 25%, transparent) 100%)',
            border: '2px solid color-mix(in srgb, var(--t-violet) 30%, transparent)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: '1.75rem',
            color: 'var(--t-violet)',
            fontWeight: 700,
            // Pulse animation when ringing or dialing
            animation: (state === 'ringing' || state === 'dialing') ? 'pulse 1.5s ease-in-out infinite' : 'none',
          }}
        >
          {inConference ? <Users size={30} /> : (displayName ?? remoteNumber).charAt(0).toUpperCase()}
        </div>
        {/* State indicator dot */}
        <div
          style={{
            position: 'absolute',
            bottom: 2,
            right: 2,
            width: 14,
            height: 14,
            borderRadius: '50%',
            background: held ? 'var(--t-warn-solid)'
              : state === 'active' ? 'var(--t-ok-solid)'
              : state === 'ended' ? 'var(--t-danger-solid)'
              : 'var(--t-accent)',
            border: '2px solid var(--t-line)',
          }}
        />
      </div>

      {/* Caller info */}
      <div style={{ textAlign: 'center', display: 'flex', flexDirection: 'column', gap: 4 }}>
        {inConference ? (
          <>
            <div style={{ fontSize: '1.1rem', fontWeight: 700, color: 'var(--t-text)', letterSpacing: '-0.02em' }}>
              Conference call
            </div>
            <div style={{ fontSize: '0.875rem', color: 'var(--t-text-dim)', fontWeight: 600 }}>
              {conference.members.length} {conference.members.length === 1 ? 'person' : 'people'}
            </div>
          </>
        ) : (
          <>
            {displayName && (
              <div style={{ fontSize: '1.1rem', fontWeight: 700, color: 'var(--t-text)', letterSpacing: '-0.02em' }}>
                {displayName}
              </div>
            )}
            <div style={{ fontSize: displayName ? '0.875rem' : '1.1rem', color: displayName ? 'var(--t-text-dim)' : 'var(--t-text)', fontFamily: 'monospace', fontWeight: 600 }}>
              {remoteNumber}
            </div>
          </>
        )}
        <div style={{ fontSize: '0.8rem', color: state === 'active' && !held ? 'var(--t-ok-solid)' : 'var(--t-text-dim)', fontWeight: 600, letterSpacing: '0.02em', fontVariantNumeric: 'tabular-nums' }}>
          {stateLabel}
        </div>
      </div>

      {/* Who is on the call (once it is a conference) */}
      {inConference && <ConferenceRoster members={conference.members} />}

      {/* Control buttons */}
      {shownPanel === 'add' ? (
        <AddPersonPanel
          callId={callId}
          ownExtension={credentials?.extension ?? null}
          onCall={onCall}
          onClose={() => setPanel('controls')}
        />
      ) : shownPanel === 'controls' ? (
        <div style={{ display: 'flex', gap: 14, alignItems: 'center', justifyContent: 'center' }}>
          {/* Mute */}
          <ActionButton
            onClick={toggleMute}
            label={muted ? 'Unmute' : 'Mute'}
            active={muted}
            activeColor="var(--t-danger-fg)"
            disabled={state !== 'active' || conferenceHeld}
          >
            <IconMic muted={muted} />
          </ActionButton>

          {/* Hold / Unhold */}
          <ActionButton
            onClick={toggleHold}
            label={held ? 'Resume' : 'Hold'}
            active={held}
            activeColor="var(--t-warn-fg)"
            disabled={state !== 'active' && state !== 'held'}
          >
            {held ? <IconPlay /> : <IconPause />}
          </ActionButton>

          {/* Keypad toggle. Not in a conference: keypad tones are not passed
              between the people on it. */}
          {!inConference && (
            <ActionButton
              onClick={() => setPanel('dtmf')}
              label="Keypad"
              active={false}
              activeColor="var(--t-accent-text)"
              disabled={state !== 'active'}
            >
              <IconKeypad />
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
              activeColor="var(--t-accent-text)"
              disabled={!canAdd}
            >
              <UserPlus size={18} />
            </ActionButton>
          )}
        </div>
      ) : (
        <div style={{ width: '100%', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <button
            type="button"
            onClick={() => setPanel('controls')}
            className="sp-back-btn"
            style={{ background: 'none', border: 'none', color: 'var(--t-text-dim)', cursor: 'pointer', fontSize: '0.75rem', textAlign: 'left', padding: '0 4px' }}
          >
            ← Back to controls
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
        className="sp-hangup-btn"
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          width: 64,
          height: 64,
          borderRadius: '50%',
          background: 'linear-gradient(135deg, var(--t-danger-solid) 0%, var(--t-danger-solid) 100%)',
          border: 'none',
          color: 'var(--t-text-on-accent)',
          cursor: state === 'ended' ? 'not-allowed' : 'pointer',
          boxShadow: '0 4px 20px color-mix(in srgb, var(--t-danger-solid) 50%, transparent)',
          opacity: state === 'ended' ? 0.5 : 1,
        }}
      >
        {/* Rotated phone icon (hang up position) */}
        <div style={{ transform: 'rotate(135deg)' }}>
          <IconPhone />
        </div>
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
  activeColor: string;
  disabled?: boolean;
  children: React.ReactNode;
}

function ActionButton({ onClick, label, ariaLabel, active, activeColor, disabled, children }: ActionButtonProps) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
      <button
        type="button"
        onClick={onClick}
        aria-label={ariaLabel ?? label}
        aria-pressed={active}
        disabled={disabled}
        className="sp-action-btn"
        style={{
          width: 48,
          height: 48,
          borderRadius: '50%',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: active ? `color-mix(in srgb, ${activeColor} 13%, transparent)` : 'var(--t-pressed)',
          border: `1px solid ${active ? `color-mix(in srgb, ${activeColor} 31%, transparent)` : 'var(--t-pressed)'}`,
          color: active ? activeColor : 'var(--t-text-dim)',
          cursor: disabled ? 'not-allowed' : 'pointer',
          opacity: disabled ? 0.4 : 1,
          boxShadow: active ? `0 0 14px color-mix(in srgb, ${activeColor} 25%, transparent)` : 'none',
        }}
      >
        {children}
      </button>
      <span style={{ fontSize: '0.65rem', color: active ? activeColor : 'var(--t-text-faint)', fontWeight: 500 }}>
        {label}
      </span>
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
    <ul
      aria-label="People on this call"
      style={{ listStyle: 'none', margin: 0, padding: 0, width: '100%', display: 'flex', flexDirection: 'column', gap: 2 }}
    >
      {members.map((m) => {
        const { title, detail } = memberLabel(m);
        const speaking = m.talking && !m.muted && !m.on_hold;
        return (
          <li
            key={m.id}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              padding: '6px 8px',
              borderRadius: 8,
              background: 'var(--t-hover)',
              border: `1px solid ${speaking ? 'color-mix(in srgb, var(--t-ok-solid) 45%, transparent)' : 'var(--t-line-soft)'}`,
            }}
          >
            <span
              aria-hidden="true"
              style={{
                width: 8,
                height: 8,
                borderRadius: '50%',
                flexShrink: 0,
                background: speaking ? 'var(--t-ok-solid)' : 'var(--t-line-strong)',
              }}
            />
            <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              <span style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--t-text)' }}>{title}</span>
              {detail && (
                <span style={{ fontSize: '0.68rem', color: 'var(--t-text-faint)', marginLeft: 6 }}>{detail}</span>
              )}
            </span>
            {speaking && <span className="sr-only">speaking</span>}
            {m.on_hold ? (
              <span style={{ display: 'flex', alignItems: 'center', gap: 3, fontSize: '0.65rem', fontWeight: 600, color: 'var(--t-warn-fg)' }}>
                <Pause size={12} /> On hold
              </span>
            ) : m.muted ? (
              <span style={{ display: 'flex', alignItems: 'center', gap: 3, fontSize: '0.65rem', fontWeight: 600, color: 'var(--t-danger-fg)' }}>
                <MicOff size={12} /> Muted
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
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 6 }}>
      {DTMF_KEYS.map((k) => (
        <button
          key={k}
          type="button"
          onClick={() => sendDTMF(k)}
          aria-label={`DTMF ${k}`}
          className="sp-dtmf-key"
          style={{
            height: 40,
            borderRadius: 8,
            background: 'var(--t-hover)',
            border: '1px solid var(--t-line)',
            color: 'var(--t-text)',
            fontSize: '1rem',
            fontWeight: 600,
            cursor: 'pointer',
          }}
        >
          {k}
        </button>
      ))}
    </div>
  );
}
