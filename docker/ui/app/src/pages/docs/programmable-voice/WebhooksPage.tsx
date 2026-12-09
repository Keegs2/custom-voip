/**
 * What the platform sends to a customer's server, how to verify it, and how
 * callbacks are delivered. Written against `handlers/api_voice.lua`
 * (instruction requests), `lib/pv_sign.lua` and `pv/signing.py` (signatures),
 * `pv/delivery/` (callbacks) and `tests/fixtures/pv_signature_vectors.json`.
 */

import { VERIFY_NODE } from '../../programmable-voice/recipes';
import { P, IC, B } from '../components/text';
import { CodeBlock } from '../components/code';
import { Section, Sub, List, Steps, DataTable, CodeTabs, DocLink, Edge } from './blocks';
import { VERIFY_PYTHON, LEGACY_NODE, LEGACY_PYTHON, SIGNATURE_HEADER } from './samples';

const KNOWN_ANSWER = String.raw`secret  3f6c1d0a9b8e7f605142332415069788a1b2c3d4e5f60718293a4b5c6d7e8f90
t       1765238400
body    CallSid=CA0123456789abcdef0123456789abcdef&AccountSid=ACexampleaccountsidexample00000000&From=%2B16175550100&To=%2B16175550199&CallStatus=completed

X-Crag-Signature   t=1765238400,v1=697bc30bca25fb6c0ff73adb19d54245001512a7aefb4875713479b264b1ea57

# legacy header for the same request, sent to https://example.com/hooks/status
X-Revup-Signature  Sm8zlqF+k33rg8yJ6NNZHMy6pfqyhSR1ZZE62+jzP4M=`;

export function WebhooksPage() {
  return (
    <>
      <Section id="overview" title="Two kinds of request">
        <P>The platform calls your server for two different reasons, and they behave differently.</P>
        <DataTable
          caption="The two kinds of request"
          columns={['', 'Instruction requests', 'Callbacks']}
          codeFirst={false}
          rows={[
            [<B key="k">Why</B>, 'To get the document that drives a live call', 'To tell you a call changed status or a recording is ready'],
            [<B key="k">URL</B>, <>The voice URL, fallback URL, <IC>action</IC> and <IC>&lt;Redirect&gt;</IC> URLs</>, <>The <IC>status_callback</IC> URL</>],
            [<B key="k">Your answer</B>, 'A document; the call waits for it', 'Any 2xx; the body is not read as instructions'],
            [<B key="k">Timeout</B>, '3 seconds per attempt', '5 seconds per attempt'],
            [<B key="k">Retries</B>, 'Once, then the fallback URL, within about 12 seconds', 'Up to 8 attempts over about a day'],
            [<B key="k">Method</B>, 'POST or GET, as you configured', 'Always POST'],
          ]}
        />
        <P>
          Both are form-encoded, both carry <IC>X-Crag-Call-Sid</IC>, and both are signed the same way.
        </P>
      </Section>

      <Section id="instruction-requests" title="Instruction requests">
        <P>
          With POST the parameters are the form-encoded body (
          <IC>application/x-www-form-urlencoded</IC>); with GET they are added to the URL&rsquo;s query string.
          Every request carries:
        </P>
        <DataTable
          caption="Parameters of every instruction request"
          columns={['Parameter', 'Value']}
          rows={[
            ['CallSid', 'The call this document will drive.'],
            ['AccountSid', 'Your account SID.'],
            ['From', <>The calling number in E.164, or <IC>anonymous</IC> when an inbound caller gave none.</>],
            ['To', 'The called number.'],
            ['CallStatus', <><IC>ringing</IC> until the call is answered, then <IC>in-progress</IC>.</>],
            ['Direction', <><IC>inbound</IC>, or <IC>outbound-api</IC> for a call you placed.</>],
            ['ApiVersion', <><IC>v2</IC></>],
          ]}
        />
        <P>A request for an <IC>action</IC> adds the result of its instruction:</P>
        <DataTable
          caption="Parameters added by an action"
          columns={['After', 'Parameters']}
          rows={[
            ['<Gather>', <><IC>Digits</IC> (empty only with <IC>actionOnEmptyResult</IC>)</>],
            ['<Dial>', <><IC>DialCallStatus</IC>, <IC>DialCallDuration</IC>, <IC>DialCallSid</IC> (when a leg was tried); with <IC>record</IC>: <IC>RecordingSid</IC>, <IC>RecordingDuration</IC></>],
            ['<Dial><Queue>', <><IC>DialCallStatus</IC>, <IC>QueueSid</IC></>],
            ['<Record>', <><IC>RecordingSid</IC>, <IC>RecordingDuration</IC>, <IC>Digits</IC></>],
            ['<Enqueue>', <><IC>QueueResult</IC>, <IC>QueueSid</IC>, <IC>QueueTime</IC></>],
          ]}
        />
        <DataTable
          caption="Headers of an instruction request"
          columns={['Header', 'Value']}
          rows={[
            ['X-Crag-Call-Sid', 'The call SID.'],
            ['X-Crag-Signature', 'See signature verification below. Absent when the account has no active signing secret.'],
            ['X-Revup-Signature', 'The legacy signature. Absent when the account has no active signing secret.'],
          ]}
        />
        <Edge>
          In these requests <IC>RecordingSid</IC> is the recording&rsquo;s UUID with dashes. The API&rsquo;s
          recording id is <IC>RE</IC> followed by the same UUID in lower case without the dashes; that form is
          what <IC>/v2/recordings</IC> and the recording callback use. No audio URL is sent here: the recording is
          still being stored. Wait for the recording callback, or list <IC>/v2/recordings?call_sid=</IC>.
        </Edge>

        <Sub id="fetch-rules">How a document is fetched</Sub>
        <List
          items={[
            <>
              Each attempt has <B>3 seconds</B>. The URL is tried twice, then the fallback URL (if there is one)
              twice, with the same method and parameters: at most four requests in about 12 seconds.
            </>,
            <>
              Only a 2xx answer with a valid document counts. A 3xx is an error: redirects are not followed. A 4xx
              answer or an invalid document is not retried on the same URL; the fallback URL is tried next.
            </>,
            <>
              Because a slow answer is retried, <B>the same request can reach you twice</B>. Make your handlers
              safe to repeat for the same <IC>CallSid</IC>.
            </>,
            <>
              On an inbound call the caller hears ringing while the first document is fetched. If no document can
              be fetched, the call ends without being answered, and a later document that cannot be fetched ends
              the call.
            </>,
            <>
              The host is resolved and must be a public address; the request is sent to the address that was
              checked. Only https is fetched.
            </>,
            <>
              Every attempt, with its status code, time taken and error, is a <IC>fetch</IC> event in the
              call&rsquo;s timeline.
            </>,
          ]}
        />
      </Section>

      <Section id="signatures" title="Verify the signature">
        <P>
          Every request to your server, of both kinds, carries <IC>X-Crag-Signature</IC>. Verify it before you
          act on a request; anyone can send a form to a public URL.
        </P>
        <CodeBlock label="header" code={SIGNATURE_HEADER} />
        <List
          items={[
            <>
              <IC>t</IC> is the time the request was signed, in seconds since 1970.
            </>,
            <>
              Each <IC>v1</IC> is <IC>HMAC-SHA256(secret, t + &quot;.&quot; + payload)</IC> in lower-case hex. The
              secret is used as the text you were shown (it is not hex-decoded).
            </>,
            <>
              <B>payload</B> is the <B>exact bytes of the request body</B> for POST, and the{' '}
              <B>exact URL as it was requested</B>, query string included, for GET.
            </>,
            <>
              There is one <IC>v1</IC> per active signing secret, newest first. While you rotate there are two;
              accept the request if <B>any</B> of them matches a secret you hold.
            </>,
            <>
              Reject a request whose <IC>t</IC> is more than 300 seconds from your clock, so a captured request
              cannot be replayed later. Compare in constant time.
            </>,
          ]}
        />
        <CodeTabs
          name="verify X-Crag-Signature"
          tabs={[
            { label: 'Node', code: VERIFY_NODE },
            { label: 'Python', code: VERIFY_PYTHON },
          ]}
        />
        <List
          items={[
            <>
              <B>Use the raw body.</B> Read the bytes before any framework parses the form; a body that was
              parsed and encoded again will not match. The complete servers in the{' '}
              <DocLink to="guide" anchor="first-server">guide</DocLink> show how.
            </>,
            <>
              <B>For GET, rebuild the URL you configured</B>, not the one your server sees behind a proxy: scheme,
              host, path and the query string exactly as received.
            </>,
            <>
              Retries and replays are signed again when they are sent, with a new <IC>t</IC> and the secrets
              active at that moment.
            </>,
            <>
              An account with no active signing secret receives unsigned requests. Check{' '}
              <IC>GET /v2/signing-secrets</IC> (portal: Developers) before you rely on verification.
            </>,
          ]}
        />

        <Sub id="known-answer">Check your implementation</Sub>
        <P>
          Compute the signature for this secret, time and body and compare. (Skip the 300-second check for this
          test: the time is fixed.)
        </P>
        <CodeBlock label="known answer" code={KNOWN_ANSWER} />

        <Sub id="rotation">Rotating a secret</Sub>
        <Steps
          items={[
            'Add a second secret in the portal (Developers). From then on every request carries two v1 values.',
            'Deploy your server with both secrets, then with only the new one.',
            'Retire the old secret. Requests carry one v1 again.',
          ]}
        />

        <Sub id="legacy-signature">The legacy header</Sub>
        <P>
          <IC>X-Revup-Signature</IC> is sent next to the new header for integrations that already verify it. It
          has no timestamp, so it cannot detect a replayed request, and it is computed with the newest secret
          only. Prefer <IC>X-Crag-Signature</IC> in new code.
        </P>
        <List
          items={[
            <>
              POST: <IC>base64(HMAC-SHA256(secret, url + key1 + value1 + key2 + value2 ...))</IC>, where the form
              fields are decoded, sorted by key in byte order, and joined with no separators, and <IC>url</IC> is
              the URL the request was sent to.
            </>,
            <>
              GET: <IC>base64(HMAC-SHA256(secret, url))</IC>, where <IC>url</IC> is the full URL as requested.
            </>,
          ]}
        />
        <CodeTabs
          name="verify X-Revup-Signature"
          tabs={[
            { label: 'Node', code: LEGACY_NODE },
            { label: 'Python', code: LEGACY_PYTHON },
          ]}
        />
      </Section>

      <Section id="status-callbacks" title="Status callbacks">
        <P>
          Set <IC>status_callback</IC> and <IC>status_callback_events</IC> on <IC>POST /v2/calls</IC> for a call
          you place, or on a number for the inbound calls it receives. Each event you asked for is sent once, as a
          form-encoded POST.
        </P>
        <DataTable
          caption="Status callback events"
          columns={['Event', 'CallStatus sent', 'Calls you place', 'Inbound calls']}
          rows={[
            ['initiated', <><IC>initiated</IC></>, 'yes', 'yes'],
            ['ringing', <><IC>ringing</IC></>, 'yes', 'never sent'],
            ['answered', <><IC>in-progress</IC></>, 'yes', 'yes'],
            ['completed', <>The final status: <IC>completed</IC>, <IC>busy</IC>, <IC>no-answer</IC>, <IC>failed</IC> or <IC>canceled</IC></>, 'yes', 'yes'],
          ]}
        />
        <DataTable
          caption="Status callback parameters"
          columns={['Parameter', 'Value']}
          rows={[
            ['CallSid, AccountSid, From, To, Direction', 'As in instruction requests.'],
            ['CallStatus', 'See the table above.'],
            ['ApiVersion', <><IC>v2</IC></>],
            ['Timestamp', 'When the callback was created, ISO 8601 UTC.'],
            ['ParentCallSid', 'Only when the call is a leg of another call.'],
            ['CallDuration', <>On <IC>completed</IC>: talk time in seconds.</>],
            ['Duration', <>On <IC>completed</IC>: whole minutes, rounded up, of the billed seconds when the call was already priced, otherwise of the talk time. For the exact figures read the call: <IC>billed_seconds</IC> and <IC>price</IC>.</>],
            ['HangupCause', <>On <IC>completed</IC>: the switch&rsquo;s cause. May be empty.</>],
            ['SipResponseCode', <>On <IC>completed</IC>: may be empty.</>],
            ['SequenceNumber', 'Starts at 0 and rises by one for each callback of the call.'],
          ]}
        />
        <DataTable
          caption="Headers of a callback"
          columns={['Header', 'Value']}
          rows={[
            ['X-Crag-Event-Id', 'The delivery id. The same on every retry of one delivery; a replay has a new one.'],
            ['X-Crag-Call-Sid', 'The call SID.'],
            ['X-Crag-Signature, X-Revup-Signature', 'As above.'],
            ['User-Agent', <><IC>Granite-CRAG-Voice/2</IC></>],
          ]}
        />
        <List
          items={[
            <>
              The price is not in the callback. It is set on the call a moment after it ends; read{' '}
              <IC>GET /v2/calls/&#123;call_sid&#125;</IC>.
            </>,
            <>
              A status the call skipped is not sent: a call answered before any ringing was reported sends{' '}
              <IC>answered</IC> without <IC>ringing</IC>.
            </>,
            <>
              Legs made by <IC>&lt;Dial&gt;</IC> send no callbacks of their own. Their outcome is in the{' '}
              <IC>action</IC> request of the <IC>&lt;Dial&gt;</IC> and in the API (
              <IC>GET /v2/calls?parent_call_sid=</IC>).
            </>,
            <>
              There is no setting for the callback method: it is always POST.
            </>,
          ]}
        />

        <Sub id="recording-callback">The recording callback</Sub>
        <P>
          When a recording has been stored, one more callback is sent to the call&rsquo;s{' '}
          <IC>status_callback</IC> URL, whatever events you chose. It has the common parameters (with the
          call&rsquo;s status at that moment) and:
        </P>
        <DataTable
          caption="Recording callback parameters"
          columns={['Parameter', 'Value']}
          rows={[
            ['RecordingSid', <>The recording id, <IC>RE</IC> + 32 hex.</>],
            ['RecordingUrl', <>The URL of the recording in the API (<IC>/v2/recordings/RE...</IC>). It is <B>not</B> the audio and needs your API key. To download, <IC>POST</IC> its <IC>/media-link</IC>.</>],
            ['RecordingDuration', 'Seconds, rounded up.'],
            ['RecordingChannels', '1 or 2, when known.'],
          ]}
        />
        <P>
          A call with no <IC>status_callback</IC> gets no recording callback; list{' '}
          <IC>/v2/recordings?call_sid=</IC> instead.
        </P>
      </Section>

      <Section id="delivery" title="How callbacks are delivered">
        <List
          items={[
            <>
              Callbacks are sent by the API from a queue, not by the call. A slow callback endpoint never slows a
              call down.
            </>,
            <>
              The first attempt follows the event within a few seconds. Each attempt has <B>5 seconds</B>. Any{' '}
              <B>2xx</B> answer means delivered; anything else, a redirect included, is a failed attempt.
            </>,
            <>
              There are up to <B>8 attempts</B>. The waits after a failed attempt are about 30 seconds, 2 minutes,
              10 minutes, 30 minutes, 2 hours, 6 hours and 15 hours (each varied by up to 10%), so the last
              attempt is about 25 hours after the first. After that the delivery is <IC>failed</IC>.
            </>,
            <>
              A URL that can never be called fails at once, without retries: a host that resolves to a private,
              loopback or link-local address, a URL with a user name or password, or a scheme other than http or
              https. A host name that does not resolve is retried.
            </>,
            <>
              Delivery is <B>at least once</B>. Rarely the same delivery arrives twice; use{' '}
              <IC>X-Crag-Event-Id</IC> to ignore the repeat.
            </>,
          ]}
        />
        <Sub id="ordering">Order</Sub>
        <P>
          Callbacks of one call are sent strictly in order of <IC>SequenceNumber</IC>: a later one is not sent
          until every earlier one has been delivered or has failed for good. Calls do not wait for each other.
        </P>
        <Edge>
          One stuck callback holds back the later ones for the same call. If your endpoint keeps failing the{' '}
          <IC>initiated</IC> callback, the <IC>completed</IC> callback of that call is not attempted until the
          first is delivered or gives up, which can be a day later. Answer 2xx quickly, do your work afterwards,
          and do not use the callback as your only way to learn that a call ended: the API always has the current
          status.
        </Edge>

        <Sub id="delivery-log">The delivery log and replay</Sub>
        <List
          items={[
            <>
              <IC>GET /v2/webhooks/deliveries</IC> lists every callback with its status, the number of attempts
              and the last result. Filter with <IC>call_sid</IC>, <IC>status</IC> (<IC>pending</IC>,{' '}
              <IC>delivered</IC>, <IC>failed</IC>) and <IC>kind</IC> (<IC>status</IC>, <IC>recording</IC>).
            </>,
            <>
              <IC>GET /v2/webhooks/deliveries/&#123;delivery_id&#125;</IC> adds the exact body that was sent, the
              first 2 KiB of your last answer and every attempt.
            </>,
            <>
              <IC>POST /v2/webhooks/deliveries/&#123;delivery_id&#125;/replay</IC> queues the same parameters
              again as a new delivery: a new id (<IC>X-Crag-Event-Id</IC>), the same{' '}
              <IC>SequenceNumber</IC>, a fresh signature. Use it after you fix your endpoint. A replay takes its
              place in the same per-call order.
            </>,
            <>
              The portal shows the same log under Programmable Voice, Developers, and each finished delivery is a{' '}
              <IC>callback</IC> event in its call&rsquo;s timeline.
            </>,
          ]}
        />
        <P>
          Field by field: <DocLink to="api" anchor="deliveries">webhook deliveries</DocLink> on the API page.
        </P>
      </Section>
    </>
  );
}
