/**
 * <CallFlowCanvas> — the React Flow host.
 *
 * Renders the live `nodes`/`edges` from the flow store onto a pan/zoom canvas
 * with Background, MiniMap and Controls (it follows the app theme). Accepts palette drops
 * (HTML5 DnD → `screenToFlowPosition` → `addNode`) and validates connections
 * (no edges into the Entry node; entry/menu fan-out is allowed).
 *
 * The admin builder renders it with no props. The Programmable Voice builder
 * passes its own block renderers, its own way to make a dropped block, and
 * `readOnly` for a sign-in that may not change anything.
 *
 * React #310: every hook is declared unconditionally at the top of each
 * component, before any early return.
 */
import { useCallback, useEffect } from 'react';
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  BackgroundVariant,
  MiniMap,
  Controls,
  useReactFlow,
  type FitViewOptions,
  type OnMove,
  type IsValidConnection,
  type NodeMouseHandler,
  type NodeTypes,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useTheme } from '../contexts/ThemeContext';
import { useFlowStore } from './store/flowStore';
import { nodeTypes as defaultNodeTypes } from './canvas/nodeTypes';
import { nodeAccent } from './model/palette';
import { PALETTE_DND_MIME } from './palette/NodePalette';
import type { RFNode } from './store/serialize';
import type { NodeType } from './model/types';

/**
 * Overview fit — the builder opens (and re-fits on load) ZOOMED OUT so wide
 * AND tall flows are legible whole. `maxZoom` caps the scale so a brand-new
 * flow (a single Entry node) is shown at a comfortable size instead of being
 * blown up to fill the viewport. `padding` leaves breathing room on all sides.
 */
const OVERVIEW_FIT: FitViewOptions = { padding: 0.28, minZoom: 0.15, maxZoom: 0.85 };

export interface CallFlowCanvasProps {
  /** Block renderers; MUST be a stable (module-level) object. Default: the admin builder's. */
  nodeTypes?: NodeTypes;
  /** Makes the block for a palette drop and adds it to the store. Default: the store's `addNode`. */
  createNode?: (type: NodeType, position: { x: number; y: number }) => RFNode;
  /** Look, pan and select only: nothing can be moved, connected, dropped or deleted. */
  readOnly?: boolean;
  /** Brings one block into view. A new object (any `nonce`) asks again for the same block. */
  focusNode?: { id: string; nonce: number } | null;
}

const DELETE_KEYS = ['Backspace', 'Delete'];

function CanvasInner({ nodeTypes = defaultNodeTypes, createNode, readOnly = false, focusNode = null }: CallFlowCanvasProps) {
  // All hooks first — React #310.
  const { theme } = useTheme();
  const nodes = useFlowStore((s) => s.nodes);
  const edges = useFlowStore((s) => s.edges);
  const onNodesChange = useFlowStore((s) => s.onNodesChange);
  const onEdgesChange = useFlowStore((s) => s.onEdgesChange);
  const onConnect = useFlowStore((s) => s.onConnect);
  const addNode = useFlowStore((s) => s.addNode);
  const setSelected = useFlowStore((s) => s.setSelected);
  const setViewport = useFlowStore((s) => s.setViewport);
  const graphEpoch = useFlowStore((s) => s.graphEpoch);
  const { screenToFlowPosition, fitView } = useReactFlow();

  // Re-fit to an overview whenever a whole graph is swapped in (load / new /
  // reset bump `graphEpoch`). A short delay lets React Flow measure the freshly
  // mounted nodes before fitting; incremental edits don't bump the epoch, so
  // ordinary editing never yanks the viewport.
  useEffect(() => {
    const id = window.setTimeout(() => {
      fitView({ ...OVERVIEW_FIT, duration: 350 });
    }, 60);
    return () => window.clearTimeout(id);
  }, [graphEpoch, fitView]);

  useEffect(() => {
    if (focusNode === null) return;
    void fitView({ nodes: [{ id: focusNode.id }], duration: 300, padding: 1.2, maxZoom: 1 });
  }, [focusNode, fitView]);

  const handleNodeClick = useCallback<NodeMouseHandler<RFNode>>(
    (_event, node) => setSelected(node.id),
    [setSelected],
  );
  const handlePaneClick = useCallback(() => setSelected(null), [setSelected]);
  const handleMoveEnd = useCallback<OnMove>(
    (_event, viewport) => setViewport(viewport),
    [setViewport],
  );

  const handleDragOver = useCallback((event: React.DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
  }, []);

  const handleDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      if (readOnly) return;
      const type = event.dataTransfer.getData(PALETTE_DND_MIME) as NodeType;
      if (!type) return;
      const position = screenToFlowPosition({ x: event.clientX, y: event.clientY });
      const node = (createNode ?? addNode)(type, position);
      setSelected(node.id);
    },
    [addNode, createNode, readOnly, screenToFlowPosition, setSelected],
  );

  // Connections may never terminate on the Entry node (it is source-only) and
  // a node may not connect to itself.
  const isValidConnection = useCallback<IsValidConnection>(
    (conn) => {
      if (conn.source === conn.target) return false;
      const target = useFlowStore.getState().nodes.find((n) => n.id === conn.target);
      return target?.type !== 'entry';
    },
    [],
  );

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      onNodeClick={handleNodeClick}
      onPaneClick={handlePaneClick}
      onMoveEnd={handleMoveEnd}
      onDrop={handleDrop}
      onDragOver={handleDragOver}
      isValidConnection={isValidConnection}
      nodesDraggable={!readOnly}
      nodesConnectable={!readOnly}
      edgesReconnectable={!readOnly}
      colorMode={theme}
      fitView
      fitViewOptions={OVERVIEW_FIT}
      defaultViewport={{ x: 0, y: 0, zoom: 0.75 }}
      minZoom={0.15}
      maxZoom={2}
      deleteKeyCode={readOnly ? null : DELETE_KEYS}
      proOptions={{ hideAttribution: true }}
      style={{ background: 'var(--t-canvas)' }}
    >
      <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="var(--t-line-strong)" />
      <MiniMap
        pannable
        zoomable
        style={{ background: 'var(--t-surface-sunken)', border: '1px solid var(--t-line)' }}
        maskColor="var(--t-surface-sunken)"
        nodeColor={(n) => nodeAccent(n.type as NodeType)}
      />
      <Controls />
    </ReactFlow>
  );
}

export function CallFlowCanvas(props: CallFlowCanvasProps) {
  return (
    <ReactFlowProvider>
      <div style={{ width: '100%', height: '100%' }}>
        <CanvasInner {...props} />
      </div>
    </ReactFlowProvider>
  );
}
