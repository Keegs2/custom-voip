/**
 * Product-entitlement predicates — the SINGLE source of truth shared by the
 * route guards (`RequireProduct`, `RequireAdmin`), the Sidebar's nav gating,
 * the UCaaS providers (softphone, chat) and every write control. A nav item
 * can therefore never point at a route whose guard bounces it, and the
 * guards mirror the server's own gates (403 `product_not_enabled`):
 *
 *   | Surface                         | Server rule                                   |
 *   |---------------------------------|-----------------------------------------------|
 *   | UCaaS (softphone, chat, …)      | account_type ucaas/hybrid, or `ucaas_enabled` |
 *   | Programmable Voice (api-dids…)  | account_type api/hybrid                       |
 *   | SIP Trunks                      | account_type trunk/hybrid                     |
 *   | RCF                             | account_type rcf/hybrid                       |
 *   | Voicemail                       | `voicemail_enabled`, or UCaaS                 |
 *   | Build-a-Bot                     | `bots_enabled`                                |
 *
 * Admins are exempt from every product gate, with or without a home customer
 * (docs/ADMIN_HOME_CUSTOMER_CONTRACT.md): the role decides, never
 * `customer_id`. An administrator's `account_type` and product flags describe
 * their home customer and are never consulted while `isAdmin` is true.
 *
 * Every predicate takes `(user, isAdmin)`:
 *   • `user`    — the identity whose surface is being decided. Pass
 *                 AuthContext's `effectiveUser`: it is the signed-in user,
 *                 except while an admin is in customer view, when it carries
 *                 the previewed customer's account type and flags.
 *   • `isAdmin` — AuthContext's `isAdmin` (false in customer view), so the
 *                 preview shows exactly what that customer can open.
 */
import type { User } from '../../types/auth';

type AccountType = NonNullable<User['account_type']>;

function hasAccountType(user: User | null, types: readonly AccountType[]): boolean {
  return user?.account_type != null && types.includes(user.account_type);
}

/* ─── Products ───────────────────────────────────────────── */

/** Remote Call Forwarding (`/rcf`). */
export function rcfEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || hasAccountType(user, ['rcf', 'hybrid']);
}

/** SIP Trunks (`/trunks`). */
export function trunksEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || hasAccountType(user, ['trunk', 'hybrid']);
}

/** Programmable Voice (`/programmable-voice`): API numbers, calls, hosted flows. */
export function programmableVoiceEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || hasAccountType(user, ['api', 'hybrid']);
}

/**
 * UCaaS surface entitlement (softphone, chat, conference, documents, comms,
 * calendar, voice ops). An `rcf` account never has it unless the customer was
 * explicitly given `ucaas_enabled`.
 */
export function ucaasEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || hasAccountType(user, ['ucaas', 'hybrid']) || user?.ucaas_enabled === true;
}

/**
 * Standalone Visual Voicemail entitlement (`customers.voicemail_enabled`,
 * surfaced on /auth/me + login as `User.voicemail_enabled`). Deliberately
 * independent of account_type: the "voicemail-only" persona forwards their
 * number to us and may hold ANY account type — including `rcf`. UCaaS
 * accounts and admins keep access via `ucaasEntitled`.
 */
export function voicemailEntitled(user: User | null, isAdmin: boolean): boolean {
  return user?.voicemail_enabled === true || ucaasEntitled(user, isAdmin);
}

/**
 * Build-a-Bot (`/bots`): the per-customer `customers.bots_enabled` flag,
 * surfaced on /auth/me + login as `User.bots_enabled` (contract B1).
 * Independent of account_type. Admins are exempt, like the server's gate.
 */
export function botsEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || user?.bots_enabled === true;
}

/**
 * Payphone (`/payphone`): the pay-per-call payments demo. Platform
 * administrators only, like the server's `/payphone` routes (`require_admin`);
 * no customer account has it, so it is absent in customer view.
 */
export function payphoneEntitled(_user: User | null, isAdmin: boolean): boolean {
  return isAdmin;
}

/* ─── Account-wide surfaces ──────────────────────────────── */

/**
 * True for a customer's own user. A platform administrator is never a tenant,
 * even with a home customer: their `customer_id` is only where their own
 * softphone, chat and meetings live.
 */
function isTenant(user: User | null): boolean {
  return user != null && user.role !== 'admin' && user.customer_id != null;
}

/**
 * Billing & Payments (`/billing`): every customer account carries a prepaid
 * balance, so this is any tenant user, plus admins.
 */
export function billingEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || isTenant(user);
}

/**
 * Call Quality (`/call-quality`): the customer's own call records. The API
 * scopes them to the caller's customer and strips the internal fields
 * (carrier, cost, margin, node…) for non-admins.
 */
export function callQualityEntitled(user: User | null, isAdmin: boolean): boolean {
  return isAdmin || isTenant(user);
}

/* ─── Roles ──────────────────────────────────────────────── */

/**
 * May this account change anything? `readonly` users can open every page
 * their customer is entitled to, but the server answers 403 to every write
 * (`require_writer`), so the UI hides the write controls for them.
 *
 * THE one helper for "show the edit / add / delete control?" — do not test
 * `role !== 'readonly'` in a component.
 */
export function canWrite(user: User | null): boolean {
  return user != null && user.role !== 'readonly';
}
