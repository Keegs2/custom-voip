import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { VertoClient, type StreamChangeHandler, type VertoCredentials } from '../lib/verto';
import { getPhoneLine } from '../api/webrtc';
import { updatePresence } from '../api/presence';
import { apiRequest } from '../api/client';
import { getUnreadCount } from '../api/voicemail';
import { ucaasEntitled, voicemailEntitled } from '../components/auth/entitlements';
import { useToast } from '../components/ui/Toast';
import {
  CALL_CONFERENCE_EVENT,
  isAddPersonRoom,
  useAddPersonStore,
  type CallConferenceEventDetail,
} from '../components/softphone/callConference';
import type {
  ActiveCall,
  CallState,
  PhoneLineState,
  PresenceStatus,
  SoftphoneConnectionState,
  WebRTCCredentials,
} from '../types/softphone';
import { useAuth } from './useAuth';
// Context object + SoftphoneContextValue + useSoftphone live in ./useSoftphone
// so this file exports only a component (react-refresh/only-export-components).
import { SoftphoneContext, type SoftphoneContextValue } from './useSoftphone';

/* ─── Provider ───────────────────────────────────────────── */

/** `GET /webrtc/credentials` → what the Verto client registers with. */
function toVertoCredentials(creds: WebRTCCredentials): VertoCredentials {
  return {
    wsUrl: creds.ws_url,
    login: creds.login,
    password: creds.password,
    displayName: creds.display_name,
    iceServers: creds.ice_servers,
  };
}

/** A user-facing sentence for a failed call start / answer. */
function callFailureMessage(err: unknown, fallback: string): string {
  if (err instanceof DOMException) {
    if (err.name === 'NotAllowedError') return 'Microphone access was blocked. Allow it in the browser and try again.';
    if (err.name === 'NotFoundError') return 'No microphone was found.';
    if (err.name === 'NotReadableError') return 'The microphone is in use by another application.';
  }
  return err instanceof Error && err.message ? err.message : fallback;
}

export function SoftphoneProvider({ children }: { children: ReactNode }) {
  const { isAuthenticated, user, isActualAdmin, addLogoutTask } = useAuth();
  const { toastErr, toastOk } = useToast();

  // The softphone is a UCaaS surface. For an account without it this provider
  // does NOTHING: no credentials request, no socket, no microphone prompt, no
  // presence writes. It registers the person signed in, so the REAL identity
  // decides (never a customer-view preview).
  const softphoneEnabled = isAuthenticated && ucaasEntitled(user, isActualAdmin);
  // The unread-voicemail badge follows the voicemail product, which a
  // customer can hold without UCaaS.
  const voicemailEnabled = isAuthenticated && voicemailEntitled(user, isActualAdmin);

  const [connectionState, setConnectionState] = useState<SoftphoneConnectionState>('disconnected');
  const [activeCall, setActiveCall] = useState<ActiveCall | null>(null);
  const [incomingCall, setIncomingCall] = useState<ActiveCall | null>(null);
  const [presence, setPresenceState] = useState<PresenceStatus>('available');
  const [isExpanded, setIsExpanded] = useState(false);
  const [credentials, setCredentials] = useState<WebRTCCredentials | null>(null);
  const [phoneLine, setPhoneLine] = useState<PhoneLineState>('pending');
  const [unreadVoicemailCount, setUnreadVoicemailCount] = useState(0);
  const [audioInputDevices, setAudioInputDevices] = useState<MediaDeviceInfo[]>([]);
  const [audioOutputDevices, setAudioOutputDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedMicId, setSelectedMicId] = useState<string | null>(null);
  const [selectedSpeakerId, setSelectedSpeakerId] = useState<string | null>(null);
  const [localVideoStream, setLocalVideoStream] = useState<MediaStream | null>(null);
  const [remoteVideoStream, setRemoteVideoStream] = useState<MediaStream | null>(null);

  // Duration timer handle
  const durationTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // VertoClient ref — not state because we never want re-renders from it
  const clientRef = useRef<VertoClient | null>(null);
  // Extension ID for presence updates
  const extensionIdRef = useRef<number | null>(null);
  // Ringtone audio
  const ringtoneRef = useRef<HTMLAudioElement | null>(null);
  // Latest call state, readable synchronously from callbacks (state setters
  // are async; the busy/one-call-at-a-time checks must not read a stale value).
  const activeCallRef = useRef<ActiveCall | null>(null);
  const incomingCallRef = useRef<ActiveCall | null>(null);
  useEffect(() => {
    activeCallRef.current = activeCall;
    incomingCallRef.current = incomingCall;
  });
  // True from the moment sign-out starts: nothing may reconnect or write
  // presence after it.
  const signedOutRef = useRef(false);
  // Call id already announced as "now a conference" (say it once per call).
  const conferenceAnnouncedRef = useRef<string | null>(null);

  /* ─── Duration timer ─────────────────────────────────────── */

  const stopDurationTimer = useCallback(() => {
    if (durationTimerRef.current !== null) {
      clearInterval(durationTimerRef.current);
      durationTimerRef.current = null;
    }
  }, []);

  const startDurationTimer = useCallback((callId: string) => {
    stopDurationTimer();
    durationTimerRef.current = setInterval(() => {
      setActiveCall((prev) => {
        if (!prev || prev.id !== callId || !prev.startTime) return prev;
        const elapsed = Math.floor((Date.now() - prev.startTime.getTime()) / 1000);
        return { ...prev, duration: elapsed };
      });
    }, 1000);
  }, [stopDurationTimer]);

  /* ─── Ringtone helpers ───────────────────────────────────── */

  const stopRingtone = useCallback(() => {
    if (ringtoneRef.current) {
      ringtoneRef.current.pause();
      ringtoneRef.current = null;
    }
  }, []);

  const startRingtone = useCallback(() => {
    // Use the Web Audio API to synthesize a simple ring rather than
    // requiring a bundled audio asset. This avoids deployment issues.
    stopRingtone();
    try {
      const audioCtx = new AudioContext();
      let isPlaying = true;

      const ring = () => {
        if (!isPlaying) return;
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.frequency.setValueAtTime(480, audioCtx.currentTime);
        osc.frequency.setValueAtTime(440, audioCtx.currentTime + 0.5);
        gain.gain.setValueAtTime(0.3, audioCtx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 1.0);
        osc.start(audioCtx.currentTime);
        osc.stop(audioCtx.currentTime + 1.0);
        if (isPlaying) {
          setTimeout(ring, 2000);
        }
      };

      ring();

      // Store a pseudo-element with a stop method
      const fakeAudio = {
        pause: () => { isPlaying = false; void audioCtx.close(); },
      } as unknown as HTMLAudioElement;
      ringtoneRef.current = fakeAudio;
    } catch {
      // AudioContext not available — silent ring
    }
  }, [stopRingtone]);

  /* ─── Call state change handler ──────────────────────────── */

  const handleCallStateChange = useCallback((callId: string, state: CallState) => {
    setActiveCall((prev) => {
      if (!prev || prev.id !== callId) return prev;
      const updated = { ...prev, state };
      if (state === 'active' && !prev.startTime) {
        updated.startTime = new Date();
      }
      return updated;
    });

    if (state === 'active') {
      stopRingtone();
      // Answered (here or by the far end): it is no longer "incoming".
      setIncomingCall((prev) => (prev?.id === callId ? null : prev));
      startDurationTimer(callId);
    }

    if (state === 'ended') {
      // The ringing call ended (caller gave up, answered elsewhere, lost
      // connection): the incoming prompt must go with it — otherwise Answer
      // stays on screen for a call that no longer exists.
      setIncomingCall((prev) => (prev?.id === callId ? null : prev));
      if (incomingCallRef.current?.id === callId || activeCallRef.current?.id === callId) {
        stopRingtone();
        stopDurationTimer();
      }
      // Clear active call after a short delay so the UI can show 'ended' briefly
      setTimeout(() => {
        setActiveCall((prev) => (prev?.id === callId ? null : prev));
      }, 1500);
    }
  }, [startDurationTimer, stopDurationTimer, stopRingtone]);

  /* ─── Incoming call handler ──────────────────────────────── */

  const handleIncomingCall = useCallback((call: ActiveCall) => {
    // One call at a time. The Verto client already answers a second caller
    // busy while a call is live; this guards the remaining window (a call
    // that ended in the client but is still shown as "ended" here) so an
    // invite can never replace the call on screen.
    const current = activeCallRef.current;
    if (current && current.id !== call.id && current.state !== 'ended') {
      clientRef.current?.hangupCall(call.id, { cause: 'USER_BUSY', causeCode: 17 });
      return;
    }
    activeCallRef.current = call;
    incomingCallRef.current = call;
    setIncomingCall(call);
    setActiveCall(call);
    setIsExpanded(true);
    startRingtone();
  }, [startRingtone]);

  /* ─── Enumerate audio devices ────────────────────────────── */

  const enumerateDevices = useCallback(async () => {
    try {
      // Request permission first so deviceId/label are populated
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true }).catch(() => null);
      stream?.getTracks().forEach((t) => t.stop());

      const devices = await navigator.mediaDevices.enumerateDevices();
      const inputs = devices.filter((d) => d.kind === 'audioinput');
      const outputs = devices.filter((d) => d.kind === 'audiooutput');
      setAudioInputDevices(inputs);
      setAudioOutputDevices(outputs);
      if (inputs[0] && !selectedMicId) setSelectedMicId(inputs[0].deviceId);
      if (outputs[0] && !selectedSpeakerId) setSelectedSpeakerId(outputs[0].deviceId);
    } catch {
      // Media devices not available (e.g. no permissions yet)
    }
  }, [selectedMicId, selectedSpeakerId]);

  /* ─── Voicemail count ────────────────────────────────────── */

  const refreshVoicemailCount = useCallback(() => {
    if (!voicemailEnabled) return;
    const extId = extensionIdRef.current ?? undefined;
    void getUnreadCount(extId).then((count) => setUnreadVoicemailCount(count));
  }, [voicemailEnabled]);

  // Initial badge count — for every account that has voicemail (it is its
  // own product; it does not depend on a softphone extension).
  useEffect(() => {
    if (!voicemailEnabled) return;
    let cancelled = false;
    void getUnreadCount().then((count) => {
      if (!cancelled) setUnreadVoicemailCount(count);
    });
    return () => {
      cancelled = true;
      setUnreadVoicemailCount(0);
    };
  }, [voicemailEnabled, user?.id]);

  /* ─── Main initialization effect ────────────────────────── */

  useEffect(() => {
    // Not UCaaS-entitled (or signed out): stay completely inert.
    if (!softphoneEnabled) return;

    let cancelled = false;
    signedOutRef.current = false;
    let client: VertoClient | null = null;

    const init = async () => {
      setConnectionState('connecting');

      const line = await getPhoneLine();
      if (cancelled) return;

      if (line.status !== 'ready') {
        // No extension (a chat-only user) or no answer: the softphone stays
        // dormant. `none` lets the widget still offer chat and contacts.
        setConnectionState('disconnected');
        setCredentials(null);
        setPhoneLine(line.status);
        return;
      }
      const creds = line.credentials;
      setPhoneLine('ready');

      setCredentials(creds);
      extensionIdRef.current = creds.extension_id;

      // Enumerate audio devices now that we know we'll need them
      await enumerateDevices();
      if (cancelled) return;

      client = new VertoClient({
        ...toVertoCredentials(creds),
        // The server refused the login (password rotated / extension
        // removed): fetch the current credentials before the next attempt.
        refreshCredentials: async () => {
          const line = await getPhoneLine();
          if (cancelled) return null;
          const fresh = line.status === 'ready' ? line.credentials : null;
          setCredentials(fresh);
          setPhoneLine(line.status);
          extensionIdRef.current = fresh?.extension_id ?? null;
          return fresh ? toVertoCredentials(fresh) : null;
        },
      });

      client.onIncomingCall = (call) => {
        if (!cancelled) handleIncomingCall(call);
      };
      client.onCallStateChange = (callId, state) => {
        if (!cancelled) handleCallStateChange(callId, state);
      };
      client.onConnectionState = (state) => {
        if (!cancelled) setConnectionState(state);
      };
      client.onRegistered = () => {
        if (cancelled || signedOutRef.current) return;
        void updatePresence('available').catch(() => undefined);
      };
      client.onUnregistered = () => {
        // Sign-out sets presence itself, BEFORE the token goes (see the
        // logout task below) — never from here, where it may already be gone.
        if (cancelled || signedOutRef.current) return;
        void updatePresence('offline').catch(() => undefined);
      };
      // Connection problems show in the status indicator and are retried by
      // the client (onError is deliberately not surfaced). A problem with a
      // CALL or a device is something the user must know about.
      client.onCallError = (err) => {
        if (!cancelled) toastErr(err.message);
      };
      const handleStreamChange: StreamChangeHandler = (_callId, kind, stream) => {
        if (cancelled) return;
        if (kind === 'local') {
          setLocalVideoStream(stream);
          // A screen share can end from the browser's own "Stop sharing" bar,
          // without any call from the UI: keep the call's flag true to the
          // client (a no-op when it already matches).
          const sharing = client?.isScreenSharing(_callId) === true;
          setActiveCall((prev) => (
            prev && prev.id === _callId && prev.isScreenSharing !== sharing
              ? { ...prev, isScreenSharing: sharing }
              : prev
          ));
        } else {
          setRemoteVideoStream(stream);
        }
      };
      client.onStreamChange = handleStreamChange;
      // Somebody added a person to this softphone's call (three-way calling):
      // FreeSWITCH says our call joined a room. Tell the call view (it reads
      // who is on the call from the API) and, when it was not this user who
      // added the person, say so once: the other party's softphone must show
      // that the call became a conference.
      client.onCallConference = (callId, action, room) => {
        if (cancelled || !isAddPersonRoom(room)) return;
        window.dispatchEvent(
          new CustomEvent<CallConferenceEventDetail>(CALL_CONFERENCE_EVENT, {
            detail: { callId, action, room },
          }),
        );
        if (action !== 'join' || activeCallRef.current?.id !== callId) return;
        if (conferenceAnnouncedRef.current === callId) return;
        conferenceAnnouncedRef.current = callId;
        if (useAddPersonStore.getState().pending?.callId !== callId) {
          toastOk('This call is now a conference call.');
        }
      };

      clientRef.current = client;
      // Connects, logs in, and stays connected (capped backoff, no attempt
      // limit, retries on `online` / tab focus) until stop().
      client.start();
    };

    void init();

    // Sign-out: while the session token is still valid, stop the client (so
    // it cannot reconnect) and set presence offline. AuthContext awaits this
    // before it removes the token.
    const removeLogoutTask = addLogoutTask(async () => {
      signedOutRef.current = true;
      const wasRegistered = clientRef.current?.registered === true;
      clientRef.current?.stop();
      if (wasRegistered) await updatePresence('offline').catch(() => undefined);
    });

    return () => {
      cancelled = true;
      removeLogoutTask();
      client?.stop();
      if (clientRef.current === client) clientRef.current = null;
      stopDurationTimer();
      stopRingtone();
      // No presence write here: this cleanup also runs AFTER sign-out, when
      // there is no token left to send (the logout task above already did it;
      // a closed tab is covered by the server's presence TTL).
      activeCallRef.current = null;
      incomingCallRef.current = null;
      setActiveCall(null);
      setIncomingCall(null);
      setLocalVideoStream(null);
      setRemoteVideoStream(null);
      setCredentials(null);
      setPhoneLine('pending');
      setConnectionState('disconnected');
      extensionIdRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [softphoneEnabled, user?.id]);

  /* ─── Presence heartbeat ────────────────────────────────── */

  useEffect(() => {
    if (connectionState !== 'registered') return;

    // Send an immediate heartbeat, then repeat every 30 s.
    // The server TTL is 60 s, so 30 s gives a comfortable margin.
    // Errors are swallowed — the heartbeat is fire-and-forget.
    // Each heartbeat carries the status shown here: after a gap longer than
    // the TTL (throttled background tab, sleep, API restart) the server has
    // stored 'offline', and a timestamp-only heartbeat would leave this user
    // offline in everyone's contacts until the next sign-in.
    const beat = () =>
      apiRequest('PUT', '/v1/presence/heartbeat', { status: presence }).catch(() => undefined);
    void beat();

    const interval = setInterval(() => void beat(), 30_000);

    return () => clearInterval(interval);
  }, [connectionState, presence]);

  /* ─── Action implementations ─────────────────────────────── */

  const makeCall = useCallback(async (
    destination: string,
    options?: { video?: boolean; meeting?: boolean },
  ): Promise<string | null> => {
    const client = clientRef.current;
    if (!client || !client.registered) {
      toastErr('The softphone is not connected yet. Try again in a moment.');
      return null;
    }
    const current = activeCallRef.current;
    if (current && current.state !== 'ended') {
      toastErr('You are already on a call. Hang up before starting another.');
      return null;
    }

    let call: ActiveCall;
    try {
      // Inside the click that started the call: let the sink play.
      client.resumeRemoteAudio();
      call = await client.makeCall(destination, options);
    } catch (err) {
      // The client released the microphone and the peer connection. Roll the
      // UI back to "no call" (unless another call arrived meanwhile) and say why.
      setActiveCall((prev) => (prev && prev.state !== 'ended' && prev.direction === 'inbound' ? prev : null));
      setLocalVideoStream(null);
      setRemoteVideoStream(null);
      stopDurationTimer();
      toastErr(`Call failed: ${callFailureMessage(err, 'the call could not be started')}`);
      return null;
    }

    activeCallRef.current = call;
    setActiveCall({ ...call });
    setIsExpanded(true);
    return call.id;
  }, [stopDurationTimer, toastErr]);

  const startScreenShare = useCallback(async (): Promise<void> => {
    const call = activeCall;
    if (!call) return;
    await clientRef.current?.startScreenShare(call.id);
    setActiveCall((prev) => (prev ? { ...prev, isScreenSharing: true } : prev));
  }, [activeCall]);

  const stopScreenShare = useCallback(async (): Promise<void> => {
    const call = activeCall;
    if (!call) return;
    await clientRef.current?.stopScreenShare(call.id);
    setActiveCall((prev) => (prev ? { ...prev, isScreenSharing: false } : prev));
  }, [activeCall]);

  const setCameraEnabled = useCallback((enabled: boolean): void => {
    const call = activeCall;
    if (!call) return;
    clientRef.current?.setCameraEnabled(call.id, enabled);
  }, [activeCall]);

  const answerCall = useCallback(async (): Promise<boolean> => {
    const client = clientRef.current;
    const incoming = incomingCallRef.current;
    if (!client || !incoming) return false;

    stopRingtone();
    // Optimistic: the prompt goes away while the microphone opens.
    setIncomingCall(null);
    incomingCallRef.current = null;

    try {
      await client.answerCall(incoming.id);
    } catch (err) {
      // The client declined the call, stopped the tracks and closed the peer
      // (its `ended` event clears the call). Make sure nothing answer-ish is
      // left on screen, and tell the user.
      stopDurationTimer();
      setActiveCall((prev) => (prev?.id === incoming.id ? { ...prev, state: 'ended' } : prev));
      setTimeout(() => {
        setActiveCall((prev) => (prev?.id === incoming.id ? null : prev));
      }, 1500);
      toastErr(`Could not answer: ${callFailureMessage(err, 'the call could not be connected')}`);
      return false;
    }

    setActiveCall((prev) =>
      prev?.id === incoming.id ? { ...prev, state: 'active', startTime: prev.startTime ?? new Date() } : prev,
    );
    startDurationTimer(incoming.id);
    return true;
  }, [startDurationTimer, stopDurationTimer, stopRingtone, toastErr]);

  const rejectCall = useCallback((): void => {
    const client = clientRef.current;
    const incoming = incomingCallRef.current;
    if (!incoming) return;

    stopRingtone();
    setIncomingCall(null);
    incomingCallRef.current = null;
    client?.rejectCall(incoming.id);
    setActiveCall((prev) => (prev?.id === incoming.id ? null : prev));
  }, [stopRingtone]);

  const hangupCall = useCallback((): void => {
    const client = clientRef.current;
    const call = activeCall;
    if (!call) return;

    stopRingtone();
    client?.hangupCall(call.id);
    stopDurationTimer();
    setActiveCall((prev) =>
      prev?.id === call.id ? { ...prev, state: 'ended' } : prev,
    );
    setTimeout(() => {
      setActiveCall((prev) => (prev?.id === call.id ? null : prev));
    }, 1500);
  }, [activeCall, stopDurationTimer, stopRingtone]);

  const holdCall = useCallback((): void => {
    const call = activeCall;
    if (!call) return;
    clientRef.current?.holdCall(call.id);
    setActiveCall((prev) => (prev ? { ...prev, held: true, state: 'held' } : prev));
    stopDurationTimer();
  }, [activeCall, stopDurationTimer]);

  const unholdCall = useCallback((): void => {
    const call = activeCall;
    if (!call) return;
    clientRef.current?.unholdCall(call.id);
    setActiveCall((prev) => (prev ? { ...prev, held: false, state: 'active' } : prev));
    startDurationTimer(call.id);
  }, [activeCall, startDurationTimer]);

  const muteCall = useCallback((): void => {
    const call = activeCall;
    if (!call) return;
    clientRef.current?.muteCall(call.id);
    setActiveCall((prev) => (prev ? { ...prev, muted: true } : prev));
  }, [activeCall]);

  const unmuteCall = useCallback((): void => {
    const call = activeCall;
    if (!call) return;
    clientRef.current?.unmuteCall(call.id);
    setActiveCall((prev) => (prev ? { ...prev, muted: false } : prev));
  }, [activeCall]);

  const sendDTMF = useCallback((digit: string): void => {
    const call = activeCall;
    if (!call) return;
    clientRef.current?.sendDTMF(call.id, digit);
  }, [activeCall]);

  const setPresence = useCallback(async (status: PresenceStatus): Promise<void> => {
    setPresenceState(status);
    await updatePresence(status).catch(() => undefined);
  }, []);

  const setExpanded = useCallback((expanded: boolean): void => {
    setIsExpanded(expanded);
  }, []);

  // Both setters hand the choice to the Verto client IMMEDIATELY (not only via
  // the effect below, which runs after the next render): the conference lobby
  // picks a microphone and starts the call in the same click.
  const selectMic = useCallback((deviceId: string): void => {
    setSelectedMicId(deviceId);
    clientRef.current?.setAudioInput(deviceId);
  }, []);

  const selectSpeaker = useCallback((deviceId: string): void => {
    setSelectedSpeakerId(deviceId);
    clientRef.current?.setAudioOutput(deviceId);
  }, []);

  // The selection is only real once the Verto client has it: the microphone
  // is requested with `deviceId: { exact }` and the speaker is applied to the
  // one remote-audio sink with setSinkId. Runs on every change and again when
  // a (new) client registers.
  useEffect(() => {
    const client = clientRef.current;
    if (!client) return;
    client.setAudioInput(selectedMicId);
    client.setAudioOutput(selectedSpeakerId);
  }, [selectedMicId, selectedSpeakerId, connectionState]);

  // Keep the device lists current (headset plugged in / removed).
  useEffect(() => {
    if (!softphoneEnabled || !credentials || !navigator.mediaDevices?.addEventListener) return;
    const refresh = () => {
      void navigator.mediaDevices.enumerateDevices().then((devices) => {
        setAudioInputDevices(devices.filter((d) => d.kind === 'audioinput'));
        setAudioOutputDevices(devices.filter((d) => d.kind === 'audiooutput'));
      }).catch(() => undefined);
    };
    navigator.mediaDevices.addEventListener('devicechange', refresh);
    return () => navigator.mediaDevices.removeEventListener('devicechange', refresh);
  }, [softphoneEnabled, credentials]);

  const getLocalStream = useCallback((callId: string): MediaStream | null => {
    return clientRef.current?.getLocalStream(callId) ?? null;
  }, []);

  const value: SoftphoneContextValue = {
    connectionState,
    activeCall,
    incomingCall,
    presence,
    isExpanded,
    credentials,
    phoneLine,
    unreadVoicemailCount,
    audioInputDevices,
    audioOutputDevices,
    selectedMicId,
    selectedSpeakerId,
    localVideoStream,
    remoteVideoStream,
    getLocalStream,
    makeCall,
    answerCall,
    rejectCall,
    hangupCall,
    holdCall,
    unholdCall,
    muteCall,
    unmuteCall,
    sendDTMF,
    setPresence,
    setExpanded,
    selectMic,
    selectSpeaker,
    refreshVoicemailCount,
    startScreenShare,
    stopScreenShare,
    setCameraEnabled,
  };

  return (
    <SoftphoneContext.Provider value={value}>
      {children}
    </SoftphoneContext.Provider>
  );
}
