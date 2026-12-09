import { apiRequest } from './client';
import type {
  Conference,
  ConferenceLiveStatus,
  ConferenceSchedule,
  ConferenceJoinInfo,
  CreateConferencePayload,
  UpdateConferencePayload,
  CreateSchedulePayload,
  SelfControlPayload,
  SelfControlResult,
} from '../types/conference';

/** List all conference rooms for the current customer */
export function listConferences(): Promise<Conference[]> {
  return apiRequest<Conference[]>('GET', '/conferences');
}

/** Create a new conference room */
export function createConference(payload: CreateConferencePayload): Promise<Conference> {
  return apiRequest<Conference>('POST', '/conferences', payload);
}

/** Get a single conference by ID, including participants */
export function getConference(id: number): Promise<Conference> {
  return apiRequest<Conference>('GET', `/conferences/${id}`);
}

/** Update conference settings */
export function updateConference(id: number, payload: UpdateConferencePayload): Promise<Conference> {
  return apiRequest<Conference>('PUT', `/conferences/${id}`, payload);
}

/** Delete a conference room */
export function deleteConference(id: number): Promise<void> {
  return apiRequest<void>('DELETE', `/conferences/${id}`);
}

/** `?call_id=` for the routes that want to know which member the viewer is. */
function callQuery(callId?: string | null): string {
  return callId ? `?call_id=${encodeURIComponent(callId)}` : '';
}

/**
 * Get real-time live status: who is currently in the room. With `callId` (the
 * viewer's own call into the room) the viewer's member is marked `is_self`.
 */
export function getConferenceLiveStatus(id: number, callId?: string | null): Promise<ConferenceLiveStatus> {
  return apiRequest<ConferenceLiveStatus>('GET', `/conferences/${id}/live${callQuery(callId)}`);
}

/** The viewer's own microphone / camera / screen share in a live meeting. */
export function controlSelf(conferenceId: number, payload: SelfControlPayload): Promise<SelfControlResult> {
  return apiRequest<SelfControlResult>('POST', `/conferences/${conferenceId}/me`, payload);
}

/** Get dial-in info (dial code, PIN) for external participants */
export function getConferenceJoinInfo(id: number): Promise<ConferenceJoinInfo> {
  return apiRequest<ConferenceJoinInfo>('GET', `/conferences/${id}/join`);
}

/** Remove a member from a live meeting (moderators only; 403 otherwise). */
export function kickMember(conferenceId: number, memberId: number, callId?: string | null): Promise<void> {
  return apiRequest<void>('POST', `/conferences/${conferenceId}/kick/${memberId}${callQuery(callId)}`);
}

/**
 * Mute (`mute` true) or unmute (false) ANOTHER member of a live meeting
 * (moderators only; 403 otherwise). The viewer's own microphone goes through
 * `controlSelf`.
 */
export function muteMember(
  conferenceId: number,
  memberId: number,
  mute: boolean,
  callId?: string | null,
): Promise<void> {
  return apiRequest<void>(
    'POST',
    `/conferences/${conferenceId}/mute/${memberId}${callQuery(callId)}`,
    { mute },
  );
}

/** List scheduled sessions for a conference */
export function listSchedules(conferenceId: number): Promise<ConferenceSchedule[]> {
  return apiRequest<ConferenceSchedule[]>('GET', `/conferences/${conferenceId}/schedule`);
}

/** Schedule a new session for a conference */
export function createSchedule(
  conferenceId: number,
  payload: CreateSchedulePayload,
): Promise<ConferenceSchedule> {
  return apiRequest<ConferenceSchedule>('POST', `/conferences/${conferenceId}/schedule`, payload);
}

/** Delete a scheduled session */
export function deleteSchedule(conferenceId: number, scheduleId: number): Promise<void> {
  return apiRequest<void>('DELETE', `/conferences/${conferenceId}/schedule/${scheduleId}`);
}

/** Start recording a live conference */
export function startRecording(conferenceId: number): Promise<void> {
  return apiRequest<void>('POST', `/conferences/${conferenceId}/record/start`);
}

/** Stop recording a live conference */
export function stopRecording(conferenceId: number): Promise<void> {
  return apiRequest<void>('POST', `/conferences/${conferenceId}/record/stop`);
}

/** Invite one or more users to a conference as participants or moderators */
export function inviteParticipants(
  conferenceId: number,
  userIds: number[],
  role: 'participant' | 'moderator' = 'participant',
): Promise<void> {
  return apiRequest<void>('POST', `/conferences/${conferenceId}/participants`, {
    user_ids: userIds,
    role,
  });
}

/** Remove a participant from a conference room */
export function removeParticipant(conferenceId: number, userId: number): Promise<void> {
  return apiRequest<void>('DELETE', `/conferences/${conferenceId}/participants/${userId}`);
}

/** Fetch the current participant list for a conference */
export function listParticipants(conferenceId: number): Promise<import('../types/conference').ConferenceParticipant[]> {
  return apiRequest<import('../types/conference').ConferenceParticipant[]>(
    'GET',
    `/conferences/${conferenceId}/participants`,
  );
}
