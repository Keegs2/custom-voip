/**
 * Plain words for the three kinds of user. The API's role names (`admin`,
 * `user`, `readonly`) never appear on screen.
 */

import type { PortalUser, UserRole } from '../../../types/auth';

export interface RoleChoice {
  role: UserRole;
  /** Short name: table cells, filters, tags. */
  label: string;
  /** What the choice means, shown beside it in the forms. */
  meaning: string;
}

export const ROLE_CHOICES: readonly RoleChoice[] = [
  {
    role: 'user',
    label: 'Customer user',
    meaning: 'Works in one customer’s account',
  },
  {
    role: 'readonly',
    label: 'Read-only customer user',
    meaning: 'Can look, cannot change',
  },
  {
    role: 'admin',
    label: 'Platform administrator',
    meaning: 'Sees and changes everything, including every customer',
  },
];

export function roleLabel(role: UserRole): string {
  return ROLE_CHOICES.find((choice) => choice.role === role)?.label ?? role;
}

/** The customer a user belongs to, or an administrator's home customer; null when there is none. */
export function customerLabel(user: Pick<PortalUser, 'customer_id' | 'customer_name'>): string | null {
  if (user.customer_id === null) return null;
  return user.customer_name ?? `Customer ${user.customer_id}`;
}

/** An administrator with a home customer, e.g. "home: Acme"; null for everyone else. */
export function homeLabel(user: Pick<PortalUser, 'role' | 'customer_id' | 'customer_name'>): string | null {
  const customer = customerLabel(user);
  return user.role === 'admin' && customer !== null ? `home: ${customer}` : null;
}

export const HOME_CUSTOMER_HELP =
  'Optional. Gives this administrator a softphone, chat and meetings in that customer’s account. They still see and change every customer.';

export const ADMIN_WARNING =
  'A platform administrator can see and change every customer’s account, and can add, change and delete other users, including administrators. Choose this only for people who run the platform.';
