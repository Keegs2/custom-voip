/**
 * The builder's palette: the blocks a flow can be made of, in plain words.
 * Drag one onto the canvas, or click it to add it.
 */
import type { CSSProperties } from 'react';
import { PALETTE_DND_MIME } from '../../../flow/palette/NodePalette';
import { useFlowStore } from '../../../flow/store/flowStore';
import { PV_FLOW_LIMITS, type PvFlowBlockType } from '../../../types/pvFlow';
import { ADVANCED_BLOCKS, BLOCK_WORDS, PALETTE_BLOCKS } from './blocks';
import { addBlock } from './canvasBlocks';
import { canvasTypeOf } from './graph';

function PaletteBlock({ type, full }: { type: PvFlowBlockType; full: boolean }) {
  const words = BLOCK_WORDS[type];
  const Icon = words.icon;

  const add = (): void => {
    const { nodes, setSelected } = useFlowStore.getState();
    // Each click lands a little further along, so blocks added in a row do not hide each other.
    const step = nodes.length % 6;
    const made = addBlock(type, { x: 340 + step * 28, y: 220 + step * 32 });
    setSelected(made.id);
  };

  return (
    <li>
      <button
        type="button"
        className="pvf-palette-block"
        style={{ '--pvf-accent': words.accent } as CSSProperties}
        draggable={!full}
        disabled={full}
        title={words.blurb}
        onDragStart={(event) => {
          event.dataTransfer.setData(PALETTE_DND_MIME, canvasTypeOf(type));
          event.dataTransfer.effectAllowed = 'move';
        }}
        onClick={add}
      >
        <span className="pvf-block-icon" aria-hidden="true">
          <Icon size={14} strokeWidth={2.2} />
        </span>
        <span className="pvf-palette-words">
          <span className="pvf-palette-title">{words.title}</span>
          <span className="pvf-palette-blurb">{words.blurb}</span>
        </span>
      </button>
    </li>
  );
}

export function FlowPalette() {
  const count = useFlowStore((state) => state.nodes.length);
  const full = count >= PV_FLOW_LIMITS.nodes;

  return (
    <nav className="pvf-palette" aria-label="Blocks you can add">
      <h2 className="pvf-side-title">Blocks</h2>
      <p className="pvf-side-help">Drag a block onto the canvas, or click it. Then drag from a dot on one block to the next.</p>
      {full && <p className="pvf-side-help pvf-side-help--warn">This flow has {PV_FLOW_LIMITS.nodes} blocks, the most a flow can hold.</p>}
      <ul className="pvf-palette-list">
        {PALETTE_BLOCKS.map((type) => (
          <PaletteBlock key={type} type={type} full={full} />
        ))}
      </ul>
      <h3 className="pvf-side-title pvf-side-title--sub">Advanced</h3>
      <ul className="pvf-palette-list">
        {ADVANCED_BLOCKS.map((type) => (
          <PaletteBlock key={type} type={type} full={full} />
        ))}
      </ul>
    </nav>
  );
}
