/**
 * The canonical product-guide registry — one entry per CRAG product, derived
 * from PRODUCTS.md's "products at a glance" table. This is the single source of
 * truth shared by:
 *   - the /docs hub landing grid (order + pitch + best-for + accent),
 *   - the Sidebar "Documentation" nav group,
 *   - each guide page's cross-links.
 *
 * Pure data (no JSX) so it stays a plain module — icons are lucide *component
 * references*. Full guide CONTENT lives in the per-product modules alongside
 * this file (rcf.tsx, sipTrunking.tsx, …); Programmable Voice has its own set of
 * pages in ../programmable-voice/.
 */

import {
  PhoneForwarded,
  Webhook,
  Server,
  MessageCircle,
  Bot,
  Hash,
  Wallet,
  ShieldCheck,
} from 'lucide-react';
import type { GuideMeta } from '../types';

/** Per-product accent hues. Blue is the app default; each product gets a hue
 *  that echoes its Sidebar/product identity where one exists. */
export const GUIDE_ACCENTS = {
  rcf: 'var(--t-ok-solid)', // RCF green (matches the Sidebar RCF accent)
  programmableVoice: 'var(--t-violet)', // API purple
  sipTrunking: 'var(--t-warn-solid)', // trunk amber
  unifiedComms: 'var(--t-accent-line)', // comms sky
  buildABot: 'var(--t-teal)', // Build-a-Bot teal (its admin switch's accent)
  tollFree: 'var(--t-violet)', // toll-free pink
  billing: 'var(--t-teal)', // billing teal
  platform: 'var(--t-accent)', // app blue
} as const;

/**
 * Ordered guide metadata. Order mirrors PRODUCTS.md: the seven products, then
 * the cross-cutting Platform (quality / tooling / trust) guide last.
 */
export const GUIDES: GuideMeta[] = [
  {
    slug: 'rcf',
    icon: PhoneForwarded,
    title: 'Remote Call Forwarding',
    pitch: 'Point any phone number wherever you want, and change it instantly.',
    bestFor: 'Businesses that need numbers to always reach the right place.',
    accent: GUIDE_ACCENTS.rcf,
  },
  {
    slug: 'programmable-voice',
    icon: Webhook,
    title: 'Programmable Voice',
    pitch: 'Control calls with code — build phone apps and automations.',
    bestFor: 'Developers and product teams.',
    accent: GUIDE_ACCENTS.programmableVoice,
  },
  {
    slug: 'sip-trunking',
    icon: Server,
    title: 'SIP Trunking',
    pitch: 'Connect your existing phone system (PBX) to the world.',
    bestFor: 'Companies with an on-prem or cloud PBX.',
    accent: GUIDE_ACCENTS.sipTrunking,
  },
  {
    slug: 'unified-communications',
    icon: MessageCircle,
    title: 'GUCaaS',
    pitch: 'A full business phone system in your browser and apps.',
    bestFor: 'Teams that want calling, voicemail, chat, and meetings in one place.',
    accent: GUIDE_ACCENTS.unifiedComms,
  },
  {
    slug: 'build-a-bot',
    icon: Bot,
    title: 'Build-a-Bot',
    pitch: 'Pick a ready-made phone bot, fill in a few blanks, and let it answer your calls.',
    bestFor: 'Anyone who wants every call answered — plus developers building custom bots.',
    accent: GUIDE_ACCENTS.buildABot,
  },
  {
    slug: 'toll-free',
    icon: Hash,
    title: 'Toll-Free & Wholesale',
    pitch: '8XX numbers, bulk number management, and least-cost routing.',
    bestFor: 'High-volume and wholesale buyers.',
    accent: GUIDE_ACCENTS.tollFree,
  },
  {
    slug: 'billing',
    icon: Wallet,
    title: 'Billing & Payments',
    pitch: 'Prepaid balance with automatic top-ups — pay only for what you use.',
    bestFor: 'Every customer.',
    accent: GUIDE_ACCENTS.billing,
  },
  {
    slug: 'platform',
    icon: ShieldCheck,
    title: 'Quality, Tooling & Trust',
    pitch: 'Call analytics, self-service tracing, and the security & compliance foundation under every product.',
    bestFor: 'Everyone — the platform every CRAG account rides on.',
    accent: GUIDE_ACCENTS.platform,
  },
];
