/**
 * The form controls of the Add user / Edit user / Set password dialogs.
 * Every control has a visible label; an error is tied to its control
 * (`aria-describedby` + `aria-invalid`) and announced (`role="alert"`).
 */

import { useState, type HTMLInputAutoCompleteAttribute, type ReactNode } from 'react';
import { Button } from '../../../../components/ui/Button';
import { Select, type SelectOption } from '../../../../components/ui/Select';
import { useCustomerOptions } from '../../../../components/useCustomerOptions';
import type { UserRole } from '../../../../types/auth';
import { ADMIN_WARNING, HOME_CUSTOMER_HELP, ROLE_CHOICES } from '../labels';
import { PASSWORD_MAX, PASSWORD_MIN, generatePassword } from '../rules';
import { useCopy } from '../hooks';

function describedBy(...ids: (string | false | undefined)[]): string | undefined {
  return ids.filter(Boolean).join(' ') || undefined;
}

interface FieldErrorProps {
  id: string;
  message: string | undefined;
}

function FieldError({ id, message }: FieldErrorProps) {
  if (!message) return null;
  return (
    <p id={id} className="usr-error" role="alert">
      {message}
    </p>
  );
}

interface TextFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
  help?: string;
  type?: 'text' | 'email';
  autoComplete?: HTMLInputAutoCompleteAttribute;
  maxLength?: number;
  /** The control that takes focus when its dialog opens. */
  autoFocus?: boolean;
}

export function TextField({ id, label, value, onChange, error, help, type = 'text', autoComplete, maxLength, autoFocus }: TextFieldProps) {
  return (
    <div className="usr-field">
      <label className="usr-label" htmlFor={id}>
        {label}
      </label>
      <input
        id={id}
        className="usr-input"
        type={type}
        value={value}
        maxLength={maxLength}
        autoComplete={autoComplete}
        spellCheck={false}
        required
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(help && `${id}-help`, error && `${id}-error`)}
        data-autofocus={autoFocus || undefined}
        onChange={(e) => onChange(e.target.value)}
      />
      {help && (
        <p id={`${id}-help`} className="usr-help">
          {help}
        </p>
      )}
      <FieldError id={`${id}-error`} message={error} />
    </div>
  );
}

interface WhoFieldProps {
  /** Id prefix; each radio is `${id}-${role}`. */
  id: string;
  value: UserRole;
  onChange: (role: UserRole) => void;
  error?: string;
  /** Why the choice cannot be changed (own account, last administrator). */
  lockedReason?: string | null;
}

export function WhoField({ id, value, onChange, error, lockedReason }: WhoFieldProps) {
  const locked = Boolean(lockedReason);
  return (
    <fieldset className="usr-field" aria-describedby={describedBy(locked && `${id}-locked`, error && `${id}-error`)}>
      <legend className="usr-label">Who they are</legend>
      <div className="usr-who">
        {ROLE_CHOICES.map((choice) => (
          <label key={choice.role} className="usr-who-option">
            <input
              type="radio"
              id={`${id}-${choice.role}`}
              name={id}
              value={choice.role}
              checked={value === choice.role}
              disabled={locked}
              aria-describedby={`${id}-${choice.role}-meaning`}
              onChange={() => onChange(choice.role)}
            />
            <span>
              <span className="usr-who-name">{choice.label}</span>
              <span id={`${id}-${choice.role}-meaning`} className="usr-who-meaning">
                {choice.meaning}
              </span>
            </span>
          </label>
        ))}
      </div>
      {locked && (
        <p id={`${id}-locked`} className="usr-help">
          {lockedReason}
        </p>
      )}
      <FieldError id={`${id}-error`} message={error} />
      {value === 'admin' && !locked && (
        <div className="usr-note usr-note--warn" role="status" style={{ marginTop: 10 }}>
          {ADMIN_WARNING}
        </div>
      )}
    </fieldset>
  );
}

/** The Select value that stands for "no home customer". */
const NO_HOME = 'none';

interface CustomerFieldProps {
  id: string;
  value: number | null;
  /** null only from the home picker ("No home customer"). */
  onChange: (customerId: number | null) => void;
  error?: string;
  /**
   * The optional home customer of a platform administrator. Without it, the
   * field is the required customer of a customer user.
   */
  home?: boolean;
}

export function CustomerField({ id, value, onChange, error, home = false }: CustomerFieldProps) {
  const { customers, isLoading, isError } = useCustomerOptions(true);
  const customerOptions: SelectOption[] = customers.map((c) => ({
    value: String(c.id),
    label: c.name,
    hint: c.status === 'active' ? undefined : c.status,
  }));
  const options: SelectOption[] = home
    ? [{ value: NO_HOME, label: 'No home customer', pinned: true, divider: customerOptions.length > 0 }, ...customerOptions]
    : customerOptions;
  const none = !isLoading && !isError && customers.length === 0;

  let help: ReactNode = home ? HOME_CUSTOMER_HELP : 'They will see and work in this customer’s account only.';
  if (isError) help = 'The customer list did not load. Close this and try again.';
  else if (none && !home) help = 'There are no customers yet. Add a customer first, or make this person a platform administrator.';

  return (
    <div className="usr-field">
      <label className="usr-label" htmlFor={id}>
        {home ? 'Home customer' : 'Customer'}
      </label>
      <Select
        id={id}
        className="ui-select-default usr-select"
        value={value === null ? (home ? NO_HOME : '') : String(value)}
        onChange={(next) => onChange(next === NO_HOME ? null : Number(next))}
        options={options}
        placeholder={isLoading ? 'Loading customers…' : 'Choose a customer…'}
        searchPlaceholder="Search customers…"
        emptyText="No customers match"
        loading={isLoading}
        invalid={Boolean(error)}
        required={!home}
        aria-describedby={describedBy(`${id}-help`, error && `${id}-error`)}
      />
      <p id={`${id}-help`} className="usr-help">
        {help}
      </p>
      <FieldError id={`${id}-error`} message={error} />
    </div>
  );
}

interface PasswordFieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  error?: string;
  autoFocus?: boolean;
}

/** A password to hand to someone else: type one, or Generate a strong one; show / hide; copy. */
export function PasswordField({ id, label, value, onChange, error, autoFocus }: PasswordFieldProps) {
  const [visible, setVisible] = useState(false);
  const [announcement, setAnnouncement] = useState('');
  const { state: copyState, copy } = useCopy();

  function generate(): void {
    onChange(generatePassword());
    setVisible(true);
    setAnnouncement('A strong password was generated and is showing.');
  }

  return (
    <div className="usr-field">
      <label className="usr-label" htmlFor={id}>
        {label}
      </label>
      <div className="usr-password-row">
        <input
          id={id}
          className="usr-input usr-input--secret"
          type={visible ? 'text' : 'password'}
          value={value}
          maxLength={PASSWORD_MAX}
          autoComplete="new-password"
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          required
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(`${id}-help`, error && `${id}-error`)}
          data-autofocus={autoFocus || undefined}
          onChange={(e) => onChange(e.target.value)}
        />
        <Button variant="primary" size="sm" onClick={generate}>
          Generate
        </Button>
        <Button variant="ghost" size="sm" aria-pressed={visible} aria-controls={id} onClick={() => setVisible((v) => !v)}>
          {visible ? 'Hide' : 'Show'}
        </Button>
        <Button variant="ghost" size="sm" disabled={!value} onClick={() => copy(value)}>
          {copyState === 'copied' ? 'Copied' : 'Copy'}
        </Button>
      </div>
      <p id={`${id}-help`} className="usr-help">
        Generate makes a strong one for you. Or type your own: {PASSWORD_MIN} to {PASSWORD_MAX} characters.
      </p>
      <FieldError id={`${id}-error`} message={error} />
      <span className="usr-sr" role="status">
        {copyState === 'copied' && 'Password copied.'}
        {copyState === 'failed' && 'Could not copy. Choose Show, then select the password and copy it.'}
        {copyState === 'idle' && announcement}
      </span>
      {copyState === 'failed' && (
        <p className="usr-error">Could not copy. Choose Show, then select the password and copy it.</p>
      )}
    </div>
  );
}

/** The message for an error that belongs to no single field. */
export function FormError({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <div className="usr-note usr-note--danger" role="alert">
      {message}
    </div>
  );
}
