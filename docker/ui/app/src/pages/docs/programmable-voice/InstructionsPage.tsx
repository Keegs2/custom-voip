/**
 * The instruction document: every instruction with the attributes the engine
 * honours and what it ignores. Written against `docs/PV_ENGINE.md` section 4
 * and `docker/freeswitch/scripts/handlers/api_voice.lua`.
 */

import type { ReactNode } from 'react';
import { P, IC, B } from '../components/text';
import { CodeBlock } from '../components/code';
import { Section, Sub, List, DataTable, DocLink, Edge } from './blocks';
import { FIRST_DOCUMENT } from './samples';

interface Instruction {
  id: string;
  tag: string;
  summary: ReactNode;
  attributes: [string, ReactNode][];
  notes: ReactNode[];
  ignored?: string;
}

const INSTRUCTIONS: Instruction[] = [
  {
    id: 'say',
    tag: '<Say>',
    summary: 'Speaks the text. Answers the call if it is not answered yet.',
    attributes: [
      ['voice', 'A voice name. One English voice is installed; any other name falls back to it.'],
      ['language', 'Accepted. It does not change the voice today.'],
      ['loop', 'Times to speak, 1 to 20. Default 1.'],
    ],
    notes: [
      'SSML tags are removed and the plain text is spoken; a <break> becomes a short pause.',
      <>
        Text that contains any of <IC>$ &#123; &#125; ` | [ ]</IC> is refused: the instruction is skipped and the
        document goes on.
      </>,
      <>
        Keys do not interrupt speech outside a <IC>&lt;Gather&gt;</IC>.
      </>,
    ],
  },
  {
    id: 'play',
    tag: '<Play>',
    summary: 'Plays an audio file from an absolute https URL. Answers the call.',
    attributes: [['loop', 'Times to play, 1 to 20. Default 1.']],
    notes: [
      'WAV and MP3 only, recognised by the content of the file, not its name or content type.',
      'The platform downloads the file first: at most 5 MiB, within 10 seconds, from a public https host. A copy is kept for 15 minutes, so a changed file at the same URL may not be heard at once.',
      'A file that cannot be fetched or is another format is skipped and the document goes on.',
    ],
    ignored: 'digits',
  },
  {
    id: 'pause',
    tag: '<Pause>',
    summary: 'Waits. Does not answer the call.',
    attributes: [['length', 'Seconds, 0 to 600. Default 1.']],
    notes: [],
  },
  {
    id: 'gather',
    tag: '<Gather>',
    summary: (
      <>
        Collects keypad digits while playing its nested <IC>&lt;Say&gt;</IC>, <IC>&lt;Play&gt;</IC> and{' '}
        <IC>&lt;Pause&gt;</IC>. Answers the call.
      </>
    ),
    attributes: [
      ['numDigits', 'Stop after this many digits, 1 to 128. Default: no fixed count (at most 128 digits).'],
      ['timeout', 'Seconds to wait for the first digit and between digits, 1 to 120. Default 5.'],
      ['finishOnKey', <>The key that ends input. Default <IC>#</IC>; <IC>&quot;&quot;</IC> for none. It is not part of <IC>Digits</IC>.</>],
      ['action', 'Where the digits are sent. Default: the URL of the current document.'],
      ['method', <><IC>POST</IC> (default) or <IC>GET</IC>.</>],
      ['actionOnEmptyResult', <><IC>true</IC> requests <IC>action</IC> even when nothing was pressed.</>],
    ],
    notes: [
      'Any key stops the prompt and counts as the first digit (barge-in).',
      <>
        With digits, <IC>action</IC> is requested with <IC>Digits</IC> and the document it returns replaces the
        current one. The instructions after <IC>&lt;Gather&gt;</IC> are not run.
      </>,
      <>
        With no input (and without <IC>actionOnEmptyResult</IC>) nothing is requested and the next instruction
        runs.
      </>,
    ],
    ignored: 'input, speechTimeout, hints, language, partialResultCallback and every other speech attribute',
  },
  {
    id: 'dial',
    tag: '<Dial>',
    summary: (
      <>
        Connects the call to another party: a phone number as its text or in <IC>&lt;Number&gt;</IC> children, or{' '}
        <IC>&lt;Client&gt;</IC>, <IC>&lt;Conference&gt;</IC>, <IC>&lt;Queue&gt;</IC>.
      </>
    ),
    attributes: [
      ['timeout', 'Seconds each target may ring, 1 to 600. Default 30.'],
      ['timeLimit', 'Longest the connected leg may last, in seconds, 1 to 14400. The balance may shorten it.'],
      ['callerId', 'The number to present. Honoured only when your account owns it; otherwise the call’s own Programmable Voice number is presented, without an error.'],
      ['hangupOnStar', <><IC>true</IC> lets the caller end the dialled leg with <IC>*</IC> and continue the document.</>],
      ['answerOnBridge', <><IC>true</IC> leaves an inbound caller ringing until the far end answers.</>],
      ['record', <>Any value except <IC>false</IC> and <IC>do-not-record</IC> records the call from the start of the dial. A value containing <IC>dual</IC> records two channels.</>],
      ['action', 'Requested when the dial ends. Without it, the next instruction runs.'],
      ['method', <><IC>POST</IC> (default) or <IC>GET</IC>.</>],
    ],
    notes: [
      <>
        Several targets ring <B>one after another</B>, in document order, until one answers. They do not ring at
        the same time.
      </>,
      <>
        Each leg is a call of its own (<IC>outbound-dial</IC>, with <IC>parent_call_sid</IC>), with its own
        timeline, price and place in the concurrent-call limit.
      </>,
      <>
        Before anything rings, each number must pass the destination rules and the balance must cover it. A
        refused target is skipped and recorded as a <IC>refused</IC> event; emergency and service numbers are
        always refused.
      </>,
      <>
        <IC>action</IC> receives <IC>DialCallStatus</IC> (<IC>completed</IC>, <IC>busy</IC>,{' '}
        <IC>no-answer</IC>, <IC>failed</IC> or <IC>canceled</IC>), <IC>DialCallDuration</IC> (seconds talked),{' '}
        <IC>DialCallSid</IC> (the last leg tried) and, when recorded, <IC>RecordingSid</IC> and{' '}
        <IC>RecordingDuration</IC>.
      </>,
      <>
        The caller hears ringback, or the far end&rsquo;s own early audio.
      </>,
      <>
        <IC>&lt;Client&gt;</IC> rings a softphone user of your own account. <IC>&lt;Sip&gt;</IC> is switched off
        (see <DocLink to="guide" anchor="not-supported">not supported yet</DocLink>).
      </>,
    ],
    ignored:
      'ringTone, trim, recordingStatusCallback, sequential, referUrl; on <Number>: url, method, sendDigits, statusCallback and its events',
  },
  {
    id: 'record',
    tag: '<Record>',
    summary: 'Records the caller, after a beep. Answers the call.',
    attributes: [
      ['maxLength', 'Longest recording in seconds, 1 to 3600. Default 3600.'],
      ['timeout', 'Seconds of silence that end the recording, 1 to 600. Default 5.'],
      ['finishOnKey', <>One key that ends the recording. Default <IC>#</IC>.</>],
      ['playBeep', <><IC>false</IC> skips the beep.</>],
      ['action', 'Requested when the recording ends. Default: the URL of the current document.'],
      ['method', <><IC>POST</IC> (default) or <IC>GET</IC>.</>],
    ],
    notes: [
      <>
        <IC>action</IC> receives <IC>RecordingSid</IC>, <IC>RecordingDuration</IC> (seconds) and{' '}
        <IC>Digits</IC> (the key that ended it, or empty), and the document it returns replaces the current one.
        Because the default <IC>action</IC> is the current document&rsquo;s URL, a document that does not set it
        is requested again after the recording: branch on <IC>RecordingSid</IC> to avoid a loop.
      </>,
      'An empty recording requests nothing; the next instruction runs.',
      'The recording is mono. If recording is not possible at that moment, the instruction is skipped with a refused event (recording_unavailable).',
    ],
    ignored: 'recordingStatusCallback, transcribe, transcribeCallback, trim',
  },
  {
    id: 'redirect',
    tag: '<Redirect>',
    summary: 'Fetches the URL in its text and runs that document instead of the rest of this one.',
    attributes: [['method', <><IC>POST</IC> (default) or <IC>GET</IC>.</>]],
    notes: [],
  },
  {
    id: 'reject',
    tag: '<Reject>',
    summary: 'Refuses an inbound call without answering it.',
    attributes: [['reason', <><IC>busy</IC> answers the caller with a busy signal (486). Anything else declines the call (603).</>]],
    notes: [
      <>
        It only rejects when it comes before any instruction that answers. On a call that is already answered, or
        on a call you placed, the call simply ends.
      </>,
    ],
  },
  {
    id: 'hangup',
    tag: '<Hangup>',
    summary: 'Ends the call.',
    attributes: [
      ['reason', <>Sets how the call is ended: <IC>completed</IC> (default), <IC>busy</IC>, <IC>rejected</IC> or <IC>no-answer</IC>.</>],
    ],
    notes: [],
  },
  {
    id: 'stream',
    tag: '<Stream>',
    summary: (
      <>
        Starts sending the call&rsquo;s audio to your WebSocket and moves on to the next instruction at once.
        Answers the call.
      </>
    ),
    attributes: [['url', <>A <IC>wss://</IC> URL on a public host.</>]],
    notes: [
      'One way only: audio flows from the call to your service. Nothing your service sends is played into the call.',
      'The audio is 16-bit linear PCM, mono, 8 kHz.',
      'The stream URL is never written to the timeline or a log, so it may carry a token.',
    ],
    ignored: 'name, track, statusCallback and <Parameter> children',
  },
  {
    id: 'connect',
    tag: '<Connect><Stream>',
    summary: (
      <>
        The same stream, but the document waits for as long as your WebSocket stays connected.
      </>
    ),
    attributes: [['url', <>On the <IC>&lt;Stream&gt;</IC> child: a <IC>wss://</IC> URL on a public host.</>]],
    notes: [
      'The instruction ends when your service does not accept the connection within 5 seconds, closes it, or the stream errors. The document then goes on with the next instruction; the call is never left open and silent.',
      'One way only, as above.',
    ],
  },
  {
    id: 'conference',
    tag: '<Conference>',
    summary: (
      <>
        Puts the caller in the room named by its text, alone or inside <IC>&lt;Dial&gt;</IC>. Rooms belong to your
        account. Answers the call.
      </>
    ),
    attributes: [
      ['muted', <><IC>true</IC> joins muted.</>],
      ['startConferenceOnEnter', <><IC>false</IC> makes this caller wait until a participant with <IC>endConferenceOnExit=&quot;true&quot;</IC> joins.</>],
      ['endConferenceOnExit', <><IC>true</IC> ends the conference for everyone when this caller leaves.</>],
      ['beep', <><IC>true</IC> (default), <IC>false</IC>, <IC>onEnter</IC> or <IC>onExit</IC>.</>],
      ['waitUrl', 'The URL of an audio file (WAV or MP3) played while waiting. It is not fetched as a document.'],
      ['maxParticipants', 'Up to 1000.'],
      ['video', 'Any value except false uses the video room profile.'],
    ],
    notes: ['The instruction lasts until the caller leaves the room; then the next instruction runs.'],
    ignored: 'record, statusCallback and its events, waitMethod, coach, region, trim',
  },
  {
    id: 'enqueue',
    tag: '<Enqueue> and <Leave>',
    summary: (
      <>
        <IC>&lt;Enqueue&gt;</IC> holds the caller in the queue named by its text until another call connects to
        them with <IC>&lt;Dial&gt;&lt;Queue&gt;</IC>. Answers the call.
      </>
    ),
    attributes: [
      ['waitUrl', 'The URL of an audio file played while waiting. It is hold music only: it is not fetched as a document and cannot run instructions.'],
      ['action', 'Requested when the caller leaves the queue.'],
      ['method', <><IC>POST</IC> (default) or <IC>GET</IC>.</>],
    ],
    notes: [
      <>
        <IC>action</IC> receives <IC>QueueResult</IC> (<IC>bridged</IC>, <IC>leave</IC> or <IC>hangup</IC>),{' '}
        <IC>QueueSid</IC> and <IC>QueueTime</IC> (seconds waited).
      </>,
      <>
        <IC>&lt;Dial&gt;&lt;Queue&gt;</IC> connects to the caller who has waited longest; its <IC>action</IC>{' '}
        receives <IC>DialCallStatus</IC> (<IC>completed</IC> or <IC>no-answer</IC>) and <IC>QueueSid</IC>.
      </>,
      <>
        <IC>&lt;Leave&gt;</IC> ends the document it is in. It cannot take a caller out of a queue from a wait
        document, because wait documents are not run.
      </>,
    ],
    ignored: 'waitUrlMethod, workflowSid',
  },
];

export function InstructionsPage() {
  return (
    <>
      <Section id="document" title="The document">
        <P>
          Your server answers each request with an XML document. The root element must be exactly{' '}
          <IC>&lt;Response&gt;</IC>; its children are run in order. Element and attribute names are
          case-sensitive.
        </P>
        <CodeBlock label="xml" code={FIRST_DOCUMENT} />
        <List
          items={[
            <>
              Answer with status 2xx. The content type is not checked. A document larger than 64 KiB, malformed
              XML or another root element counts as a failed fetch.
            </>,
            <>
              <B>An inbound call is answered by the first instruction that needs audio</B>, not when it arrives.
              Until then the caller hears ringing, so <IC>&lt;Reject&gt;</IC> can really reject and{' '}
              <IC>&lt;Pause&gt;</IC> does not start billing.
            </>,
            <>
              When the last instruction has run, the call ends.
            </>,
            <>
              An element the engine does not know is skipped and the document goes on. Its timeline entry has the
              result <IC>unknown_instruction</IC>.
            </>,
            <>
              An attribute that is not listed below is ignored without an error.
            </>,
            <>
              A call may run at most 10 follow-on documents (each <IC>action</IC> or{' '}
              <IC>&lt;Redirect&gt;</IC> is one) and 1000 instructions. Beyond that it is ended.
            </>,
          ]}
        />
        <Sub id="urls">URLs in a document</Sub>
        <List
          items={[
            <>
              <IC>action</IC>, <IC>&lt;Redirect&gt;</IC> and <IC>waitUrl</IC> may be absolute or relative. A
              relative URL is resolved against the <B>origin</B> of the current document&rsquo;s URL, whatever its
              path: from <IC>https://example.com/ivr/start</IC>, both <IC>menu</IC> and <IC>/menu</IC> mean{' '}
              <IC>https://example.com/menu</IC>.
            </>,
            <>
              The URL in <IC>&lt;Play&gt;</IC> and the stream <IC>url</IC> must be absolute.
            </>,
            <>
              Every URL is held to the same rule as your voice URL: https (wss for streams), a public host, no
              user name or password in the URL, no redirects. A URL that breaks it is recorded as a{' '}
              <IC>refused</IC> event (<IC>url_not_allowed</IC>).
            </>,
            <>
              When a follow-on document cannot be fetched (after the fallback URL was tried), the call ends.
            </>,
          ]}
        />
        <Edge>
          The timeline of a call (<IC>GET /v2/calls/&#123;call_sid&#125;/events</IC>, or the call page in the
          portal) shows each instruction as it ran, with its result, and each request to your server with its
          status code and timing. It is the fastest way to see why a document did not do what you expected.
        </Edge>
      </Section>

      {INSTRUCTIONS.map((instruction) => (
        <Section key={instruction.id} id={instruction.id} title={instruction.tag}>
          <P>{instruction.summary}</P>
          {instruction.attributes.length > 0 && (
            <DataTable
              caption={`${instruction.tag} attributes`}
              columns={['Attribute', 'Honoured as']}
              rows={instruction.attributes}
            />
          )}
          {instruction.notes.length > 0 && <List items={instruction.notes} />}
          {instruction.ignored && (
            <P>
              <B>Ignored:</B> {instruction.ignored}.
            </P>
          )}
        </Section>
      ))}
    </>
  );
}
