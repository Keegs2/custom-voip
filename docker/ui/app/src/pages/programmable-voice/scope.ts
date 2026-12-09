/**
 * Programmable Voice — whose product is on screen.
 *
 * - A customer's own user: their customer; `/v2` scopes the session itself.
 * - A platform administrator: the customer picked on the page, kept in the
 *   URL (`?customer=<id>`) so every tab and every call page can be linked.
 * - "View as Customer": the previewed customer. The session is still the
 *   administrator's, so requests carry that customer explicitly.
 */
import { createContext, useCallback, useContext, useMemo } from 'react';
import { useLocation, useNavigate, useSearchParams, type To } from 'react-router-dom';
import type { PvCustomer } from '../../api/pv';
import { canWrite } from '../../components/auth/entitlements';
import { useAuth } from '../../contexts/useAuth';

export const PV_HOME = '/programmable-voice';
const CUSTOMER_PARAM = 'customer';

export interface PvScope {
  /** The customer on screen; undefined while an administrator has not picked one. */
  customerId: number | undefined;
  /** What `/v2` requests carry as `?customer_id=`: set only for an administrator's session. */
  apiCustomer: PvCustomer;
  /** True for an administrator outside customer view: the customer picker is shown. */
  picksCustomer: boolean;
  /** False for read-only users: no control that changes anything is shown. */
  mayWrite: boolean;
  /** Root of every query key of the area. */
  queryRoot: readonly [string, number | string, number | string];
}

/** Works the scope out from the session and the URL. Called once, by the page. */
export function usePvScopeValue(): PvScope & { pickCustomer: (customerId: number | undefined) => void } {
  const { user, effectiveUser, isAdmin, isActualAdmin } = useAuth();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { pathname } = useLocation();

  const picked = Number(params.get(CUSTOMER_PARAM));
  const pickedId = Number.isInteger(picked) && picked > 0 ? picked : undefined;
  const customerId = isAdmin ? pickedId : (effectiveUser?.customer_id ?? undefined);
  const mayWrite = canWrite(effectiveUser);
  const userId = user?.id ?? 'anon';

  const pickCustomer = useCallback(
    (next: number | undefined) => {
      // A call belongs to one customer: its page is left for the call list.
      const callPage = pathname.indexOf('/calls/');
      navigate(
        {
          pathname: callPage === -1 ? pathname : pathname.slice(0, callPage + '/calls'.length),
          search: next === undefined ? '' : `?${CUSTOMER_PARAM}=${next}`,
        },
        { replace: true },
      );
    },
    [navigate, pathname],
  );

  return useMemo(
    () => ({
      customerId,
      apiCustomer: isActualAdmin ? customerId : undefined,
      picksCustomer: isAdmin,
      mayWrite,
      queryRoot: ['pv', userId, customerId ?? 'none'] as const,
      pickCustomer,
    }),
    [customerId, isActualAdmin, isAdmin, mayWrite, userId, pickCustomer],
  );
}

export const PvScopeContext = createContext<PvScope | null>(null);

export function usePvScope(): PvScope {
  const scope = useContext(PvScopeContext);
  if (scope === null) throw new Error('usePvScope must be used inside the Programmable Voice page');
  return scope;
}

/**
 * Builds links inside the area. An administrator's picked customer rides
 * along, so a link never drops back to "no customer picked".
 */
export function usePvLink(): (path?: string) => To {
  const { customerId, picksCustomer } = usePvScope();
  return useCallback(
    (path = '') => ({
      pathname: `${PV_HOME}${path}`,
      search: picksCustomer && customerId !== undefined ? `?${CUSTOMER_PARAM}=${customerId}` : '',
    }),
    [customerId, picksCustomer],
  );
}

export function callPath(callSid: string): string {
  return `/calls/${encodeURIComponent(callSid)}`;
}
