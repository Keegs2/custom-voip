/**
 * AccountDetailView — the read view of the customer 360. Composes overview
 * tiles, the CPS-tier line, the per-product service sections (each wrapped in a
 * glass SectionPanel with its product accent), usage analytics, and the action
 * bar. The heavy service sections are reused as-is from their own modules.
 */

import { GLASS } from '../../../../components/glass/glass';
import { Spinner } from '../../../../components/ui/Spinner';
import type { Customer } from '../../../../types/customer';
import { CustomerRcfSection } from './CustomerRcfSection';
import { CustomerApiSection } from './CustomerApiSection';
import { CustomerTrunkSection } from './CustomerTrunkSection';
import { CustomerUcaasSection } from './CustomerUcaasSection';
import { useCustomerTierLine } from '../hooks';
import { accountAccent } from '../types';
import { inlineLoading, tierLineLabel, tierLineRow } from '../styles';
import { SectionPanel } from './SectionPanel';
import { AccountOverviewTiles } from './StatTiles';
import { UsageSection } from './UsageSection';
import { AccountActions } from './AccountActions';
import { CustomerUsersSection } from '../../user-detail/components/CustomerUsersSection';

interface AccountDetailViewProps {
  customer: Customer;
  onEdit: () => void;
  onDelete: () => void;
}

export function AccountDetailView({ customer, onEdit, onDelete }: AccountDetailViewProps) {
  const { data: tierData, isLoading: tierLoading } = useCustomerTierLine(customer.id);
  // One CPS tier per product line (contract C6): show each that is assigned.
  const tierLines = [
    { label: 'Trunk CPS Tier', tier: tierData?.trunk_tier ?? null },
    { label: 'API CPS Tier', tier: tierData?.api_tier ?? null },
  ].filter((line) => line.tier !== null);

  const headerAccent = accountAccent(customer.account_type);

  const showRcf = customer.account_type === 'rcf' || customer.account_type === 'hybrid';
  const showApi = customer.account_type === 'api' || customer.account_type === 'hybrid';
  const showTrunk = customer.account_type === 'trunk' || customer.account_type === 'hybrid';
  const showUcaas = customer.account_type === 'ucaas' || customer.ucaas_enabled === true;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
      <AccountOverviewTiles customer={customer} />

      {/* CPS Tier line */}
      {tierLoading && (
        <div style={inlineLoading}>
          <Spinner size="xs" /> Loading tier…
        </div>
      )}
      {!tierLoading && tierLines.map(({ label, tier }) => tier && (
        <div key={label} style={tierLineRow}>
          <span style={tierLineLabel}>{label}:</span>
          <span style={{ color: GLASS.text, fontWeight: 600 }}>{tier.name}</span>
          <span style={{ color: GLASS.textFaint }}>—</span>
          <span>{tier.cps_limit} CPS</span>
        </div>
      ))}

      {/* Who can sign in to this customer's account, and Add user */}
      <CustomerUsersSection customer={customer} />

      {/* Service sections — each section's internal accent matches its panel */}
      {showRcf && (
        <SectionPanel accent={GLASS.success}>
          <CustomerRcfSection customerId={customer.id} accent={GLASS.success} />
        </SectionPanel>
      )}
      {showApi && (
        <SectionPanel accent="var(--t-violet)">
          <CustomerApiSection customerId={customer.id} accent="var(--t-violet)" />
        </SectionPanel>
      )}
      {showTrunk && (
        <SectionPanel accent={GLASS.warning}>
          <CustomerTrunkSection customerId={customer.id} accent={GLASS.warning} />
        </SectionPanel>
      )}
      {showUcaas && (
        <SectionPanel accent="var(--t-accent-line)">
          <CustomerUcaasSection customerId={customer.id} accent="var(--t-accent-line)" />
        </SectionPanel>
      )}

      {/* Usage & Analytics */}
      <UsageSection customerId={customer.id} accent={headerAccent} />

      {/* Account actions */}
      <AccountActions customer={customer} onEdit={onEdit} onDelete={onDelete} />
    </div>
  );
}
