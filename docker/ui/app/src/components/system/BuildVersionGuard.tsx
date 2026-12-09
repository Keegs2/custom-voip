/**
 * Keeps an open tab on the build the server is serving.
 *
 * A single-page app keeps running the JavaScript it loaded until the tab is
 * reloaded. After a deploy, a tab that was already open is an OLD client
 * talking to a NEW server, and that is not always compatible (the meeting room
 * is: the old page drew the server's one composited picture into every tile).
 *
 * Every build stamps `__BUILD_ID__` into the bundle and writes the same id to
 * `/version.json` (vite.config.ts); nginx never caches that file or
 * index.html. This component compares the two every minute, when the tab is
 * shown again, and on every navigation:
 *
 *   - newer build, user idle (no call, not in a meeting) and navigating:
 *     the navigation is done as a full page load, so they land on the new build
 *     without noticing;
 *   - newer build otherwise: a small bar offers "Reload". It never reloads by
 *     itself in the middle of a call or of something the user is typing.
 *
 * Renders nothing when the build is current, in development, or when
 * `/version.json` cannot be read.
 */
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { useLocation } from 'react-router-dom';
import { useSoftphone } from '../../contexts/useSoftphone';

declare const __BUILD_ID__: string;

const CHECK_EVERY_MS = 60_000;
const OWN_BUILD: string = typeof __BUILD_ID__ === 'string' ? __BUILD_ID__ : 'dev';

async function fetchServedBuild(): Promise<string | null> {
  try {
    const response = await fetch(`/version.json?t=${Date.now()}`, { cache: 'no-store' });
    if (!response.ok) return null;
    const body: unknown = await response.json();
    if (body && typeof body === 'object' && 'build' in body) {
      const build = (body as { build: unknown }).build;
      return typeof build === 'string' && build ? build : null;
    }
    return null;
  } catch {
    // Offline, mid-deploy, or the dev server (which answers with index.html).
    return null;
  }
}

// "A newer build is being served" is a fact about the page, not about one
// component instance, so it lives in a tiny module-level store.
let staleBuild = false;
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function isStale(): boolean {
  return staleBuild;
}

/** Ask the server which build it serves. Resolves true once it is not ours. */
async function check(): Promise<boolean> {
  if (OWN_BUILD === 'dev') return false;
  if (staleBuild) return true;
  const served = await fetchServedBuild();
  if (served !== null && served !== OWN_BUILD) {
    staleBuild = true;
    listeners.forEach((listener) => listener());
  }
  return staleBuild;
}

export function BuildVersionGuard() {
  const location = useLocation();
  const { activeCall, incomingCall } = useSoftphone();
  const stale = useSyncExternalStore(subscribe, isStale);
  const [dismissed, setDismissed] = useState(false);

  const busy = activeCall !== null || incomingCall !== null;
  const busyRef = useRef(busy);
  const firstPath = useRef(true);

  useEffect(() => {
    busyRef.current = busy;
  }, [busy]);

  // Periodic check, and whenever the tab becomes visible again.
  useEffect(() => {
    if (OWN_BUILD === 'dev') return;
    void check();
    const timer = window.setInterval(() => void check(), CHECK_EVERY_MS);
    const onVisible = () => {
      if (document.visibilityState === 'visible') void check();
    };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onVisible);
    };
  }, []);

  // On navigation: when a newer build is being served and the user is not on a
  // call, load the page they navigated to from the server.
  useEffect(() => {
    if (firstPath.current) {
      firstPath.current = false;
      return;
    }
    let cancelled = false;
    void check().then((behind) => {
      if (cancelled || !behind || busyRef.current) return;
      window.location.reload();
    });
    return () => {
      cancelled = true;
    };
  }, [location.pathname]);

  if (!stale || dismissed) return null;

  return (
    <div
      role="status"
      style={{
        position: 'fixed',
        left: '50%',
        top: 12,
        transform: 'translateX(-50%)',
        zIndex: 2000,
        display: 'flex',
        alignItems: 'center',
        gap: 12,
        padding: '10px 14px',
        borderRadius: 10,
        background: 'var(--t-surface-raised)',
        color: 'var(--t-text)',
        border: '1px solid var(--t-accent-line)',
        boxShadow: '0 8px 24px rgba(0, 0, 0, 0.25)',
        fontSize: 14,
        maxWidth: 'calc(100vw - 24px)',
      }}
    >
      <span>
        {busy
          ? 'This page has been updated. Reload when your call ends.'
          : 'This page has been updated. Reload to get the latest version.'}
      </span>
      <button
        type="button"
        onClick={() => window.location.reload()}
        style={{
          padding: '6px 12px',
          borderRadius: 8,
          border: 'none',
          cursor: 'pointer',
          background: 'var(--t-accent)',
          color: 'var(--t-text-on-accent)',
          fontWeight: 600,
          fontSize: 13,
        }}
      >
        Reload
      </button>
      <button
        type="button"
        onClick={() => setDismissed(true)}
        aria-label="Dismiss"
        style={{
          padding: '6px 8px',
          borderRadius: 8,
          border: 'none',
          cursor: 'pointer',
          background: 'transparent',
          color: 'var(--t-text-dim)',
          fontSize: 13,
        }}
      >
        Later
      </button>
    </div>
  );
}
