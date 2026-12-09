/**
 * EditUserModal — change a user's name, email and who they are (kind of
 * user and customer). Only what changed is sent. The kind is locked, with
 * the reason shown, on the administrator's own account and on the last
 * active platform administrator.
 *
 * One customer value serves both kinds: for a customer user it is their
 * customer (required), for a platform administrator their home customer
 * (optional). Changing the kind keeps it on screen, so a customer user made
 * an administrator keeps their customer as the home unless it is cleared.
 */

import { useId, useRef, useState, type FormEvent } from 'react';
import { updateUser } from '../../../../api/auth';
import { Button } from '../../../../components/ui/Button';
import { Modal } from '../../../../components/ui/Modal';
import { useToast } from '../../../../components/ui/useToast';
import { useAuth } from '../../../../contexts/useAuth';
import type { PortalUser, UserRole, UserUpdate } from '../../../../types/auth';
import { formFailure, type FormFailure } from '../errors';
import { useDialogFocus, useRefreshUsers } from '../hooks';
import { EMAIL_MAX, NAME_MAX, checkCustomer, checkEmail, checkName } from '../rules';
import type { FieldErrors, UserField } from '../types';
import { CustomerField, FormError, TextField, WhoField } from './fields';
import '../../../../styles/users.css';

type EditField = Exclude<UserField, 'password'>;

const FIELD_ORDER: readonly EditField[] = ['name', 'email', 'role', 'customer_id'];
const NO_FAILURE: FormFailure = { fields: {}, form: null };

interface EditUserModalProps {
  user: PortalUser;
  /** Why this account's kind cannot be changed; null when it can. */
  lockedReason: string | null;
  onClose: () => void;
}

export function EditUserModal({ user, lockedReason, onClose }: EditUserModalProps) {
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const refreshUsers = useRefreshUsers();
  const { toastOk } = useToast();
  const { user: me } = useAuth();
  const [name, setName] = useState(user.name);
  const [email, setEmail] = useState(user.email);
  const [role, setRole] = useState<UserRole>(user.role);
  const [customerId, setCustomerId] = useState<number | null>(user.customer_id);
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<FormFailure>(NO_FAILURE);
  useDialogFocus(contentRef);

  const fieldId: Record<EditField, string> = {
    name: `${id}-name`,
    email: `${id}-email`,
    role: `${id}-who-${role}`,
    customer_id: `${id}-customer`,
  };

  function check(): FieldErrors {
    const found: FieldErrors = {};
    const problems: [EditField, string | null][] = [
      ['name', checkName(name)],
      ['email', checkEmail(email)],
      ['customer_id', checkCustomer(role, customerId)],
    ];
    for (const [field, problem] of problems) if (problem) found[field] = problem;
    return found;
  }

  const errors: FieldErrors = { ...failure.fields, ...(tried ? check() : {}) };

  function focusFirst(found: FieldErrors): void {
    const first = FIELD_ORDER.find((field) => found[field]);
    if (first) document.getElementById(fieldId[first])?.focus();
  }

  function edited(field: EditField): void {
    if (failure.fields[field] || failure.form) setFailure(NO_FAILURE);
  }

  /** Only what differs from the saved user. `customer_id: null` = an administrator with no home customer. */
  function changes(): UserUpdate {
    const update: UserUpdate = {};
    if (name.trim() !== user.name) update.name = name.trim();
    if (email.trim().toLowerCase() !== user.email.toLowerCase()) update.email = email.trim().toLowerCase();
    if (role !== user.role) update.role = role;
    if (customerId !== user.customer_id) update.customer_id = customerId;
    return update;
  }

  async function submit(e: FormEvent): Promise<void> {
    e.preventDefault();
    if (saving) return;
    setTried(true);
    const found = check();
    if (Object.keys(found).length > 0) {
      focusFirst(found);
      return;
    }
    const update = changes();
    if (Object.keys(update).length === 0) {
      onClose();
      return;
    }
    setSaving(true);
    setFailure(NO_FAILURE);
    try {
      const saved = await updateUser(user.id, update);
      refreshUsers();
      // The session in use was issued for the previous home customer.
      const ownHomeChanged = saved.id === me?.id && update.customer_id !== undefined;
      toastOk(
        ownHomeChanged
          ? 'Saved. Sign out and sign in again for your new home customer to take effect.'
          : `Saved the changes to ${saved.name}.`,
      );
      onClose();
    } catch (err) {
      const next = formFailure(err, FIELD_ORDER);
      setFailure(next);
      focusFirst(next.fields);
      setSaving(false);
    }
  }

  const formId = `${id}-form`;
  const close = (): void => {
    if (!saving) onClose();
  };

  return (
    <Modal
      open
      onClose={close}
      title={`Edit ${user.name}`}
      maxWidth="max-w-xl"
      footer={
        <>
          <Button variant="ghost" onClick={close} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" form={formId} loading={saving}>
            Save changes
          </Button>
        </>
      }
    >
      <div ref={contentRef}>
        <form id={formId} className="usr-fields" noValidate onSubmit={(e) => void submit(e)}>
          <TextField
            id={fieldId.name}
            label="Name"
            value={name}
            maxLength={NAME_MAX}
            autoComplete="off"
            autoFocus
            error={errors.name}
            onChange={(v) => {
              setName(v);
              edited('name');
            }}
          />
          <TextField
            id={fieldId.email}
            label="Email"
            type="email"
            value={email}
            maxLength={EMAIL_MAX}
            autoComplete="off"
            help="They sign in with this address."
            error={errors.email}
            onChange={(v) => {
              setEmail(v);
              edited('email');
            }}
          />
          <WhoField
            id={`${id}-who`}
            value={role}
            error={errors.role}
            lockedReason={lockedReason}
            onChange={(v) => {
              setRole(v);
              edited('role');
            }}
          />
          <CustomerField
            home={role === 'admin'}
            id={fieldId.customer_id}
            value={customerId}
            error={errors.customer_id}
            onChange={(v) => {
              setCustomerId(v);
              edited('customer_id');
            }}
          />
          <FormError message={failure.form} />
        </form>
      </div>
    </Modal>
  );
}
