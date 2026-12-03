/**
 * CustomerViewPicker — the "which customer?" control of customer view, in
 * the sidebar's customer-view banner.
 *
 * Customer view only exists FOR a customer: picking one here is what starts
 * it (AuthContext.enterCustomerView), and picking another switches it. From
 * then on every page loads that customer's data and the nav shows that
 * customer's products — the app exactly as one customer sees it, so there is
 * deliberately no "All customers" option.
 *
 * The list is the one the page-level AdminCustomerSelector uses
 * (useCustomerOptions) — fetched once, always the same accounts.
 */
import { useId, useMemo } from 'react';
import { useAuth } from '../../contexts/useAuth';
import { Select, type SelectOption } from '../ui/Select';
import { useCustomerOptions } from '../useCustomerOptions';

/** Customer-safe label of an account type (shown as each row's hint). */
const ACCOUNT_TYPE_LABEL: Record<string, string> = {
  rcf: 'RCF',
  api: 'Programmable Voice',
  trunk: 'SIP Trunking',
  hybrid: 'Hybrid',
  ucaas: 'Unified Comms',
};

interface CustomerViewPickerProps {
  /** Called after a customer was picked (e.g. to close the mobile drawer). */
  onPicked?: () => void;
}

export function CustomerViewPicker({ onPicked }: CustomerViewPickerProps) {
  // ALL hooks unconditionally at the top (React #310).
  const { isActualAdmin, viewCustomer, enterCustomerView } = useAuth();
  // GET /customers is admin-only; the REAL role decides (isAdmin is false
  // while in customer view, and the picker must still be able to switch).
  const { customers, isLoading, isError } = useCustomerOptions(isActualAdmin);
  const pickerId = useId();

  const options = useMemo<SelectOption[]>(() => {
    const rows: SelectOption[] = customers.map((c) => ({
      value: String(c.id),
      label: c.name,
      hint: ACCOUNT_TYPE_LABEL[c.account_type] ?? c.account_type,
    }));
    // Keep the current pick nameable while the list is (re)loading.
    if (viewCustomer && !rows.some((row) => row.value === String(viewCustomer.id))) {
      rows.unshift({ value: String(viewCustomer.id), label: viewCustomer.name });
    }
    return rows;
  }, [customers, viewCustomer]);

  if (!isActualAdmin) return null;

  const placeholder = isLoading
    ? 'Loading customers…'
    : isError
      ? 'Customers couldn’t load'
      : 'Pick a customer…';

  return (
    <div className="cvp cvp--dark">
      <label className="cvp-label" htmlFor={pickerId}>
        {viewCustomer ? 'Previewing' : 'Choose the customer to view as'}
      </label>
      <Select
        id={pickerId}
        className="cvp-select"
        searchable
        value={viewCustomer ? String(viewCustomer.id) : ''}
        options={options}
        placeholder={placeholder}
        loading={isLoading}
        emptyText={isError ? 'Customers couldn’t load' : 'No customers'}
        disabled={isLoading && !viewCustomer}
        onChange={(next) => {
          const picked = customers.find((c) => String(c.id) === next);
          if (!picked) return;
          enterCustomerView(picked);
          onPicked?.();
        }}
      />
    </div>
  );
}
