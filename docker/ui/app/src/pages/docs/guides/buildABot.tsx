/**
 * Build-a-Bot — product guide content (docs/BUILD_A_BOT_CONTRACT.md).
 *
 * PUBLIC copy: plain words, no vendor or model names, and nothing the
 * contract does not provide (no usage limits exist; transcripts are kept 90
 * days; collected details are always kept in the product).
 */

import { Bot } from 'lucide-react';
import type { ProductGuideData } from '../types';
import { GUIDE_ACCENTS } from './registry';
import { P, H3, IC, B, Callout } from '../components/text';
import { CodeBlock } from '../components/code';
import { NoteCards } from '../components/apiRefs';

const ACCENT = GUIDE_ACCENTS.buildABot;

export const buildABotGuide: ProductGuideData = {
  slug: 'build-a-bot',
  icon: Bot,
  eyebrow: 'Product Guide · Early access',
  title: 'Build-a-Bot',
  subtitle: 'Pick a ready-made phone bot, fill in a few blanks, and let it answer your calls.',
  accent: ACCENT,

  plainEnglish: (
    <>
      Build-a-Bot gives you a phone assistant that talks with your callers in real time. You start from a{' '}
      <B>mold</B>: a ready-made bot for a common job, such as a receptionist or an after-hours line. You answer a
      few plain questions about your business, pick a voice and a phone number, try it from your softphone, and
      switch it on. A bot can send callers to the right person, take down their details, take messages, reach
      whoever is on call, and place calls for you. Developers can build a fully custom bot as well.
    </>
  ),

  whoItsFor: [
    <>Businesses that want every call answered, during the day and after hours, without hiring for it.</>,
    <>Teams with an on-call rota who need urgent calls to reach the right person fast.</>,
    <>Operations teams that make the same short calls every day: confirmations, reminders, notices.</>,
    <>Developers who want a voice bot with their own instructions, routes and a completion webhook.</>,
  ],

  features: [
    {
      title: 'Receptionist',
      body: 'Greets callers, finds out what they need, sends them to the right person or department, and takes a message if nobody answers.',
    },
    {
      title: 'After hours',
      body: 'During your opening hours calls go straight to your daytime number, untouched. Outside them the bot answers, helps where it can, takes a message, and reaches an urgent contact when a caller says it is urgent.',
    },
    {
      title: 'On call',
      body: 'Takes the details of an incident, decides how urgent it is from your own rules, rings your on-call people in order until one answers, and records the incident whatever happens.',
    },
    {
      title: 'FAQ answerer',
      body: 'Answers from your own questions and answers only. When it does not know, it says so and offers a person or a message.',
    },
    {
      title: 'Operations Worker',
      body: 'Calls a list of contacts for a stated purpose (confirm, remind, notify, or get an answer), records each outcome, and honours anyone who asks not to be called again.',
    },
    {
      title: 'Custom bot (for developers)',
      body: 'Write your own instructions and greeting, define routes and the details to collect, set behaviour switches, and receive each result on your own webhook.',
    },
  ],

  howItWorks: (
    <>
      When a call reaches your bot&apos;s number, the bot greets the caller and holds a natural conversation,
      guided by your answers. It can only do what you set up: it sends callers only to the destinations you
      listed and asks only for the details you chose, so nothing a caller says can turn into a different
      destination. Pressing <B>0</B> at any time reaches your fallback destination when you have one. After the
      call, the conversation, its outcome and anything collected appear on the bot&apos;s page.
    </>
  ),

  gettingStarted: [
    { title: 'Pick a mold', body: 'Open Build-a-Bot and choose the ready-made bot closest to the job.' },
    {
      title: 'Fill in the blanks',
      body: 'Answer a few questions: your business name, opening hours, where calls should go, what to ask callers. Your work saves as you type.',
    },
    { title: 'Pick a voice and a number', body: 'Choose how your bot sounds and which of your numbers it answers. You can decide on the number later.' },
    {
      title: 'Try it',
      body: (
        <>
          Call your draft from a Granite softphone on your account with one click, or dial the short test code shown
          (it looks like <IC>*268</IC> followed by the bot&apos;s number). Tests use your latest changes and appear
          in Conversations marked as a test.
        </>
      ),
    },
    { title: 'Go live', body: 'Review what callers will experience and switch the bot on. Pause it or publish changes at any time.' },
  ],
  ctaLabel: 'Request access',

  developers: {
    summary: 'Custom bots, the REST routes, and the completion webhook payload.',
    endpoints: [
      { method: 'GET', path: '/api/v1/bots/molds', description: 'The ready-made molds and the questions each one asks.' },
      { method: 'POST', path: '/api/v1/bots', description: 'Create a bot from a mold, or a custom bot with mode "developer".' },
      { method: 'PUT', path: '/api/v1/bots/{id}', description: 'Save the draft: name, voice, answers or developer settings.' },
      { method: 'POST', path: '/api/v1/bots/{id}/validate', description: 'Check the draft without changing anything.' },
      { method: 'POST', path: '/api/v1/bots/{id}/publish', description: 'Publish the draft as a new version and go live when a number is bound.' },
      { method: 'GET', path: '/api/v1/bots/{id}/conversations', description: 'Conversations with outcome, mood and talk time.' },
      { method: 'GET', path: '/api/v1/bots/collections', description: 'Everything your bots collected.' },
      { method: 'POST', path: '/api/v1/bots/{id}/jobs', description: 'Queue outbound calls for an Operations Worker bot.' },
    ],
    body: () => (
      <>
        <H3>What happens to collected details</H3>
        <P>
          Everything a bot collects is saved in Build-a-Bot under <B>Collected details</B>, on the bot&apos;s page.
          A copy is also emailed to the platform administrators when email is set up; nothing depends on that email.
          Transcripts are kept for <B>90 days</B> and then removed; the conversation summary and the collected
          details stay. Call audio is never recorded.
        </P>

        <H3>Custom bots</H3>
        <P>
          A custom bot takes your own instructions (up to 8,000 characters) and greeting, up to 20 routes (an
          extension of yours or a phone number), up to 10 groups of details to collect, hand-off phrases, and two
          behaviour switches: confirm before transferring, and let callers interrupt. Your instructions always run
          inside a fixed safety layer.
        </P>

        <H3>Completion webhook</H3>
        <P>
          Set an <IC>https://</IC> completion webhook and each finished conversation is posted to it, signed with your
          existing webhook signing secret in the <IC>X-Revup-Signature</IC> header. The transcript is included only
          when you turn that on for the bot.
        </P>
        <CodeBlock
          label="completion webhook body"
          code={`{
  "bot_id": 12,
  "bot_version": 3,
  "direction": "inbound",
  "test": false,
  "caller": "+16175550111",
  "called": "+16175550100",
  "started_at": "2026-12-03T15:04:05Z",
  "ended_at": "2026-12-03T15:05:28Z",
  "talk_seconds": 83,
  "outcome": "routed",
  "routed_to": "sales",
  "route_result": "answered",
  "caller_mood": "neutral",
  "collections": [
    { "collect_id": "message", "fields": { "caller_name": "Dana" } }
  ]
}`}
        />

        <NoteCards
          accent={ACCENT}
          items={[
            { title: 'Fixed destinations', body: 'A bot can transfer only to the routes you defined. A caller cannot talk it into dialling anything else.' },
            { title: 'Test before you publish', body: 'The test code always runs your current draft, so you can try a change without touching the live version.' },
            { title: 'Usage', body: 'Conversations, talk time and outbound calls are measured per day and shown on the Usage tab.' },
          ]}
        />

        <Callout accent={ACCENT}>
          Build-a-Bot is switched on per account. Ask your Granite administrator to enable it for yours.
        </Callout>
      </>
    ),
  },
};
