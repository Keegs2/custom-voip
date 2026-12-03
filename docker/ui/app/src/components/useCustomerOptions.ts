/**
 * The customer list behind every admin "which customer?" control — the page
 * selectors (`AdminCustomerSelector`) and the customer-view picker in the
 * sidebar share this one query, so they always offer the same accounts and
 * the list is fetched once.
 *
 * `GET /customers` is admin-only on the server: pass `enabled` = "the
 * signed-in user's REAL role is admin and the control is on screen".
 */
import { useQuery } from '@tanstack/react-query';
import { listCustomers } from '../api/customers';
import type { Customer } from '../types/customer';

export const CUSTOMER_OPTIONS_QUERY_KEY = 'customers-dropdown';

export interface CustomerOptions {
  customers: Customer[];
  isLoading: boolean;
  isError: boolean;
}

export function useCustomerOptions(enabled: boolean): CustomerOptions {
  const { data, isLoading, isError } = useQuery({
    queryKey: [CUSTOMER_OPTIONS_QUERY_KEY],
    queryFn: () => listCustomers({ limit: 500 }),
    enabled,
    staleTime: 60_000,
  });
  return { customers: data?.items ?? [], isLoading: enabled && isLoading, isError };
}
