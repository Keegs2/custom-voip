/**
 * UserDetailPage — the Users tab of Customer Management, the one place for
 * portal users (docs/PORTAL_USERS_CONTRACT.md). THIN page:
 *
 *   /admin/customers/users           every user, search, filters, Add user
 *   /admin/customers/users/:userId   one user and the actions on the account
 *
 * Data, rules and the dialogs live in the co-located `user-detail/` folder.
 */

import { useParams } from 'react-router-dom';
import { GlassPanel } from '../../components/glass/GlassCard';
import { UsersPanel } from './user-detail/components/UsersPanel';
import { UserDetailView } from './user-detail/components/UserDetailView';
import { BackLink, ErrorState } from './user-detail/components/states';
import '../../styles/users.css';

export function UserDetailPage() {
  const { userId: userIdParam } = useParams<{ userId: string }>();

  if (userIdParam === undefined) return <UsersPanel />;

  const userId = /^\d+$/.test(userIdParam) ? Number(userIdParam) : null;

  return (
    <div className="usr-stack">
      <div>
        <BackLink to="/admin/customers/users" label="All users" />
      </div>
      {userId === null ? (
        <GlassPanel padding="18px">
          <ErrorState message="This user does not exist." />
        </GlassPanel>
      ) : (
        <UserDetailView key={userId} userId={userId} />
      )}
    </div>
  );
}
