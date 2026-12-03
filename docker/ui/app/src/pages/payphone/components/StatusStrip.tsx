/** The strip under the header: where this runs, who sells, who buys, and whether each part is working. */
import type { ReactNode } from 'react';
import type { AgentStatus, PayphoneHealth, PayphoneInfo } from '../../../types/payphone';
import { networkName, usd } from '../format';
import type { Loaded } from '../hooks';
import { DRIVER_LABEL } from '../labels';
import { Hex } from './bits';

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="pp-fact">
      <dt className="dl-fact-label">{label}</dt>
      <dd className="dl-fact-value">{children}</dd>
    </div>
  );
}

function HealthItem({ ok, label, detail }: { ok: boolean | null; label: string; detail?: string }) {
  const state = ok === null ? 'unknown' : ok ? 'ok' : 'down';
  const words = ok === null ? 'not known' : ok ? 'working' : 'not working';
  return (
    <span className="pp-health-item" title={detail ?? `${label}: ${words}`}>
      <span className={`pp-health-dot pp-health-dot--${state}`} aria-hidden="true" />
      {label}
      <span className="pp-sr">: {words}</span>
    </span>
  );
}

interface StatusStripProps {
  info: Loaded<PayphoneInfo>;
  health: Loaded<PayphoneHealth>;
  agent: Loaded<AgentStatus>;
}

export function StatusStrip({ info, health, agent }: StatusStripProps) {
  const driver = info.data?.driver ?? health.data?.driver.driver ?? null;
  const network = info.data?.network ?? agent.data?.network ?? null;
  const serviceDown = health.data === null && health.error !== null;

  return (
    <section className="dl-panel pp-strip" aria-label="Where this is running">
      <dl className="pp-strip-facts">
        <Fact label="Network">{info.loading && network === null ? 'Loading…' : networkName(network)}</Fact>
        <Fact label="Calls">
          {driver === null ? (info.loading ? 'Loading…' : 'Not reported') : (DRIVER_LABEL[driver] ?? driver)}
        </Fact>
        <Fact label="Seller (the phone service)">
          {info.data?.payTo ? <Hex value={info.data.payTo} /> : info.loading ? 'Loading…' : 'Not reported'}
        </Fact>
        <Fact label="Buyer (the agent)">
          {agent.data ? (
            <>
              <Hex value={agent.data.address} />
              <span className="pp-fact-extra">
                {agent.data.usdc_balance_usd === null
                  ? 'balance not available'
                  : `${usd(agent.data.usdc_balance_usd)} test USDC`}
              </span>
            </>
          ) : agent.loading ? (
            'Loading…'
          ) : (
            <span className="pp-danger-text">Not reachable</span>
          )}
        </Fact>
        <Fact label="Health">
          {serviceDown ? (
            <span className="pp-danger-text">Service not reachable</span>
          ) : (
            <span className="pp-health">
              <HealthItem ok={health.data?.ok ?? null} label="Service" />
              <HealthItem ok={health.data?.gate.ok ?? null} label="Payments" detail={health.data?.gate.detail} />
              <HealthItem ok={health.data?.driver.ok ?? null} label="Calls" detail={health.data?.driver.detail} />
              <HealthItem ok={agent.data ? true : agent.loading ? null : false} label="Agent" />
            </span>
          )}
        </Fact>
      </dl>
    </section>
  );
}
