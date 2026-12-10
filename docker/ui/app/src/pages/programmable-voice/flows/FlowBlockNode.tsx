/**
 * How the Programmable Voice builder draws a block on the shared canvas. One
 * renderer serves every block: its title, icon, summary and exits come from
 * `blocks.ts`, read through the graph adapter, so the canvas shows the same
 * words as the settings and the list.
 *
 * React #310: every hook is above the early return.
 */
import { memo, useContext, type CSSProperties } from 'react';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import { AlertTriangle, XCircle } from 'lucide-react';
import { IN_HANDLE } from '../../../flow/canvas/handles';
import { useFlowStore } from '../../../flow/store/flowStore';
import type { RFNode } from '../../../flow/store/serialize';
import { BlockProblemsContext } from './blockProblems';
import { BLOCK_WORDS, blockExits, blockName, blockSummary } from './blocks';
import { canvasHandleOf, toGraphNode } from './graph';

function FlowBlockNodeImpl({ id, type, data, selected }: NodeProps<RFNode>) {
  const problems = useContext(BlockProblemsContext);
  const chosen = useFlowStore((state) => state.selectedId === id);
  const block = toGraphNode({ id, type, position: { x: 0, y: 0 }, data });
  if (block === null) return null;

  const words = BLOCK_WORDS[block.type];
  const Icon = words.icon;
  const problem = problems.get(block.id);
  const menuKeys = data.config.type === 'menu' ? data.config.digits : [];
  const exits = blockExits(block.type, menuKeys);
  const plainExit = exits.length === 1 && exits[0].label === '';
  const named = blockName(block);

  return (
    <div
      className={`pvf-block${selected || chosen ? ' pvf-block--selected' : ''}${block.type === 'start' ? ' pvf-block--start' : ''}${problem === undefined ? '' : ` pvf-block--${problem}`}`}
      style={{ '--pvf-accent': words.accent } as CSSProperties}
    >
      {block.type !== 'start' && <Handle type="target" id={IN_HANDLE} position={Position.Top} className="pvf-handle" />}
      <div className="pvf-block-head">
        <span className="pvf-block-icon" aria-hidden="true">
          <Icon size={14} strokeWidth={2.2} />
        </span>
        <span className="pvf-block-title">{named}</span>
        {problem !== undefined && (
          <span className={`pvf-block-mark pvf-block-mark--${problem}`} title={problem === 'error' ? 'Needs fixing before you publish' : 'Worth a look'}>
            {problem === 'error' ? <XCircle size={14} aria-hidden="true" /> : <AlertTriangle size={14} aria-hidden="true" />}
            <span className="pv-sr">{problem === 'error' ? 'Needs fixing' : 'Worth a look'}</span>
          </span>
        )}
      </div>
      <div className="pvf-block-body">
        {named !== words.title && <span className="pvf-block-kind">{words.title}</span>}
        <span className="pvf-block-summary">{blockSummary(block)}</span>
      </div>
      {!plainExit && exits.length > 0 && (
        <ul className="pvf-exits">
          {exits.map((exit) => (
            <li key={exit.handle} className={`pvf-exit${exit.quiet ? ' pvf-exit--quiet' : ''}`}>
              <span>{exit.label}</span>
              <Handle
                type="source"
                id={canvasHandleOf(block.type, exit.handle) ?? exit.handle}
                position={Position.Right}
                className={`pvf-handle${exit.quiet ? ' pvf-handle--quiet' : ''}`}
              />
            </li>
          ))}
        </ul>
      )}
      {plainExit && (
        <Handle
          type="source"
          id={canvasHandleOf(block.type, exits[0].handle) ?? exits[0].handle}
          position={Position.Bottom}
          className="pvf-handle"
        />
      )}
    </div>
  );
}

export const FlowBlockNode = memo(FlowBlockNodeImpl);
