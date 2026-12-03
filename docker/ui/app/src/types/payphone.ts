/**
 * Payphone — the wire shapes of the `/payphone` routes
 * (docs/PAYPHONE_TAB_CONTRACT.md P2/P3). Everything under `/payphone/demo/*`
 * is the x402 payments demo's own body, passed through unchanged
 * (demos/x402/CONTRACT.md C3 routes and events, C5 call record, C6 agent).
 *
 * Every amount arrives twice: `<name>_atomic` (integer string) and
 * `<name>_usd` (decimal string, 6 places). The page shows the `_usd` value
 * and never does floating-point maths on money.
 */

/** `GET /payphone/status` — never an error for an administrator. */
export interface PayphoneStatus {
  configured: boolean;
  reachable: boolean;
  detail: string;
}

export type PayphoneScheme = 'exact' | 'upto' | 'batch-settlement';
export type PayphoneActor = 'service' | 'agent' | 'facilitator' | 'chain' | 'switch';

export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = { [key: string]: JsonValue };

export interface PayphoneEvent {
  id: number;
  at: string;
  actor: PayphoneActor;
  /** One of the contract's event kinds (C3); shown as protocol detail only. */
  kind: string;
  summary: string;
  call_id: string | null;
  payer: string | null;
  data: JsonObject;
}

export interface PayphoneEventsPage {
  events: PayphoneEvent[];
  last_id: number;
}

export type CallMode = 'capped' | 'open';
export type CallState = 'ringing' | 'active' | 'ended';
export type SettlementStatus = 'none' | 'pending' | 'settled' | 'failed' | 'not_required';
export type BillingRunId = number | string;

export interface CallRating {
  prefix: string;
  label: string;
  rate_per_minute_usd: string;
  connect_fee_usd: string;
  increment_seconds: number;
  increments: number | null;
}

export interface CallSettlement {
  status: SettlementStatus;
  transaction: string | null;
  billing_run_id: BillingRunId | null;
  settled_at: string | null;
  error: string | null;
}

export interface CallRecord {
  id: string;
  mode: CallMode;
  state: CallState;
  to: string;
  driver: string;
  payer: string;
  scheme: PayphoneScheme;
  channel_id: string | null;
  created_at: string;
  answered_at: string | null;
  ended_at: string | null;
  billsec: number;
  hangup_cause: string | null;
  hangup_by: string | null;
  max_seconds: number | null;
  paid_through: string | null;
  authorized_atomic: string;
  authorized_usd: string;
  charged_atomic: string;
  charged_usd: string;
  rated_atomic: string | null;
  rated_usd: string | null;
  credited_atomic: string;
  credited_usd: string;
  rating: CallRating;
  settlement: CallSettlement;
}

export interface PaymentChannel {
  channel_id: string;
  payer: string;
  deposit_atomic: string;
  deposit_usd: string;
  charged_atomic: string;
  charged_usd: string;
  claimed_atomic: string;
  claimed_usd: string;
  unclaimed_atomic: string;
  unclaimed_usd: string;
  remaining_atomic: string;
  remaining_usd: string;
  closed: boolean;
  active_call_id: string | null;
}

export interface BillingClaim {
  channel_id: string;
  payer: string;
  amount_atomic: string;
  amount_usd: string;
  call_ids: string[];
}

export interface BillingRun {
  id: BillingRunId;
  at: string;
  trigger: 'manual' | 'schedule';
  total_atomic: string;
  total_usd: string;
  claim_transaction: string | null;
  settle_transaction: string | null;
  claims: BillingClaim[];
  /** Channel ids left out of the run (they had a live call). */
  skipped: string[];
  error: string | null;
}

export interface ComponentHealth {
  ok: boolean;
  detail?: string;
}

export interface PayphoneHealth {
  ok: boolean;
  gate: ComponentHealth;
  driver: ComponentHealth & { driver?: string };
}

/**
 * `GET /payphone/demo/info`, normalised by `api/payphone.ts`. Anything the
 * service did not report is null (shown as "not reported").
 */
export interface PayphoneInfo {
  network: string | null;
  driver: string | null;
  payTo: string | null;
  maxCallSeconds: number | null;
  openInitialSeconds: number | null;
  openExtendSeconds: number | null;
  topupAmountsUsd: string[];
}

export interface AccountEntry {
  at: string;
  amount_atomic: string;
  amount_usd: string;
  kind: 'topup';
  transaction: string;
}

export interface PrepaidAccount {
  account: string;
  balance_atomic: string;
  balance_usd: string;
  entries: AccountEntry[];
}

/** One charging model's running total, from `GET /payphone/demo/summary`. */
export interface SchemeTotal {
  count: number;
  amountUsd: string;
}

/** `GET /payphone/demo/summary`, normalised: totals per charging model. */
export interface PayphoneSummary {
  schemes: Record<PayphoneScheme, SchemeTotal | null>;
  unclaimedUsd: string | null;
}

export type Scenario = 'topup' | 'capped_call' | 'open_call' | 'close_channel';

export type SimOutcome = 'answer' | 'no_answer' | 'busy' | 'failed';

/** Options of a simulated call; only valid with the simulated call driver. */
export interface SimOptions {
  outcome: SimOutcome;
  ring_seconds: number;
  remote_hangup_after: number | null;
}

/** `POST /payphone/demo/agent/run` body (C6). */
export type RunRequest =
  | { scenario: 'topup'; params: { amount_usd: string } }
  | { scenario: 'capped_call'; params: { to: string; max_seconds: number; talk_seconds: number; sim?: SimOptions } }
  | {
      scenario: 'open_call';
      params: {
        to: string;
        talk_seconds: number;
        sim?: SimOptions;
        /** How many EXTRA blocks of talk time to buy before the agent stops paying (0 = only the first block). Not seconds. */
        stop_paying_after?: number;
      };
    }
  | { scenario: 'close_channel'; params: Record<string, never> };

export type RunState = 'running' | 'done' | 'failed';

export interface AgentRun {
  id: string;
  scenario: Scenario;
  state: RunState;
  started_at: string;
  finished_at: string | null;
  result: JsonObject | null;
  error: string | null;
}

export interface AgentStatus {
  address: string;
  network: string;
  usdc_balance_atomic: string | null;
  usdc_balance_usd: string | null;
  channel: JsonObject | null;
  busy: boolean;
  last_run: AgentRun | null;
}

export interface RunAccepted {
  run_id: string;
}
