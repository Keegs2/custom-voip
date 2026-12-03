/**
 * Fixtures for `?mock=1` in development builds, so every state of the page
 * can be checked without a service. Never part of a production build (see
 * main.tsx). `&case=` picks a variation: empty, agent-down, busy, offline.
 */
import { ApiError } from './client';
import type {
  AgentRun,
  AgentStatus,
  Api,
  Backend,
  BillingRun,
  CallRating,
  CallRecord,
  Channel,
  DemoEvent,
  RunRequest,
  ServiceInfo,
} from './types';

type MockCase = 'full' | 'empty' | 'agent-down' | 'busy' | 'offline';

const AGENT = '0x7a3f9c1e5b2d4f6081a2b3c4d5e6f70812345678';
const SELLER = '0x51c0ffee00000000000000000000000000c0ffee';
const CHANNEL = '0x9d1e4b7a2c5f80316e9a4d7b0c3f6e29518a4d70b3c6f92e5a81d4b70c3f6e29';
const NETWORK = 'eip155:84532';
const USDC = '0x036CbD53842c5426634e7929541eC2318f3dCF7e';

const tx = (seed: string): string => `0x${seed.repeat(64).slice(0, 64)}`;
const minutesAgo = (minutes: number, seconds = 0): string =>
  new Date(Date.now() - minutes * 60_000 + seconds * 1000).toISOString();

const RATING: Omit<CallRating, 'increments'> = {
  prefix: '1',
  label: 'US and Canada',
  rate_per_minute_usd: '0.060000',
  connect_fee_usd: '0.010000',
  increment_seconds: 6,
};

const CALLS: CallRecord[] = [
  {
    id: 'call_a1b2c3d4e5f6a7b8c9d0',
    mode: 'open',
    state: 'active',
    to: '+16175550123',
    driver: 'simulated',
    payer: AGENT,
    scheme: 'batch-settlement',
    channel_id: CHANNEL,
    created_at: minutesAgo(1),
    answered_at: minutesAgo(1, 2),
    ended_at: null,
    billsec: 0,
    hangup_cause: null,
    hangup_by: null,
    max_seconds: null,
    paid_through: minutesAgo(0, 30),
    authorized_atomic: '70000',
    authorized_usd: '0.070000',
    charged_atomic: '70000',
    charged_usd: '0.070000',
    rated_atomic: null,
    rated_usd: null,
    credited_atomic: '0',
    credited_usd: '0.000000',
    rating: { ...RATING, increments: null },
    settlement: { status: 'none', transaction: null, billing_run_id: null, settled_at: null, error: null },
  },
  {
    id: 'call_b2c3d4e5f6a7b8c9d0e1',
    mode: 'open',
    state: 'ended',
    to: '+16175550123',
    driver: 'simulated',
    payer: AGENT,
    scheme: 'batch-settlement',
    channel_id: CHANNEL,
    created_at: minutesAgo(6),
    answered_at: minutesAgo(6, 2),
    ended_at: minutesAgo(6, 43),
    billsec: 41,
    hangup_cause: 'caller_hangup',
    hangup_by: 'caller',
    max_seconds: null,
    paid_through: minutesAgo(6, 62),
    authorized_atomic: '70000',
    authorized_usd: '0.070000',
    charged_atomic: '70000',
    charged_usd: '0.070000',
    rated_atomic: '52000',
    rated_usd: '0.052000',
    credited_atomic: '18000',
    credited_usd: '0.018000',
    rating: { ...RATING, increments: 7 },
    settlement: { status: 'pending', transaction: null, billing_run_id: null, settled_at: null, error: null },
  },
  {
    id: 'call_c3d4e5f6a7b8c9d0e1f2',
    mode: 'capped',
    state: 'ended',
    to: '+16175550123',
    driver: 'simulated',
    payer: AGENT,
    scheme: 'upto',
    channel_id: null,
    created_at: minutesAgo(12),
    answered_at: minutesAgo(12, 2),
    ended_at: minutesAgo(12, 22),
    billsec: 20,
    hangup_cause: 'caller_hangup',
    hangup_by: 'caller',
    max_seconds: 60,
    paid_through: null,
    authorized_atomic: '70000',
    authorized_usd: '0.070000',
    charged_atomic: '34000',
    charged_usd: '0.034000',
    rated_atomic: '34000',
    rated_usd: '0.034000',
    credited_atomic: '0',
    credited_usd: '0.000000',
    rating: { ...RATING, increments: 4 },
    settlement: {
      status: 'settled',
      transaction: tx('c3'),
      billing_run_id: null,
      settled_at: minutesAgo(12, 26),
      error: null,
    },
  },
  {
    id: 'call_d4e5f6a7b8c9d0e1f2a3',
    mode: 'capped',
    state: 'ended',
    to: '+12125550188',
    driver: 'simulated',
    payer: AGENT,
    scheme: 'upto',
    channel_id: null,
    created_at: minutesAgo(18),
    answered_at: null,
    ended_at: minutesAgo(18, 30),
    billsec: 0,
    hangup_cause: 'no_answer',
    hangup_by: 'switch',
    max_seconds: 120,
    paid_through: null,
    authorized_atomic: '130000',
    authorized_usd: '0.130000',
    charged_atomic: '0',
    charged_usd: '0.000000',
    rated_atomic: '0',
    rated_usd: '0.000000',
    credited_atomic: '0',
    credited_usd: '0.000000',
    rating: { ...RATING, increments: 0 },
    settlement: { status: 'not_required', transaction: null, billing_run_id: null, settled_at: null, error: null },
  },
  {
    id: 'call_e5f6a7b8c9d0e1f2a3b4',
    mode: 'open',
    state: 'ended',
    to: '+16175550123',
    driver: 'simulated',
    payer: AGENT,
    scheme: 'batch-settlement',
    channel_id: CHANNEL,
    created_at: minutesAgo(30),
    answered_at: minutesAgo(30, 2),
    ended_at: minutesAgo(30, 35),
    billsec: 33,
    hangup_cause: 'payment_lapsed',
    hangup_by: 'service',
    max_seconds: null,
    paid_through: minutesAgo(30, 32),
    authorized_atomic: '40000',
    authorized_usd: '0.040000',
    charged_atomic: '40000',
    charged_usd: '0.040000',
    rated_atomic: '40000',
    rated_usd: '0.040000',
    credited_atomic: '0',
    credited_usd: '0.000000',
    rating: { ...RATING, increments: 5 },
    settlement: {
      status: 'settled',
      transaction: tx('e5'),
      billing_run_id: 1,
      settled_at: minutesAgo(25),
      error: null,
    },
  },
  {
    id: 'call_f6a7b8c9d0e1f2a3b4c5',
    mode: 'capped',
    state: 'ended',
    to: '+16175550123',
    driver: 'simulated',
    payer: AGENT,
    scheme: 'upto',
    channel_id: null,
    created_at: minutesAgo(40),
    answered_at: minutesAgo(40, 2),
    ended_at: minutesAgo(40, 62),
    billsec: 60,
    hangup_cause: 'max_duration',
    hangup_by: 'service',
    max_seconds: 60,
    paid_through: null,
    authorized_atomic: '70000',
    authorized_usd: '0.070000',
    charged_atomic: '0',
    charged_usd: '0.000000',
    rated_atomic: '70000',
    rated_usd: '0.070000',
    credited_atomic: '0',
    credited_usd: '0.000000',
    rating: { ...RATING, increments: 10 },
    settlement: {
      status: 'failed',
      transaction: null,
      billing_run_id: null,
      settled_at: null,
      error: 'The facilitator refused the settlement: the authorization had expired.',
    },
  },
];

const CHANNELS: Channel[] = [
  {
    channel_id: CHANNEL,
    payer: AGENT,
    deposit_atomic: '1000000',
    deposit_usd: '1.000000',
    charged_atomic: '162000',
    charged_usd: '0.162000',
    claimed_atomic: '40000',
    claimed_usd: '0.040000',
    unclaimed_atomic: '122000',
    unclaimed_usd: '0.122000',
    remaining_atomic: '838000',
    remaining_usd: '0.838000',
    closed: false,
    active_call_id: 'call_a1b2c3d4e5f6a7b8c9d0',
  },
];

const RUNS: BillingRun[] = [
  {
    id: 1,
    at: minutesAgo(25),
    trigger: 'schedule',
    total_atomic: '40000',
    total_usd: '0.040000',
    claim_transaction: tx('1a'),
    settle_transaction: tx('e5'),
    claims: [
      {
        channel_id: CHANNEL,
        payer: AGENT,
        amount_atomic: '40000',
        amount_usd: '0.040000',
        call_ids: ['call_e5f6a7b8c9d0e1f2a3b4'],
      },
    ],
    skipped: [],
    error: null,
  },
];

const CAPPED = 'call_c3d4e5f6a7b8c9d0e1f2';
const OPEN = 'call_b2c3d4e5f6a7b8c9d0e1';

const requirement = (scheme: string, amount: string, timeout: number) => ({
  scheme,
  network: NETWORK,
  amount,
  asset: USDC,
  payTo: SELLER,
  maxTimeoutSeconds: timeout,
});

const EVENT_SEEDS: Array<Omit<DemoEvent, 'id' | 'payer'>> = [
  { at: minutesAgo(45), actor: 'agent', kind: 'agent_run_started', summary: 'The agent started a top-up of $5.00.', call_id: null, data: { scenario: 'topup' } },
  { at: minutesAgo(45, 1), actor: 'agent', kind: 'agent_request', summary: 'The agent asked to top up its prepaid balance by $5.00.', call_id: null, data: { method: 'POST', path: '/v1/topup' } },
  { at: minutesAgo(45, 1), actor: 'service', kind: 'challenge_issued', summary: 'The service asked for payment: exactly $5.00.', call_id: null, data: { requirement: requirement('exact', '5000000', 60) } },
  { at: minutesAgo(45, 2), actor: 'agent', kind: 'agent_challenge', summary: 'The agent read the price and checked it against its spending limit.', call_id: null, data: { limit_usd: '10.000000' } },
  { at: minutesAgo(45, 2), actor: 'agent', kind: 'agent_signed', summary: 'The agent signed a payment of $5.00.', call_id: null, data: { payload: { signature: '0x8f3a2b1c9d…' } } },
  { at: minutesAgo(45, 3), actor: 'facilitator', kind: 'payment_verified', summary: 'The payment was checked and is valid.', call_id: null, data: { requirement: requirement('exact', '5000000', 60), payload: { signature: '0x8f3a2b1c9d…' } } },
  { at: minutesAgo(45, 6), actor: 'chain', kind: 'payment_settled', summary: '$5.00 moved from the agent to the service on the test chain.', call_id: null, data: { transaction: tx('5a'), network: NETWORK } },
  { at: minutesAgo(45, 6), actor: 'service', kind: 'topup_credited', summary: 'The agent’s prepaid balance went up by $5.00.', call_id: null, data: { balance_usd: '5.000000' } },
  { at: minutesAgo(45, 7), actor: 'agent', kind: 'agent_run_finished', summary: 'The agent finished the top-up.', call_id: null, data: {} },
  { at: minutesAgo(41), actor: 'facilitator', kind: 'payment_rejected', summary: 'A payment was refused: it was signed for the wrong amount.', call_id: null, data: { reason: 'amount_mismatch' } },
  { at: minutesAgo(30), actor: 'chain', kind: 'channel_deposit', summary: 'The agent opened a payment channel with a $1.00 deposit.', call_id: 'call_e5f6a7b8c9d0e1f2a3b4', data: { channel_id: CHANNEL, transaction: tx('de') } },
  { at: minutesAgo(25), actor: 'service', kind: 'billing_run', summary: 'A billing run claimed $0.04 for 1 call in one payment.', call_id: null, data: { billing_run_id: 1, claim_transaction: tx('1a'), settle_transaction: tx('e5') } },
  { at: minutesAgo(18), actor: 'service', kind: 'challenge_issued', summary: 'The service asked for payment: up to $0.13.', call_id: 'call_d4e5f6a7b8c9d0e1f2a3', data: { requirement: requirement('upto', '130000', 330) } },
  { at: minutesAgo(18, 1), actor: 'switch', kind: 'call_ringing', summary: 'The phone is ringing.', call_id: 'call_d4e5f6a7b8c9d0e1f2a3', data: {} },
  { at: minutesAgo(18, 30), actor: 'switch', kind: 'call_ended', summary: 'Nobody answered the call.', call_id: 'call_d4e5f6a7b8c9d0e1f2a3', data: { hangup_cause: 'no_answer' } },
  { at: minutesAgo(18, 30), actor: 'service', kind: 'payment_released', summary: 'The call cost nothing, so the agent’s promise was dropped.', call_id: 'call_d4e5f6a7b8c9d0e1f2a3', data: {} },
  { at: minutesAgo(12), actor: 'service', kind: 'challenge_issued', summary: 'The service asked for payment: up to $0.07.', call_id: CAPPED, data: { requirement: requirement('upto', '70000', 270) } },
  { at: minutesAgo(12, 1), actor: 'facilitator', kind: 'payment_verified', summary: 'The agent’s signed ceiling of $0.07 was checked and is valid.', call_id: CAPPED, data: { requirement: requirement('upto', '70000', 270), payload: { signature: '0x41be77d0aa…' } } },
  { at: minutesAgo(12, 1), actor: 'switch', kind: 'call_ringing', summary: 'The phone is ringing.', call_id: CAPPED, data: {} },
  { at: minutesAgo(12, 2), actor: 'switch', kind: 'call_answered', summary: 'The call was answered.', call_id: CAPPED, data: {} },
  { at: minutesAgo(12, 22), actor: 'switch', kind: 'call_ended', summary: 'The agent hung up after 20 seconds.', call_id: CAPPED, data: { billsec: 20, hangup_cause: 'caller_hangup' } },
  { at: minutesAgo(12, 22), actor: 'service', kind: 'cdr_rated', summary: 'The call was rated at $0.034.', call_id: CAPPED, data: { increments: 4, rated_usd: '0.034000' } },
  { at: minutesAgo(12, 26), actor: 'chain', kind: 'payment_settled', summary: '$0.034 was settled: the real cost, not the $0.07 ceiling.', call_id: CAPPED, data: { transaction: tx('c3'), network: NETWORK } },
  { at: minutesAgo(6), actor: 'service', kind: 'challenge_issued', summary: 'The service asked for payment for the first 30 seconds: $0.04.', call_id: OPEN, data: { requirement: requirement('batch-settlement', '40000', 150) } },
  { at: minutesAgo(6, 2), actor: 'switch', kind: 'call_answered', summary: 'The call was answered.', call_id: OPEN, data: {} },
  { at: minutesAgo(6, 2), actor: 'service', kind: 'channel_charged', summary: 'A voucher for the first 30 seconds ($0.04) was accepted. Nothing went on the chain.', call_id: OPEN, data: { channel_id: CHANNEL } },
  { at: minutesAgo(6, 27), actor: 'service', kind: 'call_extended', summary: 'The agent bought the next 30 seconds with a new voucher ($0.03).', call_id: OPEN, data: { channel_id: CHANNEL } },
  { at: minutesAgo(6, 43), actor: 'switch', kind: 'call_ended', summary: 'The agent hung up after 41 seconds.', call_id: OPEN, data: { billsec: 41 } },
  { at: minutesAgo(6, 43), actor: 'service', kind: 'cdr_rated', summary: 'The call was rated at $0.052.', call_id: OPEN, data: { increments: 7 } },
  { at: minutesAgo(6, 43), actor: 'service', kind: 'channel_credited', summary: '$0.018 of unused talk time was credited back to the channel.', call_id: OPEN, data: { channel_id: CHANNEL } },
  { at: minutesAgo(2), actor: 'chain', kind: 'channel_closed', summary: 'An earlier channel was closed and its unspent deposit returned.', call_id: null, data: { transaction: tx('cc') } },
  { at: minutesAgo(1, 2), actor: 'switch', kind: 'call_answered', summary: 'The call was answered.', call_id: 'call_a1b2c3d4e5f6a7b8c9d0', data: {} },
];

const INFO: ServiceInfo = {
  network: NETWORK,
  driver: 'simulated',
  payTo: SELLER,
  facilitatorUrl: 'https://x402.org/facilitator',
  maxCallSeconds: 600,
  openInitialSeconds: 30,
  openExtendSeconds: 30,
  openGraceSeconds: 3,
  topupAmountsUsd: ['1.000000', '5.000000', '10.000000'],
  incrementSeconds: 6,
  rates: [RATING],
};

const MOCK_RUN_POLLS = 4;

export function createMockBackend(caseName: string | null): Backend {
  const mode: MockCase =
    caseName === 'empty' || caseName === 'agent-down' || caseName === 'busy' || caseName === 'offline'
      ? caseName
      : 'full';
  const empty = mode === 'empty';

  const events: DemoEvent[] = empty ? [] : EVENT_SEEDS.map((seed, index) => ({ ...seed, id: index + 1, payer: AGENT }));
  const runs = empty ? [] : [...RUNS];
  let activeRun: AgentRun | null = null;
  let pollsLeft = 0;

  const emit = (kind: DemoEvent['kind'], summary: string): void => {
    events.push({
      id: events.length + 1,
      at: new Date().toISOString(),
      actor: 'agent',
      kind,
      summary,
      call_id: null,
      payer: AGENT,
      data: {},
    });
  };

  const reachable = async (): Promise<void> => {
    if (mode === 'offline') throw new ApiError(0, 'network', 'The service could not be reached.');
  };
  const agentUp = async (): Promise<void> => {
    await reachable();
    if (mode === 'agent-down') throw new ApiError(502, 'agent_unreachable', 'The agent could not be reached.');
  };

  const api: Api = {
    health: async () => {
      await reachable();
      return {
        ok: true,
        gate: { ok: true, detail: 'The facilitator answers.' },
        driver: { ok: true, driver: 'simulated', detail: 'Simulated calls.' },
      };
    },
    info: async () => {
      await reachable();
      return INFO;
    },
    account: async (address) => {
      await reachable();
      return {
        account: address,
        balance_atomic: empty ? '0' : '5000000',
        balance_usd: empty ? '0.000000' : '5.000000',
        entries: empty
          ? []
          : [{ at: minutesAgo(45, 6), amount_atomic: '5000000', amount_usd: '5.000000', kind: 'topup', transaction: tx('5a') }],
      };
    },
    events: async (after, limit) => {
      await reachable();
      const page = events.filter((event) => event.id > after).slice(0, limit);
      return { events: page, last_id: page.at(-1)?.id ?? after };
    },
    calls: async (limit, offset) => {
      await reachable();
      return empty ? [] : CALLS.slice(offset, offset + limit);
    },
    call: async (callId) => {
      await reachable();
      const found = CALLS.find((call) => call.id === callId);
      if (found === undefined) throw new ApiError(404, 'not_found', 'There is no call with that id.');
      return found;
    },
    channels: async () => {
      await reachable();
      return empty ? [] : CHANNELS;
    },
    billingRuns: async () => {
      await reachable();
      return runs;
    },
    runBilling: async () => {
      await reachable();
      const run: BillingRun = {
        id: runs.length + 1,
        at: new Date().toISOString(),
        trigger: 'manual',
        total_atomic: empty ? '0' : '52000',
        total_usd: empty ? '0.000000' : '0.052000',
        claim_transaction: empty ? null : tx('2b'),
        settle_transaction: empty ? null : tx('2c'),
        claims: empty
          ? []
          : [{ channel_id: CHANNEL, payer: AGENT, amount_atomic: '52000', amount_usd: '0.052000', call_ids: [OPEN] }],
        skipped: empty ? [] : [CHANNEL],
        error: null,
      };
      runs.push(run);
      return run;
    },
    agentStatus: async (): Promise<AgentStatus> => {
      await agentUp();
      return {
        address: AGENT,
        network: NETWORK,
        usdc_balance_atomic: empty ? null : '14500000',
        usdc_balance_usd: empty ? null : '14.500000',
        channel: null,
        busy: mode === 'busy' || activeRun?.state === 'running',
        last_run: activeRun,
      };
    },
    agentRun: async (request: RunRequest) => {
      await agentUp();
      if (mode === 'busy' || activeRun?.state === 'running') {
        throw new ApiError(409, 'busy', 'The agent is already running a scenario.');
      }
      activeRun = {
        id: `run_${Date.now()}`,
        scenario: request.scenario,
        state: 'running',
        started_at: new Date().toISOString(),
        finished_at: null,
        result: null,
        error: null,
      };
      pollsLeft = MOCK_RUN_POLLS;
      emit('agent_run_started', `The agent started the ${request.scenario.replace('_', ' ')} scenario.`);
      return { run_id: activeRun.id };
    },
    agentRunState: async (runId) => {
      await agentUp();
      if (activeRun === null || activeRun.id !== runId) throw new ApiError(404, 'not_found', 'There is no run with that id.');
      if (activeRun.state === 'running') {
        pollsLeft -= 1;
        if (pollsLeft <= 0) {
          const failed = activeRun.scenario === 'close_channel';
          activeRun = {
            ...activeRun,
            state: failed ? 'failed' : 'done',
            finished_at: new Date().toISOString(),
            result: failed ? null : { transaction: tx('ab'), note: 'Fixture result.' },
            error: failed ? 'The channel has a call in progress (channel_busy).' : null,
          };
          emit('agent_run_finished', failed ? 'The agent could not finish the run.' : 'The agent finished the run.');
        }
      }
      return activeRun;
    },
  };

  return {
    verify: async (token) => {
      await reachable();
      if (token === 'wrong') throw new ApiError(401, 'unauthorized', 'The admin token is not valid.');
    },
    connect: () => api,
  };
}
