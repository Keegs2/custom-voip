/**
 * StepTry — call the CURRENT DRAFT before going live (`GET /bots/{id}/test`
 * → the `*268<id>` star code, contract B5).
 *
 * With a connected softphone on this account: one button dials the code
 * through it (`useSoftphone().makeCall`, which never rejects). Without one:
 * the code to dial and why a softphone is needed. A draft with open issues
 * can't run (the engine has no plan for it), so those come first.
 */
import { useQuery } from '@tanstack/react-query';
import { PhoneCall, PhoneOff, Headset } from 'lucide-react';
import type { Bot, BotsStatus } from '../../../../types/bots';
import { getBotTest } from '../../../../api/bots';
import { useSoftphone } from '../../../../contexts/useSoftphone';
import { useAuth } from '../../../../contexts/useAuth';
import { Button } from '../../../../components/ui/Button';
import { friendlyError, useBotKeys } from '../../hooks';
import { LoadError, Loading, Notice } from '../states';
import { FixList, type FixItem } from './chrome';

interface StepTryProps {
  bot: Bot;
  status: BotsStatus;
  fixes: readonly FixItem[];
  checking: boolean;
  readOnly: boolean;
  /** Save + validate; resolves true when the draft can run. */
  onPrepare: () => Promise<boolean>;
}

export function StepTry({ bot, status, fixes, checking, readOnly, onPrepare }: StepTryProps) {
  const keys = useBotKeys();
  const { user, isActualAdmin } = useAuth();
  const { connectionState, credentials, makeCall, activeCall, hangupCall } = useSoftphone();
  const test = useQuery({ queryKey: keys.test(bot.id), queryFn: () => getBotTest(bot.id) });

  const dial = test.data?.dial ?? `*268${bot.id}`;
  const connected = connectionState === 'registered' || connectionState === 'connected';
  const onThisCall = activeCall !== null && activeCall.state !== 'ended' && activeCall.remoteNumber === dial;
  const onOtherCall = activeCall !== null && activeCall.state !== 'ended' && !onThisCall;
  // The test runs only from a softphone of the bot's own customer (B5). For a
  // customer user that is their own account; an administrator's softphone may
  // be a staff extension inside the customer, which we can't see here, so an
  // admin is told the rule instead of being blocked.
  const sameCustomer: boolean | null = isActualAdmin && user?.customer_id == null ? null : user?.customer_id === bot.customer_id;

  const callNow = async () => {
    // A read-only sign-in can't run the check (POST /validate is a write);
    // the draft is dialled as it is.
    const ok = readOnly ? true : await onPrepare();
    if (ok) void makeCall(dial);
  };

  let phoneState;
  if (!credentials) {
    phoneState = (
      <Notice>
        <strong>No softphone on this sign-in.</strong> Dial <span className="bab-mono">{dial}</span> from any Granite
        softphone or desk phone on {isActualAdmin ? 'the customer’s account' : 'your account'}. If you
        don&apos;t have one, ask your Granite administrator for an extension, or test after going live by calling the
        bot&apos;s number.
      </Notice>
    );
  } else if (sameCustomer === false) {
    phoneState = (
      <Notice tone="warn">
        Your softphone belongs to a different account from this bot, so the test code would be refused. Dial{' '}
        <span className="bab-mono">{dial}</span> from a phone on the bot&apos;s own account.
      </Notice>
    );
  } else if (!connected) {
    phoneState = (
      <Notice tone="warn">
        Your softphone is {connectionState === 'connecting' ? 'still connecting' : 'not connected'}. Open the phone
        (bottom corner) and wait for it to connect, or dial <span className="bab-mono">{dial}</span> from another phone
        on your account.
      </Notice>
    );
  } else if (sameCustomer === null) {
    phoneState = (
      <Notice>
        The test code is accepted only from a softphone on the bot&apos;s own account. If your softphone is a staff
        extension in this customer, the call goes through; otherwise it is refused.
      </Notice>
    );
  } else {
    phoneState = null;
  }

  const canCall = Boolean(credentials) && sameCustomer !== false && connected && !onOtherCall;

  return (
    <div className="bab-stack">
      {!status.engine_ready && (
        <Notice tone="warn">
          Test calls are paused while the call engine is offline. Your bot is saved; try again a little later.
        </Notice>
      )}
      <FixList items={fixes} title="Fix these first, so the test call can run:" />

      <div className="bab-item" style={{ alignItems: 'center', textAlign: 'center', padding: 24 }}>
        <span className="bab-icon-badge bab-icon-badge--lg"><Headset size={22} aria-hidden="true" /></span>
        <p className="bab-help" style={{ maxWidth: 460 }}>
          The test always runs your <strong>latest changes</strong>, even before you go live. Anything you set up
          really happens: transfers really ring. Test calls show in Conversations, marked as a test.
        </p>
        <p className="bab-help" style={{ maxWidth: 460 }}>
          Test calls count in your usage, and details they collect are emailed like those from real calls.
        </p>
        {test.isLoading ? (
          <Loading label="Getting your test code…" />
        ) : test.isError ? (
          <LoadError message={friendlyError(test.error, 'the test code')} onRetry={() => void test.refetch()} />
        ) : (
          <>
            <span className="bab-sublabel" style={{ marginTop: 6 }}>Your test code</span>
            <span className="bab-code" aria-label={`Test code ${dial.split('').join(' ')}`}>{dial}</span>
          </>
        )}
        <div className="bab-row" style={{ justifyContent: 'center', marginTop: 8 }}>
          {onThisCall ? (
            <Button variant="danger" icon={<PhoneOff size={15} aria-hidden="true" />} onClick={hangupCall}>
              Hang up the test call
            </Button>
          ) : (
            <Button
              icon={<PhoneCall size={15} aria-hidden="true" />}
              loading={checking}
              disabled={!canCall || fixes.length > 0 || !status.engine_ready}
              onClick={() => void callNow()}
            >
              Call it from my softphone
            </Button>
          )}
        </div>
        {onThisCall && <p className="bab-help" role="status">On a test call with {bot.name}…</p>}
        {onOtherCall && <p className="bab-help">Finish your current call first.</p>}
      </div>
      {phoneState}
    </div>
  );
}
