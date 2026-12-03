/**
 * Payphone (`/payphone`, platform administrators) — the x402 payments demo
 * inside the portal: a software agent pays for phone calls three ways on the
 * Base Sepolia test network. Contract: docs/PAYPHONE_TAB_CONTRACT.md.
 *
 * The page talks only to the platform API's `/payphone` routes with the
 * normal session. It reads `GET /payphone/status` first: not set up → an
 * explanation; set up but not answering → a quiet notice that keeps trying;
 * otherwise the dashboard.
 */
import { useCallback, useMemo, useState } from 'react';
import { PhoneOff, Settings2 } from 'lucide-react';
import { useAuth } from '../../contexts/useAuth';
import { canWrite } from '../../components/auth/entitlements';
import { CenteredSpinner } from '../../components/ui/Spinner';
import type { CallRecord } from '../../types/payphone';
import { Billing } from './components/Billing';
import { CallDrawer } from './components/CallDrawer';
import { CallsTable } from './components/CallsTable';
import { PayphoneFrame } from './components/PayphoneFrame';
import { Scenarios } from './components/Scenarios';
import { StatusStrip } from './components/StatusStrip';
import { Timeline } from './components/Timeline';
import { Notice, Working } from './components/bits';
import { describeError } from './errors';
import { useAgentRun, usePayphoneCall, usePayphoneData, usePayphoneStatus } from './hooks';

function NotConfigured() {
  return (
    <div className="pp-state">
      <div className="pp-state-icon" aria-hidden="true">
        <Settings2 size={22} />
      </div>
      <h2 className="pp-state-title">Payphone isn&apos;t set up on this platform yet</h2>
      <div className="pp-state-body">
        <p>
          Payphone shows a software agent paying for phone calls by itself, three different ways. It runs on a test
          network with simulated calls, so no real money moves and no real phone rings.
        </p>
        <p>
          It needs a small companion service that is not connected here yet. A platform administrator sets that up
          once on the server; the steps are in <code className="pp-code">demos/x402/DEPLOY.md</code> in the platform
          repository. This page opens by itself once that is done.
        </p>
      </div>
    </div>
  );
}

function Waiting({ detail }: { detail: string }) {
  return (
    <div className="pp-state" role="status">
      <div className="pp-state-icon" aria-hidden="true">
        <PhoneOff size={22} />
      </div>
      <h2 className="pp-state-title">Waiting for the Payphone service</h2>
      <div className="pp-state-body">
        <p>{detail !== '' ? detail : 'Payphone is set up, but its service is not answering right now.'}</p>
      </div>
      <Working label="Trying again every few seconds…" />
    </div>
  );
}

interface DashboardProps {
  /** False while the service is not answering: polling pauses, what is on screen stays. */
  live: boolean;
  mayRun: boolean;
}

function Dashboard({ live, mayRun }: DashboardProps) {
  const { info, health, agent, calls, channels, billingRuns, summary, events, account } = usePayphoneData(live);
  const control = useAgentRun(agent.data, live);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const callsById = useMemo(() => new Map((calls.data ?? []).map((call) => [call.id, call])), [calls.data]);
  const listed = selectedId === null ? null : (callsById.get(selectedId) ?? null);
  // A call linked from an old billing run may be past the newest calls on screen.
  const fetched = usePayphoneCall(selectedId !== null && listed === null ? selectedId : null);
  const selectedCall: CallRecord | null = selectedId === null ? null : (listed ?? fetched.data ?? null);
  const openError = selectedId !== null && listed === null && fetched.error !== null ? describeError(fetched.error) : null;

  const closeDrawer = useCallback(() => setSelectedId(null), []);
  const driver = info.data?.driver ?? health.data?.driver.driver ?? null;

  return (
    <>
      {!live && (
        <Notice tone="warn" live>
          The Payphone service is not answering right now. What you see may be out of date; this page keeps trying.
        </Notice>
      )}
      <StatusStrip info={info} health={health} agent={agent} />
      <Scenarios
        info={info.data}
        summary={summary.data}
        simulated={driver === 'simulated'}
        mayRun={mayRun}
        live={live}
        control={control}
        account={account}
        agentError={agent.data === null ? agent.error : null}
      />
      {openError !== null && (
        <Notice tone="danger" live>
          That call could not be opened. {openError}
        </Notice>
      )}
      <div className="pp-columns">
        <Timeline feed={events} calls={callsById} onOpenCall={setSelectedId} />
        <div className="dl-stack">
          <CallsTable calls={calls} onOpenCall={setSelectedId} />
          <Billing
            channels={channels}
            runs={billingRuns}
            unclaimedUsd={summary.data?.unclaimedUsd ?? null}
            canRun={mayRun && live}
            onOpenCall={setSelectedId}
          />
        </div>
      </div>
      {selectedCall !== null && <CallDrawer key={selectedCall.id} call={selectedCall} onClose={closeDrawer} />}
    </>
  );
}

export function PayphonePage() {
  // ALL hooks unconditionally at the top (React #310).
  const { effectiveUser } = useAuth();
  const status = usePayphoneStatus();
  const [openedOnce, setOpenedOnce] = useState(false);

  const current = status.data ?? null;
  const live = current !== null && current.configured && current.reachable;
  // Once the dashboard has opened it stays through a short outage (state adjusted during render, not in an effect).
  if (live && !openedOnce) setOpenedOnce(true);

  let body;
  if (current === null) {
    body =
      status.error === null ? (
        <CenteredSpinner label="Opening Payphone…" />
      ) : (
        <div className="pp-state" role="status">
          <Notice tone="warn">{describeError(status.error)}</Notice>
          <Working label="Trying again every few seconds…" />
        </div>
      );
  } else if (!current.configured) {
    body = <NotConfigured />;
  } else if (!live && !openedOnce) {
    body = <Waiting detail={current.detail} />;
  } else {
    body = <Dashboard live={live} mayRun={canWrite(effectiveUser)} />;
  }

  return <PayphoneFrame>{body}</PayphoneFrame>;
}
