/**
 * "Add a person to this call": the softphone's view of whether its call is a
 * conference, who is on it, and the invitation in progress.
 *
 * How the softphone learns its call became a conference (it may be the OTHER
 * party who added somebody):
 *   1. push — FreeSWITCH tells this client when one of its calls joins a
 *      room (`VertoClient.onCallConference`); the provider re-broadcasts it as
 *      the window event below and the query refetches at once;
 *   2. poll — while a call is up the API is asked every few seconds anyway, so
 *      a missed push only delays the change.
 * The member list always comes from the API (which checks the call is ours).
 */
import { useEffect } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { create } from 'zustand';
import {
  addPersonToCall,
  getCallConference,
  softphoneCallError,
  type AddPersonOutcome,
  type CallConference,
} from '../../api/softphoneCalls';
import type { ActiveCall } from '../../types/softphone';

/** Window event: one of this softphone's calls joined / left a conference. */
export const CALL_CONFERENCE_EVENT = 'softphone:call-conference';

export interface CallConferenceEventDetail {
  callId: string;
  action: 'join' | 'part';
  room: string;
}

/** Rooms made by "add a person" (a meeting room is `room_…`, not ours). */
export function isAddPersonRoom(room: string): boolean {
  return room.startsWith('call_');
}

export const callConferenceKey = (callId: string | null) =>
  ['softphone', 'call-conference', callId] as const;

const POLL_IN_CONFERENCE_MS = 2_500;
const POLL_TWO_PARTY_MS = 8_000;

/**
 * Calls that can never become an add-a-person conference: feature codes
 * (`*88…` meeting rooms, `*97` voicemail, …) and video calls. Nothing is
 * asked of the API for them.
 */
function eligible(call: ActiveCall | null): call is ActiveCall {
  return (
    call !== null &&
    (call.state === 'active' || call.state === 'held') &&
    !call.isVideo &&
    !call.remoteNumber.startsWith('*')
  );
}

/**
 * The conference state of the softphone's current call, or null while it is
 * not known / not applicable. Safe to call from several components: they
 * share one query.
 */
export function useCallConference(call: ActiveCall | null): CallConference | null {
  const queryClient = useQueryClient();
  const live = eligible(call);
  const callId = live ? call.id : null;

  const { data } = useQuery({
    queryKey: callConferenceKey(callId),
    queryFn: () => getCallConference(callId as string),
    enabled: callId !== null,
    refetchInterval: (query) =>
      query.state.data?.in_conference ? POLL_IN_CONFERENCE_MS : POLL_TWO_PARTY_MS,
    // A 404 means the call is over; the softphone's own state says so too.
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });

  useEffect(() => {
    if (callId === null) return;
    const onPush = (ev: Event) => {
      const detail = (ev as CustomEvent<CallConferenceEventDetail>).detail;
      if (detail?.callId === callId) {
        void queryClient.invalidateQueries({ queryKey: callConferenceKey(callId) });
      }
    };
    window.addEventListener(CALL_CONFERENCE_EVENT, onPush);
    return () => window.removeEventListener(CALL_CONFERENCE_EVENT, onPush);
  }, [callId, queryClient]);

  return callId !== null ? data ?? null : null;
}

/* ─── The invitation in progress ─────────────────────────── */

export interface PendingInvite {
  callId: string;
  extension: string;
  /** Who is being called, for display. */
  label: string;
}

interface AddPersonStore {
  /** Set while somebody's phone is ringing for this softphone's call. */
  pending: PendingInvite | null;
  setPending: (pending: PendingInvite | null) => void;
}

/**
 * Lives outside the component tree on purpose: the softphone panel can be
 * collapsed or switched to another tab while the phone rings, and must show
 * "Calling …" again when it comes back.
 */
export const useAddPersonStore = create<AddPersonStore>((set) => ({
  pending: null,
  setPending: (pending) => set({ pending }),
}));

export type InviteResult = AddPersonOutcome | { status: 'error'; message: string };

/**
 * Ring `extension` for `callId` and wait for the outcome. Never rejects.
 * Only one invitation runs at a time.
 */
export async function inviteToCall(invite: PendingInvite): Promise<InviteResult> {
  const store = useAddPersonStore.getState();
  if (store.pending) {
    return { status: 'error', message: `Still calling ${store.pending.label}.` };
  }
  store.setPending(invite);
  try {
    return await addPersonToCall(invite.callId, invite.extension);
  } catch (err) {
    return {
      status: 'error',
      message: softphoneCallError(err, 'That person could not be added. You are still connected.'),
    };
  } finally {
    useAddPersonStore.getState().setPending(null);
  }
}
