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

export interface ConferenceLiveStatus {
  is_active: boolean;
  members: LiveMember[];
  recording: boolean;
}

export interface LiveMember {
  id: number;
  name: string;
  /** The raw caller-ID number from FreeSWITCH (e.g. "100"). Use this field
   *  to identify the local user's tile — `name` is a display name that will
   *  NOT match `credentials.extension`. */
  caller_id_number: string;
  talking: boolean;
  muted: boolean;
  video: boolean;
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
