/**
 * OverviewTab — status in words, number, voice, the test code, versions,
 * and what callers experience with the saved draft. Pause / resume and
 * "publish changes" live in the page header; this tab explains them.
 */
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import type { Bot, Mold } from '../../../../types/bots';
import { getBotTest, listBotVersions } from '../../../../api/bots';
import { useBotKeys } from '../../hooks';
import { fmtNumber, fmtWhen, statusSentence } from '../../format';
import { asDeveloper } from '../../values';
import { StatusPill } from '../bits';
import { ExperienceSummary } from '../ExperienceSummary';
import { Notice } from '../states';

interface OverviewTabProps {
  bot: Bot;
  mold: Mold | undefined;
  voiceName: string;
  mayWrite: boolean;
  makesCalls: boolean;
}

export function OverviewTab({ bot, mold, voiceName, mayWrite, makesCalls }: OverviewTabProps) {
  const keys = useBotKeys();
  const versions = useQuery({ queryKey: keys.versions(bot.id), queryFn: () => listBotVersions(bot.id), retry: false });
  const test = useQuery({ queryKey: keys.test(bot.id), queryFn: () => getBotTest(bot.id), retry: false });
  const edit = (step: string) => `/bots/${bot.id}/edit?step=${step}`;
  const draft = {
    name: bot.name,
    voice: bot.voice,
    answers: bot.answers,
    developer: bot.mode === 'developer' ? asDeveloper(bot.developer) : null,
    include_transcript: bot.include_transcript === true,
  };

  return (
    <div className="dl-grid2">
      <div className="bab-stack">
        {bot.has_unpublished_changes && bot.published_version !== null && (
          <Notice tone="warn">
            <strong>You have changes that aren&apos;t published yet.</strong>{' '}
            {bot.status === 'live' ? `Callers still get version ${bot.published_version}. ` : ''}
            {mayWrite && <Link to={edit('live')}>Review and publish them</Link>}
          </Notice>
        )}
        <div className="dl-panel">
          <div className="dl-panel-head">
            <span className="dl-panel-title">Status</span>
            <StatusPill status={bot.status} />
          </div>
          <div className="dl-panel-body bab-stack" style={{ gap: 4 }}>
            <p className="bab-help" style={{ fontSize: '0.82rem' }}>{statusSentence(bot, makesCalls)}</p>
            <div className="dl-kv">
              <span className="dl-kv-label">Phone number</span>
              <span className="dl-kv-value">
                {makesCalls ? (
                  'None: it places calls (caller ID chosen per batch)'
                ) : bot.number ? (
                  <span className="bab-mono">{fmtNumber(bot.number)}</span>
                ) : mayWrite ? (
                  <Link to={edit('number')}>Pick a number</Link>
                ) : (
                  'None yet'
                )}
              </span>
            </div>
            <div className="dl-kv">
              <span className="dl-kv-label">Voice</span>
              <span className="dl-kv-value">{voiceName || bot.voice || 'Default'}</span>
            </div>
            <div className="dl-kv">
              <span className="dl-kv-label">Published version</span>
              <span className="dl-kv-value">{bot.published_version ?? 'Not published yet'}</span>
            </div>
            <div className="dl-kv">
              <span className="dl-kv-label">Test code (runs your latest changes)</span>
              <span className="dl-kv-value bab-mono">{test.data?.dial ?? (test.isError ? '—' : '…')}</span>
            </div>
            <div className="dl-kv">
              <span className="dl-kv-label">Last changed</span>
              <span className="dl-kv-value">{fmtWhen(bot.updated_at)}</span>
            </div>
          </div>
        </div>

        <div className="dl-panel">
          <div className="dl-panel-head">
            <span className="dl-panel-title">Versions</span>
            {versions.data && <span className="dl-count">{versions.data.length}</span>}
          </div>
          <div className="dl-panel-body">
            {versions.isLoading && <p className="bab-help">Loading…</p>}
            {versions.isError && <p className="bab-help">Versions couldn&apos;t load right now.</p>}
            {versions.data && versions.data.length === 0 && (
              <p className="bab-help">Nothing published yet. Each time you publish, a version is kept here.</p>
            )}
            {versions.data && versions.data.length > 0 && (
              <ul className="bab-xp-list">
                {[...versions.data]
                  .sort((a, b) => b.version - a.version)
                  .map((v) => (
                    <li key={v.version} className="bab-xp-item">
                      <span className="bab-strong" style={{ minWidth: 86 }}>Version {v.version}</span>
                      <span>
                        {fmtWhen(v.published_at)}
                        {v.published_by !== null && v.published_by !== undefined && v.published_by !== '' && (
                          <span className="bab-faint"> · by {String(v.published_by)}</span>
                        )}
                        {v.version === bot.published_version && <span className="bab-faint"> · callers get this one</span>}
                      </span>
                    </li>
                  ))}
              </ul>
            )}
          </div>
        </div>
      </div>

      <div className="dl-panel">
        <div className="dl-panel-head">
          <span className="dl-panel-title">{bot.has_unpublished_changes ? 'Your latest changes' : 'Callers experience'}</span>
          {mayWrite && (
            <Link to={edit('blanks')} className="bab-small" style={{ marginLeft: 'auto' }}>
              Edit
            </Link>
          )}
        </div>
        <div className="dl-panel-body">
          <ExperienceSummary mold={mold} draft={draft} voiceName={voiceName} number={bot.number} />
        </div>
      </div>
    </div>
  );
}
