/**
 * RecordingsTable — the frosted table of tenant-scoped recordings. Each row
 * shows date / kind / duration / call id plus a play / download control
 * (`RecordingAudio`, which mints a short-lived stream token on click).
 */

import { getRecordingPlayback } from '../../../../api/recordings';
import type { Recording } from '../../../../types/recording';
import { GlassChip } from '../../../../components/glass/GlassCard';
import { GLASS } from '../../../../components/glass/glass';
import { GlassTable } from '../../shared/GlassTable';
import { MONO, td, th, thRight, theadRow, tdMono, truncId } from '../../shared/styles';
import { KIND_COLOR } from '../types';
import { fmtDurationMs, fmtRecordingDate } from '../hooks';
import { RecordingAudio } from './RecordingAudio';

export function RecordingsTable({ recordings }: { recordings: Recording[] }) {
  return (
    <GlassTable
      head={
        <thead>
          <tr style={theadRow}>
            <th style={th}>Date</th>
            <th style={th}>Kind</th>
            <th style={th}>Duration</th>
            <th style={th}>Call</th>
            <th style={thRight}>Audio</th>
          </tr>
        </thead>
      }
    >
      {recordings.map((r) => {
        const id = r.call_uuid ?? r.recording_uuid;
        return (
          <tr key={r.id}>
            <td style={{ ...td, whiteSpace: 'nowrap' }}>{fmtRecordingDate(r.created_at)}</td>
            <td style={td}>
              <GlassChip label={r.kind} color={KIND_COLOR[r.kind] ?? GLASS.textMuted} />
            </td>
            <td style={{ ...td, fontFamily: MONO, color: GLASS.textMuted }}>{fmtDurationMs(r.duration_ms)}</td>
            <td style={tdMono} title={id}>{truncId(id)}</td>
            <td style={td}>
              <RecordingAudio loadPlayback={() => getRecordingPlayback(r.id)} downloadName={`recording-${r.recording_uuid}.wav`} />
            </td>
          </tr>
        );
      })}
    </GlassTable>
  );
}
