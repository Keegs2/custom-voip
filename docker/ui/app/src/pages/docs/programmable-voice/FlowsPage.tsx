/**
 * Programmable Voice: Flows. What a flow is, each block in a sentence, how to
 * test, publish and attach one, how versions work, and how forwarded calls,
 * recordings and emergency numbers behave. Written to
 * docs/PV_FLOWS_CONTRACT.md (F1 decisions, F2 blocks and their behaviour).
 */

import { P, B } from '../components/text';
import { Section, Sub, List, Steps, DataTable, DocLink, Warning, Edge } from './blocks';

const BLOCKS: [string, string][] = [
  ['Call starts', 'Where every call begins. There is exactly one, and it cannot be removed.'],
  ['Speak a message', 'Reads your words to the caller in a computer voice. Up to 1,000 characters.'],
  ['Play audio', 'Plays a sound file from a public web address that starts with https://.'],
  ['Pause', 'Waits in silence, from 1 to 30 seconds.'],
  [
    'Ask for a key press',
    'Speaks a question and waits for one key (0 to 9, * or #). Each key you connect leads somewhere else. It has two more ways out: no key pressed in time, and any other key.',
  ],
  [
    'Business hours',
    'Sends the call one way during the hours you set, in the time zone you choose, and another way at any other time. It is checked at the moment the call reaches the block.',
  ],
  [
    'Caller is…',
    'Sends the call one way when the other party’s number is on your list, and another way for everyone else. The list holds full numbers or the start of one, such as +1617.',
  ],
  [
    'Forward the call',
    'Rings up to 10 phone numbers, all at once or in order, and connects the caller to whoever answers. It has one way out: nobody answered.',
  ],
  ['Take a message', 'Speaks an optional prompt, plays a beep and records the caller, then carries on to the next block.'],
  ['Hang up', 'Ends the call.'],
  [
    'Hand off to my server (advanced)',
    'Passes the call to your own server at a public https address. From then on your server decides everything; the call does not come back to the flow.',
  ],
];

export function FlowsPage() {
  return (
    <>
      <Warning title="No emergency calls.">
        A flow cannot dial 911 or any other emergency or service number (933, 988, and every N11 number such as 211,
        311, 411, 511, 611, 711 and 811). Such a number is refused when you save the flow, and is never dialled. Do
        not use a flow to reach emergency services.
      </Warning>

      <Section id="what" title="What a flow is">
        <P>
          A flow is a picture of what happens on a call: blocks joined by lines. A call starts at <B>Call starts</B>{' '}
          and follows the lines from block to block: speak a message, ask the caller to press a key, check your
          business hours, forward the call, take a message. You build it in the portal, under Programmable Voice, on
          the <B>Flows</B> tab. You need no server and no code.
        </P>
        <P>
          One flow can answer many numbers, and you can also place a call that runs a flow. If you would rather write
          software, a number can ask your own server instead, as the <DocLink to="guide">Guide</DocLink> describes;
          each number uses one or the other.
        </P>
        <List
          items={[
            <>An account can hold up to 50 flows, and a flow up to 100 blocks.</>,
            <>
              Text you type (messages, names) cannot contain these characters: <B>$ {'{'} {'}'} \ ` | [ ] &lt; &gt;</B>
            </>,
            <>A way out of a block that is not connected to anything ends the call, except where a block says otherwise below.</>,
          ]}
        />
      </Section>

      <Section id="blocks" title="The blocks">
        <DataTable caption="The blocks a flow is made of" columns={['Block', 'What it does']} rows={BLOCKS} codeFirst={false} />

        <Sub id="menu">Ask for a key press, in detail</Sub>
        <List
          items={[
            <>The caller presses one key. They can press it while the question is still being spoken.</>,
            <>A key you connected follows its line. A key you did not connect counts as &ldquo;any other key&rdquo;.</>,
            <>
              When no key is pressed in time and <B>No key pressed</B> is not connected, or another key is pressed
              and <B>Any other key</B> is not connected, the question is asked again. After the number of repeats you
              set (0 to 5), the call ends.
            </>,
            <>* and # are ordinary keys here.</>,
          ]}
        />

        <Sub id="message">Take a message, in detail</Sub>
        <P>
          The caller hears your prompt (if you wrote one), then a beep. Recording stops when they press #, hang up,
          stay silent for five seconds, or reach the longest message you allow (5 to 600 seconds). The message is
          saved as a recording, and the flow carries on to the next block. Messages appear in the portal under{' '}
          <B>Recordings</B>.
        </P>
      </Section>

      <Section id="forward" title="How forwarded calls behave">
        <List
          items={[
            <>
              <B>Billing.</B> A forwarded call is billed as a call your account places: the call to each number that
              is rung is a call of its own, with its own price, listed on the Calls tab under the call that forwarded
              it. See <DocLink to="limits">Limits and pricing</DocLink>.
            </>,
            <>
              <B>Ringing.</B> &ldquo;Ring all at once&rdquo; rings every number together; the first to answer gets the
              call and the others stop ringing. &ldquo;Ring in order&rdquo; tries each in turn. You set how long to
              ring, from 5 to 120 seconds.
            </>,
            <>
              <B>Caller ID.</B> The person you forward to sees either one of your own numbers, which you pick, or the
              number of yours that the call is on.
            </>,
            <>
              <B>After the call.</B> When the person who answered hangs up, the flow ends. When nobody answers, the
              line is busy or the call cannot be completed, the call carries on from <B>If nobody answers</B>:
              connect it to Take a message, for example.
            </>,
            <>
              <B>Where you can forward.</B> The same rules apply as for any call your account places. A number the
              account may not call is reported when you save the flow.
            </>,
          ]}
        />
        <Sub id="recording">Recording a forwarded call</Sub>
        <P>
          Tick <B>Record this call</B> on the block to record the forwarded conversation. With{' '}
          <B>Tell the caller the call may be recorded</B> on, which it is unless you turn it off, the caller hears
          &ldquo;This call may be recorded.&rdquo; before anything rings. The recording appears under Recordings when
          the call ends.
        </P>
        <Edge>
          Whether you must tell people a call is recorded depends on where you and they are. Leave the announcement
          on unless you tell callers another way.
        </Edge>
      </Section>

      <Section id="test" title="Test, publish and attach">
        <Steps
          items={[
            <>
              <B>Build.</B> On the Flows tab, make a flow (start blank or from a template) and connect its blocks.
              The builder saves your work by itself as a draft and lists anything that needs fixing under Checks.
            </>,
            <>
              <B>Test.</B> Choose <B>Call my phone with this flow</B>. Your phone rings, and when you answer, the
              draft runs exactly as it is on the canvas. Callers to your numbers are not affected. The call is charged
              like any other, and its page shows every step.
            </>,
            <>
              <B>Publish.</B> Publishing checks the flow and makes it live. If something must be fixed first, it is
              listed with the block it is on.
            </>,
            <>
              <B>Attach.</B> On the Numbers tab, attach a number (or edit one) and choose <B>A flow I built</B>. Only
              published flows can be chosen. From the next call on, calls to that number follow the flow.
            </>,
          ]}
        />
        <P>
          You can also place a call that runs a published flow: on the Overview tab, under Make your first call,
          choose <B>Use a flow I built</B>.
        </P>
      </Section>

      <Section id="versions" title="How versions work">
        <List
          items={[
            <>
              A flow has one <B>draft</B>, which is what you edit, and the <B>versions</B> you published. Editing the
              draft changes nothing for callers; the builder shows &ldquo;Unpublished changes&rdquo; until you publish.
            </>,
            <>Each publish makes a new version and makes it the live one. A published version never changes.</>,
            <>
              A number follows the flow&rsquo;s live version, so publishing takes effect on the next call. A call
              that is already under way finishes on the version it started with.
            </>,
            <>
              <B>Version history</B> in the builder lists every version. Restoring one copies it into your draft;
              nothing is live until you publish again.
            </>,
            <>A flow that a number uses cannot be deleted. Choose something else for the number first.</>,
          ]}
        />
      </Section>
    </>
  );
}
