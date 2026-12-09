/**
 * CustomerUsersSection — on a customer's page: the people who can sign in to
 * this customer's account, the platform administrators whose home customer
 * it is, and Add user with this customer already chosen.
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
  const homeAdmins = users.filter((u) => u.role === 'admin').length;
  const members = users.length - homeAdmins;

  return (
    <GlassPanel padding="22px 26px">
      <div className="usr-head">
        <h3 className="usr-head-title">Users</h3>
        {data && (
          <span className="usr-count">
            {members} {members === 1 ? 'person' : 'people'} can sign in to this account
            {homeAdmins > 0 &&
              `, and ${homeAdmins} platform ${homeAdmins === 1 ? 'administrator has' : 'administrators have'} it as home`}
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
