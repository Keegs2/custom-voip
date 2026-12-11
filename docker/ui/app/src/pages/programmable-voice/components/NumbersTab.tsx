/**
 * Numbers — the numbers Programmable Voice answers and calls from, with
 * what answers each one (your server or a flow) and where it reports status
 * changes.
 */
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Workflow } from 'lucide-react';
import { Button } from '../../../components/ui/Button';
import type { PvNumber } from '../../../types/pv';
import { ConfirmModal } from '../../admin/user-detail/components/ConfirmModal';
import { phone } from '../format';
import { useNumberChanges, useNumbers } from '../hooks';
import { CALLBACK_EVENT_WORDS } from '../labels';
import { describePvError } from '../errors';
import { flowPath } from '../flows/paths';
import { usePvLink, usePvScope } from '../scope';
import { NumberModal } from './NumberModal';
import { Clip, Empty, Panel, Pill, ReadState } from './bits';
import '../../../styles/pv-flow.css';

type Dialog = { kind: 'attach' } | { kind: 'edit'; number: PvNumber } | { kind: 'detach'; number: PvNumber };

function eventsWords(number: PvNumber): string {
  return number.statusCallbackEvents.map((event) => CALLBACK_EVENT_WORDS[event] ?? event).join(', ');
}

export function NumbersTab() {
  // ALL hooks unconditionally at the top (React #310).
  const { mayWrite } = usePvScope();
  const link = usePvLink();
  const numbers = useNumbers();
  const { detach } = useNumberChanges();
  const [dialog, setDialog] = useState<Dialog | null>(null);

  const rows = numbers.data ?? [];
  const closeDialog = (): void => {
    detach.reset();
    setDialog(null);
  };

  return (
    <>
      <Panel
        title="Numbers"
        sub="Each number is answered by a flow you built, or by your own server: the address the platform asks for instructions when a call arrives."
        actions={
          mayWrite ? (
            <Button size="sm" onClick={() => setDialog({ kind: 'attach' })}>
              Attach a number
            </Button>
          ) : undefined
        }
        flush
      >
        <div className="pv-panel-pad">
          <ReadState read={numbers} hasData={numbers.data !== undefined} loadingLabel="Loading numbers…" subject="The numbers" />
          {numbers.data?.length === 0 && (
            <Empty>
              <strong>No number is attached yet.</strong>
              <span>
                Attach a number that is already assigned to this account, choose a flow or your own server for it, and
                calls to it will follow your instructions. An administrator assigns numbers to the account.
              </span>
            </Empty>
          )}
        </div>

        {rows.length > 0 && (
          <div className="pv-table-wrap">
            <table className="pv-table">
              <caption className="pv-sr">Programmable Voice numbers</caption>
              <thead>
                <tr>
                  <th scope="col" className="dl-th">Number</th>
                  <th scope="col" className="dl-th">Answered by</th>
                  <th scope="col" className="dl-th">Status callback</th>
                  <th scope="col" className="dl-th">State</th>
                  {mayWrite && <th scope="col" className="dl-th"><span className="pv-sr">Actions</span></th>}
                </tr>
              </thead>
              <tbody>
                {rows.map((number) => (
                  <tr key={number.did} className="dl-row">
                    <td className="pv-nowrap pv-strong">{phone(number.did)}</td>
                    <td className="pv-url-cell">
                      {number.flow !== null ? (
                        <Link to={link(flowPath(number.flow.id))} className="pv-link pvf-flow-cell">
                          <Workflow size={14} aria-hidden="true" />
                          {number.flow.name}
                        </Link>
                      ) : number.voiceUrl === null ? (
                        <span className="pv-danger-text">Not set: calls cannot be handled</span>
                      ) : (
                        <span className="pv-url-line">
                          <span className="pv-method">{number.voiceMethod ?? 'POST'}</span>
                          <Clip value={number.voiceUrl} />
                        </span>
                      )}
                      <span className="pv-cell-sub pv-url-line">
                        {number.flow !== null ? (
                          'A flow you built'
                        ) : number.fallbackUrl === null ? (
                          'No fallback URL'
                        ) : (
                          <>
                            <span className="pv-nowrap">Fallback:</span>
                            <Clip value={number.fallbackUrl} />
                          </>
                        )}
                      </span>
                    </td>
                    <td className="pv-url-cell">
                      {number.statusCallback === null ? (
                        <span className="pv-dim">None</span>
                      ) : (
                        <>
                          <Clip value={number.statusCallback} />
                          <span className="pv-cell-sub">Reports: {eventsWords(number) || 'nothing'}</span>
                        </>
                      )}
                    </td>
                    <td>
                      <Pill tone={number.enabled ? 'ok' : 'neutral'}>{number.enabled ? 'On' : 'Off'}</Pill>
                    </td>
                    {mayWrite && (
                      <td className="pv-actions-cell">
                        <button type="button" className="pv-quiet-btn" onClick={() => setDialog({ kind: 'edit', number })}>
                          Edit<span className="pv-sr"> {phone(number.did)}</span>
                        </button>
                        <button type="button" className="pv-quiet-btn pv-quiet-btn--danger" onClick={() => setDialog({ kind: 'detach', number })}>
                          Detach<span className="pv-sr"> {phone(number.did)}</span>
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {dialog?.kind === 'attach' && <NumberModal number={null} onClose={closeDialog} />}
      {dialog?.kind === 'edit' && <NumberModal number={dialog.number} onClose={closeDialog} />}
      {dialog?.kind === 'detach' && (
        <ConfirmModal
          title={`Detach ${phone(dialog.number.did)}?`}
          confirmLabel="Detach number"
          busy={detach.isPending}
          error={detach.error === null ? null : describePvError(detach.error).message}
          onConfirm={() => detach.mutate(dialog.number.did, { onSuccess: closeDialog })}
          onClose={closeDialog}
        >
          <p className="pv-text">
            Calls to this number will stop following your instructions, and calls can no longer be placed from it.
            The number stays assigned to the account, and you can attach it again later.
          </p>
        </ConfirmModal>
      )}
    </>
  );
}
