/**
 * AddUserModal — the one Add user form, opened from the Users page and from
 * a customer's page (with that customer already chosen). Two steps in one
 * dialog: the form, then the new sign-in details shown once.
 */

import { useId, useRef, useState, type FormEvent } from 'react';
import { createUser } from '../../../../api/auth';
import { Button } from '../../../../components/ui/Button';
import { Modal } from '../../../../components/ui/Modal';
import type { UserRole } from '../../../../types/auth';
import { formFailure, type FormFailure } from '../errors';
import { useDialogFocus, useIssuedPassword, useRefreshUsers } from '../hooks';
import { EMAIL_MAX, NAME_MAX, checkCustomer, checkEmail, checkName, checkPassword } from '../rules';
import type { FieldErrors, PresetCustomer, UserField } from '../types';
import { CustomerField, FormError, PasswordField, TextField, WhoField } from './fields';
import { PasswordIssued } from './PasswordIssued';
import '../../../../styles/users.css';

const FIELD_ORDER: readonly UserField[] = ['name', 'email', 'role', 'customer_id', 'password'];
const NO_FAILURE: FormFailure = { fields: {}, form: null };

interface AddUserModalProps {
  /** Set when the form is opened from a customer's page. */
  presetCustomer?: PresetCustomer;
  onClose: () => void;
}

export function AddUserModal({ presetCustomer, onClose }: AddUserModalProps) {
  const id = useId();
  const contentRef = useRef<HTMLDivElement>(null);
  const refreshUsers = useRefreshUsers();
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<UserRole>('user');
  const [customerId, setCustomerId] = useState<number | null>(presetCustomer?.id ?? null);
  // A platform administrator's optional home customer. Kept apart from the
  // customer of a customer user, so a customer picked for one kind is never
  // carried over to the other unseen.
  const [homeCustomerId, setHomeCustomerId] = useState<number | null>(presetCustomer?.id ?? null);
  const [password, setPassword] = useState('');
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<FormFailure>(NO_FAILURE);
  const { issued, closeWarned, issue, markCopied, requestClose } = useIssuedPassword(onClose, saving);
  useDialogFocus(contentRef);

  const fieldId: Record<UserField, string> = {
    name: `${id}-name`,
    email: `${id}-email`,
    role: `${id}-who-${role}`,
    customer_id: `${id}-customer`,
    password: `${id}-password`,
  };

  function check(): FieldErrors {
    const found: FieldErrors = {};
    const problems: [UserField, string | null][] = [
      ['name', checkName(name)],
      ['email', checkEmail(email)],
      ['customer_id', checkCustomer(role, customerId)],
      ['password', checkPassword(password)],
    ];
    for (const [field, problem] of problems) if (problem) found[field] = problem;
    return found;
  }

  // What the form shows: its own checks once Add user was pressed, else the server's answer.
  const errors: FieldErrors = { ...failure.fields, ...(tried ? check() : {}) };

  function focusFirst(found: FieldErrors): void {
    const first = FIELD_ORDER.find((field) => found[field]);
    if (first) document.getElementById(fieldId[first])?.focus();
  }

  /** A field the person is editing no longer shows the server's complaint about it. */
  function edited(field: UserField): void {
    if (failure.fields[field] || failure.form) setFailure(NO_FAILURE);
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
    setSaving(true);
    setFailure(NO_FAILURE);
    try {
      const created = await createUser({
        name: name.trim(),
        email: email.trim().toLowerCase(),
        password,
        role,
        customer_id: role === 'admin' ? homeCustomerId : customerId,
      });
      refreshUsers();
      issue({ name: created.name, email: created.email, password });
      setPassword('');
    } catch (err) {
      const next = formFailure(err, FIELD_ORDER);
      setFailure(next);
      focusFirst(next.fields);
    } finally {
      setSaving(false);
    }
  }

  const formId = `${id}-form`;

  return (
    <Modal
      open
      onClose={requestClose}
      title={issued ? 'User added' : 'Add user'}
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
              {role === 'admin' ? 'Add administrator' : 'Add user'}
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
                <strong>{issued.name}</strong> can now sign in with these details.
              </>
            }
            closeWarned={closeWarned}
            onCopied={markCopied}
          />
        ) : (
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
              onChange={(v) => {
                setRole(v);
                edited('role');
              }}
            />
            {role === 'admin' ? (
              <CustomerField
                home
                id={fieldId.customer_id}
                value={homeCustomerId}
                error={errors.customer_id}
                onChange={(v) => {
                  setHomeCustomerId(v);
                  edited('customer_id');
                }}
              />
            ) : (
              <CustomerField
                id={fieldId.customer_id}
                value={customerId}
                error={errors.customer_id}
                onChange={(v) => {
                  setCustomerId(v);
                  edited('customer_id');
                }}
              />
            )}
            <PasswordField
              id={fieldId.password}
              label="Starting password"
              value={password}
              error={errors.password}
              onChange={(v) => {
                setPassword(v);
                edited('password');
              }}
            />
            <FormError message={failure.form} />
          </form>
        )}
      </div>
    </Modal>
  );
}
