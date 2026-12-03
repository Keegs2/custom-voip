import { apiRequest } from './client';
import type { Recording, RecordingsListResponse } from '../types/recording';

export interface RecordingsListParams {
  kind?: string;
  call_uuid?: string;
  limit?: number;
  offset?: number;
}

/**
 * GET /recordings — tenant-scoped list. Normalised to a consistent
 * `{ recordings, total }` shape regardless of whether the API wraps the list.
 */
export async function listRecordings(
  params: RecordingsListParams = {},
): Promise<RecordingsListResponse> {
  const query = new URLSearchParams();
  if (params.kind) query.set('kind', params.kind);
  if (params.call_uuid) query.set('call_uuid', params.call_uuid);
  if (params.limit !== undefined) query.set('limit', String(params.limit));
  if (params.offset !== undefined) query.set('offset', String(params.offset));

  const qs = query.toString();
  const raw = await apiRequest<Recording[] | RecordingsListResponse>(
    'GET',
    `/recordings${qs ? `?${qs}` : ''}`,
  );
  if (Array.isArray(raw)) {
    return { recordings: raw, total: raw.length };
  }
  return {
    recordings: raw.recordings ?? [],
    total: raw.total ?? raw.recordings?.length ?? 0,
  };
}

export async function getRecording(id: number): Promise<Recording> {
  return apiRequest('GET', `/recordings/${id}`);
}

/** A short-lived, single-recording stream URL (contract C5). */
export interface RecordingPlayback {
  /** Browser-requestable URL (already `/api`-prefixed) for `<audio src>` or a download href. */
  url: string;
  /** Epoch ms after which the URL's token is no longer accepted. */
  expires_at: number;
}

/**
 * `POST /recordings/{id}/playback-token` (Bearer) →
 * `{ stream_url: "/recordings/{id}/stream?t=<token>", expires_in: 120 }`.
 *
 * A media element cannot send an Authorization header, so playback uses a
 * purpose-built token instead of the session JWT: it is bound to this one
 * recording and the caller's customer, carries no role, and lives 120 s.
 * The session token is NEVER put in a URL.
 *
 * Mint one at the moment of use (on Play / Download click) — never ahead of
 * time for a whole list.
 */
export async function getRecordingPlayback(id: number): Promise<RecordingPlayback> {
  const res = await apiRequest<{ stream_url: string; expires_in: number }>(
    'POST',
    `/recordings/${id}/playback-token`,
  );
  return {
    url: toProxiedUrl(res.stream_url),
    expires_at: Date.now() + (res.expires_in ?? 120) * 1000,
  };
}

/** `/recordings/…` (API path) → `/api/recordings/…` (what the browser requests). */
function toProxiedUrl(streamUrl: string): string {
  if (streamUrl.startsWith('/api/')) return streamUrl;
  return `/api${streamUrl.startsWith('/') ? '' : '/'}${streamUrl}`;
}
