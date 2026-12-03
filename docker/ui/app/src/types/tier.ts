export type TierType = 'rcf' | 'api' | 'trunk' | 'all';

export interface Tier {
  id: number;
  name: string;
  tier_type: TierType;
  cps_limit: number;
  monthly_fee: number;
  per_call_fee: number;
  description?: string | null;
  features?: string[] | null;
  is_active: boolean;
  sort_order: number;
}

/** The two product lines a customer carries a CPS tier for. */
export type CustomerTierType = 'trunk' | 'api';

/**
 * `GET|PUT /customers/{id}/tier` (admin only). A customer has at most one
 * tier per product line (`customers.trunk_tier_id` / `api_tier_id`); each is
 * the full `Tier` object, or null when none is assigned.
 */
export interface CustomerTiers {
  trunk_tier: Tier | null;
  api_tier: Tier | null;
}
