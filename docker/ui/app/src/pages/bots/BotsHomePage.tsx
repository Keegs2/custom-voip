/**
 * BotsHomePage (`/bots`) — the customer's bots as cards, a prominent "Build a
 * bot", an empty state that introduces the five molds, and a Usage tab.
 *
 * Admins (outside customer view) pick whose bots to see; "All customers" is
 * allowed for browsing, a single customer is needed to build or see usage.
 * React #310: every hook is above the first return.
 */
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Bot as BotIcon, Plus, Sparkles } from 'lucide-react';
import { Button } from '../../components/ui/Button';
import { TabBar } from '../../components/ui/TabBar';
import { useCustomerOptions } from '../../components/useCustomerOptions';
import type { Mold } from '../../types/bots';
import {
  findMold,
  friendlyError,
  useBotList,
  useBotsScope,
  useBotsStatus,
  useCustomerBotsFlag,
  useMolds,
} from './hooks';
import { BabPage } from './components/BabPage';
import { StatusGate } from './components/StatusGate';
import { CustomerPicker } from './components/bits';
import { BotCard } from './components/BotCard';
import { DeveloperCard, MoldCard } from './components/MoldCard';
import { UsagePanel } from './components/UsagePanel';
import { LoadError, Loading, Notice, StatePanel } from './components/states';

type HomeTab = 'bots' | 'usage';

export function BotsHomePage() {
  const scope = useBotsScope();
  const status = useBotsStatus();
  const open = Boolean(status.data?.product_enabled && (status.data.entitled || scope.isAdmin));
  const molds = useMolds(open);
  const bots = useBotList(scope.customerId, open);
  const { customers } = useCustomerOptions(scope.isAdmin);
  const customerFlag = useCustomerBotsFlag(scope.customerId, scope.isAdmin);
  const [tab, setTab] = useState<HomeTab>('bots');
  const navigate = useNavigate();

  const customerName = useMemo(() => {
    const m = new Map(customers.map((c) => [c.id, c.name]));
    return (id: number) => m.get(id);
  }, [customers]);

  const mayWrite = scope.roleMayWrite && (status.data?.can_write ?? false);
  const list = bots.data ?? [];
  const liveCount = list.filter((b) => b.status === 'live').length;

  const newBotUrl = (mold?: string) => {
    const q = new URLSearchParams();
    if (scope.isAdmin && scope.customerId !== undefined) q.set('customer', String(scope.customerId));
    if (mold) q.set('mold', mold);
    const s = q.toString();
    return `/bots/new${s ? `?${s}` : ''}`;
  };
  const pickMold = (mold: Mold) => navigate(newBotUrl(mold.id));

  const buildButton = (
    <Button
      icon={<Plus size={15} aria-hidden="true" />}
      onClick={() => navigate(newBotUrl())}
      disabled={!mayWrite}
      title={mayWrite ? undefined : 'Your sign-in is read-only'}
    >
      Build a bot
    </Button>
  );

  return (
    <BabPage
      title="Build-a-Bot"
      subtitle="Pick a ready-made phone bot, fill in a few blanks, and let it answer your calls. No code needed."
      side={
        open ? (
          <>
            {scope.isAdmin && <CustomerPicker value={scope.customerId} onChange={scope.setCustomerId} allowAll />}
            {list.length > 0 && (
              <div className="dl-metrics" role="group" aria-label="Your bots">
                <div className="dl-metric">
                  <div className="dl-metric-value">{list.length}</div>
                  <div className="dl-metric-label">{list.length === 1 ? 'Bot' : 'Bots'}</div>
                </div>
                <div className="dl-metric">
                  <div className="dl-metric-value">{liveCount}</div>
                  <div className="dl-metric-label">Live</div>
                </div>
              </div>
            )}
            {buildButton}
          </>
        ) : undefined
      }
    >
      <StatusGate status={status} isAdmin={scope.isAdmin}>
        {() => (
          <>
            {scope.isAdmin && customerFlag === false && (
              <div className="bab-notices">
                <Notice tone="warn">
                  This customer doesn&apos;t have Build-a-Bot switched on, so their bots won&apos;t take calls. Turn it
                  on from the customer&apos;s page in Customer Management.
                </Notice>
              </div>
            )}

            <TabBar
              tabs={[
                { id: 'bots', label: 'Your bots', count: bots.data ? list.length : undefined },
                { id: 'usage', label: 'Usage' },
              ]}
              activeTab={tab}
              onTabChange={(t) => setTab(t as HomeTab)}
            />

            {tab === 'usage' ? (
              <UsagePanel customerId={scope.customerId} allCustomers={scope.isAdmin && scope.customerId === undefined} />
            ) : bots.isLoading ? (
              <Loading label="Loading your bots…" />
            ) : bots.isError ? (
              <LoadError message={friendlyError(bots.error, 'your bots')} onRetry={() => void bots.refetch()} />
            ) : list.length === 0 ? (
              <EmptyState
                molds={molds.data ?? []}
                moldsLoading={molds.isLoading}
                moldsFailed={molds.isError}
                mayWrite={mayWrite}
                onPick={pickMold}
                onDeveloper={() => navigate(newBotUrl('custom'))}
              />
            ) : (
              <div className="bab-grid">
                {list.map((b) => (
                  <BotCard
                    key={b.id}
                    bot={b}
                    mold={findMold(molds.data, b.mold)}
                    customerName={scope.isAdmin && scope.customerId === undefined ? customerName(b.customer_id) : undefined}
                  />
                ))}
              </div>
            )}
          </>
        )}
      </StatusGate>
    </BabPage>
  );
}

function EmptyState({
  molds,
  moldsLoading,
  moldsFailed,
  mayWrite,
  onPick,
  onDeveloper,
}: {
  molds: Mold[];
  moldsLoading: boolean;
  moldsFailed: boolean;
  mayWrite: boolean;
  onPick: (m: Mold) => void;
  onDeveloper: () => void;
}) {
  return (
    <div className="bab-stack">
      <StatePanel icon={<Sparkles size={22} />} title="Let's build your first bot">
        Start from a ready-made bot below. You&apos;ll answer a few plain questions about your business, pick a
        voice and a number, try it from your softphone, and switch it on. Most bots are ready in a couple of minutes.
        {!mayWrite && ' (Your sign-in is read-only, so you can look but not build.)'}
      </StatePanel>
      {moldsLoading && <Loading label="Loading the ready-made bots…" />}
      {moldsFailed && (
        <Notice tone="warn">
          The ready-made bots didn&apos;t load. You can still start with <strong>Build a bot</strong> above, or try
          again in a moment.
        </Notice>
      )}
      {molds.length > 0 && (
        <div className="bab-grid">
          {molds.map((m) => (
            <MoldCard key={m.id} mold={m} disabled={!mayWrite} onPick={onPick} />
          ))}
          <DeveloperCard disabled={!mayWrite} onPick={onDeveloper} />
        </div>
      )}
      {!moldsLoading && !moldsFailed && molds.length === 0 && (
        <StatePanel icon={<BotIcon size={22} />} title="No ready-made bots are available">
          The bot catalogue is empty right now. Please check back later.
        </StatePanel>
      )}
    </div>
  );
}
