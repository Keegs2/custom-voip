import { apiRequest } from './client';
import type {
  DidReleaseRequestResult,
  DidInventoryItem,
  DidInventoryListParams,
  DidInventoryListResponse,
  DidStats,
  DidAssignRequest,
  DidAddRequest,
  DidAllocatedEnv,
  DidAvailableParams,
} from '../types/didInventory';

/**
 * GET /numbers/inventory
 * Admin endpoint — returns paginated full inventory with optional filters.
 */
export async function listDidInventory(
  params: DidInventoryListParams = {},
): Promise<DidInventoryListResponse> {
  const qs = new URLSearchParams();
  if (params.status) qs.set('status', params.status);
  if (params.state) qs.set('state', params.state);
  if (params.search) qs.set('search', params.search);
  if (params.limit !== undefined) qs.set('limit', String(params.limit));
  if (params.offset !== undefined) qs.set('offset', String(params.offset));

  const raw = await apiRequest<DidInventoryItem[] | DidInventoryListResponse>(
    'GET',
    `/numbers/inventory${qs.toString() ? `?${qs.toString()}` : ''}`,
  );

  if (Array.isArray(raw)) {
    return { items: raw, total: raw.length };
  }
  return {
    items: (raw as DidInventoryListResponse).items ?? [],
    total:
      (raw as DidInventoryListResponse).total ??
      (raw as DidInventoryListResponse).items?.length ??
      0,
  };
}

/**
 * GET /numbers/available
 * Returns only available (unassigned) DIDs. Available to all authenticated users.
 */
export async function listAvailableDids(
  params: DidAvailableParams = {},
): Promise<DidInventoryItem[]> {
  const qs = new URLSearchParams();
  if (params.state) qs.set('state', params.state);
  if (params.search) qs.set('search', params.search);
  if (params.limit !== undefined) qs.set('limit', String(params.limit));

  const raw = await apiRequest<DidInventoryItem[] | { items: DidInventoryItem[] }>(
    'GET',
    `/numbers/available${qs.toString() ? `?${qs.toString()}` : ''}`,
  );

  if (Array.isArray(raw)) return raw;
  return (raw as { items: DidInventoryItem[] }).items ?? [];
}

/**
 * GET /numbers/stats
 * Admin endpoint — aggregate inventory stats (totals by status/product/state).
 */
export async function getDidStats(): Promise<DidStats> {
  return apiRequest<DidStats>('GET', '/numbers/stats');
}

/**
 * GET /numbers/my
 * Customer endpoint — returns DIDs assigned to the calling user's customer account.
 */
export async function listMyDids(): Promise<DidInventoryItem[]> {
  const raw = await apiRequest<DidInventoryItem[] | { items: DidInventoryItem[] }>(
    'GET',
    '/numbers/my',
  );
  if (Array.isArray(raw)) return raw;
  return (raw as { items: DidInventoryItem[] }).items ?? [];
}

/**
 * POST /numbers/sync
 * Admin endpoint — triggers a sync of the number inventory from Bandwidth.
 */
export async function syncDidInventory(): Promise<{ synced: number; message: string }> {
  return apiRequest<{ synced: number; message: string }>('POST', '/numbers/sync');
}

/**
 * POST /numbers
 * Admin endpoint — adds a single DID to inventory. The backend normalizes the
 * number to E.164 and stamps allocated_env from its own DEPLOY_ENV. Returns the
 * created inventory row (409 if already present, 422 if the number is invalid).
 */
export async function addDid(data: DidAddRequest): Promise<DidInventoryItem> {
  return apiRequest<DidInventoryItem>('POST', '/numbers', data);
}

/**
 * POST /numbers/{did}/assign
 * Admin endpoint — assigns a DID to a customer with a product type.
 */
export async function assignDid(
  did: string,
  data: DidAssignRequest,
): Promise<DidInventoryItem> {
  return apiRequest<DidInventoryItem>(
    'POST',
    `/numbers/${encodeURIComponent(did)}/assign`,
    data,
  );
}

/**
 * POST /numbers/{did}/unassign
 * Admin endpoint — removes a DID from its current customer assignment.
 */
export async function unassignDid(did: string): Promise<DidInventoryItem> {
  return apiRequest<DidInventoryItem>(
    'POST',
    `/numbers/${encodeURIComponent(did)}/unassign`,
  );
}

/**
 * POST /numbers/{did}/release-request → 202
 * Customer endpoint — asks for one of the customer's ASSIGNED numbers to be
 * released. Nothing is unassigned: the number keeps working and the request
 * is recorded for an administrator (who releases it with `unassignDid`).
 * Idempotent (asking again keeps the first request time).
 *
 * 404 → not a number assigned to the caller's customer. 503 → release
 * requests are not available on this deployment yet.
 */
export async function requestDidRelease(did: string): Promise<DidReleaseRequestResult> {
  return apiRequest<DidReleaseRequestResult>(
    'POST',
    `/numbers/${encodeURIComponent(did)}/release-request`,
  );
}

/**
 * POST /numbers/{did}/allocation
 * Admin endpoint — changes which environment owns a DID for call routing
 * (prod / sandbox / reserved). Returns the updated inventory row.
 *
 * 404 → DID not found, 422 → invalid env, 409 → this environment reads its
 * inventory from a shared source-of-truth replica and cannot change ownership
 * locally. The API client surfaces the backend `detail` as the thrown Error
 * message, so callers can toast `err.message` directly.
 */
export async function setDidAllocation(
  did: string,
  allocated_env: DidAllocatedEnv,
): Promise<DidInventoryItem> {
  return apiRequest<DidInventoryItem>(
    'POST',
    `/numbers/${encodeURIComponent(did)}/allocation`,
    { allocated_env },
  );
}

/** Products a customer can request a number for (`NumberRequest.product_type`). */
export type RequestableProduct = 'rcf' | 'trunk' | 'api';

/**
 * POST /numbers/{did}/request
 * Customer endpoint — asks for a specific available number. The row becomes
 * `reserved` ("Pending approval" in the UI): it is held for the customer but
 * CANNOT be used by any product until an admin assigns it.
 *
 * 409 → no longer available. 429 → the customer already has the maximum of
 * pending requests (5). The thrown `ApiError` carries the status.
 */
export async function requestDid(
  did: string,
  productType: RequestableProduct,
  notes?: string,
): Promise<DidInventoryItem> {
  return apiRequest<DidInventoryItem>(
    'POST',
    `/numbers/${encodeURIComponent(did)}/request`,
    { product_type: productType, ...(notes !== undefined ? { notes } : {}) },
  );
}
