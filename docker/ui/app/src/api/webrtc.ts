import { ApiError, apiRequest } from './client';
import type { WebRTCCredentials } from '../types/softphone';

/**
 * STUN-only fallback used only when the API omits ICE configuration entirely
 * (e.g. an older API build). Production responses include STUN *and*
 * time-limited TURN servers, which always take precedence over this default —
 * TURN is what lets media traverse symmetric NATs/firewalls.
 */
const DEFAULT_ICE_SERVERS: RTCIceServer[] = [{ urls: 'stun:stun.l.google.com:19302' }];

function withIceDefault(creds: WebRTCCredentials): WebRTCCredentials {
  // Defense-in-depth: guarantee a usable ICE config so the peer connection
  // always has servers to gather candidates from. The API's iceServers
  // (including TURN) are used verbatim when present; we only substitute the
  // STUN-only default if the response is missing or empty.
  return {
    ...creds,
    ice_servers:
      Array.isArray(creds.ice_servers) && creds.ice_servers.length > 0
        ? creds.ice_servers
        : DEFAULT_ICE_SERVERS,
  };
}

/**
 * What `GET /webrtc/credentials` said about the signed-in user's phone line:
 *   - `ready`        200: an extension, with the credentials to register it.
 *   - `none`         404: unified communications without an extension (a
 *                    chat-only user): chat and contacts, no calls.
 *   - `unavailable`  anything else (403 product not enabled, 503, network):
 *                    nothing to show.
 */
export type PhoneLineResult =
  | { status: 'ready'; credentials: WebRTCCredentials }
  | { status: 'none' }
  | { status: 'unavailable' };

/**
 * Fetch WebRTC credentials for the current user's extension: the WebSocket
 * URL, SIP login, password and ICE server configuration (STUN + time-limited
 * TURN) the Verto client feeds into every RTCPeerConnection it creates, or
 * WHY there are none (see PhoneLineResult). Never rejects.
 */
export async function getPhoneLine(): Promise<PhoneLineResult> {
  try {
    const creds = await apiRequest<WebRTCCredentials>('GET', '/webrtc/credentials');
    return { status: 'ready', credentials: withIceDefault(creds) };
  } catch (err) {
    return err instanceof ApiError && err.status === 404 ? { status: 'none' } : { status: 'unavailable' };
  }
}
