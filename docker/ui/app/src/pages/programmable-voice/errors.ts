/**
 * Programmable Voice — one plain sentence for any failed request. The codes
 * are the `/v2` error catalogue named in the contract (K6); any other error
 * shows the API's own sentence.
 */
import { ApiError } from '../../api/client';
import { pvErrorCode, pvRequestId } from '../../api/pv';

const BY_CODE: Record<string, string> = {
  rate_limited: 'Too many requests in a short time. Wait a moment, then try again.',
  limits_unavailable:
    'The platform cannot check its safety limits right now, so it is refusing calls rather than guessing. Try again shortly.',
  idempotency_key_reused: 'This request was already sent with different details. Try again.',
  insufficient_balance: 'The account balance is too low to place this call. Add funds, then try again.',
  emergency_not_supported: 'Emergency numbers cannot be called with Programmable Voice.',
  call_not_active: 'This call has already ended.',
  call_not_in_progress: 'The call has not been answered yet. This works once it is answered.',
  too_many_keys: 'The account already has the most API keys it can hold. Revoke one you no longer use, then create another.',
  response_not_stored: 'This request already went through, and its answer held a secret that is not kept. Check the list; if the secret was lost, create a new one.',
  too_many_secrets: 'There are already two signing secrets. Retire the older one before adding another.',
  last_secret: 'This is the only signing secret. Add a new one before retiring it.',
  flow_in_use: 'This flow answers one or more of your numbers. Choose something else for those numbers first.',
  flow_not_published: 'This flow has not been published yet. Open it and publish it, then try again.',
  flow_not_found: 'This flow no longer exists.',
  flow_invalid: 'The flow has problems that must be fixed before it can be published.',
};

export interface PvProblem {
  message: string;
  /** The API's request id, to quote to support; null when there is none. */
  requestId: string | null;
}

export function describePvError(error: unknown): PvProblem {
  if (!(error instanceof ApiError)) {
    if (error instanceof TypeError) {
      return { message: 'The portal could not be reached. Check your connection, then try again.', requestId: null };
    }
    return { message: error instanceof Error ? error.message : 'Something went wrong.', requestId: null };
  }
  const code = pvErrorCode(error);
  const requestId = pvRequestId(error);
  if (code !== null && BY_CODE[code] !== undefined) return { message: BY_CODE[code], requestId };
  if (error.status === 403 && code === null) {
    return { message: 'Your sign-in is not allowed to do this.', requestId };
  }
  return { message: error.message, requestId };
}

export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}

/** True when the request never got an answer, so the same request may be sent again as it was. */
export function isNetworkFailure(error: unknown): boolean {
  return !(error instanceof ApiError);
}
