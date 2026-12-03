import { useLayoutEffect } from 'react';
import { Outlet, useLocation } from 'react-router-dom';
import { Sidebar } from './Sidebar';
import { SidebarCollapseTab } from './SidebarCollapse';
import { useSidebarCollapse } from './useSidebarCollapse';
import { SoftphoneWidget } from '../softphone/SoftphoneWidget';
import { RouteErrorBoundary } from '../errors/RouteErrorBoundary';
import { setLandingSurface } from '../../styles/theme';
import { cn } from '../../utils/cn';

/**
 * The app shell — the PRODUCTION (RCF-V1) shell: the themed canvas
 * (`.app-canvas`), the fixed sidebar with its collapse tab, and a full-width
 * content column with fluid gutters. Chrome lives in styles/app-shell.css.
 *
 * What this branch adds on top: the sidebar stays visible when signed out (it
 * carries the sign-in form, the access request and the public docs), a
 * per-route error boundary, and the softphone overlay.
 */
export function AppLayout() {
  // Hooks first, unconditionally — React #310 guard (see CLAUDE.md §13).
  const { collapsed, toggleCollapsed } = useSidebarCollapse();
  const { pathname } = useLocation();

  // The public home ('/') keeps the dark design whatever the theme:
  // <html data-landing> forces the dark token set while it is on screen.
  // index.html sets it before first paint; this keeps it in step on
  // navigation. Layout effect so the canvas never paints in the wrong scheme.
  const onLanding = pathname === '/';
  useLayoutEffect(() => {
    setLandingSurface(onLanding);
    return () => setLandingSurface(false);
  }, [onLanding]);

  return (
    <div className="app-canvas">
      <Sidebar collapsed={collapsed} />

      {/* Collapse/expand tab (state persists under `sidebar_collapsed`). */}
      <SidebarCollapseTab collapsed={collapsed} onToggle={toggleCollapsed} />

      {/* Main content — offset by the fixed sidebar width while it is
          expanded; the margin animates in sync with the sidebar slide. */}
      <main className={cn('min-h-screen flex flex-col app-main', !collapsed && 'app-main--sidebar')}>
        <div
          className="flex-1 flex flex-col py-8 pb-20"
          style={{ width: '100%', paddingLeft: 'clamp(24px, 3vw, 48px)', paddingRight: 'clamp(24px, 3vw, 48px)' }}
        >
          {/* Per-route error boundary: a crash in ONE page renders an in-place
              recoverable fallback while the sidebar + softphone (and an active
              call) keep working. Auto-resets on navigation. */}
          <RouteErrorBoundary>
            <Outlet />
          </RouteErrorBoundary>
        </div>
      </main>

      {/* Softphone overlay — self-gates on the UCaaS entitlement (renders null
          for rcf and any account with no WebRTC extension). */}
      <SoftphoneWidget />
    </div>
  );
}
