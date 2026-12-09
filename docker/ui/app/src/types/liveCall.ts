/**
 * Live (in-progress) calls and the in-dialog control plane.
 *
 * `GET /calls/live` is tenant-scoped and may be empty. When the FreeSWITCH ESL
 * bridge is unreachable the API returns `esl_connected: false` so the UI can show
 * a "control plane offline" state instead of an empty table.
 *
 * Control is `POST /calls/{uuid}/update` with `{ action, target?, digits? }`
 * (`target` is the transfer destination). A failure is an HTTP error; a
 * success answers `{ status: "success", confirmed }`, where `confirmed` is
 * true once FreeSWITCH reported the matching event.
 *
 * Programmable Voice calls are controlled from their own call page
 * (`/programmable-voice/calls/:callSid`), which is where redirecting a call
 * to new instructions lives.
 */
export type CallDirection = 'inbound' | 'outbound';

export interface LiveCall {
  uuid: string;
  customer_id: number;
  caller: string;
  dest: string;
  direction: CallDirection;
  state: string;
  answered_at: string | null;
}

export interface LiveCallsResponse {
  calls: LiveCall[];
  esl_connected?: boolean;
}

export type CallAction = 'hangup' | 'transfer' | 'dtmf';

export interface CallUpdateRequest {
  action: CallAction;
  /** transfer destination (action=transfer) */
  target?: string;
  /** DTMF digits to play in-band (action=dtmf) */
  digits?: string;
}

export interface CallUpdateResponse {
  status: string;
  /** True once FreeSWITCH reported the matching event. */
  confirmed: boolean;
}
