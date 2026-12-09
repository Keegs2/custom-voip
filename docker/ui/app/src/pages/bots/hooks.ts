/**
 * Build-a-Bot — server state (TanStack Query) and the builder's autosave.
 *
 * Query keys: every key starts with `['bots', <user scope>]`, where the user
 * scope is the signed-in user + the customer being viewed, so nothing cached
 * for one person or customer view is shown under another (the cache is also
 * cleared on login/logout). Mutations invalidate `['bots']` broadly: these are
 * small, cheap reads and a stale bot card is worse than a refetch.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query';
import { useAuth } from '../../contexts/useAuth';
import { canWrite } from '../../components/auth/entitlements';
import { useCustomerOptions } from '../../components/useCustomerOptions';
import { ApiError } from '../../api/client';
import * as api from '../../api/bots';
import type {
  Bot,
  BotUpdate,
  ConversationQuery,
  Mold,
  ValidationIssue,
} from '../../types/bots';
import type { DraftState } from './types';
import { asDeveloper, withDefaults } from './values';

/* ─── keys ─────────────────────────────────────────────────────────────── */

export const BOTS_ROOT = 'bots';

export function useBotKeys() {
  const { user, effectiveUser, isAdmin } = useAuth();
  // 'staff' is the administrator's own scope (every customer), whether or not
  // they have a home customer; a customer id is a tenant or customer view.
  const scope = `${user?.id ?? 'anon'}:${isAdmin ? 'staff' : (effectiveUser?.customer_id ?? 'none')}`;
  return useMemo(() => {
    const root = [BOTS_ROOT, scope] as const;
    return {
      all: [BOTS_ROOT] as QueryKey,
      status: [...root, 'status'] as QueryKey,
      molds: [...root, 'molds'] as QueryKey,
      voices: [...root, 'voices'] as QueryKey,
      list: (customerId?: number) => [...root, 'list', customerId ?? 'all'] as QueryKey,
      bot: (id: number) => [...root, 'bot', id] as QueryKey,
      versions: (id: number) => [...root, 'versions', id] as QueryKey,
      numbers: (customerId?: number) => [...root, 'numbers', customerId ?? 'own'] as QueryKey,
      test: (id: number) => [...root, 'test', id] as QueryKey,
      conversations: (id: number, q: ConversationQuery) => [...root, 'conversations', id, q] as QueryKey,
      conversation: (cid: number | string) => [...root, 'conversation', String(cid)] as QueryKey,
      collections: (customerId: number | undefined, botId: number | undefined, offset: number) =>
        [...root, 'collections', customerId ?? 'all', botId ?? 'all', offset] as QueryKey,
      usage: (customerId: number | undefined, from: string, to: string) =>
        [...root, 'usage', customerId ?? 'all', from, to] as QueryKey,
      jobs: (botId: number) => [...root, 'jobs', botId] as QueryKey,
      job: (jobId: number) => [...root, 'job', jobId] as QueryKey,
      dnc: (customerId?: number) => [...root, 'dnc', customerId ?? 'own'] as QueryKey,
      directory: (customerId?: number) => [...root, 'directory', customerId ?? 'own'] as QueryKey,
      callerIds: (customerId?: number) => [...root, 'caller-ids', customerId ?? 'own'] as QueryKey,
    };
  }, [scope]);
}

/* ─── scope: whose bots ────────────────────────────────────────────────── */

export interface BotsScope {
  isAdmin: boolean;
  /** The customer whose bots are shown; undefined = an admin looking at all. */
  customerId: number | undefined;
  /** Admins only: change the customer (kept in the URL as `?customer=`). */
  setCustomerId: (id: number | undefined) => void;
  /** canWrite() for the effective user; combine with status.can_write. */
  roleMayWrite: boolean;
}

export function useBotsScope(): BotsScope {
  const { isAdmin, effectiveUser } = useAuth();
  const [params, setParams] = useSearchParams();
  const raw = params.get('customer');
  const adminCustomer = raw && /^\d+$/.test(raw) ? Number(raw) : undefined;
  const setCustomerId = useCallback(
    (id: number | undefined) => {
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (id === undefined) next.delete('customer');
          else next.set('customer', String(id));
          return next;
        },
        { replace: true },
      );
    },
    [setParams],
  );
  return {
    isAdmin,
    customerId: isAdmin ? adminCustomer : (effectiveUser?.customer_id ?? undefined),
    setCustomerId,
    roleMayWrite: canWrite(effectiveUser),
  };
}

/* ─── reads ────────────────────────────────────────────────────────────── */

export function useBotsStatus() {
  const keys = useBotKeys();
  return useQuery({ queryKey: keys.status, queryFn: api.getBotsStatus, staleTime: 60_000 });
}

export function useMolds(enabled = true) {
  const keys = useBotKeys();
  return useQuery({ queryKey: keys.molds, queryFn: api.listMolds, staleTime: 10 * 60_000, enabled });
}

export function useVoices(enabled = true) {
  const keys = useBotKeys();
  return useQuery({ queryKey: keys.voices, queryFn: api.listVoices, staleTime: 10 * 60_000, enabled });
}

export function useBotList(customerId: number | undefined, enabled = true) {
  const keys = useBotKeys();
  return useQuery({ queryKey: keys.list(customerId), queryFn: () => api.listBots(customerId), enabled });
}

export function useBot(id: number | null) {
  const keys = useBotKeys();
  return useQuery({
    queryKey: keys.bot(id ?? 0),
    queryFn: () => api.getBot(id as number),
    enabled: id !== null,
  });
}

/** Find a mold by id (developer bots use the `custom` id and return undefined). */
export function findMold(molds: readonly Mold[] | undefined, id: string | undefined): Mold | undefined {
  return id ? molds?.find((m) => m.id === id) : undefined;
}

/** A 403 `product_not_enabled` or a 404 from a switched-off product. */
export function isProductOff(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 404 || (err.status === 403 && /product_not_enabled/.test(err.message)));
}

/** A sentence for an error the customer can act on. */
export function friendlyError(err: unknown, what: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return `You don't have access to ${what}. Ask your Granite administrator if you need it.`;
    if (err.status === 404) return `${what[0].toUpperCase()}${what.slice(1)} could not be found. It may have been deleted.`;
    if (err.status >= 500) return `We couldn't load ${what} right now. Please try again in a moment.`;
    if (err.message) return err.message;
  }
  return `We couldn't load ${what}. Check your connection and try again.`;
}

/**
 * The server's 409 state refusals (pause / resume / jobs / numbers) in plain
 * words with the next step. Unknown details are shown as the server wrote them.
 */
const STATE_REFUSALS: readonly [RegExp, string][] = [
  [/only a live bot can be paused/i, 'Only a live bot can be paused, and this one isn’t taking calls right now.'],
  [/only a paused bot can be resumed/i, 'This bot isn’t paused, so there is nothing to resume.'],
  [/publish the bot \(and resume it if paused\) first/i,
    'This bot isn’t live. Publish it (Edit → Go live), or resume it if it is paused, then queue the calls.'],
  [/publish the bot first/i, 'Publish the bot first: open Edit and finish the last step, Go live.'],
  [/choose a number for the bot first/i, 'Pick a number for the bot first (Edit → Pick a number), then resume it.'],
  [/only an operations worker bot places calls/i, 'Only an Operations Worker bot can place calls.'],
  [/operations worker places calls; it has no number/i,
    'This bot places calls, so it has no number. You choose the caller ID for each batch of calls.'],
  [/caller_id must be a number assigned to the account/i,
    'The caller ID must be one of your account’s own numbers. Pick one from the list.'],
  [/number_in_use|in use/i, 'That number is already used by another bot or product. Pick a different one.'],
];

export function stateError(err: unknown, what: string): string {
  if (err instanceof ApiError && (err.status === 409 || err.status === 422) && err.message) {
    const hit = STATE_REFUSALS.find(([re]) => re.test(err.message));
    if (hit) return hit[1];
    if (err.status === 409) return err.message;
  }
  return friendlyError(err, what);
}

/* ─── builder draft + autosave ─────────────────────────────────────────── */

export type SaveState = 'saved' | 'pending' | 'saving' | 'error' | 'invalid';

const BACKUP_PREFIX = 'bab_draft_';

interface DraftBackup {
  /** The server's `updated_at` this draft was based on. */
  basedOn: string;
  draft: DraftState;
}

function draftFromBot(bot: Bot, mold: Mold | undefined): { draft: DraftState; changed: boolean } {
  const filled = bot.mode === 'guided' ? withDefaults(mold, bot.answers) : { answers: bot.answers, changed: false };
  const developer = bot.mode === 'developer' ? asDeveloper(bot.developer) : null;
  return {
    draft: {
      name: bot.name,
      voice: bot.voice,
      answers: filled.answers,
      developer,
      include_transcript: bot.include_transcript === true,
    },
    changed: filled.changed || (bot.mode === 'developer' && bot.developer === null),
  };
}

function readBackup(bot: Bot): DraftState | null {
  try {
    const raw = localStorage.getItem(`${BACKUP_PREFIX}${bot.id}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as DraftBackup;
    // Only restore unsaved work made on top of what the server still holds.
    if (parsed && parsed.basedOn === bot.updated_at && parsed.draft) return parsed.draft;
  } catch {
    // unreadable backup — ignore it
  }
  return null;
}

function writeBackup(botId: number, backup: DraftBackup | null): void {
  try {
    if (backup) localStorage.setItem(`${BACKUP_PREFIX}${botId}`, JSON.stringify(backup));
    else localStorage.removeItem(`${BACKUP_PREFIX}${botId}`);
  } catch {
    // storage full / blocked — the in-memory draft still autosaves
  }
}

export interface BotDraftApi {
  draft: DraftState;
  saveState: SaveState;
  /** Issues the server returned when it refused to save (422). */
  saveIssues: ValidationIssue[];
  saveError: string | null;
  /** Restored unsaved changes from this browser on open. */
  restored: boolean;
  /** A patch, or a function of the latest draft (use it when two edits happen together). */
  update: (patch: Partial<DraftState> | ((prev: DraftState) => Partial<DraftState>)) => void;
  /** Save now if anything is unsaved. Resolves true when the server has it. */
  flush: () => Promise<boolean>;
  retry: () => void;
}

const AUTOSAVE_DELAY_MS = 900;

/**
 * The builder's working copy of a bot. Mount it with `key={bot.id}` so its
 * initial state is taken once from the loaded bot (no state syncing effects).
 *
 * - Every change is kept in memory AND in localStorage (never lose input).
 * - It is saved (PUT) ~1 s after typing stops, on step changes (`flush`),
 *   and before test/publish. A refused save (422) keeps the draft and shows
 *   the issues; a failed save keeps the draft and offers a retry.
 * - Leaving the page with unsaved work asks first.
 */
export function useBotDraft(bot: Bot, mold: Mold | undefined, readOnly = false): BotDraftApi {
  const qc = useQueryClient();
  const keys = useBotKeys();

  const [init] = useState(() => {
    const fresh = draftFromBot(bot, mold);
    if (readOnly) return { draft: fresh.draft, dirty: false, restored: false };
    const backup = readBackup(bot);
    return backup
      ? { draft: backup, dirty: true, restored: true }
      : { draft: fresh.draft, dirty: fresh.changed, restored: false };
  });

  const [draft, setDraft] = useState<DraftState>(init.draft);
  const [revision, setRevision] = useState(init.dirty ? 1 : 0);
  const [savedRevision, setSavedRevision] = useState(0);
  const [saveState, setSaveState] = useState<SaveState>(init.dirty ? 'pending' : 'saved');
  const [saveIssues, setSaveIssues] = useState<ValidationIssue[]>([]);
  const [saveError, setSaveError] = useState<string | null>(null);

  // Latest values for callbacks fired from timers / unload (never read in render).
  const latest = useRef({ draft, revision, basedOn: bot.updated_at });
  useEffect(() => {
    latest.current = { ...latest.current, draft, revision };
  }, [draft, revision]);
  const inFlight = useRef<Promise<boolean> | null>(null);

  const mutation = useMutation({
    mutationFn: (body: BotUpdate) => api.updateBot(bot.id, body),
  });
  const { mutateAsync } = mutation;

  const save = useCallback(async (): Promise<boolean> => {
    if (inFlight.current) await inFlight.current;
    const { draft: d, revision: rev } = latest.current;
    const body: BotUpdate =
      bot.mode === 'developer'
        ? { name: d.name, voice: d.voice, developer: d.developer, include_transcript: d.include_transcript }
        : { name: d.name, voice: d.voice, answers: d.answers };
    setSaveState('saving');
    const run = (async () => {
      try {
        const saved = await mutateAsync(body);
        latest.current.basedOn = saved.updated_at;
        qc.setQueryData(keys.bot(bot.id), saved);
        void qc.invalidateQueries({ queryKey: keys.list(saved.customer_id) });
        setSavedRevision(rev);
        setSaveIssues([]);
        setSaveError(null);
        const unchanged = latest.current.revision === rev;
        if (unchanged) writeBackup(bot.id, null);
        else writeBackup(bot.id, { basedOn: saved.updated_at, draft: latest.current.draft });
        setSaveState(unchanged ? 'saved' : 'pending');
        return unchanged;
      } catch (err) {
        const issues = api.issuesFromError(err);
        if (issues.length > 0) {
          setSaveIssues(issues);
          setSaveState('invalid');
          setSaveError(null);
        } else {
          setSaveError(
            err instanceof ApiError && err.status === 403
              ? 'You can view this bot but not change it.'
              : "Your changes aren't saved yet. They're kept in this browser; we'll try again.",
          );
          setSaveState('error');
        }
        return false;
      }
    })();
    inFlight.current = run;
    try {
      return await run;
    } finally {
      inFlight.current = null;
    }
  }, [bot.id, bot.mode, keys, mutateAsync, qc]);

  // Debounced autosave after each change (and a gentle retry after an error).
  useEffect(() => {
    if (readOnly || revision === savedRevision) return undefined;
    if (saveState === 'invalid') return undefined; // wait for the next edit
    const delay = saveState === 'error' ? 8_000 : AUTOSAVE_DELAY_MS;
    const t = window.setTimeout(() => {
      void save();
    }, delay);
    return () => window.clearTimeout(t);
  }, [readOnly, revision, savedRevision, saveState, save]);

  // Leaving the builder inside the app (a link, the Back button) unmounts it
  // and cancels the debounce above: save what is pending on the way out.
  const saveRef = useRef(save);
  const savedRevRef = useRef(savedRevision);
  useEffect(() => {
    saveRef.current = save;
    savedRevRef.current = savedRevision;
  }, [save, savedRevision]);
  useEffect(() => {
    const latestRef = latest;
    const savedRef = savedRevRef;
    const saver = saveRef;
    return () => {
      if (!readOnly && latestRef.current.revision !== savedRef.current) void saver.current();
    };
  }, [readOnly]);

  // Ask before leaving the site with unsaved work.
  const unsaved = revision !== savedRevision;
  useEffect(() => {
    if (!unsaved) return undefined;
    const onUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
    };
    window.addEventListener('beforeunload', onUnload);
    return () => window.removeEventListener('beforeunload', onUnload);
  }, [unsaved]);

  const update = useCallback(
    (patch: Partial<DraftState> | ((prev: DraftState) => Partial<DraftState>)) => {
      if (readOnly) return;
      setDraft((prev) => {
        const next = { ...prev, ...(typeof patch === 'function' ? patch(prev) : patch) };
        writeBackup(bot.id, { basedOn: latest.current.basedOn, draft: next });
        return next;
      });
      setRevision((r) => r + 1);
      setSaveState((s) => (s === 'saving' ? s : 'pending'));
    },
    [bot.id, readOnly],
  );

  const flush = useCallback(async (): Promise<boolean> => {
    if (readOnly) return true;
    if (latest.current.revision === savedRevision && !inFlight.current) return true;
    return save();
  }, [readOnly, save, savedRevision]);

  const retry = useCallback(() => {
    void save();
  }, [save]);

  return { draft, saveState, saveIssues, saveError, restored: init.restored, update, flush, retry };
}

/* ─── small mutation helpers ───────────────────────────────────────────── */

export function useInvalidateBots() {
  const qc = useQueryClient();
  return useCallback(() => qc.invalidateQueries({ queryKey: [BOTS_ROOT] }), [qc]);
}

/* ─── admin: is the product on for the chosen customer? ───────────────── */

/** Admins: does the chosen customer have the product switched on? */
export function useCustomerBotsFlag(customerId: number | undefined, enabled: boolean): boolean | null {
  const { customers } = useCustomerOptions(enabled);
  if (customerId === undefined) return null;
  const c = customers.find((x) => x.id === customerId);
  return c ? c.bots_enabled === true : null;
}
