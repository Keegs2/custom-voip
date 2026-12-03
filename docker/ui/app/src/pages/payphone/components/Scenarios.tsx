/**
 * The three charging models, side by side. Each card answers the same three
 * questions in plain words (what the agent agrees to, when money moves, what
 * happens to money that is not used) so the models read as different at a
 * glance; the protocol's own steps and scheme name are one click away.
 */
import { useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { Button } from '../../../components/ui/Button';
import { Select } from '../../../components/ui/Select';
import { Disclosure } from '../../../components/layout/kit';
import type {
  PayphoneInfo,
  PayphoneScheme,
  PayphoneSummary,
  PrepaidAccount,
  Scenario,
  SchemeTotal,
  SimOptions,
  SimOutcome,
} from '../../../types/payphone';
import { clock, plural, usd } from '../format';
import type { AgentRunControl, Loaded } from '../hooks';
import { OUTCOME_LABEL } from '../labels';
import { JsonBlock, Notice, TxLink, Working } from './bits';

const DEFAULT_NUMBER = '+16175550123';
const E164_PATTERN = '\\+[1-9][0-9]{6,14}';
const USD_PATTERN = '[0-9]+(\\.[0-9]{1,6})?';

const OUTCOME_OPTIONS = (Object.keys(OUTCOME_LABEL) as SimOutcome[]).map((outcome) => ({
  value: outcome,
  label: OUTCOME_LABEL[outcome],
}));

/** What moves at a step: money on the chain, a signed promise, or nothing. */
type Movement = 'chain' | 'signed' | 'none';

interface Step {
  movement: Movement;
  text: string;
}

const MOVEMENT_TAG: Record<Movement, string | null> = {
  chain: 'Money moves on the chain',
  signed: 'Signed promise, nothing moves yet',
  none: null,
};

function MoneySteps({ steps }: { steps: Step[] }) {
  return (
    <ol className="pp-steps">
      {steps.map((step) => {
        const tag = MOVEMENT_TAG[step.movement];
        return (
          <li key={step.text} className={`pp-step pp-step--${step.movement}`}>
            <span className="pp-step-marker" aria-hidden="true" />
            <span>
              {step.text}
              {tag !== null && <span className="pp-step-tag">{tag}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function RunStatus({ scenario, control }: { scenario: Scenario; control: AgentRunControl }) {
  const run = control.run?.scenario === scenario ? control.run : null;
  const problem = control.problem?.scenario === scenario ? control.problem.message : null;

  return (
    <div className="pp-run-status" aria-live="polite">
      {problem !== null && <Notice tone="danger">{problem}</Notice>}
      {run?.state === 'running' && <Working label="The agent is working on this now. Watch the steps appear below." />}
      {run?.state === 'failed' && (
        <Notice tone="danger">The run did not finish: {run.error ?? 'the agent gave no reason.'}</Notice>
      )}
      {run?.state === 'done' && <Notice tone="ok">Finished at {clock(run.finished_at)}.</Notice>}
      {run !== null && run.state !== 'running' && run.result !== null && (
        <Disclosure variant="bare" headingLevel={4} title="What the agent reported">
          <JsonBlock value={run.result} label="The agent's result for this run" />
        </Disclosure>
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

function toSim(form: SimForm): SimOptions {
  return {
    outcome: form.outcome,
    ring_seconds: Number(form.ringSeconds),
    remote_hangup_after: form.remoteHangupAfter === '' ? null : Number(form.remoteHangupAfter),
  };
}

function SimFields({ idPrefix, form, onChange }: { idPrefix: string; form: SimForm; onChange: (next: SimForm) => void }) {
  return (
    <Disclosure variant="bare" headingLevel={4} title="Simulated call options">
      <div className="pp-fields">
        <div className="pp-field">
          <label className="dl-flabel" htmlFor={`${idPrefix}-outcome`}>
            What happens
          </label>
          <Select
            id={`${idPrefix}-outcome`}
            value={form.outcome}
            options={OUTCOME_OPTIONS}
            onChange={(outcome) => onChange({ ...form, outcome })}
            style={{ width: '100%' }}
          />
        </div>
        <div className="pp-field">
          <label className="dl-flabel" htmlFor={`${idPrefix}-ring`}>
            Rings for (seconds)
          </label>
          <input
            id={`${idPrefix}-ring`}
            className="dl-input pp-input"
            type="number"
            min={0}
            max={60}
            step="any"
            required
            value={form.ringSeconds}
            onChange={(event) => onChange({ ...form, ringSeconds: event.target.value })}
          />
        </div>
        <div className="pp-field pp-field--wide">
          <label className="dl-flabel" htmlFor={`${idPrefix}-remote`}>
            Other side hangs up after (seconds, optional)
          </label>
          <input
            id={`${idPrefix}-remote`}
            className="dl-input pp-input"
            type="number"
            min={1}
            step="any"
            placeholder="Leave empty: the agent hangs up"
            value={form.remoteHangupAfter}
            onChange={(event) => onChange({ ...form, remoteHangupAfter: event.target.value })}
          />
        </div>
      </div>
    </Disclosure>
  );
}

function NumberField({ id, value, onChange }: { id: string; value: string; onChange: (next: string) => void }) {
  return (
    <div className="pp-field pp-field--wide">
      <label className="dl-flabel" htmlFor={id}>
        Number to call
      </label>
      <input
        id={id}
        className="dl-input dl-input-mono pp-input"
        type="tel"
        required
        pattern={E164_PATTERN}
        title="A phone number in international format, for example +16175550123"
        value={value}
        onChange={(event) => onChange(event.target.value.trim())}
      />
    </div>
  );
}

interface WholeNumberFieldProps {
  id: string;
  label: string;
  value: string;
  min: number;
  max?: number;
  help?: string;
  wide?: boolean;
  onChange: (next: string) => void;
}

function WholeNumberField({ id, label, value, min, max, help, wide = false, onChange }: WholeNumberFieldProps) {
  const helpId = `${id}-help`;
  return (
    <div className={wide ? 'pp-field pp-field--wide' : 'pp-field'}>
      <label className="dl-flabel" htmlFor={id}>
        {label}
      </label>
      <input
        id={id}
        className="dl-input pp-input"
        type="number"
        required
        min={min}
        max={max}
        step={1}
        value={value}
        aria-describedby={help === undefined ? undefined : helpId}
        onChange={(event) => onChange(event.target.value)}
      />
      {help !== undefined && (
        <p className="dl-help" id={helpId}>
          {help}
        </p>
      )}
    </div>
  );
}

/** The same three questions on every card, so the models can be compared across. */
interface Terms {
  agrees: string;
  pays: string;
  unused: string;
}

interface CardShellProps {
  index: number;
  title: string;
  tagline: string;
  terms: Terms;
  scheme: PayphoneScheme;
  schemeNote: string;
  steps: Step[];
  soFar: string | null;
  children: ReactNode;
}

function CardShell({ index, title, tagline, terms, scheme, schemeNote, steps, soFar, children }: CardShellProps) {
  const headingId = `pp-scenario-${index}`;
  return (
    <article className="dl-panel pp-scenario" aria-labelledby={headingId}>
      <header className="pp-scenario-head">
        <span className="pp-scenario-index" aria-hidden="true">
          {index}
        </span>
        <div>
          <h3 id={headingId} className="pp-scenario-title">
            {title}
          </h3>
          <p className="pp-scenario-tagline">{tagline}</p>
        </div>
      </header>
      <dl className="pp-terms">
        <div>
          <dt>The agent agrees to</dt>
          <dd>{terms.agrees}</dd>
        </div>
        <div className="pp-terms-key">
          <dt>Money moves</dt>
          <dd>{terms.pays}</dd>
        </div>
        <div>
          <dt>Money not used</dt>
          <dd>{terms.unused}</dd>
        </div>
      </dl>
      <Disclosure variant="bare" headingLevel={4} title="Step by step, and the protocol behind it">
        <MoneySteps steps={steps} />
        <p className="pp-protocol">
          Payment scheme <code className="pp-code">{scheme}</code>. {schemeNote}
        </p>
      </Disclosure>
      {children}
      {soFar !== null && <p className="pp-so-far">{soFar}</p>}
    </article>
  );
}

function soFarLine(total: SchemeTotal | null | undefined, one: string, many: string, verb: string): string | null {
  if (total === null || total === undefined) return null;
  return `So far: ${plural(total.count, one, many)}, ${usd(total.amountUsd)} ${verb}.`;
}

interface CardProps {
  info: PayphoneInfo | null;
  summary: PayphoneSummary | null;
  simulated: boolean;
  canRun: boolean;
  control: AgentRunControl;
}

function TopUpCard({ info, summary, canRun, control, account }: CardProps & { account: Loaded<PrepaidAccount> }) {
  const amounts = info?.topupAmountsUsd ?? [];
  const [chosen, setChosen] = useState('');
  const amount = chosen !== '' ? chosen : (amounts[0] ?? '5');
  const lastEntry = account.data?.entries.at(-1) ?? null;

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    control.start({ scenario: 'topup', params: { amount_usd: amount } });
  };

  return (
    <CardShell
      index={1}
      title="Top up"
      tagline="A fixed price, paid in full straight away"
      terms={{
        agrees: 'A fixed price for prepaid balance.',
        pays: 'At once, all of it.',
        unused: 'Stays as prepaid balance.',
      }}
      scheme="exact"
      schemeNote="The service answers the request with the price (HTTP 402); the agent signs a payment for exactly that amount and sends the request again."
      steps={[
        { movement: 'none', text: 'The agent asks to top up and is told the price.' },
        { movement: 'chain', text: 'It pays the full price at once.' },
        { movement: 'none', text: 'Its prepaid balance goes up by the same amount.' },
      ]}
      soFar={soFarLine(summary?.schemes.exact, 'top-up', 'top-ups', 'paid')}
    >
      <form className="pp-form" onSubmit={submit}>
        <div className="pp-fields">
          <div className="pp-field pp-field--wide">
            <label className="dl-flabel" htmlFor="pp-topup-amount">
              Amount (test dollars)
            </label>
            {amounts.length > 0 ? (
              <Select
                id="pp-topup-amount"
                value={amount}
                options={amounts.map((option) => ({ value: option, label: usd(option) }))}
                onChange={setChosen}
                style={{ width: '100%' }}
              />
            ) : (
              <input
                id="pp-topup-amount"
                className="dl-input pp-input"
                inputMode="decimal"
                required
                pattern={USD_PATTERN}
                title="An amount in dollars, for example 5"
                value={amount}
                onChange={(event) => setChosen(event.target.value.trim())}
              />
            )}
          </div>
        </div>
        <p className="pp-meta">
          Prepaid balance now:{' '}
          <strong>{account.data ? usd(account.data.balance_usd) : account.error !== null ? 'not available' : '—'}</strong>
          {lastEntry !== null && (
            <>
              {' · last top-up '}
              <TxLink hash={lastEntry.transaction} />
            </>
          )}
        </p>
        <div className="pp-actions">
          <Button type="submit" disabled={!canRun}>
            Run top-up
          </Button>
        </div>
      </form>
      <RunStatus scenario="topup" control={control} />
    </CardShell>
  );
}

function CappedCard({ info, summary, simulated, canRun, control }: CardProps) {
  const [to, setTo] = useState(DEFAULT_NUMBER);
  const [maxSeconds, setMaxSeconds] = useState('60');
  const [talkSeconds, setTalkSeconds] = useState('20');
  const [sim, setSim] = useState<SimForm>(SIM_DEFAULTS);

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    control.start({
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
      tagline="A signed ceiling; only the real cost is paid"
      terms={{
        agrees: 'A ceiling: the most this one call may cost.',
        pays: 'Once, after hang-up, and only what the call really cost.',
        unused: 'Never leaves the agent’s wallet.',
      }}
      scheme="upto"
      schemeNote="The agent signs an authorization for up to the ceiling. After hang-up the service rates the call record and settles only the rated amount; a call nobody answers releases the authorization."
      steps={[
        { movement: 'signed', text: 'The agent signs a ceiling: the most this call may cost.' },
        { movement: 'none', text: 'The call takes place, up to the seconds it asked for.' },
        { movement: 'chain', text: 'After hang-up the call is rated and only the real cost is settled.' },
        { movement: 'none', text: 'A call nobody answers costs nothing.' },
      ]}
      soFar={soFarLine(summary?.schemes.upto, 'capped call settled', 'capped calls settled', 'paid')}
    >
      <form className="pp-form" onSubmit={submit}>
        <div className="pp-fields">
          <NumberField id="pp-capped-to" value={to} onChange={setTo} />
          <WholeNumberField
            id="pp-capped-max"
            label="Pay for up to (seconds)"
            value={maxSeconds}
            min={6}
            max={info?.maxCallSeconds ?? undefined}
            onChange={setMaxSeconds}
          />
          <WholeNumberField id="pp-capped-talk" label="Talk for (seconds)" value={talkSeconds} min={1} onChange={setTalkSeconds} />
        </div>
        {simulated && <SimFields idPrefix="pp-capped-sim" form={sim} onChange={setSim} />}
        <div className="pp-actions">
          <Button type="submit" disabled={!canRun}>
            Run capped call
          </Button>
        </div>
      </form>
      <RunStatus scenario="capped_call" control={control} />
    </CardShell>
  );
}

function OpenCard({ info, summary, simulated, canRun, control }: CardProps) {
  const [to, setTo] = useState(DEFAULT_NUMBER);
  const [talkSeconds, setTalkSeconds] = useState('75');
  const [stopPaying, setStopPaying] = useState(false);
  const [extraBlocks, setExtraBlocks] = useState('0');
  const [sim, setSim] = useState<SimForm>(SIM_DEFAULTS);
  const block = info?.openExtendSeconds ?? info?.openInitialSeconds ?? null;

  const submit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    control.start({
      scenario: 'open_call',
      params: {
        to,
        talk_seconds: Number(talkSeconds),
        ...(simulated ? { sim: toSim(sim) } : {}),
        ...(stopPaying ? { stop_paying_after: Number(extraBlocks) } : {}),
      },
    });
  };

  return (
    <CardShell
      index={3}
      title="Open-ended call"
      tagline="Pay as you talk; billed later in one batch"
      terms={{
        agrees: 'A deposit, then a signed voucher for each block of talk time.',
        pays: 'Later: one billing run claims every finished call in a single payment.',
        unused: 'Credited back before anything is claimed.',
      }}
      scheme="batch-settlement"
      schemeNote="The deposit opens a payment channel. Each voucher is a signed promise against it; the rated call record is the bill, and a billing run claims the bills of many calls in one transaction."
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
      soFar={soFarLine(summary?.schemes['batch-settlement'], 'open-ended call', 'open-ended calls', 'in bills')}
    >
      <form className="pp-form" onSubmit={submit}>
        <div className="pp-fields">
          <NumberField id="pp-open-to" value={to} onChange={setTo} />
          <WholeNumberField
            id="pp-open-talk"
            label="Talk for (seconds)"
            value={talkSeconds}
            min={1}
            wide={!stopPaying}
            onChange={setTalkSeconds}
          />
          {stopPaying && (
            <WholeNumberField
              id="pp-open-stop"
              label="Extra blocks to buy"
              value={extraBlocks}
              min={0}
              help={
                block === null
                  ? 'A number of blocks, not seconds. 0 = only the first block.'
                  : `A number of ${block}-second blocks, not seconds. 0 = only the first block.`
              }
              onChange={setExtraBlocks}
            />
          )}
        </div>
        <label className="pp-check" htmlFor="pp-open-stop-paying">
          <input
            id="pp-open-stop-paying"
            type="checkbox"
            checked={stopPaying}
            onChange={(event) => setStopPaying(event.target.checked)}
          />
          <span>
            <strong>Stop paying</strong> part-way, to show the service ending a call that is no longer paid for
          </span>
        </label>
        {simulated && <SimFields idPrefix="pp-open-sim" form={sim} onChange={setSim} />}
        <div className="pp-actions">
          <Button type="submit" disabled={!canRun}>
            Run open-ended call
          </Button>
          <Button
            variant="ghost"
            disabled={!canRun}
            title="The agent closes its channel and gets the unspent deposit back"
            onClick={() => control.start({ scenario: 'close_channel', params: {} })}
          >
            Close channel
          </Button>
        </div>
      </form>
      <RunStatus scenario="open_call" control={control} />
      <RunStatus scenario="close_channel" control={control} />
    </CardShell>
  );
}

interface ScenariosProps {
  info: PayphoneInfo | null;
  summary: PayphoneSummary | null;
  simulated: boolean;
  /** False for a read-only sign-in: it may look, not run. */
  mayRun: boolean;
  /** False while the service is not answering. */
  live: boolean;
  control: AgentRunControl;
  account: Loaded<PrepaidAccount>;
  agentError: string | null;
}

export function Scenarios({ info, summary, simulated, mayRun, live, control, account, agentError }: ScenariosProps) {
  const canRun = mayRun && live && !control.busy;
  const card = { info, summary, simulated, canRun, control };
  return (
    <section className="pp-section" aria-labelledby="pp-scenarios-title">
      <div className="pp-section-head">
        <h2 id="pp-scenarios-title" className="pp-section-title">
          Three ways a machine can pay
        </h2>
        <p className="pp-section-lede">
          Press Run and the agent does the rest: it asks, is told the price, pays, and the call happens.
        </p>
      </div>
      {!mayRun && (
        <Notice>Your sign-in is read-only: you can watch everything here, but only an administrator with edit rights can press Run.</Notice>
      )}
      {agentError !== null && <Notice tone="danger">{agentError} The Run buttons need the agent.</Notice>}
      {control.busyElsewhere && (
        <Notice live>The agent is busy with another run. The Run buttons come back when it finishes.</Notice>
      )}
      <div className="pp-scenario-grid">
        <TopUpCard {...card} account={account} />
        <CappedCard {...card} />
        <OpenCard {...card} />
      </div>
    </section>
  );
}
