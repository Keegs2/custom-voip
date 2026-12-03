import { useCallback, useEffect, useRef, useState } from 'react';
import { describeError } from '../api/client';

/**
 * Runs `task` now and then again `intervalMs` after each run finishes, so
 * two runs never overlap. Stops while the tab is hidden and runs at once
 * when it becomes visible again. `task` must not reject.
 */
export function usePolling(task: () => Promise<void>, intervalMs: number, enabled = true): void {
  const taskRef = useRef(task);
  useEffect(() => {
    taskRef.current = task;
  });

  useEffect(() => {
    if (!enabled) return;
    let stopped = false;
    let running = false;
    let timer: number | undefined;

    const tick = async (): Promise<void> => {
      if (stopped || running || document.hidden) return;
      running = true;
      try {
        await taskRef.current();
      } finally {
        running = false;
        if (!stopped && !document.hidden) timer = window.setTimeout(tick, intervalMs);
      }
    };

    const onVisibility = (): void => {
      window.clearTimeout(timer);
      if (!document.hidden) void tick();
    };

    document.addEventListener('visibilitychange', onVisibility);
    void tick();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [intervalMs, enabled]);
}

export interface Resource<T> {
  data: T | null;
  /** A plain sentence when the last load failed; the previous data is kept. */
  error: string | null;
  loading: boolean;
  refresh: () => Promise<void>;
}

/** A polled read. A manual `refresh` joins a load already in flight. */
export function useResource<T>(load: () => Promise<T>, intervalMs: number, enabled = true): Resource<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const loadRef = useRef(load);
  const inFlight = useRef<Promise<void> | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    loadRef.current = load;
  });
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const refresh = useCallback((): Promise<void> => {
    inFlight.current ??= loadRef
      .current()
      .then(
        (value) => {
          if (!mounted.current) return;
          setData(value);
          setError(null);
        },
        (failure: unknown) => {
          if (mounted.current) setError(describeError(failure));
        },
      )
      .finally(() => {
        inFlight.current = null;
        if (mounted.current) setLoading(false);
      });
    return inFlight.current;
  }, []);

  usePolling(refresh, intervalMs, enabled);
  return { data, error, loading: enabled && loading, refresh };
}
