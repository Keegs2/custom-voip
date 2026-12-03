/**
 * MoldCard — one ready-made bot to pick: icon, name, tagline, what it can do,
 * and (on request) a short sample conversation. A real <button>; selection
 * is announced with aria-pressed and a visible "Chosen" label.
 */
import { useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import type { Mold, MoldCapability } from '../../../types/bots';
import { CUSTOM_MOLD_ID } from '../../../types/bots';
import { MoldIcon } from './bits';
import { SampleDialogue } from './ExperienceSummary';

const CAPABILITY_LABEL: Record<MoldCapability, string> = {
  route: 'Transfers calls',
  collect: 'Takes down details',
  end: 'Wraps up calls',
};

interface MoldCardProps {
  mold: Mold;
  selected?: boolean;
  disabled?: boolean;
  onPick: (mold: Mold) => void;
}

export function MoldCard({ mold, selected = false, disabled = false, onPick }: MoldCardProps) {
  const [showSample, setShowSample] = useState(false);
  const sampleId = `bab-sample-${mold.id}`;
  return (
    <div className="bab-moldwrap">
      <button
        type="button"
        className={`bab-mold${selected ? ' bab-mold--selected' : ''}`}
        aria-pressed={selected}
        disabled={disabled}
        onClick={() => onPick(mold)}
      >
        {selected && (
          <span className="bab-mold-check">
            <Check size={13} aria-hidden="true" /> Chosen
          </span>
        )}
        <span className="bab-mold-head">
          <span className="bab-icon-badge">
            <MoldIcon moldId={mold.id} size={19} />
          </span>
          <span className="bab-mold-name">{mold.name}</span>
        </span>
        <span className="bab-mold-tagline">{mold.tagline || mold.description}</span>
        <span className="bab-tags">
          {mold.direction === 'outbound' && <span className="bab-tag">Makes calls</span>}
          {mold.capabilities
            .filter((c) => c in CAPABILITY_LABEL && c !== 'end')
            .map((c) => (
              <span key={c} className="bab-tag">{CAPABILITY_LABEL[c]}</span>
            ))}
        </span>
      </button>
      {mold.sample_dialogue.length > 0 && (
        <>
          <button
            type="button"
            className="bab-linkbtn bab-small bab-mold-sample"
            aria-expanded={showSample}
            aria-controls={sampleId}
            onClick={() => setShowSample((s) => !s)}
          >
            {showSample ? 'Hide the sample call' : 'See a sample call'}
            <ChevronDown
              size={12}
              aria-hidden="true"
              style={{ flexShrink: 0, transform: showSample ? 'rotate(180deg)' : undefined }}
            />
          </button>
          {showSample && (
            <div id={sampleId} className="bab-item bab-mold-samplepanel">
              <SampleDialogue lines={mold.sample_dialogue} />
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** The developer path, deliberately set apart from the five molds. */
export function DeveloperCard({ selected = false, disabled = false, onPick }: { selected?: boolean; disabled?: boolean; onPick: () => void }) {
  return (
    <button
      type="button"
      className={`bab-mold bab-mold-dev${selected ? ' bab-mold--selected' : ''}`}
      aria-pressed={selected}
      disabled={disabled}
      onClick={onPick}
    >
      {selected && (
        <span className="bab-mold-check">
          <Check size={13} aria-hidden="true" /> Chosen
        </span>
      )}
      <span className="bab-mold-head">
        <span className="bab-icon-badge">
          <MoldIcon moldId={CUSTOM_MOLD_ID} size={19} />
        </span>
        <span className="bab-mold-name">Custom bot (for developers)</span>
      </span>
      <span className="bab-mold-tagline">
        Write your own instructions, routes and details to collect, and get each result on your webhook.
      </span>
      <span className="bab-tags">
        <span className="bab-tag">Answers calls</span>
        <span className="bab-tag">Full control</span>
      </span>
    </button>
  );
}
