/**
 * The errors catalogue of the `/v2` API, one entry per code.
 *
 * The codes and statuses are those of `CATALOGUE` in
 * `docker/api/src/pv/errors.py`, plus the codes `routes_b.py` adds with
 * `declare()`. Each entry is an anchor: the API's `doc_url` is
 * `/docs/programmable-voice/errors#<code>`. A code added to the API needs an
 * entry here.
 */

export interface ErrorEntry {
  code: string;
  status: number;
  meaning: string;
  /** What the developer should do about it. */
  action: string;
}

export interface ErrorGroup {
  id: string;
  title: string;
  entries: ErrorEntry[];
}

export const ERROR_GROUPS: ErrorGroup[] = [
  {
    id: 'authentication',
    title: 'Authentication and permission',
    entries: [
      {
        code: 'unauthorized',
        status: 401,
        meaning:
          'No credential, or one that is not valid: a malformed or unknown key, a revoked or expired key, an expired portal session, or (HTTP Basic) an account SID that is not the key’s account. The answer never says which.',
        action: 'Check the Authorization header and that the key is still active. Do not retry unchanged.',
      },
      {
        code: 'forbidden',
        status: 403,
        meaning: 'The credential is valid but may not do this.',
        action: 'Read the message; it says what is not allowed.',
      },
      {
        code: 'insufficient_scope',
        status: 403,
        meaning: 'The API key was created without the scope this route needs. The message names the scope.',
        action: 'Use a key that has the scope, or create one.',
      },
      {
        code: 'session_required',
        status: 403,
        meaning:
          'The route can only be called by a signed-in portal user: managing API keys and signing secrets, and deleting a recording. An API key cannot call it.',
        action: 'Do it in the portal (Programmable Voice, Developers).',
      },
      {
        code: 'read_only',
        status: 403,
        meaning: 'The signed-in portal user is read-only and tried to change something.',
        action: 'Sign in as a user who may make changes.',
      },
      {
        code: 'product_not_enabled',
        status: 403,
        meaning: 'The account does not have Programmable Voice.',
        action: 'Ask your account team to enable it.',
      },
      {
        code: 'account_not_active',
        status: 403,
        meaning: 'The account is not active, so it cannot place calls or attach numbers.',
        action: 'Contact your account team.',
      },
      {
        code: 'customer_required',
        status: 400,
        meaning:
          'A platform administrator made the request without saying which account it is for. Customers and API keys never get this.',
        action: 'Add ?customer_id= to the request.',
      },
      {
        code: 'customer_not_found',
        status: 404,
        meaning: 'The account named with ?customer_id= does not exist.',
        action: 'Check the id.',
      },
    ],
  },
  {
    id: 'request',
    title: 'The request',
    entries: [
      {
        code: 'invalid_request',
        status: 422,
        meaning:
          'The body, a query parameter or a path parameter is not valid: a missing or unknown field, a wrong type, a value out of range. The message names the field. Also used with status 400 when the request cannot be read at all.',
        action: 'Fix the field named in the message. Unknown fields are refused, not ignored.',
      },
      {
        code: 'invalid_cursor',
        status: 400,
        meaning: 'The cursor was not issued by this API, or belongs to another list.',
        action: 'Pass next_cursor exactly as it was returned, to the same route.',
      },
      {
        code: 'invalid_url',
        status: 422,
        meaning:
          'A URL you supplied is not allowed: not http or https, it has spaces, control characters or one of , { } \' " ` | $ [ ] \\ < >, it carries a user name or password, or its host is private, loopback or link-local. The message names the field.',
        action: 'Use a plain https URL on a public host.',
      },
      {
        code: 'invalid_from_number',
        status: 422,
        meaning: '"from" is not an enabled Programmable Voice number of this account.',
        action: 'Use a number listed by GET /v2/numbers with enabled true.',
      },
      {
        code: 'invalid_range',
        status: 422,
        meaning: 'The usage period is not valid: "from" is after "to", or it covers more than 366 days.',
        action: 'Ask for a shorter or corrected period.',
      },
      {
        code: 'body_too_large',
        status: 413,
        meaning: 'The request body is larger than 256 KiB.',
        action: 'Send a smaller body.',
      },
      {
        code: 'not_found',
        status: 404,
        meaning: 'There is no such route.',
        action: 'Check the path against the route list.',
      },
      {
        code: 'method_not_allowed',
        status: 405,
        meaning: 'The route exists but not with this HTTP method.',
        action: 'Check the method against the route list.',
      },
      {
        code: 'conflict',
        status: 409,
        meaning: 'The request conflicts with the current state of the resource.',
        action: 'Read the message, read the resource again, and decide whether the request still applies.',
      },
    ],
  },
  {
    id: 'idempotency',
    title: 'Idempotency',
    entries: [
      {
        code: 'idempotency_key_invalid',
        status: 400,
        meaning: 'Idempotency-Key is not 1 to 255 printable ASCII characters without spaces.',
        action: 'Send a UUID.',
      },
      {
        code: 'idempotency_key_reused',
        status: 409,
        meaning: 'The key was already used, within 24 hours, for a different request (method, path, query or body).',
        action: 'Use a new key for a new request. Reuse a key only to repeat the identical request.',
      },
      {
        code: 'request_in_progress',
        status: 409,
        meaning:
          'A request with this key is still running, or it ended with a server error and may have had an effect, so it will not be run again.',
        action:
          'Wait a second and retry once. If it persists, read the resource to see whether the first request took effect, then use a new key.',
      },
      {
        code: 'response_not_stored',
        status: 409,
        meaning:
          'The first request with this key succeeded, but its answer held a secret (a new API key or signing secret) that is shown once and never stored, so it cannot be replayed.',
        action: 'If you lost the first answer, revoke or retire what was created and create another with a new key.',
      },
    ],
  },
  {
    id: 'limits',
    title: 'Limits',
    entries: [
      {
        code: 'rate_limited',
        status: 429,
        meaning: 'The key or session made more requests this minute than its limit (600 by default).',
        action: 'Wait the number of seconds in Retry-After, then retry.',
      },
      {
        code: 'call_rate_limited',
        status: 429,
        meaning: 'The account placed more calls this second or this minute than it may. The message says which.',
        action: 'Wait the number of seconds in Retry-After, then retry. Spread large batches out.',
      },
      {
        code: 'concurrency_limit_reached',
        status: 429,
        meaning:
          'The account already has as many live calls (queued, initiated, ringing or in progress, in every direction) as it may have at once.',
        action: 'Retry when a call has ended. GET /v2/account shows the limit.',
      },
      {
        code: 'limits_unavailable',
        status: 503,
        meaning:
          'The limit counters could not be read, so the request was refused without being run. Limits fail closed: a limit that cannot be checked is treated as reached. Nothing was done.',
        action: 'Retry with backoff. It is safe to retry with the same Idempotency-Key.',
      },
      {
        code: 'insufficient_balance',
        status: 402,
        meaning:
          'The available balance does not cover the per-call fee plus the shortest billable call to this destination. Also returned when the destination has no rate on your account, because the call could not be priced.',
        action: 'Add funds. If the balance is healthy, ask your account team whether the destination is rated.',
      },
    ],
  },
  {
    id: 'calls',
    title: 'Calls',
    entries: [
      {
        code: 'emergency_not_supported',
        status: 422,
        meaning:
          'The destination is an emergency or service number: 911, 933, 988 or any N11 number. Programmable Voice never places these calls.',
        action: 'Do not use this product to reach emergency services. There is no setting that allows it.',
      },
      {
        code: 'destination_not_allowed',
        status: 422,
        meaning:
          'The destination may not be called: not a valid phone number, a premium-rate number (area code 900, exchange 976), or a number outside the United States and Canada while international calling is off for the account. The message says which.',
        action: 'Correct the number, or ask your account team about international calling.',
      },
      {
        code: 'call_not_found',
        status: 404,
        meaning: 'There is no call with this SID in this account.',
        action: 'Check the SID. A call of another account is reported the same way.',
      },
      {
        code: 'call_not_active',
        status: 409,
        meaning: 'The call has already ended, so it cannot be changed.',
        action: 'Nothing to do. Read the call for its final status.',
      },
      {
        code: 'call_not_in_progress',
        status: 409,
        meaning:
          'redirect and send_digits need a call that has been answered. This call is still queued, initiated or ringing.',
        action: 'Wait for the status in-progress, then send the action. hangup works at any time before the call ends.',
      },
      {
        code: 'switch_unavailable',
        status: 503,
        meaning: 'The command could not be delivered to the call right now. The call was not changed.',
        action: 'Retry shortly.',
      },
    ],
  },
  {
    id: 'numbers',
    title: 'Numbers',
    entries: [
      {
        code: 'number_not_found',
        status: 404,
        meaning: 'The account has no Programmable Voice number like this.',
        action: 'List GET /v2/numbers. In a path, write + as %2B.',
      },
      {
        code: 'number_not_assigned',
        status: 403,
        meaning: 'The number is not assigned to this account, so it cannot be attached.',
        action: 'Request the number in the portal first. GET /v2/numbers/attachable lists what can be attached.',
      },
      {
        code: 'number_pending',
        status: 409,
        meaning: 'The number was requested but is not approved yet.',
        action: 'Wait for the approval, then attach it.',
      },
      {
        code: 'number_in_use',
        status: 409,
        meaning: 'Another product, or Programmable Voice itself, already uses the number.',
        action: 'Use another number, or release this one from the other product first.',
      },
    ],
  },
  {
    id: 'keys-and-secrets',
    title: 'API keys and signing secrets',
    entries: [
      {
        code: 'key_not_found',
        status: 404,
        meaning: 'The account has no API key with this id.',
        action: 'List GET /v2/keys.',
      },
      {
        code: 'too_many_keys',
        status: 409,
        meaning: 'The account already holds 50 API keys that are not revoked.',
        action: 'Revoke keys you no longer use.',
      },
      {
        code: 'secret_not_found',
        status: 404,
        meaning: 'The account has no signing secret with this id.',
        action: 'List GET /v2/signing-secrets.',
      },
      {
        code: 'too_many_secrets',
        status: 409,
        meaning: 'Two signing secrets are already active: the most there can be.',
        action: 'Retire one before adding another.',
      },
      {
        code: 'last_secret',
        status: 409,
        meaning: 'This is the only active signing secret. Retiring it would leave your requests unsigned.',
        action: 'Add a new secret first, switch your server to it, then retire this one.',
      },
    ],
  },
  {
    id: 'deliveries-and-recordings',
    title: 'Webhook deliveries and recordings',
    entries: [
      {
        code: 'delivery_not_found',
        status: 404,
        meaning: 'The account has no webhook delivery with this id.',
        action: 'List GET /v2/webhooks/deliveries.',
      },
      {
        code: 'recording_not_found',
        status: 404,
        meaning: 'The account has no recording with this id.',
        action: 'Use the id from GET /v2/recordings: RE followed by 32 hex characters.',
      },
      {
        code: 'recording_unavailable',
        status: 409,
        meaning: 'The recording has no audio: it was deleted, or nothing was stored.',
        action: 'Nothing to download.',
      },
    ],
  },
  {
    id: 'platform',
    title: 'The platform',
    entries: [
      {
        code: 'internal_error',
        status: 500,
        meaning: 'Something went wrong on our side.',
        action:
          'Send the request_id to support. A POST that carried an Idempotency-Key is not run again with that key: read the resource to see whether it took effect.',
      },
    ],
  },
];

/** `failure_reason` of a call that ended `failed`, set by the API. */
export const FAILURE_REASONS: [string, string][] = [
  ['switch_unavailable', 'The call could not be handed to the call engine. It never rang.'],
  ['originate_rejected', 'The call engine did not accept the request to place the call. It never rang.'],
  ['originate_failed', 'The call was placed but did not connect. hangup_cause and sip_code say why.'],
  ['invalid_call', 'The stored call could not be placed as it was. It never rang.'],
  ['dispatch_lost', 'The call was sent to the call engine and nothing was ever heard of it.'],
  ['unknown', 'The call was still not finished long after its longest possible duration, and was closed.'],
  ['call_failed', 'The call ended without being answered and with no more specific reason.'],
];

/** `code` of a `refused` timeline event; also a call's `failure_reason` when the refusal ended it. */
export const ENGINE_REFUSALS: [string, string][] = [
  ['number_disabled', 'An inbound call reached a number that is disabled. The caller is declined (603).'],
  ['account_not_active', 'The account is not active. The call is declined (603).'],
  ['insufficient_balance', 'The balance does not cover the call or the dialled destination. An inbound call is declined (603).'],
  ['concurrency_limit', 'The account is at its concurrent-call limit. An inbound caller hears busy (486); a <Dial> target is not rung.'],
  ['limits_unavailable', 'A limit could not be checked, so the call or the <Dial> target was refused (503 for an inbound call).'],
  ['no_voice_url', 'The number or the call has no voice URL.'],
  ['call_mismatch', 'A placed call did not match what the API recorded for it, and was ended.'],
  ['emergency_not_supported', 'A <Dial> target, or the destination of a placed call, is an emergency or service number.'],
  ['destination_not_allowed', 'A <Dial> target may not be called (premium, international without the setting, not a number).'],
  ['caller_id_not_allowed', 'A <Dial> had no number of the account to present as caller ID.'],
  ['sip_dial_disabled', '<Dial><Sip> is switched off.'],
  ['sip_credentials_not_supported', '<Sip> carried a username or password.'],
  ['url_not_allowed', 'A URL in a document broke the URL rule (not https, private host, not resolvable to a URL).'],
  ['recording_unavailable', 'A recording could not be started; the document went on without it.'],
  ['too_many_redirects', 'The call ran more than 10 follow-on documents and was ended.'],
  ['too_many_instructions', 'The call ran more than 1000 instructions and was ended.'],
];
