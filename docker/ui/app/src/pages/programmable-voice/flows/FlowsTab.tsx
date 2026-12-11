/**
 * Flows — the call flows a customer has built: what each is called, whether
 * it is live, which numbers use it and when it last changed. A flow is opened
 * in the builder (a page of its own, loaded only when it is opened).
 */
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Workflow } from 'lucide-react';
import { pvErrorCode } from '../../../api/pv';
import { Button } from '../../../components/ui/Button';
import { useToast } from '../../../components/ui/useToast';
import { PV_FLOW_LIMITS, type PvFlowSummary, type PvFlowTemplate } from '../../../types/pvFlow';
import { ConfirmModal } from '../../admin/user-detail/components/ConfirmModal';
import { Empty, Notice, Panel, Pill, ReadState } from '../components/bits';
import { describePvError } from '../errors';
import { ago, phone } from '../format';
import { useNow } from '../hooks';
import { usePvLink, usePvScope } from '../scope';
import { NewFlowModal } from './NewFlowModal';
import { useFlowChanges, useFlowTemplates, useFlows } from './hooks';
import { flowPath } from './paths';
import '../../../styles/pv-flow.css';

type Dialog = { kind: 'new'; template: string | null } | { kind: 'delete'; flow: PvFlowSummary };

function inUseWords(numbers: string[]): string {
  if (numbers.length === 1) return `This flow answers ${phone(numbers[0])}.`;
  return `This flow answers ${numbers.length} of your numbers.`;
}

function StatusCell({ flow }: { flow: PvFlowSummary }) {
  const live = flow.liveVersion !== null || flow.status === 'live';
  return (
    <span className="pvf-status">
      <Pill tone={live ? 'ok' : 'neutral'}>{live ? 'Live' : 'Draft'}</Pill>
      {live && flow.hasUnpublishedChanges && <Pill tone="warn">Unpublished changes</Pill>}
    </span>
  );
}

function Templates({ templates, onPick }: { templates: PvFlowTemplate[]; onPick: (key: string) => void }) {
  return (
    <ul className="pvf-templates">
      {templates.map((template) => (
        <li key={template.key}>
          <button type="button" className="pvf-template" onClick={() => onPick(template.key)}>
            <span className="pvf-template-name">{template.name}</span>
            {template.description !== '' && <span className="pvf-template-text">{template.description}</span>}
            <span className="pvf-template-go">Start with this</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

export function FlowsTab() {
  // ALL hooks unconditionally at the top (React #310).
  const { mayWrite } = usePvScope();
  const link = usePvLink();
  const navigate = useNavigate();
  const { toastOk, toastErr } = useToast();
  const flows = useFlows();
  const templates = useFlowTemplates(mayWrite);
  const { duplicate, remove } = useFlowChanges();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const now = useNow(false);

  const rows = flows.data ?? [];
  const full = rows.length >= PV_FLOW_LIMITS.flows;
  const closeDialog = (): void => {
    remove.reset();
    setDialog(null);
  };

  const copy = (flow: PvFlowSummary): void => {
    duplicate.mutate(flow.id, {
      onSuccess: (made) => toastOk(`Copied as “${made.name}”.`),
      onError: (error) => toastErr(`The flow was not copied. ${describePvError(error).message}`),
    });
  };

  const deleting = dialog?.kind === 'delete' ? dialog.flow : null;
  const refusedInUse = remove.error !== null && pvErrorCode(remove.error) === 'flow_in_use';
  const inUse = deleting !== null && (deleting.numbers.length > 0 || refusedInUse);

  return (
    <>
      <Panel
        title="Flows"
        sub="Build how a call is handled by connecting blocks: speak a message, ask for a key press, forward the call, take a message. Publish a flow, then choose it on a number or when you place a call."
        actions={
          mayWrite && rows.length > 0 ? (
            <Button size="sm" disabled={full} onClick={() => setDialog({ kind: 'new', template: null })}>
              New flow
            </Button>
          ) : undefined
        }
        flush
      >
        <div className="pv-panel-pad">
          <ReadState read={flows} hasData={flows.data !== undefined} loadingLabel="Loading flows…" subject="The flows" />
          {full && mayWrite && (
            <Notice>
              This account has {PV_FLOW_LIMITS.flows} flows, the most it can hold. Delete one you no longer use to make
              another.
            </Notice>
          )}
          {flows.data?.length === 0 && (
            <div className="pvf-first">
              <Empty>
                <strong>No flow yet.</strong>
                <span>
                  A flow decides what happens on a call without a server of your own. Build one, try it on your own
                  phone, publish it, and choose it on a number.
                </span>
              </Empty>
              {mayWrite && templates.data !== undefined && templates.data.length > 0 && (
                <Templates templates={templates.data} onPick={(key) => setDialog({ kind: 'new', template: key })} />
              )}
              {mayWrite && (templates.data === undefined || templates.data.length === 0) && (
                <div className="pv-form-actions">
                  <Button onClick={() => setDialog({ kind: 'new', template: null })} loading={templates.isPending}>
                    New flow
                  </Button>
                </div>
              )}
              {!mayWrite && <Notice>Your sign-in is read-only, so it cannot make a flow.</Notice>}
            </div>
          )}
        </div>

        {rows.length > 0 && (
          <div className="pv-table-wrap">
            <table className="pv-table">
              <caption className="pv-sr">Call flows</caption>
              <thead>
                <tr>
                  <th scope="col" className="dl-th">Flow</th>
                  <th scope="col" className="dl-th">Status</th>
                  <th scope="col" className="dl-th">Numbers that use it</th>
                  <th scope="col" className="dl-th">Last change</th>
                  <th scope="col" className="dl-th"><span className="pv-sr">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {rows.map((flow) => (
                  <tr key={flow.id} className="dl-row">
                    <td>
                      <Link to={link(flowPath(flow.id))} className="pv-link pvf-name">
                        <Workflow size={14} aria-hidden="true" />
                        {flow.name}
                      </Link>
                    </td>
                    <td>
                      <StatusCell flow={flow} />
                    </td>
                    <td>
                      {flow.numbers.length === 0 ? (
                        <span className="pv-dim">None</span>
                      ) : (
                        <span className="pvf-numbers">
                          {flow.numbers.map((number) => (
                            <span key={number} className="pv-nowrap">{phone(number)}</span>
                          ))}
                        </span>
                      )}
                    </td>
                    <td className="pv-nowrap">{ago(flow.updatedAt, now)}</td>
                    <td className="pv-actions-cell">
                      <button type="button" className="pv-quiet-btn" onClick={() => navigate(link(flowPath(flow.id)))}>
                        Open<span className="pv-sr"> {flow.name}</span>
                      </button>
                      {mayWrite && (
                        <>
                          <button
                            type="button"
                            className="pv-quiet-btn"
                            disabled={full || duplicate.isPending}
                            onClick={() => copy(flow)}
                          >
                            Duplicate<span className="pv-sr"> {flow.name}</span>
                          </button>
                          <button
                            type="button"
                            className="pv-quiet-btn pv-quiet-btn--danger"
                            onClick={() => setDialog({ kind: 'delete', flow })}
                          >
                            Delete<span className="pv-sr"> {flow.name}</span>
                          </button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {dialog?.kind === 'new' && (
        <NewFlowModal
          templates={templates.data ?? []}
          template={dialog.template}
          onClose={closeDialog}
          onCreated={(flow) => navigate(link(flowPath(flow.id)))}
        />
      )}
      {deleting !== null && (
        <ConfirmModal
          title={`Delete “${deleting.name}”?`}
          confirmLabel="Delete flow"
          busy={remove.isPending}
          error={remove.error === null || refusedInUse ? null : describePvError(remove.error).message}
          alternative={inUse ? { label: 'Go to Numbers', onClick: () => navigate(link('/numbers')) } : undefined}
          onConfirm={() => remove.mutate(deleting.id, { onSuccess: closeDialog })}
          onClose={closeDialog}
        >
          {inUse ? (
            <p className="pv-text">
              <strong>This flow is in use, so it cannot be deleted yet.</strong>{' '}
              {deleting.numbers.length > 0 ? inUseWords(deleting.numbers) : 'One or more of your numbers use it.'} On the
              Numbers tab, choose another flow or your own server for each of them, then delete this flow.
            </p>
          ) : (
            <p className="pv-text">
              The flow, its draft and every published version are removed. Calls already under way finish as they
              started. This cannot be undone.
            </p>
          )}
        </ConfirmModal>
      )}
    </>
  );
}
