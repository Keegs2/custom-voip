/**
 * Maps a failed user-route call onto the form: the field at fault with the
 * server's own sentence, or a message for the whole form.
 */

import { userRouteError } from '../../../api/auth';
import type { FieldErrors, UserField } from './types';

/** Where each contract error code belongs when the server names no field. */
const FIELD_OF_CODE: Record<string, UserField> = {
  invalid_email: 'email',
  email_taken: 'email',
  invalid_name: 'name',
  weak_password: 'password',
  invalid_role: 'role',
  customer_required: 'customer_id',
  customer_not_allowed: 'customer_id',
  customer_not_found: 'customer_id',
};

const FIELDS: readonly UserField[] = ['name', 'email', 'role', 'customer_id', 'password'];

function isUserField(value: string | null): value is UserField {
  return value !== null && (FIELDS as readonly string[]).includes(value);
}

export interface FormFailure {
  fields: FieldErrors;
  /** Set when the error belongs to no field the form shows. */
  form: string | null;
}

/** `shown` = the fields this form has; an error for any other field goes to the form message. */
export function formFailure(err: unknown, shown: readonly UserField[]): FormFailure {
  const { code, field, message } = userRouteError(err);
  const target = isUserField(field) ? field : code !== null ? FIELD_OF_CODE[code] : undefined;
  if (target !== undefined && shown.includes(target)) {
    return { fields: { [target]: message }, form: null };
  }
  return { fields: {}, form: message };
}

/** The sentence for a failed action that has no form (disable, re-enable, delete). */
export function actionFailure(err: unknown): string {
  return userRouteError(err).message;
}

/** 409 `user_in_use`: other records refer to this user, so they can be disabled but not deleted. */
export function isUserInUse(err: unknown): boolean {
  return userRouteError(err).code === 'user_in_use';
}
