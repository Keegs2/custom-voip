/**
 * ConferenceRoom — the meeting room overlay: a lobby (camera / microphone
 * preview), then the meeting itself.
 *
 * VIDEO — ONE composited picture, never a stream per person.
 *   The media server is an MCU: it draws every participant's camera into one
 *   canvas and sends that single picture to everybody (conference profile
 *   `video`, video-mode=mux; layouts in conference_layouts.conf.xml). The
 *   browser therefore receives exactly ONE remote video stream, and this
 *   component shows it ONCE, whole. It must never be put into several tiles:
 *   that is what showed one person in two tiles.
 *
 *   Who is in the picture comes from the live status (`on_canvas`): cameras
 *   that are on, or only the sharer while a screen is shared. Everybody else
 *   (camera off, joined by phone) is listed in the strip under the picture.
 *
 * EVERYONE ONCE — including the viewer.
 *   The picture is the same for everybody, so the viewer's own camera is in
 *   it like anyone else's. There is no second, separate preview of it: the
 *   small own-camera box in the strip appears only while the viewer is NOT in
 *   the picture (camera off, or somebody else's screen fills it).
 *
 * SHARING A SCREEN — the sharer does not see the meeting picture.
 *   While the viewer shares, the picture IS their screen. Showing it back to
 *   them (as the picture, or as a preview) on the screen being shared feeds it
 *   into itself: a picture inside a picture without end. The stage shows a
 *   plain notice instead, with no video element.
 *
 * FIT — the picture always fits the window.
 *   The stage is the space left between the header, the strip and the control
 *   bar. The picture is sized to the largest box of the stream's OWN aspect
 *   ratio that fits in it (ResizeObserver: window resize, the participants
 *   panel opening). It is letterboxed, never cropped, and nothing scrolls.
 *
 * MIRRORING — only the viewer's own camera preview is mirrored (CSS only; the
 *   stream that is sent is never mirrored). A shared screen and the meeting
 *   picture are never mirrored.
 *
 * MICROPHONE — muting is instant and silent.
 *   The click disables the local microphone track at once (nothing leaves the
 *   browser). The API then mutes the member quietly on the server so the
 *   others see it. No sound is played, nothing is renegotiated, and the
 *   picture does not change.
 *
 * Flow:
 *   ConferenceRoom mounts → Lobby shown (camera preview, mic level meter)
 *   User clicks "Join Meeting" → onJoin() fires (makeCall) → the parent
 *   passes the new call's id as `joinedCallId` → the meeting renders for
 *   THAT call (and only that call).
 *
 * Audio: the far end is played by the softphone's single remote-audio sink
 * (lib/verto.ts). This component renders NO <audio>; its <video> elements are
 * muted.
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  Mic, MicOff, Video, VideoOff, Monitor, MonitorOff,
  PhoneOff, Users, Square, Circle,
} from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import { useToast } from '../ui/Toast';
import { ApiError } from '../../api/client';
import {
  controlSelf,
  getConferenceLiveStatus,
  kickMember,
  muteMember,
  startRecording,
  stopRecording,
} from '../../api/conference';
import type {
  ConferenceLiveStatus,
  LiveMember,
  SelfControlPayload,
} from '../../types/conference';

/* ─── Types ─────────────────────────────────────────────── */

/** What the user chose in the lobby; applied to the call as it starts. */
interface LobbyChoice {
  micOn: boolean;
  cameraOn: boolean;
}

interface ConferenceRoomProps {
  /** Conference ID for live status polling */
  conferenceId: number;
  /**
   * Id of the call the Join created (from makeCall), or null before joining.
   * The room is "joined" exactly while the active call IS this call.
   */
  joinedCallId: string | null;
  /** Conference name for display */
  conferenceName: string;
  /**
   * Called when the user confirms they want to join from the lobby.
   * Should trigger makeCall(*88XX) and pass the resulting call id back as
   * `joinedCallId`.
   */
  onJoin: () => void;
  /**
   * Called when the user dismisses the lobby without joining.
   * Should close/unmount the ConferenceRoom overlay entirely.
   */
  onCancel: () => void;
}

/* ─── Fitting a picture into the space there is ──────────── */

interface Size {
  width: number;
  height: number;
}

/**
 * The largest box of the given aspect ratio (width / height) that fits inside
 * the element `ref` points at. Recomputed whenever that element changes size:
 * a window resize, the participants panel opening, the strip appearing.
 */
function useContainedSize(aspect: number): [React.RefObject<HTMLDivElement | null>, Size] {
  const ref = useRef<HTMLDivElement | null>(null);
  const [box, setBox] = useState<Size>({ width: 0, height: 0 });

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const { width, height } = el.getBoundingClientRect();
      setBox((prev) => (prev.width === width && prev.height === height ? prev : { width, height }));
    };
    // ResizeObserver reports the size once as soon as it starts observing, so
    // there is no separate first measurement.
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const safeAspect = aspect > 0 && Number.isFinite(aspect) ? aspect : 16 / 9;
  const width = Math.max(0, Math.floor(Math.min(box.width, box.height * safeAspect)));
  const height = Math.max(0, Math.floor(width / safeAspect));
  return [ref, { width, height }];
}

/** Attach a stream to a (muted) <video> and report its real aspect ratio. */
function useVideoStream(
  stream: MediaStream | null,
  fallbackAspect: number,
): [React.RefObject<HTMLVideoElement | null>, number] {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [aspect, setAspect] = useState(fallbackAspect);

  useEffect(() => {
    const el = videoRef.current;
    if (!el) return;
    el.srcObject = stream;
    if (stream) void el.play().catch(() => undefined);

    // The picture's shape is only known once frames arrive, and it changes
    // (a phone rotates, a screen share replaces a camera): follow it.
    const read = () => {
      if (el.videoWidth > 0 && el.videoHeight > 0) {
        setAspect(el.videoWidth / el.videoHeight);
      }
    };
    el.addEventListener('loadedmetadata', read);
    el.addEventListener('resize', read);
    return () => {
      el.removeEventListener('loadedmetadata', read);
      el.removeEventListener('resize', read);
    };
  }, [stream]);

  return [videoRef, aspect];
}

function initialOf(name: string): string {
  return (name || '?').trim().charAt(0).toUpperCase() || '?';
}

/* ─── The meeting picture ───────────────────────────────── */

interface MeetingPictureProps {
  /** THE remote video stream: the composited meeting picture. */
  stream: MediaStream;
}

/**
 * The one composited picture, as large as the stage allows, in its own
 * aspect ratio. Never mirrored, never cropped.
 */
function MeetingPicture({ stream }: MeetingPictureProps) {
  const [videoRef, aspect] = useVideoStream(stream, 16 / 9);
  const [stageRef, size] = useContainedSize(aspect);

  return (
    <div
      ref={stageRef}
      style={{
        position: 'absolute',
        inset: 0,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      <div
        style={{
          width: size.width,
          height: size.height,
          borderRadius: 12,
          overflow: 'hidden',
          background: 'var(--t-surface-sunken)',
          border: '1px solid var(--t-line-soft)',
          boxShadow: '0 4px 24px color-mix(in srgb, var(--u-shadow) 35%, transparent)',
          // Before the stage has been measured there is nothing to show yet.
          visibility: size.width > 0 ? 'visible' : 'hidden',
        }}
      >
        <video
          ref={videoRef}
          autoPlay
          muted
          playsInline
          aria-label="Meeting video"
          style={{ display: 'block', width: '100%', height: '100%', objectFit: 'contain' }}
        />
      </div>
    </div>
  );
}

/* ─── While the viewer shares their screen ──────────────── */

interface SharingNoticeProps {
  onStop: () => void;
}

/**
 * Shown to the sharer in place of the meeting picture. It holds NO video: the
 * picture is the sharer's own screen, and drawing it on that screen would
 * repeat it inside itself without end.
 */
function SharingNotice({ onStop }: SharingNoticeProps) {
  return (
    <div
      role="status"
      style={{
        position: 'absolute',
        inset: 0,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 14,
        textAlign: 'center',
        padding: 16,
        overflow: 'hidden',
      }}
    >
      <div
        style={{
          width: 72,
          height: 72,
          flexShrink: 0,
          borderRadius: 20,
          background: 'color-mix(in srgb, var(--t-accent) 14%, transparent)',
          border: '1px solid color-mix(in srgb, var(--t-accent) 30%, transparent)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: 'var(--t-accent-text)',
        }}
      >
        <Monitor size={32} strokeWidth={1.5} />
      </div>
      <div style={{ fontSize: '1rem', fontWeight: 600, color: 'var(--t-text)' }}>
        You are sharing your screen
      </div>
      <div style={{ fontSize: '0.8rem', color: 'var(--t-text-faint)', maxWidth: 420 }}>
        Everyone in the meeting sees it full size. It is not shown here, so that it does not
        repeat inside itself.
      </div>
      <button
        type="button"
        onClick={onStop}
        style={{
          height: 36,
          padding: '0 16px',
          borderRadius: 8,
          background: 'var(--t-pressed)',
          border: '1px solid var(--t-line)',
          color: 'var(--t-text)',
          fontSize: '0.82rem',
          fontWeight: 600,
          cursor: 'pointer',
        }}
      >
        Stop sharing
      </button>
    </div>
  );
}

/* ─── Participants who are not in the picture ───────────── */

interface AvatarWallProps {
  members: LiveMember[];
}

/**
 * Shown instead of the picture when nobody's camera is on (or the room is
 * audio only): one avatar per participant. It wraps and, with many
 * participants, scrolls inside the stage; it holds no video.
 */
function AvatarWall({ members }: AvatarWallProps) {
  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        overflowY: 'auto',
        display: 'flex',
        flexWrap: 'wrap',
        alignItems: 'center',
        alignContent: 'center',
        justifyContent: 'center',
        gap: 16,
        padding: 8,
      }}
    >
      {members.map((m) => (
        <div
          key={m.id}
          style={{
            width: 148,
            padding: '18px 12px 14px',
            borderRadius: 14,
            background: 'var(--t-surface)',
            border: m.talking ? '2px solid var(--t-accent-line)' : '1px solid var(--t-line-soft)',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: 10,
            transition: 'border-color 0.2s',
          }}
        >
          <div
            style={{
              width: 56,
              height: 56,
              borderRadius: '50%',
              background: 'linear-gradient(135deg, var(--t-accent-hover) 0%, var(--t-violet) 100%)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: '1.4rem',
              fontWeight: 700,
              color: 'var(--t-text-on-accent)',
            }}
          >
            {initialOf(m.name)}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, maxWidth: '100%' }}>
            <span
              style={{
                fontSize: '0.8rem',
                fontWeight: 600,
                color: 'var(--t-text)',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              {m.is_self ? `${m.name} (you)` : m.name}
            </span>
            {m.muted && <MicOff size={12} color="var(--t-danger-fg)" aria-label="Muted" />}
          </div>
        </div>
      ))}
    </div>
  );
}

interface MemberChipProps {
  member: LiveMember;
}

/** A participant who is in the meeting but not in the picture. */
function MemberChip({ member }: MemberChipProps) {
  return (
    <div
      title={member.camera_off || !member.video ? `${member.name}: camera off` : member.name}
      style={{
        flexShrink: 0,
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        height: 44,
        padding: '0 12px 0 6px',
        borderRadius: 22,
        background: 'var(--t-surface)',
        border: member.talking ? '2px solid var(--t-accent-line)' : '1px solid var(--t-line-soft)',
        transition: 'border-color 0.2s',
      }}
    >
      <div
        style={{
          width: 30,
          height: 30,
          borderRadius: '50%',
          background: 'linear-gradient(135deg, var(--t-accent-hover) 0%, var(--t-violet) 100%)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          fontSize: '0.8rem',
          fontWeight: 700,
          color: 'var(--t-text-on-accent)',
        }}
      >
        {initialOf(member.name)}
      </div>
      <span
        style={{
          fontSize: '0.78rem',
          fontWeight: 600,
          color: 'var(--t-text)',
          maxWidth: 140,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {member.name}
      </span>
      {member.muted
        ? <MicOff size={12} color="var(--t-danger-fg)" aria-label="Muted" />
        : member.video && <VideoOff size={12} color="var(--t-text-faint)" aria-label="Camera off" />}
    </div>
  );
}

/* ─── The viewer's own preview ──────────────────────────── */

const SELF_VIEW_HEIGHT = 64;

interface SelfViewProps {
  /** The viewer's own camera. */
  stream: MediaStream | null;
  cameraOn: boolean;
}

/**
 * The viewer's own camera, shown ONLY while they are not in the meeting
 * picture (see the file header). Mirrored: people expect a mirror of
 * themselves. The box takes the stream's own aspect ratio, so nothing is
 * cropped. Never given a shared screen.
 */
function SelfView({ stream, cameraOn }: SelfViewProps) {
  const showVideo = stream !== null && cameraOn;
  const [videoRef, aspect] = useVideoStream(showVideo ? stream : null, 16 / 9);
  const width = Math.round(Math.min(SELF_VIEW_HEIGHT * aspect, SELF_VIEW_HEIGHT * 2.4));

  return (
    <div style={{ flexShrink: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
      <div
        style={{
          position: 'relative',
          width,
          height: SELF_VIEW_HEIGHT,
          borderRadius: 8,
          overflow: 'hidden',
          background: 'var(--t-surface-sunken)',
          border: '1px solid var(--t-line)',
        }}
      >
        <video
          ref={videoRef}
          autoPlay
          muted
          playsInline
          aria-label="Your camera"
          style={{
            width: '100%',
            height: '100%',
            objectFit: 'contain',
            // Mirror ONLY the viewer's own camera.
            transform: cameraOn ? 'scaleX(-1)' : 'none',
            display: showVideo ? 'block' : 'none',
          }}
        />
        {!showVideo && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: 'var(--t-text-faint)',
            }}
          >
            <VideoOff size={18} />
          </div>
        )}
      </div>
      <span style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--t-text-dim)', whiteSpace: 'nowrap' }}>
        {cameraOn ? 'You (not in the picture)' : 'You (camera off)'}
      </span>
    </div>
  );
}

/* ─── Control button ─────────────────────────────────────── */

interface CtrlBtnProps {
  onClick: () => void;
  label: string;
  active?: boolean;
  danger?: boolean;
  disabled?: boolean;
  children: React.ReactNode;
}

function CtrlBtn({ onClick, label, active, danger, disabled, children }: CtrlBtnProps) {
  const bg = danger
    ? 'linear-gradient(135deg, var(--t-danger-solid) 0%, var(--t-danger-solid) 100%)'
    : active
    ? 'color-mix(in srgb, var(--t-accent) 25%, transparent)'
    : 'var(--t-pressed)';

  const border = danger
    ? '1px solid color-mix(in srgb, var(--t-danger-solid) 50%, transparent)'
    : active
    ? '1px solid color-mix(in srgb, var(--t-accent) 45%, transparent)'
    : '1px solid var(--t-pressed)';

  const color = danger ? 'var(--t-text-strong)' : active ? 'var(--t-accent-line)' : 'var(--t-text-dim)';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 5 }}>
      <button
        type="button"
        onClick={onClick}
        disabled={disabled}
        aria-label={label}
        style={{
          width: 48,
          height: 48,
          borderRadius: '50%',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: bg,
          border,
          color,
          cursor: disabled ? 'not-allowed' : 'pointer',
          opacity: disabled ? 0.4 : 1,
          boxShadow: danger
            ? '0 4px 18px color-mix(in srgb, var(--t-danger-solid) 50%, transparent)'
            : active
            ? '0 0 12px color-mix(in srgb, var(--t-accent) 30%, transparent)'
            : 'none',
          transition: 'background 0.15s, box-shadow 0.15s, color 0.15s',
        }}
      >
        {children}
      </button>
      <span style={{ fontSize: '0.6rem', color: danger ? 'var(--t-danger-fg)' : color, fontWeight: 500 }}>
        {label}
      </span>
    </div>
  );
}

/* ─── Participant sidebar ────────────────────────────────── */

interface ParticipantSidebarProps {
  members: LiveMember[];
  /** The viewer may mute / remove OTHER participants. */
  isModerator: boolean;
  onKick: (member: LiveMember) => void;
  onMute: (member: LiveMember) => void;
  onClose: () => void;
}

const sidebarIconBtn: React.CSSProperties = {
  width: 22,
  height: 22,
  borderRadius: 5,
  background: 'var(--t-hover)',
  border: '1px solid var(--t-line-soft)',
  color: 'var(--t-text-dim)',
  cursor: 'pointer',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
};

function ParticipantSidebar({ members, isModerator, onKick, onMute, onClose }: ParticipantSidebarProps) {
  return (
    <div
      style={{
        width: 260,
        flexShrink: 0,
        background: 'var(--t-surface-sunken)',
        borderLeft: '1px solid var(--t-line-soft)',
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
      }}
    >
      {/* Header */}
      <div
        style={{
          padding: '16px 16px 12px',
          borderBottom: '1px solid var(--t-line-soft)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Users size={15} color="var(--t-accent-text)" />
          <span style={{ fontSize: '0.875rem', fontWeight: 600, color: 'var(--t-text)' }}>
            Participants
          </span>
          <span
            style={{
              minWidth: 18,
              height: 18,
              borderRadius: 9,
              background: 'var(--t-accent)',
              color: 'var(--t-text-on-accent)',
              fontSize: '0.65rem',
              fontWeight: 700,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '0 5px',
            }}
          >
            {members.length}
          </span>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close participants"
          style={{
            background: 'none',
            border: 'none',
            color: 'var(--t-text-faint)',
            cursor: 'pointer',
            fontSize: '1rem',
            lineHeight: 1,
            padding: 4,
          }}
        >
          ×
        </button>
      </div>

      {/* List */}
      <div style={{ flex: 1, overflowY: 'auto', padding: '8px 0' }}>
        {members.length === 0 ? (
          <div style={{ padding: '24px 16px', textAlign: 'center', color: 'var(--t-text-faint)', fontSize: '0.8rem' }}>
            No participants yet
          </div>
        ) : (
          members.map((m) => (
            <div
              key={m.id}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                padding: '8px 12px',
                borderRadius: 8,
                margin: '1px 6px',
                background: m.talking ? 'color-mix(in srgb, var(--t-accent) 6%, transparent)' : 'transparent',
                border: m.talking ? '1px solid color-mix(in srgb, var(--t-accent) 15%, transparent)' : '1px solid transparent',
                transition: 'background 0.15s, border-color 0.15s',
              }}
            >
              {/* Avatar */}
              <div
                style={{
                  width: 32,
                  height: 32,
                  borderRadius: '50%',
                  background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 25%, transparent) 0%, color-mix(in srgb, var(--t-violet) 25%, transparent) 100%)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  fontSize: '0.8rem',
                  fontWeight: 700,
                  color: 'var(--t-violet)',
                  flexShrink: 0,
                  border: m.talking ? '1.5px solid var(--t-accent-line)' : '1.5px solid transparent',
                  transition: 'border-color 0.2s',
                }}
              >
                {initialOf(m.name)}
              </div>

              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--t-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {m.is_self ? `${m.name || 'Unknown'} (you)` : (m.name || 'Unknown')}
                </div>
                {m.screen_sharing && (
                  <div style={{ fontSize: '0.68rem', color: 'var(--t-accent-text)', fontWeight: 500 }}>
                    Sharing their screen
                  </div>
                )}
                {m.talking && (
                  <div style={{ fontSize: '0.68rem', color: 'var(--t-ok-fg)', fontWeight: 500 }}>
                    Speaking...
                  </div>
                )}
              </div>

              {/* Icons */}
              <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                {m.muted && <MicOff size={13} color="var(--t-danger-fg)" aria-label="Muted" />}
                {m.screen_sharing
                  ? <Monitor size={13} color="var(--t-accent-text)" aria-label="Sharing their screen" />
                  : m.on_canvas
                    ? <Video size={13} color="var(--t-accent-text)" aria-label="Camera on" />
                    : <VideoOff size={13} color="var(--t-text-faint)" aria-label="Camera off" />}
                {/* Moderator actions on OTHER participants. The viewer's own
                    microphone is the Mute button in the control bar. */}
                {isModerator && !m.is_self && (
                  <>
                    <button
                      type="button"
                      onClick={() => onMute(m)}
                      title={m.muted ? 'Unmute' : 'Mute'}
                      aria-label={m.muted ? `Unmute ${m.name}` : `Mute ${m.name}`}
                      style={sidebarIconBtn}
                    >
                      {m.muted ? <Mic size={10} /> : <MicOff size={10} />}
                    </button>
                    <button
                      type="button"
                      onClick={() => onKick(m)}
                      title="Remove from meeting"
                      aria-label={`Remove ${m.name} from the meeting`}
                      style={{ ...sidebarIconBtn, color: 'var(--t-danger-fg)' }}
                    >
                      <PhoneOff size={10} />
                    </button>
                  </>
                )}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

/* ─── Lobby ──────────────────────────────────────────────── */

interface LobbyProps {
  conferenceName: string;
  /** The room's member limit when it has been reached, else null. */
  fullAt: number | null;
  /** Called with the microphone / camera choices made here. */
  onJoin: (choice: LobbyChoice) => void;
  onCancel: () => void;
}

function Lobby({ conferenceName, fullAt, onJoin, onCancel }: LobbyProps) {
  const { selectMic } = useSoftphone();
  const [cameraOn, setCameraOn] = useState(true);
  const [micOn, setMicOn] = useState(true);
  const [micLevel, setMicLevel] = useState(0);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [joining, setJoining] = useState(false);

  // Device enumeration — labels are only populated after getUserMedia grants permission.
  const [audioDevices, setAudioDevices] = useState<MediaDeviceInfo[]>([]);
  const [videoDevices, setVideoDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedAudioId, setSelectedAudioId] = useState<string>('');
  const [selectedVideoId, setSelectedVideoId] = useState<string>('');

  /*
   * All media resource handles live in refs so cleanup functions always
   * reach the current values regardless of which render closure runs.
   */
  const previewStreamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const videoElRef = useRef<HTMLVideoElement>(null);

  /* ── Wire stream into video element + AudioContext analyser ── */

  function connectStream(stream: MediaStream) {
    previewStreamRef.current = stream;

    const videoEl = videoElRef.current;
    if (videoEl) {
      videoEl.srcObject = stream;
      void videoEl.play().catch(() => undefined);
    }

    // Tear down any existing AudioContext before creating a new one.
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
    if (analyserRef.current) {
      analyserRef.current.disconnect();
      analyserRef.current = null;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close();
      audioCtxRef.current = null;
    }

    // Chrome creates AudioContext in 'suspended' state; resume() is required
    // before the analyser will produce non-zero frequency data.
    const audioCtx = new AudioContext();
    void audioCtx.resume();
    const source = audioCtx.createMediaStreamSource(stream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);
    audioCtxRef.current = audioCtx;
    analyserRef.current = analyser;

    const dataArray = new Uint8Array(analyser.fftSize);

    function tick() {
      if (!analyserRef.current) return;
      // Use time-domain data (raw waveform) instead of frequency data.
      // getByteFrequencyData returns near-zero for quiet speech because
      // conversational audio has very low frequency magnitudes. Time-domain
      // data shows the actual waveform amplitude: silence = 128, sound
      // deviates above/below 128. We measure peak deviation as the level.
      analyserRef.current.getByteTimeDomainData(dataArray);
      let peak = 0;
      for (let i = 0; i < dataArray.length; i++) {
        const deviation = Math.abs(dataArray[i] - 128);
        if (deviation > peak) peak = deviation;
      }
      // peak is 0-128, map to 0-100% (with a 2x boost for sensitivity)
      setMicLevel(Math.min(100, (peak / 128) * 200));
      rafIdRef.current = requestAnimationFrame(tick);
    }

    rafIdRef.current = requestAnimationFrame(tick);
  }

  /* ── Stop all preview resources ───────────────────────── */
  // Declared BEFORE the mount effect that calls it in its cleanup —
  // react-hooks/immutability rejects use-before-declaration even though the
  // function declaration hoists at runtime.

  function stopPreview() {
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
    if (analyserRef.current) {
      analyserRef.current.disconnect();
      analyserRef.current = null;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close();
      audioCtxRef.current = null;
    }
    if (previewStreamRef.current) {
      previewStreamRef.current.getTracks().forEach((t) => t.stop());
      previewStreamRef.current = null;
    }
  }

  /* ── Acquire preview stream on mount ──────────────────── */

  useEffect(() => {
    let cancelled = false;

    async function acquireMedia() {
      // Browsers only expose the camera and microphone on a secure page
      // (https, or localhost). On plain http `navigator.mediaDevices` does not
      // exist at all, so say that plainly instead of surfacing a TypeError.
      if (!navigator.mediaDevices?.getUserMedia) {
        if (!cancelled) {
          setMediaError(
            'The camera and microphone are only available on a secure (https) page. '
            + 'Open this site with https:// and try again.',
          );
        }
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: true,
          video: true,
        });

        if (cancelled) {
          // Component unmounted before getUserMedia resolved — release immediately.
          stream.getTracks().forEach((t) => t.stop());
          return;
        }

        connectStream(stream);

        // Enumerate devices after permission is granted so labels are populated.
        const devices = await navigator.mediaDevices.enumerateDevices();
        if (cancelled) return;

        const audioInputs = devices.filter((d) => d.kind === 'audioinput');
        const videoInputs = devices.filter((d) => d.kind === 'videoinput');
        setAudioDevices(audioInputs);
        setVideoDevices(videoInputs);

        // Seed selected IDs from the tracks that getUserMedia actually chose.
        const audioTrack = stream.getAudioTracks()[0];
        const videoTrack = stream.getVideoTracks()[0];
        if (audioTrack) setSelectedAudioId(audioTrack.getSettings().deviceId ?? '');
        if (videoTrack) setSelectedVideoId(videoTrack.getSettings().deviceId ?? '');
      } catch (err) {
        if (!cancelled) {
          const message = err instanceof Error ? err.message : 'Unknown error';
          setMediaError(`Could not access camera or microphone: ${message}`);
        }
      }
    }

    void acquireMedia();

    return () => {
      cancelled = true;
      stopPreview();
    };
  }, []);

  /* ── Switch to a specific audio or video device ──────── */

  async function switchDevice(audioId?: string, videoId?: string) {
    // Stop existing tracks so the old device is released before re-acquiring.
    if (previewStreamRef.current) {
      previewStreamRef.current.getTracks().forEach((t) => t.stop());
      previewStreamRef.current = null;
    }

    try {
      const newStream = await navigator.mediaDevices.getUserMedia({
        audio: audioId ? { deviceId: { exact: audioId } } : true,
        video: videoId ? { deviceId: { exact: videoId } } : true,
      });

      connectStream(newStream);

      // Re-apply current enabled state (mute/camera-off survives device switch).
      newStream.getAudioTracks().forEach((t) => { t.enabled = micOn; });
      newStream.getVideoTracks().forEach((t) => { t.enabled = cameraOn; });
    } catch (err) {
      const message = err instanceof Error ? err.message : 'Unknown error';
      setMediaError(`Could not switch device: ${message}`);
    }
  }

  /* ── Camera toggle — enable/disable the video track ───── */

  function handleCameraToggle() {
    const stream = previewStreamRef.current;
    if (!stream) return;
    const next = !cameraOn;
    stream.getVideoTracks().forEach((t) => {
      t.enabled = next;
    });
    setCameraOn(next);
  }

  /* ── Mic toggle — enable/disable the audio track ───────── */

  function handleMicToggle() {
    const stream = previewStreamRef.current;
    if (!stream) return;
    const next = !micOn;
    stream.getAudioTracks().forEach((t) => {
      t.enabled = next;
    });
    setMicOn(next);
    // Freeze the level meter display at 0 when muted.
    if (!next) setMicLevel(0);
  }

  /* ── Join — stop preview then call onJoin ─────────────── */

  function handleJoin() {
    setJoining(true);
    stopPreview();
    // The microphone picked in this lobby is the one the call must use.
    if (selectedAudioId) selectMic(selectedAudioId);
    // "Mic Off" / "Camera Off" chosen here hold for the meeting: the room
    // applies them to the call before it connects.
    onJoin({ micOn, cameraOn });
  }

  /* ── Styles ───────────────────────────────────────────── */

  const overlayStyle: React.CSSProperties = {
    position: 'fixed',
    inset: 0,
    background: 'var(--t-canvas)',
    display: 'flex',
    justifyContent: 'center',
    zIndex: 200,
    // A short window scrolls the lobby card instead of cutting it off (the
    // card centres itself with `margin: auto`, which, unlike align-items,
    // never pushes its top out of reach).
    overflowY: 'auto',
    padding: 16,
  };

  const cardStyle: React.CSSProperties = {
    background: 'var(--t-surface)',
    border: '1px solid var(--t-line)',
    borderRadius: 16,
    padding: '32px 32px 28px',
    width: '100%',
    maxWidth: 560,
    margin: 'auto',
    display: 'flex',
    flexDirection: 'column',
    gap: 24,
    boxShadow: '0 24px 80px color-mix(in srgb, var(--u-shadow) 60%, transparent)',
  };

  const previewContainerStyle: React.CSSProperties = {
    position: 'relative',
    width: '100%',
    // Camera shape; a camera with another shape is letterboxed, not cropped.
    aspectRatio: '16/9',
    borderRadius: 12,
    overflow: 'hidden',
    background: 'var(--t-surface-sunken)',
    border: '1px solid var(--t-line)',
  };

  const cameraOffOverlayStyle: React.CSSProperties = {
    position: 'absolute',
    inset: 0,
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    background: 'var(--t-surface-sunken)',
    flexDirection: 'column',
    gap: 12,
  };

  const toggleBtnBase: React.CSSProperties = {
    width: 48,
    height: 48,
    borderRadius: '50%',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    cursor: 'pointer',
    transition: 'background 0.15s, border-color 0.15s, box-shadow 0.15s',
    background: 'var(--t-hover)',
  };

  const toggleBtnOn: React.CSSProperties = {
    ...toggleBtnBase,
    border: '1.5px solid var(--t-accent-line)',
    color: 'var(--t-accent-text)',
    boxShadow: '0 0 10px color-mix(in srgb, var(--t-accent) 20%, transparent)',
  };

  const toggleBtnOff: React.CSSProperties = {
    ...toggleBtnBase,
    border: '1.5px solid color-mix(in srgb, var(--t-danger-solid) 50%, transparent)',
    color: 'var(--t-danger-fg)',
  };

  return (
    <div style={overlayStyle}>
      <div style={cardStyle}>

        {/* Meeting title */}
        <div style={{ textAlign: 'center' }}>
          <div style={{ fontSize: '0.7rem', fontWeight: 600, color: 'var(--t-text-faint)', letterSpacing: '0.1em', textTransform: 'uppercase', marginBottom: 6 }}>
            You&apos;re about to join
          </div>
          <h2 style={{ margin: 0, fontSize: '1.25rem', fontWeight: 700, color: 'var(--t-text)', letterSpacing: '-0.02em' }}>
            {conferenceName}
          </h2>
        </div>

        {/* Camera preview */}
        <div style={previewContainerStyle}>
          <video
            ref={videoElRef}
            autoPlay
            muted
            playsInline
            style={{
              position: 'absolute',
              inset: 0,
              width: '100%',
              height: '100%',
              objectFit: 'contain',
              transform: 'scaleX(-1)', // mirror the viewer's own camera preview only
              display: cameraOn ? 'block' : 'none',
            }}
          />

          {/* Camera-off placeholder */}
          {!cameraOn && (
            <div style={cameraOffOverlayStyle}>
              <div
                style={{
                  width: 64,
                  height: 64,
                  borderRadius: '50%',
                  background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 18%, transparent) 0%, color-mix(in srgb, var(--t-violet) 14%, transparent) 100%)',
                  border: '1px solid color-mix(in srgb, var(--t-accent) 20%, transparent)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  color: 'var(--t-accent-text)',
                }}
              >
                <VideoOff size={28} strokeWidth={1.5} />
              </div>
              <span style={{ fontSize: '0.8rem', color: 'var(--t-text-faint)', fontWeight: 500 }}>
                Camera is off
              </span>
            </div>
          )}

          {/* Media error message */}
          {mediaError && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexDirection: 'column',
                gap: 8,
                padding: 16,
                background: 'color-mix(in srgb, var(--t-canvas) 92%, transparent)',
                textAlign: 'center',
              }}
            >
              <VideoOff size={24} color="var(--t-danger-fg)" />
              <span style={{ fontSize: '0.78rem', color: 'var(--t-text-dim)', lineHeight: 1.5 }}>
                {mediaError}
              </span>
            </div>
          )}
        </div>

        {/* Device selectors */}
        {(audioDevices.length > 0 || videoDevices.length > 0) && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {/* Mic selector */}
            {audioDevices.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span
                  style={{
                    fontSize: '0.7rem',
                    color: 'var(--t-text-dim)',
                    fontWeight: 600,
                    textTransform: 'uppercase',
                    letterSpacing: '0.07em',
                  }}
                >
                  Microphone
                </span>
                <select
                  value={selectedAudioId}
                  disabled={!!mediaError}
                  onChange={(e) => {
                    const id = e.target.value;
                    setSelectedAudioId(id);
                    void switchDevice(id, selectedVideoId || undefined);
                  }}
                  style={{
                    width: '100%',
                    background: 'var(--t-hover)',
                    border: '1px solid var(--t-line)',
                    borderRadius: 8,
                    color: 'var(--t-text)',
                    padding: '10px 12px',
                    fontSize: '0.82rem',
                    cursor: mediaError ? 'not-allowed' : 'pointer',
                    appearance: 'none',
                    outline: 'none',
                  }}
                >
                  {audioDevices.map((d) => (
                    <option key={d.deviceId} value={d.deviceId} style={{ background: 'var(--t-surface)' }}>
                      {d.label || `Microphone ${d.deviceId.slice(0, 8)}`}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {/* Camera selector */}
            {videoDevices.length > 0 && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                <span
                  style={{
                    fontSize: '0.7rem',
                    color: 'var(--t-text-dim)',
                    fontWeight: 600,
                    textTransform: 'uppercase',
                    letterSpacing: '0.07em',
                  }}
                >
                  Camera
                </span>
                <select
                  value={selectedVideoId}
                  disabled={!!mediaError}
                  onChange={(e) => {
                    const id = e.target.value;
                    setSelectedVideoId(id);
                    void switchDevice(selectedAudioId || undefined, id);
                  }}
                  style={{
                    width: '100%',
                    background: 'var(--t-hover)',
                    border: '1px solid var(--t-line)',
                    borderRadius: 8,
                    color: 'var(--t-text)',
                    padding: '10px 12px',
                    fontSize: '0.82rem',
                    cursor: mediaError ? 'not-allowed' : 'pointer',
                    appearance: 'none',
                    outline: 'none',
                  }}
                >
                  {videoDevices.map((d) => (
                    <option key={d.deviceId} value={d.deviceId} style={{ background: 'var(--t-surface)' }}>
                      {d.label || `Camera ${d.deviceId.slice(0, 8)}`}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
        )}

        {/* Mic level meter */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <Mic size={13} color={micOn ? 'var(--t-accent-text)' : 'var(--t-line-strong)'} />
            <span style={{ fontSize: '0.72rem', color: 'var(--t-text-faint)', fontWeight: 500 }}>
              {micOn ? 'Microphone' : 'Microphone (muted)'}
            </span>
          </div>
          {/* Track */}
          <div
            style={{
              width: '100%',
              height: 6,
              borderRadius: 3,
              background: 'var(--t-pressed)',
              overflow: 'hidden',
            }}
          >
            {/* Fill */}
            <div
              style={{
                height: '100%',
                width: `${micOn ? micLevel : 0}%`,
                borderRadius: 3,
                background: micLevel > 70
                  ? 'var(--t-warn-solid)'
                  : 'var(--t-accent)',
                transition: 'width 80ms linear, background 200ms',
              }}
            />
          </div>
        </div>

        {/* Toggle buttons */}
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 20 }}>
          {/* Camera toggle */}
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
            <button
              type="button"
              onClick={handleCameraToggle}
              disabled={!!mediaError}
              aria-label={cameraOn ? 'Turn camera off' : 'Turn camera on'}
              style={cameraOn ? toggleBtnOn : toggleBtnOff}
            >
              {cameraOn ? <Video size={20} /> : <VideoOff size={20} />}
            </button>
            <span style={{ fontSize: '0.65rem', color: cameraOn ? 'var(--t-text-dim)' : 'var(--t-danger-solid)', fontWeight: 500 }}>
              {cameraOn ? 'Camera On' : 'Camera Off'}
            </span>
          </div>

          {/* Mic toggle */}
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
            <button
              type="button"
              onClick={handleMicToggle}
              disabled={!!mediaError}
              aria-label={micOn ? 'Mute microphone' : 'Unmute microphone'}
              style={micOn ? toggleBtnOn : toggleBtnOff}
            >
              {micOn ? <Mic size={20} /> : <MicOff size={20} />}
            </button>
            <span style={{ fontSize: '0.65rem', color: micOn ? 'var(--t-text-dim)' : 'var(--t-danger-solid)', fontWeight: 500 }}>
              {micOn ? 'Mic On' : 'Mic Off'}
            </span>
          </div>
        </div>

        {/* Join + Cancel */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {fullAt !== null && (
            <div role="status" style={{ fontSize: '0.78rem', color: 'var(--t-text-dim)', textAlign: 'center' }}>
              This meeting already has {fullAt} people, the most it can hold. You can join when
              somebody leaves.
            </div>
          )}
          <button
            type="button"
            onClick={handleJoin}
            disabled={joining || fullAt !== null}
            style={{
              width: '100%',
              height: 48,
              borderRadius: 10,
              background: joining || fullAt !== null ? 'color-mix(in srgb, var(--t-accent) 40%, transparent)' : 'var(--t-accent)',
              border: 'none',
              color: 'var(--t-text-strong)',
              fontSize: '0.95rem',
              fontWeight: 700,
              cursor: joining || fullAt !== null ? 'not-allowed' : 'pointer',
              letterSpacing: '-0.01em',
              transition: 'background 0.15s, opacity 0.15s',
              boxShadow: joining ? 'none' : '0 4px 18px color-mix(in srgb, var(--t-accent) 35%, transparent)',
            }}
          >
            {joining ? 'Joining...' : fullAt !== null ? 'Meeting is full' : 'Join Meeting'}
          </button>

          <button
            type="button"
            onClick={onCancel}
            style={{
              background: 'none',
              border: 'none',
              color: 'var(--t-text-faint)',
              cursor: 'pointer',
              fontSize: '0.82rem',
              fontWeight: 500,
              padding: '4px 0',
              textDecoration: 'underline',
              textDecorationColor: 'var(--t-text-dim)',
              transition: 'color 0.15s',
            }}
          >
            Cancel
          </button>
        </div>

      </div>
    </div>
  );
}

/* ─── Main component ─────────────────────────────────────── */

const GLOBAL_STYLES = `
  @keyframes conferencePulse {
    0%, 100% { opacity: 1; transform: scale(1); }
    50%       { opacity: 0.6; transform: scale(1.02); }
  }
  /* A very short window gives all the height there is to the meeting picture:
     the strip (own preview, participants not in the picture) steps aside. The
     participants panel still lists everybody. */
  @media (max-height: 460px) {
    .meeting-strip { display: none !important; }
  }
`;

/** How often the room's live state is read while the overlay is open. */
const LIVE_POLL_MS = 2_000;

/**
 * After the viewer changes their own microphone, how long the button trusts
 * the click over a live-status answer that may have been read before the
 * change reached the server.
 */
const INTENT_HOLD_MS = 5_000;

function selfControlMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const raw = err.raw as { detail?: { message?: unknown } } | undefined;
    const message = raw?.detail?.message;
    if (typeof message === 'string' && message) return message;
  }
  return fallback;
}

export function ConferenceRoom({
  conferenceId,
  joinedCallId,
  conferenceName,
  onJoin,
  onCancel,
}: ConferenceRoomProps) {
  const {
    activeCall,
    hangupCall,
    muteCall,
    unmuteCall,
    localVideoStream,
    remoteVideoStream,
    getLocalStream,
    startScreenShare,
    stopScreenShare,
    setCameraEnabled,
  } = useSoftphone();
  const { toastErr } = useToast();

  /*
   * ── Lobby vs joined ─────────────────────────────────────
   *
   * DERIVED, not stored: the room is joined exactly while the active call is
   * the call our Join created (`joinedCallId`). Any other active call — an
   * ordinary call that was already up, an inbound call — leaves the lobby on
   * screen and is never mistaken for the conference.
   *
   * `requestedJoin` only covers the moment between the click and the call id
   * arriving (shows "Connecting…").
   */
  const [requestedJoin, setRequestedJoin] = useState(false);
  const conferenceCall =
    joinedCallId !== null && activeCall?.id === joinedCallId ? activeCall : null;
  const callId = conferenceCall?.id ?? null;

  const [liveStatus, setLiveStatus] = useState<ConferenceLiveStatus | null>(null);
  const [showParticipants, setShowParticipants] = useState(false);
  const [cameraOn, setCameraOn] = useState(true);
  const [isRecording, setIsRecording] = useState(false);
  /** The viewer's last microphone click, until the server agrees with it. */
  const [micIntent, setMicIntent] = useState<{ muted: boolean; at: number } | null>(null);

  // Plain booleans so the callbacks below depend on the VALUE, not on the
  // call object (which is a new object on every duration tick).
  const sharingScreen = conferenceCall?.isScreenSharing === true;
  const micMuted = conferenceCall?.muted === true;
  const hasVideo = conferenceCall?.isVideo === true;

  /*
   * The latest values, for the poll handler and the effects that must not
   * re-run (and re-send) every time one of them changes.
   */
  const stateRef = useRef({ callId, micMuted, cameraOn, sharingScreen, hasVideo, micIntent });
  useEffect(() => {
    stateRef.current = { callId, micMuted, cameraOn, sharingScreen, hasVideo, micIntent };
  }, [callId, micMuted, cameraOn, sharingScreen, hasVideo, micIntent]);

  /*
   * The softphone's actions are new functions on every call-state change
   * (the duration ticks once a second). Reading them through a ref keeps the
   * poll and the effects below from restarting each second.
   */
  const actionsRef = useRef({ muteCall, unmuteCall, setCameraEnabled, stopScreenShare });
  useEffect(() => {
    actionsRef.current = { muteCall, unmuteCall, setCameraEnabled, stopScreenShare };
  }, [muteCall, unmuteCall, setCameraEnabled, stopScreenShare]);

  /** What the user chose in the lobby (applied once, when the call exists). */
  const lobbyChoiceRef = useRef<LobbyChoice>({ micOn: true, cameraOn: true });
  const lobbyAppliedForRef = useRef<string | null>(null);

  /*
   * ── Self-view stream resolution ─────────────────────────
   *
   * localVideoStream from context is set via onStreamChange, which fires
   * during makeCall — potentially before ConferenceRoom mounts. If the
   * context state is already populated we use it directly. If it is null
   * (race: component mounted before the state update propagated), we read
   * the stream synchronously from the VertoClient session via getLocalStream.
   */
  const selfViewStream = conferenceCall
    ? (localVideoStream ?? getLocalStream(conferenceCall.id))
    : null;

  /* ── The viewer's own controls, on the server ──────────── */

  const sendSelf = useCallback(
    async (change: Omit<SelfControlPayload, 'call_id'>) => {
      const id = stateRef.current.callId;
      if (!id) return null;
      return controlSelf(conferenceId, { call_id: id, ...change });
    },
    [conferenceId],
  );

  /* ── Live status ───────────────────────────────────────── */

  const fetchLiveStatus = useCallback(async () => {
    let status: ConferenceLiveStatus;
    try {
      status = await getConferenceLiveStatus(conferenceId, stateRef.current.callId);
    } catch {
      // The room may not be running yet; the next poll tries again.
      return;
    }
    setLiveStatus(status);
    setIsRecording(status.recording);

    /*
     * Keep the browser and the server in agreement about the viewer's own
     * microphone and camera. The click already changed the browser; the
     * request that followed may have failed, and a moderator may have muted
     * this participant.
     */
    const now = stateRef.current;
    const self = status.members.find((m) => m.is_self);
    if (!self || !now.callId) return;

    const intent = now.micIntent;
    if (intent && (self.muted === intent.muted || Date.now() - intent.at > INTENT_HOLD_MS)) {
      setMicIntent(null);
    } else if (!intent) {
      if (self.muted && !now.micMuted) {
        // Muted by a moderator: close the microphone here too, so the button
        // shows it and unmuting is the viewer's own click.
        actionsRef.current.muteCall();
      } else if (!self.muted && now.micMuted) {
        // Muted here, but the server never heard of it: say it again.
        void sendSelf({ audio_muted: true }).catch(() => undefined);
      }
    }

    if (now.hasVideo && self.video && !now.sharingScreen && self.camera_off === now.cameraOn) {
      void sendSelf({ camera_off: !now.cameraOn }).catch(() => undefined);
    }
  }, [conferenceId, sendSelf]);

  useEffect(() => {
    // First poll fires on the next macrotask so no state update runs
    // synchronously inside the effect body (react-hooks/set-state-in-effect);
    // the interval then keeps it fresh.
    const initialPoll = setTimeout(() => void fetchLiveStatus(), 0);
    const interval = setInterval(() => void fetchLiveStatus(), LIVE_POLL_MS);
    return () => {
      clearTimeout(initialPoll);
      clearInterval(interval);
    };
  }, [fetchLiveStatus]);

  /* ── Lobby choices → the call ──────────────────────────── */

  useEffect(() => {
    if (!callId || lobbyAppliedForRef.current === callId) return;
    lobbyAppliedForRef.current = callId;
    const choice = lobbyChoiceRef.current;
    // Before anyone can hear or see the viewer: the call is still connecting.
    if (!choice.micOn) actionsRef.current.muteCall();
    if (!choice.cameraOn) actionsRef.current.setCameraEnabled(false);
    // The server side follows from the live-status reconciliation above, once
    // the viewer's member exists in the room.
  }, [callId]);

  /* ── Screen share → the meeting picture ────────────────── */

  const sharedForRef = useRef(false);
  useEffect(() => {
    if (!callId) {
      sharedForRef.current = false;
      return;
    }
    if (sharingScreen === sharedForRef.current) return;
    sharedForRef.current = sharingScreen;

    if (sharingScreen) {
      // The browser is now sending the screen instead of the camera: ask the
      // meeting to show it full size to everybody.
      sendSelf({ screen_share: true }).catch((err: unknown) => {
        toastErr(selfControlMessage(err, 'Your screen could not be shown to the meeting.'));
        void actionsRef.current.stopScreenShare().catch(() => undefined);
      });
    } else {
      // Stopped from the button OR from the browser's own "Stop sharing" bar:
      // give the picture back to the grid and restore the camera choice.
      sendSelf({ screen_share: false, camera_off: !stateRef.current.cameraOn })
        .catch(() => undefined)
        .finally(() => void fetchLiveStatus());
    }
  }, [callId, sharingScreen, sendSelf, toastErr, fetchLiveStatus]);

  /* ── Recording ─────────────────────────────────────────── */

  const toggleRecording = useCallback(async () => {
    try {
      if (isRecording) {
        await stopRecording(conferenceId);
        setIsRecording(false);
      } else {
        await startRecording(conferenceId);
        setIsRecording(true);
      }
    } catch {
      // Ignore — moderator action; next live-status poll will sync the flag
    }
  }, [isRecording, conferenceId]);

  /* ── Moderator actions on OTHER participants ───────────── */

  const handleKick = useCallback(async (member: LiveMember) => {
    try {
      await kickMember(conferenceId, member.id, stateRef.current.callId);
      await fetchLiveStatus();
    } catch {
      toastErr('That participant could not be removed.');
    }
  }, [conferenceId, fetchLiveStatus, toastErr]);

  const handleMute = useCallback(async (member: LiveMember) => {
    try {
      await muteMember(conferenceId, member.id, !member.muted, stateRef.current.callId);
      await fetchLiveStatus();
    } catch {
      toastErr(member.muted ? 'That participant could not be unmuted.' : 'That participant could not be muted.');
    }
  }, [conferenceId, fetchLiveStatus, toastErr]);

  /* ── The viewer's own controls ─────────────────────────── */

  const selfMember = liveStatus?.members.find((m) => m.is_self) ?? null;
  // What the button shows: the last click while the server catches up, else
  // muted when EITHER side is muted (the browser, or a moderator's mute).
  const shownMuted = micIntent ? micIntent.muted : micMuted || selfMember?.muted === true;

  const toggleMute = useCallback(() => {
    const next = !shownMuted;
    // 1. The browser, at once: nothing more leaves the microphone (or it is
    //    open again) before any request is made.
    if (next) actionsRef.current.muteCall();
    else actionsRef.current.unmuteCall();
    setMicIntent({ muted: next, at: Date.now() });
    // 2. The meeting, quietly, so the others see the right state.
    sendSelf({ audio_muted: next }).catch((err: unknown) => {
      // 404: the call has not appeared in the room yet (the first moments of
      // a join). There is nothing to change on the server; the live-status
      // reconciliation settles it once the member exists.
      if (err instanceof ApiError && err.status === 404) return;
      if (!next) {
        // The server still has this participant muted: nobody would hear
        // them. Close the microphone again and say so.
        actionsRef.current.muteCall();
        setMicIntent(null);
        toastErr('You could not be unmuted. Try again.');
      }
      // A failed MUTE needs nothing here: the microphone is closed, and the
      // live-status reconciliation repeats the request.
    });
  }, [shownMuted, sendSelf, toastErr]);

  const toggleCamera = useCallback(() => {
    const next = !cameraOn;
    setCameraOn(next);
    actionsRef.current.setCameraEnabled(next);
    // Out of / back into the meeting picture. A failure is repaired by the
    // live-status reconciliation.
    void sendSelf({ camera_off: !next }).catch(() => undefined);
  }, [cameraOn, sendSelf]);

  const toggleScreenShare = useCallback(async () => {
    try {
      if (sharingScreen) {
        await stopScreenShare();
      } else {
        await startScreenShare();
      }
    } catch {
      // The user dismissed the browser's screen picker, or sharing is not
      // permitted — nothing to change.
    }
  }, [sharingScreen, startScreenShare, stopScreenShare]);

  /* ── Lobby handler ─────────────────────────────────────── */

  const handleLobbyJoin = useCallback((choice: LobbyChoice) => {
    /*
     * Preview stream is stopped inside the Lobby component before this
     * fires, so the conference call's getUserMedia can claim the same
     * hardware tracks without conflict.
     */
    lobbyChoiceRef.current = choice;
    setCameraOn(choice.cameraOn);
    setRequestedJoin(true);
    onJoin();
  }, [onJoin]);

  /* ══ No hooks below this line (React #310): early returns follow ══ */

  /* ── Lobby render path ─────────────────────────────────── */

  if (!conferenceCall && !requestedJoin) {
    return (
      <>
        <style>{GLOBAL_STYLES}</style>
        <Lobby
          conferenceName={conferenceName}
          fullAt={liveStatus?.is_full === true ? (liveStatus.max_members ?? liveStatus.members.length) : null}
          onJoin={handleLobbyJoin}
          onCancel={onCancel}
        />
      </>
    );
  }

  /* ── The meeting — only for the call our Join created ──── */

  if (!conferenceCall) {
    /*
     * Join was clicked but makeCall has not produced the call yet (the
     * microphone prompt, ICE gathering). Show a connecting screen so the
     * user knows the click registered. If the call fails to start, the
     * parent closes this overlay.
     */
    return (
      <div
        style={{
          position: 'fixed',
          inset: 0,
          background: 'var(--t-canvas)',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          zIndex: 200,
          flexDirection: 'column',
          gap: 16,
        }}
      >
        <style>{GLOBAL_STYLES}</style>
        <div
          style={{
            width: 64,
            height: 64,
            borderRadius: 18,
            background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-ok-solid) 16%, transparent) 0%, color-mix(in srgb, var(--t-ok-solid) 10%, transparent) 100%)',
            border: '1px solid color-mix(in srgb, var(--t-ok-solid) 25%, transparent)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            color: 'var(--t-ok-fg)',
            animation: 'conferencePulse 2s ease-in-out infinite',
          }}
        >
          <Users size={30} strokeWidth={1.5} />
        </div>
        <span style={{ fontSize: '0.9rem', color: 'var(--t-text-faint)', fontWeight: 500 }}>
          Connecting to {conferenceName}...
        </span>
      </div>
    );
  }

  const members = liveStatus?.members ?? [];
  const memberCount = members.length;
  const isModerator = liveStatus?.viewer_is_moderator === true;

  /*
   * What the stage shows.
   *
   * The remote stream carries the ONE composited picture. It is shown when
   * somebody is drawn in it. Until the first live status arrives the picture
   * is shown as soon as it exists (the server already draws the viewer).
   */
  const pictureStream =
    hasVideo && remoteVideoStream && remoteVideoStream.getVideoTracks().length > 0
      ? remoteVideoStream
      : null;
  const inPicture = members.filter((m) => m.on_canvas === true);
  const notInPicture = members.filter((m) => m.on_canvas !== true);
  // Never while the viewer shares their own screen: see the file header.
  const showPicture =
    !sharingScreen && pictureStream !== null && (liveStatus === null || inPicture.length > 0);

  const sharer = members.find((m) => m.screen_sharing === true) ?? null;
  const someoneElseSharing = sharer !== null && sharer.is_self !== true;

  const subtitle = conferenceCall.state !== 'active'
    ? 'Connecting...'
    : sharer
      ? (sharer.is_self ? 'You are sharing your screen' : `${sharer.name} is sharing their screen`)
      : liveStatus?.is_active
        ? `${memberCount} participant${memberCount !== 1 ? 's' : ''} in room`
        : 'Connected';

  // The strip under the stage: everybody who is in the meeting but not in the
  // picture. The viewer's own camera box is there only while the viewer is
  // not in the picture either, so nobody (the viewer included) is ever shown
  // twice.
  const stripMembers = showPicture ? notInPicture.filter((m) => m.is_self !== true) : [];
  const showSelfView =
    hasVideo && showPicture && selfMember !== null && selfMember.on_canvas !== true;
  const showStrip = showSelfView || stripMembers.length > 0;

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        background: 'var(--t-canvas)',
        display: 'flex',
        flexDirection: 'column',
        zIndex: 200,
        // The overlay is exactly the window: nothing in it may make it scroll.
        overflow: 'hidden',
      }}
    >
      <style>{GLOBAL_STYLES}</style>

      {/* Top bar */}
      <div
        style={{
          height: 56,
          flexShrink: 0,
          display: 'flex',
          alignItems: 'center',
          padding: '0 20px',
          borderBottom: '1px solid var(--t-line-soft)',
          gap: 12,
          background: 'var(--t-surface)',
        }}
      >
        {/* Recording indicator */}
        {isRecording && (
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 5,
              padding: '3px 10px',
              borderRadius: 20,
              background: 'color-mix(in srgb, var(--t-danger-solid) 15%, transparent)',
              border: '1px solid color-mix(in srgb, var(--t-danger-solid) 35%, transparent)',
            }}
          >
            <Circle size={8} fill="var(--t-danger-solid)" color="var(--t-danger-fg)" style={{ animation: 'conferencePulse 1.5s ease-in-out infinite' }} />
            <span style={{ fontSize: '0.7rem', fontWeight: 700, color: 'var(--t-danger-fg)', letterSpacing: '0.06em' }}>REC</span>
          </div>
        )}

        <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
          <span style={{ fontSize: '0.9rem', fontWeight: 700, color: 'var(--t-text)', letterSpacing: '-0.01em', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {conferenceName}
          </span>
          <span style={{ fontSize: '0.7rem', color: 'var(--t-text-faint)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {subtitle}
          </span>
        </div>

        {/* Participant toggle */}
        <button
          type="button"
          onClick={() => setShowParticipants((v) => !v)}
          aria-label="Participants"
          aria-pressed={showParticipants}
          style={{
            flexShrink: 0,
            display: 'flex',
            alignItems: 'center',
            gap: 6,
            padding: '6px 12px',
            borderRadius: 8,
            background: showParticipants ? 'color-mix(in srgb, var(--t-accent) 15%, transparent)' : 'var(--t-hover)',
            border: showParticipants ? '1px solid color-mix(in srgb, var(--t-accent) 35%, transparent)' : '1px solid var(--t-pressed)',
            color: showParticipants ? 'var(--t-accent-text)' : 'var(--t-text-faint)',
            cursor: 'pointer',
            fontSize: '0.8rem',
            fontWeight: 500,
            transition: 'all 0.15s',
          }}
        >
          <Users size={14} />
          {memberCount > 0 && memberCount}
        </button>
      </div>

      {/* Main body: (stage + strip) and the optional participants panel.
          minHeight 0 lets it shrink to the space there is instead of pushing
          the control bar off the window. */}
      <div style={{ flex: 1, minHeight: 0, display: 'flex', overflow: 'hidden' }}>
        <div style={{ flex: 1, minWidth: 0, minHeight: 0, display: 'flex', flexDirection: 'column' }}>

          {/* Stage: everything between the header and the strip */}
          <div style={{ flex: 1, minHeight: 0, minWidth: 0, padding: 12 }}>
            <div style={{ position: 'relative', width: '100%', height: '100%' }}>
              {sharingScreen ? (
                <SharingNotice onStop={() => void toggleScreenShare()} />
              ) : showPicture && pictureStream ? (
                <MeetingPicture stream={pictureStream} />
              ) : members.length > 0 ? (
                <AvatarWall members={members} />
              ) : (
                /* Nobody is listed yet */
                <div
                  style={{
                    position: 'absolute',
                    inset: 0,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: 16,
                    overflow: 'hidden',
                  }}
                >
                  <div
                    style={{
                      width: 80,
                      height: 80,
                      flexShrink: 0,
                      borderRadius: 22,
                      background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 16%, transparent) 0%, color-mix(in srgb, var(--t-violet) 10%, transparent) 100%)',
                      border: '1px solid color-mix(in srgb, var(--t-accent) 20%, transparent)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      color: 'var(--t-accent-text)',
                      animation: 'conferencePulse 3s ease-in-out infinite',
                    }}
                  >
                    <Users size={36} strokeWidth={1.5} />
                  </div>
                  <div style={{ textAlign: 'center' }}>
                    <div style={{ fontSize: '1rem', fontWeight: 600, color: 'var(--t-text-dim)', marginBottom: 6 }}>
                      Waiting for participants
                    </div>
                    <div style={{ fontSize: '0.8rem', color: 'var(--t-text-faint)' }}>
                      Share the room code so others can join
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Strip: the viewer's own preview + who is not in the picture.
              A fixed height, so the stage above it knows its space. */}
          {showStrip && (
            <div
              className="meeting-strip"
              style={{
                height: SELF_VIEW_HEIGHT + 20,
                flexShrink: 0,
                display: 'flex',
                alignItems: 'center',
                gap: 12,
                padding: '0 12px 8px',
                overflowX: 'auto',
                overflowY: 'hidden',
              }}
            >
              {showSelfView && (
                <SelfView stream={selfViewStream} cameraOn={cameraOn} />
              )}
              {stripMembers.map((m) => (
                <MemberChip key={m.id} member={m} />
              ))}
            </div>
          )}
        </div>

        {/* Participant sidebar */}
        {showParticipants && (
          <ParticipantSidebar
            members={members}
            isModerator={isModerator}
            onKick={handleKick}
            onMute={handleMute}
            onClose={() => setShowParticipants(false)}
          />
        )}
      </div>

      {/* Controls bar */}
      <div
        style={{
          height: 80,
          flexShrink: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          gap: 20,
          borderTop: '1px solid var(--t-line-soft)',
          background: 'var(--t-surface)',
          padding: '0 24px',
        }}
      >
        {/* Mute */}
        <CtrlBtn
          onClick={toggleMute}
          label={shownMuted ? 'Unmute' : 'Mute'}
          active={shownMuted}
        >
          {shownMuted ? <MicOff size={20} /> : <Mic size={20} />}
        </CtrlBtn>

        {/* Camera */}
        {hasVideo && (
          <CtrlBtn
            onClick={toggleCamera}
            label={cameraOn ? 'Camera Off' : 'Camera On'}
            active={!cameraOn}
          >
            {cameraOn ? <Video size={20} /> : <VideoOff size={20} />}
          </CtrlBtn>
        )}

        {/* Screen share: travels on the call's video stream, so a video call
            is needed; one sharer at a time. */}
        {hasVideo && (
          <CtrlBtn
            onClick={() => void toggleScreenShare()}
            label={sharingScreen ? 'Stop Share' : 'Share'}
            active={sharingScreen}
            disabled={!sharingScreen && someoneElseSharing}
          >
            {sharingScreen ? <MonitorOff size={20} /> : <Monitor size={20} />}
          </CtrlBtn>
        )}

        {/* Recording indicator/toggle (moderator only) */}
        {isModerator && (
          <CtrlBtn
            onClick={() => void toggleRecording()}
            label={isRecording ? 'Stop Rec' : 'Record'}
            active={isRecording}
          >
            {isRecording ? <Square size={20} /> : <Circle size={20} />}
          </CtrlBtn>
        )}

        {/* Leave */}
        <CtrlBtn onClick={hangupCall} label="Leave" danger>
          <PhoneOff size={20} />
        </CtrlBtn>
      </div>
    </div>
  );
}
