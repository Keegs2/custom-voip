/**
 * Softphone context object + consumer hook, split out of the provider file
 * (`SoftphoneContext.tsx`) so component files export ONLY components
 * (react-refresh/only-export-components — FRONTEND_GLASS_REFACTOR.md §5.3).
 * Import `useSoftphone` from here; the provider stays in `./SoftphoneContext`.
 */
import { createContext, useContext } from 'react';
import type {
  ActiveCall,
  PhoneLineState,
  PresenceStatus,
  SoftphoneConnectionState,
  WebRTCCredentials,
} from '../types/softphone';

export interface SoftphoneContextValue {
  /** Current WebSocket + SIP registration state */
  connectionState: SoftphoneConnectionState;
  /** The currently active (or ringing) call, if any */
  activeCall: ActiveCall | null;
  /** An incoming call awaiting answer/reject — separate from activeCall so UI
   *  can show the incoming banner while another call is ongoing */
  incomingCall: ActiveCall | null;
  /** The user's own presence status */
  presence: PresenceStatus;
  /** Whether the softphone widget is expanded */
  isExpanded: boolean;
  /** WebRTC credentials for the current user (null = no extension) */
  credentials: WebRTCCredentials | null;
  /** Why there are (no) credentials: `none` = a chat-only user (no extension). */
  phoneLine: PhoneLineState;
  /** Unread voicemail count for badge display */
  unreadVoicemailCount: number;
  /** Audio input devices available */
  audioInputDevices: MediaDeviceInfo[];
  /** Audio output devices available */
  audioOutputDevices: MediaDeviceInfo[];
  /** Selected microphone — calls request it with `deviceId: { exact }` */
  selectedMicId: string | null;
  /** Selected speaker — applied (setSinkId) to the one remote-audio sink */
  selectedSpeakerId: string | null;

  /* ── Video streams (null when audio-only call or no active call) ──
   * For <video muted> ONLY. Call AUDIO is played by the Verto client's single
   * sink (lib/verto.ts) — never bind these to an <audio> element, or to an
   * unmuted <video>: the far end would be heard twice. */
  localVideoStream: MediaStream | null;
  remoteVideoStream: MediaStream | null;
  /**
   * Synchronous fallback to read the local stream directly from the VertoClient
   * session. Use this when localVideoStream in state is null but the call is
   * already active (e.g. ConferenceRoom mounts after onStreamChange fired).
   */
  getLocalStream: (callId: string) => MediaStream | null;

  /* ── Actions ── */
  /**
   * Start a call. NEVER rejects: resolves the new call's id, or null when the
   * call could not start (not connected, already on a call, no microphone,
   * the server refused) — in which case the UI state has been rolled back
   * and the user has been told with a toast. `void makeCall(x)` is safe.
   */
  makeCall: (
    destination: string,
    /** `meeting`: the call joins a meeting room (the client then keeps the
     *  room's mixed audio independent of its composited video). */
    options?: { video?: boolean; meeting?: boolean },
  ) => Promise<string | null>;
  startScreenShare: () => Promise<void>;
  stopScreenShare: () => Promise<void>;
  setCameraEnabled: (enabled: boolean) => void;
  /** Answer the ringing call. Never rejects; false = it failed (toast shown, state rolled back). */
  answerCall: () => Promise<boolean>;
  rejectCall: () => void;
  hangupCall: () => void;
  holdCall: () => void;
  unholdCall: () => void;
  muteCall: () => void;
  unmuteCall: () => void;
  sendDTMF: (digit: string) => void;
  setPresence: (status: PresenceStatus) => Promise<void>;
  setExpanded: (expanded: boolean) => void;
  selectMic: (deviceId: string) => void;
  selectSpeaker: (deviceId: string) => void;
  /** Force refresh of voicemail count (e.g. after viewing voicemails) */
  refreshVoicemailCount: () => void;
}

export const SoftphoneContext = createContext<SoftphoneContextValue | null>(null);

export function useSoftphone(): SoftphoneContextValue {
  const ctx = useContext(SoftphoneContext);
  if (!ctx) {
    throw new Error('useSoftphone must be used within a SoftphoneProvider');
  }
  return ctx;
}
