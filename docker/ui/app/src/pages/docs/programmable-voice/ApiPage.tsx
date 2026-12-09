/**
 * The `/v2` API: conventions and every route with its request and response
 * fields. Written against `docker/api/src/pv/` (`routes_a.py`, `routes_b.py`,
 * `schemas.py`, `gateway.py`, `idempotency.py`, `pagination.py`, `calls.py`,
 * `numbers.py`, `keys.py`); the Reference page renders the same routes from
 * the API's own OpenAPI document.
 */

import { P, IC, B } from '../components/text';
import { CodeBlock } from '../components/code';
import { Section, Sub, List, DataTable, DocLink, Edge } from './blocks';
import { ACTION_CURL, ERROR_BODY, LIST_BODY } from './samples';

const ROUTES: [string, string, string, string][] = [
  ['GET', '/v2/account', 'any key', 'The account: SID, limits, per-call fee, available balance, hello_url.'],
  ['POST', '/v2/calls', 'calls:write', 'Place a call. 201 at once with the call in queued.'],
  ['GET', '/v2/calls', 'calls:read', 'List calls, newest first.'],
  ['GET', '/v2/calls/{call_sid}', 'calls:read', 'One call, with its price, audio quality and child legs.'],
  ['GET', '/v2/calls/{call_sid}/events', 'calls:read', 'The call’s timeline, oldest first.'],
  ['POST', '/v2/calls/{call_sid}/actions', 'calls:write', 'Hang up, redirect or send digits to a live call.'],
  ['GET', '/v2/numbers', 'numbers:read', 'The account’s Programmable Voice numbers.'],
  ['POST', '/v2/numbers', 'numbers:write', 'Attach a number that is assigned to the account. 201.'],
  ['GET', '/v2/numbers/attachable', 'numbers:read', 'Assigned numbers no product uses yet.'],
  ['GET', '/v2/numbers/{did}', 'numbers:read', 'One number.'],
  ['PATCH', '/v2/numbers/{did}', 'numbers:write', 'Change a number’s settings.'],
  ['DELETE', '/v2/numbers/{did}', 'numbers:write', 'Detach a number. It stays assigned to the account.'],
  ['GET', '/v2/keys', 'portal session', 'List API keys.'],
  ['POST', '/v2/keys', 'portal session', 'Create an API key. 201; the key is in the answer once.'],
  ['DELETE', '/v2/keys/{key_id}', 'portal session', 'Revoke a key.'],
  ['GET', '/v2/signing-secrets', 'portal session', 'List signing secrets (never the secret itself).'],
  ['POST', '/v2/signing-secrets', 'portal session', 'Add a signing secret. 201; the secret is in the answer once.'],
  ['DELETE', '/v2/signing-secrets/{secret_id}', 'portal session', 'Retire a signing secret.'],
  ['GET', '/v2/webhooks/deliveries', 'webhooks:read', 'List callback deliveries, newest first.'],
  ['GET', '/v2/webhooks/deliveries/{delivery_id}', 'webhooks:read', 'One delivery with the request sent and every attempt.'],
  ['POST', '/v2/webhooks/deliveries/{delivery_id}/replay', 'webhooks:write', 'Queue the same callback again. 201.'],
  ['GET', '/v2/recordings', 'recordings:read', 'List recordings, newest first.'],
  ['GET', '/v2/recordings/{recording_id}', 'recordings:read', 'One recording.'],
  ['POST', '/v2/recordings/{recording_id}/media-link', 'recordings:read', 'A short-lived link to the audio.'],
  ['DELETE', '/v2/recordings/{recording_id}', 'portal session', 'Erase a recording’s audio for good.'],
  ['GET', '/v2/usage', 'usage:read', 'Calls, billed seconds and amount per day.'],
  ['GET', '/v2/openapi.json', 'none', 'The OpenAPI document of these routes. Public.'],
];

export function ApiPage() {
  return (
    <>
      <Section id="base" title="Base URL and format">
        <P>
          The API is served at <IC>https://YOUR-PORTAL-HOST/api/v2</IC>; the paths below are written from{' '}
          <IC>/v2</IC>. Requests and responses are JSON (<IC>Content-Type: application/json</IC>). Authentication
          is described in the <DocLink to="guide" anchor="authentication">guide</DocLink>.
        </P>
        <List
          items={[
            <>
              <B>Times</B> are ISO 8601 in UTC with milliseconds and a <IC>Z</IC>:{' '}
              <IC>2026-12-09T15:04:05.000Z</IC>.
            </>,
            <>
              <B>Money</B> is a decimal string in US dollars (<IC>&quot;0.012500&quot;</IC>), never a float.
            </>,
            <>
              <B>Phone numbers</B> are E.164 (<IC>+16175550100</IC>). In a path, write <IC>+</IC> as{' '}
              <IC>%2B</IC>.
            </>,
            <>
              <B>Identifiers:</B> account SID <IC>AC</IC> + 32 hex; call SID <IC>CA</IC> + 32 hex; recording id{' '}
              <IC>RE</IC> + 32 hex; delivery id a UUID; request id <IC>req_</IC> + 32 hex.
            </>,
            <>
              <B>Request bodies are strict.</B> An unknown field, a wrong type or a value out of range answers{' '}
              <IC>422 invalid_request</IC>; the message names the field. A body larger than 256 KiB answers{' '}
              <IC>413 body_too_large</IC>.
            </>,
          ]}
        />
      </Section>

      <Section id="conventions" title="Conventions">
        <Sub id="request-id">Request id</Sub>
        <P>
          Every response, success or error, carries <IC>X-Request-Id</IC>. The same id is in the body of an error.
          Quote it when you ask for help.
        </P>

        <Sub id="errors">Errors</Sub>
        <P>
          Every error has the same body. <IC>code</IC> is stable: branch on it, not on the message.{' '}
          <IC>doc_url</IC> is a path on the portal host that opens the code in the{' '}
          <DocLink to="errors">errors catalogue</DocLink>.
        </P>
        <CodeBlock label="error" code={ERROR_BODY} />

        <Sub id="pagination">Pagination</Sub>
        <P>
          A list answers <IC>data</IC> and <IC>next_cursor</IC>. Pass <IC>?limit=</IC> (1 to 200, default 50) and,
          for the next page, <IC>?cursor=</IC> with the <IC>next_cursor</IC> you were given. <IC>next_cursor</IC>{' '}
          is <IC>null</IC> on the last page. A cursor is opaque; one the API did not issue answers{' '}
          <IC>400 invalid_cursor</IC>. <IC>GET /v2/numbers/attachable</IC> and <IC>GET /v2/signing-secrets</IC>{' '}
          return everything in one page.
        </P>
        <CodeBlock label="list" code={LIST_BODY} />

        <Sub id="idempotency">Idempotency</Sub>
        <P>
          Send <IC>Idempotency-Key</IC> (1 to 255 printable ASCII characters, no spaces) on any POST to make a
          retry safe. Keys are kept for 24 hours and belong to your account.
        </P>
        <DataTable
          caption="Idempotency outcomes"
          columns={['You send', 'You get']}
          codeFirst={false}
          rows={[
            [
              'The same key with the same request (method, path, query string and body)',
              <>
                The stored response again, with the header <IC>Idempotent-Replayed: true</IC>. Nothing is done
                twice.
              </>,
            ],
            [
              'The same key with a different request',
              <>
                <IC>409 idempotency_key_reused</IC>
              </>,
            ],
            [
              'The same key while the first request is still running',
              <>
                <IC>409 request_in_progress</IC> with <IC>Retry-After: 1</IC>
              </>,
            ],
            [
              'A key whose first request was refused (any 4xx, 429 or 503)',
              'The request runs again: a refused request did nothing, so its key is released.',
            ],
            [
              'A key whose first request failed with a 500',
              <>
                <IC>409 request_in_progress</IC>. The first request may have had an effect, so the key stays
                claimed and is never run twice. Read the resource to see what happened, then use a new key.
              </>,
            ],
          ]}
        />
        <Edge>
          Two routes do not store their response, because it holds a secret that is shown once:{' '}
          <IC>POST /v2/keys</IC> and <IC>POST /v2/signing-secrets</IC>. The key still stops the request from
          running twice, but a repeat answers <IC>409 response_not_stored</IC> instead of the secret. If you lost
          the first answer, revoke or retire what was created and create another with a new key.
        </Edge>

        <Sub id="rate-limit-headers">Rate limit headers</Sub>
        <P>
          Every authenticated response carries <IC>X-RateLimit-Limit</IC> and <IC>X-RateLimit-Remaining</IC> for
          the current minute. A <IC>429</IC> carries <IC>Retry-After</IC> in seconds. See{' '}
          <DocLink to="limits">Limits and pricing</DocLink>.
        </P>
      </Section>

      <Section id="routes" title="Routes">
        <P>
          &ldquo;Portal session&rdquo; routes can only be called by a signed-in portal user; an API key gets{' '}
          <IC>403 session_required</IC>.
        </P>
        <DataTable
          caption="Every /v2 route"
          columns={['Method', 'Path', 'Scope', 'Does']}
          codeFirst={false}
          rows={ROUTES.map(([method, path, scope, does]) => [
            <IC key="m">{method}</IC>,
            <IC key="p">{path}</IC>,
            scope,
            does,
          ])}
        />
      </Section>

      <Section id="account" title="Account">
        <P>
          <IC>GET /v2/account</IC>
        </P>
        <DataTable
          caption="Account fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['account_sid', 'string', 'The account identifier.'],
            ['name', 'string', 'The account name.'],
            ['status', 'string', <>The account status. Calls need <IC>active</IC>.</>],
            ['limits.calls_per_second', 'integer', 'Calls you may place per second.'],
            ['limits.calls_per_minute', 'integer', 'Calls you may place per minute.'],
            ['limits.concurrent_calls', 'integer', 'Calls that may be live at once, in every direction.'],
            ['limits.max_call_seconds', 'integer', 'The longest any call may last (14400).'],
            ['pricing.per_call_fee', 'string', 'Charged for each call placed with POST /v2/calls.'],
            ['pricing.currency', 'string', <><IC>USD</IC></>],
            ['balance.available', 'string', 'Balance plus credit limit.'],
            ['balance.currency', 'string', <><IC>USD</IC></>],
            ['features.international_calling', 'boolean', 'Whether calls outside the United States and Canada are allowed.'],
            ['features.emergency_calling', 'boolean', <>Always <IC>false</IC>.</>],
            ['hello_url', 'string', <>A hosted document usable as <IC>url</IC> of <IC>POST /v2/calls</IC>, for this account only.</>],
          ]}
        />
      </Section>

      <Section id="calls" title="Calls">
        <Sub id="place-a-call">Place a call: POST /v2/calls</Sub>
        <DataTable
          caption="POST /v2/calls body"
          columns={['Field', 'Type', 'Required', 'Meaning']}
          rows={[
            ['from', 'string', 'yes', 'One of the account’s enabled Programmable Voice numbers. It is the caller ID.'],
            ['to', 'string', 'yes', 'The number to call, E.164.'],
            ['url', 'string', 'yes', 'Where the instructions are fetched when the call is answered. Up to 2048 characters.'],
            ['method', 'string', 'no', <><IC>POST</IC> (default) or <IC>GET</IC>: how <IC>url</IC> is requested.</>],
            ['fallback_url', 'string', 'no', <>Requested, with the same method, when <IC>url</IC> cannot be fetched.</>],
            ['status_callback', 'string', 'no', 'Where status and recording callbacks for this call are sent.'],
            ['status_callback_events', 'string[]', 'no', <>Any of <IC>initiated</IC>, <IC>ringing</IC>, <IC>answered</IC>, <IC>completed</IC>. Default <IC>[&quot;completed&quot;]</IC>.</>],
            ['timeout', 'integer', 'no', 'Seconds to let it ring, 5 to 120. Default 60.'],
            ['time_limit', 'integer', 'no', 'Longest the call may last, in seconds, 1 to 14400. The balance may shorten it.'],
          ]}
        />
        <P>The checks run in this order, and nothing is queued unless all pass:</P>
        <DataTable
          caption="POST /v2/calls checks"
          columns={['Check', 'Failure']}
          codeFirst={false}
          rows={[
            ['The body is valid', <><IC>422 invalid_request</IC></>],
            [<><IC>from</IC> is an enabled number of the account</>, <><IC>422 invalid_from_number</IC></>],
            ['The account is active', <><IC>403 account_not_active</IC></>],
            [<><IC>to</IC> may be called</>, <><IC>422 emergency_not_supported</IC> or <IC>422 destination_not_allowed</IC></>],
            ['The URLs are allowed', <><IC>422 invalid_url</IC></>],
            ['Calls per second and per minute', <><IC>429 call_rate_limited</IC> with <IC>Retry-After</IC></>],
            ['Concurrent calls', <><IC>429 concurrency_limit_reached</IC></>],
            ['The balance covers the destination', <><IC>402 insufficient_balance</IC></>],
          ]}
        />
        <P>
          The answer is <IC>201</IC> with the call resource, status <IC>queued</IC>. The call is placed in the
          background; one that is still queued after 60 seconds is failed, never placed late.
        </P>

        <Sub id="call-resource">The call resource</Sub>
        <P>
          Returned by <IC>POST /v2/calls</IC>, <IC>GET /v2/calls</IC>, <IC>GET /v2/calls/&#123;call_sid&#125;</IC>{' '}
          and <IC>POST /v2/calls/&#123;call_sid&#125;/actions</IC>. Each leg is a call of its own: a leg made by{' '}
          <IC>&lt;Dial&gt;</IC> has direction <IC>outbound-dial</IC> and a <IC>parent_call_sid</IC>.
        </P>
        <DataTable
          caption="Call fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['call_sid', 'string', 'The call identifier.'],
            ['account_sid', 'string', 'The account.'],
            ['parent_call_sid', 'string | null', <>The call whose <IC>&lt;Dial&gt;</IC> made this leg.</>],
            ['direction', 'string', <><IC>inbound</IC>, <IC>outbound-api</IC> or <IC>outbound-dial</IC>.</>],
            ['from', 'string', <>The calling number. <IC>anonymous</IC> when an inbound caller gave none.</>],
            ['to', 'string', 'The called number.'],
            ['status', 'string', <><IC>queued</IC>, <IC>initiated</IC>, <IC>ringing</IC>, <IC>in-progress</IC>, then one of <IC>completed</IC>, <IC>busy</IC>, <IC>no-answer</IC>, <IC>failed</IC>, <IC>canceled</IC>. A final status never changes.</>],
            ['number_did', 'string | null', 'The account’s number the call used.'],
            ['voice_url', 'string | null', 'The first instruction URL.'],
            ['voice_method', 'string', <><IC>GET</IC> or <IC>POST</IC>.</>],
            ['fallback_url', 'string | null', ''],
            ['status_callback', 'string | null', ''],
            ['status_callback_events', 'string[]', ''],
            ['ring_timeout_seconds', 'integer | null', <>The <IC>timeout</IC> you sent. Null for inbound and dial legs.</>],
            ['max_duration_seconds', 'integer | null', <>The longest this call may last: the smaller of <IC>time_limit</IC> and what the balance buys. Null for inbound and dial legs.</>],
            ['queued_at', 'time | null', 'When the API accepted the call. Null for inbound and dial legs.'],
            ['started_at', 'time | null', 'When the call first reached the network.'],
            ['answered_at', 'time | null', ''],
            ['ended_at', 'time | null', ''],
            ['duration_seconds', 'integer | null', 'Talk time: seconds from answer to the end. 0 when never answered. Null until the call ends.'],
            ['hangup_cause', 'string | null', <>The switch&rsquo;s cause, for example <IC>NORMAL_CLEARING</IC>, <IC>USER_BUSY</IC>, <IC>NO_ANSWER</IC>, <IC>ALLOTTED_TIMEOUT</IC>.</>],
            ['sip_code', 'integer | null', 'The SIP response code, when there was one.'],
            ['failure_reason', 'string | null', <>Why a call failed or was refused. See <DocLink to="errors" anchor="failure-reasons">failure reasons</DocLink>.</>],
            ['price', 'string | null', <>What the call cost. Null until it is rated, shortly after it ends. See <DocLink to="limits" anchor="pricing">pricing</DocLink>.</>],
            ['price_unit', 'string | null', <><IC>USD</IC> once rated.</>],
            ['billed_seconds', 'integer | null', 'The seconds charged, after rounding to the rate’s increment.'],
            ['rated_at', 'time | null', ''],
            ['created_at', 'time', ''],
            ['updated_at', 'time', ''],
            ['quality', 'object | null', <>Only on <IC>GET /v2/calls/&#123;call_sid&#125;</IC>, once the call has ended and was measured. <IC>quality.inbound</IC> is the audio the platform received on this leg: <IC>mos</IC>, <IC>loss_percent</IC>, <IC>jitter_ms</IC>. <IC>quality.outbound</IC> is always null: it is not measured.</>],
            ['legs', 'string[]', <>Only filled on <IC>GET /v2/calls/&#123;call_sid&#125;</IC>: the call SIDs of the legs this call dialled.</>],
          ]}
        />

        <Sub id="list-calls">List calls: GET /v2/calls</Sub>
        <DataTable
          caption="GET /v2/calls query"
          columns={['Parameter', 'Meaning']}
          rows={[
            ['status', 'One call status.'],
            ['direction', <><IC>inbound</IC>, <IC>outbound-api</IC> or <IC>outbound-dial</IC>.</>],
            ['from, to', <>An exact phone number (write <IC>+</IC> as <IC>%2B</IC>).</>],
            ['number', 'The account’s number the call used.'],
            ['parent_call_sid', 'The legs of one call.'],
            ['started_after', 'Calls that started at or after this time.'],
            ['started_before', 'Calls that started before this time.'],
            ['limit, cursor', <>See <DocLink to="api" anchor="pagination">pagination</DocLink>.</>],
          ]}
        />

        <Sub id="call-events">The timeline: GET /v2/calls/&#123;call_sid&#125;/events</Sub>
        <P>
          Everything that happened on the call, oldest first: <IC>data[]</IC> of{' '}
          <IC>&#123;event_id, type, at, seq, detail&#125;</IC>. <IC>seq</IC> orders events;{' '}
          <IC>detail</IC> depends on the type.
        </P>
        <DataTable
          caption="Timeline event types"
          columns={['Type', 'When', 'detail']}
          rows={[
            ['call.queued', 'The API accepted a call you placed', <><IC>direction</IC>, <IC>to</IC></>],
            ['call.initiated', 'An inbound call arrived, a placed call reached the network, or a <Dial> leg started', <><IC>direction</IC>, <IC>from</IC>, <IC>to</IC>, <IC>number_did</IC>, <IC>parent_call_sid</IC> (dial legs), <IC>voice_url</IC> (inbound)</>],
            ['call.ringing', 'The far end is ringing (calls you place and <Dial> legs)', '{}'],
            ['call.answered', 'The call was answered', '{}'],
            ['call.completed', 'The call ended', <><IC>status</IC>, <IC>hangup_cause</IC>, <IC>sip_code</IC>, <IC>duration_seconds</IC>, <IC>ended_by</IC> (<IC>caller</IC>, <IC>callee</IC>, <IC>api</IC>, <IC>limit</IC> or <IC>error</IC>; absent when the document simply ended)</>],
            ['fetch', 'Each request the engine made for instructions, including failed attempts', <><IC>purpose</IC> (<IC>voice</IC>, <IC>fallback</IC>, <IC>action</IC>, <IC>redirect</IC>), <IC>method</IC>, <IC>url</IC>, <IC>attempt</IC>, <IC>signed</IC>, <IC>status_code</IC>, <IC>latency_ms</IC>, <IC>bytes</IC>, <IC>error</IC></>],
            ['verb', 'An instruction started', <><IC>index</IC>, <IC>name</IC>, <IC>attrs</IC> (a fixed list of attributes; never the spoken text or a stream URL)</>],
            ['verb.done', 'That instruction finished', <><IC>index</IC>, <IC>result</IC></>],
            ['recording', 'A recording was closed', <><IC>recording_uuid</IC>, <IC>seconds</IC>, <IC>channels</IC>, <IC>source</IC> (<IC>record</IC> or <IC>dial</IC>)</>],
            ['refused', 'The engine refused something', <><IC>what</IC>, <IC>code</IC>, <IC>message</IC>. See <DocLink to="errors" anchor="engine-refusals">engine refusals</DocLink>.</>],
            ['command', 'You sent an action', <><IC>action</IC> and its arguments</>],
            ['callback', 'A callback delivery finished (delivered or failed)', <><IC>delivery_id</IC>, <IC>kind</IC>, <IC>event</IC>, <IC>status</IC>, <IC>attempts</IC>, <IC>status_code</IC>, <IC>error</IC></>],
            ['unrated', 'The call could not be priced', <><IC>reason</IC> (<IC>no_rate</IC>)</>],
          ]}
        />
        <P>
          URLs in the timeline have their query string cut after 256 characters. Page with{' '}
          <IC>limit</IC> and <IC>cursor</IC>; to follow a live call, keep requesting the next cursor.
        </P>

        <Sub id="call-actions">Control a live call: POST /v2/calls/&#123;call_sid&#125;/actions</Sub>
        <DataTable
          caption="Call actions"
          columns={['Body', 'Does', 'Needs']}
          rows={[
            ['{"action": "hangup"}', 'Ends the call. A call still queued is canceled without ever ringing.', 'A call that has not ended.'],
            ['{"action": "redirect", "url": "...", "method": "POST"}', <>Stops the current document and fetches <IC>url</IC> (<IC>method</IC> optional, default POST).</>, <>Status <IC>in-progress</IC>.</>],
            ['{"action": "send_digits", "digits": "1234#"}', <>Sends keypad tones to the far end of that leg. 1 to 64 of <IC>0-9 A-D * #</IC>.</>, <>Status <IC>in-progress</IC>.</>],
          ]}
        />
        <CodeBlock label="curl" code={ACTION_CURL} />
        <P>
          The answer is <IC>200</IC> with the call as it is at that moment. A hang-up is confirmed by the
          call&rsquo;s final status, which follows a moment later. Actions work on inbound calls and on calls you
          placed.
        </P>
        <Edge>
          <IC>redirect</IC> and <IC>send_digits</IC> work only once the call has been answered. On a call that is
          queued, initiated or ringing they answer <IC>409 call_not_in_progress</IC>; on a call that has ended,
          every action answers <IC>409 call_not_active</IC>. If the new document cannot be fetched after a
          redirect, the call ends. <IC>503 switch_unavailable</IC> means the command did not reach the call and
          nothing changed.
        </Edge>
      </Section>

      <Section id="numbers" title="Numbers">
        <P>
          A number must be assigned to your account before it can be attached. <IC>&#123;did&#125;</IC> in a path
          is the number in E.164 with <IC>+</IC> written <IC>%2B</IC>.
        </P>
        <DataTable
          caption="Number fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['did', 'string', 'The number. Required on POST; not changeable.'],
            ['enabled', 'boolean', <>When false, inbound calls are refused and the number cannot be a <IC>from</IC>. Default true.</>],
            ['voice_url', 'string', 'Requested when a call arrives. Required on POST.'],
            ['voice_method', 'string', <><IC>POST</IC> (default) or <IC>GET</IC>.</>],
            ['fallback_url', 'string | null', <>Requested when <IC>voice_url</IC> cannot be fetched.</>],
            ['status_callback', 'string | null', 'Where callbacks for inbound calls to this number are sent.'],
            ['status_callback_events', 'string[]', <>Default <IC>[&quot;completed&quot;]</IC>.</>],
            ['created_at', 'time | null', 'Response only.'],
          ]}
        />
        <List
          items={[
            <>
              <IC>POST /v2/numbers</IC> answers <IC>201</IC> with the number. Failures:{' '}
              <IC>403 number_not_assigned</IC>, <IC>409 number_pending</IC> (requested but not yet approved),{' '}
              <IC>409 number_in_use</IC> (another product uses it), <IC>422 invalid_url</IC>.
            </>,
            <>
              <IC>PATCH /v2/numbers/&#123;did&#125;</IC> changes only the fields you send.{' '}
              <IC>fallback_url</IC> and <IC>status_callback</IC> may be set to <IC>null</IC> to clear them. An
              empty body answers <IC>422</IC>.
            </>,
            <>
              <IC>DELETE /v2/numbers/&#123;did&#125;</IC> answers <IC>200</IC> with{' '}
              <IC>&#123;&quot;did&quot;: &quot;...&quot;, &quot;deleted&quot;: true&#125;</IC>.
            </>,
            <>
              <IC>GET /v2/numbers/attachable</IC> answers <IC>data[]</IC> of <IC>&#123;did, label&#125;</IC>;{' '}
              <IC>label</IC> is the number&rsquo;s city and state when known.
            </>,
            <>
              A number&rsquo;s callback settings apply to inbound calls. A call you place uses the{' '}
              <IC>status_callback</IC> of its own request.
            </>,
          ]}
        />
      </Section>

      <Section id="keys" title="API keys (portal session only)">
        <DataTable
          caption="Key fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['id', 'integer', 'Used to revoke the key.'],
            ['name', 'string', 'Required on POST. 1 to 80 characters.'],
            ['prefix', 'string', 'The first 12 characters after crag_live_, to recognise the key by.'],
            ['scopes', 'string[]', 'Optional on POST. Empty means every scope.'],
            ['expires_at', 'time | null', 'Optional on POST: when the key stops working. Must carry a time zone and be in the future.'],
            ['created_at', 'time', ''],
            ['last_used_at', 'time | null', 'Updated at most once a minute.'],
            ['revoked_at', 'time | null', ''],
            ['key', 'string', <>Only in the answer to <IC>POST /v2/keys</IC>: the full key, shown once.</>],
          ]}
        />
        <P>
          <IC>DELETE /v2/keys/&#123;key_id&#125;</IC> answers <IC>200</IC> with the key and its{' '}
          <IC>revoked_at</IC>. At 50 keys that are not revoked, <IC>POST</IC> answers <IC>409 too_many_keys</IC>.
        </P>
      </Section>

      <Section id="signing-secrets" title="Signing secrets (portal session only)">
        <P>
          The secrets your requests are signed with (see{' '}
          <DocLink to="webhooks" anchor="signatures">
            signature verification
          </DocLink>
          ). A new account starts with one. An account with no active secret receives <B>unsigned</B> requests
          (the timeline&rsquo;s <IC>fetch</IC> event then shows <IC>signed: false</IC>): list your secrets and add
          one before you rely on verification.
        </P>
        <DataTable
          caption="Signing secret fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['id', 'integer', 'Used to retire the secret.'],
            ['created_at', 'time', ''],
            ['retired_at', 'time | null', 'Set once the secret no longer signs.'],
            ['last4', 'string', 'The last four characters, to tell secrets apart.'],
            ['secret', 'string', <>Only in the answer to <IC>POST /v2/signing-secrets</IC>: 64 hex characters, shown once.</>],
          ]}
        />
        <List
          items={[
            <>
              <IC>POST</IC> takes no body and answers <IC>201</IC>. The previous secret stays active, and every
              request is signed with both, so you can switch your server over without a gap. A third answers{' '}
              <IC>409 too_many_secrets</IC>.
            </>,
            <>
              <IC>DELETE /v2/signing-secrets/&#123;secret_id&#125;</IC> retires one and answers <IC>200</IC>. The
              last active secret cannot be retired (<IC>409 last_secret</IC>).
            </>,
          ]}
        />
      </Section>

      <Section id="deliveries" title="Webhook deliveries">
        <P>
          One delivery per status or recording callback. Filters on the list: <IC>call_sid</IC>,{' '}
          <IC>status</IC>, <IC>kind</IC>. How deliveries are sent and retried is on the{' '}
          <DocLink to="webhooks" anchor="delivery">
            Webhooks
          </DocLink>{' '}
          page.
        </P>
        <DataTable
          caption="Delivery fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['id', 'string', <>The delivery id, sent to you as <IC>X-Crag-Event-Id</IC>.</>],
            ['kind', 'string', <><IC>status</IC> or <IC>recording</IC>.</>],
            ['call_sid', 'string', ''],
            ['url', 'string', 'Where it is sent.'],
            ['event', 'string', <><IC>initiated</IC>, <IC>ringing</IC>, <IC>answered</IC>, <IC>completed</IC> or <IC>recording</IC>.</>],
            ['status', 'string', <><IC>pending</IC>, <IC>delivered</IC> or <IC>failed</IC>.</>],
            ['attempts', 'integer', 'Attempts made so far.'],
            ['last_status_code', 'integer | null', 'Your server’s last answer.'],
            ['last_latency_ms', 'integer | null', ''],
            ['last_error', 'string | null', <>For example <IC>http_500</IC>, <IC>timeout</IC>, <IC>host_not_resolved</IC>, <IC>address_not_public</IC>.</>],
            ['created_at', 'time', ''],
            ['next_attempt_at', 'time | null', 'Set while pending.'],
            ['delivered_at', 'time | null', ''],
            ['method', 'string', 'Detail only.'],
            ['request_body', 'string', 'Detail only: the form-encoded parameters that were sent.'],
            ['last_response_body', 'string | null', 'Detail only: the first 2 KiB of your last answer.'],
            ['replay_of', 'string | null', 'Detail only: the delivery this one replays.'],
            ['attempt_log', 'object[]', <>Detail only: every attempt, <IC>&#123;attempt, at, status_code, latency_ms, error&#125;</IC>.</>],
          ]}
        />
        <P>
          <IC>POST /v2/webhooks/deliveries/&#123;delivery_id&#125;/replay</IC> answers <IC>201</IC> with a new
          delivery that carries the same parameters.
        </P>
      </Section>

      <Section id="recordings" title="Recordings">
        <P>
          Recordings made by <IC>&lt;Record&gt;</IC> and by <IC>&lt;Dial record&gt;</IC>. The list takes{' '}
          <IC>?call_sid=</IC>.
        </P>
        <DataTable
          caption="Recording fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['id', 'string', <><IC>RE</IC> + 32 hex.</>],
            ['call_sid', 'string', 'The call whose document made the recording.'],
            ['status', 'string', <><IC>available</IC>, <IC>unavailable</IC> (no audio stored) or <IC>deleted</IC>.</>],
            ['duration_seconds', 'integer | null', ''],
            ['created_at', 'time', ''],
          ]}
        />
        <List
          items={[
            <>
              <IC>POST /v2/recordings/&#123;recording_id&#125;/media-link</IC> answers{' '}
              <IC>&#123;url, expires_in&#125;</IC>. <IC>url</IC> carries its own token: fetch it without
              credentials within <IC>expires_in</IC> seconds (120 by default). The audio is WAV. A recording with
              no audio answers <IC>409 recording_unavailable</IC>.
            </>,
            <>
              <IC>DELETE</IC> (portal session only) erases the audio for good. The recording stays listed with
              status <IC>deleted</IC>.
            </>,
            <>
              A recording is listed once its audio has been stored, usually within seconds of the recording
              ending.
            </>,
          ]}
        />
      </Section>

      <Section id="usage" title="Usage">
        <P>
          <IC>GET /v2/usage?from=YYYY-MM-DD&amp;to=YYYY-MM-DD</IC>. Both dates are UTC days and inclusive.
          Defaults: <IC>to</IC> today, <IC>from</IC> 29 days earlier. The period may cover at most 366 days (
          <IC>422 invalid_range</IC>). <IC>group_by</IC> accepts only <IC>day</IC>.
        </P>
        <DataTable
          caption="Usage fields"
          columns={['Field', 'Type', 'Meaning']}
          rows={[
            ['from, to', 'string', 'The period, as dates.'],
            ['group_by', 'string', <><IC>day</IC></>],
            ['currency', 'string', <><IC>USD</IC></>],
            ['data[].date', 'string', 'A UTC day. Days with no calls are left out.'],
            ['data[].calls', 'integer', 'Calls created that day, every direction, including legs.'],
            ['data[].billed_seconds', 'integer', ''],
            ['data[].amount', 'string', <>The sum of the calls&rsquo; <IC>price</IC>, four decimals.</>],
            ['totals', 'object', <><IC>calls</IC>, <IC>billed_seconds</IC>, <IC>amount</IC> for the period.</>],
          ]}
        />
        <P>A call counts on the day it was created, not the day it ended.</P>
      </Section>
    </>
  );
}
