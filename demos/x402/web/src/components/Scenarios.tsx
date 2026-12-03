import { useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import type { Account, Scenario, ServiceInfo, SimOptions, SimOutcome } from '../api/types';
import type { AgentRunControl } from '../hooks/useAgentRun';
import type { Resource } from '../hooks/usePolling';
import { clock, usd } from '../lib/format';
import { JsonBlock, Notice, Spinner, TxLink } from './ui';

const DEFAULT_NUMBER = '+16175550123';
const E164_PATTERN = '\\+[1-9][0-9]{6,14}';
const USD_PATTERN = '[0-9]+(\\.[0-9]{1,6})?';

/** What moves at a step: money on the chain, a signed promise, or nothing. */
type Movement = 'chain' | 'signed' | 'none';

interface Step {
  movement: Movement;
  text: string;
}

const MOVEMENT_LABEL: Record<Movement, string> = {
  chain: 'Money moves on the chain',
  signed: 'A signed promise; nothing moves yet',
  none: 'No payment at this step',
};

function MoneySteps({ steps }: { steps: Step[] }) {
  return (
    <ol className="steps">
      {steps.map((step) => (
        <li key={step.text} className={`step step-${step.movement}`}>
          <span className="step-marker" aria-hidden="true" />
          <span>
            <span className="sr-only">{MOVEMENT_LABEL[step.movement]}: </span>
            {step.text}
          </span>
        </li>
      ))}
    </ol>
  );
}

function RunStatus({ scenario, control }: { scenario: Scenario; control: AgentRunControl }) {
  const run = control.run?.scenario === scenario ? control.run : null;
  const problem = control.problem?.scenario === scenario ? control.problem.message : null;

  return (
    <div className="run-status" aria-live="polite">
      {problem !== null && <Notice tone="danger">{problem}</Notice>}
      {run?.state === 'running' && <Spinner label="The agent is working on this now. Watch the timeline below." />}
      {run?.state === 'failed' && (
        <Notice tone="danger">The run did not finish: {run.error ?? 'the agent gave no reason.'}</Notice>
      )}
      {run?.state === 'done' && (
        <p className="run-done">
          <span className="run-done-mark" aria-hidden="true" />
          Finished at {clock(run.finished_at)}.
        </p>
      )}
      {run !== null && run.state !== 'running' && run.result !== null && (
        <details className="disclosure">
          <summary>What the agent reported</summary>
          <JsonBlock value={run.result} label="The agent's result for this run" />
        </details>
      )}
    </div>
  );
}

interface SimForm {
  outcome: SimOutcome;
  ringSeconds: string;
  remoteHangupAfter: string;
}

const SIM_DEFAULTS: SimForm = { outcome: 'answer', ringSeconds: '2', remoteHangupAfter: '' };

const OUTCOME_LABEL: Record<SimOutcome, string> = {
  answer: 'The call is answered',
  no_answer: 'Nobody answers',
  busy: 'The line is busy',
  failed: 'The call fails',
};

function toSim(form: SimForm): SimOptions {
  return {
    outcome: form.outcome,
    ring_seconds: Number(form.ringSeconds),
    remote_hangup_after: form.remoteHangupAfter === '' ? null : Number(form.remoteHangupAfter),
  };
}

function SimFields({ idPrefix, form, onChange }: { idPrefix: string; form: SimForm; onChange: (next: SimForm) => void }) {
  return (
    <details className="disclosure">
      <summary>Simulated call options</summary>
      <div className="field-grid">
        <label className="field" htmlFor={`${idPrefix}-outcome`}>
          <span className="field-label">What happens</span>
          <select
            id={`${idPrefix}-outcome`}
            className="input"
            value={form.outcome}
            onChange={(event) => onChange({ ...form, outcome: event.target.value as SimOutcome })}
          >
            {(Object.keys(OUTCOME_LABEL) as SimOutcome[]).map((outcome) => (
              <option key={outcome} value={outcome}>
                {OUTCOME_LABEL[outcome]}
              </option>
            ))}
          </select>
        </label>
        <label className="field" htmlFor={`${idPrefix}-ring`}>
          <span className="field-label">Rings for (seconds)</span>
          <input
            id={`${idPrefix}-ring`}
            className="input"
            type="number"
            min={0}
            max={60}
            step="any"
            required
            value={form.ringSeconds}
            onChange={(event) => onChange({ ...form, ringSeconds: event.target.value })}
          />
        </label>
        <label className="field field-wide" htmlFor={`${idPrefix}-remote`}>
          <span className="field-label">Other side hangs up after (seconds, optional)</span>
          <input
            id={`${idPrefix}-remote`}
            className="input"
            type="number"
            min={1}
            step="any"
            placeholder="Leave empty: the agent hangs up"
            value={form.remoteHangupAfter}
            onChange={(event) => onChange({ ...form, remoteHangupAfter: event.target.value })}
          />
        </label>
      </div>
    </details>
  );
}

function NumberField({ id, value, onChange }: { id: string; value: string; onChange: (next: string) => void }) {
  return (
    <label className="field field-wide" htmlFor={id}>
      <span className="field-label">Number to call</span>
      <input
        id={id}
        className="input mono"
        type="tel"
        required
        pattern={E164_PATTERN}
        title="A phone number in international format, for example +16175550123"
        value={value}
        onChange={(event) => onChange(event.target.value.trim())}
      />
    </label>
  );
}

function SecondsField({
  id,
  label,
  value,
  min,
  max,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  min: number;
  max?: number;
  onChange: (next: string) => void;
}) {
  return (
    <label className="field" htmlFor={id}>
      <span className="field-label">{label}</span>
      <input
        id={id}
        className="input"
        type="number"
        required
        min={min}
        max={max}
        step={1}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}

interface CardShellProps {
  index: number;
  title: string;
  scheme: string;
  tagline: string;
  sentence: string;
  steps: Step[];
  children: ReactNode;
}

function CardShell({ index, title, scheme, tagline, sentence, steps, children }: CardShellProps) {
  const headingId = `scenario-${index}`;
  return (
    <article className="card scenario" aria-labelledby={headingId}>
      <header className="scenario-head">
        <span className="scenario-index" aria-hidden="true">
          {index}
        </span>
        <div>
          <h3 id={headingId}>{title}</h3>
          <p className="scenario-tagline">{tagline}</p>
        </div>
        <code className="scheme-tag" title="The x402 scheme this uses">
          {scheme}
        </code>
      </header>
      <p className="scenario-sentence">{sentence}</p>
      <MoneySteps steps={steps} />
      {children}
    </article>
  );
}

interface CardProps {
  info: ServiceInfo | null;
  simulated: boolean;
  control: AgentRunControl;
}

function TopUpCard({ info, control, account }: CardProps & { account: Resource<Account> }) {
  const amounts = info?.topupAmountsUsd ?? [];
  const [chosen, setChosen] = useState('');
  const amount = chosen !== '' ? chosen : (amounts[0] ?? '5');
  const lastEntry = account.data?.entries.at(-1) ?? null;

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    void control.start({ scenario: 'topup', params: { amount_usd: amount } });
  };

  return (
    <CardShell
      index={1}
      title="Top up"
      scheme="exact"
      tagline="A fixed price, paid at once"
      sentence="The agent buys prepaid balance at a fixed price and pays all of it on the chain straight away."
      steps={[
        { movement: 'none', text: 'The agent asks to top up and is told the price.' },
        { movement: 'chain', text: 'It pays the full price at once.' },
        { movement: 'none', text: 'Its prepaid balance goes up by the same amount.' },
      ]}
    >
      <form className="scenario-form" onSubmit={submit}>
        <div className="field-grid">
          <label className="field field-wide" htmlFor="topup-amount">
            <span className="field-label">Amount (test dollars)</span>
            {amounts.length > 0 ? (
              <select
                id="topup-amount"
                className="input"
                value={amount}
                onChange={(event) => setChosen(event.target.value)}
              >
                {amounts.map((option) => (
                  <option key={option} value={option}>
                    {usd(option)}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id="topup-amount"
                className="input"
                inputMode="decimal"
                required
                pattern={USD_PATTERN}
                title="An amount in dollars, for example 5"
                value={amount}
                onChange={(event) => setChosen(event.target.value.trim())}
              />
            )}
          </label>
        </div>
        <p className="scenario-meta">
          Prepaid balance now:{' '}
          <strong>{account.data ? usd(account.data.balance_usd) : account.error !== null ? 'not available' : '—'}</strong>
          {lastEntry !== null && (
            <>
              {' · last top-up '}
              <TxLink hash={lastEntry.transaction} />
            </>
          )}
        </p>
        <button className="btn btn-primary" type="submit" disabled={control.busy}>
          Run top-up
        </button>
      </form>
      <RunStatus scenario="topup" control={control} />
    </CardShell>
  );
}

function CappedCard({ info, simulated, control }: CardProps) {
  const [to, setTo] = useState(DEFAULT_NUMBER);
  const [maxSeconds, setMaxSeconds] = useState('60');
  const [talkSeconds, setTalkSeconds] = useState('20');
  const [sim, setSim] = useState<SimForm>(SIM_DEFAULTS);

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    void control.start({
      scenario: 'capped_call',
      params: {
        to,
        max_seconds: Number(maxSeconds),
        talk_seconds: Number(talkSeconds),
        ...(simulated ? { sim: toSim(sim) } : {}),
      },
    });
  };

  return (
    <CardShell
      index={2}
      title="Capped call"
      scheme="upto"
      tagline="A signed ceiling; only the real cost is paid"
      sentence="The agent agrees to pay up to a ceiling, and after hang-up the call is rated and only what it really cost is settled, once."
      steps={[
        { movement: 'signed', text: 'The agent signs a ceiling: the most this call may cost.' },
        { movement: 'none', text: 'The call takes place, up to the seconds it asked for.' },
        { movement: 'chain', text: 'After hang-up the call is rated and only the real cost is settled.' },
        { movement: 'none', text: 'A call nobody answers costs nothing.' },
      ]}
    >
      <form className="scenario-form" onSubmit={submit}>
        <div className="field-grid">
          <NumberField id="capped-to" value={to} onChange={setTo} />
          <SecondsField
            id="capped-max"
            label="Pay for up to (seconds)"
            value={maxSeconds}
            min={6}
            max={info?.maxCallSeconds ?? undefined}
            onChange={setMaxSeconds}
          />
          <SecondsField id="capped-talk" label="Talk for (seconds)" value={talkSeconds} min={1} onChange={setTalkSeconds} />
        </div>
        {simulated && <SimFields idPrefix="capped-sim" form={sim} onChange={setSim} />}
        <button className="btn btn-primary" type="submit" disabled={control.busy}>
          Run capped call
        </button>
      </form>
      <RunStatus scenario="capped_call" control={control} />
    </CardShell>
  );
}

function OpenCard({ info, simulated, control }: CardProps) {
  const [to, setTo] = useState(DEFAULT_NUMBER);
  const [talkSeconds, setTalkSeconds] = useState('75');
  const [stopPaying, setStopPaying] = useState(false);
  const [stopAfter, setStopAfter] = useState('0');
  const [sim, setSim] = useState<SimForm>(SIM_DEFAULTS);
  const block = info?.openExtendSeconds ?? info?.openInitialSeconds ?? null;

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    void control.start({
      scenario: 'open_call',
      params: {
        to,
        talk_seconds: Number(talkSeconds),
        ...(simulated ? { sim: toSim(sim) } : {}),
        ...(stopPaying ? { stop_paying_after: Number(stopAfter) } : {}),
      },
    });
  };

  return (
    <CardShell
      index={3}
      title="Open-ended call"
      scheme="batch-settlement"
      tagline="Pay as you talk; billed later"
      sentence="The agent opens a payment channel and signs a voucher for each block of talk time; the rated call record is the bill, claimed later in a billing run."
      steps={[
        { movement: 'chain', text: 'The agent opens a channel by making a deposit.' },
        {
          movement: 'signed',
          text:
            block === null
              ? 'It signs a voucher for each block of talk time.'
              : `It signs a voucher for each ${block} seconds of talk time.`,
        },
        { movement: 'none', text: 'After hang-up the call is rated; talk time paid for but not used is credited back.' },
        { movement: 'chain', text: 'A later billing run claims every finished call in one payment.' },
      ]}
    >
      <form className="scenario-form" onSubmit={submit}>
        <div className="field-grid">
          <NumberField id="open-to" value={to} onChange={setTo} />
          <SecondsField id="open-talk" label="Talk for (seconds)" value={talkSeconds} min={1} onChange={setTalkSeconds} />
          {stopPaying && (
            <SecondsField id="open-stop" label="Extra blocks to buy before stopping" value={stopAfter} min={0} onChange={setStopAfter} />
          )}
        </div>
        <label className="check" htmlFor="open-stop-paying">
          <input
            id="open-stop-paying"
            type="checkbox"
            checked={stopPaying}
            onChange={(event) => setStopPaying(event.target.checked)}
          />
          <span>
            <strong>Stop paying</strong> part-way, to show the service ending a call that is no longer paid for
          </span>
        </label>
        {simulated && <SimFields idPrefix="open-sim" form={sim} onChange={setSim} />}
        <div className="button-row">
          <button className="btn btn-primary" type="submit" disabled={control.busy}>
            Run open-ended call
          </button>
          <button
            className="btn btn-secondary"
            type="button"
            disabled={control.busy}
            onClick={() => void control.start({ scenario: 'close_channel', params: {} })}
            title="The agent closes its channel and gets the unspent deposit back"
          >
            Close channel
          </button>
        </div>
      </form>
      <RunStatus scenario="open_call" control={control} />
      <RunStatus scenario="close_channel" control={control} />
    </CardShell>
  );
}

interface ScenariosProps extends CardProps {
  account: Resource<Account>;
  agentError: string | null;
}

export function Scenarios({ info, simulated, control, account, agentError }: ScenariosProps) {
  return (
    <section className="section" aria-labelledby="scenarios-title">
      <div className="section-head">
        <div>
          <h2 id="scenarios-title">Three ways a machine can pay</h2>
          <p className="section-lede">
            Press Run and the agent does the rest: it asks, is told the price, pays, and the call happens.
          </p>
        </div>
        <ul className="legend" aria-label="What the markers mean">
          <li className="step-chain">
            <span className="step-marker" aria-hidden="true" />
            Money moves on the chain
          </li>
          <li className="step-signed">
            <span className="step-marker" aria-hidden="true" />A signed promise; nothing moves yet
          </li>
        </ul>
      </div>
      {agentError !== null && <Notice tone="danger">{agentError} The Run buttons need the agent.</Notice>}
      {control.busyElsewhere && (
        <Notice tone="info">The agent is busy with another run. The Run buttons come back when it finishes.</Notice>
      )}
      <div className="scenario-grid">
        <TopUpCard info={info} simulated={simulated} control={control} account={account} />
        <CappedCard info={info} simulated={simulated} control={control} />
        <OpenCard info={info} simulated={simulated} control={control} />
      </div>
    </section>
  );
}
