export type CallDirection = 'inbound' | 'outbound';

export type CallState =
  | 'idle'
  | 'dialing'
  | 'ringing'
  | 'early'
  | 'active'
  | 'held'
  | 'ended';

export type PresenceStatus = 'available' | 'busy' | 'away' | 'dnd' | 'offline';

export type SoftphoneConnectionState =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'registered'
  | 'error';

/**
 * Whether the signed-in user has a phone line (an extension):
 *   - `pending`      not known yet (or the softphone is inert)
 *   - `ready`        an extension with credentials
 *   - `none`         unified communications without an extension: a chat-only
 *                    user (the API's 404)
 *   - `unavailable`  the credentials request was refused or failed
 */
export type PhoneLineState = 'pending' | 'ready' | 'none' | 'unavailable';

export interface ActiveCall {
  id: string;
  direction: CallDirection;
  state: CallState;
  remoteNumber: string;
  remoteName: string;
  startTime: Date | null;
  duration: number;
  muted: boolean;
  held: boolean;
  /** True when this call was initiated with video enabled */
  isVideo: boolean;
  /** True when the local video track is a screen capture (not camera) */
  isScreenSharing: boolean;
}

export interface Extension {
  id: number;
  extension: string;
  user_id: number | null;
  customer_id: number;
  display_name: string;
  voicemail_enabled: boolean;
  dnd: boolean;
  status: string;
  presence_status?: PresenceStatus;
  user_name?: string;
  customer_name?: string;
  assigned_did?: string;  // E.164 format, e.g. "+17743260301"
}

export interface WebRTCCredentials {
  ws_url: string;
  login: string;
  password: string;
  display_name: string;
  extension: string;
  extension_id: number;
  ice_servers: RTCIceServer[];
}

/**
 * `VoicemailMessage` now lives in `types/voicemail.ts` (promoted out of here for
 * the standalone Visual Voicemail product). Re-exported for back-compat so
 * existing imports (`SoftphoneContext`, the sidebar unread badge, etc.) keep
 * working unchanged.
 */
export type { VoicemailMessage } from './voicemail';

/**
 * One row of the softphone's call history (`GET /cdrs/my-history`).
 *
 * `direction` is from the SIGNED-IN USER's side — `outbound` = a call I
 * placed, `inbound` = a call I received — derived by the API from which party
 * my extension is. It is NOT `Cdr.direction` (the platform's direction, which
 * is `inbound` for both parties of an extension-to-extension call).
 */
export interface CallHistoryEntry {
  uuid: string;
  direction: CallDirection;
  /** An inbound call my phone did not answer (it rang out or went to voicemail). */
  missed: boolean;
  answered: boolean;
  /** The OTHER party: an extension or a phone number, as dialled/received. */
  remote_number: string;
  /** The other party's directory name, when it is one of my customer's extensions. */
  remote_name: string | null;
  /** Talk time in whole seconds; 0 when the call was not answered. */
  duration_seconds: number;
  hangup_cause: string | null;
  start_time: string;
}

export interface CallHistoryResult {
  items: CallHistoryEntry[];
  count: number;
  /** My softphone extension, or null when I have none (then `items` is empty). */
  extension: string | null;
  days: number;
}
