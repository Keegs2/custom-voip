/**
 * Programmable Voice flows — the blocks in plain words: what each is called,
 * what it does in a sentence, its icon, the ways out of it and a one-line
 * summary of its settings. The one place a block type becomes words.
 */
import {
  CalendarClock,
  Grid3x3,
  Mic,
  Music,
  PhoneForwarded,
  PhoneIncoming,
  PhoneOff,
  Server,
  Timer,
  UserCheck,
  Volume2,
  type LucideIcon,
} from 'lucide-react';
import { fmt } from '../../../utils/format';
import type { PvFlowBlockType, PvFlowGraphNode } from '../../../types/pvFlow';
import { PV_FLOW_MENU_KEYS } from '../../../types/pvFlow';

export interface BlockWords {
  title: string;
  /** One sentence, shown on the palette and at the top of the settings. */
  blurb: string;
  icon: LucideIcon;
  /** A theme token, as a CSS value. */
  accent: string;
}

export const BLOCK_WORDS: Record<PvFlowBlockType, BlockWords> = {
  start: {
    title: 'Call starts',
    blurb: 'Every call begins here. Connect it to the first thing that should happen.',
    icon: PhoneIncoming,
    accent: 'var(--t-accent)',
  },
  say: { title: 'Speak a message', blurb: 'Reads your words to the caller in a computer voice.', icon: Volume2, accent: 'var(--t-accent)' },
  play: { title: 'Play audio', blurb: 'Plays a sound file from a web address.', icon: Music, accent: 'var(--t-violet)' },
  pause: { title: 'Pause', blurb: 'Waits in silence for a few seconds.', icon: Timer, accent: 'var(--t-neutral-solid)' },
  menu: {
    title: 'Ask for a key press',
    blurb: 'Speaks a question and waits for one key. Each key leads somewhere else.',
    icon: Grid3x3,
    accent: 'var(--t-violet)',
  },
  hours: {
    title: 'Business hours',
    blurb: 'Sends the call one way while you are open and another way while you are closed.',
    icon: CalendarClock,
    accent: 'var(--t-warn-solid)',
  },
  caller: {
    title: 'Caller is…',
    blurb: 'Sends the call one way for the numbers you list and another way for everyone else.',
    icon: UserCheck,
    accent: 'var(--t-warn-solid)',
  },
  forward: {
    title: 'Forward the call',
    blurb: 'Rings one or more phone numbers and connects the caller to whoever answers.',
    icon: PhoneForwarded,
    accent: 'var(--t-ok-solid)',
  },
  message: {
    title: 'Take a message',
    blurb: 'Plays a beep and records what the caller says.',
    icon: Mic,
    accent: 'var(--t-teal)',
  },
  handoff: {
    title: 'Hand off to my server',
    blurb: 'Passes the call to your own server, which decides everything from there.',
    icon: Server,
    accent: 'var(--t-cobalt)',
  },
  hangup: { title: 'Hang up', blurb: 'Ends the call.', icon: PhoneOff, accent: 'var(--t-danger-solid)' },
};

/** The blocks a person can add, in palette order. The start block is always there. */
export const PALETTE_BLOCKS: readonly PvFlowBlockType[] = ['say', 'play', 'pause', 'menu', 'hours', 'caller', 'forward', 'message', 'hangup'];
export const ADVANCED_BLOCKS: readonly PvFlowBlockType[] = ['handoff'];

/* ─── Ways out of a block ──────────────────────────────────────────────── */

export interface BlockExit {
  /** The F2 handle. */
  handle: string;
  /** Empty for the single plain "then" exit, which is drawn under the block. */
  label: string;
  /** A fallback exit (no key, anyone else, closed). */
  quiet?: boolean;
}

const MENU_KEY_ORDER: readonly string[] = PV_FLOW_MENU_KEYS;

/**
 * The exits of a block, in the order they are drawn. `menuKeys` are the keys
 * shown on a menu block (the canvas keeps that list; the saved graph only has
 * the ones that are connected).
 */
export function blockExits(type: PvFlowBlockType, menuKeys: readonly string[] = []): BlockExit[] {
  switch (type) {
    case 'start':
    case 'say':
    case 'play':
    case 'pause':
    case 'message':
      return [{ handle: 'next', label: '' }];
    case 'menu':
      return [
        ...MENU_KEY_ORDER.filter((key) => menuKeys.includes(key)).map((key) => ({ handle: key, label: `Caller presses ${key}` })),
        { handle: 'timeout', label: 'No key pressed', quiet: true },
        { handle: 'invalid', label: 'Any other key', quiet: true },
      ];
    case 'hours':
      return [
        { handle: 'open', label: 'Open' },
        { handle: 'closed', label: 'Closed', quiet: true },
      ];
    case 'caller':
      return [
        { handle: 'match', label: 'On the list' },
        { handle: 'other', label: 'Anyone else', quiet: true },
      ];
    case 'forward':
      return [{ handle: 'unanswered', label: 'If nobody answers', quiet: true }];
    case 'handoff':
    case 'hangup':
      return [];
  }
}

/* ─── One-line summaries ───────────────────────────────────────────────── */

function clip(text: string, length = 44): string {
  const flat = text.replace(/\s+/g, ' ').trim();
  return flat.length > length ? `${flat.slice(0, length - 1)}…` : flat;
}

function hostOf(url: string): string {
  try {
    return new URL(url).host;
  } catch {
    return clip(url, 36);
  }
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

const DAY_SHORT: Record<string, string> = { mon: 'Mon', tue: 'Tue', wed: 'Wed', thu: 'Thu', fri: 'Fri', sat: 'Sat', sun: 'Sun' };

/** `Mon–Fri`, `Sat, Sun`, `Every day`. */
export function daysWords(days: readonly string[]): string {
  const order = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
  const on = order.filter((day) => days.includes(day));
  if (on.length === 0) return 'No days';
  if (on.length === 7) return 'Every day';
  const first = order.indexOf(on[0]);
  const consecutive = on.every((day, index) => order.indexOf(day) === first + index);
  if (consecutive && on.length > 2) return `${DAY_SHORT[on[0]]}–${DAY_SHORT[on[on.length - 1]]}`;
  return on.map((day) => DAY_SHORT[day]).join(', ');
}

/** What a block is set to do, in a few words; says what is missing when it is not set up. */
export function blockSummary(node: PvFlowGraphNode): string {
  switch (node.type) {
    case 'start':
      return 'A call arrives, or a call you placed is answered';
    case 'say':
      return node.config.text === '' ? 'No message yet' : `“${clip(node.config.text)}”`;
    case 'play':
      return node.config.url === '' ? 'No audio file yet' : hostOf(node.config.url);
    case 'pause':
      return count(node.config.seconds, 'second', 'seconds');
    case 'menu':
      return node.config.prompt === '' ? 'No question yet' : `“${clip(node.config.prompt)}”`;
    case 'hours': {
      const [first, ...rest] = node.config.windows;
      if (first === undefined) return 'No opening hours yet';
      const more = rest.length === 0 ? '' : ` +${rest.length} more`;
      return `${daysWords(first.days)} ${first.start}–${first.end}${more}`;
    }
    case 'caller':
      return node.config.numbers.length === 0 ? 'No numbers yet' : count(node.config.numbers.length, 'number or prefix', 'numbers or prefixes');
    case 'forward': {
      const { numbers, ring } = node.config;
      if (numbers.length === 0) return 'No number to ring yet';
      if (numbers.length === 1) return fmt(numbers[0]) || numbers[0];
      return `${numbers.length} numbers, ${ring === 'all' ? 'all at once' : 'in order'}`;
    }
    case 'message':
      return `Up to ${count(node.config.max_seconds, 'second', 'seconds')}`;
    case 'handoff':
      return node.config.url === '' ? 'No address yet' : hostOf(node.config.url);
    case 'hangup':
      return 'The call ends';
  }
}

/** The name on a block: the one the person gave it, or what the block is. */
export function blockName(node: { type: PvFlowBlockType; label?: string }): string {
  return node.label !== undefined && node.label.trim() !== '' ? node.label : BLOCK_WORDS[node.type].title;
}
