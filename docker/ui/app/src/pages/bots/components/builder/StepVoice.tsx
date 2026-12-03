/**
 * StepVoice — pick one of the voices (`GET /bots/voices`), recommended first,
 * then grouped. A radio group of cards: arrow keys move within it natively.
 */
import { useMemo } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import type { Voice } from '../../../../types/bots';
import { friendlyError } from '../../hooks';
import { LoadError, Loading, Notice } from '../states';

interface StepVoiceProps {
  voices: UseQueryResult<Voice[]>;
  value: string;
  onChange: (voiceId: string) => void;
  readOnly: boolean;
}

function groupName(gender: string): string {
  const g = gender.toLowerCase();
  if (g.startsWith('f')) return 'Female voices';
  if (g.startsWith('m')) return 'Male voices';
  return 'More voices';
}

export function StepVoice({ voices, value, onChange, readOnly }: StepVoiceProps) {
  const groups = useMemo(() => {
    const list = voices.data ?? [];
    const recommended = list.filter((v) => v.recommended);
    const rest = list.filter((v) => !v.recommended);
    const out: { title: string; items: Voice[] }[] = [];
    if (recommended.length) out.push({ title: 'Recommended', items: recommended });
    const byGroup = new Map<string, Voice[]>();
    for (const v of rest) byGroup.set(groupName(v.gender), [...(byGroup.get(groupName(v.gender)) ?? []), v]);
    for (const title of ['Female voices', 'Male voices', 'More voices']) {
      const items = byGroup.get(title);
      if (items?.length) out.push({ title, items: [...items].sort((a, b) => a.name.localeCompare(b.name)) });
    }
    return out;
  }, [voices.data]);

  if (voices.isLoading) return <Loading label="Loading voices…" />;
  if (voices.isError) {
    return (
      <div className="bab-stack">
        <LoadError message={friendlyError(voices.error, 'the voices')} onRetry={() => void voices.refetch()} />
        {value && (
          <Notice>
            Your bot keeps its current voice, <strong>{value}</strong>, until you pick another. You can carry on.
          </Notice>
        )}
      </div>
    );
  }

  const known = (voices.data ?? []).some((v) => v.id === value);

  return (
    <div className="bab-stack" style={{ gap: 4 }}>
      {value && !known && (
        <Notice tone="warn">
          This bot&apos;s voice, <strong>{value}</strong>, isn&apos;t offered any more. Pick one below.
        </Notice>
      )}
      <div role="radiogroup" aria-label="Voice">
        {groups.map((g) => (
          <section key={g.title} className="bab-voice-group" aria-label={g.title}>
            <h3 className="bab-sublabel">{g.title}</h3>
            <div className="bab-voice-grid">
              {g.items.map((v) => {
                const on = v.id === value;
                return (
                  <label key={`${g.title}-${v.id}`} className={`bab-choice${on ? ' bab-choice--on' : ''}`}>
                    <input
                      type="radio"
                      name="bab-voice"
                      value={v.id}
                      checked={on}
                      disabled={readOnly}
                      onChange={() => onChange(v.id)}
                    />
                    <span className="bab-radio-dot" aria-hidden="true" />
                    <span>
                      <span className="bab-choice-title" style={{ display: 'block' }}>{v.name}</span>
                      <span className="bab-choice-sub">
                        {[v.character, v.gender].filter(Boolean).join(' · ')}
                        {on && <span className="bab-sr"> (selected)</span>}
                      </span>
                    </span>
                  </label>
                );
              })}
            </div>
          </section>
        ))}
      </div>
    </div>
  );
}
