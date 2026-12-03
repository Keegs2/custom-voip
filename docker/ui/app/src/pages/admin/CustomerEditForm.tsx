import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { updateCustomer } from '../../api/customers';
import { listTiers, getCustomerTier, assignCustomerTier, removeCustomerTier } from '../../api/tiers';
import { Button } from '../../components/ui/Button';
import { FormField } from '../../components/ui/FormField';
import { useToast } from '../../components/ui/Toast';
import type { Customer, CustomerStatus, TrafficGrade } from '../../types/customer';
import type { CustomerTierType, Tier } from '../../types/tier';

interface CustomerEditFormProps {
  customer: Customer;
  onCancel: () => void;
  onSaved: () => void;
}

const sectionLabelStyle: React.CSSProperties = {
  fontSize: '0.62rem',
  fontWeight: 700,
  color: 'var(--t-accent-text)',
  textTransform: 'uppercase',
  letterSpacing: '0.1em',
  marginBottom: 16,
};

/** Tier dropdown sentinels: leave the assignment alone / clear it. */
const TIER_UNCHANGED = '__unchanged__';
const TIER_NONE = '__none__';

/** Tiers offered for one product line (its own type plus the shared `all`). */
function tiersFor(all: Tier[], type: CustomerTierType): Tier[] {
  return all.filter((t) => t.is_active && (t.tier_type === type || t.tier_type === 'all'));
}

export function CustomerEditForm({ customer, onCancel, onSaved }: CustomerEditFormProps) {
  const qc = useQueryClient();
  const { toastOk, toastErr } = useToast();

  const [name, setName] = useState(customer.name);
  const [status, setStatus] = useState<CustomerStatus>(customer.status);
  const [grade, setGrade] = useState<TrafficGrade>(customer.traffic_grade);
  const [creditLimit, setCreditLimit] = useState(String(customer.credit_limit ?? 0));
  const [dailyLimit, setDailyLimit] = useState(String(customer.daily_limit ?? 0));
  const [cpmLimit, setCpmLimit] = useState(String(customer.cpm_limit ?? 0));
  // One selection per product line; a customer carries a separate CPS tier
  // for SIP trunking and for the calling API (hybrid accounts have both).
  const [trunkTierChoice, setTrunkTierChoice] = useState<string>(TIER_UNCHANGED);
  const [apiTierChoice, setApiTierChoice] = useState<string>(TIER_UNCHANGED);

  const showTrunkTier = customer.account_type === 'trunk' || customer.account_type === 'hybrid';
  const showApiTier = customer.account_type === 'api' || customer.account_type === 'hybrid';
  const showTiers = showTrunkTier || showApiTier;

  // Fetch all tiers to populate the tier dropdowns
  const { data: tiersData } = useQuery({
    queryKey: ['tiers'],
    queryFn: listTiers,
    enabled: showTiers,
  });

  // Fetch the currently assigned tiers so "Keep current" can name them
  const { data: currentTiers } = useQuery({
    queryKey: ['customerTier', customer.id],
    queryFn: () => getCustomerTier(customer.id),
    enabled: showTiers,
  });

  const allTiers = Array.isArray(tiersData) ? tiersData : [];
  const trunkTiers = tiersFor(allTiers, 'trunk');
  const apiTiers = tiersFor(allTiers, 'api');

  /** Apply one product line's dropdown choice (assign, clear, or nothing). */
  async function applyTierChoice(type: CustomerTierType, choice: string): Promise<void> {
    if (choice === TIER_UNCHANGED) return;
    if (choice === TIER_NONE) {
      await removeCustomerTier(customer.id, type);
      return;
    }
    await assignCustomerTier(customer.id, type, parseInt(choice, 10));
  }

  const updateMutation = useMutation({
    mutationFn: () =>
      updateCustomer(customer.id, {
        name: name.trim(),
        status,
        traffic_grade: grade,
        credit_limit: parseFloat(creditLimit) || 0,
        daily_limit: parseFloat(dailyLimit) || 0,
        cpm_limit: parseInt(cpmLimit, 10) || 0,
      }),
    onSuccess: async () => {
      // Then the tier assignments, one product line at a time, so a failure
      // on one names that line and does not hide the other's result.
      let tierFailed = false;
      const lines: [CustomerTierType, boolean, string][] = [
        ['trunk', showTrunkTier, trunkTierChoice],
        ['api', showApiTier, apiTierChoice],
      ];
      for (const [type, shown, choice] of lines) {
        if (!shown) continue;
        try {
          await applyTierChoice(type, choice);
        } catch (err) {
          tierFailed = true;
          const msg = err instanceof Error ? err.message : 'Unknown error';
          toastErr(`Customer saved, but the ${type === 'trunk' ? 'trunk' : 'API'} tier was not changed: ${msg}`);
        }
      }
      await qc.invalidateQueries({ queryKey: ['customerTier', customer.id] });
      await qc.invalidateQueries({ queryKey: ['customers'] });
      await qc.invalidateQueries({ queryKey: ['customer', customer.id] });
      if (!tierFailed) toastOk('Customer updated');
      onSaved();
    },
    onError: (err: Error) => {
      toastErr(err.message);
    },
  });

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    e.stopPropagation();
    if (!name.trim()) {
      toastErr('Name is required');
      return;
    }
    updateMutation.mutate();
  }

  return (
    <form
      onSubmit={handleSubmit}
      onClick={(e) => e.stopPropagation()}
      style={{ paddingBottom: 18 }}
    >
      {/* General section */}
      <div style={sectionLabelStyle}>General</div>
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3">
        <FormField
          label="Name"
          value={name}
          onChange={(e) => setName((e.target as HTMLInputElement).value)}
          required
        />
        <FormField
          label="Status"
          as="select"
          value={status}
          onChange={(e) => setStatus((e.target as HTMLSelectElement).value as CustomerStatus)}
        >
          <option value="active">Active</option>
          <option value="suspended">Suspended</option>
          <option value="closed">Closed</option>
        </FormField>
        <FormField
          label="Traffic Grade"
          as="select"
          value={grade}
          onChange={(e) => setGrade((e.target as HTMLSelectElement).value as TrafficGrade)}
        >
          <option value="standard">Standard</option>
          <option value="premium">Premium</option>
          <option value="economy">Economy</option>
        </FormField>
        <FormField
          label="Credit Limit ($)"
          type="number"
          min="0"
          step="0.01"
          value={creditLimit}
          onChange={(e) => setCreditLimit((e.target as HTMLInputElement).value)}
        />
        <FormField
          label="Daily Limit ($)"
          type="number"
          min="0"
          step="0.01"
          value={dailyLimit}
          onChange={(e) => setDailyLimit((e.target as HTMLInputElement).value)}
        />
        <FormField
          label="CPM Limit"
          type="number"
          min="0"
          value={cpmLimit}
          onChange={(e) => setCpmLimit((e.target as HTMLInputElement).value)}
        />
      </div>

      {/* CPS tiers — one per product line the account carries */}
      {showTiers && (
        <div
          style={{
            marginTop: 24,
            paddingTop: 24,
            borderTop: '1px solid var(--t-line)',
          }}
        >
          <div style={sectionLabelStyle}>CPS Tier</div>
          <div className="grid grid-cols-2 gap-4">
            {showTrunkTier && (
              <TierSelect
                label="Trunk Tier"
                value={trunkTierChoice}
                onChange={setTrunkTierChoice}
                current={currentTiers?.trunk_tier ?? null}
                tiers={trunkTiers}
              />
            )}
            {showApiTier && (
              <TierSelect
                label="API Tier"
                value={apiTierChoice}
                onChange={setApiTierChoice}
                current={currentTiers?.api_tier ?? null}
                tiers={apiTiers}
              />
            )}
          </div>
        </div>
      )}

      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          marginTop: 24,
          paddingTop: 20,
          borderTop: '1px solid var(--t-line)',
        }}
      >
        <Button
          type="submit"
          variant="primary"
          size="sm"
          loading={updateMutation.isPending}
        >
          Save Changes
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={(e) => {
            e.stopPropagation();
            onCancel();
          }}
        >
          Cancel
        </Button>
      </div>
    </form>
  );
}

/* ─── One product line's tier dropdown ───────────────────── */

interface TierSelectProps {
  label: string;
  value: string;
  onChange: (value: string) => void;
  /** The tier assigned today (null = none). */
  current: Tier | null;
  tiers: Tier[];
}

function TierSelect({ label, value, onChange, current, tiers }: TierSelectProps) {
  return (
    <FormField
      label={label}
      as="select"
      value={value}
      onChange={(e) => onChange((e.target as HTMLSelectElement).value)}
    >
      <option value={TIER_UNCHANGED}>
        Keep current ({current ? current.name : 'none'})
      </option>
      {tiers.map((t) => (
        <option key={t.id} value={String(t.id)}>
          {t.name} — {t.cps_limit} CPS
        </option>
      ))}
      {current && <option value={TIER_NONE}>No tier (remove)</option>}
    </FormField>
  );
}
