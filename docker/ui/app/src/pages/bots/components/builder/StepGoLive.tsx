/**
 * StepGoLive — the last stop: a checklist, the full "what callers will
 * experience", and Publish (`POST /bots/{id}/publish`).
 *
 * What publishing does (services/bots/store.py `publish`), said up front:
 *   • it stores a new version only when something changed since the last one;
 *   • the bot becomes LIVE when callers can reach it — an inbound bot with a
 *     number, or any bot that places calls; otherwise it stays a draft;
 *   • a paused bot that publishes becomes live again.
 * Binding a number never makes a bot live by itself: this step does.
 */
import { Link } from 'react-router-dom';
import { CircleCheck, CircleAlert, CircleX, PartyPopper, Rocket } from 'lucide-react';
import type { Bot, BotsStatus, Mold } from '../../../../types/bots';
import type { DraftState } from '../../types';
import { Button } from '../../../../components/ui/Button';
import { fmtNumber } from '../../format';
import { ExperienceSummary } from '../ExperienceSummary';
import { FixList, type FixItem } from './chrome';

interface StepGoLiveProps {
  bot: Bot;
  mold: Mold | undefined;
  draft: DraftState;
  voiceName: string;
  status: BotsStatus;
  fixes: readonly FixItem[];
  checked: boolean;
  checking: boolean;
  publishing: boolean;
  published: Bot | null;
  mayWrite: boolean;
  onCheck: () => void;
  onPublish: () => void;
  onPickNumber: () => void;
  onBuildAnother: () => void;
}

/** The publish button's words and what will happen, for the bot as it is now. */
function plan(bot: Bot, outbound: boolean): { label: string; effect: string; nothingToDo: boolean } {
  const reachable = outbound || bot.number !== null;
  if (bot.status === 'live' && !bot.has_unpublished_changes) {
    return { label: 'Already live', effect: 'Everything you changed is already live. Nothing to publish.', nothingToDo: true };
  }
  if (bot.status === 'live') {
    return {
      label: 'Publish changes',
      effect: `Callers keep getting version ${bot.published_version ?? ''} until you publish; then they get your changes straight away.`,
      nothingToDo: false,
    };
  }
  if (bot.status === 'paused') {
    return reachable
      ? { label: 'Publish and resume', effect: 'Publishing turns the bot back on.', nothingToDo: false }
      : { label: 'Publish', effect: 'The bot stays off until it has a number.', nothingToDo: false };
  }
  return reachable
    ? {
        label: 'Go live',
        effect: outbound
          ? 'Once live, you can queue batches of calls from the bot’s page.'
          : `Once live, the bot answers ${fmtNumber(bot.number)}.`,
        nothingToDo: false,
      }
    : {
        label: 'Publish',
        effect: 'Publishing saves this version. The bot starts taking calls once you pick a number and go live.',
        nothingToDo: false,
      };
}

export function StepGoLive({
  bot,
  mold,
  draft,
  voiceName,
  status,
  fixes,
  checked,
  checking,
  publishing,
  published,
  mayWrite,
  onCheck,
  onPublish,
  onPickNumber,
  onBuildAnother,
}: StepGoLiveProps) {
  const outbound = mold?.direction === 'outbound';

  if (published) {
    const live = published.status === 'live';
    return (
      <div className="bab-celebrate" role="status">
        <span className="bab-celebrate-mark"><PartyPopper size={28} aria-hidden="true" /></span>
        <h3 className="bab-q">{live ? `${published.name} is live!` : `${published.name} is published`}</h3>
        <p className="bab-q-sub" style={{ textAlign: 'center' }}>
          {live
            ? outbound
              ? 'It is ready to make calls. Open the bot’s page and queue its first batch of calls.'
              : `Calls to ${fmtNumber(published.number)} are now answered by your bot${status.engine_ready ? '' : ' as soon as the call engine is back online'}.`
            : 'Version saved. Pick a number, then come back here and go live to start taking calls.'}
        </p>
        <div className="bab-row" style={{ justifyContent: 'center' }}>
          <Link to={`/bots/${published.id}${live && outbound ? '?tab=calls' : ''}`} className="dl-btn dl-btn-primary" style={{ textDecoration: 'none' }}>
            {live && outbound ? 'Queue calls' : 'Open the bot’s page'}
          </Link>
          {!live && !outbound && <Button variant="ghost" onClick={onPickNumber}>Pick a number</Button>}
          <Button variant="ghost" onClick={onBuildAnother}>Build another bot</Button>
        </div>
      </div>
    );
  }

  const next = plan(bot, outbound);
  const ready = checked && fixes.length === 0;
  const items: { tone: 'ok' | 'warn' | 'bad'; text: React.ReactNode }[] = [
    !mayWrite
      ? { tone: 'warn', text: 'Your sign-in is read-only, so answers aren’t checked or published here.' }
      : !checked && fixes.length > 0
        ? { tone: 'bad', text: `${fixes.length === 1 ? 'One answer needs' : `${fixes.length} answers need`} a fix (listed above).` }
        : !checked
          ? { tone: 'warn', text: 'Checking your answers… (this waits for your latest changes to save)' }
          : fixes.length === 0
            ? { tone: 'ok', text: 'Every answer is complete.' }
            : { tone: 'bad', text: `${fixes.length === 1 ? 'One answer needs' : `${fixes.length} answers need`} a fix (listed above).` },
    { tone: draft.voice ? 'ok' : 'warn', text: draft.voice ? `Voice: ${voiceName || draft.voice}.` : 'No voice picked: the default voice is used.' },
    outbound
      ? { tone: 'ok', text: 'This bot places calls, so it has no number of its own: you choose the caller ID for each batch of calls.' }
      : bot.number
        ? { tone: 'ok', text: `Answers ${fmtNumber(bot.number)}${bot.status === 'live' ? '.' : ' once it is live.'}` }
        : {
            tone: 'warn',
            text: (
              <>
                No number yet. You can publish now, but the bot takes calls only after you{' '}
                <button type="button" className="bab-linkbtn" onClick={onPickNumber}>pick a number</button> and go live.
              </>
            ),
          },
    status.engine_ready
      ? { tone: 'ok', text: 'The call engine is online.' }
      : { tone: 'warn', text: 'The call engine is offline right now: the bot will start once it is back.' },
  ];

  return (
    <div className="bab-stack">
      <FixList items={fixes} title="Before going live, fix these:" />
      <ul className="bab-checklist" aria-label="Ready to go live?">
        {items.map((it, i) => (
          <li key={i}>
            {it.tone === 'ok' ? (
              <CircleCheck size={16} className="bab-ok-ico" aria-label="Done" />
            ) : it.tone === 'warn' ? (
              <CircleAlert size={16} className="bab-warn-ico" aria-label="Note" />
            ) : (
              <CircleX size={16} className="bab-bad-ico" aria-label="Needs a fix" />
            )}
            <span>{it.text}</span>
          </li>
        ))}
      </ul>

      <div className="bab-item">
        <ExperienceSummary mold={mold} draft={draft} voiceName={voiceName} number={bot.number} showSample={false} />
      </div>

      <p className="bab-help" style={{ fontSize: '0.82rem' }}>{next.effect}</p>
      <div className="bab-row">
        <Button
          icon={<Rocket size={15} aria-hidden="true" />}
          loading={publishing}
          disabled={!mayWrite || !ready || publishing || next.nothingToDo}
          onClick={onPublish}
        >
          {next.label}
        </Button>
        {mayWrite && (
          <Button variant="ghost" onClick={onCheck} loading={checking} disabled={checking}>
            Check again
          </Button>
        )}
        {!mayWrite && <span className="bab-help">Your sign-in is read-only.</span>}
      </div>
    </div>
  );
}
