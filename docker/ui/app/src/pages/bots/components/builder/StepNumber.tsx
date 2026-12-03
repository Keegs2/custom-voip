/**
 * StepNumber — which of the customer's free numbers an INBOUND bot answers
 * (`GET /bots/numbers/available`, `PUT /bots/{id}/number`), or "decide
 * later". A bot that places calls never gets this step (the server refuses
 * a number for it).
 *
 * Server rules said in the copy (services/bots/store.py `set_number`):
 *   • binding is immediate but does NOT make the bot live — publishing (Go
 *     live) or resuming does; a live bot switched to another number keeps
 *     answering, now on the new one;
 *   • removing the number from a LIVE bot returns it to draft;
 *   • 409 = the number is in use by another bot or product.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Phone, Rocket } from 'lucide-react';
import type { Bot } from '../../../../types/bots';
import { listAvailableNumbers, setBotNumber } from '../../../../api/bots';
import { ApiError } from '../../../../api/client';
import { useToast } from '../../../../components/ui/useToast';
import { Button } from '../../../../components/ui/Button';
import { friendlyError, stateError, useBotKeys } from '../../hooks';
import { fmtNumber } from '../../format';
import { LoadError, Loading, Notice } from '../states';

interface StepNumberProps {
  bot: Bot;
  readOnly: boolean;
  onGoLive: () => void;
}

const LATER = '__later__';

export function StepNumber({ bot, readOnly, onGoLive }: StepNumberProps) {
  const keys = useBotKeys();
  const qc = useQueryClient();
  const { toastOk } = useToast();
  const [problem, setProblem] = useState<string | null>(null);
  const available = useQuery({
    queryKey: keys.numbers(bot.customer_id),
    queryFn: () => listAvailableNumbers(bot.customer_id),
  });
  const bind = useMutation({
    mutationFn: (did: string | null) => setBotNumber(bot.id, did),
    onSuccess: (saved, did) => {
      setProblem(null);
      qc.setQueryData(keys.bot(bot.id), (prev: Bot | undefined) => (prev ? { ...prev, ...saved, answers: prev.answers, developer: prev.developer } : saved));
      void qc.invalidateQueries({ queryKey: ['bots'] });
      toastOk(
        did
          ? saved.status === 'live'
            ? `${saved.name} now answers ${fmtNumber(did)}.`
            : `${fmtNumber(did)} is set. ${saved.name} answers it once you go live.`
          : saved.status === 'draft' && bot.status === 'live'
            ? 'Number removed. The bot is back to draft and takes no calls.'
            : 'Number removed from the bot.',
      );
    },
    onError: (err, did) => {
      if (err instanceof ApiError && err.status === 409) {
        setProblem(
          `${fmtNumber(did ?? '')} was just taken by another product or bot. Pick a different number.`,
        );
        void available.refetch();
      } else {
        setProblem(stateError(err, 'that number'));
      }
    },
  });

  const current = bot.number;
  const options = [
    ...(current ? [{ did: current, label: `${fmtNumber(current)} (this bot’s number now)` }] : []),
    ...(available.data ?? []).filter((n) => n.did !== current),
  ];
  const chosen = bind.isPending ? (bind.variables ?? LATER) : (current ?? LATER);

  const choose = (did: string) => {
    if (readOnly || bind.isPending) return;
    if (did === LATER) {
      if (!current) return;
      if (
        bot.status === 'live' &&
        !window.confirm(
          `Remove ${fmtNumber(current)} from ${bot.name}? The bot stops taking calls right away and goes back to draft until you pick a number and go live again.`,
        )
      ) return;
      bind.mutate(null);
      return;
    }
    if (did === current) return;
    bind.mutate(did);
  };

  return (
    <div className="bab-stack">
      {bot.status === 'live' ? (
        <Notice tone="warn">
          This bot is live: a different number takes effect immediately, and removing the number puts the bot back
          to draft.
        </Notice>
      ) : (
        <Notice>
          Picking a number doesn&apos;t switch the bot on by itself. It starts answering when you go live, in the
          last step{bot.status === 'paused' ? ' (or when you resume it)' : ''}.
        </Notice>
      )}
      {problem && <Notice tone="danger" live>{problem}</Notice>}
      {available.isLoading && <Loading label="Finding your free numbers…" />}
      {available.isError && <LoadError message={friendlyError(available.error, 'your numbers')} onRetry={() => void available.refetch()} />}

      <div className="bab-choices" role="radiogroup" aria-label="Phone number" style={{ gridTemplateColumns: '1fr' }}>
        {options.map((n) => {
          const on = chosen === n.did;
          return (
            <label key={n.did} className={`bab-choice${on ? ' bab-choice--on' : ''}`}>
              <input type="radio" name="bab-number" checked={on} disabled={readOnly || bind.isPending} onChange={() => choose(n.did)} />
              <span className="bab-radio-dot" aria-hidden="true" />
              <Phone size={15} aria-hidden="true" className="bab-muted" style={{ marginTop: 1 }} />
              <span>
                {/* The server's label already includes the written number (and the place). */}
                <span className="bab-choice-title" style={{ display: 'block' }}>{n.label || fmtNumber(n.did)}</span>
                {!n.label && <span className="bab-choice-sub bab-mono">{n.did}</span>}
              </span>
            </label>
          );
        })}
        <label className={`bab-choice${chosen === LATER ? ' bab-choice--on' : ''}`}>
          <input type="radio" name="bab-number" checked={chosen === LATER} disabled={readOnly || bind.isPending} onChange={() => choose(LATER)} />
          <span className="bab-radio-dot" aria-hidden="true" />
          <span>
            <span className="bab-choice-title" style={{ display: 'block' }}>Decide later</span>
            <span className="bab-choice-sub">
              You can still build, test and publish. The bot takes calls once it has a number and is live.
            </span>
          </span>
        </label>
      </div>

      {available.data && available.data.length === 0 && !current && (
        <Notice>
          You don&apos;t have a free number right now: every number on your account is already used by another
          product or bot. Ask your Granite administrator to assign a new number to your account; it will show up
          here. Meanwhile choose <strong>Decide later</strong> and carry on.
        </Notice>
      )}
      {bind.isPending && <p className="bab-help" role="status">Saving your choice…</p>}
      {current && bot.status !== 'live' && !readOnly && (
        <div className="bab-row">
          <Button variant="ghost" icon={<Rocket size={14} aria-hidden="true" />} onClick={onGoLive}>
            Go to Go live
          </Button>
          <span className="bab-help">The bot answers {fmtNumber(current)} once it is live.</span>
        </div>
      )}
    </div>
  );
}
