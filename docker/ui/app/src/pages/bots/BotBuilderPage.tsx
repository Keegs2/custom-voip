/**
 * BotBuilderPage (`/bots/new`, `/bots/:botId/edit`) — the guided builder.
 *
 *   1 Pick a mold → 2 Fill in the blanks (one mold step per screen; or the
 *   developer "Set it up") → 3 Pick a voice → 4 Pick a number → 5 Try it →
 *   6 Go live
 *
 * The bot is created when the mold is chosen, so everything after that
 * autosaves (`useBotDraft`). The step and part live in the URL (`?step=&part=`)
 * so a reload or the Back button lands in the same place. Validation comes
 * from the server (`POST /validate`, a 422 from save or publish) and is mapped
 * onto the exact field, with "Fix this" links wherever it is listed.
 *
 * React #310: every hook in each component is above its first return.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import { ArrowLeft, ArrowRight, Lock } from 'lucide-react';
import type { Bot, BotsStatus, Mold, ValidationIssue, Voice } from '../../types/bots';
import { CUSTOM_MOLD_ID } from '../../types/bots';
import { createBot, issuesFromError, publishBot, validateBot } from '../../api/bots';
import { Button } from '../../components/ui/Button';
import { useToast } from '../../components/ui/useToast';
import {
  BOTS_ROOT,
  findMold,
  friendlyError,
  useBot,
  useBotDraft,
  useBotKeys,
  useBotsScope,
  useBotsStatus,
  useCustomerBotsFlag,
  useMolds,
  useVoices,
  type BotsScope,
} from './hooks';
import { BUILDER_STEPS, DEVELOPER_PARTS, isBuilderStep, type BuilderStepId } from './types';
import { locateIssue, parseIssue } from './issues';
import { hintedMessage } from './format';
import { BabPage } from './components/BabPage';
import { StatusGate } from './components/StatusGate';
import { CustomerPicker, StatusPill } from './components/bits';
import { DeveloperCard, MoldCard } from './components/MoldCard';
import { ExperienceSummary } from './components/ExperienceSummary';
import { LoadError, Loading, Notice } from './components/states';
import { FixList, SaveIndicator, Stepper, type FixItem, type StepperItem } from './components/builder/chrome';
import { StepBlanks } from './components/builder/StepBlanks';
import { StepDeveloper } from './components/builder/StepDeveloper';
import { StepVoice } from './components/builder/StepVoice';
import { StepNumber } from './components/builder/StepNumber';
import { StepTry } from './components/builder/StepTry';
import { StepGoLive } from './components/builder/StepGoLive';

const STEP_LABEL: Record<BuilderStepId, string> = {
  mold: 'Pick a mold',
  blanks: 'Fill in the blanks',
  voice: 'Pick a voice',
  number: 'Pick a number',
  try: 'Try it',
  live: 'Go live',
};

/* ═══ Route component ═════════════════════════════════════════════════════ */

export function BotBuilderPage() {
  const { botId: raw } = useParams();
  const botId = raw && /^\d+$/.test(raw) ? Number(raw) : null;
  const scope = useBotsScope();
  const status = useBotsStatus();
  const open = Boolean(status.data?.product_enabled && (status.data.entitled || scope.isAdmin));
  const molds = useMolds(open);
  const bot = useBot(open ? botId : null);
  const voices = useVoices(open && botId !== null);
  const mayWrite = scope.roleMayWrite && (status.data?.can_write ?? false);

  const isNew = botId === null;
  const title = isNew ? 'Build a bot' : (bot.data?.name ?? 'Your bot');

  return (
    <BabPage
      trail={isNew ? 'New bot' : (bot.data?.name ?? 'Bot')}
      title={title}
      titleAside={bot.data ? <StatusPill status={bot.data.status} /> : undefined}
      subtitle={isNew ? 'Pick a ready-made bot to start from. You can change every answer later.' : 'Your changes save as you go.'}
      side={
        !isNew && bot.data ? (
          <Link to={`/bots/${bot.data.id}`} className="dl-btn dl-btn-ghost" style={{ textDecoration: 'none' }}>
            Done for now
          </Link>
        ) : undefined
      }
    >
      <StatusGate status={status} isAdmin={scope.isAdmin}>
        {(s) => {
          if (isNew) return <NewBotStart molds={molds} scope={scope} mayWrite={mayWrite} />;
          if (raw && botId === null) return <LoadError message="That bot address isn't right." />;
          if (bot.isLoading) return <Loading label="Opening your bot…" />;
          if (bot.isError || !bot.data) {
            return <LoadError message={friendlyError(bot.error, 'this bot')} onRetry={() => void bot.refetch()} />;
          }
          const b = bot.data;
          const guided = b.mode === 'guided';
          if (guided && molds.isLoading) return <Loading label="Opening your bot…" />;
          const mold = findMold(molds.data, b.mold);
          if (guided && !mold) {
            return (
              <LoadError
                message={
                  molds.isError
                    ? friendlyError(molds.error, 'the ready-made bots')
                    : 'The kind of bot this was built from is no longer offered, so its questions can’t be shown. Your bot keeps working as published.'
                }
                onRetry={molds.isError ? () => void molds.refetch() : undefined}
              />
            );
          }
          return (
            <BuilderSession
              key={b.id}
              bot={b}
              mold={mold}
              voices={voices}
              status={s}
              mayWrite={mayWrite}
            />
          );
        }}
      </StatusGate>
    </BabPage>
  );
}

/* ═══ Step 1 for a new bot ════════════════════════════════════════════════ */

function NewBotStart({
  molds,
  scope,
  mayWrite,
}: {
  molds: UseQueryResult<Mold[]>;
  scope: BotsScope;
  mayWrite: boolean;
}) {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [chosen, setChosen] = useState<string | null>(params.get('mold'));
  const customerFlag = useCustomerBotsFlag(scope.customerId, scope.isAdmin);
  const needsCustomer = scope.isAdmin && scope.customerId === undefined;

  const create = useMutation({
    mutationFn: (moldId: string) => {
      const mold = findMold(molds.data, moldId);
      const developer = moldId === CUSTOM_MOLD_ID;
      return createBot({
        ...(scope.isAdmin && scope.customerId !== undefined ? { customer_id: scope.customerId } : {}),
        name: developer ? 'Custom bot' : (mold?.name ?? 'My bot'),
        mold: moldId,
        mode: developer ? 'developer' : 'guided',
      });
    },
    onSuccess: (bot) => {
      void qc.invalidateQueries({ queryKey: [BOTS_ROOT] });
      const q = new URLSearchParams({ step: 'blanks' });
      if (scope.isAdmin) q.set('customer', String(bot.customer_id));
      navigate(`/bots/${bot.id}/edit?${q.toString()}`, { replace: true });
    },
  });

  const chosenMold = chosen === CUSTOM_MOLD_ID ? null : findMold(molds.data, chosen ?? undefined);
  const chosenName = chosen === CUSTOM_MOLD_ID ? 'a custom bot' : chosenMold ? `a ${chosenMold.name}` : null;
  const createIssues = issuesFromError(create.error);

  const stepperItems: StepperItem[] = BUILDER_STEPS.map((id) => ({
    id,
    label: STEP_LABEL[id],
    done: false,
    attention: false,
    disabled: id !== 'mold',
  }));

  return (
    <div className="bab-builder">
      <Stepper items={stepperItems} current="mold" onGo={() => undefined} />
      <section className="bab-panel" aria-labelledby="bab-step-title">
        <div className="bab-panel-body">
          <div className="bab-q-head">
            <div className="bab-q-part">Step 1</div>
            <h2 className="bab-q" id="bab-step-title">What should your bot do?</h2>
            <p className="bab-q-sub">
              Each one is ready-made for a common job. Pick the closest; you&apos;ll fill in the details next.
            </p>
          </div>

          {!mayWrite && <Notice>Your sign-in is read-only, so you can look around but not build a bot.</Notice>}

          {scope.isAdmin && (
            <div className="bab-stack" style={{ marginBottom: 18, gap: 8 }}>
              <CustomerPicker value={scope.customerId} onChange={scope.setCustomerId} allowAll={false} />
              {needsCustomer && <p className="bab-help">Pick the customer this bot is for.</p>}
              {customerFlag === false && (
                <Notice tone="warn">
                  This customer doesn&apos;t have Build-a-Bot switched on: you can build the bot, but it won&apos;t
                  take calls until you turn the product on for them.
                </Notice>
              )}
            </div>
          )}

          {molds.isLoading && <Loading label="Loading the ready-made bots…" />}
          {molds.isError && (
            <Notice tone="warn">
              The ready-made bots didn&apos;t load ({friendlyError(molds.error, 'the list')}). You can still build a
              custom bot, or{' '}
              <button type="button" className="bab-linkbtn" onClick={() => void molds.refetch()}>try again</button>.
            </Notice>
          )}

          <div className="bab-grid" role="group" aria-label="Ready-made bots">
            {(molds.data ?? []).map((m) => (
              <MoldCard key={m.id} mold={m} selected={chosen === m.id} disabled={!mayWrite || create.isPending} onPick={(x) => setChosen(x.id)} />
            ))}
          </div>

          <h3 className="bab-section-title" style={{ margin: '26px 0 10px' }}>For developers</h3>
          <div className="bab-grid">
            <DeveloperCard selected={chosen === CUSTOM_MOLD_ID} disabled={!mayWrite || create.isPending} onPick={() => setChosen(CUSTOM_MOLD_ID)} />
          </div>

          {create.isError && (
            <div style={{ marginTop: 16 }}>
              <Notice tone="danger" live>
                {createIssues.length
                  ? createIssues.map((i) => i.message).join(' ')
                  : friendlyError(create.error, 'a new bot')}
              </Notice>
            </div>
          )}
        </div>
        <div className="bab-actions">
          <Link to="/bots" className="dl-btn dl-btn-ghost" style={{ textDecoration: 'none' }}>
            <ArrowLeft size={14} aria-hidden="true" /> Back to my bots
          </Link>
          <span className="bab-spacer" />
          {needsCustomer && chosen && <span className="bab-help">Pick a customer first.</span>}
          <Button
            icon={<ArrowRight size={15} aria-hidden="true" />}
            disabled={!chosen || !mayWrite || needsCustomer}
            loading={create.isPending}
            onClick={() => chosen && create.mutate(chosen)}
          >
            {chosenName ? `Start ${chosenName}` : 'Pick one to continue'}
          </Button>
        </div>
      </section>
    </div>
  );
}

/* ═══ The builder for an existing bot ═════════════════════════════════════ */

interface BuilderSessionProps {
  bot: Bot;
  mold: Mold | undefined;
  voices: UseQueryResult<Voice[]>;
  status: BotsStatus;
  mayWrite: boolean;
}

function BuilderSession({ bot, mold, voices, status, mayWrite }: BuilderSessionProps) {
  const readOnly = !mayWrite;
  const developer = bot.mode === 'developer';
  const d = useBotDraft(bot, mold, readOnly);
  const keys = useBotKeys();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { toastErr } = useToast();
  const [params, setParams] = useSearchParams();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const pendingFocus = useRef<{ field: string | null } | null>(null);
  const [published, setPublished] = useState<Bot | null>(null);
  const [publishIssues, setPublishIssues] = useState<ValidationIssue[]>([]);
  const [edited, setEdited] = useState<{ stamp: number; keys: ReadonlySet<string> }>({ stamp: 0, keys: new Set() });

  /* ── where are we ── */
  // A bot that places calls has no number (the server refuses one): its
  // builder has no number step at all.
  const outbound = mold?.direction === 'outbound';
  const steps: readonly BuilderStepId[] = outbound ? BUILDER_STEPS.filter((x) => x !== 'number') : BUILDER_STEPS;
  const rawStep = params.get('step');
  const step: BuilderStepId = isBuilderStep(rawStep) && steps.includes(rawStep) ? rawStep : 'blanks';
  const partTitles = developer ? DEVELOPER_PARTS.map((p) => p.title) : (mold?.steps.map((s) => s.title) ?? []);
  const partCount = Math.max(1, partTitles.length);
  const part = Math.min(Math.max(0, Number(params.get('part') ?? 0) || 0), partCount - 1);
  const stepIndex = steps.indexOf(step);

  /* ── validation (server is the judge; refused (403) for read-only users) ── */
  const afterBlanks = stepIndex > steps.indexOf('blanks');
  const validation = useQuery({
    queryKey: [...keys.bot(bot.id), 'validate', bot.updated_at],
    queryFn: () => validateBot(bot.id),
    enabled: !readOnly && afterBlanks && d.saveState === 'saved',
    staleTime: 30_000,
    retry: false,
  });

  const issues = useMemo(() => {
    const editedKeys = edited.stamp === validation.dataUpdatedAt ? edited.keys : new Set<string>();
    const fromCheck = (validation.data?.issues ?? []).filter((i) => {
      const p = parseIssue(i);
      return !editedKeys.has(`${p.root}.${p.key}`);
    });
    return [...d.saveIssues, ...fromCheck, ...publishIssues];
  }, [d.saveIssues, validation.data, validation.dataUpdatedAt, edited, publishIssues]);

  const onFieldEdited = useCallback(
    (root: string, key: string) => {
      const stamp = validation.dataUpdatedAt;
      setEdited((prev) => ({
        stamp,
        keys: new Set([...(prev.stamp === stamp ? prev.keys : []), `${root}.${key}`]),
      }));
      setPublishIssues((prev) => prev.filter((i) => {
        const p = parseIssue(i);
        return !(p.root === root && p.key === key);
      }));
    },
    [validation.dataUpdatedAt],
  );

  /* ── navigation ── */
  const { flush } = d;
  const goTo = useCallback(
    (next: BuilderStepId, nextPart = 0, field: string | null = null) => {
      void flush();
      pendingFocus.current = { field };
      setParams(
        (prev) => {
          const q = new URLSearchParams(prev);
          q.set('step', next);
          if (next === 'blanks' && nextPart > 0) q.set('part', String(nextPart));
          else q.delete('part');
          return q;
        },
        { replace: false },
      );
    },
    [flush, setParams],
  );

  // After a step change we asked for: move focus to the field to fix, or to
  // the step's heading (so keyboard and screen-reader users land on it).
  useEffect(() => {
    const want = pendingFocus.current;
    if (!want) return;
    pendingFocus.current = null;
    const target = want.field ? document.querySelector<HTMLElement>(`[data-field="${CSS.escape(want.field)}"]`) : null;
    if (target) {
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
      target.querySelector<HTMLElement>('input, textarea, button, [role="combobox"]')?.focus({ preventScroll: true });
    } else {
      headingRef.current?.focus();
      headingRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }, [step, part]);

  /* ── issue → place ── */
  const moldFieldIds = useMemo(() => (mold?.steps ?? []).map((s) => s.fields.map((f) => f.id)), [mold]);
  const devKeys = developer ? DEVELOPER_PARTS.map((p) => p.keys) : null;
  const fixes: FixItem[] = issues.map((i, n) => {
    const loc = locateIssue(i, moldFieldIds, devKeys);
    const where =
      loc.step === 'blanks'
        ? `${developer ? 'Set it up' : STEP_LABEL.blanks}${partTitles[loc.part] ? ` → ${partTitles[loc.part]}` : ''}`
        : STEP_LABEL[loc.step];
    return {
      key: `${i.field}-${i.code}-${n}`,
      message: hintedMessage(i.code, i.message),
      where,
      onFix: loc.step === 'live' ? undefined : () => goTo(loc.step, loc.part, loc.field),
    };
  });
  const attention = (s: BuilderStepId) => issues.some((i) => locateIssue(i, moldFieldIds, devKeys).step === s);

  /* ── publish ── */
  const publish = useMutation({
    mutationFn: async () => {
      const saved = await d.flush();
      if (!saved) throw new Error('unsaved');
      return publishBot(bot.id);
    },
    onSuccess: (b) => {
      setPublishIssues([]);
      setPublished(b);
      qc.setQueryData(keys.bot(bot.id), b);
      void qc.invalidateQueries({ queryKey: [BOTS_ROOT] });
    },
    onError: (err) => {
      const found = issuesFromError(err);
      if (found.length) setPublishIssues(found);
      else if (err instanceof Error && err.message === 'unsaved') toastErr('Your latest changes aren’t saved yet. Fix what’s listed, or try again.');
      else toastErr(friendlyError(err, 'publishing'));
    },
  });

  /* ── derived ── */
  const voiceName = voices.data?.find((v) => v.id === d.draft.voice)?.name ?? d.draft.voice;
  const blanksLabel = developer ? 'Set it up' : STEP_LABEL.blanks;
  const stepLabel = (s: BuilderStepId) => (s === 'blanks' ? blanksLabel : s === 'mold' && developer ? 'Custom bot' : STEP_LABEL[s]);
  const stepperItems: StepperItem[] = steps.map((id, i) => ({
    id,
    label: stepLabel(id),
    done: i < stepIndex || (id === 'number' && bot.number !== null),
    attention: attention(id),
    disabled: false,
  }));
  const checking = validation.isFetching || d.saveState === 'saving' || d.saveState === 'pending';
  const checkFixes = afterBlanks ? fixes : [];

  const prepareTest = async (): Promise<boolean> => {
    if (readOnly) return false;
    const saved = await d.flush();
    if (!saved) return false;
    const r = await validation.refetch();
    return Boolean(r.data && r.data.issues.length === 0);
  };

  /* ── footer navigation ── */
  const hasNext = (step === 'blanks' && part < partCount - 1) || stepIndex < steps.length - 1;
  const hasBack = (step === 'blanks' && part > 0) || stepIndex > 0;
  const onNext = () => {
    if (step === 'blanks' && part < partCount - 1) goTo('blanks', part + 1);
    else if (stepIndex < steps.length - 1) goTo(steps[stepIndex + 1]);
  };
  const onBack = () => {
    if (step === 'blanks' && part > 0) {
      goTo('blanks', part - 1);
    } else if (stepIndex > 0) {
      const prev = steps[stepIndex - 1];
      goTo(prev, prev === 'blanks' ? partCount - 1 : 0);
    }
  };
  const nextLabel =
    step === 'blanks' && part < partCount - 1
      ? `Next: ${partTitles[part + 1]}`
      : stepIndex < steps.length - 1
        ? `Next: ${stepLabel(steps[stepIndex + 1])}`
        : '';

  /* ── the current step's question + body ── */
  let heading = '';
  let sub = '';
  let body: React.ReactNode = null;
  switch (step) {
    case 'mold':
      heading = developer ? 'A custom bot' : `Built from the ${mold?.name ?? ''} mold`;
      sub = developer
        ? 'You write the instructions; the platform keeps it safe.'
        : 'This is what your bot starts from. To start from a different one, build a new bot.';
      body = (
        <div className="bab-stack">
          <div className="bab-grid">
            {developer ? (
              <DeveloperCard selected disabled onPick={() => undefined} />
            ) : (
              mold && <MoldCard mold={mold} selected disabled onPick={() => undefined} />
            )}
          </div>
          <p className="bab-help">
            <Lock size={12} aria-hidden="true" style={{ verticalAlign: '-1px' }} /> A bot keeps the mold it was built
            from. <Link to="/bots/new">Build a new bot</Link> to start from another.
          </p>
        </div>
      );
      break;
    case 'blanks':
      heading = partTitles[part] ?? blanksLabel;
      sub = developer
        ? 'Developer settings for a custom bot.'
        : part === 0
          ? 'A few plain questions. Your answers save as you type.'
          : 'Keep going: your answers save as you type.';
      body = developer ? (
        <StepDeveloper
          part={DEVELOPER_PARTS[part].id}
          draft={d.draft}
          issues={issues}
          customerId={bot.customer_id}
          readOnly={readOnly}
          update={d.update}
          onFieldEdited={onFieldEdited}
        />
      ) : mold && mold.steps[part] ? (
        <StepBlanks
          mold={mold}
          step={mold.steps[part]}
          partIndex={part}
          draft={d.draft}
          issues={issues}
          customerId={bot.customer_id}
          readOnly={readOnly}
          update={d.update}
          onFieldEdited={onFieldEdited}
        />
      ) : (
        <p className="bab-help">Nothing to fill in for this bot. Continue when you&apos;re ready.</p>
      );
      break;
    case 'voice':
      heading = 'How should your bot sound?';
      sub = 'Pick a voice. You’ll hear it for real in the Try it step.';
      body = (
        <StepVoice
          voices={voices}
          value={d.draft.voice}
          readOnly={readOnly}
          onChange={(voice) => {
            d.update({ voice });
            onFieldEdited('voice', '');
          }}
        />
      );
      break;
    case 'number':
      heading = 'Which number should it answer?';
      sub = 'Pick one of your free numbers, or decide later.';
      body = <StepNumber bot={bot} readOnly={readOnly} onGoLive={() => goTo('live')} />;
      break;
    case 'try':
      heading = 'Give it a ring';
      sub = 'Call your bot before anyone else does.';
      body = (
        <StepTry
          bot={bot}
          status={status}
          fixes={checkFixes}
          checking={checking}
          readOnly={readOnly}
          onPrepare={prepareTest}
        />
      );
      break;
    case 'live':
      heading = published
        ? ''
        : bot.status === 'live'
          ? bot.has_unpublished_changes ? 'Publish your changes' : 'Your bot is live'
          : 'Ready to go live?';
      sub = published ? '' : 'Here is what callers will experience.';
      body = (
        <StepGoLive
          bot={bot}
          mold={mold}
          draft={d.draft}
          voiceName={voiceName}
          status={status}
          fixes={checkFixes}
          checked={readOnly || (validation.isSuccess && !checking)}
          checking={checking}
          publishing={publish.isPending}
          published={published}
          mayWrite={mayWrite}
          onCheck={() => void prepareTest()}
          onPublish={() => publish.mutate()}
          onPickNumber={() => {
            setPublished(null);
            goTo('number');
          }}
          onBuildAnother={() => navigate('/bots/new')}
        />
      );
      break;
  }

  const showAside = step === 'mold' || step === 'blanks' || step === 'voice' || step === 'number';
  const summary = (
    <ExperienceSummary mold={mold} draft={d.draft} voiceName={voiceName} number={bot.number} />
  );

  return (
    <div className={`bab-builder${showAside ? ' bab-builder--aside' : ''}`}>
      <Stepper items={stepperItems} current={step} onGo={(s) => goTo(s)} />

      <div className="bab-stack" style={{ gap: 14, minWidth: 0 }}>
        {d.restored && (
          <Notice tone="ok">We brought back changes you hadn&apos;t saved yet in this browser. They&apos;re being saved now.</Notice>
        )}
        {readOnly && <Notice>Your sign-in is read-only: you can look through this bot but not change it.</Notice>}
        {step === 'blanks' && d.saveState === 'invalid' && (
          <FixList items={fixes} title="Some answers need a fix before they can be saved:" />
        )}

        <section className="bab-panel" aria-labelledby="bab-step-title">
          <div className="bab-panel-body">
            {heading && (
              <div className="bab-q-head">
                <div className="bab-q-part">
                  {step === 'blanks' && partCount > 1
                    ? `Step ${stepIndex + 1} of ${steps.length} · Part ${part + 1} of ${partCount}`
                    : `Step ${stepIndex + 1} of ${steps.length}`}
                </div>
                <h2 className="bab-q" id="bab-step-title" ref={headingRef} tabIndex={-1}>
                  {heading}
                </h2>
                {sub && <p className="bab-q-sub">{sub}</p>}
              </div>
            )}
            {body}
          </div>
          <div className="bab-actions">
            {hasBack && (
              <Button variant="ghost" icon={<ArrowLeft size={14} aria-hidden="true" />} onClick={onBack}>
                Back
              </Button>
            )}
            <SaveIndicator state={d.saveState} error={d.saveError} issueCount={d.saveIssues.length} onRetry={d.retry} />
            <span className="bab-spacer" />
            {hasNext && step !== 'live' && (
              <Button icon={<ArrowRight size={15} aria-hidden="true" />} onClick={onNext}>
                {nextLabel}
              </Button>
            )}
          </div>
        </section>

        {showAside && <div className="bab-aside-inline bab-panel"><div className="bab-panel-body">{summary}</div></div>}
      </div>

      {showAside && (
        <aside className="bab-builder-aside bab-panel" aria-label="Summary">
          <div className="bab-panel-body">{summary}</div>
        </aside>
      )}
    </div>
  );
}
