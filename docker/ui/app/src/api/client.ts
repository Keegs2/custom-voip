/** Base URL for all API requests — proxied through Vite dev server in development */
const API_BASE = '/api';

/**
 * Structured error thrown by apiRequest when the server returns a non-2xx status.
 * Parses FastAPI validation errors (detail as array) and plain string details.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly raw?: unknown;

  constructor(status: number, message: string, raw?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.raw = raw;
  }
}

/**
 * Extracts a human-readable message from FastAPI error shapes.
 * Handles both `{ detail: "string" }` and `{ detail: [{ msg, loc }] }` forms.
 */
function extractErrorMessage(body: unknown): string {
  if (typeof body !== 'object' || body === null) {
    return String(body);
  }

  const record = body as Record<string, unknown>;

  if (typeof record['detail'] === 'string') {
    return record['detail'];
  }

  if (Array.isArray(record['detail'])) {
    return record['detail']
      .map((item) => {
        if (typeof item === 'object' && item !== null) {
          const err = item as Record<string, unknown>;
          const loc = Array.isArray(err['loc']) ? err['loc'].join('.') : '';
          const msg = typeof err['msg'] === 'string' ? err['msg'] : JSON.stringify(err);
          return loc ? `${loc}: ${msg}` : msg;
        }
        return String(item);
      })
      .join('; ');
  }

  if (typeof record['message'] === 'string') {
    return record['message'];
  }

  // The public `/v2` API's envelope: `{ error: { code, message, request_id, doc_url } }`.
  const envelope = record['error'];
  if (typeof envelope === 'object' && envelope !== null) {
    const message = (envelope as Record<string, unknown>)['message'];
    if (typeof message === 'string') return message;
  }

  return JSON.stringify(body);
}

/** localStorage key of the session JWT. The ONE definition — import it. */
export const AUTH_TOKEN_KEY = 'auth_token';

/** The stored session token, or null when signed out. */
export function getAuthToken(): string | null {
  return localStorage.getItem(AUTH_TOKEN_KEY);
}

/** Paths whose 401 is an answer about the credentials typed, not the session. */
function isLoginPath(path: string): boolean {
  const bare = path.split('?')[0].replace(/^\/v1(?=\/)/, '');
  return bare === '/auth/login';
}

// One redirect per page life: several requests usually fail together when a
// session expires, and each would otherwise call location.replace().
let sessionExpiredHandled = false;

/**
 * The single 401 rule (contract C5): **a 401 means "no valid session" and
 * nothing else.** The session is cleared and the browser sent to `/` (the
 * sign-in form lives in the sidebar there) only when
 *   - the request actually carried a session token, and
 *   - the path is not `/auth/login` (a 401 there means wrong credentials).
 * A signed-out visitor's 401 (no token sent) is just an error for the caller.
 *
 * Every fetch in the app that sends the Bearer token — `apiRequest` and the
 * few raw `fetch` callers (uploads, blobs) — funnels its 401 through here.
 *
 * @returns true when the session was cleared (the page is navigating away).
 */
export function handleUnauthorized(path: string, sentToken: boolean): boolean {
  if (!sentToken || isLoginPath(path)) return false;
  if (!sessionExpiredHandled) {
    sessionExpiredHandled = true;
    localStorage.removeItem(AUTH_TOKEN_KEY);
    // replace() keeps the dead page out of history. A full navigation also
    // drops every in-memory cache (React Query, softphone, chat socket).
    window.location.replace('/');
  }
  return true;
}

/**
 * Core fetch wrapper used by all API modules.
 * Automatically injects the JWT Bearer token from localStorage and sets
 * Content-Type for JSON bodies. Throws ApiError on failure.
 *
 * 401 handling is `handleUnauthorized` above.
 */
export async function apiRequest<T>(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  body?: unknown,
  extraHeaders?: Readonly<Record<string, string>>,
): Promise<T> {
  const url = `${API_BASE}${path}`;

  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...extraHeaders,
  };

  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }

  // Inject Bearer token when present. The login endpoint itself does not
  // require a token, so omitting it there is fine — the header just won't be set.
  const token = getAuthToken();
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }

  const response = await fetch(url, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  if (response.status === 401 && handleUnauthorized(path, token !== null)) {
    // Throw so any in-flight promise chains stop cleanly.
    throw new ApiError(401, 'Session expired. Please sign in again.');
  }

  if (!response.ok) {
    let errorBody: unknown;
    try {
      errorBody = await response.json();
    } catch {
      errorBody = await response.text().catch(() => 'Unknown error');
    }
    const message = extractErrorMessage(errorBody);
    throw new ApiError(response.status, message, errorBody);
  }

  // Handle 204 No Content
  if (response.status === 204) {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}
