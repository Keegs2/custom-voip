/**
 * The signed-in user's own softphone call: add a person (three-way calling),
 * who is on the call, and own mute / hold inside a conference.
 *
 * `callId` is the softphone's Verto call id. The server never trusts it on its
 * own: every route checks the call belongs to the caller's own softphone.
 */
import { ApiError, apiRequest } from './client';

export interface CallConferenceMember {
  /** The member's id inside the conference (stable while they are on it). */
  id: number;
  is_me: boolean;
  /** `extension` = a colleague's softphone; `external` = a phone number. */
  kind: 'extension' | 'external' | 'unknown';
  /** Extension or phone number; '' when not known. */
  number: string;
  /** Directory name of an extension; null otherwise. */
  name: string | null;
  muted: boolean;
  /** They put the call on hold: they cannot hear the others or be heard. */
  on_hold: boolean;
  talking: boolean;
}

export interface CallConference {
  /** False for an ordinary two-party call. */
  in_conference: boolean;
  /** Whether a person can be added to this call right now. */
  can_add: boolean;
  max_members: number;
  members: CallConferenceMember[];
}

export type AddPersonOutcome =
  | { status: 'joined'; conference: CallConference | null }
  | {
      status: 'failed';
      /** busy | no_answer | declined | offline | cancelled | call_ended | failed */
      reason: string;
      /** A sentence to show as it is. */
      message: string;
    };

const path = (callId: string) => `/softphone/calls/${encodeURIComponent(callId)}`;

export function getCallConference(callId: string): Promise<CallConference> {
  return apiRequest<CallConference>('GET', `${path(callId)}/conference`);
}

/**
 * Ring `extension` and, when they answer, make the call a conference. Resolves
 * when the outcome is known (it waits while their phone rings, up to about
 * 25 s). A `failed` outcome leaves the call exactly as it was.
 */
export function addPersonToCall(callId: string, extension: string): Promise<AddPersonOutcome> {
  return apiRequest<AddPersonOutcome>('POST', `${path(callId)}/participants`, { target: extension });
}

/** Stop ringing the person being added. */
export function cancelAddPerson(callId: string): Promise<{ cancelled: boolean }> {
  return apiRequest<{ cancelled: boolean }>('DELETE', `${path(callId)}/participants/pending`);
}

/** Own microphone and hold inside a conference (what the others see and hear). */
export function setOwnConferenceState(
  callId: string,
  state: { muted: boolean; held: boolean },
): Promise<{ muted: boolean; held: boolean }> {
  return apiRequest('PUT', `${path(callId)}/conference/me`, state);
}

/** The sentence of a refusal from these routes (`{detail: {code, message}}`). */
export function softphoneCallError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const raw = err.raw;
    if (typeof raw === 'object' && raw !== null) {
      const detail = (raw as Record<string, unknown>)['detail'];
      if (typeof detail === 'object' && detail !== null) {
        const message = (detail as Record<string, unknown>)['message'];
        if (typeof message === 'string' && message) return message;
      }
      if (detail === 'product_not_enabled') return 'Your account does not include the softphone.';
    }
    if (err.status === 401) return err.message;
  }
  return fallback;
}
