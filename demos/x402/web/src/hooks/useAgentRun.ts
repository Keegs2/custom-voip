import { useCallback, useState } from 'react';
import { describeError } from '../api/client';
import type { AgentRun, AgentStatus, Api, RunRequest, Scenario } from '../api/types';
import { usePolling } from './usePolling';

const FOLLOW_INTERVAL_MS = 1000;

export interface RunProblem {
  scenario: Scenario;
  message: string;
}

export interface AgentRunControl {
  /** The run being followed, or the agent's last one when the page has started none. */
  run: AgentRun | null;
  /** True while the agent cannot take another run. */
  busy: boolean;
  /** True when the agent is busy with a run this page is not following. */
  busyElsewhere: boolean;
  /** Why the last attempt to start or follow a run failed. */
  problem: RunProblem | null;
  start: (request: RunRequest) => Promise<void>;
}

/** The same run: the copy that has finished wins. Different runs: the later one wins. */
function latest(followed: AgentRun | null, reported: AgentRun | null): AgentRun | null {
  if (followed === null || reported === null) return followed ?? reported;
  if (followed.id === reported.id) return followed.state === 'running' ? reported : followed;
  return reported.started_at > followed.started_at ? reported : followed;
}

/**
 * Starts an agent scenario and follows it until it is done or has failed.
 * `onFinished` runs once the followed run ends, so the page can reload what
 * the run changed without waiting for the next poll.
 */
export function useAgentRun(api: Api, status: AgentStatus | null, onFinished: () => void): AgentRunControl {
  const [started, setStarted] = useState<AgentRun | null>(null);
  const [starting, setStarting] = useState(false);
  const [problem, setProblem] = useState<RunProblem | null>(null);

  const run = latest(started, status?.last_run ?? null);
  const following = run !== null && run.state === 'running';

  const follow = useCallback(async (): Promise<void> => {
    if (run === null) return;
    try {
      const current = await api.agentRunState(run.id);
      setStarted(current);
      setProblem(null);
      if (current.state !== 'running') onFinished();
    } catch (failure) {
      setProblem({ scenario: run.scenario, message: describeError(failure) });
    }
  }, [api, run, onFinished]);
  usePolling(follow, FOLLOW_INTERVAL_MS, following);

  const start = useCallback(
    async (request: RunRequest): Promise<void> => {
      setStarting(true);
      setProblem(null);
      try {
        const accepted = await api.agentRun(request);
        setStarted({
          id: accepted.run_id,
          scenario: request.scenario,
          state: 'running',
          started_at: new Date().toISOString(),
          finished_at: null,
          result: null,
          error: null,
        });
      } catch (failure) {
        setProblem({ scenario: request.scenario, message: describeError(failure) });
      } finally {
        setStarting(false);
      }
    },
    [api],
  );

  const reportedBusy = status?.busy === true;
  return {
    run,
    busy: starting || following || reportedBusy,
    busyElsewhere: reportedBusy && !starting && !following,
    problem,
    start,
  };
}
