/**
 * Build-a-Bot — every server shape the UI reads or writes, in ONE file.
 *
 * Source of truth: docs/BUILD_A_BOT_CONTRACT.md, Part 1 (B1–B8). The API is
 * built in parallel from the same text, so anything the contract leaves open
 * is marked "ASSUMED" here and normalised in `src/api/bots.ts`; a later
 * adjustment touches only these two files.
 */

/* ─── B1 / B4 — product status ─────────────────────────────────────────── */

/** `GET /bots/status` — never 404/500 for a signed-in user. */
export interface BotsStatus {
  /** `BOTS_ENABLED` on the platform. */
  product_enabled: boolean;
  /** This account may use Build-a-Bot (`customers.bots_enabled`, admins exempt). */
  entitled: boolean;
  /** False for `readonly` users. */
  can_write: boolean;
  /** The call engine is up (test and live calls can run). */
  engine_ready: boolean;
  /** Email copies of collected details can be sent. */
  email_configured: boolean;
}

/* ─── B2 — the mold registry ───────────────────────────────────────────── */

export type MoldId = 'receptionist' | 'after_hours' | 'on_call' | 'faq' | 'operations_worker';

/** The developer (custom) mode's mold id (B3 "developer"). */
export const CUSTOM_MOLD_ID = 'custom';

export type BotDirection = 'inbound' | 'outbound';

export type MoldCapability = 'route' | 'collect' | 'end';

export type MoldFieldType =
  | 'text'
  | 'long_text'
  | 'phone'
  | 'email'
  | 'choice'
  | 'yes_no'
  | 'time_zone'
  | 'hours'
  | 'holidays'
  | 'routes'
  | 'faq_list'
  | 'collect_fields'
  | 'on_call_roster'
  | 'list';

export interface MoldFieldOption {
  value: string;
  label: string;
}

/** One field of a mold step. The UI renders every field from this alone. */
export interface MoldField {
  id: string;
  label: string;
  help: string | null;
  type: MoldFieldType;
  required: boolean;
  max_length: number | null;
  default: AnswerValue | null;
  /** `choice` only. */
  options: MoldFieldOption[] | null;
  /** `list` only — the definition of one item. */
  item: MoldField | null;
  min_items: number | null;
  max_items: number | null;
}

export interface MoldStep {
  id: string;
  title: string;
  fields: MoldField[];
}

export interface SampleLine {
  speaker: 'caller' | 'bot';
  text: string;
}

export interface Mold {
  /** One of `MoldId`; typed `string` so an unknown future mold still renders. */
  id: string;
  name: string;
  tagline: string;
  description: string;
  direction: BotDirection;
  default_voice: string;
  capabilities: MoldCapability[];
  steps: MoldStep[];
  sample_dialogue: SampleLine[];
}

/** `GET /bots/voices` — the 30 voices of the live voice service. */
export interface Voice {
  id: string;
  name: string;
  /** e.g. "female" / "male"; free text so an unknown value still groups. */
  gender: string;
  /** One word, e.g. "Firm", "Bright". */
  character: string;
  recommended: boolean;
}

/* ─── B3 — shared value shapes ─────────────────────────────────────────── */

export type RouteKind = 'extension' | 'number';

export interface BotRoute {
  /** `[a-z0-9_]{1,24}`, unique in the bot. */
  id: string;
  label: string;
  kind: RouteKind;
  /** An extension ("101") or an E.164 number. */
  target: string;
  ring_seconds: number;
}

export type CollectFieldType =
  | 'text'
  | 'phone'
  | 'email'
  | 'date'
  | 'time'
  | 'number'
  | 'choice'
  | 'yes_no';

export interface CollectField {
  id: string;
  label: string;
  type: CollectFieldType;
  required: boolean;
  /** `choice` only; null otherwise. */
  choices: string[] | null;
}

/** 1 = Monday … 7 = Sunday. */
export type IsoDay = 1 | 2 | 3 | 4 | 5 | 6 | 7;

export interface WeeklyHours {
  day: IsoDay;
  /** "HH:MM" 24 h. */
  open: string;
  close: string;
}

export interface HoursValue {
  time_zone: string;
  weekly: WeeklyHours[];
  /** "YYYY-MM-DD". */
  holidays: string[];
}

export interface OnCallTier {
  label: string;
  route_ids: string[];
  ring_seconds: number;
}

export interface OnCallShift {
  days: IsoDay[];
  start: string;
  end: string;
  /** One list of route ids per tier position. */
  tier_route_ids: string[][];
}

export interface OnCallRoster {
  time_zone: string;
  tiers: OnCallTier[];
  shifts: OnCallShift[];
}

export interface FaqEntry {
  question: string;
  answer: string;
}

/** Every value an answer (or a nested list item) may hold. */
export type AnswerValue =
  | string
  | number
  | boolean
  | null
  | string[]
  | HoursValue
  | BotRoute[]
  | FaqEntry[]
  | CollectField[]
  | OnCallRoster
  | AnswerValue[];

/** Guided answers, keyed by mold field id. */
export type BotAnswers = Record<string, AnswerValue>;

export interface CollectGroup {
  id: string;
  label: string;
  fields: CollectField[];
}

/** Developer (custom) mode configuration. */
export interface DeveloperConfig {
  instructions: string;
  greeting: string;
  routes: BotRoute[];
  collect: CollectGroup[];
  confirm_before_routing: boolean;
  allow_interrupt: boolean;
  hand_off_phrases: string[];
  temperature: number | null;
  completion_webhook_url: string | null;
}

/* ─── B3 — the bot record ──────────────────────────────────────────────── */

export type BotMode = 'guided' | 'developer';
export type BotStatus = 'draft' | 'live' | 'paused';

export interface Bot {
  id: number;
  customer_id: number;
  name: string;
  /** A `MoldId`, or `custom` for developer mode. */
  mold: string;
  mode: BotMode;
  status: BotStatus;
  voice: string;
  language: string;
  answers: BotAnswers;
  developer: DeveloperConfig | null;
  /** E.164 or null. */
  number: string | null;
  published_version: number | null;
  has_unpublished_changes: boolean;
  /** ASSUMED returned on the record (PUT accepts it; B3 does not list it). */
  include_transcript?: boolean;
  created_at: string;
  updated_at: string;
}

/** `GET /bots` items — B3 without `answers` / `developer`, plus the last 7 days. */
export interface BotListItem extends Omit<Bot, 'answers' | 'developer'> {
  last_7_days: { conversations: number; talk_seconds: number };
}

export interface BotCreate {
  customer_id?: number;
  name: string;
  mold: string;
  mode: BotMode;
}

/** `PUT /bots/{id}` — every key optional. */
export interface BotUpdate {
  name?: string;
  voice?: string;
  answers?: BotAnswers;
  developer?: DeveloperConfig | null;
  include_transcript?: boolean;
}

export interface ValidationIssue {
  /** Dotted path, e.g. `answers.routes[0].target`, `name`, `developer.greeting`. */
  field: string;
  code: string;
  message: string;
}

export interface ValidateResult {
  ok: boolean;
  issues: ValidationIssue[];
}

export interface BotVersion {
  version: number;
  published_at: string;
  /** ASSUMED: a display name or email; may be a user id. */
  published_by: string | number | null;
}

export interface AvailableNumber {
  did: string;
  label: string;
}

export interface BotTestInfo {
  /** e.g. `*26812`. */
  dial: string;
  requires_softphone: boolean;
}

/* ─── B4 / B6 — conversations ──────────────────────────────────────────── */

export type ConversationOutcome =
  | 'routed'
  | 'collected'
  | 'completed'
  | 'caller_hangup'
  | 'fallback'
  | 'failed'
  | 'no_answer'
  | 'busy'
  | 'do_not_call'
  | 'voicemail';

export type RouteResult = 'answered' | 'no_answer' | 'busy' | 'failed';

export type CallerMood = 'positive' | 'neutral' | 'negative' | 'frustrated';

export interface ConversationSummary {
  /** ASSUMED number or string (uuid); treated as opaque. */
  id: number | string;
  bot_id: number;
  /** 0 for a test of a draft. */
  bot_version: number;
  direction: BotDirection;
  test: boolean;
  caller: string | null;
  called: string | null;
  started_at: string;
  ended_at: string | null;
  talk_seconds: number;
  outcome: ConversationOutcome;
  routed_to: string | null;
  route_result: RouteResult | null;
  caller_mood: CallerMood | null;
  collections_count: number;
  has_transcript: boolean;
}

export interface TranscriptLine {
  at_ms: number;
  speaker: 'caller' | 'bot' | string;
  text: string;
}

/**
 * A collection inside a conversation detail (the full collection row) or a
 * job contact's result (`{collect_id, label, fields}` only).
 */
export interface ConversationCollection {
  id?: number;
  collect_id: string;
  label?: string | null;
  fields: Record<string, string | number | boolean | null>;
  emailed?: EmailState;
}

export interface ConversationDetail extends ConversationSummary {
  collections: ConversationCollection[];
  /** null once purged (90 days). */
  transcript: TranscriptLine[] | null;
}

export interface Paged<T> {
  items: T[];
  total: number;
}

export interface ConversationQuery {
  from?: string;
  to?: string;
  outcome?: ConversationOutcome;
  limit?: number;
  offset?: number;
}

/* ─── Collections ──────────────────────────────────────────────────────── */

export type EmailState = 'sent' | 'pending' | 'not_configured' | 'failed';

export interface BotCollection {
  id: number;
  bot_id: number;
  bot_name: string;
  conversation_id: number | string;
  collect_id: string;
  label: string;
  fields: Record<string, string | number | boolean | null>;
  caller: string | null;
  created_at: string;
  emailed: EmailState;
}

/* ─── Usage ────────────────────────────────────────────────────────────── */

export interface UsageDay {
  day: string;
  conversations: number;
  talk_seconds: number;
  outbound_calls: number;
}

export type UsageTotals = Omit<UsageDay, 'day'>;

export interface UsageReport {
  days: UsageDay[];
  totals: UsageTotals;
}

/* ─── B7 — Operations Worker jobs ──────────────────────────────────────── */

export interface JobContactInput {
  name: string;
  number: string;
  notes: string;
}

export interface JobWindow {
  time_zone: string;
  start: string;
  end: string;
  days: IsoDay[];
}

export interface JobCreate {
  name: string;
  purpose: string;
  caller_id: string;
  contacts: JobContactInput[];
  window: JobWindow;
  max_attempts: number;
  retry_minutes: number;
  leave_voicemail: boolean;
}

export type JobContactStatus =
  | 'queued'
  | 'calling'
  | 'done'
  | 'no_answer'
  | 'busy'
  | 'failed'
  | 'skipped_do_not_call'
  | 'cancelled';

/**
 * Job-level status. B7 names only the per-contact values; the API as written
 * uses active / completed / cancelled. Kept open (`string`) on purpose.
 */
export type JobStatus = 'active' | 'completed' | 'cancelled' | string;

export interface JobContactResult {
  id?: number;
  name: string;
  number: string;
  notes?: string | null;
  last_attempt_at?: string | null;
  /** Set only while the contact is queued for another try. */
  next_attempt_at?: string | null;
  status: JobContactStatus;
  attempts: number;
  outcome: ConversationOutcome | null;
  caller_mood: CallerMood | null;
  collections: ConversationCollection[];
  conversation_id: number | string | null;
}

/** `GET /bots/{id}/jobs` item (and the head of the job detail). */
export interface BotJob {
  id: number;
  bot_id: number;
  name: string;
  purpose: string;
  caller_id: string;
  status: JobStatus;
  created_at: string;
  completed_at?: string | null;
  cancelled_at?: string | null;
  /** Per-status counts (the API also sends `total`, moved to `total_contacts`). */
  counts?: Partial<Record<JobContactStatus, number>>;
  total_contacts?: number;
}

export interface BotJobDetail extends BotJob {
  window?: JobWindow;
  max_attempts?: number;
  retry_minutes?: number;
  leave_voicemail?: boolean;
  contacts: JobContactResult[];
}

/* ─── Do-not-call ──────────────────────────────────────────────────────── */

/** `GET /bots/do-not-call` item (in `{items, total}`). */
export interface DoNotCallEntry {
  id: number;
  customer_id: number;
  number: string;
  bot_id: number | null;
  bot_name: string | null;
  conversation_id: number | null;
  created_at: string | null;
}

/* ─── Server rules the editors mirror (services/bots/validation.py) ────── */

/** Limits the validator enforces; over-long text and too many items refuse a save. */
export const BOT_LIMITS = {
  name: 80,
  routes: 20,
  routeLabel: 40,
  collectGroups: 10,
  collectFields: 15,
  collectLabel: 60,
  groupLabel: 40,
  choices: 10,
  choice: 40,
  faq: 60,
  faqQuestion: 200,
  faqAnswer: 800,
  handOffPhrases: 30,
  handOffPhrase: 60,
  instructions: 8000,
  greeting: 300,
  weeklyRows: 21,
  holidays: 60,
  tiers: 5,
  tierLabel: 40,
  shifts: 20,
  ringMin: 5,
  ringMax: 120,
  temperatureMin: 0,
  temperatureMax: 2,
  extensionDigitsMin: 2,
  extensionDigitsMax: 10,
  jobName: 80,
  jobPurpose: 600,
  jobContacts: 500,
  jobContactName: 80,
  jobNotes: 300,
  jobAttemptsMax: 5,
  jobRetryMin: 5,
  jobRetryMax: 1440,
} as const;

/** Ids, route or detail: `[a-z0-9_]{1,24}`. */
export const BOT_ID_PATTERN = /^[a-z0-9_]{1,24}$/;

/** Route ids the engine keeps for itself (`on_call` = the people on call now). */
export const RESERVED_ROUTE_IDS: readonly string[] = ['on_call'];

/**
 * Characters never allowed in customer text (save-blocking `invalid_characters`).
 * Single-line text also refuses line breaks; long text may contain them.
 */
export const FORBIDDEN_TEXT_CHARS: readonly string[] = ['$', '{', '}', '`', '|', '[', ']'];

/** Issue codes a `PUT` refuses with (nothing is stored); every other code blocks publish only. */
export const SAVE_BLOCKING_CODES: readonly string[] = [
  'invalid_type', 'unknown_field', 'too_long', 'too_many', 'invalid_characters',
  'invalid_voice', 'invalid_mold', 'not_applicable',
];

/**
 * Details the compiler adds by itself: an "urgent" yes/no in a mold's
 * collect field. After hours adds it only when an urgent contact is set; On
 * call always. The customer can't remove it (services/bots/compiler.py).
 */
export const AUTO_URGENT_DETAIL: Readonly<Record<string, { collectField: string; whenRouteField?: string }>> = {
  after_hours: { collectField: 'message_fields', whenRouteField: 'urgent_route' },
  on_call: { collectField: 'incident_fields' },
};

/** The auto-added detail's id and label. */
export const URGENT_DETAIL = { id: 'urgent', label: 'Urgent' } as const;
