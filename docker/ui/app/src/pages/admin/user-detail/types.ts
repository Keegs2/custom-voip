/**
 * Local types for the admin Users area (the Users page, the user detail view
 * and the Add user form). Server shapes live in `src/types/auth.ts`.
 */

import type { UserRole } from '../../../types/auth';

/** The fields of the add / edit forms that can carry an error. */
export type UserField = 'name' | 'email' | 'role' | 'customer_id' | 'password';

export type FieldErrors = Partial<Record<UserField, string>>;

/** A password that was just set, held in component state until its panel closes. */
export interface IssuedPassword {
  name: string;
  email: string;
  password: string;
}

/** The "who" filter of the Users page. */
export type RoleFilter = 'all' | UserRole;

/**
 * The customer filter of the Users page: every user, the platform
 * administrators (with or without a home customer), or one customer id (its
 * users and the administrators whose home it is).
 */
export type CustomerFilter = 'all' | 'admins' | `${number}`;

/** A customer the Add user form opens with (from a customer's page). */
export interface PresetCustomer {
  id: number;
  name: string;
}
