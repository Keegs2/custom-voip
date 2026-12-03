import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import {
  listConversations,
  sendMessage as apiSendMessage,
  markConversationRead as apiMarkRead,
  sendTypingIndicator,
  getUnreadCount,
} from '../api/chat';
import { getWsTicket } from '../api/auth';
import { ApiError } from '../api/client';
import { ucaasEntitled } from '../components/auth/entitlements';
import {
  CHAT_WINDOW_EVENTS,
  type ChatEvent,
  type ChatMessageDeletedDetail,
  type ChatMessageEditedDetail,
  type Conversation,
  type Message,
} from '../types/chat';
import { useAuth } from './useAuth';
// Context object + ChatContextValue + useChat live in ./useChat so this file
// exports only a component (react-refresh/only-export-components).
import { ChatContext, type ChatContextValue } from './useChat';

/* ─── Socket tunables ────────────────────────────────────── */

/** Reconnect backoff: 1 s, 2 s, 4 s … capped at 30 s. */
const RECONNECT_BASE_MS = 1_000;
const RECONNECT_MAX_MS = 30_000;
/** A connection that survives this long resets the backoff. */
const STABLE_AFTER_MS = 5_000;
/** Several events in a burst trigger ONE conversation-list reload. */
const RELOAD_COALESCE_MS = 250;

/** Close codes of `/ws/chat` (contract C5). */
const WS_CLOSE_BAD_TICKET = 4001;
const WS_CLOSE_NOT_ENTITLED = 4003;

/* ─── Helpers ────────────────────────────────────────────── */

function byUpdatedAt(a: Conversation, b: Conversation): number {
  return new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime();
}

/* ─── Provider ───────────────────────────────────────────── */

export function ChatProvider({ children }: { children: ReactNode }) {
  const { isAuthenticated, user, isActualAdmin } = useAuth();
  // Chat is a UCaaS surface. For an account without it this provider does
  // NOTHING — no fetch, no socket — exactly as the server would refuse it
  // (403 product_not_enabled / close 4003). The socket belongs to the person
  // signed in, so the REAL identity decides (not a customer-view preview).
  const enabled = isAuthenticated && ucaasEntitled(user, isActualAdmin);

  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [totalUnread, setTotalUnread] = useState(0);
  const [typingUsers, setTypingUsers] = useState<Map<number, Set<number>>>(new Map());
  const [isLoading, setIsLoading] = useState(false);

  // True while the provider is enabled for the current user — guards state
  // updates from requests that resolve after sign-out / unmount.
  const mountedRef = useRef(false);
  // Coalesces conversation-list reloads requested by socket events.
  const reloadTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Typing indicator throttle: track last-sent time per conversation
  const lastTypingSentRef = useRef<Map<number, number>>(new Map());
  // Typing clear timers: clear a user's typing state after inactivity
  const typingClearTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  // Stable ref to the event handler — avoids stale closures in the WS onmessage callback
  const handleWsEventRef = useRef<((event: ChatEvent) => void) | null>(null);
  // Ref to current user id — avoids re-creating handleWsEvent on every user object change
  const userIdRef = useRef<number | undefined>(undefined);

  // Keep userIdRef in sync
  useEffect(() => {
    userIdRef.current = user?.id;
  });

  /* ─── Load conversations ─────────────────────────────────── */

  const loadConversations = useCallback(async () => {
    if (!mountedRef.current) return;
    setIsLoading(true);
    try {
      const [convos, unread] = await Promise.all([
        listConversations(),
        getUnreadCount(),
      ]);
      if (!mountedRef.current) return;
      setConversations(convos.slice().sort(byUpdatedAt));
      setTotalUnread(unread);
    } catch {
      // Non-fatal — chat is optional. Leave conversations empty.
    } finally {
      if (mountedRef.current) setIsLoading(false);
    }
  }, []);

  const refreshConversations = useCallback(() => {
    void loadConversations();
  }, [loadConversations]);

  /** Reload the list soon; a burst of events causes a single request. */
  const scheduleReload = useCallback(() => {
    if (reloadTimerRef.current !== null) return;
    reloadTimerRef.current = setTimeout(() => {
      reloadTimerRef.current = null;
      void loadConversations();
    }, RELOAD_COALESCE_MS);
  }, [loadConversations]);

  // Current conversations, readable from the socket handler without making
  // it depend on (and be recreated for) every list change.
  const conversationsRef = useRef<Conversation[]>([]);
  useEffect(() => {
    conversationsRef.current = conversations;
  });

  /* ─── WebSocket event handler (kept up-to-date via ref) ──── */

  // We define this inline so it always has access to current state setters.
  // The WS onmessage callback calls handleWsEventRef.current so it always
  // invokes the latest version without needing to recreate the WS connection.
  useEffect(() => {
    handleWsEventRef.current = (event: ChatEvent) => {
      switch (event.type) {
        case 'new_message': {
          const msg = event.message as Message | undefined;
          if (!msg) break;

          // Broadcast to any mounted MessageThread listening on this window event.
          window.dispatchEvent(
            new CustomEvent(CHAT_WINDOW_EVENTS.newMessage, {
              detail: { conversation_id: event.conversation_id, message: msg },
            }),
          );

          // A message for a conversation that is not in the list yet (someone
          // just started it, or added this user): there is no row to update,
          // so fetch the list — it brings the row, its preview and the right
          // unread counts.
          if (!conversationsRef.current.some((c) => c.id === event.conversation_id)) {
            scheduleReload();
            break;
          }

          setConversations((prev) => {
            const next = prev.map((c) => {
              if (c.id !== event.conversation_id) return c;
              const isOwn = userIdRef.current !== undefined && msg.sender_id === userIdRef.current;
              return {
                ...c,
                updated_at: msg.created_at,
                last_message: {
                  content: msg.content,
                  sender_name: msg.sender_name,
                  created_at: msg.created_at,
                },
                unread_count: isOwn ? c.unread_count : c.unread_count + 1,
              };
            });
            return next.slice().sort(byUpdatedAt);
          });

          if (userIdRef.current !== undefined && msg.sender_id !== userIdRef.current) {
            setTotalUnread((n) => n + 1);
          }
          break;
        }

        case 'typing': {
          const typingUserId = event.user_id as number | undefined;
          if (!typingUserId || typingUserId === userIdRef.current) break;

          const convId = event.conversation_id;
          const clearKey = `${convId}:${typingUserId}`;

          setTypingUsers((prev) => {
            const next = new Map(prev);
            const set = new Set(next.get(convId) ?? []);
            set.add(typingUserId);
            next.set(convId, set);
            return next;
          });

          // Clear after 4 seconds of silence from this user
          const existing = typingClearTimersRef.current.get(clearKey);
          if (existing !== undefined) clearTimeout(existing);
          typingClearTimersRef.current.set(
            clearKey,
            setTimeout(() => {
              setTypingUsers((prev) => {
                const next = new Map(prev);
                const set = new Set(next.get(convId) ?? []);
                set.delete(typingUserId);
                if (set.size === 0) next.delete(convId);
                else next.set(convId, set);
                return next;
              });
            }, 4000),
          );
          break;
        }

        case 'read_receipt': {
          // Only care when we ourselves marked something read (echoed back)
          const readUserId = event.user_id as number | undefined;
          if (readUserId !== userIdRef.current) break;

          // Get the current unread count for this conversation from state
          setConversations((prev) => {
            const conv = prev.find((c) => c.id === event.conversation_id);
            const delta = conv?.unread_count ?? 0;
            if (delta > 0) {
              setTotalUnread((t) => Math.max(0, t - delta));
            }
            return prev.map((c) =>
              c.id === event.conversation_id ? { ...c, unread_count: 0 } : c,
            );
          });
          break;
        }

        case 'message_edited': {
          // The open thread owns its message list: hand it the change.
          const edited = event.message as ChatMessageEditedDetail['message'] | undefined;
          if (edited && typeof edited.id === 'number') {
            window.dispatchEvent(
              new CustomEvent<ChatMessageEditedDetail>(CHAT_WINDOW_EVENTS.messageEdited, {
                detail: { conversation_id: event.conversation_id, message: edited },
              }),
            );
          }
          // The edited message may be the list's preview line.
          scheduleReload();
          break;
        }

        case 'message_deleted': {
          const messageId = event.message_id;
          if (typeof messageId === 'number') {
            window.dispatchEvent(
              new CustomEvent<ChatMessageDeletedDetail>(CHAT_WINDOW_EVENTS.messageDeleted, {
                detail: { conversation_id: event.conversation_id, message_id: messageId },
              }),
            );
          }
          // A deleted message must not linger as the preview line.
          scheduleReload();
          break;
        }

        case 'conversation_created':
        case 'conversation_deleted':
          scheduleReload();
          break;
      }
    };
  });

  /* ─── Main effect — conversations + socket ──────────────────
   *
   * Everything about ONE connection lifetime lives in this effect's closure
   * (`disposed`, `socket`, the timers, the attempt counter), not in refs
   * shared across runs. That is what makes it safe under StrictMode's
   * mount → unmount → mount and across sign-out / sign-in: a socket created
   * by an earlier run can still fire `onclose` later, but it finds
   * `disposed === true` (or `socket !== ws`) and does nothing — it can never
   * null out, or schedule a reconnect over, the socket the current run owns.
   */

  useEffect(() => {
    if (!enabled) return;

    mountedRef.current = true;
    // Snapshot the timer map for the cleanup below — the ref's `.current`
    // could point elsewhere by the time cleanup runs (react-hooks/exhaustive-deps).
    const typingClearTimers = typingClearTimersRef.current;

    let disposed = false;
    let socket: WebSocket | null = null;
    let connecting = false;
    let attempt = 0;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let stableTimer: ReturnType<typeof setTimeout> | null = null;
    let everConnected = false;

    const clearReconnectTimer = () => {
      if (reconnectTimer !== null) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const scheduleReconnect = (immediately = false) => {
      if (disposed || reconnectTimer !== null) return;
      const delay = immediately ? 0 : Math.min(RECONNECT_BASE_MS * 2 ** attempt, RECONNECT_MAX_MS);
      attempt += 1;
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        void connect();
      }, delay);
    };

    const connect = async (): Promise<void> => {
      if (disposed || connecting || socket !== null) return;
      connecting = true;

      // A FRESH ticket for every attempt (they live 60 s and are single-purpose).
      let ticket: string;
      try {
        ticket = (await getWsTicket()).ticket;
      } catch (err) {
        connecting = false;
        if (disposed) return;
        // 401: the session is gone — client.ts has cleared it and is
        // navigating to sign-in. 403: this account may not use chat. Either
        // way there is nothing to reconnect for.
        if (err instanceof ApiError && (err.status === 401 || err.status === 403)) return;
        scheduleReconnect();
        return;
      }
      connecting = false;
      if (disposed) return;

      // nginx upgrades /api/ws/ and forwards to the API's /ws/chat.
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(
        `${protocol}//${window.location.host}/api/ws/chat?ticket=${encodeURIComponent(ticket)}`,
      );
      socket = ws;

      ws.onopen = () => {
        if (disposed || socket !== ws) return;
        // Only a connection that STAYS up resets the backoff — otherwise a
        // server that accepts and immediately closes would be retried at
        // full speed forever.
        stableTimer = setTimeout(() => {
          stableTimer = null;
          attempt = 0;
        }, STABLE_AFTER_MS);

        if (everConnected) {
          // Events were missed while disconnected: refresh the list and let
          // the open thread refetch.
          void loadConversations();
          window.dispatchEvent(new CustomEvent(CHAT_WINDOW_EVENTS.resync));
        }
        everConnected = true;
      };

      ws.onmessage = (event: MessageEvent<string>) => {
        if (disposed || socket !== ws) return;
        let parsed: ChatEvent;
        try {
          parsed = JSON.parse(event.data) as ChatEvent;
        } catch {
          return;
        }
        // Always call the latest handler via ref — never a stale closure
        handleWsEventRef.current?.(parsed);
      };

      ws.onclose = (event: CloseEvent) => {
        // A superseded or disposed socket closing late: not ours to act on.
        if (socket !== ws) return;
        socket = null;
        if (stableTimer !== null) {
          clearTimeout(stableTimer);
          stableTimer = null;
        }
        if (disposed) return;

        // Not entitled: stop for good (until the next sign-in).
        if (event.code === WS_CLOSE_NOT_ENTITLED) return;

        // Ticket rejected/expired: get a new one straight away — once. If
        // that keeps happening, fall back to the normal backoff.
        scheduleReconnect(event.code === WS_CLOSE_BAD_TICKET && attempt === 0);
      };

      // `onclose` always follows an error; it does the reconnecting.
      ws.onerror = () => undefined;
    };

    // The network came back: don't sit out the rest of a long backoff.
    const handleOnline = () => {
      if (disposed || socket !== null) return;
      clearReconnectTimer();
      attempt = 0;
      void connect();
    };
    window.addEventListener('online', handleOnline);

    void loadConversations();
    void connect();

    return () => {
      disposed = true;
      mountedRef.current = false;
      window.removeEventListener('online', handleOnline);

      clearReconnectTimer();
      if (stableTimer !== null) clearTimeout(stableTimer);
      if (reloadTimerRef.current !== null) {
        clearTimeout(reloadTimerRef.current);
        reloadTimerRef.current = null;
      }

      // Clear all typing timers
      typingClearTimers.forEach((t) => clearTimeout(t));
      typingClearTimers.clear();

      const ws = socket;
      socket = null;
      ws?.close(1000, 'Chat provider closed');

      // Nothing of this user's chat may outlive the session.
      setConversations([]);
      setTotalUnread(0);
      setTypingUsers(new Map());
      setIsLoading(false);
    };
  // Re-run only when the session (or its entitlement) changes.
  }, [enabled, user?.id, loadConversations]);

  /* ─── Actions ────────────────────────────────────────────── */

  const sendMessage = useCallback(async (conversationId: number, content: string): Promise<Message> => {
    const msg = await apiSendMessage(conversationId, content);
    // Optimistically update the conversation list preview
    setConversations((prev) => {
      const next = prev.map((c) => {
        if (c.id !== conversationId) return c;
        return {
          ...c,
          updated_at: msg.created_at,
          last_message: {
            content: msg.content,
            sender_name: msg.sender_name,
            created_at: msg.created_at,
          },
        };
      });
      return next.slice().sort(byUpdatedAt);
    });
    return msg;
  }, []);

  // markRead reads the current unread count from `conversationsRef` (declared
  // above), so it does not depend on `conversations` and is not recreated
  // every time the list changes.
  const markRead = useCallback(async (conversationId: number): Promise<void> => {
    const conv = conversationsRef.current.find((c) => c.id === conversationId);
    const prevUnread = conv?.unread_count ?? 0;
    if (prevUnread === 0) {
      // Nothing to mark — still call the API to ensure server state is consistent
      try { await apiMarkRead(conversationId); } catch { /* non-critical */ }
      return;
    }

    // Optimistic update
    setConversations((prev) =>
      prev.map((c) => (c.id === conversationId ? { ...c, unread_count: 0 } : c)),
    );
    setTotalUnread((t) => Math.max(0, t - prevUnread));

    try {
      await apiMarkRead(conversationId);
    } catch {
      // Revert
      setConversations((prev) =>
        prev.map((c) =>
          c.id === conversationId ? { ...c, unread_count: prevUnread } : c,
        ),
      );
      setTotalUnread((t) => t + prevUnread);
    }
  }, []);

  const sendTyping = useCallback((conversationId: number): void => {
    if (!mountedRef.current) return;
    const now = Date.now();
    const last = lastTypingSentRef.current.get(conversationId) ?? 0;
    // Throttle to once per 3 seconds
    if (now - last < 3000) return;
    lastTypingSentRef.current.set(conversationId, now);
    void sendTypingIndicator(conversationId).catch(() => undefined);
  }, []);

  /* ─── Context value ──────────────────────────────────────── */

  const value: ChatContextValue = {
    conversations,
    totalUnread,
    typingUsers,
    isLoading,
    sendMessage,
    markRead,
    sendTyping,
    refreshConversations,
  };

  return (
    <ChatContext.Provider value={value}>
      {children}
    </ChatContext.Provider>
  );
}
