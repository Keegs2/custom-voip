/**
 * Recordings — every recording made on Programmable Voice calls, newest
 * first, with playback, download and delete.
 */
import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../../../components/ui/Button';
import type { PvRecording } from '../../../types/pv';
import { ConfirmModal } from '../../admin/user-detail/components/ConfirmModal';
import { describePvError } from '../errors';
import { dateTime, duration, shortSid } from '../format';
import { useDeleteRecording, useRecordings } from '../hooks';
import { callPath, usePvLink, usePvScope } from '../scope';
import { RecordingPlayer } from './RecordingPlayer';
import { Empty, Panel, ReadState } from './bits';

export function RecordingsTab() {
  // ALL hooks unconditionally at the top (React #310).
  const { mayWrite } = usePvScope();
  const link = usePvLink();
  const recordings = useRecordings();
  const remove = useDeleteRecording();
  const [deleting, setDeleting] = useState<PvRecording | null>(null);

  const rows = useMemo(() => recordings.data?.pages.flatMap((page) => page.data) ?? [], [recordings.data]);
  const closeDelete = (): void => {
    remove.reset();
    setDeleting(null);
  };

  return (
    <>
      <Panel
        title="Recordings"
        sub="Made when your instructions record a call. Each one plays through a private link that works for about two minutes."
        flush
      >
        <div className="pv-panel-pad">
          <ReadState read={recordings} hasData={rows.length > 0} loadingLabel="Loading recordings…" subject="The recordings" />
          {recordings.isSuccess && rows.length === 0 && (
            <Empty>
              <strong>No recordings yet.</strong>
              <span>A call is recorded only when your instructions ask for it. Recordings then appear here and on the call&apos;s own page.</span>
            </Empty>
          )}
        </div>

        {rows.length > 0 && (
          <div className="pv-table-wrap">
            <table className="pv-table">
              <caption className="pv-sr">Recordings, newest first</caption>
              <thead>
                <tr>
                  <th scope="col" className="dl-th">Recorded</th>
                  <th scope="col" className="dl-th">Length</th>
                  <th scope="col" className="dl-th">Call</th>
                  <th scope="col" className="dl-th pv-num">Listen</th>
                  {mayWrite && <th scope="col" className="dl-th"><span className="pv-sr">Actions</span></th>}
                </tr>
              </thead>
              <tbody>
                {rows.map((recording) => (
                  <tr key={recording.id} className="dl-row">
                    <td className="pv-nowrap">{dateTime(recording.createdAt)}</td>
                    <td>{recording.durationSeconds === null ? <span className="pv-dim">Unknown</span> : duration(recording.durationSeconds)}</td>
                    <td>
                      {recording.callSid === null ? (
                        <span className="pv-dim">Not linked</span>
                      ) : (
                        <Link to={link(callPath(recording.callSid))} className="pv-link pv-mono" title={recording.callSid}>
                          {shortSid(recording.callSid)}
                        </Link>
                      )}
                    </td>
                    <td>
                      {recording.status === 'available' ? (
                        <RecordingPlayer recordingId={recording.id} />
                      ) : (
                        <span className="pv-dim pv-listen-none">
                          {recording.status === 'deleted' ? 'Deleted' : 'No audio was stored'}
                        </span>
                      )}
                    </td>
                    {mayWrite && (
                      <td className="pv-actions-cell">
                        {recording.status === 'available' && (
                          <button type="button" className="pv-quiet-btn pv-quiet-btn--danger" onClick={() => setDeleting(recording)}>
                            Delete<span className="pv-sr"> the recording of {dateTime(recording.createdAt)}</span>
                          </button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {recordings.hasNextPage && (
          <div className="pv-more">
            <Button variant="ghost" size="sm" loading={recordings.isFetchingNextPage} onClick={() => void recordings.fetchNextPage()}>
              Show earlier recordings
            </Button>
          </div>
        )}
      </Panel>

      {deleting !== null && (
        <ConfirmModal
          title="Delete this recording?"
          confirmLabel="Delete recording"
          busy={remove.isPending}
          error={remove.error === null ? null : describePvError(remove.error).message}
          onConfirm={() => remove.mutate(deleting.id, { onSuccess: closeDelete })}
          onClose={closeDelete}
        >
          <p className="pv-text">
            The audio of the recording of {dateTime(deleting.createdAt)} is erased for good. It cannot be played,
            downloaded or brought back afterwards; the recording stays in this list, marked deleted.
          </p>
        </ConfirmModal>
      )}
    </>
  );
}
