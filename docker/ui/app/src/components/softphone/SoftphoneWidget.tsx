import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Grip,
  History,
  MessageSquareText,
  Phone,
  PhoneMissed,
  Settings,
  Users,
  Voicemail,
} from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import { useAuth } from '../../contexts/useAuth';
import { useChat } from '../../contexts/useChat';
import { createConversation } from '../../api/chat';
import { ApiError } from '../../api/client';
import { ucaasEntitled, voicemailEntitled } from '../auth/entitlements';
import { ErrorBoundary } from '../errors/ErrorBoundary';
import { SoftphoneErrorFallback } from '../errors/fallbacks';
import { NewConversationModal } from '../chat/NewConversationModal';
import { useToast } from '../ui/Toast';
import type { Conversation } from '../../types/chat';
import type { Extension } from '../../types/softphone';
import { ActiveCallView } from './ActiveCall';
import { CallHistory } from './CallHistory';
import { IncomingCallScreen, InCallBar } from './CallScreens';
import { ChatTab, type ChatTarget } from './ChatTab';
import { ContactList } from './ContactList';
import { DialPad } from './DialPad';
import { HubShortcuts } from './HubParts';
import { PhoneHeader, type DragHandlers } from './PhoneHeader';
import { PhoneTabBar, type PhoneTab } from './PhoneTabBar';
import { SettingsTab } from './SettingsTab';
import {
  HISTORY_BADGE_REFRESH_MS,
  callPartyName,
  countUnseenMissed,
  formatCallClock,
  markMissedSeen,
  useCallHistory,
  useMissedSeenAt,
  useRefreshHistoryAfterCall,
} from './hubData';
import {
  LAUNCHER_WIDTH_FALLBACK,
  clampPosition,
  defaultLauncherPosition,
  getViewport,
  launcherPositionFromPhone,
  launcherSize,
  loadSavedPosition,
  phonePositionFromLauncher,
  phoneSize,
  savePosition,
  snapToEdge,
  type Point,
  type Size,
} from './widgetGeometry';

/** The phone's tabs, in the order they appear. Contacts is where it opens. */
type HubTab = 'contacts' | 'chat' | 'dialpad' | 'history' | 'settings';
const HOME_TAB: HubTab = 'contacts';

/** Pointer travel under this is a click on the launcher, not a drag. */
const DRAG_THRESHOLD_PX = 5;

function countLabel(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * Public softphone entry point — the inner widget is isolated behind its own
 * ErrorBoundary so a render bug in the call CONTROLS can never white-screen a
 * page (and page boundaries, inversely, keep page crashes away from the
 * widget). The WebRTC session itself lives in SoftphoneContext ABOVE this
 * boundary, so an in-progress call keeps its audio; the fallback's "Restore"
 * remounts the controls fresh.
 *
 * NOTE: this wrapper adds NO hooks and must stay hook-free — the inner
 * component's hooks-above-early-returns invariant (React #310, 3 prior
 * incidents) is untouched.
 */
export function SoftphoneWidget() {
  return (
    <ErrorBoundary
      scope="softphone"
      fallback={(error, reset) => <SoftphoneErrorFallback error={error} onReset={reset} />}
    >
      <SoftphoneWidgetInner />
    </ErrorBoundary>
  );
}

/**
 * The hub: a launcher pill that opens a phone-style screen for the whole
 * unified-communications suite.
 *
 *   status header   who you are, extension + registration, your presence
 *   (return bar)    while a call is up and you are looking at something else
 *   screen          one of the five tabs, or the call screen over them
 *   tab bar         Contacts · Chat · Pad · History · Settings
 *
 * Calls and the tabs: a call that starts or rings takes the screen by itself.
 * Choosing a tab during a call "browses" (the call continues, the green bar
 * on top returns to it in one tap); a NEW call takes the screen again. An
 * incoming call covers everything, tab bar included, until it is answered or
 * declined.
 *
 * Styles: styles/softphone.css (`sp-*`). This component renders NO <audio>:
 * the far end of every call is played by the softphone's single remote-audio
 * sink in lib/verto.ts.
 *
 * EVERY hook is above the early returns (React #310).
 */
function SoftphoneWidgetInner() {
  const {
    connectionState,
    activeCall,
    incomingCall,
    presence,
    isExpanded,
    credentials,
    phoneLine,
    unreadVoicemailCount,
    setExpanded,
    setPresence,
    answerCall,
    rejectCall,
  } = useSoftphone();
  const { user, effectiveUser, isAdmin } = useAuth();
  const { conversations, totalUnread, refreshConversations } = useChat();
  const { toastErr } = useToast();
  const navigate = useNavigate();
  const idBase = useId();

  /* ─── What is on screen ──────────────────────────────────── */

  const [activeTab, setActiveTab] = useState<HubTab>(HOME_TAB);
  // The call the user stepped away from to look at a tab. A different (new)
  // call is not this one, so it takes the screen again without an effect.
  const [browsingCallId, setBrowsingCallId] = useState<string | null>(null);
  const [chatTarget, setChatTarget] = useState<ChatTarget | null>(null);
  const [showNewChat, setShowNewChat] = useState(false);
  // The contact whose conversation is being created (its button is disabled).
  const [messagingExtensionId, setMessagingExtensionId] = useState<number | null>(null);

  /* ─── Where it is on screen ──────────────────────────────── */

  const launcherRef = useRef<HTMLButtonElement>(null);
  const phoneRef = useRef<HTMLDivElement>(null);
  const [launcherWidth, setLauncherWidth] = useState<number>(LAUNCHER_WIDTH_FALLBACK);
  const [viewport, setViewport] = useState<Size>(getViewport);
  // The launcher's place (always snapped to an edge, persisted) ...
  const [launcherPos, setLauncherPos] = useState<Point>(() => {
    const saved = loadSavedPosition();
    const box = launcherSize(LAUNCHER_WIDTH_FALLBACK);
    return saved ? snapToEdge(saved, box) : defaultLauncherPosition(LAUNCHER_WIDTH_FALLBACK);
  });
  // ... and the phone's, only once the user has dragged the open phone.
  // Until then the phone opens from the launcher's corner.
  const [phonePos, setPhonePos] = useState<Point | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const dragOffset = useRef<Point>({ x: 0, y: 0 });
  const dragStart = useRef<Point>({ x: 0, y: 0 });
  // A drag of the launcher must not also count as the click that opens it.
  const suppressClickRef = useRef(false);
  // Where keyboard focus goes after the phone opens / closes by the user's hand.
  const focusAfterToggle = useRef<'phone' | 'launcher' | null>(null);

  const box: Size = isExpanded ? phoneSize(viewport) : launcherSize(launcherWidth);
  const position = clampPosition(
    isExpanded ? phonePos ?? phonePositionFromLauncher(launcherPos, launcherWidth, viewport) : launcherPos,
    box,
    viewport,
  );

  // The launcher's width follows its content (label, badges): measure it so
  // it snaps flush to the edge.
  useEffect(() => {
    const el = launcherRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      const width = el.offsetWidth;
      if (width <= 0) return;
      setLauncherWidth(width);
      setLauncherPos((prev) => snapToEdge(prev, launcherSize(width)));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [isExpanded]);

  // Follow the viewport (window resize, zoom, on-screen keyboard).
  useEffect(() => {
    const onResize = () => {
      const next = getViewport();
      setViewport(next);
      setLauncherPos((prev) => snapToEdge(prev, launcherSize(launcherRef.current?.offsetWidth ?? LAUNCHER_WIDTH_FALLBACK), next));
    };
    const target: Window | VisualViewport = window.visualViewport ?? window;
    target.addEventListener('resize', onResize);
    return () => target.removeEventListener('resize', onResize);
  }, []);

  /* ─── Dragging (the launcher, or the phone by its header) ── */

  const handleDragStart = useCallback(
    (clientX: number, clientY: number) => {
      dragOffset.current = { x: clientX - position.x, y: clientY - position.y };
      dragStart.current = { x: clientX, y: clientY };
      setIsDragging(true);
    },
    [position.x, position.y],
  );

  const handleDragMove = useCallback(
    (clientX: number, clientY: number) => {
      if (!isDragging) return;
      const next = clampPosition(
        { x: clientX - dragOffset.current.x, y: clientY - dragOffset.current.y },
        box,
        viewport,
      );
      if (isExpanded) {
        setPhonePos(next);
      } else if (Math.hypot(clientX - dragStart.current.x, clientY - dragStart.current.y) >= DRAG_THRESHOLD_PX) {
        setLauncherPos(next);
      }
    },
    [isDragging, isExpanded, box, viewport],
  );

  const handleDragEnd = useCallback(
    (clientX: number, clientY: number) => {
      if (!isDragging) return;
      setIsDragging(false);
      if (isExpanded) return;
      const moved = Math.hypot(clientX - dragStart.current.x, clientY - dragStart.current.y) >= DRAG_THRESHOLD_PX;
      if (!moved) return;
      // The launcher always comes to rest on the nearest side edge.
      suppressClickRef.current = true;
      const snapped = snapToEdge(
        { x: clientX - dragOffset.current.x, y: clientY - dragOffset.current.y },
        box,
        viewport,
      );
      setLauncherPos(snapped);
      savePosition(snapped);
    },
    [isDragging, isExpanded, box, viewport],
  );

  useEffect(() => {
    if (!isDragging) return;
    const onMouseMove = (e: MouseEvent) => handleDragMove(e.clientX, e.clientY);
    const onMouseUp = (e: MouseEvent) => handleDragEnd(e.clientX, e.clientY);
    document.addEventListener('mousemove', onMouseMove);
    document.addEventListener('mouseup', onMouseUp);
    return () => {
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
    };
  }, [isDragging, handleDragMove, handleDragEnd]);

  /* ─── Open / minimise ────────────────────────────────────── */

  const openPhone = useCallback(() => {
    // The phone opens on Contacts, from the launcher's corner.
    setActiveTab(HOME_TAB);
    setPhonePos(null);
    focusAfterToggle.current = 'phone';
    setExpanded(true);
  }, [setExpanded]);

  const minimizePhone = useCallback(() => {
    if (activeTab === 'history') markMissedSeen(user?.id);
    if (phonePos) {
      // The launcher lands where the dragged phone's bottom edge was.
      const next = launcherPositionFromPhone(phonePos, launcherWidth, viewport);
      setLauncherPos(next);
      savePosition(next);
    }
    setPhonePos(null);
    focusAfterToggle.current = 'launcher';
    setExpanded(false);
  }, [activeTab, user?.id, phonePos, launcherWidth, viewport, setExpanded]);

  // Move keyboard focus with the user's own open / minimise. (An incoming
  // call opens the phone too, but must not pull focus out of what the user
  // is typing in.)
  useEffect(() => {
    const wanted = focusAfterToggle.current;
    focusAfterToggle.current = null;
    if (wanted === 'phone' && isExpanded) {
      phoneRef.current?.querySelector<HTMLElement>('[role="tab"][tabindex="0"]')?.focus();
    } else if (wanted === 'launcher' && !isExpanded) {
      launcherRef.current?.focus();
    }
  }, [isExpanded]);

  /* ─── Tabs, chat, shortcuts ──────────────────────────────── */

  const activeCallId = activeCall?.id ?? null;

  const selectTab = useCallback(
    (tab: HubTab) => {
      // Entering History, or leaving it: its missed calls have been seen.
      if (tab === 'history' || activeTab === 'history') markMissedSeen(user?.id);
      setActiveTab(tab);
      // Choosing a tab during a call steps away from the call screen.
      setBrowsingCallId(activeCallId);
    },
    [activeTab, user?.id, activeCallId],
  );

  const openPage = useCallback(
    (path: string) => {
      minimizePhone();
      navigate(path);
    },
    [minimizePhone, navigate],
  );

  const showConversation = useCallback(
    (target: ChatTarget) => {
      setChatTarget(target);
      setActiveTab('chat');
      setBrowsingCallId(activeCallId);
    },
    [activeCallId],
  );

  /** Message a contact: their existing direct conversation, or a new one. */
  const messageContact = useCallback(
    async (ext: Extension) => {
      const userId = ext.user_id;
      if (userId == null) return;
      const existing = conversations.find(
        (c) => c.type === 'direct' && c.participants.some((p) => p.user_id === userId),
      );
      if (existing) {
        showConversation({ id: existing.id });
        return;
      }
      setMessagingExtensionId(ext.id);
      try {
        const created = await createConversation('direct', [userId]);
        refreshConversations();
        showConversation({ id: created.id, seed: created });
      } catch (err) {
        toastErr(err instanceof ApiError && err.message ? err.message : 'That conversation could not be started.');
      } finally {
        setMessagingExtensionId(null);
      }
    },
    [conversations, refreshConversations, showConversation, toastErr],
  );

  const handleConversationCreated = useCallback(
    (created: Conversation) => {
      refreshConversations();
      setShowNewChat(false);
      showConversation({ id: created.id, seed: created });
    },
    [refreshConversations, showConversation],
  );

  /* ─── Entitlements + badges ──────────────────────────────── */

  // The same predicate as the Chat page's route guard and the sidebar.
  const suiteEntitled = ucaasEntitled(effectiveUser, isAdmin);
  const hasVoicemail = voicemailEntitled(effectiveUser, isAdmin);
  const hasLine = credentials !== null;
  // A chat-only user: unified communications, no extension (the API's 404).
  const noPhoneLine = !hasLine && phoneLine === 'none';

  // Missed calls since the user last looked at History. The widget reads the
  // history itself (slowly) so the badge shows on the launcher too.
  const { data: history } = useCallHistory({
    enabled: hasLine && suiteEntitled,
    refetchInterval: HISTORY_BADGE_REFRESH_MS,
  });
  useRefreshHistoryAfterCall(activeCall);
  const missedSeenAt = useMissedSeenAt(user?.id);

  /* ─── Guards (after every hook) ──────────────────────────── */

  const hasActiveCall = activeCall !== null && activeCall.state !== 'ended';

  // UCaaS entitlement (the shared predicate — auth/entitlements.ts). A call
  // in progress always keeps its controls on screen, even if an admin
  // switches to the customer view of an account without UCaaS mid-call.
  if (!suiteEntitled && !hasActiveCall) return null;
  // No credentials and not connecting: hidden (403, an error, signed out),
  // EXCEPT a chat-only user, who still gets contacts and chat.
  if (!hasLine && connectionState === 'disconnected' && !noPhoneLine) return null;

  /* ─── Derived view state ─────────────────────────────────── */

  const isIncoming = incomingCall !== null;
  const callOnScreen = activeCall !== null && browsingCallId !== activeCall.id;
  const chatAvailable = suiteEntitled;
  const shownTab: HubTab = activeTab === 'chat' && !chatAvailable ? HOME_TAB : activeTab;
  const viewingHistory = isExpanded && !callOnScreen && !isIncoming && shownTab === 'history';

  const unreadChat = chatAvailable ? totalUnread : 0;
  const missedCalls = viewingHistory ? 0 : countUnseenMissed(history?.items, missedSeenAt);
  const voicemails = hasVoicemail ? unreadVoicemailCount : 0;

  const tabs: PhoneTab<HubTab>[] = [
    { id: 'contacts', label: 'Contacts', icon: <Users size={19} /> },
    ...(chatAvailable
      ? [{
          id: 'chat' as const,
          label: 'Chat',
          icon: <MessageSquareText size={19} />,
          badge: unreadChat,
          badgeLabel: countLabel(unreadChat, 'unread message', 'unread messages'),
        }]
      : []),
    { id: 'dialpad', label: 'Pad', icon: <Grip size={19} /> },
    {
      id: 'history',
      label: 'History',
      icon: <History size={19} />,
      badge: missedCalls,
      badgeTone: 'danger',
      badgeLabel: countLabel(missedCalls, 'missed call', 'missed calls'),
    },
    { id: 'settings', label: 'Settings', icon: <Settings size={19} /> },
  ];
  const tabId = (id: HubTab) => `${idBase}tab-${id}`;
  const panelId = (id: HubTab) => `${idBase}panel-${id}`;

  const displayName = credentials?.display_name || user?.name || 'Softphone';
  const callStatus = isIncoming ? 'ringing' : hasActiveCall ? 'on-call' : null;

  // Messaging a contact is the PERSON's own chat: only people of their own
  // customer (an administrator without a home customer: the server decides).
  const canMessage = (ext: Extension) =>
    ext.user_id != null && (user?.customer_id == null || ext.customer_id === user.customer_id);

  const drag: DragHandlers = {
    onMouseDown: (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      handleDragStart(e.clientX, e.clientY);
    },
    onTouchStart: (e) => {
      const touch = e.touches[0];
      if (touch) handleDragStart(touch.clientX, touch.clientY);
    },
    onTouchMove: (e) => {
      const touch = e.touches[0];
      if (touch) handleDragMove(touch.clientX, touch.clientY);
    },
    onTouchEnd: (e) => {
      const touch = e.changedTouches[0];
      if (touch) handleDragEnd(touch.clientX, touch.clientY);
    },
  };

  /* ─── Launcher wording ───────────────────────────────────── */

  const launcherState = isIncoming ? 'ringing' : hasActiveCall ? 'call' : 'idle';
  const launcherLabel = isIncoming
    ? callPartyName(incomingCall)
    : hasActiveCall
      ? callPartyName(activeCall)
      : noPhoneLine ? 'Chat' : 'Softphone';
  const launcherSub = isIncoming
    ? 'Incoming call'
    : hasActiveCall
      ? activeCall.state === 'active' ? formatCallClock(activeCall.duration) : activeCall.held ? 'On hold' : 'Calling…'
      : null;
  const launcherTone =
    isIncoming || hasActiveCall || connectionState === 'registered' ? 'ok'
    : connectionState === 'error' ? 'danger'
    : connectionState === 'connecting' || connectionState === 'connected' ? 'warn'
    : undefined;
  const launcherAria = [
    isIncoming ? `Incoming call from ${launcherLabel}. Open softphone` : hasActiveCall ? `On a call with ${launcherLabel}. Open softphone` : 'Open softphone',
    unreadChat > 0 ? countLabel(unreadChat, 'unread message', 'unread messages') : null,
    missedCalls > 0 ? countLabel(missedCalls, 'missed call', 'missed calls') : null,
    voicemails > 0 ? countLabel(voicemails, 'new voicemail', 'new voicemails') : null,
  ].filter(Boolean).join(', ');

  /* ─── Render ─────────────────────────────────────────────── */

  return (
    <>
      <div
        className="sp-root"
        data-dragging={isDragging}
        style={{ transform: `translate(${position.x}px, ${position.y}px)` }}
      >
        {isExpanded ? (
          <div
            ref={phoneRef}
            className="sp-phone"
            data-state={isIncoming ? 'ringing' : undefined}
            role="region"
            aria-label="Softphone"
            style={{ width: box.width, height: box.height }}
          >
            <div className="sp-screen">
              <PhoneHeader
                name={displayName}
                extension={credentials?.extension ?? null}
                connectionState={connectionState}
                presence={presence}
                onPresence={(status) => void setPresence(status)}
                callStatus={callStatus}
                onMinimize={minimizePhone}
                drag={drag}
              />

              {isIncoming ? (
                <IncomingCallScreen
                  call={incomingCall}
                  onAnswer={() => void answerCall()}
                  onDecline={rejectCall}
                />
              ) : (
                <>
                  {activeCall !== null && !callOnScreen && (
                    <InCallBar call={activeCall} onReturn={() => setBrowsingCallId(null)} />
                  )}

                  <div className="sp-view">
                    {callOnScreen ? (
                      <section aria-label="Current call" style={{ display: 'contents' }}>
                        <ActiveCallView />
                      </section>
                    ) : (
                      <div
                        // Keyed by tab: each tab mounts fresh and plays the view transition.
                        key={shownTab}
                        id={panelId(shownTab)}
                        role="tabpanel"
                        aria-labelledby={tabId(shownTab)}
                        tabIndex={-1}
                        className={shownTab === 'chat' ? 'sp-panel sp-panel--flush' : shownTab === 'settings' ? 'sp-panel' : 'sp-panel sp-panel--fixed'}
                      >
                        {shownTab === 'contacts' && (
                          <ContactList
                            shortcuts={<HubShortcuts variant="tiles" onOpen={openPage} />}
                            onMessage={chatAvailable ? (ext) => void messageContact(ext) : undefined}
                            canMessage={canMessage}
                            messagingExtensionId={messagingExtensionId}
                          />
                        )}
                        {shownTab === 'chat' && (
                          <ChatTab target={chatTarget} onTarget={setChatTarget} onNewChat={() => setShowNewChat(true)} />
                        )}
                        {shownTab === 'dialpad' && <DialPad noPhoneLine={noPhoneLine} />}
                        {shownTab === 'history' && <CallHistory noPhoneLine={noPhoneLine} />}
                        {shownTab === 'settings' && <SettingsTab noPhoneLine={noPhoneLine} onOpen={openPage} />}
                      </div>
                    )}
                  </div>

                  <PhoneTabBar
                    tabs={tabs}
                    selected={callOnScreen ? null : shownTab}
                    fallbackFocus={shownTab}
                    onSelect={selectTab}
                    tabId={tabId}
                    panelId={panelId}
                  />
                </>
              )}
            </div>
          </div>
        ) : (
          <button
            ref={launcherRef}
            type="button"
            className="sp-launcher"
            data-state={launcherState}
            aria-label={launcherAria}
            aria-expanded={false}
            onMouseDown={(e) => {
              if (e.button !== 0) return;
              handleDragStart(e.clientX, e.clientY);
            }}
            onTouchStart={drag.onTouchStart}
            onTouchMove={drag.onTouchMove}
            onTouchEnd={drag.onTouchEnd}
            onClick={() => {
              // The click that ends a drag is not a request to open.
              if (suppressClickRef.current) {
                suppressClickRef.current = false;
                return;
              }
              openPhone();
            }}
          >
            <span className="sp-launcher__icon" aria-hidden="true">
              {noPhoneLine ? <MessageSquareText size={17} /> : <Phone size={17} />}
            </span>
            <span className="sp-launcher__label">
              {launcherLabel}
              {launcherSub && <span className="sp-launcher__sub">{launcherSub}</span>}
            </span>
            {!noPhoneLine && <span className="sp-dot" data-tone={launcherTone} data-pulse={isIncoming} aria-hidden="true" />}
            {(unreadChat > 0 || missedCalls > 0 || voicemails > 0) && (
              <span className="sp-chips" aria-hidden="true">
                {unreadChat > 0 && (
                  <span className="sp-chip"><MessageSquareText size={12} />{unreadChat > 99 ? '99+' : unreadChat}</span>
                )}
                {missedCalls > 0 && (
                  <span className="sp-chip" data-tone="danger"><PhoneMissed size={12} />{missedCalls > 99 ? '99+' : missedCalls}</span>
                )}
                {voicemails > 0 && (
                  <span className="sp-chip" data-tone="violet"><Voicemail size={12} />{voicemails > 99 ? '99+' : voicemails}</span>
                )}
              </span>
            )}
          </button>
        )}
      </div>

      {/* Outside the transformed root: a fixed overlay must not inherit it. */}
      {showNewChat && (
        <NewConversationModal onClose={() => setShowNewChat(false)} onCreated={handleConversationCreated} />
      )}
    </>
  );
}
