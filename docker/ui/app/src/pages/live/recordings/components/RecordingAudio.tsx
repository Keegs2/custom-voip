/**
 * RecordingAudio — play / download control for ONE recording.
 *
 * Playback uses a per-recording stream token (contract C5), minted when the
 * user presses Play or Download — not when the row renders: the token lives
 * 120 s, and a list of them minted up front would all be dead by the time
 * anyone clicked. The session JWT never appears in a URL.
 *
 * A long recording outlives its token: if the element errors after the token
 * expired (a seek or a late range request), a fresh one is minted and
 * playback resumes from the same position.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { Download, Play } from 'lucide-react';
import type { RecordingPlayback } from '../../../../api/recordings';
import { Spinner } from '../../../../components/ui/Spinner';
import { T } from '../../../../styles/theme';

interface RecordingAudioProps {
  /** Asks the API for a fresh short-lived stream URL of the recording. */
  loadPlayback: () => Promise<RecordingPlayback>;
  /** File name offered by the browser's save dialog. */
  downloadName: string;
}

const iconButton: React.CSSProperties = {
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  width: 32,
  height: 32,
  borderRadius: 8,
  border: `1px solid ${T.line}`,
  background: T.hover,
  color: T.textDim,
  cursor: 'pointer',
  flexShrink: 0,
};

export function RecordingAudio({ loadPlayback, downloadName }: RecordingAudioProps) {
  // ALL hooks unconditionally at the top (React #310).
  const [playback, setPlayback] = useState<RecordingPlayback | null>(null);
  const [busy, setBusy] = useState<'play' | 'download' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  /** Position to restore after the source is swapped for a fresh token. */
  const resumeAtRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const mint = useCallback(async (): Promise<RecordingPlayback | null> => {
    try {
      const next = await loadPlayback();
      return mountedRef.current ? next : null;
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : 'Could not load this recording');
      }
      return null;
    }
  }, [loadPlayback]);

  const handlePlay = useCallback(async () => {
    setError(null);
    setBusy('play');
    const next = await mint();
    if (!mountedRef.current) return;
    setBusy(null);
    if (next) setPlayback(next); // the <audio autoPlay> below starts it
  }, [mint]);

  const handleDownload = useCallback(async () => {
    setError(null);
    setBusy('download');
    const next = await mint();
    if (!mountedRef.current) return;
    setBusy(null);
    if (!next) return;
    // Same-origin URL + `download` → the browser saves the stream to a file.
    const a = document.createElement('a');
    a.href = next.url;
    a.download = downloadName;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }, [mint, downloadName]);

  // The element failed. If the token has simply expired, mint a new one and
  // carry on from where it stopped; anything else is a real error.
  const handleAudioError = useCallback(async () => {
    const el = audioRef.current;
    if (!playback || !el) return;
    if (playback.expires_at > Date.now()) {
      setError('This recording could not be played');
      return;
    }
    resumeAtRef.current = el.currentTime;
    const next = await mint();
    if (next && mountedRef.current) setPlayback(next);
  }, [playback, mint]);

  const handleLoadedMetadata = useCallback(() => {
    const el = audioRef.current;
    if (!el || resumeAtRef.current === null) return;
    el.currentTime = resumeAtRef.current;
    resumeAtRef.current = null;
    void el.play().catch(() => undefined);
  }, []);

  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 12 }}>
      {error && (
        <span role="alert" style={{ fontSize: '0.72rem', color: T.dangerFg, maxWidth: 200 }}>
          {error}
        </span>
      )}

      {playback ? (
        <audio
          ref={audioRef}
          controls
          autoPlay
          preload="auto"
          src={playback.url}
          onError={() => void handleAudioError()}
          onLoadedMetadata={handleLoadedMetadata}
          style={{ height: 32, maxWidth: 240 }}
        />
      ) : (
        <button
          type="button"
          onClick={() => void handlePlay()}
          disabled={busy !== null}
          title="Play"
          aria-label="Play recording"
          style={{ ...iconButton, opacity: busy !== null ? 0.6 : 1 }}
        >
          {busy === 'play' ? <Spinner size="xs" /> : <Play size={15} />}
        </button>
      )}

      <button
        type="button"
        onClick={() => void handleDownload()}
        disabled={busy !== null}
        title="Download"
        aria-label="Download recording"
        style={{ ...iconButton, opacity: busy !== null ? 0.6 : 1 }}
      >
        {busy === 'download' ? <Spinner size="xs" /> : <Download size={15} />}
      </button>
    </div>
  );
}
