import { Navigate } from 'react-router-dom';
import { useAuth } from '../../contexts/useAuth';
import type { User } from '../../types/auth';
import type { ReactNode } from 'react';

/** An entitlement predicate from `./entitlements` (e.g. `rcfEntitled`). */
export type EntitlementPredicate = (user: User | null, isAdmin: boolean) => boolean;

interface RequireProductProps {
  /** The SAME predicate the Sidebar uses to show this product's nav item. */
  entitled: EntitlementPredicate;
  children: ReactNode;
}

/**
 * THE product route guard. A signed-in user whose account is not entitled to
 * the product is sent to the dashboard and renders none of the page — the
 * client-side mirror of the server's 403 `product_not_enabled`.
 *
 *   <RequireProduct entitled={rcfEntitled}><RcfPage /></RequireProduct>
 *
 * It evaluates the predicate for AuthContext's `effectiveUser` and
 * customer-view-aware `isAdmin` — exactly what the Sidebar passes — so the
 * nav and the routes can never disagree: an item that is shown is reachable,
 * and a URL typed by hand opens only what the nav would have offered. An
 * admin outside customer view passes every guard; in customer view they get
 * the previewed customer's real surface.
 *
 * Must be rendered inside RequireAuth (it assumes a signed-in user).
 */
export function RequireProduct({ entitled, children }: RequireProductProps) {
  const { effectiveUser, isAdmin } = useAuth();

  if (!entitled(effectiveUser, isAdmin)) {
    return <Navigate to="/" replace />;
  }

  return <>{children}</>;
}
