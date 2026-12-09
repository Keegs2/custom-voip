/**
 * SetPasswordModal — an administrator sets a new password for a user, then
 * sees it once to pass on (the same behaviour as Add user).
 */

import { useId, useRef, useState, type FormEvent } from 'react';
import { updateUser } from '../../../../api/auth';
import { Button } from '../../../../components/ui/Button';
import { Modal } from '../../../../components/ui/Modal';
import type { PortalUser } from '../../../../types/auth';
import { formFailure, type FormFailure } from '../errors';
import { useDialogFocus, useIssuedPassword } from '../hooks';
import { checkPassword } from '../rules';
import { FormError, PasswordField } from './fields';
import { PasswordIssued } from './PasswordIssued';
import '../../../../styles/users.css';

const NO_FAILURE: FormFailure = { fields: {}, form: null };

interface SetPasswordModalProps {
  user: PortalUser;
  onClose: () => void;
}

export function SetPasswordModal({ user, onClose }: SetPasswordModalProps) {
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const [password, setPassword] = useState('');
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<FormFailure>(NO_FAILURE);
  const { issued, closeWarned, issue, markCopied, requestClose } = useIssuedPassword(onClose, saving);
  useDialogFocus(contentRef);

  const passwordId = `${id}-password`;
  const formId = `${id}-form`;
  const error = (tried ? checkPassword(password) : null) ?? failure.fields.password;

  async function submit(e: FormEvent): Promise<void> {
    e.preventDefault();
    if (saving) return;
    setTried(true);
    if (checkPassword(password)) {
      document.getElementById(passwordId)?.focus();
      return;
    }
    setSaving(true);
    setFailure(NO_FAILURE);
    try {
      await updateUser(user.id, { password });
      issue({ name: user.name, email: user.email, password });
      setPassword('');
    } catch (err) {
      const next = formFailure(err, ['password']);
      setFailure(next);
      if (next.fields.password) document.getElementById(passwordId)?.focus();
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      onClose={requestClose}
      title={issued ? 'New password set' : `Set a new password for ${user.name}`}
      maxWidth="max-w-xl"
      footer={
        issued ? (
          <Button onClick={requestClose}>Done</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={requestClose} disabled={saving}>
              Cancel
            </Button>
            <Button type="submit" form={formId} loading={saving}>
              Set password
            </Button>
          </>
        )
      }
    >
      <div ref={contentRef}>
        {issued ? (
          <PasswordIssued
            issued={issued}
            summary={
              <>
                The password for <strong>{issued.name}</strong> was changed. Their old password no longer works.
              </>
            }
            closeWarned={closeWarned}
            onCopied={markCopied}
          />
        ) : (
          <form id={formId} className="usr-fields" noValidate onSubmit={(e) => void submit(e)}>
            <p className="usr-text">
              {user.name} ({user.email}) will sign in with the new password from now on.
            </p>
            <PasswordField
              id={passwordId}
              label="New password"
              value={password}
              error={error}
              autoFocus
              onChange={(v) => {
                setPassword(v);
                if (failure.fields.password || failure.form) setFailure(NO_FAILURE);
              }}
            />
            <FormError message={failure.form} />
          </form>
        )}
      </div>
    </Modal>
  );
}
