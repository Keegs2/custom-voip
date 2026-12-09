export interface Conference {
  id: number;
  customer_id: number;
  name: string;
  room_number: string;
  /**
   * The PIN VALUES are only sent by `GET /conferences/{id}`, and only to the
   * room's creator, its moderator participants and admins. Every other
   * response (the list, and the detail for everyone else) carries the
   * `has_pin` / `has_moderator_pin` booleans instead. Read them through
   * `conferenceHasPin()` / `conferenceHasModeratorPin()`
   * (pages/conference/helpers.ts), never by testing `pin` alone.
   */
  pin?: string | null;
  moderator_pin?: string | null;
  has_pin?: boolean;
  has_moderator_pin?: boolean;
  max_members: number;
  recording_enabled: boolean;
  video_enabled: boolean;
  status: string;
  created_at: string;
  // Only present when fetched via GET /conferences/{id} (detail endpoint).
  // The list endpoint (GET /conferences) does not include this field.
  participants?: ConferenceParticipant[];
}

export interface ConferenceParticipant {
  user_id: number;
  // API returns this as user_name (joined from the users table)
  user_name: string | null;
  user_email: string | null;
  extension: string | null;
  role: 'moderator' | 'participant';
}

/**
 * The most people a meeting room can hold. The same number as the API's
 * `MEETING_MAX_MEMBERS` and the media server's room limit; the composited
 * picture has a tile for every one of them.
 */
export const MEETING_MAX_MEMBERS = 50;

export interface ConferenceLiveStatus {
  is_active: boolean;
  members: LiveMember[];
  /** The most people the room holds (its own setting, capped by the platform). */
  max_members?: number;
  /** The room holds `max_members` people: nobody new can join until one leaves. */
  is_full?: boolean;
  recording: boolean;
  /** The room mixes video into ONE composited picture that every participant
   *  receives (there is no stream per participant). False for audio rooms. */
  has_canvas?: boolean;
  /** Member whose screen fills the picture right now, or null. */
  screen_share_member_id?: number | null;
  /** The viewer may mute or remove OTHER participants (the server refuses
   *  everyone else). */
  viewer_is_moderator?: boolean;
}

export interface LiveMember {
  id: number;
  name: string;
  /** The raw caller-ID number from FreeSWITCH (e.g. "100"). */
  caller_id_number: string;
  talking: boolean;
  /** Muted in the meeting's mix (by themselves or by a moderator). */
  muted: boolean;
  /** Joined with video (says nothing about the camera being on). */
  video: boolean;
  /** Switched their camera off. */
  camera_off?: boolean;
  /** Drawn in the composited picture right now. */
  on_canvas?: boolean;
  /** Their screen is what the picture shows. */
  screen_sharing?: boolean;
  /** Joined with the moderator PIN. */
  moderator?: boolean;
  /** This member is the viewer's own call (when the request named it). */
  is_self?: boolean;
}

/** `POST /conferences/{id}/me`: a participant's own controls. */
export interface SelfControlPayload {
  /** Id of the viewer's own call into the room. */
  call_id: string;
  audio_muted?: boolean;
  camera_off?: boolean;
  screen_share?: boolean;
}

export interface SelfControlResult {
  member_id: number;
  audio_muted: boolean;
  camera_off: boolean;
  screen_sharing: boolean;
}

export interface ConferenceSchedule {
  id: number;
  title: string;
  description: string | null;
  start_time: string;
  end_time: string;
}

export interface CreateConferencePayload {
  name: string;
  customer_id?: number;
  max_members?: number;
  recording_enabled?: boolean;
  video_enabled?: boolean;
  pin?: string | null;
  moderator_pin?: string | null;
}

export interface UpdateConferencePayload {
  name?: string;
  max_members?: number;
  recording_enabled?: boolean;
  video_enabled?: boolean;
  pin?: string | null;
  moderator_pin?: string | null;
}

export interface CreateSchedulePayload {
  title: string;
  description?: string | null;
  start_time: string;
  end_time: string;
}

export interface ConferenceJoinInfo {
  dial_code: string;
  pin: string | null;
  room_number: string;
}
