/**
 * UserDetailView — one user: who they are, and what an administrator can do
 * with the account (edit, set a new password, disable / re-enable, delete).
 * The actions that are not allowed on the administrator's own account or on
 * the last active platform administrator are disabled with the reason shown;
 * the server still refuses them (409), and that answer is shown too. A user
 * other records refer to cannot be deleted (409 `user_in_use`): the dialog
 * shows the server's sentence and offers Disable instead.
 */

import { useId, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { GlassPanel } from '../../../../components/glass/GlassCard';
import { Button } from '../../../../components/ui/Button';
import { useToast } from '../../../../components/ui/useToast';
import { ApiError } from '../../../../api/client';
import { actionFailure, isUserInUse } from '../errors';
import { fmtDate, fmtRelativeTime } from '../format';
import { useUser, useUserActions, useUserGuards, useUsers } from '../hooks';
import { ROLE_CHOICES, customerLabel, homeLabel } from '../labels';
import { ConfirmModal } from './ConfirmModal';
import { EditUserModal } from './EditUserModal';
import { SetPasswordModal } from './SetPasswordModal';
import { ErrorState, LoadingState, RoleTag, StatusTag } from './states';
import '../../../../styles/users.css';

type Dialog = 'edit' | 'password' | 'disable' | 'delete' | null;

const USERS_PATH = '/admin/customers/users';

export function UserDetailView({ userId }: { userId: number }) {
  const lockedId = useId();
  const navigate = useNavigate();
  const { toastOk, toastErr } = useToast();
  const { data: user, isLoading, error, refetch } = useUser(userId);
  const { data: allUsers } = useUsers();
  const { isSelf, lockedReason } = useUserGuards(user, allUsers);
  const { setStatus, remove } = useUserActions(userId);
  const [dialog, setDialog] = useState<Dialog>(null);

  function closeDialog(): void {
    setDialog(null);
    setStatus.reset();
    remove.reset();
  }

  if (isLoading) {
    return (
      <GlassPanel padding="18px">
        <LoadingState label="Loading user…" />
      </GlassPanel>
    );
  }
  if (!user) {
    const gone = error instanceof ApiError && error.status === 404;
    return (
      <GlassPanel padding="18px">
        <ErrorState
          message={gone ? 'This user does not exist. They may have been deleted.' : 'This user did not load.'}
          onRetry={gone ? undefined : () => void refetch()}
        />
      </GlassPanel>
    );
  }

  const active = user.status === 'active';
  const locked = lockedReason !== null;
  const meaning = ROLE_CHOICES.find((choice) => choice.role === user.role)?.meaning;
  const isPlatformAdmin = user.role === 'admin';
  const home = homeLabel(user);

  function enable(): void {
    setStatus.mutate('active', {
      onSuccess: (saved) => toastOk(`${saved.name} can sign in again.`),
      onError: (err) => toastErr(actionFailure(err)),
    });
  }

  function disable(): void {
    setStatus.mutate('disabled', {
      onSuccess: (saved) => {
        closeDialog();
        toastOk(`${saved.name} can no longer sign in.`);
      },
    });
  }

  function deleteNow(name: string): void {
    remove.mutate(undefined, {
      onSuccess: () => {
        toastOk(`${name} was deleted.`);
        navigate(USERS_PATH, { replace: true });
      },
    });
  }

  return (
    <div className="usr-stack">
      <GlassPanel padding="22px 26px">
        <div className="usr-identity">
          <h2>{user.name}</h2>
          <RoleTag role={user.role} />
          {home !== null && <span className="usr-home">· {home}</span>}
          <StatusTag status={user.status} />
          {isSelf && <span className="usr-tag">You</span>}
        </div>
        <p className="usr-identity-email">{user.email}</p>

        <dl className="usr-facts">
          <div>
            <dt>Who they are</dt>
            <dd>{meaning}</dd>
          </div>
          <div>
            <dt>{isPlatformAdmin ? 'Home customer' : 'Customer'}</dt>
            <dd>
              {user.customer_id !== null ? (
                <>
                  <Link to={`/admin/customers/${user.customer_id}`} className="usr-link">
                    {customerLabel(user)}
                  </Link>
                  {isPlatformAdmin &&
                    '. Their softphone, chat and meetings are in this customer’s account. They still see and change every customer.'}
                </>
              ) : (
                'None. Choose Edit to give this administrator a softphone, chat and meetings in a customer’s account.'
              )}
            </dd>
          </div>
          <div>
            <dt>Last sign-in</dt>
            <dd>{fmtRelativeTime(user.last_login)}</dd>
          </div>
          <div>
            <dt>Added</dt>
            <dd>{fmtDate(user.created_at)}</dd>
          </div>
        </dl>
      </GlassPanel>

      <GlassPanel padding="22px 26px">
        <div className="usr-head">
          <h3 className="usr-head-title">Manage this user</h3>
        </div>

        {locked && (
          <div id={lockedId} className="usr-note" style={{ marginBottom: 16 }}>
            {lockedReason}
          </div>
        )}

        <ul className="usr-actions">
          <li className="usr-action">
            <div className="usr-action-text">
              <p className="usr-action-title">Details and who they are</p>
              <p className="usr-action-help">
                Name, email, the kind of user and their customer (for a platform administrator, the home customer).
              </p>
            </div>
            <Button variant="ghost" size="sm" onClick={() => setDialog('edit')}>
              Edit
            </Button>
          </li>
          <li className="usr-action">
            <div className="usr-action-text">
              <p className="usr-action-title">Password</p>
              <p className="usr-action-help">
                Set a new password and pass it on. The current password cannot be looked up.
              </p>
            </div>
            <Button variant="ghost" size="sm" onClick={() => setDialog('password')}>
              Set a new password
            </Button>
          </li>
          <li className="usr-action">
            <div className="usr-action-text">
              <p className="usr-action-title">Sign-in</p>
              <p className="usr-action-help">
                {active
                  ? 'Disabling stops this person signing in. Nothing is deleted, and you can re-enable them at any time.'
                  : 'This person cannot sign in. Re-enable them to let them back in.'}
              </p>
            </div>
            {active ? (
              <Button
                variant="ghost"
                size="sm"
                disabled={locked}
                aria-describedby={locked ? lockedId : undefined}
                onClick={() => setDialog('disable')}
              >
                Disable sign-in
              </Button>
            ) : (
              <Button variant="success" size="sm" loading={setStatus.isPending} onClick={enable}>
                Re-enable sign-in
              </Button>
            )}
          </li>
          <li className="usr-action">
            <div className="usr-action-text">
              <p className="usr-action-title">Delete</p>
              <p className="usr-action-help">Removes the login for good. To stop access for a while, disable it instead.</p>
            </div>
            <Button
              variant="danger"
              size="sm"
              disabled={locked}
              aria-describedby={locked ? lockedId : undefined}
              onClick={() => setDialog('delete')}
            >
              Delete user
            </Button>
          </li>
        </ul>
      </GlassPanel>

      {dialog === 'edit' && <EditUserModal user={user} lockedReason={lockedReason} onClose={closeDialog} />}
      {dialog === 'password' && <SetPasswordModal user={user} onClose={closeDialog} />}
      {dialog === 'disable' && (
        <ConfirmModal
          title={`Disable sign-in for ${user.name}?`}
          confirmLabel="Disable sign-in"
          busy={setStatus.isPending}
          error={setStatus.error ? actionFailure(setStatus.error) : null}
          onConfirm={disable}
          onClose={closeDialog}
        >
          <p className="usr-text">
            <strong>{user.name}</strong> ({user.email}) will not be able to sign in until you re-enable them. Nothing is
            deleted.
          </p>
        </ConfirmModal>
      )}
      {dialog === 'delete' && (
        <ConfirmModal
          title={`Delete ${user.name}?`}
          confirmLabel={`Delete ${user.name}`}
          busy={remove.isPending}
          error={remove.error ? actionFailure(remove.error) : null}
          alternative={
            isUserInUse(remove.error) && active
              ? {
                  label: 'Disable sign-in instead',
                  onClick: () => {
                    closeDialog();
                    setDialog('disable');
                  },
                }
              : undefined
          }
          onConfirm={() => deleteNow(user.name)}
          onClose={closeDialog}
        >
          <p className="usr-text">
            This deletes the login for <strong>{user.name}</strong> ({user.email}). They will not be able to sign in,
            and <strong>this cannot be undone</strong>.
          </p>
          {user.role === 'admin' && (
            <div className="usr-note usr-note--warn">This person is a platform administrator.</div>
          )}
        </ConfirmModal>
      )}
    </div>
  );
}
