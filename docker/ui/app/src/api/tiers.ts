import { apiRequest } from './client';
import type { Tier, CustomerTiers, CustomerTierType } from '../types/tier';

export async function listTiers(): Promise<Tier[]> {
  return apiRequest('GET', '/tiers');
}

export async function listTrunkTiers(): Promise<Tier[]> {
  return apiRequest('GET', '/tiers/trunk');
}

export async function listApiTiers(): Promise<Tier[]> {
  return apiRequest('GET', '/tiers/api');
}

export async function getTier(id: number): Promise<Tier> {
  return apiRequest('GET', `/tiers/${id}`);
}

export async function createTier(data: Omit<Tier, 'id'>): Promise<Tier> {
  return apiRequest('POST', '/tiers', data);
}

export async function updateTier(id: number, data: Partial<Omit<Tier, 'id'>>): Promise<Tier> {
  return apiRequest('PATCH', `/tiers/${id}`, data);
}

export async function deleteTier(id: number): Promise<void> {
  return apiRequest('DELETE', `/tiers/${id}`);
}

/* ─── Customer CPS tiers (admin only) ─────────────────────────────────────── */

/** GET /customers/{id}/tier — the customer's trunk and API tiers. */
export async function getCustomerTier(customerId: number): Promise<CustomerTiers> {
  return apiRequest('GET', `/customers/${customerId}/tier`);
}

/** PUT /customers/{id}/tier — assign one product line's tier. */
export async function assignCustomerTier(
  customerId: number,
  tierType: CustomerTierType,
  tierId: number,
): Promise<CustomerTiers> {
  return apiRequest('PUT', `/customers/${customerId}/tier`, {
    tier_type: tierType,
    tier_id: tierId,
  });
}

/** DELETE /customers/{id}/tier?tier_type= — clear one product line's tier (204). */
export async function removeCustomerTier(
  customerId: number,
  tierType: CustomerTierType,
): Promise<void> {
  return apiRequest('DELETE', `/customers/${customerId}/tier?tier_type=${tierType}`);
}
