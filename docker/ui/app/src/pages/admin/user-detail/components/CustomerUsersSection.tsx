/**
 * CustomerUsersSection — on a customer's page: the people who can sign in to
 * this customer's account, and Add user with this customer already chosen.
 */

import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Plus } from 'lucide-react';
import { GlassPanel } from '../../../../components/glass/GlassCard';
import { Button } from '../../../../components/ui/Button';
import type { Customer } from '../../../../types/customer';
import { useUsers } from '../hooks';
import { AddUserModal } from './AddUserModal';
import { EmptyState, ErrorState, LoadingState } from './states';
import { UsersTable } from './UsersTable';
import '../../../../styles/users.css';

export function CustomerUsersSection({ customer }: { customer: Customer }) {
  const { data, isLoading, isError, refetch } = useUsers(customer.id);
  const [adding, setAdding] = useState(false);
  const users = data ?? [];

  return (
    <GlassPanel padding="22px 26px">
      <div className="usr-head">
        <h3 className="usr-head-title">Users</h3>
        {data && (
          <span className="usr-count">
            {users.length} {users.length === 1 ? 'person' : 'people'} can sign in to this account
          </span>
        )}
        <div className="usr-head-end">
          <Link to="/admin/customers/users" className="usr-link" style={{ fontSize: '0.78rem' }}>
            All users
          </Link>
          <Button size="sm" icon={<Plus size={14} strokeWidth={2.4} aria-hidden="true" />} onClick={() => setAdding(true)}>
            Add user
          </Button>
        </div>
      </div>

      {isLoading ? (
        <LoadingState label="Loading users…" />
      ) : isError ? (
        <ErrorState message="This customer’s users did not load." onRetry={() => void refetch()} />
      ) : users.length === 0 ? (
        <EmptyState>
          <span>No one can sign in to {customer.name} yet. Choose Add user to give someone a login.</span>
        </EmptyState>
      ) : (
        <UsersTable users={users} caption={`Users of ${customer.name}`} showCustomer={false} />
      )}

      {adding && (
        <AddUserModal presetCustomer={{ id: customer.id, name: customer.name }} onClose={() => setAdding(false)} />
      )}
    </GlassPanel>
  );
}
