import type { ReactNode } from 'react';
import type { AgentStatus, Health, ServiceInfo } from '../api/types';
import type { Resource } from '../hooks/usePolling';
import type { Theme } from '../hooks/useTheme';
import { networkName, usd } from '../lib/format';
import { Hex } from './ui';

interface TopBarProps {
  theme: Theme;
  onToggleTheme: () => void;
  onSignOut: () => void;
}

/** The band that stays on screen: what this is, and that it is a test network. */
export function TopBar({ theme, onToggleTheme, onSignOut }: TopBarProps) {
  return (
    <header className="band">
      <div className="band-inner">
        <div className="band-brand">
          <span className="band-mark" aria-hidden="true" />
          <div>
            <p className="band-wordmark">Granite CRAG</p>
            <p className="band-sub">Machine payments for phone calls</p>
          </div>
        </div>
        <p className="band-testnet">
          <span className="testnet-dot" aria-hidden="true" />
          <strong>Base Sepolia test network</strong>
          <span>No real money moves</span>
        </p>
        <div className="band-actions">
          <button
            type="button"
            className="btn btn-band"
            onClick={onToggleTheme}
            aria-label={`Switch to the ${theme === 'dark' ? 'light' : 'dark'} theme`}
          >
            {theme === 'dark' ? 'Light theme' : 'Dark theme'}
          </button>
          <button type="button" className="btn btn-band" onClick={onSignOut}>
            Sign out
          </button>
        </div>
      </div>
    </header>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function HealthDot({ ok, label, detail }: { ok: boolean | null; label: string; detail?: string }) {
  const state = ok === null ? 'unknown' : ok ? 'ok' : 'down';
  const words = ok === null ? 'not known' : ok ? 'working' : 'not working';
  return (
    <span className="health-item" title={detail}>
      <span className={`health-dot health-${state}`} aria-hidden="true" />
      {label}
      <span className="sr-only">: {words}</span>
    </span>
  );
}

const DRIVER_LABEL: Record<string, string> = {
  simulated: 'Simulated calls',
  esl: 'Real calls through the sandbox switch',
};

interface StatusStripProps {
  info: Resource<ServiceInfo>;
  health: Resource<Health>;
  agent: Resource<AgentStatus>;
}

export function StatusStrip({ info, health, agent }: StatusStripProps) {
  const driver = info.data?.driver ?? health.data?.driver.driver ?? null;
  const network = info.data?.network ?? agent.data?.network ?? null;
  const serviceDown = health.data === null && health.error !== null;

  return (
    <section className="strip" aria-label="Where this demo is running">
      <dl className="strip-facts">
        <Fact label="Network">{info.loading && network === null ? 'Loading…' : networkName(network)}</Fact>
        <Fact label="Calls">
          {driver === null ? (info.loading ? 'Loading…' : 'Not reported') : (DRIVER_LABEL[driver] ?? driver)}
        </Fact>
        <Fact label="Seller (the service)">
          {info.data?.payTo ? <Hex value={info.data.payTo} /> : info.loading ? 'Loading…' : 'Not reported'}
        </Fact>
        <Fact label="Buyer (the agent)">
          {agent.data ? (
            <>
              <Hex value={agent.data.address} />
              <span className="fact-extra">
                {agent.data.usdc_balance_usd === null
                  ? 'balance not available'
                  : `${usd(agent.data.usdc_balance_usd)} test USDC`}
              </span>
            </>
          ) : agent.loading ? (
            'Loading…'
          ) : (
            <span className="text-danger">Not reachable</span>
          )}
        </Fact>
        <Fact label="Health">
          {serviceDown ? (
            <span className="text-danger">Service not reachable</span>
          ) : (
            <span className="health">
              <HealthDot ok={health.data?.ok ?? null} label="Service" />
              <HealthDot ok={health.data?.gate.ok ?? null} label="Payments" detail={health.data?.gate.detail} />
              <HealthDot ok={health.data?.driver.ok ?? null} label="Calls" detail={health.data?.driver.detail} />
              <HealthDot ok={agent.data ? true : agent.loading ? null : false} label="Agent" />
            </span>
          )}
        </Fact>
      </dl>
    </section>
  );
}
