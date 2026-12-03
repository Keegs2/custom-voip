/**
 * Customer selector dropdown for admin users on portal pages.
 * Allows admins to view data for "All Customers" or a specific customer.
 * Non-admin users never see this component.
 */

import { useAuth } from '../contexts/useAuth';
import { useCustomerOptions } from './useCustomerOptions';

interface AdminCustomerSelectorProps {
  selectedCustomerId: number | undefined;
  onSelect: (customerId: number | undefined) => void;
  /** Optional accent color for the border highlight */
  accent?: string;
  /** Only show customers with these account types. If omitted, show all. */
  accountTypes?: string[];
}

export function AdminCustomerSelector({ selectedCustomerId, onSelect, accent = 'var(--t-accent)', accountTypes }: AdminCustomerSelectorProps) {
  const { isAdmin } = useAuth();

  // Shared with the sidebar's customer-view picker (one query, one list).
  const { customers: allCustomers } = useCustomerOptions(isAdmin);

  if (!isAdmin) return null;

  // The selected state tints the border with the caller's accent (any CSS
  // colour, usually a theme token), mixed rather than string-concatenated.
  const selectedBorder = `color-mix(in srgb, ${accent} 31%, transparent)`;
  const customers = accountTypes
    ? allCustomers.filter((c) => accountTypes.includes(c.account_type))
    : allCustomers;

  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 10,
        marginBottom: 24,
      }}
    >
      <label
        style={{
          fontSize: '0.75rem',
          fontWeight: 600,
          color: 'var(--t-text-dim)',
          textTransform: 'uppercase',
          letterSpacing: '0.06em',
        }}
      >
        Viewing
      </label>
      <select
        value={selectedCustomerId ?? ''}
        onChange={(e) => onSelect(e.target.value ? Number(e.target.value) : undefined)}
        style={{
          fontSize: '0.85rem',
          padding: '8px 14px',
          borderRadius: 8,
          border: `1px solid ${selectedCustomerId ? selectedBorder : 'var(--t-tint)'}`,
          background: 'var(--t-canvas)',
          color: 'var(--t-text)',
          outline: 'none',
          minWidth: 240,
          transition: 'border-color 0.15s',
          cursor: 'pointer',
        }}
        onFocus={(e) => { e.currentTarget.style.borderColor = accent; }}
        onBlur={(e) => { e.currentTarget.style.borderColor = selectedCustomerId ? selectedBorder : 'var(--t-tint)'; }}
      >
        <option value="">All Customers</option>
        {customers.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name} ({c.account_type.toUpperCase()})
          </option>
        ))}
      </select>
      {selectedCustomerId && (
        <button
          type="button"
          onClick={() => onSelect(undefined)}
          style={{
            fontSize: '0.72rem',
            color: 'var(--t-text-dim)',
            background: 'none',
            border: 'none',
            cursor: 'pointer',
            textDecoration: 'underline',
            padding: 0,
          }}
        >
          Clear
        </button>
      )}
    </div>
  );
}
