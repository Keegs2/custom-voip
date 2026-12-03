/**
 * StatusGate — reads `GET /bots/status` (contract B1/B4) and decides whether
 * the Build-a-Bot pages can open at all:
 *
 *   product off on the platform     → an explanation (not an error)
 *   account not entitled            → who can switch it on
 *   status unreachable              → a retry
 *   otherwise                       → the page, plus QUIET notices for an
 *                                     offline engine or unconfigured email
 */
import type { ReactNode } from 'react';
import type { UseQueryResult } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Bot, PowerOff, Lock } from 'lucide-react';
import type { BotsStatus } from '../../../types/bots';
import { Button } from '../../../components/ui/Button';
import { Loading, Notice, StatePanel } from './states';
import { isProductOff } from '../hooks';

interface StatusGateProps {
  status: UseQueryResult<BotsStatus>;
  isAdmin: boolean;
  /** Show the engine / email notices (home + builder; not every tab). */
  showNotices?: boolean;
  children: (status: BotsStatus) => ReactNode;
}

export function StatusGate({ status, isAdmin, showNotices = true, children }: StatusGateProps) {
  if (status.isLoading) return <Loading label="Opening Build-a-Bot…" />;

  if (status.isError) {
    if (isProductOff(status.error)) return <ProductOff isAdmin={isAdmin} />;
    return (
      <StatePanel
        icon={<Bot size={22} />}
        tone="warn"
        title="Build-a-Bot isn't answering right now"
        actions={<Button variant="ghost" size="sm" onClick={() => void status.refetch()}>Try again</Button>}
      >
        We couldn&apos;t reach Build-a-Bot. Your bots and their settings are safe. Try again in a moment.
      </StatePanel>
    );
  }

  const s = status.data;
  if (!s) return null;

  if (!s.product_enabled) return <ProductOff isAdmin={isAdmin} />;

  if (!s.entitled && !isAdmin) {
    return (
      <StatePanel icon={<Lock size={22} />} title="Build-a-Bot isn't on your account yet">
        Build-a-Bot is switched on per account. Ask your Granite administrator to turn it on for you, then sign in
        again. Meanwhile, <Link to="/docs/build-a-bot">read how it works</Link>.
      </StatePanel>
    );
  }

  return (
    <>
      {showNotices && (!s.engine_ready || !s.email_configured || !s.can_write) && (
        <div className="bab-notices">
          {!s.can_write && (
            <Notice>
              You can look at everything here, but your sign-in is read-only, so you can&apos;t change bots. Ask an
              account user with edit rights if something needs changing.
            </Notice>
          )}
          {!s.engine_ready && (
            <Notice>
              <strong>Calls are paused for now.</strong> You can build, edit and save bots, but test calls and live
              calls won&apos;t be answered until the call engine is back online.
              {isAdmin && ' (Admins: the engine reports not ready over ESL; check BAB_ENABLED on the media hosts.)'}
            </Notice>
          )}
          {!s.email_configured && (
            <Notice>
              Everything your bots collect is saved here under <strong>Collected details</strong>. Email copies to
              the platform administrators aren&apos;t set up yet, so check here for new details.
            </Notice>
          )}
        </div>
      )}
      {children(s)}
    </>
  );
}

function ProductOff({ isAdmin }: { isAdmin: boolean }) {
  return (
    <StatePanel icon={<PowerOff size={22} />} title="Build-a-Bot isn't switched on yet">
      {isAdmin
        ? 'The Build-a-Bot service is turned off on this platform (BOTS_ENABLED is not "true" on the API). Nothing is lost: bots reappear as they were when it is switched on.'
        : 'Build-a-Bot is not available on this platform right now. Nothing you built is lost. Please check back later, or ask your Granite administrator.'}
    </StatePanel>
  );
}
