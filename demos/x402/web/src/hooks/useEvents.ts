import { useCallback, useRef, useState } from 'react';
import { describeError } from '../api/client';
import type { Api, DemoEvent } from '../api/types';
import { usePolling } from './usePolling';

const PAGE_SIZE = 500;
const KEEP_IN_MEMORY = 3000;
const INTERVAL_MS = 1500;

export interface EventFeed {
  events: DemoEvent[];
  error: string | null;
  loading: boolean;
}

/** The live timeline: asks only for events after the last one it has seen. */
export function useEvents(api: Api): EventFeed {
  const [events, setEvents] = useState<DemoEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const lastId = useRef(0);

  const poll = useCallback(async (): Promise<void> => {
    try {
      // A full page means more are waiting, so keep reading until one is short.
      for (;;) {
        const page = await api.events(lastId.current, PAGE_SIZE);
        const newest = page.events.at(-1);
        if (newest !== undefined) {
          lastId.current = Math.max(lastId.current, newest.id);
          setEvents((previous) => {
            const seen = previous.at(-1)?.id ?? 0;
            return [...previous, ...page.events.filter((event) => event.id > seen)].slice(-KEEP_IN_MEMORY);
          });
        }
        if (page.events.length < PAGE_SIZE) break;
      }
      setError(null);
    } catch (failure) {
      setError(describeError(failure));
    } finally {
      setLoading(false);
    }
  }, [api]);

  usePolling(poll, INTERVAL_MS);
  return { events, error, loading };
}
