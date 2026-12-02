import { useState, useEffect, useCallback, type CSSProperties, type FormEvent } from 'react';
import { NavLink, useLocation, useNavigate } from 'react-router-dom';
import { cn } from '../../utils/cn';
import { useAuth } from '../../contexts/useAuth';
import { useSoftphone } from '../../contexts/useSoftphone';
import { useChat } from '../../contexts/useChat';
import { PresenceIndicator } from '../softphone/PresenceIndicator';
import type { PresenceStatus } from '../../types/softphone';
import { ApiError } from '../../api/client';
import { ucaasEntitled, voicemailEntitled } from '../auth/entitlements';
import { consumeLoginRedirect } from '../auth/loginRedirect';
import {
  IconRCF, IconTrunk,
  IconAdmin, IconSignal, IconTroubleshoot, IconVoicemail,
} from '../icons/ProductIcons';
import {
  Package, Shield, ChevronDown, Eye, EyeOff, Server, BookOpen, FolderOpen, MessageCircle, RadioTower,
  Mic, ListOrdered, Waves, Video, Webhook, Workflow, CalendarDays, Bot, Hash, Route, Wallet,
  LayoutDashboard, SlidersHorizontal, LogOut, Menu, X,
} from 'lucide-react';
import { AccessRequestForm } from './AccessRequestForm';
// Shared product-guide registry — the single source of truth for the public
// /docs hub grid AND the Documentation nav group below, so they never drift.
import { GUIDES } from '../../pages/docs/guides/registry';
import { T } from '../../styles/theme';
import { ThemeToggle } from './ThemeToggle';

/* ─────────────────────────────────────────────────────────────
   The shell is the PRODUCTION sidebar (RCF-V1): every row, group, banner
   and footer is a class in styles/app-shell.css (`sb-*`), and the only
   inline colour is each row's product accent (`--sb-accent`, a
   --t-sb-accent-* token). Light = a white daylight panel; dark = the
   original dark shell. What differs from production is the NAV CONTENT:
   this branch carries every product (RCF, SIP Trunks, Programmable Voice,
   Billing, Voicemail, Unified Comms, Voice Operations, the admin suite).
   The few extra rules those need (nested rows, presence menu) are the
   `sbx-*` classes in styles/unified-extras.css.
   ───────────────────────────────────────────────────────────── */

/* ─── Types ───────────────────────────────────────────────── */

/** Product accent of a live nav row (active wash, icon, dot). */
type SidebarAccent = 'azure' | 'green' | 'amber';

const ACCENT_VAR: Record<SidebarAccent, string> = {
  azure: T.sbAccentAzure,
  green: T.sbAccentGreen,
  amber: T.sbAccentAmber,
};

interface NavItemDef {
  label: string;
  to: string;
  accent: SidebarAccent;
  icon: React.ReactNode;
  accountTypes?: string[];
  adminOnly?: boolean;
  /** Custom active-match function. When provided, overrides NavLink's default isActive. */
  isActiveFn?: (pathname: string) => boolean;
  /** Small count pill after the label (unread voicemail / chat); hidden at 0. */
  badge?: number;
}

/* ─── Nav item definitions ────────────────────────────────── */

/** UCaaS account types — shared by the Communications and Voice Operations
 *  groups. `rcf` is intentionally absent so the shared accountTypes filter
 *  (passesAccountType) excludes RCF accounts from every UCaaS surface. */
const COMMS_ACCOUNT_TYPES = ['ucaas', 'hybrid'];

const allProductNavItems: NavItemDef[] = [
  { label: 'RCF', icon: <IconRCF size={18} />, to: '/rcf', accent: 'azure', accountTypes: ['rcf', 'hybrid'] },
  // SIP Trunks — trunk/hybrid product. The customer portal page (/trunks) is a
  // placeholder shell today, but the route exists; admins/support see it via
  // passesAccountType. RCF fails the accountTypes filter, so it never appears.
  { label: 'SIP Trunks', icon: <IconTrunk size={16} />, to: '/trunks', accent: 'azure', accountTypes: ['trunk', 'hybrid'] },
  // Programmable Voice — api/hybrid product. The single API-Calling surface: the
  // customer's programmable numbers + their webhook programming + signing secret.
  // (The former "API DIDs" item was merged in — same numbers, one page.)
  // RequireProgrammableVoice guards the route; RCF fails the accountTypes filter,
  // so it never appears for them.
  { label: 'Programmable Voice', icon: <Webhook size={16} strokeWidth={1.9} />, to: '/programmable-voice', accent: 'azure', accountTypes: ['api', 'hybrid'] },
  // Billing & Payments — a UNIVERSAL surface (every account type carries a
  // prepaid balance), so no accountTypes filter: it shows for all authenticated
  // customers AND admins. This is the customer-facing payments demo page
  // (balance/ledger/methods/auto-recharge/machine-payment rails). RCF stays
  // simple elsewhere, but billing is legitimately theirs to see.
  { label: 'Billing & Payments', icon: <Wallet size={16} strokeWidth={1.9} />, to: '/billing', accent: 'azure' },
  // The legacy /ivr drag-and-drop builder was retired; IVR editing now lives in
  // the admin-only Call Flow Builder (/flows, `flowsItem` below).
];

/* ─── Voice Operations nav items (UCaaS media/control plane) ───
 * Net-new media/control surfaces (live calls, recordings, queues, media
 * streams, live conferences). Double-gated exactly like the Communications
 * group: every item carries accountTypes: ['ucaas','hybrid'] AND the whole group
 * only renders when `hasUcaas` is true — so an `rcf` account never sees any of
 * it (C-10 / feedback_rcf_simplicity), and RequireUcaas blocks direct-URL access.
 */
const allVoiceOpsNavItems: NavItemDef[] = [
  { label: 'Live Calls',       icon: <RadioTower size={15} strokeWidth={1.8} />,  to: '/live-calls',        accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Recordings',       icon: <Mic size={15} strokeWidth={1.8} />,         to: '/recordings',        accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Queues',           icon: <ListOrdered size={15} strokeWidth={1.8} />, to: '/queues',            accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Media Streams',    icon: <Waves size={15} strokeWidth={1.8} />,       to: '/media-streams',     accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Live Conferences', icon: <Video size={15} strokeWidth={1.8} />,       to: '/conferences/live',  accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
];

/* ─── Unified Comms — ONE expandable PRODUCT item (not its own section) ───────
 * "Unified Comms" lives in the Products list directly under Programmable Voice.
 * Clicking it navigates to /communications; it expands to reveal Chat / Meetings /
 * Documents / Voicemail (allCommsNavItems below) as nested children. EVERY item is
 * tagged accountTypes: ['ucaas','hybrid'] so the shared filter (passesAccountType)
 * excludes `rcf`; the whole thing is also gated on `hasUcaas` at render time
 * (C-10 / feedback_rcf_simplicity).
 */
const unifiedCommsItem: NavItemDef = {
  label: 'Unified Comms', icon: <MessageCircle size={16} strokeWidth={1.9} />, to: '/communications', accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES,
};

const allCommsNavItems: NavItemDef[] = [
  { label: 'Chat',           icon: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.6} style={{ width: 15, height: 15 }}><path d="M8.625 12a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0Zm0 0H8.25m4.125 0a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0Zm0 0H12m4.125 0a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0Zm0 0h-.375M21 12c0 4.556-4.03 8.25-9 8.25a9.764 9.764 0 0 1-2.555-.337A5.972 5.972 0 0 1 5.41 20.97a5.969 5.969 0 0 1-.474-.065 4.48 4.48 0 0 0 .978-2.025c.09-.457-.133-.901-.467-1.226C3.93 16.178 3 14.189 3 12c0-4.556 4.03-8.25 9-8.25s9 3.694 9 8.25Z" strokeLinecap="round" strokeLinejoin="round" /></svg>, to: '/chat', accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Meetings',       icon: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.6} style={{ width: 15, height: 15 }}><path d="m15.75 10.5 4.72-4.72a.75.75 0 0 1 1.28.53v11.38a.75.75 0 0 1-1.28.53l-4.72-4.72M4.5 18.75h9a2.25 2.25 0 0 0 2.25-2.25v-9a2.25 2.25 0 0 0-2.25-2.25h-9A2.25 2.25 0 0 0 2.25 7.5v9a2.25 2.25 0 0 0 2.25 2.25Z" strokeLinecap="round" strokeLinejoin="round" /></svg>, to: '/conference', accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Calendar',       icon: <CalendarDays size={15} strokeWidth={1.8} />, to: '/calendar', accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
  { label: 'Documents',      icon: <FolderOpen size={14} strokeWidth={1.8} />, to: '/documents', accent: 'azure', accountTypes: COMMS_ACCOUNT_TYPES },
];

/* ─── Voicemail — standalone encrypted product (sits directly above Unified Comms) ──
 * Visual Voicemail is its own encrypted product with mailbox-centric provisioning,
 * entitled via `customers.voicemail_enabled` (now surfaced on the /auth/me + login
 * user payload as `User.voicemail_enabled`, exactly like `ucaas_enabled`).
 *
 * Visibility (see `showVoicemail` in Sidebar): the item appears when the customer
 * carries the voicemail entitlement OR the legacy UCaaS/admin condition holds — so
 * existing UCaaS/hybrid customers and admins keep seeing it, AND any customer with
 * the entitlement now sees it regardless of account_type. An RCF customer with
 * NEITHER the entitlement nor UCaaS still sees nothing (C-10 / RCF simplicity).
 * Carries the unread-voicemail badge. NOTE: accountTypes is intentionally omitted
 * so the entitlement (not account_type) is the sole product gate. */
const voicemailItem: NavItemDef = {
  label: 'Voicemail', icon: <IconVoicemail size={15} />, to: '/voicemail', accent: 'azure',
};

/* ─── Presence config ─────────────────────────────────────── */

const PRESENCE_OPTIONS: { value: PresenceStatus; label: string; color: string }[] = [
  { value: 'available', label: 'Available',      color: T.okSolid },
  { value: 'away',      label: 'Away',           color: T.warnSolid },
  { value: 'busy',      label: 'Busy',           color: T.dangerSolid },
  { value: 'dnd',       label: 'Do Not Disturb', color: T.dangerSolid },
  { value: 'offline',   label: 'Appear Offline', color: T.neutralSolid },
];

/* ─── Documentation nav items ─────────────────────────────────
 * The Documentation group lists a link to the /docs hub plus every product
 * guide, derived from the SHARED guide registry (docs/guides/registry.ts) so the
 * hub grid and this nav never drift. These are PUBLIC content routes (outside
 * RequireAuth), so the group also renders for logged-out prospects (see the
 * unauthenticated branch below). Each item's icon is the product's registry icon;
 * its colour is the product accent. */
const docNavItems: NavItemDef[] = [
  { label: 'All Guides', icon: <BookOpen size={16} strokeWidth={1.9} />, to: '/docs', accent: 'azure' },
  ...GUIDES.map((g): NavItemDef => ({
    label: g.title,
    icon: <g.icon size={16} strokeWidth={1.7} />,
    to: `/docs/${g.slug}`,
    accent: 'azure',
  })),
];

/* ─── localStorage helpers ────────────────────────────────── */

const LS_KEY = 'sidebar_groups_open';

function loadGroupState(): Record<string, boolean> {
  try {
    const raw = localStorage.getItem(LS_KEY);
    return raw ? (JSON.parse(raw) as Record<string, boolean>) : {};
  } catch {
    return {};
  }
}

function saveGroupState(state: Record<string, boolean>): void {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(state));
  } catch {
    // ignore quota errors
  }
}

/* ─── Brand lockup — the landing nav's cube mark + wide wordmark ── */

/**
 * The transparent cube cut-out (crag-mark.*) + "GRANITE CRAG" set wide,
 * as on the landing page's top nav. Legible on the white light-theme
 * panel and on the dark shell alike (the old /crag.png is a dark square).
 */
function BrandLockup() {
  return (
    <>
      <picture>
        <source srcSet="/crag-mark.webp" type="image/webp" />
        <img src="/crag-mark.png" alt="" className="sb-brand-mark" width={32} height={32} decoding="async" />
      </picture>
      <span className="sb-wordmark">
        <span className="sb-wordmark-dim">GRANITE</span> CRAG
      </span>
    </>
  );
}

/* ─── Inline button spinner ───────────────────────────────── */

function SpinnerInline() {
  // Ring + arc in the label colour (currentColor = white on the azure button).
  return (
    <svg viewBox="0 0 24 24" fill="none" className="sb-spin" aria-hidden="true">
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity={0.25} strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

/* ─── SidebarLoginForm ────────────────────────────────────── */

function SidebarLoginForm() {
  const { login } = useAuth();

  // All hooks declared unconditionally at the top — React #310 prevention
  const navigate = useNavigate();
  const location = useLocation();
  const [email, setEmail]           = useState('');
  const [password, setPassword]     = useState('');
  const [error, setError]           = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    setIsSubmitting(true);

    try {
      await login(email.trim(), password);
      // On success the AuthContext updates isAuthenticated → Sidebar re-renders
      // automatically showing the nav. If RequireAuth bounced the user here
      // from a protected deep link, `state.from` carries the intended
      // destination — honour it; otherwise stay put on the homepage.
      const target = consumeLoginRedirect(location.state);
      if (target) navigate(target, { replace: true });
    } catch (err) {
      if (err instanceof ApiError) {
        setError(
          err.status === 401
            ? 'Invalid email or password.'
            : (err.message || 'An unexpected error occurred.'),
        );
      } else {
        setError('Unable to connect. Check your network.');
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div className="sb-login">
      <p className="sb-login-title">Sign In</p>

      <form onSubmit={handleSubmit} noValidate className="sb-login-form">
        <input
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="Email"
          aria-label="Email"
          className="sb-login-field"
        />

        <input
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="Password"
          aria-label="Password"
          className="sb-login-field"
        />

        {error && (
          <div role="alert" className="sb-login-error">
            {error}
          </div>
        )}

        <button type="submit" disabled={isSubmitting} className="sb-login-submit">
          {isSubmitting ? (
            <>
              <SpinnerInline />
              Signing in…
            </>
          ) : (
            'Sign In'
          )}
        </button>
      </form>
    </div>
  );
}

/* ─── SidebarNavItem ──────────────────────────────────────── */

interface SidebarNavItemProps {
  item: NavItemDef;
  onNavigate?: () => void;
  small?: boolean;
}

function SidebarNavItem({ item, onNavigate, small }: SidebarNavItemProps) {
  const location = useLocation();
  const customActive = item.isActiveFn ? item.isActiveFn(location.pathname) : undefined;
  // The row's product accent, consumed by every active/hover rule in CSS.
  const accentStyle = { '--sb-accent': ACCENT_VAR[item.accent] } as CSSProperties;

  return (
    <NavLink
      to={item.to}
      end={!item.isActiveFn}
      onClick={onNavigate}
      className={({ isActive: routerActive }) =>
        cn(
          'sb-nav-row',
          small && 'sb-nav-row--small',
          (customActive ?? routerActive) && 'sb-nav-row--active',
        )
      }
      style={accentStyle}
    >
      {({ isActive: routerActive }) => {
        const isActive = customActive ?? routerActive;
        return (
          <>
            <span className="sb-nav-icon">{item.icon}</span>
            <span className="sb-nav-label">{item.label}</span>
            {item.badge !== undefined && item.badge > 0 && (
              <span className="sb-count" aria-label={`${item.badge} unread`}>
                {item.badge > 99 ? '99+' : item.badge}
              </span>
            )}
            {isActive && <span className="sb-dot" aria-hidden="true" />}
          </>
        );
      }}
    </NavLink>
  );
}

/* ─── ExpandableNavItem — a product row with nested child rows ─── */

interface ExpandableNavItemProps {
  item: NavItemDef;
  isOpen: boolean;
  onToggle: () => void;
  onNavigate?: () => void;
  children: React.ReactNode;
}

/**
 * A normal product row (click → the product's page) with a chevron button
 * that opens its nested children (Unified Comms → Chat / Meetings / …).
 */
function ExpandableNavItem({ item, isOpen, onToggle, onNavigate, children }: ExpandableNavItemProps) {
  return (
    <div className="sbx-expand">
      <div className="sbx-expand-head">
        <SidebarNavItem item={item} onNavigate={onNavigate} small />
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={isOpen}
          aria-label={`Toggle ${item.label}`}
          className="sbx-expand-toggle"
        >
          <ChevronDown
            size={12}
            strokeWidth={2.5}
            aria-hidden="true"
            className={cn('sb-group-chevron', !isOpen && 'sb-group-chevron--closed')}
          />
        </button>
      </div>
      <div className={cn('sb-group-panel', !isOpen && 'sb-group-panel--closed')}>
        <div className="sb-group-list sbx-expand-list">{children}</div>
      </div>
    </div>
  );
}

/* ─── CollapsibleGroup ────────────────────────────────────── */

interface CollapsibleGroupProps {
  id: string;
  label: string;
  icon: React.ReactNode;
  isOpen: boolean;
  onToggle: (id: string) => void;
  children: React.ReactNode;
  /** When provided: first click expands the group (if collapsed), second click navigates here. */
  to?: string;
  /** Darkened header for the pre-launch (Coming Soon) group. */
  muted?: boolean;
}

function CollapsibleGroup({ id, label, icon, isOpen, onToggle, children, to, muted = false }: CollapsibleGroupProps) {
  const navigate = useNavigate();

  const handleClick = () => {
    if (to && isOpen) {
      // Group is already open — navigate to the landing page
      navigate(to);
    } else {
      // Collapsed or no `to` — just toggle
      onToggle(id);
    }
  };

  return (
    <div className="sb-group">
      {/* Group header — resting/hover colours live in CSS (.sb-group-head) */}
      <button
        type="button"
        onClick={handleClick}
        aria-expanded={isOpen}
        title={to && isOpen ? `Go to ${label}` : undefined}
        className={muted ? 'sb-group-head sb-group-head--muted' : 'sb-group-head'}
      >
        <span className="sb-group-head-icon">{icon}</span>
        <span className="sb-group-head-label">{label}</span>
        {/* Small arrow indicator when this group is navigable and expanded */}
        {to && isOpen && (
          <svg
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth={2}
            strokeLinecap="round"
            strokeLinejoin="round"
            className="sb-group-go"
            aria-hidden="true"
          >
            <path d="M4 12 12 4M12 4H5M12 4v7" />
          </svg>
        )}
        <ChevronDown
          size={12}
          strokeWidth={2.5}
          aria-hidden="true"
          className={cn('sb-group-chevron', !isOpen && 'sb-group-chevron--closed')}
        />
      </button>

      {/* Animated content panel */}
      <div className={cn('sb-group-panel', !isOpen && 'sb-group-panel--closed')}>
        <div className="sb-group-list">
          {children}
        </div>
      </div>
    </div>
  );
}

/* ─── SubGroupLabel — simple static divider, not collapsible ── */

function SubGroupLabel({ label }: { label: string }) {
  return <div className="sb-subhead">{label}</div>;
}

/* ─── Sidebar ─────────────────────────────────────────────── */

interface SidebarProps {
  /** Desktop collapse (AppLayout owns the state + the toggle tab). Slides the
      sidebar off-canvas at ≥768px only — the mobile drawer is unaffected. */
  collapsed?: boolean;
}

export function Sidebar({ collapsed = false }: SidebarProps) {
  // All hooks must be declared unconditionally at the top, before any
  // derived values, conditionals, or early returns — React tracks hooks by
  // call order and will throw error #310 if the count changes between renders.
  const [mobileOpen, setMobileOpen] = useState(false);
  const [showPresenceMenu, setShowPresenceMenu] = useState(false);
  const [groupOpen, setGroupOpen] = useState<Record<string, boolean>>(() => {
    const stored = loadGroupState();
    return {
      products:          stored.products          ?? true,
      unifiedComms:      stored.unifiedComms      ?? true,
      voiceOps:          stored.voiceOps          ?? true,
      documentation:     stored.documentation     ?? true,
      administration:    stored.administration    ?? false,
    };
  });
  const navigate = useNavigate();
  const location = useLocation();
  const { user, isAuthenticated, isAdmin, isActualAdmin, customerViewMode, toggleCustomerView, logout } = useAuth();
  // UCaaS context hooks — providers wrap the whole app, so these are always
  // available (even when unauthenticated). Declared unconditionally at the top
  // alongside the other hooks to satisfy the React rules-of-hooks (#310).
  const { presence, setPresence, unreadVoicemailCount, credentials } = useSoftphone();
  const { totalUnread: unreadChatCount } = useChat();

  /* ── Access flags ──────────────────────────────────────── */

  const isSupport = user?.role === 'readonly';
  const showAdmin = isAdmin || isSupport;

  // UCaaS gating — the SHARED `ucaasEntitled` predicate (auth/entitlements.ts),
  // the same source of truth RequireUcaas uses, so the nav can never show a
  // route its guard bounces. Admins always see the UCaaS surfaces (Voice Ops +
  // Communications). `isAdmin` here is `isActualAdmin && !customerViewMode`
  // (AuthContext), so when an admin "views as customer" the bypass collapses
  // and the preview reflects the customer's real surface. RCF accounts are
  // excluded inside the predicate — hasUcaas is always false for an RCF
  // customer. This preserves C-10 (RCF must see zero UCaaS surface).
  const hasUcaas = ucaasEntitled(user, isAdmin);

  // Voicemail visibility — its own entitlement (shared `voicemailEntitled`,
  // the predicate RequireVoicemail guards /voicemail with), narrowed for nav
  // DISPLAY: legacy UCaaS accounts only surface the item once an extension is
  // provisioned (`credentials`) or for admins. Because this is a strict subset
  // of the route predicate, a visible nav item is always reachable. An RCF
  // customer with neither flag still sees nothing (C-10 / RCF simplicity).
  const showVoicemail =
    voicemailEntitled(user, isAdmin) &&
    (user?.voicemail_enabled === true || Boolean(credentials) || isAdmin);

  /* ── Shared account-type predicate ─────────────────────── */

  const passesAccountType = (item: NavItemDef): boolean => {
    if (isAdmin || isSupport) return true;
    if (item.adminOnly) return false;
    if (item.accountTypes && user?.account_type) {
      return item.accountTypes.includes(user.account_type);
    }
    return !item.accountTypes;
  };

  /* ── Product items filtered by role/account_type ───────── */

  const productNavItems = allProductNavItems.filter(passesAccountType);

  // Comms items are double-gated: the per-item accountTypes filter below, plus
  // the `hasUcaas` group guard at render time. Both exclude `rcf`.
  const commsNavItems = allCommsNavItems.filter(passesAccountType);

  // Voice Operations items — same double-gating as comms (accountTypes filter +
  // `hasUcaas` group guard). RCF is excluded by both.
  const voiceOpsNavItems = allVoiceOpsNavItems.filter(passesAccountType);

  // Auto-expand group when current route lives inside it
  useEffect(() => {
    const path = location.pathname;

    const productPaths = productNavItems.map((i) => i.to);
    const commPaths    = ['/communications', '/chat', '/conference', '/calendar', '/documents', '/voicemail'];
    // '/conferences/live' lives in Voice Ops; '/conference' (singular) is Comms.
    const voiceOpsPaths = ['/live-calls', '/recordings', '/queues', '/media-streams', '/conferences/live'];
    const adminPaths   = ['/admin', '/call-quality', '/admin/platform', '/admin/payments', '/troubleshooting', '/flows'];
    const docPaths     = docNavItems.map((i) => i.to);
    const inProducts = productPaths.some((p) => path === p || path.startsWith(p + '/'));
    const inComms    = commPaths.some((p) => path === p || path.startsWith(p + '/'));
    const inVoiceOps = voiceOpsPaths.some((p) => path === p || path.startsWith(p + '/'));
    const inAdmin    = adminPaths.some((p) => path === p || path.startsWith(p + '/'));
    const inDocs     = docPaths.some((p) => path === p || path.startsWith(p + '/'));

    setGroupOpen((prev) => {
      const next = { ...prev };
      if (inProducts && !prev.products)       next.products       = true;
      if (inComms    && !prev.unifiedComms)   next.unifiedComms   = true;
      if (inVoiceOps && !prev.voiceOps)       next.voiceOps       = true;
      if (inAdmin    && !prev.administration) next.administration = true;
      if (inDocs     && !prev.documentation)  next.documentation  = true;
      // Comms routes live under the Products group, so keep it open too.
      if (inComms    && !prev.products)       next.products       = true;
      if (next.products       === prev.products &&
          next.unifiedComms   === prev.unifiedComms &&
          next.voiceOps       === prev.voiceOps &&
          next.administration === prev.administration &&
          next.documentation  === prev.documentation) {
        return prev;
      }
      return next;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  // Escape closes the mobile drawer.
  useEffect(() => {
    if (!mobileOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMobileOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [mobileOpen]);

  // Click-away / Escape closes the presence menu.
  useEffect(() => {
    if (!showPresenceMenu) return;
    const close = () => setShowPresenceMenu(false);
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') close(); };
    window.addEventListener('click', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [showPresenceMenu]);

  const toggleGroup = useCallback((id: string) => {
    setGroupOpen((prev) => {
      const next = { ...prev, [id]: !prev[id] };
      saveGroupState(next);
      return next;
    });
  }, []);

  /* ── Misc ──────────────────────────────────────────────── */

  const handleBrandClick = () => { navigate('/'); setMobileOpen(false); };
  const closeMobile = () => setMobileOpen(false);

  const displayName  = user?.name || user?.email?.split('@')[0] || '';
  const displayEmail = user?.email ?? '';
  const contextLabel = user?.customer_name ?? null;

  /* ── Admin items ───────────────────────────────────────── */

  const customersItem: NavItemDef   = {
    label: 'Customer Management', to: '/admin/customers', accent: 'azure', icon: <IconAdmin />,
    isActiveFn: (p) => p.startsWith('/admin') && !p.startsWith('/admin/platform'),
  };
  // The three leapfrog surfaces live as tabs INSIDE the Platform shell but get
  // their own prominent nav items. Platform Management stays highlighted for the
  // routine platform tabs (carriers/cdrs/…) but NOT for the three leapfrog paths,
  // so exactly one item lights up at a time.
  const platformItem: NavItemDef    = {
    label: 'Platform Management', to: '/admin/platform', accent: 'azure', icon: <Server size={15} strokeWidth={1.7} />,
    isActiveFn: (p) =>
      p.startsWith('/admin/platform') &&
      !p.startsWith('/admin/platform/ai-agents') &&
      !p.startsWith('/admin/platform/toll-free') &&
      !p.startsWith('/admin/platform/lco'),
  };
  const aiAgentsItem: NavItemDef    = {
    label: 'AI Voice Agents', to: '/admin/platform/ai-agents', accent: 'azure', icon: <Bot size={15} strokeWidth={1.7} />,
    isActiveFn: (p) => p.startsWith('/admin/platform/ai-agents'),
  };
  const tollFreeItem: NavItemDef    = {
    label: 'Toll-Free / RespOrg', to: '/admin/platform/toll-free', accent: 'azure', icon: <Hash size={15} strokeWidth={1.7} />,
    isActiveFn: (p) => p.startsWith('/admin/platform/toll-free'),
  };
  const lcoItem: NavItemDef         = {
    label: 'Least-Cost Outbound', to: '/admin/platform/lco', accent: 'azure', icon: <Route size={15} strokeWidth={1.7} />,
    isActiveFn: (p) => p.startsWith('/admin/platform/lco'),
  };
  // Payments demo — two admin surfaces (exec-facing). The control panel drives
  // scenarios; the dashboard shows revenue-by-rail + the three compliance gates.
  const paymentsControlItem: NavItemDef = {
    label: 'Payments Control', to: '/admin/payments/control', accent: 'azure', icon: <SlidersHorizontal size={15} strokeWidth={1.7} />,
    isActiveFn: (p) => p.startsWith('/admin/payments/control'),
  };
  const paymentsDashItem: NavItemDef = {
    label: 'Revenue & Compliance', to: '/admin/payments/dashboard', accent: 'azure', icon: <LayoutDashboard size={15} strokeWidth={1.7} />,
    isActiveFn: (p) => p.startsWith('/admin/payments/dashboard'),
  };
  // Universal Call Flow Builder (P0 scaffold) — admin-only preview surface.
  const flowsItem: NavItemDef       = {
    label: 'Call Flow Builder', to: '/flows', accent: 'azure', icon: <Workflow size={15} strokeWidth={1.7} />,
  };
  const callQualityItem: NavItemDef = { label: 'Call Quality',        to: '/call-quality',    accent: 'green', icon: <IconSignal size={17} /> };
  const troubleItem: NavItemDef     = { label: 'Troubleshooting',     to: '/troubleshooting', accent: 'amber', icon: <IconTroubleshoot size={17} /> };

  /* ─────────────────────────────────────────────────────── */

  return (
    <>
      {/* Mobile topbar (<768px): menu, brand, theme toggle */}
      <div className="sb-topbar">
        <button
          type="button"
          onClick={() => setMobileOpen((o) => !o)}
          className="sb-iconbtn"
          aria-label={mobileOpen ? 'Close navigation' : 'Open navigation'}
          aria-expanded={mobileOpen}
        >
          {mobileOpen
            ? <X size={20} strokeWidth={2} aria-hidden="true" />
            : <Menu size={20} strokeWidth={2} aria-hidden="true" />}
        </button>
        <button type="button" onClick={handleBrandClick} className="sb-brand" aria-label="Granite CRAG — home">
          <BrandLockup />
        </button>
        {isAuthenticated && <ThemeToggle placement="topbar" />}
      </div>

      {/* Mobile overlay */}
      {mobileOpen && <div onClick={closeMobile} aria-hidden="true" className="sb-scrim" />}

      {/* Sidebar panel */}
      <aside
        className={cn(
          'sb app-sidebar fixed top-0 left-0 bottom-0 z-[100]',
          'flex flex-col',
          'md:translate-x-0',
          mobileOpen ? 'translate-x-0' : '-translate-x-full md:translate-x-0',
          collapsed && 'app-sidebar--collapsed',
          customerViewMode && 'sb--customer-view',
        )}
        aria-label="Main navigation"
      >
        {/* ── Customer view banner ────────────────────────── */}
        {customerViewMode && (
          <div className="sb-banner">
            <div className="sb-banner-head">
              <Eye size={11} aria-hidden="true" style={{ flexShrink: 0 }} />
              <span className="sb-banner-title">Viewing as Customer</span>
            </div>
          </div>
        )}

        {/* ── Brand area ─────────────────────────────────── */}
        <button type="button" onClick={handleBrandClick} className="sb-brand" aria-label="Granite CRAG — home">
          <BrandLockup />
        </button>

        <div className="sb-divider" aria-hidden="true" />

        {/* ── Unauthenticated: sign in + request access + public docs ──
            A prospect can browse every product guide before creating an
            account, so the Documentation group (public /docs routes) renders
            here too. */}
        {!isAuthenticated && (
          <div className="sb-scroll" style={{ display: 'flex', flexDirection: 'column' }}>
            <SidebarLoginForm />
            <AccessRequestForm />
            <div className="sb-nav">
              <CollapsibleGroup
                id="documentation"
                label="Documentation"
                icon={<BookOpen size={11} strokeWidth={2.5} />}
                isOpen={groupOpen.documentation}
                onToggle={toggleGroup}
                to="/docs"
              >
                {docNavItems.map((item) => (
                  <SidebarNavItem key={item.to} item={item} onNavigate={closeMobile} small />
                ))}
              </CollapsibleGroup>
            </div>
          </div>
        )}

        {/* ── Scrollable nav area (authenticated only) ────── */}
        {isAuthenticated && (
          <nav className="sb-scroll sb-nav" aria-label="Sections">
            {/* ── GROUP 1: Products ───────────────────────── */}
            <CollapsibleGroup
              id="products"
              label="Products"
              icon={<Package size={11} strokeWidth={2.5} />}
              isOpen={groupOpen.products}
              onToggle={toggleGroup}
            >
              {productNavItems.map((item) => (
                <SidebarNavItem key={item.to} item={item} onNavigate={closeMobile} small />
              ))}

              {/* Voicemail — standalone encrypted product, directly above Unified
                  Comms. Gated on the voicemail entitlement OR the legacy
                  UCaaS/admin condition (see `showVoicemail`). */}
              {showVoicemail && (
                <SidebarNavItem
                  item={{ ...voicemailItem, badge: unreadVoicemailCount }}
                  onNavigate={closeMobile}
                  small
                />
              )}

              {/* Unified Comms — expandable item. Click → /communications; the
                  chevron toggles the nested Chat / Meetings / Calendar /
                  Documents rows. Gated on hasUcaas, so it is never shown for
                  rcf accounts. */}
              {hasUcaas && commsNavItems.length > 0 && (
                <ExpandableNavItem
                  item={unifiedCommsItem}
                  isOpen={groupOpen.unifiedComms}
                  onToggle={() => toggleGroup('unifiedComms')}
                  onNavigate={() => {
                    closeMobile();
                    if (!groupOpen.unifiedComms) toggleGroup('unifiedComms');
                  }}
                >
                  {commsNavItems.map((item) => (
                    <SidebarNavItem
                      key={item.to}
                      item={item.to === '/chat' ? { ...item, badge: unreadChatCount } : item}
                      onNavigate={closeMobile}
                      small
                    />
                  ))}
                </ExpandableNavItem>
              )}
            </CollapsibleGroup>

            {/* ── GROUP 2: Voice Operations (UCaaS media/control) ──
                Same double-gating as Unified Comms: hasUcaas group guard +
                per-item accountTypes filter. RCF → group never rendered. */}
            {hasUcaas && voiceOpsNavItems.length > 0 && (
              <>
                <div style={{ height: 6 }} />
                <CollapsibleGroup
                  id="voiceOps"
                  label="Voice Operations"
                  icon={<RadioTower size={11} strokeWidth={2.5} />}
                  isOpen={groupOpen.voiceOps}
                  onToggle={toggleGroup}
                >
                  {voiceOpsNavItems.map((item) => (
                    <SidebarNavItem key={item.to} item={item} onNavigate={closeMobile} small />
                  ))}
                </CollapsibleGroup>
              </>
            )}

            {/* ── GROUP 3: Documentation (public content) ─── */}
            <div style={{ height: 6 }} />
            <CollapsibleGroup
              id="documentation"
              label="Documentation"
              icon={<BookOpen size={11} strokeWidth={2.5} />}
              isOpen={groupOpen.documentation}
              onToggle={toggleGroup}
              to="/docs"
            >
              {docNavItems.map((item) => (
                <SidebarNavItem key={item.to} item={item} onNavigate={closeMobile} small />
              ))}
            </CollapsibleGroup>

            {/* ── GROUP 4: Administration (admin + support) ─ */}
            {showAdmin && (
              <>
                <div style={{ height: 6 }} />
                <CollapsibleGroup
                  id="administration"
                  label="Administration"
                  icon={<Shield size={11} strokeWidth={2.5} />}
                  isOpen={groupOpen.administration}
                  onToggle={toggleGroup}
                >
                  {isAdmin && (
                    <>
                      <SubGroupLabel label="Customer" />
                      <SidebarNavItem item={customersItem} onNavigate={closeMobile} small />
                      <SidebarNavItem item={flowsItem}     onNavigate={closeMobile} small />
                    </>
                  )}

                  {/* Platform Management is admin-only; Call Quality and
                      Troubleshooting are also visible to readonly (support). */}
                  <SubGroupLabel label="Platform" />
                  {isAdmin && (
                    <>
                      <SidebarNavItem item={platformItem} onNavigate={closeMobile} small />
                      <SidebarNavItem item={aiAgentsItem}  onNavigate={closeMobile} small />
                      <SidebarNavItem item={tollFreeItem}  onNavigate={closeMobile} small />
                      <SidebarNavItem item={lcoItem}       onNavigate={closeMobile} small />
                    </>
                  )}
                  <SidebarNavItem item={callQualityItem} onNavigate={closeMobile} small />
                  <SidebarNavItem item={troubleItem}     onNavigate={closeMobile} small />

                  {isAdmin && (
                    <>
                      <SubGroupLabel label="Payments" />
                      <SidebarNavItem item={paymentsDashItem}    onNavigate={closeMobile} small />
                      <SidebarNavItem item={paymentsControlItem} onNavigate={closeMobile} small />
                    </>
                  )}
                </CollapsibleGroup>
              </>
            )}
          </nav>
        )}

        {/* ── Authenticated bottom section ─────────────────── */}
        {isAuthenticated && (
          <>
            <div className="sb-divider" aria-hidden="true" />

            {/* ── Customer view toggle (admin only) ───────── */}
            {isActualAdmin && (
              <div className="sb-viewas-wrap">
                <button
                  type="button"
                  onClick={toggleCustomerView}
                  title={customerViewMode ? 'Return to admin view' : 'Preview the app as a customer'}
                  aria-pressed={customerViewMode}
                  className={cn('sb-viewas', customerViewMode && 'sb-viewas--on')}
                >
                  {customerViewMode
                    ? <EyeOff size={13} className="sb-viewas-glyph" aria-hidden="true" />
                    : <Eye    size={13} className="sb-viewas-glyph" aria-hidden="true" />}
                  <span className="sb-viewas-label">
                    {customerViewMode ? 'Exit Customer View' : 'View as Customer'}
                  </span>
                  {customerViewMode && <span className="sb-viewas-pill">ON</span>}
                </button>
              </div>
            )}

            {/* ── User profile footer ──────────────────────── */}
            <div className="sb-footer">
              <div className="sb-user">
                <div className="sbx-user-row">
                  {/* Presence dot + status picker — UCaaS accounts only. It sits
                      beside (not inside) the account link so the button is not
                      nested in the anchor. */}
                  {hasUcaas && (
                    <div className="sbx-presence">
                      <button
                        type="button"
                        onClick={(e) => { e.stopPropagation(); setShowPresenceMenu((v) => !v); }}
                        aria-label="Change presence status"
                        aria-haspopup="listbox"
                        aria-expanded={showPresenceMenu}
                        className="sbx-presence-btn"
                      >
                        <PresenceIndicator status={presence} size={9} />
                      </button>
                      {showPresenceMenu && (
                        <div className="sbx-presence-menu" role="listbox" aria-label="Presence status">
                          {PRESENCE_OPTIONS.map((opt) => (
                            <button
                              key={opt.value}
                              type="button"
                              role="option"
                              aria-selected={presence === opt.value}
                              onClick={() => {
                                void setPresence(opt.value);
                                setShowPresenceMenu(false);
                              }}
                              className={cn('sbx-presence-opt', presence === opt.value && 'sbx-presence-opt--on')}
                            >
                              <span className="sbx-presence-dot" style={{ background: opt.color }} />
                              {opt.label}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Clickable area: avatar + name — the entry to /account */}
                  <NavLink
                    to="/account"
                    onClick={closeMobile}
                    title="Account settings"
                    aria-label="Account settings"
                    className={({ isActive }) => cn('sb-account-link', isActive && 'sb-account-link--active')}
                  >
                    <div className="sb-avatar" aria-hidden="true">
                      {displayName.charAt(0) || '?'}
                    </div>
                    <div className="sb-user-text">
                      <div className="sb-name">{displayName}</div>
                      <div className="sb-meta">{contextLabel ?? displayEmail}</div>
                    </div>
                  </NavLink>
                </div>

                {/* Account actions: light/dark + sign out */}
                <div className="sb-user-actions">
                  <ThemeToggle placement="sidebar" />
                  <button type="button" onClick={logout} className="sb-action sb-signout">
                    <LogOut size={13} strokeWidth={2} aria-hidden="true" />
                    Sign out
                  </button>
                </div>
              </div>
            </div>
          </>
        )}

      </aside>
    </>
  );
}
