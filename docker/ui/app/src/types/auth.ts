export interface User {
  id: number;
  email: string;
  role: 'admin' | 'user' | 'readonly';
  /**
   * The customer a `user` / `readonly` belongs to. For an `admin` it is the
   * optional HOME customer (where their own softphone, chat and meetings
   * live); `customer_name`, `account_type` and the product flags describe it.
   * It never limits an administrator: decide "is an administrator" from the
   * role (`useAuth().isAdmin`), never from this being null.
   */
  customer_id: number | null;
  name: string;
  status: string;
  created_at: string;
  last_login: string | null;
  customer_name: string | null;
  account_type: 'rcf' | 'api' | 'trunk' | 'hybrid' | 'ucaas' | null;
  ucaas_enabled: boolean | null;
  /** Standalone Visual Voicemail entitlement (`customers.voicemail_enabled`).
   *  Surfaced on /auth/me + login exactly like `ucaas_enabled`; gates the
   *  Voicemail nav independently of account_type. */
  voicemail_enabled?: boolean;
  /** Build-a-Bot entitlement (`customers.bots_enabled`), on /auth/me + login. */
  bots_enabled?: boolean;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  user: User;
}

export type UserRole = User['role'];

export type UserStatus = 'active' | 'disabled';

/**
 * A user as the administrator user routes return it (`POST /auth/register`,
 * `GET|PUT /auth/users…` — docs/PORTAL_USERS_CONTRACT.md U2). Never carries a
 * password or hash.
 */
export interface PortalUser {
  id: number;
  email: string;
  name: string;
  role: UserRole;
  /**
   * The customer a `user` / `readonly` belongs to. For an `admin` it is the
   * optional home customer (docs/ADMIN_HOME_CUSTOMER_CONTRACT.md), or null.
   */
  customer_id: number | null;
  customer_name: string | null;
  account_type: User['account_type'];
  status: string;
  created_at: string;
  last_login: string | null;
}

export interface UserCreate {
  email: string;
  name: string;
  password: string;
  role: UserRole;
  /** An existing customer for `user` / `readonly`; for `admin` the home customer, or null for none. */
  customer_id: number | null;
}

/** Only the fields being changed. `customer_id: null` is meaningful: an administrator with no home customer. */
export interface UserUpdate {
  email?: string;
  name?: string;
  password?: string;
  role?: UserRole;
  customer_id?: number | null;
  status?: UserStatus;
}

export interface UserDeleted {
  deleted: boolean;
  id: number;
}
