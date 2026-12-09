import { ApiError, apiRequest } from './client';
import type { LoginResponse, PortalUser, User, UserCreate, UserDeleted, UserUpdate } from '../types/auth';

/**
 * Authenticate with email/password. Returns JWT token and user object.
 * The caller is responsible for persisting the token to localStorage.
 */
export async function login(email: string, password: string): Promise<LoginResponse> {
  return apiRequest<LoginResponse>('POST', '/auth/login', { email, password });
}

/**
 * Validate the current token and return the authenticated user.
 * Throws ApiError(401) if the token is invalid or expired.
 */
export async function getMe(): Promise<User> {
  return apiRequest<User>('GET', '/auth/me');
}

/**
 * Every user, newest first — platform administrators only. `customerId`
 * narrows the list to one customer's users.
 */
export async function listUsers(customerId?: number): Promise<PortalUser[]> {
  const query = customerId === undefined ? '' : `?customer_id=${customerId}`;
  return apiRequest<PortalUser[]>('GET', `/auth/users${query}`);
}

/** One user — platform administrators only. 404 `user_not_found`. */
export async function getUser(id: number): Promise<PortalUser> {
  return apiRequest<PortalUser>('GET', `/auth/users/${id}`);
}

/** Create a user — platform administrators only. */
export async function createUser(data: UserCreate): Promise<PortalUser> {
  return apiRequest<PortalUser>('POST', '/auth/register', data);
}

/** Change a user — platform administrators only. Send only what changes. */
export async function updateUser(id: number, data: UserUpdate): Promise<PortalUser> {
  return apiRequest<PortalUser>('PUT', `/auth/users/${id}`, data);
}

/** Delete a user — platform administrators only. */
export async function deleteUser(id: number): Promise<UserDeleted> {
  return apiRequest<UserDeleted>('DELETE', `/auth/users/${id}`);
}

/** A failed user-route call, reduced to what the UI shows. */
export interface UserRouteError {
  /** HTTP status; null when the request never got an answer. */
  status: number | null;
  /** The contract's error code (`email_taken`, `last_admin`, …) when the server sent one. */
  code: string | null;
  /** The request field at fault, when the server named one. */
  field: string | null;
  /** A sentence to show as-is. */
  message: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/**
 * Reads the user routes' error shapes (contract U2): `{"detail": {"code",
 * "field", "message"}}`, a plain-string `detail`, or FastAPI's own
 * request-validation list (`detail: [{loc, msg}]`).
 */
export function userRouteError(err: unknown): UserRouteError {
  if (!(err instanceof ApiError)) {
    return {
      status: null,
      code: null,
      field: null,
      message: 'We could not reach the server. Check your connection and try again.',
    };
  }
  const detail = isRecord(err.raw) ? err.raw['detail'] : undefined;
  if (isRecord(detail) && typeof detail['message'] === 'string') {
    return {
      status: err.status,
      code: typeof detail['code'] === 'string' ? detail['code'] : null,
      field: typeof detail['field'] === 'string' ? detail['field'] : null,
      message: detail['message'],
    };
  }
  if (Array.isArray(detail) && isRecord(detail[0]) && typeof detail[0]['msg'] === 'string') {
    const loc: unknown = detail[0]['loc'];
    const last: unknown = Array.isArray(loc) ? loc[loc.length - 1] : undefined;
    return {
      status: err.status,
      code: null,
      field: typeof last === 'string' && last !== 'body' ? last : null,
      message: detail[0]['msg'].replace(/^Value error, /, ''),
    };
  }
  return { status: err.status, code: null, field: null, message: err.message };
}

/** `POST /auth/ws-ticket` response (contract C5). */
export interface WsTicket {
  /** Single-purpose token (`typ: "ws"`), valid for `expires_in` seconds. */
  ticket: string;
  expires_in: number;
}

/**
 * Mint a WebSocket ticket for the signed-in session. `/ws/chat` and
 * `/ws/presence` accept ONLY `?ticket=` — the session JWT is never put in a
 * URL. A ticket lives 60 s, so request a fresh one for EVERY connection
 * attempt (never cache or reuse one).
 *
 * Throws ApiError; a 401 has already gone through the normal session-expired
 * handling in `client.ts`.
 */
export async function getWsTicket(): Promise<WsTicket> {
  return apiRequest<WsTicket>('POST', '/auth/ws-ticket');
}
