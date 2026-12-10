/**
 * The flow builder (`/programmable-voice/flows/:flowId`) — a full-screen
 * page of its own, outside the app layout like the other canvas pages, and
 * loaded only when a flow is opened (it is the default export so the route
 * can `React.lazy` it, keeping the canvas out of the main bundle).
 *
 * It reuses the shared canvas (`src/flow/CallFlowCanvas` and its store) with
 * a customer shell: this product's blocks, settings and checks, and none of
 * the admin tool's setup. The draft saves itself; publishing makes it live.
 *
 * Whose flow: the same scope as the rest of Programmable Voice (`scope.ts`).
 * The builder is keyed by customer and flow, so changing either (a link, or
 * "View as Customer") unmounts it, which saves and empties the canvas store.
 *
 * React #310: every hook is above any early return, in each component.
 */
import { useCallback, useMemo, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Link, useParams } from 'react-router-dom';
import { Building2, ChevronLeft, History, MonitorSmartphone, PhoneCall, Redo2, Undo2, Workflow } from 'lucide-react';
import { newIdempotencyKey, publishFlow, pvFlowIssues } from '../../../api/pv';
import { Sidebar } from '../../../components/layout/Sidebar';
import { Button } from '../../../components/ui/Button';
import { useToast } from '../../../components/ui/useToast';
import { CallFlowCanvas } from '../../../flow/CallFlowCanvas';
import { useFlowStore, useFlowTemporal } from '../../../flow/store/flowStore';
import { PV_FLOW_LIMITS, type PvFlow, type PvFlowGraph, type PvFlowIssue } from '../../../types/pvFlow';
import { Notice, Pill, Problem, Working } from '../components/bits';
import { isNotFound } from '../errors';
import { PV_HOME, PvScopeContext, usePvLink, usePvScope, usePvScopeValue } from '../scope';
import { BlockSettings } from './BlockSettings';
import { FlowIssuesPanel } from './FlowIssuesPanel';
import { FlowPalette } from './FlowPalette';
import { FlowTestCallModal } from './FlowTestCallModal';
import { FlowVersionsModal } from './FlowVersionsModal';
import { BLOCK_WORDS, blockName, blockSummary } from './blocks';
import { BlockProblemsContext } from './blockProblems';
import { PV_NODE_TYPES, addDroppedBlock } from './canvasBlocks';
import { checkGraph, fieldKey, mergeIssues, settingId } from './checks';
import { toGraph } from './graph';
import { useFlow, useFlowAnswered, useFlowKeys } from './hooks';
import { useFlowDraft, type FlowDraft } from './useFlowDraft';
import '../../../styles/pv.css';
import '../../../styles/pv-flow.css';

/** The builder needs about this much room; below it the flow is shown as a list. */
const WIDE_QUERY = '(min-width: 900px)';

function useWide(): boolean {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia(WIDE_QUERY);
      query.addEventListener('change', notify);
      return () => query.removeEventListener('change', notify);
    },
    () => window.matchMedia(WIDE_QUERY).matches,
    () => true,
  );
}

function BackToFlows() {
  const link = usePvLink();
  return (
    <Link to={link('/flows')} className="pv-back">
      <ChevronLeft size={15} strokeWidth={2.2} aria-hidden="true" />
      Flows
    </Link>
  );
}

function FlowStatus({ flow }: { flow: PvFlow }) {
  const live = flow.liveVersion !== null || flow.status === 'live';
  return (
    <span className="pvf-status">
      <Pill tone={live ? 'ok' : 'neutral'}>{live ? 'Live' : 'Not published'}</Pill>
      {live && flow.hasUnpublishedChanges && <Pill tone="warn">Unpublished changes</Pill>}
    </span>
  );
}

/* ─── The builder ──────────────────────────────────────────────────────── */

function SaveLine({ draft, readOnly }: { draft: FlowDraft; readOnly: boolean }) {
  if (readOnly) return <span className="pvf-save">Read-only</span>;
  return (
    <span className={`pvf-save pvf-save--${draft.save}`} role="status">
      {draft.save === 'saving' && 'Saving…'}
      {draft.save === 'saved' && 'Saved'}
      {draft.save === 'error' && (
        <>
          Couldn’t save
          <button type="button" className="pvf-save-retry" onClick={() => void draft.flush()}>
            Try again
          </button>
        </>
      )}
    </span>
  );
}

function FlowBuilder({ initial }: { initial: PvFlow }) {
  // ALL hooks unconditionally at the top (React #310).
  const { apiCustomer, mayWrite } = usePvScope();
  const { toastOk } = useToast();
  const answered = useFlowAnswered();
  const queryClient = useQueryClient();
  const keys = useFlowKeys();
  const flow = useFlow(initial.id).data ?? initial;
  const draft = useFlowDraft(initial, mayWrite);
  const nodes = useFlowStore((state) => state.nodes);
  const edges = useFlowStore((state) => state.edges);
  const setSelected = useFlowStore((state) => state.setSelected);
  const undo = useFlowTemporal((state) => state.undo);
  const redo = useFlowTemporal((state) => state.redo);
  const canUndo = useFlowTemporal((state) => state.pastStates.length > 0);
  const canRedo = useFlowTemporal((state) => state.futureStates.length > 0);
  const [dialog, setDialog] = useState<'versions' | 'test' | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [publishFailure, setPublishFailure] = useState<unknown>(null);
  // What a refused publish listed, for as long as the flow has not been answered anew by the API.
  const [refused, setRefused] = useState<{ flow: PvFlow; issues: PvFlowIssue[] } | null>(null);
  const [focus, setFocus] = useState<{ id: string; nonce: number } | null>(null);
  const [testTo, setTestTo] = useState('');

  const graph = useMemo<PvFlowGraph>(() => toGraph(nodes, edges, undefined), [nodes, edges]);
  const issues = useMemo(() => {
    const known = new Set(graph.nodes.map((node) => node.id));
    let fromApi = flow.issues;
    if (draft.saveIssues.length > 0) fromApi = draft.saveIssues;
    else if (refused !== null && refused.flow === flow) fromApi = refused.issues;
    return mergeIssues(
      checkGraph(graph),
      fromApi.filter((issue) => issue.nodeId === null || known.has(issue.nodeId)),
    );
  }, [graph, flow, refused, draft.saveIssues]);
  const blockProblems = useMemo(() => {
    const worst = new Map<string, 'error' | 'warning'>();
    for (const issue of issues) {
      if (issue.nodeId !== null && worst.get(issue.nodeId) !== 'error') worst.set(issue.nodeId, issue.level);
    }
    return worst;
  }, [issues]);
  const names = useMemo(() => new Map(graph.nodes.map((node) => [node.id, blockName(node)])), [graph]);
  const errorCount = issues.filter((issue) => issue.level === 'error').length;

  const openIssue = useCallback(
    (issue: PvFlowIssue): void => {
      if (issue.nodeId === null) return;
      setSelected(issue.nodeId);
      setFocus({ id: issue.nodeId, nonce: Date.now() });
      const field = fieldKey(issue.field);
      // The settings of the block are drawn first; then the setting takes the focus.
      if (field !== null) window.setTimeout(() => document.getElementById(settingId(field))?.focus(), 80);
    },
    [setSelected],
  );

  async function publish(): Promise<void> {
    if (publishing) return;
    setPublishing(true);
    setPublishFailure(null);
    setRefused(null);
    try {
      if (!(await draft.flush())) return;
      const published = await publishFlow(apiCustomer, initial.id, newIdempotencyKey());
      answered(published, { numbers: true, versions: true });
      setRefused(null);
      toastOk(
        published.numbers.length > 0
          ? 'Published. Calls to the numbers that use this flow follow it from now on.'
          : 'Published. Choose the flow on a number, or place a call with it.',
      );
    } catch (error) {
      const listed = pvFlowIssues(error);
      if (listed !== null && listed.length > 0) {
        // The save just before may have answered a newer flow than the one this render holds.
        const latest = queryClient.getQueryData<PvFlow>(keys.flow(initial.id)) ?? flow;
        setRefused({ flow: latest, issues: listed });
        const first = listed.find((issue) => issue.nodeId !== null && issue.level === 'error');
        if (first !== undefined) openIssue(first);
      } else {
        setPublishFailure(error);
      }
    } finally {
      setPublishing(false);
    }
  }

  const live = flow.liveVersion !== null || flow.status === 'live';
  const nothingNew = live && !flow.hasUnpublishedChanges && draft.save === 'saved';
  const refusedNow = refused !== null && refused.flow === flow;

  return (
    <div className="pvf-builder">
      <header className="pvf-bar">
        <div className="pvf-bar-id">
          <BackToFlows />
          <div className="pvf-name-wrap">
            <label className="pv-sr" htmlFor="pvf-flow-name">Flow name</label>
            <input
              id="pvf-flow-name"
              className="pvf-name-input"
              type="text"
              autoComplete="off"
              maxLength={PV_FLOW_LIMITS.name}
              disabled={!mayWrite}
              aria-invalid={draft.nameProblem !== null}
              aria-describedby={draft.nameProblem === null ? undefined : 'pvf-flow-name-problem'}
              value={draft.name}
              onChange={(event) => draft.setName(event.target.value)}
            />
            {draft.nameProblem !== null && (
              <p id="pvf-flow-name-problem" className="pv-field-error pvf-name-problem" role="alert">
                {draft.nameProblem}
              </p>
            )}
          </div>
          <FlowStatus flow={flow} />
          <SaveLine draft={draft} readOnly={!mayWrite} />
        </div>
        <div className="pvf-bar-actions">
          {mayWrite && (
            <>
              <button type="button" className="pvf-icon-btn" aria-label="Undo" title="Undo" disabled={!canUndo} onClick={() => undo()}>
                <Undo2 size={15} aria-hidden="true" />
              </button>
              <button type="button" className="pvf-icon-btn" aria-label="Redo" title="Redo" disabled={!canRedo} onClick={() => redo()}>
                <Redo2 size={15} aria-hidden="true" />
              </button>
            </>
          )}
          <Button variant="ghost" size="sm" icon={<History size={14} aria-hidden="true" />} onClick={() => setDialog('versions')}>
            Versions
          </Button>
          {mayWrite && (
            <>
              <Button variant="ghost" size="sm" icon={<PhoneCall size={14} aria-hidden="true" />} onClick={() => setDialog('test')}>
                Call my phone with this flow
              </Button>
              <Button
                size="sm"
                loading={publishing}
                disabled={nothingNew}
                title={nothingNew ? 'The live version is the same as what is on the canvas.' : undefined}
                onClick={() => void publish()}
              >
                {live ? 'Publish changes' : 'Publish'}
              </Button>
            </>
          )}
        </div>
      </header>

      {(draft.save === 'error' || publishFailure !== null || refusedNow || !mayWrite) && (
        <div className="pvf-notes">
          {!mayWrite && <Notice>Your sign-in is read-only: you can look at this flow, but not change or publish it.</Notice>}
          {draft.save === 'error' && <Problem error={draft.saveError} lead="Your latest changes are not saved yet." />}
          {refusedNow && (
            <Notice tone="danger" live>
              <strong>Not published.</strong> {errorCount === 1 ? 'One thing needs' : 'A few things need'} fixing first.
              They are listed under Checks; choose one to go to it.
            </Notice>
          )}
          {publishFailure !== null && !refusedNow && <Problem error={publishFailure} lead="The flow was not published." />}
        </div>
      )}

      <div className={`pvf-work${mayWrite ? '' : ' pvf-work--readonly'}`}>
        {mayWrite && <FlowPalette />}
        <div className="pvf-canvas">
          <BlockProblemsContext value={blockProblems}>
            <CallFlowCanvas nodeTypes={PV_NODE_TYPES} createNode={addDroppedBlock} readOnly={!mayWrite} focusNode={focus} />
          </BlockProblemsContext>
        </div>
        <aside className="pvf-side">
          <div className="pvf-side-scroll">
            <BlockSettings issues={issues} readOnly={!mayWrite} />
          </div>
          <FlowIssuesPanel issues={issues} blockNameOf={(nodeId) => names.get(nodeId) ?? null} onOpen={openIssue} />
        </aside>
      </div>

      {dialog === 'versions' && (
        <FlowVersionsModal
          flowId={initial.id}
          flush={draft.flush}
          onClose={() => setDialog(null)}
          onRestored={(restored, version) => {
            draft.reload(restored);
            answered(restored, { versions: true });
            setRefused(null);
            setPublishFailure(null);
            setDialog(null);
            toastOk(`Version ${version} is now your draft. Publish to make it live.`);
          }}
        />
      )}
      {dialog === 'test' && (
        <FlowTestCallModal
          flowId={initial.id}
          errors={errorCount}
          flush={draft.flush}
          rememberedTo={testTo}
          onRemember={setTestTo}
          onClose={() => setDialog(null)}
        />
      )}
    </div>
  );
}

/* ─── Too narrow for the canvas: the flow as a list ────────────────────── */

function FlowOutline({ flow }: { flow: PvFlow }) {
  return (
    <div className="pvf-narrow">
      <BackToFlows />
      <div className="pvf-narrow-head">
        <h1 className="pvf-narrow-title">{flow.name}</h1>
        <FlowStatus flow={flow} />
      </div>
      <Notice>
        <strong>The builder needs a larger screen.</strong> Open this flow on a computer, or make this window wider,
        to change it. Below is what the flow is made of.
      </Notice>
      <ul className="pvf-outline">
        {flow.graph.nodes.map((node) => {
          const Icon = BLOCK_WORDS[node.type].icon;
          return (
            <li key={node.id} className="pvf-outline-row">
              <span className="pvf-block-icon" aria-hidden="true">
                <Icon size={14} strokeWidth={2.2} />
              </span>
              <span>
                <span className="pv-strong">{blockName(node)}</span>
                <span className="pv-cell-sub">{blockSummary(node)}</span>
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/* ─── Loading one flow ─────────────────────────────────────────────────── */

function State({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <div className="pvf-center">
      <div className="pv-state">
        <div className="pv-state-icon" aria-hidden="true">{icon}</div>
        <h1 className="pv-state-title">{title}</h1>
        <p className="pv-state-body">{children}</p>
      </div>
    </div>
  );
}

function FlowLoader({ flowId, wide }: { flowId: string; wide: boolean }) {
  // ALL hooks unconditionally at the top (React #310).
  const link = usePvLink();
  const flow = useFlow(flowId);

  if (flow.data === undefined) {
    if (isNotFound(flow.error)) {
      return (
        <State icon={<Workflow size={22} />} title="This flow was not found">
          There is no such flow on this account. It may have been deleted.{' '}
          <Link to={link('/flows')} className="pv-link">Back to your flows</Link>
        </State>
      );
    }
    return (
      <div className="pvf-center">
        <div className="pvf-center-box">
          <BackToFlows />
          {flow.error !== null ? (
            <>
              <Problem error={flow.error} lead="The flow could not be loaded." />
              <Button variant="ghost" size="sm" onClick={() => void flow.refetch()}>
                Try again
              </Button>
            </>
          ) : (
            <Working label="Loading the flow…" />
          )}
        </div>
      </div>
    );
  }
  // The builder keeps the flow as it was first read; later answers reach it through the query.
  return wide ? <FlowBuilder initial={flow.data} /> : <FlowOutline flow={flow.data} />;
}

export default function FlowBuilderPage() {
  // ALL hooks unconditionally at the top (React #310).
  const scope = usePvScopeValue();
  const { flowId = '' } = useParams();
  const wide = useWide();

  return (
    <div className="pvf-page">
      <Sidebar />
      <div className="sidebar-offset pvf-page-main">
        <div className="dl-scope pv-scope pvf-page-scope">
          <PvScopeContext value={scope}>
            {scope.customerId === undefined ? (
              <State icon={scope.picksCustomer ? <Building2 size={22} /> : <MonitorSmartphone size={22} />} title={scope.picksCustomer ? 'Choose a customer' : 'No customer on this sign-in'}>
                {scope.picksCustomer
                  ? 'A flow belongs to one customer. Pick the customer on the Programmable Voice page, then open the flow from their Flows tab. '
                  : 'This sign-in is not linked to a customer, so there is no flow to show. '}
                <Link to={PV_HOME} className="pv-link">Go to Programmable Voice</Link>
              </State>
            ) : (
              // Keyed by customer and flow: a change of either saves, empties the canvas store and starts clean.
              <FlowLoader key={`${scope.customerId}:${flowId}`} flowId={flowId} wide={wide} />
            )}
          </PvScopeContext>
        </div>
      </div>
    </div>
  );
}
