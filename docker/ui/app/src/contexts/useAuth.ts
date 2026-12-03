/**
 * Auth context object + consumer hook, split out of the provider file
 * (`AuthContext.tsx`) so component files export ONLY components
 * (react-refresh/only-export-components — FRONTEND_GLASS_REFACTOR.md §5.3).
 * Import `useAuth` from here; the provider stays in `./AuthContext`.
 */
import { createContext, useContext } from 'react';
import type { User } from '../types/auth';
import type { Customer } from '../types/customer';

/** The customer an admin is previewing the app as ("View as Customer"). */
export type ViewCustomer = Pick<
  Customer,
  'id' | 'name' | 'account_type' | 'ucaas_enabled' | 'voicemail_enabled' | 'bots_enabled'
>;

/** Work a provider must finish while the session token is still valid. */
export type LogoutTask = () => Promise<void> | void;

export interface AuthContextValue {
  /** The signed-in user — their real identity (id, name, email, real role). */
  user: User | null;
  /**
   * The identity the app should RENDER FOR: `user`, except while an admin is
   * in customer view, when it is that user with role `user` and the previewed
   * customer's `customer_id`, `customer_name`, `account_type`,
   * `ucaas_enabled`, `voicemail_enabled` and `bots_enabled`.
   *
   * Use it for everything that decides what a customer sees: entitlement
   * predicates (`components/auth/entitlements.ts`), `canWrite`, and the
   * customer id a page loads data for. Use `user` only for the person
   * (profile, "is this my message", the softphone's own registration).
   */
  effectiveUser: User | null;
  token: string | null;
  isAuthenticated: boolean;
  /**
   * True only when role === 'admin' AND customerViewMode is false.
   * Components that check this automatically hide admin-only UI in customer view.
   */
  isAdmin: boolean;
  /**
   * True when the user's real role is 'admin', regardless of customerViewMode.
   * Use this only where you need to know the true role (e.g. showing the toggle
   * itself), never for guarding admin-only content.
   */
  isActualAdmin: boolean;
  /** True while an admin is previewing the app as `viewCustomer`. */
  customerViewMode: boolean;
  /** The previewed customer; null outside customer view. */
  viewCustomer: ViewCustomer | null;
  /**
   * Enter (or switch) customer view. A customer is REQUIRED: there is no
   * "customer view of nobody" — every page loads that customer's data.
   * Navigates to / (the admin may be on an admin-only page).
   */
  enterCustomerView: (customer: ViewCustomer) => void;
  /** Leave customer view and return to the admin surface. */
  exitCustomerView: () => void;
  /** True while the initial token validation is running on mount */
  isLoading: boolean;
  login: (email: string, password: string) => Promise<void>;
  /**
   * Sign out. Runs the registered logout tasks first (bounded), while the
   * token still works, then clears the session and every cached query.
   */
  logout: () => void;
  /**
   * Register work that must happen BEFORE the token is removed on logout
   * (the softphone sets presence offline and stops reconnecting). Returns the
   * unregister function — call it from the effect cleanup.
   */
  addLogoutTask: (task: LogoutTask) => () => void;
  /** Re-fetches /auth/me and updates the user in context. Use after profile edits. */
  refreshUser: () => Promise<void>;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return ctx;
}
