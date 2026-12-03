/**
 * Call recordings (Phase 6 — media plane).
 *
 * Maps to the API's `recordings` table rows served tenant-scoped by
 * `GET /recordings`. Audio is played through a short-lived, per-recording
 * stream URL minted by `POST /recordings/{id}/playback-token`
 * (`api/recordings.ts` → `getRecordingPlayback`).
 */
export type RecordingKind = 'programmable' | 'call' | 'conference';

export interface Recording {
  id: number;
  customer_id: number;
  call_uuid: string | null;
  recording_uuid: string;
  object_key: string;
  duration_ms: number | null;
  kind: RecordingKind;
  created_at: string;
}

export interface RecordingsListResponse {
  recordings: Recording[];
  total?: number;
}
