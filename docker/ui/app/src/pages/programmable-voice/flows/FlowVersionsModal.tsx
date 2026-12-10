/**
 * Version history — every time the flow was published. Restoring a version
 * copies it into the draft; nothing changes for callers until the draft is
 * published again.
 */
import { useRef, useState } from 'react';
import { newIdempotencyKey, restoreFlowVersion } from '../../../api/pv';
import { Button } from '../../../components/ui/Button';
import { Modal } from '../../../components/ui/Modal';
import type { PvFlow, PvFlowVersion } from '../../../types/pvFlow';
import { useDialogFocus } from '../../admin/user-detail/hooks';
import { Empty, Notice, Pill, Problem, ReadState } from '../components/bits';
import { dateTime } from '../format';
import { usePvScope } from '../scope';
import { useFlowVersions } from './hooks';

interface FlowVersionsModalProps {
  flowId: string;
  /** Saves whatever is not saved; resolves false when that failed. */
  flush: () => Promise<boolean>;
  onRestored: (flow: PvFlow, version: number) => void;
  onClose: () => void;
}

/** Who published a version, when the API names a person; a bare number is an internal id and is not shown. */
function publisher(version: PvFlowVersion): string | null {
  return version.publishedBy !== null && !/^\d+$/.test(version.publishedBy) ? version.publishedBy : null;
}

export function FlowVersionsModal({ flowId, flush, onRestored, onClose }: FlowVersionsModalProps) {
  // ALL hooks unconditionally at the top (React #310).
  const contentRef = useRef<HTMLDivElement>(null);
  const { apiCustomer, mayWrite } = usePvScope();
  const versions = useFlowVersions(flowId, true);
  const [asking, setAsking] = useState<number | null>(null);
  const [restoring, setRestoring] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  useDialogFocus(contentRef);

  const rows = versions.data ?? [];

  async function restore(version: number): Promise<void> {
    setRestoring(true);
    setFailure(null);
    try {
      // The draft on screen is saved first, so a save still on its way cannot land on top of the restored one.
      if (!(await flush())) throw new Error('Your latest changes could not be saved, so nothing was restored. Try again.');
      onRestored(await restoreFlowVersion(apiCustomer, flowId, version, newIdempotencyKey()), version);
    } catch (error) {
      setFailure(error);
      setRestoring(false);
    }
  }

  return (
    <Modal
      open
      onClose={() => {
        if (!restoring) onClose();
      }}
      title="Version history"
      maxWidth="max-w-xl"
      footer={
        <Button variant="ghost" data-autofocus onClick={onClose} disabled={restoring}>
          Close
        </Button>
      }
    >
      <div ref={contentRef} className="pv-fields">
        <p className="pv-text">
          Each time you publish, the flow is kept as a version. Calls follow the live version. Restoring an older
          version copies it into your draft, replacing what is on the canvas; callers notice nothing until you
          publish again.
        </p>
        <ReadState read={versions} hasData={versions.data !== undefined} loadingLabel="Loading versions…" subject="The versions" />
        {versions.data?.length === 0 && (
          <Empty>
            <strong>Not published yet.</strong>
            <span>The first version appears here when you publish the flow.</span>
          </Empty>
        )}
        {rows.length > 0 && (
          <ul className="pvf-versions">
            {rows.map((version) => {
              const by = publisher(version);
              return (
                <li key={version.version} className="pvf-version">
                  <div>
                    <span className="pv-strong">Version {version.version}</span>
                    {version.isLive && <Pill tone="ok">Live</Pill>}
                    <span className="pv-cell-sub">
                      Published {dateTime(version.publishedAt)}
                      {by === null ? '' : ` by ${by}`}
                    </span>
                  </div>
                  {mayWrite &&
                    (asking === version.version ? (
                      <span className="pvf-version-ask">
                        <Button size="sm" loading={restoring} onClick={() => void restore(version.version)}>
                          Replace my draft
                        </Button>
                        <Button size="sm" variant="ghost" disabled={restoring} onClick={() => setAsking(null)}>
                          Cancel
                        </Button>
                      </span>
                    ) : (
                      <Button size="sm" variant="ghost" disabled={restoring} onClick={() => setAsking(version.version)}>
                        Restore
                      </Button>
                    ))}
                </li>
              );
            })}
          </ul>
        )}
        {asking !== null && failure === null && (
          <Notice tone="warn">
            Restoring version {asking} replaces the draft on the canvas. The live version keeps answering calls until
            you publish.
          </Notice>
        )}
        {failure !== null && <Problem error={failure} lead="The version was not restored." />}
      </div>
    </Modal>
  );
}
