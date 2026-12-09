/**
 * UsersPanel — the Users page: every user, search by name or email, filters
 * for who they are and for the customer, and Add user.
 */

import { useId, useMemo, useState } from 'react';
import { Plus } from 'lucide-react';
import { GlassPanel } from '../../../../components/glass/GlassCard';
import { Button } from '../../../../components/ui/Button';
import { Select, type SelectOption } from '../../../../components/ui/Select';
import type { PortalUser } from '../../../../types/auth';
import { useUsers } from '../hooks';
import { ROLE_CHOICES } from '../labels';
import type { CustomerFilter, RoleFilter } from '../types';
import { AddUserModal } from './AddUserModal';
import { EmptyState, ErrorState, LoadingState } from './states';
import { UsersTable } from './UsersTable';
import '../../../../styles/users.css';

const ROLE_OPTIONS: readonly SelectOption<RoleFilter>[] = [
  { value: 'all', label: 'Everyone' },
  ...ROLE_CHOICES.map((choice) => ({ value: choice.role, label: `${choice.label}s` })),
];

/**
 * "All customers", "Platform administrators" (every administrator, with or
 * without a home customer), then each customer that has users or is an
 * administrator's home.
 */
function customerOptions(users: PortalUser[]): SelectOption<CustomerFilter>[] {
  const names = new Map<number, string>();
  for (const u of users) {
    if (u.customer_id !== null) names.set(u.customer_id, u.customer_name ?? `Customer ${u.customer_id}`);
  }
  const customers = [...names.entries()]
    .sort((a, b) => a[1].localeCompare(b[1]))
    .map(([id, name]): SelectOption<CustomerFilter> => ({ value: `${id}`, label: name }));
  return [
    { value: 'all', label: 'All customers', pinned: true },
    { value: 'admins', label: 'Platform administrators', pinned: true, divider: customers.length > 0 },
    ...customers,
  ];
}

function matches(u: PortalUser, term: string, role: RoleFilter, customer: CustomerFilter): boolean {
  if (role !== 'all' && u.role !== role) return false;
  if (customer === 'admins' && u.role !== 'admin') return false;
  if (customer !== 'all' && customer !== 'admins' && String(u.customer_id) !== customer) return false;
  return term === '' || u.name.toLowerCase().includes(term) || u.email.toLowerCase().includes(term);
}

export function UsersPanel() {
  const id = useId();
  const { data, isLoading, isError, refetch } = useUsers();
  const [search, setSearch] = useState('');
  const [role, setRole] = useState<RoleFilter>('all');
  const [customer, setCustomer] = useState<CustomerFilter>('all');
  const [adding, setAdding] = useState(false);

  const users = useMemo(() => data ?? [], [data]);
  const customers = useMemo(() => customerOptions(users), [users]);
  const term = search.trim().toLowerCase();
  const shown = useMemo(
    () => users.filter((u) => matches(u, term, role, customer)),
    [users, term, role, customer],
  );
  const filtered = term !== '' || role !== 'all' || customer !== 'all';

  function clearFilters(): void {
    setSearch('');
    setRole('all');
    setCustomer('all');
  }

  return (
    <div className="usr-stack">
      <GlassPanel padding="16px 18px">
        <div className="usr-toolbar">
          <div className="usr-field usr-toolbar-grow">
            <label className="usr-label" htmlFor={`${id}-search`}>
              Search
            </label>
            <input
              id={`${id}-search`}
              className="usr-input"
              type="search"
              value={search}
              placeholder="Name or email"
              autoComplete="off"
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <div className="usr-field">
            <label className="usr-label" htmlFor={`${id}-role`}>
              Who they are
            </label>
            <Select id={`${id}-role`} value={role} onChange={setRole} options={ROLE_OPTIONS} />
          </div>
          <div className="usr-field">
            <label className="usr-label" htmlFor={`${id}-customer`}>
              Customer
            </label>
            <Select
              id={`${id}-customer`}
              value={customer}
              onChange={setCustomer}
              options={customers}
              searchPlaceholder="Search customers…"
            />
          </div>
          <div className="usr-toolbar-end">
            {data && (
              <span className="usr-count" role="status">
                {filtered ? `${shown.length} of ${users.length}` : users.length} {users.length === 1 ? 'user' : 'users'}
              </span>
            )}
            <Button icon={<Plus size={15} strokeWidth={2.4} aria-hidden="true" />} onClick={() => setAdding(true)}>
              Add user
            </Button>
          </div>
        </div>
      </GlassPanel>

      <GlassPanel padding="18px">
        {isLoading ? (
          <LoadingState label="Loading users…" />
        ) : isError ? (
          <ErrorState message="The list of users did not load." onRetry={() => void refetch()} />
        ) : shown.length === 0 ? (
          <EmptyState>
            {filtered ? (
              <>
                <span>No users match this search and these filters.</span>
                <Button variant="ghost" size="sm" onClick={clearFilters}>
                  Clear search and filters
                </Button>
              </>
            ) : (
              <span>There are no users yet. Choose Add user to create the first one.</span>
            )}
          </EmptyState>
        ) : (
          <UsersTable users={shown} caption="Users" />
        )}
      </GlassPanel>

      {adding && <AddUserModal onClose={() => setAdding(false)} />}
    </div>
  );
}
