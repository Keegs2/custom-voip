/**
 * Play / download control of one Programmable Voice recording. The audio is
 * fetched through a short-lived link asked for at the moment of use.
 */
import { useCallback } from 'react';
import { getRecordingMediaLink } from '../../../api/pv';
import { RecordingAudio } from '../../live/recordings/components/RecordingAudio';
import { usePvScope } from '../scope';

export function RecordingPlayer({ recordingId }: { recordingId: string }) {
  const { apiCustomer } = usePvScope();
  const loadPlayback = useCallback(() => getRecordingMediaLink(apiCustomer, recordingId), [apiCustomer, recordingId]);
  return <RecordingAudio loadPlayback={loadPlayback} downloadName={`recording-${recordingId}.wav`} />;
}
