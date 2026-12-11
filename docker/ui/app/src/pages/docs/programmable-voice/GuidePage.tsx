/**
 * Programmable Voice guide: what the product does, a first call, a first
 * server, authentication, how it differs from other voice APIs, and what is
 * not supported yet. Every statement was checked against `docker/api/src/pv/`
 * and `docs/PV_ENGINE.md`; the samples are in `samples.ts`.
 */

import { VERIFY_NODE } from '../../programmable-voice/recipes';
import { P, IC, B } from '../components/text';
import { CodeBlock } from '../components/code';
import { Section, Sub, List, Steps, DataTable, CodeTabs, DocLink, Warning, Edge } from './blocks';
import {
  ENVIRONMENT,
  QUICKSTART_CURL,
  QUICKSTART_NODE,
  QUICKSTART_PYTHON,
  AUTH_CURL,
  POINT_NUMBER_CURL,
  VERIFY_PYTHON,
  SERVER_NODE_BODY,
  SERVER_PYTHON_BODY,
} from './samples';

const SERVER_NODE = `${VERIFY_NODE}\n\n${SERVER_NODE_BODY}`;
const SERVER_PYTHON = `${VERIFY_PYTHON}\n\n\n${SERVER_PYTHON_BODY}`;

const SCOPES: [string, string][] = [
  ['calls:read', 'List calls, read one call and its timeline.'],
  ['calls:write', 'Place a call; hang up, redirect or send digits to a live call.'],
  ['numbers:read', 'List numbers, read one, list the numbers that can be attached.'],
  ['numbers:write', 'Attach a number, change its settings, detach it.'],
  ['recordings:read', 'List recordings, read one, get a link to the audio.'],
  ['webhooks:read', 'List webhook deliveries and read one.'],
  ['webhooks:write', 'Replay a webhook delivery.'],
  ['usage:read', 'Read usage.'],
];

export function GuidePage() {
  return (
    <>
      <Warning title="No emergency calls.">
        Programmable Voice does not place calls to 911 or to any other emergency or service number (933, 988, and
        every N11 number such as 211, 311, 411, 511, 611, 711 and 811). They are refused by the API and again by
        the call engine, on every path a call can leave. Do not use this product to reach emergency services.
      </Warning>

      <Section id="overview" title="What it does">
        <P>
          You attach a phone number to Programmable Voice and give it a <B>voice URL</B>. When a call arrives, the
          platform sends a request to that URL and your server answers with an XML document of instructions: say
          this, play that, collect digits, dial a number, record. When an instruction has an <IC>action</IC>, the
          platform requests it with the result and runs the document you return. To place a call yourself,{' '}
          <IC>POST /v2/calls</IC> with a URL; the document is fetched when the far end answers.
        </P>
        <P>
          Everything else is the <IC>/v2</IC> REST API: place and control calls, read a call with its price and
          its timeline (every instruction and every request made to your server), manage numbers, read recordings,
          the webhook delivery log and usage. The portal&rsquo;s Programmable Voice pages use this same API.
        </P>
        <List
          items={[
            <>
              <DocLink to="flows">Flows</DocLink>: handle calls without a server, by building a flow from blocks in
              the portal.
            </>,
            <>
              <DocLink to="api">API</DocLink>: conventions and every route.
            </>,
            <>
              <DocLink to="instructions">Instructions</DocLink>: each instruction, the attributes that are honoured
              and those that are ignored.
            </>,
            <>
              <DocLink to="webhooks">Webhooks</DocLink>: what your server receives, signature verification,
              callback delivery and replay.
            </>,
            <>
              <DocLink to="limits">Limits and pricing</DocLink>, <DocLink to="errors">Errors</DocLink>, and the
              generated <DocLink to="reference">Reference</DocLink>.
            </>,
          ]}
        />
      </Section>

      <Section id="quickstart" title="Quickstart: a first call">
        <P>You need three things, all in the portal under Programmable Voice:</P>
        <Steps
          items={[
            <>
              <B>A number.</B> On the Numbers tab, attach a number that is assigned to your account. It is the{' '}
              <IC>from</IC> of calls you place.
            </>,
            <>
              <B>An API key.</B> On the Developers tab, create a key. It is shown once; only a hash of it is
              stored.
            </>,
            <>
              <B>Your account SID.</B> On the Overview tab (<IC>AC</IC> followed by 32 characters). It is only
              needed for HTTP Basic authentication.
            </>,
          ]}
        />
        <P>
          The API is served under <IC>/api/v2</IC> on the host of your portal. Set these once; every sample below
          reads them.
        </P>
        <CodeBlock label="shell" code={ENVIRONMENT} />
        <P>
          The account resource carries <IC>hello_url</IC>: a hosted document that says one sentence and hangs up.
          Passing it as <IC>url</IC> lets you hear a first call before you have a server. Use it exactly as
          returned; it works only for your own account.
        </P>
        <CodeTabs
          name="first call"
          tabs={[
            { label: 'curl', code: QUICKSTART_CURL },
            { label: 'Node', code: QUICKSTART_NODE },
            { label: 'Python', code: QUICKSTART_PYTHON },
          ]}
        />
        <P>
          <IC>POST /v2/calls</IC> answers <IC>201</IC> at once with the call in <IC>queued</IC>; it does not wait
          for the phone to ring. The call then moves through <IC>initiated</IC>, <IC>ringing</IC> and{' '}
          <IC>in-progress</IC> to one final status: <IC>completed</IC>, <IC>busy</IC>, <IC>no-answer</IC>,{' '}
          <IC>failed</IC> or <IC>canceled</IC>. A call that could not be placed ends <IC>failed</IC> with a{' '}
          <IC>failure_reason</IC>. Follow it by reading the call, by reading its timeline (
          <IC>GET /v2/calls/&#123;call_sid&#125;/events</IC>), or with{' '}
          <DocLink to="webhooks" anchor="status-callbacks">
            status callbacks
          </DocLink>
          . The price appears on the call shortly after it ends.
        </P>
        <Edge>
          Request bodies are strict: a field the API does not know is refused with <IC>422 invalid_request</IC>,
          not ignored. The body field is <IC>url</IC>, not <IC>voice_url</IC>.
        </Edge>
      </Section>

      <Section id="first-server" title="Quickstart: your own instructions">
        <P>
          This server answers a call with a menu, handles the key that was pressed, logs status callbacks, and
          verifies the signature of every request before trusting it. It uses only the standard library. Set{' '}
          <IC>CRAG_SIGNING_SECRETS</IC> to your signing secret (Developers tab; two, comma separated, while you
          rotate). The Node sample also reads <IC>PUBLIC_URL</IC>, the origin your URLs use, to verify requests
          sent with GET.
        </P>
        <CodeTabs
          name="server"
          tabs={[
            { label: 'Node', code: SERVER_NODE },
            { label: 'Python', code: SERVER_PYTHON },
          ]}
        />
        <P>
          Put it behind <IC>https</IC> on a public host, then point your number at it. Calls to the number now run
          your document; so do calls you place with <IC>url</IC> set to the same address.
        </P>
        <CodeBlock label="curl · point a number at your server" code={POINT_NUMBER_CURL} />
        <List
          items={[
            <>
              <B>Use https.</B> The API accepts an <IC>http://</IC> URL when you save it, but the call engine
              fetches only <IC>https://</IC> URLs, so the call would fail when it is fetched.
            </>,
            <>
              <B>Use a public host.</B> A host that resolves to a private, loopback or link-local address is
              refused. Redirects are not followed.
            </>,
            <>
              <B>Answer within 3 seconds</B> with status 2xx and a document whose root element is{' '}
              <IC>&lt;Response&gt;</IC>. See{' '}
              <DocLink to="webhooks" anchor="instruction-requests">
                how instructions are fetched
              </DocLink>
              .
            </>,
            <>
              The Python sample handles POST, the default method. If you set a URL&rsquo;s method to GET, the
              signature covers the full URL instead of the body.
            </>,
          ]}
        />
      </Section>

      <Section id="authentication" title="Authentication">
        <P>
          Every request carries an API key, either as a bearer token or with HTTP Basic, where the user name is
          the account SID and the password is the key. Both are equivalent.
        </P>
        <CodeBlock label="curl" code={AUTH_CURL} />
        <List
          items={[
            <>
              A key looks like <IC>crag_live_</IC> + 12 characters + <IC>_</IC> + 40 characters. The full key is
              returned once, when it is created. It cannot be read again; create a new one if it is lost.
            </>,
            <>
              Keys are created and revoked in the portal (Developers tab), or with <IC>/v2/keys</IC> by a
              signed-in portal user. <B>A key cannot manage keys or signing secrets</B>: those routes answer{' '}
              <IC>403 session_required</IC> to a key.
            </>,
            <>
              A revoked or expired key stops working on the next request. An account may hold 50 keys that are not
              revoked.
            </>,
            <>
              Every authentication failure is the same <IC>401 unauthorized</IC>: a missing header, a malformed or
              unknown key, a revoked or expired key, or (with Basic) an account SID that is not the key&rsquo;s
              account. The answer does not say which.
            </>,
            <>
              A key works on <IC>/v2</IC> only. It is not a credential for any other path of the portal&rsquo;s
              API.
            </>,
            <>
              The account must have the Programmable Voice product, or every route answers{' '}
              <IC>403 product_not_enabled</IC>.
            </>,
          ]}
        />

        <Sub id="scopes">Scopes</Sub>
        <P>
          A key may be limited to scopes when it is created. A key created with no scopes listed has all of them.
          A request outside the key&rsquo;s scopes answers <IC>403 insufficient_scope</IC>.{' '}
          <IC>GET /v2/account</IC> needs no scope.
        </P>
        <DataTable caption="Scopes" columns={['Scope', 'Allows']} rows={SCOPES} />

        <Sub id="portal-sessions">Portal sessions and administrators</Sub>
        <P>
          The portal calls the same routes with the signed-in user&rsquo;s session token as the bearer token. A
          session has every scope; a read-only user may not use POST, PATCH or DELETE (
          <IC>403 read_only</IC>), except to get a recording&rsquo;s media link.
        </P>
        <Edge>
          A platform administrator does not belong to one account, so every request an administrator makes must
          name the account with <IC>?customer_id=</IC>; without it the answer is <IC>400 customer_required</IC>. A
          key, and a customer&rsquo;s own user, always act for their own account and the parameter is ignored.
        </Edge>
      </Section>

      <Section id="compatibility" title="If you are coming from another voice API">
        <P>
          The instruction documents use the element names many voice APIs share (<IC>&lt;Response&gt;</IC>,{' '}
          <IC>&lt;Say&gt;</IC>, <IC>&lt;Gather&gt;</IC>, <IC>&lt;Dial&gt;</IC> and so on) and the requests to your
          server use the familiar parameter names (<IC>CallSid</IC>, <IC>From</IC>, <IC>To</IC>,{' '}
          <IC>Digits</IC>). <B>This is not a drop-in replacement.</B> A document written for another platform will
          often run, but check it against the <DocLink to="instructions">Instructions</DocLink> page: only the
          attributes listed there are honoured, and the rest are ignored without an error. The differences that
          matter most:
        </P>
        <List
          items={[
            <>
              The REST API is JSON with snake_case fields, not form-encoded: <IC>from</IC>, <IC>to</IC>,{' '}
              <IC>url</IC>, <IC>status_callback</IC>. Lists use a cursor, not page numbers.
            </>,
            <>
              Signatures use <IC>X-Crag-Signature</IC>, a timestamped HMAC-SHA256 over the raw body. Another
              vendor&rsquo;s validation helper will not verify it.
            </>,
            <>
              <IC>&lt;Gather&gt;</IC> collects key presses only. There is no speech input.
            </>,
            <>
              <IC>&lt;Dial&gt;</IC> rings its targets one after another, not at the same time, and has no
              per-number <IC>url</IC> or status callback attributes.
            </>,
            <>
              Status callbacks are always sent with POST, in order per call, and are retried for about a day.
              There is no recording status callback URL of your own: the recording callback goes to the
              call&rsquo;s status callback URL.
            </>,
            <>
              A relative URL in a document is resolved against the <B>origin</B> of the document&rsquo;s URL, not
              its directory: <IC>action=&quot;menu&quot;</IC> in a document from{' '}
              <IC>https://example.com/ivr/start</IC> is requested at <IC>https://example.com/menu</IC>.
            </>,
            <>
              <IC>&lt;Say&gt;</IC> has one English voice. Other voice names are accepted and fall back to it; SSML
              tags are removed, not interpreted.
            </>,
          ]}
        />
      </Section>

      <Section id="not-supported" title="Not supported yet">
        <P>These are not available today. Documents and requests that ask for them behave as described.</P>
        <DataTable
          caption="Not supported yet"
          columns={['Feature', 'What happens today']}
          codeFirst={false}
          rows={[
            [
              <B key="f">Emergency calls</B>,
              <>
                911, 933, 988 and every N11 number are refused: <IC>422 emergency_not_supported</IC> from the API,
                and a refused <IC>&lt;Dial&gt;</IC> target in a document. This product must not be used to reach
                emergency services.
              </>,
            ],
            [
              <B key="f">Speech input</B>,
              <>
                <IC>&lt;Gather&gt;</IC> collects keypad digits only. <IC>input=&quot;speech&quot;</IC> and the
                speech attributes are ignored.
              </>,
            ],
            [
              <B key="f">Answering-machine detection</B>,
              <>
                There is no detection option on <IC>POST /v2/calls</IC> or <IC>&lt;Dial&gt;</IC>, and no{' '}
                <IC>AnsweredBy</IC> parameter. An unknown body field is refused with <IC>422</IC>.
              </>,
            ],
            [
              <B key="f">Two-way media streams</B>,
              <>
                <IC>&lt;Stream&gt;</IC> and <IC>&lt;Connect&gt;&lt;Stream&gt;</IC> send the call&rsquo;s audio to
                your WebSocket. Audio your service sends back is not played into the call.
              </>,
            ],
            [
              <B key="f">SIP dial with credentials</B>,
              <>
                <IC>&lt;Dial&gt;&lt;Sip&gt;</IC> is switched off by default and the target is refused (
                <IC>sip_dial_disabled</IC>). Where it is enabled, a <IC>username</IC> or <IC>password</IC>{' '}
                attribute is refused (<IC>sip_credentials_not_supported</IC>).
              </>,
            ],
            [
              <B key="f">Conference recording</B>,
              <>
                The <IC>record</IC> attribute of <IC>&lt;Conference&gt;</IC> is ignored.
              </>,
            ],
            [
              <B key="f">SDKs, a command-line tool, test credentials</B>,
              <>None are published. Call the API directly, as in the samples.</>,
            ],
            [
              <B key="f">Buying numbers through the API</B>,
              <>
                <IC>POST /v2/numbers</IC> attaches a number that is already assigned to your account. Numbers are
                requested in the portal.
              </>,
            ],
          ]}
        />
      </Section>
    </>
  );
}
