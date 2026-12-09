/**
 * Data + behaviour for the admin Users area.
 *
 * Passwords: a typed or generated password is sent with a plain awaited call
 * and lives only in the calling component's state. It is never given to
 * React Query (a mutation keeps its variables in the mutation cache), the
 * URL, storage, a toast or a log.
 */

import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { deleteUser, getUser, listUsers, updateUser } from '../../../api/auth';
import type { PortalUser, UserStatus } from '../../../types/auth';
import type { IssuedPassword } from './types';
import { useAuth } from '../../../contexts/useAuth';

const USERS_ROOT = 'portal-users';

/** Every user, or one customer's users. */
export function useUsers(customerId?: number) {
  return useQuery({
    queryKey: [USERS_ROOT, 'list', customerId ?? 'all'],
    queryFn: async () => {
      const users = await listUsers(customerId);
      return customerId === undefined ? users : users.filter((u) => u.customer_id === customerId);
    },
  });
}

export function useUser(userId: number | null) {
  return useQuery({
    queryKey: [USERS_ROOT, 'detail', userId],
    queryFn: () => getUser(userId as number),
    enabled: userId !== null,
  });
}

/** Call after any user was created, changed or deleted. */
export function useRefreshUsers(): () => void {
  const queryClient = useQueryClient();
  return useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: [USERS_ROOT] });
  }, [queryClient]);
}

/** Disable / re-enable and delete: the changes that carry no secret. */
export function useUserActions(userId: number) {
  const refresh = useRefreshUsers();
  const setStatus = useMutation({
    mutationFn: (status: UserStatus) => updateUser(userId, { status }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: () => deleteUser(userId),
    onSuccess: refresh,
  });
  return { setStatus, remove };
}

export interface UserGuards {
  isSelf: boolean;
  isLastAdmin: boolean;
  /** Why this account's role and status cannot be changed and it cannot be deleted; null when they can. */
  lockedReason: string | null;
}

/**
 * The two guards of contract U1, worked out ahead of the server (which still
 * enforces them): an administrator cannot delete, disable or change the role
 * of their own account, and the last active platform administrator cannot be
 * deleted, disabled or demoted.
 */
export function useUserGuards(target: PortalUser | undefined, allUsers: PortalUser[] | undefined): UserGuards {
  const { user: me } = useAuth();
  const isSelf = target !== undefined && me !== null && target.id === me.id;
  const activeAdmins = (allUsers ?? []).filter((u) => u.role === 'admin' && u.status === 'active');
  const isLastAdmin =
    target !== undefined &&
    target.role === 'admin' &&
    target.status === 'active' &&
    activeAdmins.length === 1 &&
    activeAdmins[0].id === target.id;

  let lockedReason: string | null = null;
  if (isSelf) {
    lockedReason =
      'This is your own account. You cannot disable it, delete it or change who you are; another administrator can.';
  } else if (isLastAdmin) {
    lockedReason =
      'This is the only active platform administrator. Add another administrator before you disable, delete or change this one.';
  }
  return { isSelf, isLastAdmin, lockedReason };
}

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Focus management for a dialog built on the shared `Modal`: on open, focus
 * moves to the `[data-autofocus]` element (or the first control); Tab stays
 * inside the dialog; on close, focus returns to the control that opened it.
 * `contentRef` is any element inside the dialog.
 */
export function useDialogFocus(contentRef: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const dialog = contentRef.current?.closest<HTMLElement>('[role="dialog"]');
    if (!dialog) return undefined;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const controls = (): HTMLElement[] => Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE));

    (dialog.querySelector<HTMLElement>('[data-autofocus]') ?? controls()[0])?.focus();

    const keepInside = (e: KeyboardEvent): void => {
      if (e.key !== 'Tab') return;
      const all = controls();
      if (all.length === 0) return;
      const first = all[0];
      const last = all[all.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || !dialog.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !dialog.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    };
    dialog.addEventListener('keydown', keepInside);
    return () => {
      dialog.removeEventListener('keydown', keepInside);
      if (opener?.isConnected) opener.focus();
    };
  }, [contentRef]);
}

export type CopyState = 'idle' | 'copied' | 'failed';

/** Copies text to the clipboard and reports the outcome for a few seconds. */
export function useCopy(onCopied?: () => void): { state: CopyState; copy: (text: string) => void } {
  const [state, setState] = useState<CopyState>('idle');
  const timer = useRef(0);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const copy = useCallback(
    (text: string) => {
      const settle = (next: CopyState): void => {
        setState(next);
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => setState('idle'), 4000);
      };
      if (!navigator.clipboard) {
        settle('failed');
        return;
      }
      navigator.clipboard.writeText(text).then(
        () => {
          settle('copied');
          onCopied?.();
        },
        () => settle('failed'),
      );
    },
    [onCopied],
  );

  return { state, copy };
}

export interface IssuedPasswordState {
  /** The password just set, to show once; null before that. */
  issued: IssuedPassword | null;
  /** True after a close was refused because the password had not been copied. */
  closeWarned: boolean;
  issue: (issued: IssuedPassword) => void;
  markCopied: () => void;
  /** The dialog's close handler (X, Escape, backdrop, Done). */
  requestClose: () => void;
}

/**
 * Holds a just-set password for its show-once panel. Nothing is closed while
 * a save is in flight, and the first attempt to close before the password
 * was copied only warns: it cannot be shown again.
 */
export function useIssuedPassword(onClose: () => void, saving: boolean): IssuedPasswordState {
  const [issued, setIssued] = useState<IssuedPassword | null>(null);
  const [copied, setCopied] = useState(false);
  const [closeWarned, setCloseWarned] = useState(false);

  const markCopied = useCallback(() => setCopied(true), []);
  const requestClose = useCallback(() => {
    if (saving) return;
    if (issued !== null && !copied && !closeWarned) {
      setCloseWarned(true);
      return;
    }
    onClose();
  }, [saving, issued, copied, closeWarned, onClose]);

  return { issued, closeWarned, issue: setIssued, markCopied, requestClose };
}
