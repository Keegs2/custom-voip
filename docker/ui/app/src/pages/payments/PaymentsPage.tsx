/**
 * PaymentsPage — the customer-facing "Billing & Payments" surface.
 *
 * THIN composition only (glass refactor §1): all data comes from the shared
 * polled payments query family (`components/payments/queries.ts`) so the numbers
 * move live during the demo; all mutations come from `./hooks`; every visual
 * piece is a dumb presentational component under `./components`. This page owns
 * only top-level modal state.
 *
 * Layout (top → bottom): balance hero → machine-payments story (x402 + MPP) →
 * transaction ledger → payment methods → auto-recharge → usage → invoices.
 *
 * React #310: EVERY hook is called unconditionally at the very top, before any
 * early return.
 */

import { useState } from 'react';
import { PageHeader } from '../../components/layout/PageHeader';
import { DemoBadge } from '../../components/payments/DemoBadge';
import {
  usePaymentsStatus,
  useBalance,
  useLedger,
  usePaymentMethods,
  useAutoRecharge,
  useInvoices,
  useUsage,
  useMppSessions,
} from '../../components/payments/queries';
import { GLASS } from '../../components/glass/glass';
import { LEDGER_LIMIT } from './types';
import { useAddCard, useDeleteCard, useTopup, useUpdateAutoRecharge } from './hooks';
import { BalanceHero } from './components/BalanceHero';
import { LedgerCard } from './components/LedgerCard';
import { PaymentMethods } from './components/PaymentMethods';
import { AutoRechargeCard } from './components/AutoRechargeCard';
import { InvoicesCard } from './components/InvoicesCard';
import { UsageCard } from './components/UsageCard';
import { AddCardModal } from './components/AddCardModal';
import { AddFundsModal } from './components/AddFundsModal';
import { PageLoading, PageError } from './components/states';
import { X402Visualizer } from './machine/X402Visualizer';
import { MppAgentTab } from './machine/MppAgentTab';
import { useX402Flow } from './machine/hooks';

const SECTION_GAP = 32;

/** A small labelled section divider so the long scroll stays navigable on stage. */
function SectionLabel({ text }: { text: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 12, margin: '4px 0' }}>
      <span style={{ fontSize: '0.66rem', fontWeight: 800, letterSpacing: '0.14em', textTransform: 'uppercase', color: GLASS.textFaint }}>
        {text}
      </span>
      <span style={{ flex: 1, height: 1, background: 'linear-gradient(90deg, var(--t-pressed), transparent)' }} />
    </div>
  );
}

export function PaymentsPage() {
  // ── ALL hooks first (React #310) ────────────────────────────────────────────
  const [addCardOpen, setAddCardOpen] = useState(false);
  const [addFundsOpen, setAddFundsOpen] = useState(false);

  // Who may use the simulated payments (contract C6). Mutation controls are
  // rendered only when the server says this account can: admins and demo
  // customers. Everyone else gets the read-only ledger view.
  const { canMutate, demoMode } = usePaymentsStatus();

  const balanceQ = useBalance();
  const ledgerQ = useLedger(LEDGER_LIMIT);
  // Everything under /payments (except /status) answers 404 while the
  // simulated rails are switched off, so those reads only run in demo mode.
  // Balance and ledger come from the billing API and always load.
  const methodsQ = usePaymentMethods(demoMode);
  const autoRechargeQ = useAutoRecharge(demoMode);
  const invoicesQ = useInvoices(demoMode);
  const usageQ = useUsage(demoMode);
  const mppQ = useMppSessions(canMutate);

  const addCard = useAddCard(() => setAddCardOpen(false));
  const deleteCard = useDeleteCard();
  const topupM = useTopup(() => setAddFundsOpen(false));
  const updateAutoRecharge = useUpdateAutoRecharge();
  const x402 = useX402Flow();

  // ── Derived (after all hooks) ───────────────────────────────────────────────
  const methods = methodsQ.data ?? [];
  const balance = balanceQ.data?.balance ?? 0;
  const currency = balanceQ.data?.currency ?? 'USD';

  // Only the primary balance read blocks the page; everything else fills in.
  if (balanceQ.isLoading) {
    return (
      <>
        <PageHeader title="Billing & Payments" subtitle="Demo — simulated payments." actions={<DemoBadge />} />
        <PageLoading />
      </>
    );
  }

  if (balanceQ.isError) {
    return (
      <>
        <PageHeader title="Billing & Payments" subtitle="Demo — simulated payments." actions={<DemoBadge />} />
        <PageError message={(balanceQ.error as Error)?.message ?? 'The billing service is unavailable. Try again shortly.'} />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Billing & Payments"
        subtitle={
          canMutate
            ? 'Demo — simulated payments. Your prepaid balance, payment methods, auto-recharge and machine-payment rails, settling against one ledger. No real money moves.'
            : demoMode
              ? 'Demo — simulated payments. Your prepaid balance and account activity. Funding controls are not enabled for this account.'
              : 'Your prepaid balance and account activity. Simulated payments are switched off on this platform.'
        }
        actions={<DemoBadge />}
      />

      <div style={{ display: 'flex', flexDirection: 'column', gap: SECTION_GAP }}>
        {/* Balance hero */}
        <BalanceHero
          balance={balance}
          currency={currency}
          autoRecharge={autoRechargeQ.data}
          onAddFunds={canMutate ? () => setAddFundsOpen(true) : undefined}
          isFetching={balanceQ.isFetching}
        />

        {/* Machine payments — simulators; every action in them is a mutation */}
        {canMutate && (
          <>
            <SectionLabel text="Machine payments — the frontier rail" />
            <X402Visualizer state={x402.state} onRun={x402.run} onReset={x402.reset} />
            <MppAgentTab sessions={mppQ.data ?? []} />
          </>
        )}

        {/* Ledger */}
        <SectionLabel text="Activity" />
        <LedgerCard entries={ledgerQ.data ?? []} isLoading={ledgerQ.isLoading} />

        {/* Cards, auto-recharge, usage and invoices exist only on the simulated
            rails: with demo mode off the API has nothing to return for them. */}
        {demoMode && (
          <>
          {/* Methods + auto-recharge */}
          <SectionLabel text="Funding" />
          <PaymentMethods
            methods={methods}
            onAdd={canMutate ? () => setAddCardOpen(true) : undefined}
            onDelete={canMutate ? (id) => deleteCard.mutate(id) : undefined}
            deletingId={deleteCard.isPending ? (deleteCard.variables ?? null) : null}
          />
          {canMutate && (
            <AutoRechargeCard
              settings={autoRechargeQ.data}
              methods={methods}
              onSave={(u) => updateAutoRecharge.mutate(u)}
              saving={updateAutoRecharge.isPending}
            />
          )}

          {/* Usage + invoices */}
          <SectionLabel text="Usage & invoices" />
          {usageQ.data && <UsageCard usage={usageQ.data} />}
          <InvoicesCard invoices={invoicesQ.data ?? []} />
          </>
        )}
      </div>

      {/* Modals — only reachable from the controls above, i.e. when canMutate */}
      <AddCardModal
        open={canMutate && addCardOpen}
        onClose={() => setAddCardOpen(false)}
        onSubmit={(input) => addCard.mutate(input)}
        submitting={addCard.isPending}
        firstCard={methods.length === 0}
      />
      <AddFundsModal
        open={canMutate && addFundsOpen}
        onClose={() => setAddFundsOpen(false)}
        methods={methods}
        onSubmit={(body) => topupM.mutate(body)}
        submitting={topupM.isPending}
      />
    </>
  );
}
