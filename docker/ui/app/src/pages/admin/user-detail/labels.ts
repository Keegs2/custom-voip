/**
 * Plain words for the three kinds of user. The API's role names (`admin`,
 * `user`, `readonly`) never appear on screen.
 */

import type { UserRole } from '../../../types/auth';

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

export const ADMIN_WARNING =
  'A platform administrator can see and change every customer’s account, and can add, change and delete other users, including administrators. Choose this only for people who run the platform.';
