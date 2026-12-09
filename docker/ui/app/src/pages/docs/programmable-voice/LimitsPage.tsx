/**
 * Limits, what failing closed means for a developer, and pricing as the
 * account shows it. Written against `pv/limits.py`, `pv/calls.py`,
 * `pv/policy.py`, `docs/PV_ENGINE.md` and the rating functions of
 * `docker/postgres/init/50_pv_delivery.sql` (`pv_rate_call`,
 * `pv_max_call_seconds`).
 */

import { P, IC, B } from '../components/text';
import { Section, Sub, List, DataTable, DocLink, Edge, Warning } from './blocks';

export function LimitsPage() {
  return (
    <>
      <Section id="rate-limits" title="Rate and call limits">
        <P>
          Your own figures are in <IC>GET /v2/account</IC> under <IC>limits</IC>.
        </P>
        <DataTable
          caption="Rate and call limits"
          columns={['Limit', 'Value', 'When it is reached']}
          codeFirst={false}
          rows={[
            [
              <B key="l">Requests</B>,
              'By default 600 a minute for each API key (and for each portal user). The count restarts at the top of every clock minute.',
              <>
                <IC>429 rate_limited</IC> with <IC>Retry-After</IC>. Every response shows{' '}
                <IC>X-RateLimit-Limit</IC> and <IC>X-RateLimit-Remaining</IC>.
              </>,
            ],
            [
              <B key="l">Calls placed per second</B>,
              <>
                <IC>limits.calls_per_second</IC>, set by the account&rsquo;s plan.
              </>,
              <>
                <IC>429 call_rate_limited</IC>, <IC>Retry-After: 1</IC>
              </>,
            ],
            [
              <B key="l">Calls placed per minute</B>,
              <>
                <IC>limits.calls_per_minute</IC>
              </>,
              <>
                <IC>429 call_rate_limited</IC> with <IC>Retry-After</IC>
              </>,
            ],
            [
              <B key="l">Concurrent calls</B>,
              <>
                <IC>limits.concurrent_calls</IC>. Every live leg counts: inbound calls, calls you placed (from the
                moment they are queued) and <IC>&lt;Dial&gt;</IC> legs.
              </>,
              <>
                <IC>POST /v2/calls</IC> answers <IC>429 concurrency_limit_reached</IC>. An inbound caller hears
                busy. A <IC>&lt;Dial&gt;</IC> target is not rung.
              </>,
            ],
            [
              <B key="l">Call duration</B>,
              <>
                At most 4 hours (<IC>limits.max_call_seconds</IC>), shortened by <IC>time_limit</IC> or{' '}
                <IC>timeLimit</IC> and by what the balance can pay for.
              </>,
              <>
                The call is ended. Its <IC>hangup_cause</IC> is <IC>ALLOTTED_TIMEOUT</IC> and the{' '}
                <IC>call.completed</IC> event has <IC>ended_by: limit</IC>.
              </>,
            ],
            [
              <B key="l">Time in the queue</B>,
              'A placed call that has not started within 60 seconds.',
              <>
                The call ends <IC>failed</IC>; it is never placed late.
              </>,
            ],
          ]}
        />
        <Edge>
          A rate-limit rejection does not use up an <IC>Idempotency-Key</IC>: retry the same request with the same
          key after <IC>Retry-After</IC>.
        </Edge>

        <Sub id="destinations">Where calls may go</Sub>
        <List
          items={[
            'Numbers in the United States and Canada: allowed.',
            <>
              Every other country, and the area codes of the North American plan outside the United States and
              Canada (for example much of the Caribbean): only when international calling is enabled for the
              account (<IC>features.international_calling</IC>). Otherwise{' '}
              <IC>422 destination_not_allowed</IC>.
            </>,
            'Premium-rate numbers (area code 900, exchange 976): never.',
            <>
              Emergency and service numbers (911, 933, 988, every N11): never (
              <IC>422 emergency_not_supported</IC>).
            </>,
          ]}
        />
        <P>The same rules apply to every number in a <IC>&lt;Dial&gt;</IC>.</P>

        <Sub id="sizes">Sizes and counts</Sub>
        <DataTable
          caption="Sizes and counts"
          columns={['What', 'Limit']}
          codeFirst={false}
          rows={[
            ['API request body', '256 KiB'],
            ['A URL you supply', '2048 characters'],
            ['Instruction document', '64 KiB'],
            ['Time to answer an instruction request', '3 seconds per attempt'],
            ['Time to answer a callback', '5 seconds per attempt'],
            ['Follow-on documents in one call', '10'],
            ['Instructions in one call', '1000'],
            [<>Audio file for <IC>&lt;Play&gt;</IC></>, '5 MiB, downloaded within 10 seconds'],
            ['One recording', '1 hour'],
            ['Ring time of a placed call', '5 to 120 seconds (default 60)'],
            [<>Ring time of a <IC>&lt;Dial&gt;</IC> target</>, '1 to 600 seconds (default 30)'],
            ['Rows in one list page', '200 (default 50)'],
            ['Active API keys', '50'],
            ['Active signing secrets', '2'],
            ['How long an Idempotency-Key is kept', '24 hours'],
            ['Callback attempts', '8, over about 25 hours'],
            ['Recording media link', '120 seconds'],
            ['Usage period in one request', '366 days'],
          ]}
        />
      </Section>

      <Section id="fail-closed" title="Limits fail closed">
        <P>
          A limit that cannot be checked is treated as reached. When the platform cannot read its counters or
          your balance, it refuses instead of letting the request or the call through unchecked. This protects
          you from runaway spend; the price is that a fault on our side shows up as refusals.
        </P>
        <DataTable
          caption="What failing closed looks like"
          columns={['If this cannot be read', 'You see']}
          codeFirst={false}
          rows={[
            [
              'The request and call-rate counters (the platform’s counter store is down or slow)',
              <>
                <B>Every</B> <IC>/v2</IC> request, reads included, answers <IC>503 limits_unavailable</IC>. Nothing
                is done.
              </>,
            ],
            [
              'The balance or the concurrent-call counter, when an inbound call arrives',
              <>
                The call is refused before your server is asked (the caller&rsquo;s network gets a 503). The call
                shows a <IC>refused</IC> event with <IC>limits_unavailable</IC>.
              </>,
            ],
            [
              <>The balance or the counter, for a <IC>&lt;Dial&gt;</IC> target</>,
              <>
                The target is not rung; a <IC>refused</IC> event is recorded and the dial result is{' '}
                <IC>failed</IC>.
              </>,
            ],
            [
              'The signing secrets, before a request to your server',
              <>
                The request is not sent (the <IC>fetch</IC> event has the error <IC>signing_unavailable</IC>),
                rather than sent unsigned.
              </>,
            ],
          ]}
        />
        <P>What to do in your code:</P>
        <List
          items={[
            <>
              Treat <IC>503 limits_unavailable</IC> as &ldquo;not done, try again&rdquo;: retry with backoff. It
              is safe to keep the same <IC>Idempotency-Key</IC>; a 503 releases it.
            </>,
            <>
              Do not read a <IC>503</IC> as an outage of your account or a problem with your request. It is never
              charged and never places a call.
            </>,
            <>
              Zero is a real limit too: an account whose concurrent-call limit is 0 cannot place or receive calls
              until it is set.
            </>,
          ]}
        />
      </Section>

      <Section id="pricing" title="Pricing">
        <P>
          The API shows what each call cost you. It does not return your rates; ask your account team for them.
        </P>
        <DataTable
          caption="Where prices appear"
          columns={['Field', 'Where', 'Meaning']}
          rows={[
            ['price', 'the call', <>What this leg cost, as a decimal string. <IC>null</IC> until the call has been priced, which happens shortly after it ends.</>],
            ['price_unit', 'the call', <><IC>USD</IC></>],
            ['billed_seconds', 'the call', 'The seconds charged.'],
            ['pricing.per_call_fee', 'GET /v2/account', 'The fee for each call you place.'],
            ['balance.available', 'GET /v2/account', 'Balance plus credit limit.'],
            ['amount', 'GET /v2/usage', <>The sum of <IC>price</IC> per day and for the period.</>],
          ]}
        />

        <Sub id="how-priced">How a call is priced</Sub>
        <List
          items={[
            <>
              <B>Each leg is priced on its own.</B> An inbound call whose document dials a number is two calls,
              each with its own <IC>price</IC>: the inbound leg at your inbound rate, the{' '}
              <IC>&lt;Dial&gt;</IC> leg at your outbound rate for its destination. Both run for as long as they
              are connected.
            </>,
            <>
              <B>Duration is talk time</B>: from the moment the leg is answered to its end (
              <IC>duration_seconds</IC>). Ringing is not charged. It is rounded <B>up</B> to the billing increment
              of the rate, and never less than the rate&rsquo;s minimum; the result is{' '}
              <IC>billed_seconds</IC>.
            </>,
            <>
              <B>An answered leg costs</B> the rate&rsquo;s connection fee, if it has one, plus{' '}
              <IC>billed_seconds</IC> at the per-minute rate.
            </>,
            <>
              <B>The per-call fee</B> (<IC>pricing.per_call_fee</IC>) is added to each call you place with{' '}
              <IC>POST /v2/calls</IC> once it has gone out to the network, <B>whether or not it is answered</B>.
              It is not charged on inbound calls or on <IC>&lt;Dial&gt;</IC> legs.
            </>,
            <>
              An unanswered inbound or <IC>&lt;Dial&gt;</IC> leg has a price of zero. A placed call that never
              left the platform (it failed or was canceled while still queued) is not charged and its{' '}
              <IC>price</IC> stays <IC>null</IC>.
            </>,
            <>
              The price is taken from your balance when the call is priced, once per call.
            </>,
          ]}
        />

        <Sub id="balance">Balance protection</Sub>
        <List
          items={[
            <>
              Before a call is placed, the balance must cover the per-call fee and the shortest billable call to
              that destination, or the answer is <IC>402 insufficient_balance</IC>.
            </>,
            <>
              When a call starts, the longest it may last is worked out from the balance at that moment (
              <IC>max_duration_seconds</IC> on a call you placed). The call is ended when it gets there. The same
              applies to inbound calls and <IC>&lt;Dial&gt;</IC> legs.
            </>,
            <>
              An inbound call is declined when the balance cannot pay for it.
            </>,
          ]}
        />
        <Edge>
          A destination with <B>no rate</B> on your account cannot be priced, so calls to it are refused with{' '}
          <IC>402 insufficient_balance</IC> even when the balance is healthy. If a leg without a rate is answered
          anyway, it is not charged at a made-up rate: its <IC>price</IC> stays <IC>null</IC> and its timeline
          gets an <IC>unrated</IC> event.
        </Edge>
      </Section>

      <Section id="emergency" title="Emergency calls">
        <Warning title="Not offered.">
          Programmable Voice cannot call 911 or any other emergency or service number, and no setting changes
          that. <IC>features.emergency_calling</IC> is always <IC>false</IC>. If your application is used by
          people who may need emergency services, give them another way to reach them. See{' '}
          <DocLink to="guide" anchor="not-supported">
            not supported yet
          </DocLink>
          .
        </Warning>
      </Section>
    </>
  );
}
