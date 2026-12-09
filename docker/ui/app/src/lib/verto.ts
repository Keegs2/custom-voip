/** Generate a UUID that works in both secure and insecure contexts */
function generateUUID(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  // Fallback for non-secure contexts (HTTP)
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/**
 * Lightweight Verto JSON-RPC 2.0 client for FreeSWITCH mod_verto.
 *
 * Protocol overview:
 *   - Transport: WebSocket (WSS)
 *   - Encoding: JSON-RPC 2.0
 *   - Auth: verto.login (session-based, not SIP REGISTER)
 *   - Calls: verto.invite / verto.answer / verto.bye / verto.info / verto.modify
 *
 * This is intentionally written without any external dependencies — only native
 * browser WebSocket and RTCPeerConnection APIs are used.
 *
 * LOGGING RULE: nothing in this file logs the login, the password, an SDP, a
 * phone number or a caller name. Diagnostics carry the call id and a state
 * name only (`log()` below is silent in production builds).
 */

import type { ActiveCall, CallState, SoftphoneConnectionState } from '../types/softphone';

/** Development-only diagnostics. Never pass credentials, numbers or SDP. */
function log(message: string): void {
  if (import.meta.env.DEV) console.debug(`[Verto] ${message}`);
}

/* ─── Internal Types ─────────────────────────────────────── */

interface JsonRpcRequest {
  jsonrpc: '2.0';
  method: string;
  params: Record<string, unknown>;
  id: number;
}

interface JsonRpcResponse {
  jsonrpc: '2.0';
  id?: number;
  result?: unknown;
  error?: { code: number; message: string; data?: unknown };
}

interface PendingRpc {
  resolve: (result: unknown) => void;
  reject: (error: Error) => void;
  timeoutHandle: ReturnType<typeof setTimeout>;
}

interface VertoDialogParams {
  callID: string;
  destination_number?: string;
  caller_id_number?: string;
  caller_id_name?: string;
  remote_caller_id_number?: string;
  remote_caller_id_name?: string;
  login?: string;
}

interface VertoCallSession {
  call: ActiveCall;
  peerConnection: RTCPeerConnection;
  localStream: MediaStream | null;
  remoteStream: MediaStream;
  /**
   * The original camera stream, held separately so we can revert to it after
   * screen share stops. Null for audio-only calls.
   */
  cameraStream: MediaStream | null;
  /**
   * Meeting-room call: the far end's audio is a conference MIX and its video
   * a composited picture, so the two must not be lip-synced by the browser
   * (see `separateVideoSync`). Unset for ordinary calls.
   */
  meeting?: boolean;
}

/**
 * Put the video of a remote SDP in a media stream of its own.
 *
 * FreeSWITCH announces its audio and its video under ONE stream id (msid), and
 * a browser lip-syncs the tracks of one stream: it holds the audio back until
 * the video that "belongs" to it has been decoded. In a meeting the audio is
 * the conference mix and the video is a picture composited a few frames later,
 * so that coupling only adds delay to every voice, and any pause in the video
 * (a keyframe wait, a layout change, packet loss) is turned into stretched or
 * squeezed audio. With its own stream id the video is played as it arrives and
 * the audio is never touched by it.
 *
 * Only the video section's stream id is renamed; nothing else in the SDP
 * changes. Used for meeting-room calls only: a one-to-one video call keeps the
 * shared id (there the two really are one person's camera and microphone).
 */
function separateVideoSync(sdp: string): string {
  const eol = sdp.includes('\r\n') ? '\r\n' : '\n';
  let inVideo = false;
  let renamed = false;
  const suffix = '-video';
  const lines = sdp.split(/\r?\n/).map((line) => {
    if (line.startsWith('m=')) {
      inVideo = line.startsWith('m=video');
      return line;
    }
    // Session level: announce the renamed stream beside the original one.
    const semantic = /^a=msid-semantic:\s*WMS\s+(\S+)\s*$/.exec(line);
    if (semantic && semantic[1] !== '*') {
      return `${line.trimEnd()} ${semantic[1]}${suffix}`;
    }
    if (!inVideo) return line;
    // a=ssrc:<n> msid:<stream> <track>   |   a=ssrc:<n> mslabel:<stream>
    const viaSsrc = /^(a=ssrc:\d+ (?:msid|mslabel):)(\S+)(.*)$/.exec(line);
    if (viaSsrc) {
      renamed = true;
      return `${viaSsrc[1]}${viaSsrc[2]}${suffix}${viaSsrc[3]}`;
    }
    // a=msid:<stream> <track>
    const direct = /^(a=msid:)(\S+)(.*)$/.exec(line);
    if (direct && direct[2] !== '-') {
      renamed = true;
      return `${direct[1]}${direct[2]}${suffix}${direct[3]}`;
    }
    return line;
  });
  return renamed ? lines.join(eol) : sdp;
}

/** What the client needs to register: from `GET /webrtc/credentials`. */
export interface VertoCredentials {
  wsUrl: string;
  login: string;
  password: string;
  displayName: string;
  iceServers: RTCIceServer[];
}

export interface VertoConfig extends VertoCredentials {
  /**
   * Called before the next connection attempt after the server REJECTED the
   * login (the softphone password was rotated, or the extension was removed).
   * Resolve fresh credentials, or null when the user no longer has an
   * extension — the client then stops for good.
   */
  refreshCredentials?: () => Promise<VertoCredentials | null>;
}

/* ─── Event Callback Types ───────────────────────────────── */

export type IncomingCallHandler = (call: ActiveCall) => void;
export type CallStateChangeHandler = (callId: string, state: CallState) => void;
export type RegistrationHandler = () => void;
export type ErrorHandler = (error: Error) => void;
export type ConnectionStateHandler = (state: SoftphoneConnectionState) => void;
/**
 * FreeSWITCH moved one of this client's calls into (or out of) a conference
 * room. `room` is the room's name on the media server.
 */
export type CallConferenceHandler = (callId: string, action: 'join' | 'part', room: string) => void;

/* ─── Stream event callback ──────────────────────────────── */

/** Fired when local or remote streams change (e.g. screen share started) */
export type StreamChangeHandler = (
  callId: string,
  kind: 'local' | 'remote',
  stream: MediaStream | null,
) => void;

/* ─── RPC timeout (ms) ───────────────────────────────────── */
// verto.invite needs extra time for ICE gathering + FS processing
const RPC_TIMEOUT_MS = 30_000;

/* ─── Reconnect back-off ─────────────────────────────────── */
// Capped, and WITHOUT an attempt limit: a softphone that gives up after a
// few tries stays dead until the page is reloaded (a laptop that slept, a
// media server restart). It keeps trying every 30 s for as long as the user
// is signed in.
const RECONNECT_DELAYS_MS = [1_000, 2_000, 5_000, 10_000, 30_000];

/** How long one WebSocket open may take before the attempt is abandoned. */
const CONNECT_TIMEOUT_MS = 15_000;

/** Thrown by login() when FreeSWITCH refuses the credentials. */
class VertoAuthError extends Error {
  constructor() {
    super('The softphone sign-in was refused');
    this.name = 'VertoAuthError';
  }
}

/** A JSON-RPC error reply from FreeSWITCH (as opposed to a transport failure). */
class VertoRpcError extends Error {
  readonly code: number;

  constructor(code: number, message: string) {
    super(`Verto RPC error ${code}: ${message}`);
    this.name = 'VertoRpcError';
    this.code = code;
  }
}

/** Q.850 causes sent with verto.bye. */
const CAUSE_NORMAL_CLEARING = { cause: 'NORMAL_CLEARING', causeCode: 16 } as const;
const CAUSE_USER_BUSY = { cause: 'USER_BUSY', causeCode: 17 } as const;
const CAUSE_CALL_REJECTED = { cause: 'CALL_REJECTED', causeCode: 21 } as const;

/** Camera request for a meeting-room call (see `acquireMedia`). */
const MEETING_CAMERA: MediaTrackConstraints = {
  width: { ideal: 640 },
  height: { ideal: 360 },
  frameRate: { ideal: 15, max: 30 },
};

/**
 * Screen-share request. `selfBrowserSurface` is not in every TypeScript DOM
 * library yet, hence the widened type.
 */
const SCREEN_SHARE_OPTIONS: DisplayMediaStreamOptions & { selfBrowserSurface?: 'include' | 'exclude' } = {
  video: true,
  selfBrowserSurface: 'exclude',
};

/**
 * VertoClient — manages one WebSocket connection to a FreeSWITCH mod_verto
 * endpoint. Handles login, call lifecycle, and SDP negotiation via
 * RTCPeerConnection entirely without SIP.
 *
 * Usage:
 *   const client = new VertoClient(config);
 *   client.onIncomingCall = (call) => { ... };
 *   client.onCallStateChange = (id, state) => { ... };
 *   client.onConnectionState = (state) => { ... };
 *   client.start();                       // connects and STAYS connected
 *   const call = await client.makeCall('1002');
 *   client.stop();                        // sign-out / unmount: no reconnect
 *
 * Connection supervision: `start()` runs one loop — open the socket, log in,
 * and on ANY loss (error, server close of any code including 1000, failed
 * login) go through the single `scheduleReconnect()` with capped backoff,
 * forever, until `stop()`. Coming back online or back to the tab retries
 * immediately.
 *
 * One call at a time: while a call exists that has not ended, a second
 * inbound invite is answered busy and never surfaces.
 *
 * Audio: ONE remote-audio sink (`remoteAudio`, a detached <audio>) plays the
 * far end for every call; the selected speaker is applied to it with
 * setSinkId, and the selected microphone is requested with
 * `deviceId: { exact }`. No component renders its own <audio> for call audio.
 */
export class VertoClient {
  /* Public event handlers — assign before connecting */
  onIncomingCall: IncomingCallHandler = () => undefined;
  onCallStateChange: CallStateChangeHandler = () => undefined;
  onRegistered: RegistrationHandler = () => undefined;
  onUnregistered: RegistrationHandler = () => undefined;
  onError: ErrorHandler = () => undefined;
  /** Fires when local/remote streams are updated — use this to wire up <video> elements */
  onStreamChange: StreamChangeHandler = () => undefined;

  /**
   * Something went wrong WITH A CALL or a device (media connection lost, the
   * answer could not be applied, the selected microphone/speaker could not be
   * used). Worth telling the user. Connection trouble is NOT reported here —
   * it goes to onError / onConnectionState, and is retried automatically.
   */
  onCallError: ErrorHandler = () => undefined;
  /** Connection lifecycle — drives the UI's connection indicator. */
  onConnectionState: ConnectionStateHandler = () => undefined;
  /**
   * One of this client's calls joined or left a conference room on the media
   * server (for example somebody added a person to a two-party call). Sent by
   * FreeSWITCH on this socket's private channel; no subscription is needed.
   */
  onCallConference: CallConferenceHandler = () => undefined;

  private config: VertoConfig;
  private ws: WebSocket | null = null;
  private sessId: string;
  private rpcIdCounter = 0;
  private pendingRpcs = new Map<number, PendingRpc>();
  private sessions = new Map<string, VertoCallSession>();
  private isLoggedIn = false;
  /** start() was called and stop() was not: keep the connection alive. */
  private running = false;
  /** An open+login attempt is in flight (never run two at once). */
  private attemptInFlight = false;
  /** The last login was refused: refresh credentials before retrying. */
  private credentialsRejected = false;
  private reconnectAttempt = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;

  /** The ONE remote-audio sink (created on first use, reused for every call). */
  private remoteAudio: HTMLAudioElement | null = null;
  private remoteAudioPlayTimer: ReturnType<typeof setTimeout> | null = null;
  /** Call whose audio the sink is playing. */
  private remoteAudioCallId: string | null = null;
  /** Selected devices (null = the system default). */
  private audioInputId: string | null = null;
  private audioOutputId: string | null = null;

  constructor(config: VertoConfig) {
    this.config = config;
    // Session ID persists across reconnects in the same browser session
    this.sessId = `sess-${generateUUID()}`;
  }

  /* ─── Connection management ────────────────────────────── */

  /**
   * Connect, log in, and stay connected until stop(). Safe to call once; all
   * progress is reported through onConnectionState / onRegistered / onError.
   */
  start(): void {
    if (this.running) return;
    this.running = true;
    window.addEventListener('online', this.handleWake);
    document.addEventListener('visibilitychange', this.handleWake);
    void this.attemptConnection();
  }

  /**
   * Stop for good (sign-out, provider unmount): ends every call, closes the
   * socket and never reconnects. A stopped client cannot be restarted.
   */
  stop(): void {
    this.running = false;
    window.removeEventListener('online', this.handleWake);
    document.removeEventListener('visibilitychange', this.handleWake);
    this.cancelReconnect();
    // Hang up properly while the socket can still carry the message.
    for (const [callId, session] of this.sessions) {
      if (session.call.state !== 'ended') this.sendBye(callId, CAUSE_NORMAL_CLEARING);
    }
    this.endAllSessions();
    this.closeSocket(1000, 'Client stopped');
    this.isLoggedIn = false;
    this.rejectAllPending(new Error('Client stopped'));
    this.releaseRemoteAudio();
  }

  /** True between a successful login and the next loss of the socket. */
  get registered(): boolean {
    return this.isLoggedIn;
  }

  /* ─── Devices ──────────────────────────────────────────── */

  /**
   * Microphone for calls. Applied to the NEXT getUserMedia and, when a call
   * is up, swapped into it right away.
   */
  setAudioInput(deviceId: string | null): void {
    if (this.audioInputId === deviceId) return;
    this.audioInputId = deviceId;
    for (const [callId, session] of this.sessions) {
      if (session.call.state !== 'ended' && session.localStream) {
        void this.swapMicrophone(callId).catch(() => {
          this.onCallError(new Error('Could not switch to the selected microphone'));
        });
      }
    }
  }

  /** Speaker for calls — applied to the one remote-audio sink. */
  setAudioOutput(deviceId: string | null): void {
    this.audioOutputId = deviceId;
    if (this.remoteAudio) void this.applySink(this.remoteAudio);
  }

  /**
   * Call from a user gesture (Answer / Join click) to (re)start the sink:
   * a track that arrived before any gesture may have been blocked by the
   * browser's autoplay policy.
   */
  resumeRemoteAudio(): void {
    this.remoteAudio?.play().catch(() => undefined);
  }

  /* ─── Private: one connection attempt ──────────────────── */

  private async attemptConnection(): Promise<void> {
    if (!this.running || this.attemptInFlight || this.isLoggedIn) return;
    this.attemptInFlight = true;
    this.cancelReconnect();
    this.onConnectionState('connecting');

    try {
      // The server refused the last login: the password was rotated or the
      // extension is gone. Ask for current credentials before trying again.
      if (this.credentialsRejected && this.config.refreshCredentials) {
        const fresh = await this.config.refreshCredentials();
        if (!this.running) return;
        if (!fresh) {
          // No extension any more — nothing to register. Stop quietly.
          this.running = false;
          this.onConnectionState('disconnected');
          return;
        }
        this.config = { ...this.config, ...fresh };
        this.credentialsRejected = false;
      }

      await this.openSocket();
      if (!this.running) return;
      this.onConnectionState('connected');

      await this.login();
      if (!this.running) return;

      this.reconnectAttempt = 0;
      this.onConnectionState('registered');
      this.onRegistered();
    } catch (err) {
      if (!this.running) return;
      if (err instanceof VertoAuthError) this.credentialsRejected = true;
      this.onConnectionState('error');
      this.onError(err instanceof Error ? err : new Error('Softphone connection failed'));
      // Drop the half-open socket; its close handler is detached first so
      // this path schedules the ONE reconnect itself.
      this.closeSocket(1000, 'Attempt failed');
      this.scheduleReconnect();
    } finally {
      this.attemptInFlight = false;
    }
  }

  private openSocket(): Promise<void> {
    return new Promise((resolve, reject) => {
      this.closeSocket(1000, 'Reconnecting');

      let ws: WebSocket;
      try {
        ws = new WebSocket(this.config.wsUrl, 'verto');
      } catch {
        reject(new Error('The softphone server address is not valid'));
        return;
      }
      this.ws = ws;

      let settled = false;
      const timeout = setTimeout(() => {
        if (settled) return;
        settled = true;
        reject(new Error('Timed out connecting to the softphone server'));
      }, CONNECT_TIMEOUT_MS);

      ws.addEventListener('open', () => {
        if (settled) return;
        settled = true;
        clearTimeout(timeout);
        resolve();
      }, { once: true });

      // Before the socket opens, an error/close fails this attempt. After
      // it, `handleClose` owns the loss (it is the registered close handler).
      const failBeforeOpen = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timeout);
        reject(new Error('Could not reach the softphone server'));
      };
      ws.addEventListener('error', failBeforeOpen, { once: true });
      ws.addEventListener('close', failBeforeOpen, { once: true });

      ws.addEventListener('message', this.handleMessage);
      ws.addEventListener('close', this.handleClose);
    });
  }

  /** Detach our handlers and close the current socket, if any. */
  private closeSocket(code: number, reason: string): void {
    const ws = this.ws;
    if (!ws) return;
    this.ws = null;
    ws.removeEventListener('message', this.handleMessage);
    ws.removeEventListener('close', this.handleClose);
    try {
      ws.close(code, reason);
    } catch {
      /* already closed */
    }
  }

  /* ─── Authentication ───────────────────────────────────── */

  private async login(): Promise<void> {
    try {
      await this.sendRpc('login', {
        login: this.config.login,
        passwd: this.config.password,
        sessid: this.sessId,
      });
    } catch (err) {
      // A JSON-RPC error reply to `login` is FreeSWITCH refusing the
      // credentials. A dropped socket / timeout is a transport failure and
      // is rethrown as-is (retry with the same credentials).
      if (err instanceof VertoRpcError) throw new VertoAuthError();
      throw err;
    }
    this.isLoggedIn = true;
    log('registered');
  }

  /* ─── Outbound call ────────────────────────────────────── */

  async makeCall(
    destination: string,
    options?: { video?: boolean; meeting?: boolean },
  ): Promise<ActiveCall> {
    if (!this.isLoggedIn) throw new Error('The softphone is not connected');
    if (this.hasLiveCall()) throw new Error('You are already on a call');

    const callId = generateUUID();
    const isVideo = options?.video === true;

    // Everything acquired below is released on ANY failure before the session
    // is registered: the microphone/camera tracks and the peer connection.
    let localStream: MediaStream | null = null;
    let pc: RTCPeerConnection | null = null;
    let sdp: string;
    const remoteStream = new MediaStream();

    try {
      localStream = await this.acquireMedia(isVideo, options?.meeting === true);
      pc = this.createPeerConnection(callId);
      pc.ontrack = (ev) => this.handleRemoteTrack(callId, remoteStream, ev);

      const stream = localStream;
      stream.getTracks().forEach((track) => pc!.addTrack(track, stream));

      const offer = await pc.createOffer({
        offerToReceiveAudio: true,
        offerToReceiveVideo: isVideo,
      });
      await pc.setLocalDescription(offer);

      // Wait for ICE gathering to complete before sending the SDP
      sdp = await this.gatherIceCandidates(pc);
      if (!sdp) throw new Error('Could not prepare the call (no media description)');
    } catch (err) {
      localStream?.getTracks().forEach((t) => t.stop());
      pc?.close();
      throw err;
    }

    const call: ActiveCall = {
      id: callId,
      direction: 'outbound',
      state: 'dialing',
      remoteNumber: destination,
      remoteName: destination,
      startTime: null,
      duration: 0,
      muted: false,
      held: false,
      isVideo,
      isScreenSharing: false,
    };

    this.sessions.set(callId, {
      call,
      peerConnection: pc,
      localStream,
      remoteStream,
      cameraStream: isVideo ? localStream : null,
      meeting: options?.meeting === true,
    });

    // Notify listener so the UI can attach the local stream to a <video> element
    if (isVideo) {
      this.onStreamChange(callId, 'local', localStream);
    }

    const [callerNumber, callerName] = this.parseLogin();

    try {
      await this.sendRpc('verto.invite', {
        dialogParams: {
          callID: callId,
          destination_number: destination,
          caller_id_number: callerNumber,
          caller_id_name: callerName,
          login: this.config.login,
        } satisfies VertoDialogParams,
        sdp,
      });
    } catch (err) {
      // FS rejected the invite or the RPC timed out — release media + peer,
      // tell the UI, and propagate.
      log(`invite failed (callId=${callId})`);
      this.endSession(callId);
      throw err;
    }

    this.updateCallState(callId, 'ringing');
    return call;
  }

  /* ─── Answer incoming call ─────────────────────────────── */

  async answerCall(callId: string): Promise<void> {
    const session = this.sessions.get(callId);
    if (!session) throw new Error('That call is no longer ringing');

    // This runs inside the Answer click: (re)start the sink now, while the
    // browser still counts it as a user gesture.
    this.resumeRemoteAudio();

    try {
      // For incoming calls, answer with audio only unless the offer included video
      const hasRemoteVideo = session.peerConnection
        .getTransceivers()
        .some((t) => t.receiver.track.kind === 'video');

      const localStream = await this.acquireMedia(hasRemoteVideo);
      // The caller may have hung up while the permission prompt was open.
      if (this.sessions.get(callId) !== session || session.call.state === 'ended') {
        localStream.getTracks().forEach((t) => t.stop());
        throw new Error('The caller hung up');
      }
      session.localStream = localStream;
      if (hasRemoteVideo) {
        session.cameraStream = localStream;
      }

      const pc = session.peerConnection;
      localStream.getTracks().forEach((track) => pc.addTrack(track, localStream));

      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);
      const sdp = await this.gatherIceCandidates(pc);

      await this.sendRpc('verto.answer', {
        dialogParams: { callID: callId, login: this.config.login } satisfies VertoDialogParams,
        sdp,
      });

      this.updateCallState(callId, 'active');
      session.call.startTime = new Date();

      if (hasRemoteVideo) {
        this.onStreamChange(callId, 'local', localStream);
      }
    } catch (err) {
      // Could not answer (no microphone, negotiation or RPC failure): the
      // call cannot proceed. Tell FreeSWITCH, stop the tracks, close the peer
      // and report it ended, so nothing is left ringing or holding the mic.
      if (this.sessions.get(callId) === session) {
        this.hangupCall(callId, CAUSE_CALL_REJECTED);
      }
      throw err;
    }
  }

  /* ─── Hangup ───────────────────────────────────────────── */

  hangupCall(callId: string, cause?: { cause: string; causeCode: number }): void {
    const session = this.sessions.get(callId);
    if (!session) return;

    // Fire and forget — we still clean up locally regardless of ws state
    void this.sendRpc('verto.bye', {
      dialogParams: { callID: callId, login: this.config.login } satisfies VertoDialogParams,
      ...(cause ?? {}),
    }).catch(() => undefined);

    this.endSession(callId);
  }

  /** Decline a ringing inbound call (the caller hears "rejected"). */
  rejectCall(callId: string): void {
    this.hangupCall(callId, CAUSE_CALL_REJECTED);
  }

  /* ─── Hold / Unhold ────────────────────────────────────── */

  holdCall(callId: string): void {
    const session = this.sessions.get(callId);
    if (!session) return;
    void this.sendRpc('verto.modify', {
      dialogParams: { callID: callId, login: this.config.login } satisfies VertoDialogParams,
      action: 'hold',
    }).catch(() => undefined);
    session.call.held = true;
    this.updateCallState(callId, 'held');
  }

  unholdCall(callId: string): void {
    const session = this.sessions.get(callId);
    if (!session) return;
    void this.sendRpc('verto.modify', {
      dialogParams: { callID: callId, login: this.config.login } satisfies VertoDialogParams,
      action: 'unhold',
    }).catch(() => undefined);
    session.call.held = false;
    this.updateCallState(callId, 'active');
  }

  /* ─── Mute / Unmute ────────────────────────────────────── */

  muteCall(callId: string): void {
    const session = this.sessions.get(callId);
    if (!session?.localStream) return;
    session.localStream.getAudioTracks().forEach((t) => { t.enabled = false; });
    session.call.muted = true;
  }

  unmuteCall(callId: string): void {
    const session = this.sessions.get(callId);
    if (!session?.localStream) return;
    session.localStream.getAudioTracks().forEach((t) => { t.enabled = true; });
    session.call.muted = false;
  }

  /**
   * Whether the call is sending a screen instead of its camera right now.
   * The share can end without any call from the UI (the browser's own "Stop
   * sharing" bar); `onStreamChange('local')` fires then, and this is how the
   * UI reads the new state.
   */
  isScreenSharing(callId: string): boolean {
    return this.sessions.get(callId)?.call.isScreenSharing === true;
  }

  /* ─── Camera on / off ──────────────────────────────────── */

  setCameraEnabled(callId: string, enabled: boolean): void {
    const session = this.sessions.get(callId);
    if (!session?.localStream) return;
    session.localStream.getVideoTracks().forEach((t) => { t.enabled = enabled; });
  }

  /* ─── Screen sharing ───────────────────────────────────── */

  /**
   * Replace the video sender's track with a screen capture track.
   * When the user stops sharing via the browser's native stop button,
   * we automatically revert to the camera via the track's `onended` handler.
   */
  async startScreenShare(callId: string): Promise<void> {
    const session = this.sessions.get(callId);
    if (!session) throw new Error(`No session for call ${callId}`);

    // `selfBrowserSurface: 'exclude'` keeps THIS tab out of the browser's
    // picker: sharing the tab that shows the meeting would feed the meeting
    // picture back into itself (a picture inside a picture, without end).
    // Browsers that do not know the option ignore it.
    const displayStream = await navigator.mediaDevices.getDisplayMedia(SCREEN_SHARE_OPTIONS);
    const screenTrack = displayStream.getVideoTracks()[0];
    if (!screenTrack) throw new Error('No video track in display media stream');
    // A shared screen is text and fine lines: ask the encoder to keep the
    // resolution and give up frame rate first (the default favours motion).
    screenTrack.contentHint = 'detail';

    const pc = session.peerConnection;
    const sender = pc.getSenders().find((s) => s.track?.kind === 'video');

    if (sender) {
      await sender.replaceTrack(screenTrack);
    } else {
      // No video sender yet (audio-only call upgraded to screen share)
      pc.addTrack(screenTrack, displayStream);
    }

    // When the user clicks "Stop sharing" in the browser UI, revert to camera
    screenTrack.onended = () => {
      void this.stopScreenShare(callId);
    };

    session.call.isScreenSharing = true;
    // Notify UI with the display stream so it can show a preview
    this.onStreamChange(callId, 'local', displayStream);
  }

  /**
   * Revert the video sender's track back to the original camera track.
   */
  async stopScreenShare(callId: string): Promise<void> {
    const session = this.sessions.get(callId);
    if (!session) return;

    const cameraStream = session.cameraStream;
    const cameraTrack = cameraStream?.getVideoTracks()[0] ?? null;

    const pc = session.peerConnection;
    const sender = pc.getSenders().find((s) => s.track?.kind === 'video');

    if (sender) {
      if (cameraTrack) {
        await sender.replaceTrack(cameraTrack);
      } else {
        // No camera to revert to — acquire a fresh one
        try {
          const freshCamera = await this.acquireMedia(true, session.meeting === true);
          session.cameraStream = freshCamera;
          const freshTrack = freshCamera.getVideoTracks()[0];
          if (freshTrack) await sender.replaceTrack(freshTrack);
        } catch {
          // Camera unavailable — leave video sender with null track
          await sender.replaceTrack(null);
        }
      }
    }

    session.call.isScreenSharing = false;
    // Notify UI to revert to the camera stream preview
    this.onStreamChange(callId, 'local', session.cameraStream ?? session.localStream);
  }

  /* ─── DTMF ─────────────────────────────────────────────── */

  sendDTMF(callId: string, digit: string): void {
    // Try in-band DTMF first via RTCDTMFSender
    const session = this.sessions.get(callId);
    if (session) {
      const sender = session.peerConnection.getSenders().find((s) => s.track?.kind === 'audio');
      if (sender?.dtmf) {
        try {
          sender.dtmf.insertDTMF(digit, 100, 50);
          return;
        } catch {
          // Fall through to out-of-band INFO
        }
      }
    }

    // Out-of-band DTMF via verto.info
    void this.sendRpc('verto.info', {
      dialogParams: { callID: callId, login: this.config.login } satisfies VertoDialogParams,
      dtmf: digit,
    }).catch(() => undefined);
  }

  /* ─── Stream accessors ─────────────────────────────────── */

  getLocalStream(callId: string): MediaStream | null {
    return this.sessions.get(callId)?.localStream ?? null;
  }

  getRemoteStream(callId: string): MediaStream | null {
    return this.sessions.get(callId)?.remoteStream ?? null;
  }

  /* ─── Active call accessor ─────────────────────────────── */

  getActiveCalls(): ActiveCall[] {
    return Array.from(this.sessions.values()).map((s) => s.call);
  }

  /* ─── Private: WebSocket message handling ──────────────── */

  private handleMessage = (ev: MessageEvent): void => {
    let msg: JsonRpcResponse | JsonRpcRequest;
    try {
      msg = JSON.parse(ev.data as string) as JsonRpcResponse | JsonRpcRequest;
    } catch {
      return;
    }

    // Incoming server notifications (method present, no id or id may be present)
    if ('method' in msg) {
      this.handleServerEvent(msg as JsonRpcRequest);
      return;
    }

    // Response to one of our outbound RPC calls
    if ('id' in msg && msg.id !== undefined) {
      const pending = this.pendingRpcs.get(msg.id as number);
      if (!pending) return;
      clearTimeout(pending.timeoutHandle);
      this.pendingRpcs.delete(msg.id as number);

      if (msg.error) {
        pending.reject(new VertoRpcError(msg.error.code, msg.error.message));
      } else {
        pending.resolve(msg.result);
      }
    }
  };

  private handleServerEvent(msg: JsonRpcRequest): void {
    const params = msg.params ?? {};

    switch (msg.method) {
      case 'verto.invite': {
        // Incoming call from FreeSWITCH. Never let a failure in here become
        // an unhandled rejection (and leave a half-built peer behind).
        this.handleIncomingInvite(params).catch(() => {
          log('incoming invite could not be processed');
        });
        break;
      }
      case 'verto.answer': {
        // Remote party answered our outbound call
        this.handleRemoteAnswer(params, 'verto.answer').catch(() => {
          this.onCallError(new Error('The call could not be connected'));
        });
        break;
      }
      case 'verto.bye': {
        const dp = params['dialogParams'] as VertoDialogParams | undefined;

        // Apply the same three-step callID resolution used in handleRemoteAnswer —
        // mod_verto conferences may omit dialogParams.callID here too.
        let byeCallId: string | undefined;

        if (dp?.callID) {
          byeCallId = dp.callID;
        } else if (typeof params['callID'] === 'string' && params['callID']) {
          byeCallId = params['callID'];
        } else {
          const pendingEntries = Array.from(this.sessions.entries()).filter(
            ([, s]) => s.call.direction === 'outbound' && (s.call.state === 'dialing' || s.call.state === 'ringing' || s.call.state === 'active'),
          );
          if (pendingEntries.length === 1) {
            byeCallId = pendingEntries[0][0];
          }
        }

        if (byeCallId) {
          this.endSession(byeCallId);
        } else {
          log('bye without a resolvable call id');
        }
        break;
      }
      case 'verto.attach': {
        // After a reconnect the media server offers back every call this
        // browser session still has there ("re-attach"). This client ends its
        // calls when the socket drops and never resumes one, so such a call
        // is an orphan: left alone it stays in its meeting (a frozen tile and
        // a second entry for the same person once they rejoin) until the
        // server's detach timeout. Hang it up now.
        const dp = params['dialogParams'] as VertoDialogParams | undefined;
        const attachId = dp?.callID
          ?? (typeof params['callID'] === 'string' ? params['callID'] : undefined);
        if (attachId && !this.sessions.has(attachId)) {
          this.sendBye(attachId, CAUSE_NORMAL_CLEARING);
        }
        break;
      }
      case 'verto.media': {
        // Early media from FS — carries an SDP answer so we can set up the media path
        // before the far end formally answers. For conferences, this is the primary
        // path: FS sends verto.media with the SDP answer, then verto.answer to confirm.
        this.handleRemoteAnswer(params, 'verto.media').catch(() => {
          this.onCallError(new Error('The call could not be connected'));
        });
        break;
      }
      case 'verto.event': {
        // The only event handled here is mod_conference's private notice
        // that one of OUR calls joined / left a conference room. It arrives
        // on this socket's own channel (eventChannel = our session id).
        if (params['eventType'] === 'channelPvtData') {
          const pvt = params['pvtData'] as Record<string, unknown> | undefined;
          const callId = typeof pvt?.['callID'] === 'string' ? pvt['callID'] : '';
          const room = typeof pvt?.['laName'] === 'string' ? pvt['laName'] : '';
          const action = pvt?.['action'];
          if (callId && this.sessions.has(callId)) {
            if (action === 'conference-liveArray-join') this.onCallConference(callId, 'join', room);
            else if (action === 'conference-liveArray-part') this.onCallConference(callId, 'part', room);
          }
        }
        break;
      }
      default:
        break;
    }
  }

  private async handleIncomingInvite(params: Record<string, unknown>): Promise<void> {
    const dp = params['dialogParams'] as VertoDialogParams | undefined;
    const remoteSdp = params['sdp'] as string | undefined;

    // Resolve callID — same multi-step approach as verto.bye/verto.answer.
    // For inbound calls via verto.rtc, FS may place the callID at different
    // locations in the params depending on the origination path.
    let callId: string | undefined;
    if (dp?.callID) {
      callId = dp.callID;
    } else if (typeof params['callID'] === 'string' && params['callID']) {
      callId = params['callID'];
    }

    if (!callId || !remoteSdp) {
      log('dropping inbound invite (no call id or no media description)');
      return;
    }
    const inviteId = callId;

    // ONE call at a time. While any call exists that has not ended — ringing,
    // dialing, active or held — a second caller gets "busy" and nothing
    // changes on screen: the call in progress is never replaced.
    if (this.hasLiveCall()) {
      this.sendBye(inviteId, CAUSE_USER_BUSY);
      return;
    }

    const pc = this.createPeerConnection(inviteId);
    const remoteStream = new MediaStream();
    pc.ontrack = (ev) => this.handleRemoteTrack(inviteId, remoteStream, ev);

    // Detect whether the remote party offered video
    const offersVideo = remoteSdp.includes('m=video');

    const call: ActiveCall = {
      id: inviteId,
      direction: 'inbound',
      state: 'ringing',
      remoteNumber: dp?.remote_caller_id_number ?? dp?.caller_id_number ?? (params['caller_id_number'] as string | undefined) ?? 'Unknown',
      remoteName: dp?.remote_caller_id_name ?? dp?.caller_id_name ?? (params['caller_id_name'] as string | undefined) ?? 'Unknown',
      startTime: null,
      duration: 0,
      muted: false,
      held: false,
      isVideo: offersVideo,
      isScreenSharing: false,
    };

    // Register the session BEFORE the first await so a second invite racing
    // in during setRemoteDescription sees this call and is answered busy.
    this.sessions.set(inviteId, {
      call,
      peerConnection: pc,
      localStream: null,
      remoteStream,
      cameraStream: null,
    });

    try {
      await pc.setRemoteDescription(new RTCSessionDescription({ type: 'offer', sdp: remoteSdp }));
    } catch (err) {
      // Unusable offer: close the peer, drop the session, decline the call.
      this.sessions.delete(inviteId);
      pc.close();
      this.sendBye(inviteId, CAUSE_CALL_REJECTED);
      throw err;
    }

    // The caller gave up while the offer was being applied.
    if (this.sessions.get(inviteId)?.call !== call || call.state === 'ended') return;

    this.onIncomingCall(call);
  }

  private async handleRemoteAnswer(params: Record<string, unknown>, eventName: string): Promise<void> {
    const dp = params['dialogParams'] as VertoDialogParams | undefined;
    const remoteSdp = params['sdp'] as string | undefined;

    // Resolve the callID using a three-step fallback. mod_verto's conference
    // application sometimes sends verto.media / verto.answer without populating
    // dialogParams.callID, so we need alternative ways to identify the session.
    let callId: string | undefined;

    if (dp?.callID) {
      // Step 1 (normal path): callID is in dialogParams
      callId = dp.callID;
    } else if (typeof params['callID'] === 'string' && params['callID']) {
      // Step 2: FreeSWITCH placed it at the top level of params
      callId = params['callID'];
    } else {
      // Step 3: No callID anywhere in the message. If there is exactly one
      // outbound session that is still pending (dialing or ringing), this
      // event must belong to it — a Verto client has at most one active call.
      const pendingEntries = Array.from(this.sessions.entries()).filter(
        ([, s]) => s.call.direction === 'outbound' && (s.call.state === 'dialing' || s.call.state === 'ringing'),
      );
      if (pendingEntries.length === 1) {
        callId = pendingEntries[0][0];
      }
    }

    if (!callId) {
      log(`${eventName} without a resolvable call id`);
      return;
    }

    const session = this.sessions.get(callId);
    if (!session) {
      log(`${eventName} for an unknown call (callId=${callId})`);
      return;
    }

    const { peerConnection: pc } = session;

    if (!remoteSdp) {
      // Some early-media notifications carry no SDP (just a state change signal).
      // Treat this as a ringing confirmation — the actual SDP answer comes later.
      return;
    }

    if (pc.signalingState === 'have-local-offer') {
      // Normal path: we have our offer pending, apply the answer
      try {
        const answerSdp = session.meeting ? separateVideoSync(remoteSdp) : remoteSdp;
        await pc.setRemoteDescription(new RTCSessionDescription({ type: 'answer', sdp: answerSdp }));
        this.updateCallState(callId, 'active');
        session.call.startTime = new Date();
      } catch (err) {
        log(`applying the answer failed (callId=${callId})`);
        // SDP negotiation failed — tear down the call so the UI doesn't hang
        this.hangupCall(callId);
        throw err;
      }
    } else if (pc.signalingState === 'stable') {
      // verto.answer sometimes arrives after verto.media already moved us to 'stable'.
      // The SDP is already applied — just ensure the call is marked active.
      if (session.call.state !== 'active') {
        this.updateCallState(callId, 'active');
        session.call.startTime = new Date();
      }
    } else {
      log(`${eventName} in signaling state ${pc.signalingState} — ignored (callId=${callId})`);
    }
  }

  /* ─── Private: connection loss + the ONE reconnect path ─── */

  /**
   * The socket closed after it had opened — whatever the code. A clean 1000
   * from the server (media server restart, idle timeout at a proxy) is as
   * much a lost registration as an abnormal close, so it reconnects too; the
   * only thing that does not is `stop()` (sign-out), which detaches this
   * handler before closing.
   */
  private handleClose = (ev: CloseEvent): void => {
    if (ev.target !== this.ws) return; // a superseded socket closing late
    this.ws = null;
    const wasRegistered = this.isLoggedIn;
    this.isLoggedIn = false;
    this.rejectAllPending(new Error('The softphone connection was lost'));

    // Calls ride on this socket's session: without it FreeSWITCH hangs them
    // up, so end them here rather than leave a dead call on screen.
    this.endAllSessions();

    if (wasRegistered) this.onUnregistered();
    if (!this.running) return;

    this.onConnectionState('disconnected');
    // While an attempt is in flight it owns the outcome (and the reconnect).
    if (!this.attemptInFlight) this.scheduleReconnect();
  };

  /** THE reconnect path: every loss of connection ends up here. */
  private scheduleReconnect(): void {
    if (!this.running || this.reconnectTimer !== null) return;

    const delay = RECONNECT_DELAYS_MS[Math.min(this.reconnectAttempt, RECONNECT_DELAYS_MS.length - 1)];
    this.reconnectAttempt++;

    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      void this.attemptConnection();
    }, delay);
  }

  private cancelReconnect(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  /**
   * The network came back, or the tab became visible again (timers are
   * throttled in background tabs and stop during sleep): if we are waiting
   * out a backoff, try now instead.
   */
  private handleWake = (): void => {
    if (!this.running || this.isLoggedIn || this.attemptInFlight) return;
    if (document.visibilityState === 'hidden') return;
    if (!navigator.onLine) return;
    this.reconnectAttempt = 0;
    void this.attemptConnection();
  };

  /* ─── Private: RPC helpers ─────────────────────────────── */

  private sendRpc(method: string, params: Record<string, unknown>): Promise<unknown> {
    return new Promise((resolve, reject) => {
      if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
        reject(new Error('WebSocket is not open'));
        return;
      }

      const id = ++this.rpcIdCounter;
      const timeoutHandle = setTimeout(() => {
        this.pendingRpcs.delete(id);
        reject(new Error(`RPC timeout: ${method}`));
      }, RPC_TIMEOUT_MS);

      this.pendingRpcs.set(id, { resolve, reject, timeoutHandle });

      // mod_verto requires sessid at the top-level params for all verto.* methods
      const enrichedParams = method.startsWith('verto.')
        ? { sessid: this.sessId, ...params }
        : params;

      const message: JsonRpcRequest = { jsonrpc: '2.0', method, params: enrichedParams, id };
      this.ws.send(JSON.stringify(message));
    });
  }

  private rejectAllPending(error: Error): void {
    for (const [id, pending] of this.pendingRpcs) {
      clearTimeout(pending.timeoutHandle);
      pending.reject(error);
      this.pendingRpcs.delete(id);
    }
  }

  /* ─── Private: WebRTC helpers ──────────────────────────── */

  private createPeerConnection(callId: string): RTCPeerConnection {
    const pc = new RTCPeerConnection({
      iceServers: this.config.iceServers.length > 0
        ? this.config.iceServers
        : [{ urls: 'stun:stun.l.google.com:19302' }],
    });

    pc.oniceconnectionstatechange = () => {
      const session = this.sessions.get(callId);
      if (!session) return;

      switch (pc.iceConnectionState) {
        case 'connected':
        case 'completed':
          // ICE succeeded — if signaling already completed (stable) but the call
          // state wasn't flipped to active yet (e.g. setRemoteDescription raced
          // ahead of the state update), flip it now as a safety net. Never
          // promote a call that is still ringing inbound (not answered yet).
          if (session.call.state !== 'active' && session.call.state !== 'held' && session.localStream) {
            this.updateCallState(callId, 'active');
            if (!session.call.startTime) session.call.startTime = new Date();
          }
          break;
        case 'failed':
          log(`ICE failed (callId=${callId})`);
          this.onCallError(new Error('The call lost its media connection'));
          this.hangupCall(callId);
          break;
        default:
          // 'disconnected' may recover — wait for 'failed' before tearing down
          break;
      }
    };

    return pc;
  }

  /**
   * Wait for ICE gathering to complete, then return the full SDP.
   * Uses an event listener (not the property assignment) so it does not
   * overwrite the diagnostic handler set in createPeerConnection.
   * Falls back after 5 s so we never hang indefinitely.
   */
  private gatherIceCandidates(pc: RTCPeerConnection): Promise<string> {
    return new Promise((resolve) => {
      if (pc.iceGatheringState === 'complete') {
        resolve(pc.localDescription!.sdp);
        return;
      }

      // Resolve as soon as we have at least one candidate (host candidate
      // is typically available within ~100ms). STUN candidates may take 2-5s
      // to arrive from Google, but they aren't needed — FS is on a public IP
      // and can reach the browser's host candidate directly.
      let hasCandidate = false;
      let candidateTimer: ReturnType<typeof setTimeout> | null = null;

      const finish = () => {
        if (candidateTimer) clearTimeout(candidateTimer);
        clearTimeout(timeout);
        pc.removeEventListener('icegatheringstatechange', onStateChange);
        pc.removeEventListener('icecandidate', onCandidate);
        resolve(pc.localDescription?.sdp ?? '');
      };

      // Hard timeout — safety net if no candidates arrive at all
      const timeout = setTimeout(finish, 3_000);

      const onCandidate = (ev: RTCPeerConnectionIceEvent) => {
        if (ev.candidate && !hasCandidate) {
          hasCandidate = true;
          // Got first candidate — wait a short window for more host candidates
          // then resolve immediately without waiting for STUN/TURN
          candidateTimer = setTimeout(finish, 200);
        }
      };

      const onStateChange = () => {
        if (pc.iceGatheringState === 'complete') {
          finish();
        }
      };

      pc.addEventListener('icecandidate', onCandidate);
      pc.addEventListener('icegatheringstatechange', onStateChange);
    });
  }

  /**
   * Acquire local media. When video is true, requests camera + mic with
   * HD constraints suitable for video calls.
   *
   * The SELECTED microphone is requested with `deviceId: { exact }` — a bare
   * or `ideal` id lets the browser silently fall back to another device. If
   * that exact device is gone (unplugged headset), the request is retried
   * once with the system default so the call can still be made.
   */
  private async acquireMedia(video: boolean, meeting = false): Promise<MediaStream> {
    // getUserMedia requires a secure context (HTTPS or localhost).
    // On plain HTTP, navigator.mediaDevices is undefined.
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error(
        'Microphone/camera access requires HTTPS. ' +
        'Please access this site using https:// instead of http://'
      );
    }

    // A meeting's camera is drawn in a tile of one shared 1280x720, 15 fps
    // picture: with two people a tile is 640x360, and it only gets smaller.
    // Sending HD at 30 fps would cost every participant upload, and the media
    // server one HD decode per camera, for pixels nobody is shown. A one-to-one
    // video call is forwarded as it is, so it keeps HD.
    const videoConstraints: MediaTrackConstraints | false = !video
      ? false
      : meeting
        ? MEETING_CAMERA
        : { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 } };

    try {
      return await navigator.mediaDevices.getUserMedia({
        audio: this.audioConstraints(this.audioInputId),
        video: videoConstraints,
      });
    } catch (err) {
      const name = err instanceof DOMException ? err.name : '';
      const deviceGone = name === 'OverconstrainedError' || name === 'NotFoundError';
      if (this.audioInputId === null || !deviceGone) throw err;
      // The selected microphone no longer exists: use the default one.
      this.audioInputId = null;
      return navigator.mediaDevices.getUserMedia({
        audio: this.audioConstraints(null),
        video: videoConstraints,
      });
    }
  }

  private audioConstraints(deviceId: string | null): MediaTrackConstraints {
    return {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
      ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
    };
  }

  /** Replace a live call's microphone track with the newly selected device. */
  private async swapMicrophone(callId: string): Promise<void> {
    const session = this.sessions.get(callId);
    if (!session?.localStream) return;

    const fresh = await navigator.mediaDevices.getUserMedia({
      audio: this.audioConstraints(this.audioInputId),
      video: false,
    });
    const next = fresh.getAudioTracks()[0];
    // The call may have ended while the device was opening.
    if (!next || this.sessions.get(callId) !== session || session.call.state === 'ended') {
      fresh.getTracks().forEach((t) => t.stop());
      return;
    }

    const sender = session.peerConnection.getSenders().find((s) => s.track?.kind === 'audio');
    if (!sender) {
      fresh.getTracks().forEach((t) => t.stop());
      return;
    }
    await sender.replaceTrack(next);

    // Keep mute state, then retire the old track.
    next.enabled = !session.call.muted;
    for (const old of session.localStream.getAudioTracks()) {
      session.localStream.removeTrack(old);
      old.stop();
    }
    session.localStream.addTrack(next);
  }

  /* ─── Private: remote media ────────────────────────────── */

  private handleRemoteTrack(callId: string, remoteStream: MediaStream, ev: RTCTrackEvent): void {
    const stream = ev.streams[0];
    if (stream) {
      stream.getTracks().forEach((track) => remoteStream.addTrack(track));
    } else {
      // Some browsers don't include streams; add the track directly
      remoteStream.addTrack(ev.track);
    }
    this.playRemoteAudio(callId, remoteStream);
    // Create a new MediaStream instance so React's referential equality check
    // in useState detects a change when subsequent tracks (e.g. audio after
    // video) are added to the same underlying stream object. The UI uses it
    // for (muted) <video> only — audio comes from the sink below.
    this.onStreamChange(callId, 'remote', new MediaStream(remoteStream.getTracks()));
  }

  /**
   * THE remote-audio sink: one detached <audio>, owned here, reused for every
   * call. Components never render their own element for call audio — two
   * sinks on one stream play it twice, and only one of them would follow the
   * speaker selection.
   *
   * Detached (not in the React tree) on purpose: it exists the moment the
   * first track arrives, independent of what is mounted, and it can be
   * (re)started from a user gesture via resumeRemoteAudio().
   */
  private playRemoteAudio(callId: string, stream: MediaStream): void {
    if (!this.sessions.has(callId)) return;

    if (!this.remoteAudio) {
      this.remoteAudio = new Audio();
      this.remoteAudio.autoplay = true;
      void this.applySink(this.remoteAudio);
    }
    const sink = this.remoteAudio;

    // Set srcObject to the latest stream (accumulates tracks as ontrack fires)
    this.remoteAudioCallId = callId;
    sink.srcObject = stream;

    // Debounce .play() — ontrack fires once per track (audio then video).
    // If we call .play() on the first ontrack and srcObject changes on the
    // second ontrack before the first .play() resolves, the browser aborts it
    // with "AbortError: The play() request was interrupted by a new load request".
    // Waiting 150ms lets both tracks arrive before we call .play() once.
    if (this.remoteAudioPlayTimer) clearTimeout(this.remoteAudioPlayTimer);
    this.remoteAudioPlayTimer = setTimeout(() => {
      this.remoteAudioPlayTimer = null;
      // Blocked by autoplay policy until a gesture: resumeRemoteAudio()
      // (Answer / Join) starts it.
      sink.play().catch(() => undefined);
    }, 150);
  }

  /** Route the sink to the selected speaker (where the browser supports it). */
  private async applySink(sink: HTMLAudioElement): Promise<void> {
    if (typeof sink.setSinkId !== 'function') return; // e.g. Firefox without the pref, Safari
    try {
      // '' = the system default output.
      await sink.setSinkId(this.audioOutputId ?? '');
    } catch {
      // The device is gone or not permitted: fall back to the default output.
      if (this.audioOutputId !== null) {
        this.audioOutputId = null;
        await sink.setSinkId('').catch(() => undefined);
      }
      this.onCallError(new Error('Could not use the selected speaker; using the default one'));
    }
  }

  /** Stop the sink playing a call's audio (the element itself is kept). */
  private silenceRemoteAudio(callId: string): void {
    if (this.remoteAudioCallId !== callId || !this.remoteAudio) return;
    if (this.remoteAudioPlayTimer) {
      clearTimeout(this.remoteAudioPlayTimer);
      this.remoteAudioPlayTimer = null;
    }
    this.remoteAudio.pause();
    this.remoteAudio.srcObject = null;
    this.remoteAudioCallId = null;
  }

  private releaseRemoteAudio(): void {
    if (this.remoteAudioPlayTimer) {
      clearTimeout(this.remoteAudioPlayTimer);
      this.remoteAudioPlayTimer = null;
    }
    if (this.remoteAudio) {
      this.remoteAudio.pause();
      this.remoteAudio.srcObject = null;
      this.remoteAudio = null;
    }
    this.remoteAudioCallId = null;
  }

  /* ─── Private: session teardown ────────────────────────── */

  /** Any call that has not ended (ringing, dialing, active, held)? */
  private hasLiveCall(): boolean {
    for (const session of this.sessions.values()) {
      if (session.call.state !== 'ended') return true;
    }
    return false;
  }

  /** verto.bye for a call id, with or without a local session. */
  private sendBye(callId: string, cause: { cause: string; causeCode: number }): void {
    void this.sendRpc('verto.bye', {
      dialogParams: { callID: callId, login: this.config.login } satisfies VertoDialogParams,
      ...cause,
    }).catch(() => undefined);
  }

  /**
   * End one call locally: stop every local track, close the peer, silence
   * the sink, report `ended`, forget the session. Idempotent — every way a
   * call can finish (hangup, remote bye, failure, lost socket) goes through
   * here, so nothing can be left holding the microphone.
   */
  private endSession(callId: string): void {
    const session = this.sessions.get(callId);
    if (!session) return;

    session.localStream?.getTracks().forEach((t) => t.stop());
    // Also stop any separately held camera stream (e.g. during screen share)
    if (session.cameraStream && session.cameraStream !== session.localStream) {
      session.cameraStream.getTracks().forEach((t) => t.stop());
    }
    // Screen-share tracks live on the sender, not in localStream.
    session.peerConnection.getSenders().forEach((sender) => sender.track?.stop());
    session.peerConnection.ontrack = null;
    session.peerConnection.oniceconnectionstatechange = null;
    session.peerConnection.close();
    this.silenceRemoteAudio(callId);

    session.call.state = 'ended';
    this.sessions.delete(callId);
    this.onStreamChange(callId, 'local', null);
    this.onStreamChange(callId, 'remote', null);
    this.onCallStateChange(callId, 'ended');
  }

  private endAllSessions(): void {
    for (const callId of Array.from(this.sessions.keys())) {
      this.endSession(callId);
    }
  }

  private updateCallState(callId: string, state: CallState): void {
    const session = this.sessions.get(callId);
    if (session) {
      session.call.state = state;
    }
    this.onCallStateChange(callId, state);
  }

  private parseLogin(): [string, string] {
    // login format: "1001@domain" or just "1001"
    const parts = this.config.login.split('@');
    const number = parts[0] ?? this.config.login;
    const name = this.config.displayName || number;
    return [number, name];
  }
}
