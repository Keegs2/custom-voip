import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { login as apiLogin, getMe } from '../api/auth';
import { ApiError, AUTH_TOKEN_KEY } from '../api/client';
import type { User } from '../types/auth';
// Context object + AuthContextValue + useAuth live in ./useAuth so this file
// exports only a component (react-refresh/only-export-components).
import { AuthContext, type LogoutTask, type ViewCustomer } from './useAuth';
import { CUSTOMER_OPTIONS_QUERY_KEY } from '../components/useCustomerOptions';

/** Longest logout waits for the pre-logout tasks (presence → offline). */
const LOGOUT_TASKS_TIMEOUT_MS = 2_000;

/* ─── Provider ───────────────────────────────────────────── */

export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [user, setUser] = useState<User | null>(null);
  const [token, setToken] = useState<string | null>(() => localStorage.getItem(AUTH_TOKEN_KEY));
  // Start in loading state when a persisted token exists so we can validate it
  // before rendering protected routes.
  const [isLoading, setIsLoading] = useState<boolean>(() => Boolean(localStorage.getItem(AUTH_TOKEN_KEY)));
  // Intentionally NOT persisted to localStorage — resets on every page refresh
  // so an admin can never accidentally leave customer view active between sessions.
  const [viewCustomer, setViewCustomer] = useState<ViewCustomer | null>(null);

  // Work providers registered to run before the token goes (see addLogoutTask).
  const logoutTasksRef = useRef<Set<LogoutTask>>(new Set());
  // A second click on "Sign out" while the tasks run must not start again.
  const loggingOutRef = useRef(false);

  /* ── Validate persisted token on mount ───────────────────── */
  useEffect(() => {
    const persisted = localStorage.getItem(AUTH_TOKEN_KEY);
    if (!persisted) {
      // isLoading already initialised to false when no token was persisted
      // (useState initializer above). This async clear only matters in the
      // rare race where the token vanished between first render and this
      // effect (e.g. logout in another tab) — run it on the next tick so no
      // setState happens synchronously in the effect body
      // (react-hooks/set-state-in-effect).
      const t = setTimeout(() => setIsLoading(false), 0);
      return () => clearTimeout(t);
    }

    let cancelled = false;

    getMe()
      .then((me) => {
        if (cancelled) return;
        setUser(me);
        setToken(persisted);
      })
      .catch((err) => {
        if (cancelled) return;
        // Token is invalid or expired (this includes every token issued
        // before session tokens carried `typ`). client.ts has already
        // cleared it and is navigating to /; keep the state consistent here.
        if (err instanceof ApiError && err.status === 401) {
          localStorage.removeItem(AUTH_TOKEN_KEY);
          setToken(null);
          setUser(null);
        }
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, []);

  /* ── Login ───────────────────────────────────────────────── */
  const login = useCallback(async (email: string, password: string): Promise<void> => {
    const response = await apiLogin(email, password);
    // Nothing cached for a previous (or signed-out) session may be shown to
    // this account: drop every query before the new identity is set.
    queryClient.clear();
    localStorage.setItem(AUTH_TOKEN_KEY, response.access_token);
    setViewCustomer(null);
    setToken(response.access_token);
    setUser(response.user);
  }, [queryClient]);

  /* ── Logout ──────────────────────────────────────────────── */
  const addLogoutTask = useCallback((task: LogoutTask): (() => void) => {
    logoutTasksRef.current.add(task);
    return () => {
      logoutTasksRef.current.delete(task);
    };
  }, []);

  const logout = useCallback(() => {
    if (loggingOutRef.current) return;
    loggingOutRef.current = true;

    // 1. While the token is still valid: let providers say goodbye (presence
    //    → offline, softphone told not to reconnect). Bounded — a slow or
    //    unreachable API must never keep someone signed in.
    const tasks = Array.from(logoutTasksRef.current, (task) =>
      Promise.resolve()
        .then(task)
        .catch(() => undefined),
    );
    const bounded = Promise.race([
      Promise.all(tasks),
      new Promise<void>((resolve) => setTimeout(resolve, LOGOUT_TASKS_TIMEOUT_MS)),
    ]);

    // 2. Only then drop the session and everything cached under it.
    void bounded.finally(() => {
      localStorage.removeItem(AUTH_TOKEN_KEY);
      setToken(null);
      setUser(null);
      setViewCustomer(null);
      queryClient.clear();
      loggingOutRef.current = false;
      navigate('/', { replace: true });
    });
  }, [navigate, queryClient]);

  /* ── Refresh user ────────────────────────────────────────── */
  const refreshUser = useCallback(async (): Promise<void> => {
    const me = await getMe();
    setUser(me);
  }, []);

  /* ── Customer view ───────────────────────────────────────── */

  // Data cached for one scope (all customers / customer A) must not be shown
  // under another. The customer list itself is kept: the picker is using it.
  const dropScopedQueries = useCallback(() => {
    queryClient.removeQueries({
      predicate: (query) => query.queryKey[0] !== CUSTOMER_OPTIONS_QUERY_KEY,
    });
  }, [queryClient]);

  const enterCustomerView = useCallback((customer: ViewCustomer) => {
    dropScopedQueries();
    setViewCustomer({
      id: customer.id,
      name: customer.name,
      account_type: customer.account_type,
      ucaas_enabled: customer.ucaas_enabled,
      voicemail_enabled: customer.voicemail_enabled,
      bots_enabled: customer.bots_enabled,
    });
    // The admin may be on an admin-only page that does not exist for a customer.
    navigate('/', { replace: true });
  }, [dropScopedQueries, navigate]);

  const exitCustomerView = useCallback(() => {
    dropScopedQueries();
    setViewCustomer(null);
    // The previewed customer may have a page the admin surface lays out
    // differently (or the route may now need a customer pick): start clean.
    navigate('/', { replace: true });
  }, [dropScopedQueries, navigate]);

  /* ── Derived state ───────────────────────────────────────── */
  const isAuthenticated = user !== null && token !== null;
  const isActualAdmin = user?.role === 'admin';
  // Customer view only exists for a signed-in admin.
  const activeViewCustomer = isActualAdmin ? viewCustomer : null;
  const customerViewMode = activeViewCustomer !== null;
  // When customerViewMode is active, isAdmin returns false so every component
  // that gates on isAdmin (sidebar groups, RequireAdmin, admin-only buttons)
  // automatically collapses to the customer view without any further changes.
  const isAdmin = isActualAdmin && !customerViewMode;

  // What the app renders FOR (see AuthContextValue.effectiveUser).
  const effectiveUser = useMemo<User | null>(() => {
    if (!user || !activeViewCustomer) return user;
    return {
      ...user,
      role: 'user',
      customer_id: activeViewCustomer.id,
      customer_name: activeViewCustomer.name,
      account_type: activeViewCustomer.account_type,
      ucaas_enabled: activeViewCustomer.ucaas_enabled === true,
      voicemail_enabled: activeViewCustomer.voicemail_enabled === true,
      bots_enabled: activeViewCustomer.bots_enabled === true,
    };
  }, [user, activeViewCustomer]);

  return (
    <AuthContext.Provider value={{
      user, effectiveUser, token, isAuthenticated,
      isAdmin, isActualAdmin,
      customerViewMode, viewCustomer: activeViewCustomer,
      enterCustomerView, exitCustomerView,
      isLoading, login, logout, addLogoutTask, refreshUser,
    }}>
      {children}
    </AuthContext.Provider>
  );
}
