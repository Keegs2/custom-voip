/**
 * Payphone — one plain sentence for any failed request, for the person
 * watching. The status codes and error codes are the contract's (P2).
 */
import { ApiError } from '../../api/client';
import { payphoneErrorCode, payphoneErrorMessage } from '../../api/payphone';

/** What the failed request was for; an unreachable agent answers 502 like an unreachable service. */
export type ErrorSubject = 'service' | 'agent';

export function describeError(error: unknown, subject: ErrorSubject = 'service'): string {
  if (!(error instanceof ApiError)) {
    return 'The portal could not be reached. Check your connection, then try again.';
  }
  const code = payphoneErrorCode(error);
  if (error.status === 409 && code === 'busy') {
    return 'The agent is still busy with its previous run. Wait for it to finish, then try again.';
  }
  if (code === 'payphone_not_configured') {
    return 'Payphone is not set up on this platform yet.';
  }
  if (code === 'payphone_misconfigured') {
    return 'Payphone is set up with a token its service does not accept. A platform administrator needs to correct the Payphone settings.';
  }
  if (code === 'agent_unreachable' || (error.status === 502 && subject === 'agent')) {
    return 'The paying agent is not answering right now.';
  }
  if (error.status === 502) {
    return 'The Payphone service is not answering right now.';
  }
  if (error.status === 403) {
    return 'Your sign-in is not allowed to do this in Payphone.';
  }
  if (error.status === 401) {
    return 'Your session has ended. Sign in again.';
  }
  return payphoneErrorMessage(error) ?? error.message;
}

/** True when the agent no longer knows a run (it restarted since the run began). */
export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404;
}
