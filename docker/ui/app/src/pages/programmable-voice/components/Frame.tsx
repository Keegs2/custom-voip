/**
 * The Programmable Voice frame: the daylight console canvas, the page
 * header, the customer picker (platform administrators) and the section tabs.
 * Tabs are links, so every section has its own address.
 */
import { useId, useMemo, type ReactNode } from 'react';
import { NavLink } from 'react-router-dom';
import { Select, type SelectOption } from '../../../components/ui/Select';
import { useCustomerOptions } from '../../../components/useCustomerOptions';
import { usePvLink, usePvScope } from '../scope';
import '../../../styles/pv.css';

const TABS: ReadonlyArray<{ path: string; label: string; end: boolean }> = [
  { path: '', label: 'Overview', end: true },
  { path: '/numbers', label: 'Numbers', end: false },
  { path: '/flows', label: 'Flows', end: false },
  { path: '/calls', label: 'Calls', end: false },
  { path: '/recordings', label: 'Recordings', end: false },
  { path: '/developers', label: 'Developers', end: false },
];

interface CustomerPickerProps {
  customerId: number | undefined;
  onPick: (customerId: number | undefined) => void;
}

/** Which customer's Programmable Voice an administrator is looking at. */
function CustomerPicker({ customerId, onPick }: CustomerPickerProps) {
  const id = useId();
  const { customers, isLoading } = useCustomerOptions(true);
  const options = useMemo<SelectOption[]>(
    () =>
      customers
        .filter((customer) => customer.account_type === 'api' || customer.account_type === 'hybrid')
        .map((customer) => ({ value: String(customer.id), label: customer.name, hint: customer.account_type })),
    [customers],
  );

  return (
    <div className="pv-picker">
      <label className="dl-flabel" htmlFor={id}>
        Customer
      </label>
      <Select
        id={id}
        className="dl-input pv-picker-select"
        value={customerId === undefined ? '' : String(customerId)}
        onChange={(value) => onPick(value === '' ? undefined : Number(value))}
        options={options}
        placeholder="Choose a customer"
        searchable
        searchPlaceholder="Search customers…"
        emptyText="No customer has Programmable Voice"
        loading={isLoading}
        align="end"
      />
    </div>
  );
}

interface PvFrameProps {
  onPickCustomer: (customerId: number | undefined) => void;
  children: ReactNode;
}

export function PvFrame({ onPickCustomer, children }: PvFrameProps) {
  const { customerId, picksCustomer } = usePvScope();
  const link = usePvLink();

  return (
    <div className="dl-scope pv-scope">
      <div className="dl-shell pv-shell">
        <header className="dl-header">
          <div className="dl-header-id">
            <nav className="dl-crumb" aria-label="Breadcrumb">
              <span>Products</span>
              <span className="dl-crumb-sep" aria-hidden="true">
                /
              </span>
              <span>Programmable Voice</span>
            </nav>
            <h1 className="dl-title">Programmable Voice</h1>
            <p className="dl-sub">
              Phone calls you control: with a flow you build here, or with your own software. This is where you set
              up numbers and flows, and see every step of every call.
            </p>
          </div>
          {picksCustomer && <CustomerPicker customerId={customerId} onPick={onPickCustomer} />}
        </header>

        {customerId !== undefined && (
          <nav className="dl-tabs pv-tabs" aria-label="Programmable Voice sections">
            {TABS.map((tab) => (
              <NavLink
                key={tab.path}
                to={link(tab.path)}
                end={tab.end}
                className={({ isActive }) => `dl-tab${isActive ? ' dl-tab-active' : ''}`}
              >
                {tab.label}
              </NavLink>
            ))}
          </nav>
        )}

        {children}
      </div>
    </div>
  );
}
