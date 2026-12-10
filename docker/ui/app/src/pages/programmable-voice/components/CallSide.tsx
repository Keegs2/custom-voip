/**
 * The side column of the call page: audio quality, recordings, the legs the
 * call dialled, and the exact protocol values of the call.
 */
import { Link } from 'react-router-dom';
import { Disclosure } from '../../../components/layout/kit';
import type { PvCall, PvQualityDirection, PvRecording } from '../../../types/pv';
import { mosLabel } from '../../call-quality/quality';
import { dateTime, phone, shortSid } from '../format';
import { flowVersionWords, recordingWords } from '../labels';
import { callPath, usePvLink } from '../scope';
import { RecordingPlayer } from './RecordingPlayer';
import { CallStatusPill, CopyButton, Empty, Panel, Pill } from './bits';

/* ─── Audio quality ────────────────────────────────────────────────────── */

const QUALITY_NAME: Record<string, string> = {
  inbound: 'What we received',
  outbound: 'What we sent',
};

function QualityRow({ direction }: { direction: PvQualityDirection }) {
  const rating = direction.mos === null ? null : mosLabel(direction.mos);
  return (
    <div className="pv-quality-row">
      <div className="pv-quality-name">
        <span>{QUALITY_NAME[direction.name] ?? direction.name}</span>
        {rating !== null && <Pill tone={rating === 'Poor' ? 'danger' : rating === 'Good' ? 'info' : 'ok'}>{rating}</Pill>}
      </div>
      <dl className="pv-quality-facts">
        <div>
          <dt title="Mean opinion score: 1 is unusable, 4.4 is the best a phone call gets">Score (MOS)</dt>
          <dd>{direction.mos === null ? 'Not measured' : direction.mos.toFixed(2)}</dd>
        </div>
        <div>
          <dt>Audio lost</dt>
          <dd>{direction.lossPercent === null ? 'Not measured' : `${direction.lossPercent.toFixed(2)}%`}</dd>
        </div>
        <div>
          <dt title="How unevenly the audio arrived">Jitter</dt>
          <dd>{direction.jitterMs === null ? 'Not measured' : `${direction.jitterMs.toFixed(1)} ms`}</dd>
        </div>
      </dl>
    </div>
  );
}

export function CallQuality({ call }: { call: PvCall }) {
  return (
    <Panel title="Audio quality" sub="Measured on the audio of this call, each way.">
      {call.quality === null ? (
        <Empty>
          {call.answeredAt === null
            ? 'The call was not answered, so there was no audio to measure.'
            : 'There is no audio measurement for this call. For a call that has just ended, it arrives within a minute or two.'}
        </Empty>
      ) : (
        <div className="pv-quality">
          {call.quality.map((direction) => (
            <QualityRow key={direction.name} direction={direction} />
          ))}
        </div>
      )}
    </Panel>
  );
}

/* ─── Recordings ───────────────────────────────────────────────────────── */

interface CallRecordingsProps {
  recordings: PvRecording[] | undefined;
  /** Why they could not be read, in a sentence; null when they were. */
  problem: string | null;
}

export function CallRecordings({ recordings, problem }: CallRecordingsProps) {
  // A call that recorded nothing shows no panel at all.
  if (problem === null && (recordings === undefined || recordings.length === 0)) return null;
  return (
    <Panel title="Recordings" sub="Played through a private link that works for about two minutes.">
      {problem !== null && recordings === undefined ? (
        <Empty>The recordings could not be loaded: {problem}</Empty>
      ) : (
        <ul className="pv-recordings">
          {(recordings ?? []).map((recording) => (
            <li key={recording.id}>
              <div>
                <span className="pv-strong">{recordingWords(recording)}</span>
                <span className="pv-cell-sub">{dateTime(recording.createdAt)}</span>
              </div>
              {recording.status === 'available' && <RecordingPlayer recordingId={recording.id} />}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

/* ─── Legs ─────────────────────────────────────────────────────────────── */

interface CallLegsProps {
  call: PvCall;
  /** The legs as calls, when they could be read; otherwise the SIDs alone are linked. */
  legs: PvCall[] | undefined;
}

export function CallLegs({ call, legs }: CallLegsProps) {
  const link = usePvLink();
  const known = new Map((legs ?? []).map((leg) => [leg.callSid, leg]));
  const sids = [...new Set([...call.legs, ...known.keys()])];
  if (sids.length === 0 && call.parentCallSid === null) return null;

  return (
    <Panel title="Connected calls" sub="Each number your instructions dial is a call of its own, with its own steps and price.">
      <ul className="pv-legs">
        {call.parentCallSid !== null && (
          <li>
            <div>
              <span className="pv-strong">The call that dialled this one</span>
              <span className="pv-cell-sub pv-mono" title={call.parentCallSid}>{shortSid(call.parentCallSid)}</span>
            </div>
            <Link to={link(callPath(call.parentCallSid))} className="pv-link">Open</Link>
          </li>
        )}
        {sids.map((sid) => {
          const leg = known.get(sid);
          return (
            <li key={sid}>
              <div>
                <span className="pv-strong">{leg === undefined ? 'Dialled leg' : `Dialled ${phone(leg.to)}`}</span>
                <span className="pv-cell-sub pv-mono" title={sid}>{shortSid(sid)}</span>
              </div>
              {leg !== undefined && <CallStatusPill status={leg.status} />}
              <Link to={link(callPath(sid))} className="pv-link">
                Open<span className="pv-sr"> the leg {sid}</span>
              </Link>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

/* ─── Protocol detail ──────────────────────────────────────────────────── */

export function CallProtocol({ call }: { call: PvCall }) {
  const rows: Array<[string, string | null]> = [
    ['Direction', call.direction],
    ['Status', call.status],
    ['From', call.from],
    ['To', call.to],
    ['Number', call.numberDid],
    ['Flow', call.flow === null ? null : `${call.flow.name} (${flowVersionWords(call.flow.version)})`],
    ['Voice URL', call.voiceUrl === null ? null : `${call.voiceMethod ?? 'POST'} ${call.voiceUrl}`],
    ['Fallback URL', call.fallbackUrl],
    ['Status callback', call.statusCallback],
    ['Callback events', call.statusCallbackEvents.length > 0 ? call.statusCallbackEvents.join(', ') : null],
    ['Ring timeout', call.ringTimeoutSeconds === null ? null : `${call.ringTimeoutSeconds} s`],
    ['Time limit', call.maxDurationSeconds === null ? null : `${call.maxDurationSeconds} s`],
    ['Queued', call.queuedAt],
    ['Started', call.startedAt],
    ['Answered', call.answeredAt],
    ['Ended', call.endedAt],
    ['Duration', call.durationSeconds === null ? null : `${call.durationSeconds} s`],
    ['Billed', call.billedSeconds === null ? null : `${call.billedSeconds} s`],
    ['Price', call.price === null ? null : `${call.price} ${call.priceUnit ?? ''}`.trim()],
    ['Hang-up cause', call.hangupCause],
    ['SIP code', call.sipCode === null ? null : String(call.sipCode)],
    ['Failure reason', call.failureReason],
    ['Parent call', call.parentCallSid],
  ];

  return (
    <Disclosure title="Protocol detail" summary="The call exactly as the API reports it" variant="card" headingLevel={2}>
      <div className="pv-sid">
        <code className="pv-mono pv-break">{call.callSid}</code>
        <CopyButton text={call.callSid} what="call SID" />
      </div>
      <dl className="pv-kv pv-kv--tight">
        {rows.map(([label, value]) =>
          value === null || value === '' ? null : (
            <div key={label}>
              <dt>{label}</dt>
              <dd className="pv-mono pv-break">{value}</dd>
            </div>
          ),
        )}
      </dl>
    </Disclosure>
  );
}
