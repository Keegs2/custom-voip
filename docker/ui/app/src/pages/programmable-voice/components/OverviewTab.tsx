/**
 * Overview — the account at a glance: today's calls and spend, the account's
 * identifier, limits and per-call fee, a first call, the newest calls and
 * the callbacks that could not be delivered.
 */
import { useState } from 'react';
import { Link } from 'react-router-dom';
import type { PvAccount, PvUsage } from '../../../types/pv';
import { duration, money, span } from '../format';
import { useAccount, useFailedDeliveries, useRecentCalls, useUsageToday } from '../hooks';
import { usePvLink } from '../scope';
import { CallsTable } from './CallsTable';
import { DeliveriesTable } from './DeliveriesTable';
import { DeliveryDetailModal } from './DeliveryDetailModal';
import { FirstCallPanel } from './FirstCallPanel';
import { CopyButton, Empty, Notice, Panel, ReadState } from './bits';

const RECENT_CALLS = 6;
const RECENT_FAILURES = 5;

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="dl-tile">
      <span className="dl-tile-label">{label}</span>
      <span className="dl-tile-value">{value}</span>
      {hint !== undefined && <span className="dl-tile-hint">{hint}</span>}
    </div>
  );
}

function TodayTiles({ usage, account }: { usage: PvUsage | undefined; account: PvAccount | undefined }) {
  const totals = usage?.totals ?? null;
  const currency = usage?.currency ?? account?.pricing.currency ?? null;
  const waiting = usage === undefined ? 'Loading' : 'Not available';
  const balance = account?.balance ?? null;
  return (
    <div className="pv-tiles">
      <Tile label="Calls today" value={totals === null ? waiting : String(totals.calls)} hint="Since midnight UTC" />
      <Tile
        label="Billed time today"
        value={totals === null ? waiting : duration(totals.billedSeconds)}
        hint="Minutes and seconds charged"
      />
      <Tile label="Spend today" value={totals === null ? waiting : (money(totals.amount, currency) ?? waiting)} />
      <Tile
        label="Available balance"
        value={account === undefined ? 'Loading' : ((balance && money(balance.available, balance.currency)) ?? 'Not available')}
        hint="What the account can still spend on calls"
      />
    </div>
  );
}

function limit(value: number | null, unit: string): string {
  return value === null ? 'Not set' : `${value} ${unit}`;
}

function AccountPanel({ account }: { account: PvAccount }) {
  return (
    <dl className="pv-kv">
      <div>
        <dt>Account SID</dt>
        <dd className="pv-kv-copy">
          <code className="pv-mono pv-break">{account.accountSid}</code>
          <CopyButton text={account.accountSid} what="account SID" />
        </dd>
      </div>
      <div>
        <dt>Account</dt>
        <dd>
          {account.name}
          {account.status !== '' && ` · ${account.status}`}
        </dd>
      </div>
      <div>
        <dt>Fee per call</dt>
        <dd>
          {money(account.pricing.perCallFee, account.pricing.currency) ?? 'Not available'}
          <span className="pv-cell-sub">On each call placed through the API, besides the per-minute rate.</span>
        </dd>
      </div>
      <div>
        <dt>Calls at the same time</dt>
        <dd>{account.limits.concurrentCalls === null ? 'Not set' : `Up to ${account.limits.concurrentCalls}`}</dd>
      </div>
      <div>
        <dt>New calls</dt>
        <dd>
          {limit(account.limits.callsPerSecond, 'a second')} · {limit(account.limits.callsPerMinute, 'a minute')}
        </dd>
      </div>
      <div>
        <dt>Longest call</dt>
        <dd>{account.limits.maxCallSeconds === null ? 'Not set' : span(account.limits.maxCallSeconds)}</dd>
      </div>
      {account.internationalCalling !== null && (
        <div>
          <dt>International calls</dt>
          <dd>{account.internationalCalling ? 'Allowed' : 'Not allowed'}</dd>
        </div>
      )}
      <div>
        <dt>Emergency calls (911)</dt>
        <dd>Not supported. 911 and other emergency numbers cannot be called with Programmable Voice.</dd>
      </div>
    </dl>
  );
}

export function OverviewTab() {
  // ALL hooks unconditionally at the top (React #310).
  const link = usePvLink();
  const account = useAccount();
  const usage = useUsageToday();
  const calls = useRecentCalls(RECENT_CALLS);
  const failures = useFailedDeliveries(RECENT_FAILURES);
  const [openDelivery, setOpenDelivery] = useState<string | null>(null);

  return (
    <div className="dl-stack">
      {account.data?.balance != null && Number(account.data.balance.available) <= 0 && (
        <Notice tone="warn">
          <strong>The balance has run out.</strong> Calls cannot be placed, and calls in progress may be cut short,
          until funds are added under Billing &amp; Payments.
        </Notice>
      )}
      <TodayTiles usage={usage.data} account={account.data} />

      <div className="pv-columns pv-columns--even">
        <FirstCallPanel />
        <Panel
          title="Your account"
          sub="The account SID identifies this account in the API. It is not a secret; API keys are, and they live under Developers."
          actions={
            <Link to={link('/developers')} className="pv-link">
              API keys
            </Link>
          }
        >
          <ReadState read={account} hasData={account.data !== undefined} loadingLabel="Loading the account…" subject="The account" />
          {account.data !== undefined && <AccountPanel account={account.data} />}
        </Panel>
      </div>

      <Panel
        title="Recent calls"
        actions={
          <Link to={link('/calls')} className="pv-link">
            All calls
          </Link>
        }
        flush
      >
        <div className="pv-panel-pad">
          <ReadState read={calls} hasData={calls.data !== undefined} loadingLabel="Loading calls…" subject="The calls" />
          {calls.data?.length === 0 && <Empty>No calls yet. Place your first call above, or call one of your numbers.</Empty>}
        </div>
        {calls.data !== undefined && calls.data.length > 0 && <CallsTable calls={calls.data} caption="The newest calls" />}
      </Panel>

      <Panel
        title="Callbacks that were not delivered"
        sub="Status and recording callbacks your server did not accept after every retry. Open one to see what was sent and to send it again."
        actions={
          <Link to={link('/developers')} className="pv-link">
            All deliveries
          </Link>
        }
        flush
      >
        <div className="pv-panel-pad">
          <ReadState read={failures} hasData={failures.data !== undefined} loadingLabel="Loading deliveries…" subject="The deliveries" />
          {failures.data?.length === 0 && <Empty>Nothing failed. Every callback your server was sent has been accepted or is still being tried.</Empty>}
        </div>
        {failures.data !== undefined && failures.data.length > 0 && (
          <DeliveriesTable deliveries={failures.data} caption="The newest failed deliveries" onOpen={setOpenDelivery} />
        )}
      </Panel>

      {openDelivery !== null && <DeliveryDetailModal deliveryId={openDelivery} onClose={() => setOpenDelivery(null)} />}
    </div>
  );
}
