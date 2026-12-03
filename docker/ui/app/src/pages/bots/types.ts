/**
 * Build-a-Bot — UI-only types (server shapes live in src/types/bots.ts).
 */
import type { BotAnswers, DeveloperConfig } from '../../types/bots';

/** The builder's working copy — exactly what `PUT /bots/{id}` accepts. */
export interface DraftState {
  name: string;
  voice: string;
  answers: BotAnswers;
  developer: DeveloperConfig | null;
  include_transcript: boolean;
}

/** The builder's six stops, in order. */
export type BuilderStepId = 'mold' | 'blanks' | 'voice' | 'number' | 'try' | 'live';

export const BUILDER_STEPS: readonly BuilderStepId[] = ['mold', 'blanks', 'voice', 'number', 'try', 'live'];

export function isBuilderStep(v: string | null): v is BuilderStepId {
  return v !== null && (BUILDER_STEPS as readonly string[]).includes(v);
}

/** The parts of the developer "Set it up" step. */
export type DeveloperPartId = 'instructions' | 'routes' | 'collect' | 'behaviour';

export const DEVELOPER_PARTS: readonly { id: DeveloperPartId; title: string; keys: readonly string[] }[] = [
  { id: 'instructions', title: 'Instructions and greeting', keys: ['instructions', 'greeting'] },
  { id: 'routes', title: 'Routes', keys: ['routes'] },
  { id: 'collect', title: 'Details to collect', keys: ['collect'] },
  {
    id: 'behaviour',
    title: 'Behaviour and webhook',
    keys: ['confirm_before_routing', 'allow_interrupt', 'hand_off_phrases', 'temperature', 'completion_webhook_url'],
  },
];

/** Context every field editor may need, passed down unchanged. */
export interface FieldContext {
  /** The bot's customer (directory lookups). */
  customerId: number;
  mode: 'guided' | 'developer';
  /** Unique prefix for element ids. */
  idPrefix: string;
  readOnly: boolean;
}
