/**
 * UsersTable — one row per user: name (the link to the user's page), email,
 * who they are, customer, status and last sign-in. A platform administrator's
 * customer is their home customer and is always marked "home".
 */

import { Link } from 'react-router-dom';
import type { PortalUser } from '../../../../types/auth';
import { useAuth } from '../../../../contexts/useAuth';
import { fmtRelativeTime } from '../format';
import { customerLabel, homeLabel } from '../labels';
import { RoleTag, StatusTag } from './states';

interface UsersTableProps {
  users: PortalUser[];
  /** Table caption for assistive technology. */
  caption: string;
  /** Hidden on a customer's own page, where every row is that customer. */
  showCustomer?: boolean;
}

export function UsersTable({ users, caption, showCustomer = true }: UsersTableProps) {
  const { user: me } = useAuth();

  return (
    <div className="usr-table-wrap">
      <table className="usr-table">
        <caption className="usr-sr">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Name</th>
            <th scope="col">Email</th>
            <th scope="col">Who they are</th>
            {showCustomer && <th scope="col">Customer</th>}
            <th scope="col">Status</th>
            <th scope="col">Last sign-in</th>
          </tr>
        </thead>
        <tbody>
          {users.map((u) => {
            const home = homeLabel(u);
            return (
              <tr key={u.id}>
                <td>
                  <Link to={`/admin/customers/users/${u.id}`} className="usr-link">
                    {u.name}
                  </Link>
                  {me?.id === u.id && <span className="usr-tag usr-you">You</span>}
                </td>
                <td className="usr-cell-dim">
                  <span className="usr-cell-clip" style={{ display: 'block' }} title={u.email}>
                    {u.email}
                  </span>
                </td>
                <td className="usr-nowrap">
                  <RoleTag role={u.role} />
                  {!showCustomer && home !== null && <span className="usr-home"> · {home}</span>}
                </td>
                {showCustomer && (
                  <td className="usr-cell-dim">
                    {u.customer_id !== null ? (
                      <span className="usr-cell-clip" style={{ display: 'block' }}>
                        {u.role === 'admin' && 'home: '}
                        <Link to={`/admin/customers/${u.customer_id}`} className="usr-link">
                          {customerLabel(u)}
                        </Link>
                      </span>
                    ) : (
                      'None'
                    )}
                  </td>
                )}
                <td className="usr-nowrap">
                  <StatusTag status={u.status} />
                </td>
                <td className="usr-cell-dim usr-nowrap">{fmtRelativeTime(u.last_login)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
