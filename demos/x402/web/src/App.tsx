import { useCallback, useMemo, useState } from 'react';
import { describeError } from './api/client';
import type { Api, Backend, CallRecord } from './api/types';
import { Billing } from './components/Billing';
import { CallDrawer } from './components/CallDrawer';
import { CallsTable } from './components/CallsTable';
import { Scenarios } from './components/Scenarios';
import { SignIn } from './components/SignIn';
import { Timeline } from './components/Timeline';
import { StatusStrip, TopBar } from './components/TopBar';
import { Notice } from './components/ui';
import { useAgentRun } from './hooks/useAgentRun';
import { useEvents } from './hooks/useEvents';
import { useResource } from './hooks/usePolling';
import { useTheme } from './hooks/useTheme';
import type { Theme } from './hooks/useTheme';

const TOKEN_KEY = 'x402_admin_token';
const CALLS_SHOWN = 50;

function storedToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

function storeToken(token: string | null): void {
  try {
    if (token === null) window.sessionStorage.removeItem(TOKEN_KEY);
    else window.sessionStorage.setItem(TOKEN_KEY, token);
  } catch {
    // Storage is blocked: the token still lives in memory until the tab reloads.
  }
}

interface DashboardProps {
  api: Api;
  theme: Theme;
  onToggleTheme: () => void;
  onSignOut: () => void;
}

function Dashboard({ api, theme, onToggleTheme, onSignOut }: DashboardProps) {
  const info = useResource(api.info, 60_000);
  const health = useResource(api.health, 10_000);
  const agent = useResource(api.agentStatus, 4_000);
  const calls = useResource(
    useCallback(() => api.calls(CALLS_SHOWN, 0), [api]),
    3_000,
  );
  const channels = useResource(api.channels, 5_000);
  const runs = useResource(api.billingRuns, 5_000);
  const feed = useEvents(api);

  const agentAddress = agent.data?.address ?? null;
  const account = useResource(
    useCallback(() => api.account(agentAddress ?? ''), [api, agentAddress]),
    6_000,
    agentAddress !== null,
  );

  const refreshAgent = agent.refresh;
  const refreshAccount = account.refresh;
  const refreshCalls = calls.refresh;
  const refreshChannels = channels.refresh;
  const refreshRuns = runs.refresh;

  const refreshMoney = useCallback((): void => {
    void refreshCalls();
    void refreshChannels();
    void refreshRuns();
  }, [refreshCalls, refreshChannels, refreshRuns]);

  const refreshAfterRun = useCallback((): void => {
    void refreshAgent();
    if (agentAddress !== null) void refreshAccount();
    refreshMoney();
  }, [refreshAgent, refreshAccount, refreshMoney, agentAddress]);
  const control = useAgentRun(api, agent.data, refreshAfterRun);

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [fetchedCall, setFetchedCall] = useState<CallRecord | null>(null);
  const [openError, setOpenError] = useState<string | null>(null);

  const callsById = useMemo(() => new Map((calls.data ?? []).map((call) => [call.id, call])), [calls.data]);

  // A call linked from an old billing run may be past the newest calls on screen.
  const openCall = useCallback(
    (callId: string): void => {
      setOpenError(null);
      setSelectedId(callId);
      if (callsById.has(callId)) return;
      api.call(callId).then(setFetchedCall, (failure: unknown) => {
        setSelectedId(null);
        setOpenError(describeError(failure));
      });
    },
    [api, callsById],
  );

  const selectedCall =
    selectedId === null ? null : (callsById.get(selectedId) ?? (fetchedCall?.id === selectedId ? fetchedCall : null));
  const driver = info.data?.driver ?? health.data?.driver.driver ?? null;

  return (
    <>
      <TopBar theme={theme} onToggleTheme={onToggleTheme} onSignOut={onSignOut} />
      <main className="page">
        <StatusStrip info={info} health={health} agent={agent} />
        <Scenarios
          info={info.data}
          simulated={driver === 'simulated'}
          control={control}
          account={account}
          agentError={agent.data === null ? agent.error : null}
        />
        {openError !== null && <Notice tone="danger">{openError}</Notice>}
        <div className="columns">
          <Timeline feed={feed} calls={callsById} onOpenCall={openCall} />
          <div className="stack">
            <CallsTable calls={calls} onOpenCall={openCall} />
            <Billing api={api} channels={channels} runs={runs} onOpenCall={openCall} onRan={refreshMoney} />
          </div>
        </div>
      </main>
      {selectedCall !== null && <CallDrawer call={selectedCall} onClose={() => setSelectedId(null)} />}
    </>
  );
}

export function App({ backend }: { backend: Backend }) {
  const { theme, toggle } = useTheme();
  const [token, setToken] = useState<string | null>(storedToken);
  const [notice, setNotice] = useState<string | null>(null);

  const signIn = useCallback((accepted: string): void => {
    storeToken(accepted);
    setNotice(null);
    setToken(accepted);
  }, []);

  const signOut = useCallback((reason: string | null): void => {
    storeToken(null);
    setNotice(reason);
    setToken(null);
  }, []);

  const api = useMemo(
    () =>
      token === null
        ? null
        : backend.connect(token, () => signOut('The admin token is no longer accepted. Sign in again.')),
    [backend, token, signOut],
  );

  if (api === null) return <SignIn backend={backend} notice={notice} onSignedIn={signIn} />;
  return <Dashboard api={api} theme={theme} onToggleTheme={toggle} onSignOut={() => signOut(null)} />;
}
