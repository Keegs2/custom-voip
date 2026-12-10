/**
 * The Programmable Voice builder's side of the shared canvas: which renderer
 * draws its blocks, and how a new block is made with this product's starting
 * settings.
 */
import type { NodeTypes } from '@xyflow/react';
import { newId } from '../../../flow/model/defaults';
import type { NodeType } from '../../../flow/model/types';
import { useFlowStore } from '../../../flow/store/flowStore';
import type { RFNode } from '../../../flow/store/serialize';
import type { PvFlowBlockType } from '../../../types/pvFlow';
import { FlowBlockNode } from './FlowBlockNode';
import { blockTypeOf, defaultBlock, toCanvasNode } from './graph';

/** The canvas types this product uses, all drawn by the one renderer. Module-level, so its identity is stable. */
export const PV_NODE_TYPES: NodeTypes = {
  entry: FlowBlockNode,
  say: FlowBlockNode,
  play: FlowBlockNode,
  pause: FlowBlockNode,
  menu: FlowBlockNode,
  schedule: FlowBlockNode,
  condition: FlowBlockNode,
  ringGroup: FlowBlockNode,
  record: FlowBlockNode,
  redirect: FlowBlockNode,
  hangup: FlowBlockNode,
};

function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'America/New_York';
  } catch {
    return 'America/New_York';
  }
}

/** Adds a new block of a Programmable Voice type to the canvas store, with this product's starting settings. */
export function addBlock(type: PvFlowBlockType, position: { x: number; y: number }): RFNode {
  const node = toCanvasNode(defaultBlock(type, newId(), position, browserTimeZone()));
  const made: RFNode = { id: node.id, type: node.type, position: node.position, data: node.data };
  useFlowStore.setState({ nodes: [...useFlowStore.getState().nodes, made] });
  return made;
}

/** The canvas's palette-drop hook: the dragged canvas type becomes one of this product's blocks. */
export function addDroppedBlock(canvasType: NodeType, position: { x: number; y: number }): RFNode {
  return addBlock(blockTypeOf(canvasType) ?? 'say', position);
}
