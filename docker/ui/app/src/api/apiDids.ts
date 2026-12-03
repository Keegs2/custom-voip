import { apiRequest } from './client';
import type { ApiDid, ApiDidCreate, ApiDidUpdate, WebhookSecret } from '../types/apiDid';

export interface ApiDidsListParams {
  customer_id?: number;
  search?: string;
  enabled?: boolean;
  limit?: number;
  offset?: number;
}

/**
 * GET /api-dids returns a plain ApiDid[] array.
 * Normalised to a consistent shape for consumers.
 */
export interface ApiDidsListResponse {
  items: ApiDid[];
  total: number;
}

export async function listApiDids(params: ApiDidsListParams = {}): Promise<ApiDidsListResponse> {
  const query = new URLSearchParams();
  if (params.customer_id !== undefined) query.set('customer_id', String(params.customer_id));
  if (params.search) query.set('search', params.search);
  if (params.enabled !== undefined) query.set('enabled', String(params.enabled));
  if (params.limit !== undefined) query.set('limit', String(params.limit));
  if (params.offset !== undefined) query.set('offset', String(params.offset));

  const qs = query.toString();
  const raw = await apiRequest<ApiDid[] | ApiDidsListResponse>('GET', `/api-dids${qs ? `?${qs}` : ''}`);
  if (Array.isArray(raw)) {
    return { items: raw, total: raw.length };
  }
  return {
    items: (raw as ApiDidsListResponse).items ?? [],
    total: (raw as ApiDidsListResponse).total ?? (raw as ApiDidsListResponse).items?.length ?? 0,
  };
}

/**
 * The API addresses one programmable number by the NUMBER ITSELF
 * (`/api-dids/{did}`, E.164 — e.g. `+16175551234`), not by its row id. Every
 * single-number call below therefore takes the `did` string; it is
 * URL-encoded here because of the leading `+`.
 */
function didPath(did: string): string {
  return `/api-dids/${encodeURIComponent(did)}`;
}

export async function getApiDid(did: string): Promise<ApiDid> {
  return apiRequest('GET', didPath(did));
}

export async function createApiDid(data: ApiDidCreate): Promise<ApiDid> {
  return apiRequest('POST', '/api-dids', data);
}

/** PUT /api-dids/{did} — partial update (only the fields sent change). */
export async function updateApiDid(did: string, data: ApiDidUpdate): Promise<ApiDid> {
  return apiRequest('PUT', didPath(did), data);
}

export async function deleteApiDid(did: string): Promise<void> {
  return apiRequest('DELETE', didPath(did));
}

/** GET /customers/{id}/webhook-secret — current signing secret (admin-scoped). */
export async function getWebhookSecret(customerId: number): Promise<WebhookSecret> {
  return apiRequest('GET', `/customers/${customerId}/webhook-secret`);
}

/** POST /customers/{id}/webhook-secret/rotate — mint a new signing secret. */
export async function rotateWebhookSecret(customerId: number): Promise<WebhookSecret> {
  return apiRequest('POST', `/customers/${customerId}/webhook-secret/rotate`);
}
