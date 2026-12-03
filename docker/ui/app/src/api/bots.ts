/**
 * Build-a-Bot API client — every `/bots` route of docs/BUILD_A_BOT_CONTRACT.md
 * B4, typed with `src/types/bots.ts`.
 *
 * The server is written in parallel from the same contract, so every reader
 * here NORMALISES what it gets (array vs `{items,total}`, missing optional
 * keys, nulls) instead of trusting it. A screen therefore degrades to an empty
 * or "unavailable" state rather than crashing when a shape is a little off.
 */
import { ApiError, apiRequest } from './client';
import type {
  AvailableNumber,
  Bot,
  BotCollection,
  BotCreate,
  BotJob,
  BotJobDetail,
  BotListItem,
  BotTestInfo,
  BotUpdate,
  BotVersion,
  BotsStatus,
  ConversationDetail,
  ConversationQuery,
  ConversationSummary,
  DoNotCallEntry,
  JobCreate,
  Mold,
  MoldField,
  MoldStep,
  Paged,
  UsageReport,
  UsageTotals,
  ValidateResult,
  ValidationIssue,
  Voice,
} from '../types/bots';

/* ─── helpers ──────────────────────────────────────────────────────────── */

type Json = Record<string, unknown>;

function isObj(v: unknown): v is Json {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : '';
}

/** A list endpoint may answer a bare array or `{ items, total }`. */
function toPaged<T>(raw: unknown): Paged<T> {
  if (Array.isArray(raw)) return { items: raw as T[], total: raw.length };
  if (isObj(raw) && Array.isArray(raw.items)) {
    const items = raw.items as T[];
    return { items, total: typeof raw.total === 'number' ? raw.total : items.length };
  }
  return { items: [], total: 0 };
}

function toList<T>(raw: unknown): T[] {
  return toPaged<T>(raw).items;
}

const bool = (v: unknown, fallback = false): boolean => (typeof v === 'boolean' ? v : fallback);

/* ─── status ───────────────────────────────────────────────────────────── */

export async function getBotsStatus(): Promise<BotsStatus> {
  const raw = await apiRequest<unknown>('GET', '/bots/status');
  const r = isObj(raw) ? raw : {};
  return {
    product_enabled: bool(r.product_enabled),
    entitled: bool(r.entitled),
    can_write: bool(r.can_write),
    engine_ready: bool(r.engine_ready),
    email_configured: bool(r.email_configured),
  };
}

/* ─── registry ─────────────────────────────────────────────────────────── */

function normField(raw: unknown): MoldField | null {
  if (!isObj(raw) || typeof raw.id !== 'string' || typeof raw.type !== 'string') return null;
  return {
    id: raw.id,
    label: typeof raw.label === 'string' ? raw.label : raw.id,
    help: typeof raw.help === 'string' && raw.help ? raw.help : null,
    type: raw.type as MoldField['type'],
    required: bool(raw.required),
    max_length: typeof raw.max_length === 'number' ? raw.max_length : null,
    default: (raw.default ?? null) as MoldField['default'],
    options: Array.isArray(raw.options)
      ? raw.options.filter(isObj).map((o) => ({ value: String(o.value), label: String(o.label ?? o.value) }))
      : null,
    item: raw.item ? normField(raw.item) : null,
    min_items: typeof raw.min_items === 'number' ? raw.min_items : null,
    max_items: typeof raw.max_items === 'number' ? raw.max_items : null,
  };
}

function normStep(raw: unknown): MoldStep | null {
  if (!isObj(raw) || typeof raw.id !== 'string') return null;
  const fields = Array.isArray(raw.fields)
    ? raw.fields.map(normField).filter((f): f is MoldField => f !== null)
    : [];
  return { id: raw.id, title: typeof raw.title === 'string' ? raw.title : raw.id, fields };
}

export async function listMolds(): Promise<Mold[]> {
  const raw = await apiRequest<unknown>('GET', '/bots/molds');
  return toList<unknown>(raw)
    .filter(isObj)
    .filter((m) => typeof m.id === 'string')
    .map((m) => ({
      id: m.id as string,
      name: typeof m.name === 'string' ? m.name : (m.id as string),
      tagline: typeof m.tagline === 'string' ? m.tagline : '',
      description: typeof m.description === 'string' ? m.description : '',
      direction: m.direction === 'outbound' ? 'outbound' : 'inbound',
      default_voice: typeof m.default_voice === 'string' ? m.default_voice : '',
      capabilities: Array.isArray(m.capabilities) ? (m.capabilities as Mold['capabilities']) : [],
      steps: Array.isArray(m.steps) ? m.steps.map(normStep).filter((s): s is MoldStep => s !== null) : [],
      sample_dialogue: Array.isArray(m.sample_dialogue)
        ? m.sample_dialogue
            .filter(isObj)
            .map((l) => ({ speaker: l.speaker === 'caller' ? 'caller' : 'bot', text: String(l.text ?? '') }) as const)
        : [],
    }));
}

export async function listVoices(): Promise<Voice[]> {
  const raw = await apiRequest<unknown>('GET', '/bots/voices');
  return toList<unknown>(raw)
    .filter(isObj)
    .filter((v) => typeof v.id === 'string')
    .map((v) => ({
      id: v.id as string,
      name: typeof v.name === 'string' ? v.name : (v.id as string),
      gender: typeof v.gender === 'string' ? v.gender : '',
      character: typeof v.character === 'string' ? v.character : '',
      recommended: bool(v.recommended),
    }));
}

/* ─── bots ─────────────────────────────────────────────────────────────── */

/**
 * A tenant is always scoped to its own customer (the server ignores another
 * id); an admin without `customerId` gets every customer's bots.
 */
export async function listBots(customerId?: number): Promise<BotListItem[]> {
  const raw = await apiRequest<unknown>('GET', `/bots${qs({ customer_id: customerId })}`);
  return toList<BotListItem>(raw).map((b) => {
    const s = isObj(b.last_7_days) ? b.last_7_days : { conversations: 0, talk_seconds: 0 };
    return {
      ...b,
      last_7_days: { conversations: Number(s.conversations) || 0, talk_seconds: Number(s.talk_seconds) || 0 },
    };
  });
}

function normBot(raw: Bot): Bot {
  return {
    ...raw,
    answers: isObj(raw.answers) ? raw.answers : {},
    developer: isObj(raw.developer) ? raw.developer : null,
    number: raw.number ?? null,
    published_version: raw.published_version ?? null,
    has_unpublished_changes: bool(raw.has_unpublished_changes),
  };
}

export async function getBot(id: number): Promise<Bot> {
  return normBot(await apiRequest<Bot>('GET', `/bots/${id}`));
}

export async function createBot(body: BotCreate): Promise<Bot> {
  return normBot(await apiRequest<Bot>('POST', '/bots', body));
}

export async function updateBot(id: number, body: BotUpdate): Promise<Bot> {
  return normBot(await apiRequest<Bot>('PUT', `/bots/${id}`, body));
}

export async function deleteBot(id: number): Promise<void> {
  await apiRequest<unknown>('DELETE', `/bots/${id}`);
}

function normIssues(raw: unknown): ValidationIssue[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter(isObj).map((i) => ({
    field: typeof i.field === 'string' ? i.field : '',
    code: typeof i.code === 'string' ? i.code : 'invalid',
    message: typeof i.message === 'string' ? i.message : 'This needs a fix.',
  }));
}

export async function validateBot(id: number): Promise<ValidateResult> {
  const raw = await apiRequest<unknown>('POST', `/bots/${id}/validate`);
  const r = isObj(raw) ? raw : {};
  const issues = normIssues(r.issues);
  return { ok: typeof r.ok === 'boolean' ? r.ok : issues.length === 0, issues };
}

/**
 * The `issues` a 422 carries. The contract says "422 with `issues`"; we accept
 * them at the top level (`{ issues }`), inside `detail` (`{ detail: { issues } }`)
 * or as FastAPI's own validation list (`{ detail: [{ loc, msg }] }`).
 */
export function issuesFromError(err: unknown): ValidationIssue[] {
  if (!(err instanceof ApiError) || (err.status !== 422 && err.status !== 400)) return [];
  const raw = err.raw;
  if (!isObj(raw)) return [];
  if (Array.isArray(raw.issues)) return normIssues(raw.issues);
  if (isObj(raw.detail) && Array.isArray(raw.detail.issues)) return normIssues(raw.detail.issues);
  if (Array.isArray(raw.detail)) {
    return raw.detail.filter(isObj).map((d) => {
      const loc = Array.isArray(d.loc) ? d.loc.filter((p) => p !== 'body') : [];
      const field = loc
        .map((p, i) => (typeof p === 'number' ? `[${p}]` : i === 0 ? String(p) : `.${String(p)}`))
        .join('');
      return { field, code: typeof d.type === 'string' ? d.type : 'invalid', message: String(d.msg ?? 'Invalid value') };
    });
  }
  return [];
}

export async function publishBot(id: number): Promise<Bot> {
  return normBot(await apiRequest<Bot>('POST', `/bots/${id}/publish`));
}

export async function pauseBot(id: number): Promise<Bot> {
  return normBot(await apiRequest<Bot>('POST', `/bots/${id}/pause`));
}

export async function resumeBot(id: number): Promise<Bot> {
  return normBot(await apiRequest<Bot>('POST', `/bots/${id}/resume`));
}

export async function listBotVersions(id: number): Promise<BotVersion[]> {
  return toList<BotVersion>(await apiRequest<unknown>('GET', `/bots/${id}/versions`));
}

export async function listAvailableNumbers(customerId?: number): Promise<AvailableNumber[]> {
  const raw = await apiRequest<unknown>('GET', `/bots/numbers/available${qs({ customer_id: customerId })}`);
  return toList<unknown>(raw)
    .map((n) => (typeof n === 'string' ? { did: n, label: '' } : n))
    .filter(isObj)
    .filter((n) => typeof n.did === 'string')
    .map((n) => ({ did: n.did as string, label: typeof n.label === 'string' ? n.label : '' }));
}

export async function setBotNumber(id: number, did: string | null): Promise<Bot> {
  return normBot(await apiRequest<Bot>('PUT', `/bots/${id}/number`, { did }));
}

export async function getBotTest(id: number): Promise<BotTestInfo> {
  const raw = await apiRequest<unknown>('GET', `/bots/${id}/test`);
  const r = isObj(raw) ? raw : {};
  return {
    dial: typeof r.dial === 'string' ? r.dial : `*268${id}`,
    requires_softphone: bool(r.requires_softphone, true),
  };
}

/* ─── conversations + collections ──────────────────────────────────────── */

export async function listConversations(botId: number, q: ConversationQuery): Promise<Paged<ConversationSummary>> {
  const raw = await apiRequest<unknown>('GET', `/bots/${botId}/conversations${qs({ ...q })}`);
  return toPaged<ConversationSummary>(raw);
}

export async function getConversation(conversationId: number | string): Promise<ConversationDetail> {
  const raw = await apiRequest<ConversationDetail>(
    'GET',
    `/bots/conversations/${encodeURIComponent(String(conversationId))}`,
  );
  return {
    ...raw,
    collections: Array.isArray(raw.collections) ? raw.collections : [],
    transcript: Array.isArray(raw.transcript) ? raw.transcript : null,
  };
}

export async function listCollections(params: {
  customerId?: number;
  botId?: number;
  limit?: number;
  offset?: number;
}): Promise<Paged<BotCollection>> {
  const raw = await apiRequest<unknown>(
    'GET',
    `/bots/collections${qs({ customer_id: params.customerId, bot_id: params.botId, limit: params.limit, offset: params.offset })}`,
  );
  return toPaged<BotCollection>(raw);
}

/* ─── usage ────────────────────────────────────────────────────────────── */

export async function getUsage(params: { customerId?: number; from?: string; to?: string }): Promise<UsageReport> {
  const raw = await apiRequest<unknown>(
    'GET',
    `/bots/usage${qs({ customer_id: params.customerId, from: params.from, to: params.to })}`,
  );
  const r = isObj(raw) ? raw : {};
  const days = Array.isArray(r.days) ? (r.days.filter(isObj) as unknown as UsageReport['days']) : [];
  const t = isObj(r.totals) ? r.totals : {};
  const sum = (k: keyof UsageTotals) => days.reduce((n, d) => n + (Number(d[k]) || 0), 0);
  const totals: UsageTotals = {
    conversations: typeof t.conversations === 'number' ? t.conversations : sum('conversations'),
    talk_seconds: typeof t.talk_seconds === 'number' ? t.talk_seconds : sum('talk_seconds'),
    outbound_calls: typeof t.outbound_calls === 'number' ? t.outbound_calls : sum('outbound_calls'),
  };
  return { days, totals };
}

/* ─── Operations Worker jobs + do-not-call ─────────────────────────────── */

/** `counts` may carry a `total` key next to the per-status counts. */
function normJob<T extends BotJob>(raw: T): T {
  const counts = isObj(raw.counts) ? { ...(raw.counts as Record<string, number>) } : undefined;
  let total = raw.total_contacts;
  if (counts && typeof counts.total === 'number') {
    total = total ?? counts.total;
    delete counts.total;
  }
  return { ...raw, counts: counts as BotJob['counts'], total_contacts: total };
}

/**
 * 201 → the job detail (contacts de-duplicated by number, do-not-call ones
 * already `skipped_do_not_call`). 409 when the bot isn't an Operations Worker
 * or isn't live; 422 for issues or a caller ID not assigned to the account.
 */
export async function createJob(botId: number, body: JobCreate): Promise<BotJobDetail> {
  const raw = normJob(await apiRequest<BotJobDetail>('POST', `/bots/${botId}/jobs`, body));
  return { ...raw, contacts: Array.isArray(raw.contacts) ? raw.contacts : [] };
}

export async function listJobs(botId: number): Promise<BotJob[]> {
  return toList<BotJob>(await apiRequest<unknown>('GET', `/bots/${botId}/jobs`)).map(normJob);
}

export async function getJob(jobId: number): Promise<BotJobDetail> {
  const raw = normJob(await apiRequest<BotJobDetail>('GET', `/bots/jobs/${jobId}`));
  return { ...raw, contacts: Array.isArray(raw.contacts) ? raw.contacts : [] };
}

export async function cancelJob(jobId: number): Promise<void> {
  await apiRequest<unknown>('POST', `/bots/jobs/${jobId}/cancel`);
}

export async function listDoNotCall(customerId?: number): Promise<DoNotCallEntry[]> {
  return toList<DoNotCallEntry>(await apiRequest<unknown>('GET', `/bots/do-not-call${qs({ customer_id: customerId })}`));
}

export async function removeDoNotCall(id: number): Promise<void> {
  await apiRequest<unknown>('DELETE', `/bots/do-not-call/${id}`);
}
