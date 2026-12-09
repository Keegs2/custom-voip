import type { ReactNode } from 'react';
import { CalendarClock, ChevronRight, MessagesSquare, UserRound, Video, Voicemail } from 'lucide-react';
import { useAuth } from '../../contexts/useAuth';
import { useSoftphone } from '../../contexts/useSoftphone';
import { ucaasEntitled, voicemailEntitled } from '../auth/entitlements';
import type { PresenceStatus } from '../../types/softphone';
import { PresenceIndicator } from './PresenceIndicator';
import { avatarTone, initialsOf } from './hubData';

/* ─── Avatar ─────────────────────────────────────────────── */

interface AvatarProps {
  /** Whose avatar: drives the initials and the (stable) tone. */
  name: string;
  size?: 'sm' | 'md' | 'lg';
  shape?: 'circle' | 'square';
  /** Shown as a dot on the corner. */
  presence?: PresenceStatus;
  /** Overrides the name-derived tone (call screens). */
  tone?: 'ok' | 'danger';
  /** An icon instead of initials (a group, a conference). */
  children?: ReactNode;
}

export function Avatar({ name, size = 'md', shape = 'circle', presence, tone, children }: AvatarProps) {
  return (
    <span className="sp-avatar" data-size={size} data-shape={shape} data-tone={tone ?? avatarTone(name)} aria-hidden={presence ? undefined : true}>
      <span aria-hidden="true">{children ?? initialsOf(name)}</span>
      {presence && (
        <span className="sp-avatar__dot">
          <PresenceIndicator status={presence} size={9} showLabel />
        </span>
      )}
    </span>
  );
}

/* ─── Empty / explanatory state ──────────────────────────── */

interface EmptyStateProps {
  icon?: ReactNode;
  title?: string;
  children?: ReactNode;
  action?: ReactNode;
}

export function EmptyState({ icon, title, children, action }: EmptyStateProps) {
  return (
    <div className="sp-empty">
      {icon && <div className="sp-empty__icon" aria-hidden="true">{icon}</div>}
      {title && <div className="sp-empty__title">{title}</div>}
      {children && <div>{children}</div>}
      {action}
    </div>
  );
}

export function Loading({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="sp-center" role="status" aria-label={label}>
      <div className="sp-spinner" />
    </div>
  );
}

/* ─── Shortcuts to the rest of the suite ─────────────────────
 * Only pages that exist and that this account may open (the same predicates
 * as the route guards and the sidebar: components/auth/entitlements.ts). */

interface HubShortcutsProps {
  /** Leave the phone and open a page of the portal. */
  onOpen: (path: string) => void;
  /** `tiles`: the two headline shortcuts. `list`: every shortcut, as rows. */
  variant: 'tiles' | 'list';
}

function voicemailLine(count: number): string {
  if (count <= 0) return 'No new messages';
  return count === 1 ? '1 new message' : `${count} new messages`;
}

export function HubShortcuts({ onOpen, variant }: HubShortcutsProps) {
  const { effectiveUser, isAdmin } = useAuth();
  const { unreadVoicemailCount } = useSoftphone();
  const hasVoicemail = voicemailEntitled(effectiveUser, isAdmin);
  const hasUcaas = ucaasEntitled(effectiveUser, isAdmin);

  if (variant === 'tiles') {
    if (!hasVoicemail && !hasUcaas) return null;
    return (
      <div className="sp-tiles">
        {hasVoicemail && (
          <button type="button" className="sp-tile sp-hl" onClick={() => onOpen('/voicemail')}>
            <span className="sp-tile__icon" data-tone="violet">
              <Voicemail size={17} aria-hidden="true" />
              {unreadVoicemailCount > 0 && (
                <span className="sp-badge sp-badge--corner" data-tone="danger" aria-hidden="true">
                  {unreadVoicemailCount > 99 ? '99+' : unreadVoicemailCount}
                </span>
              )}
            </span>
            <span className="sp-tile__body">
              <span className="sp-tile__title">Voicemail</span>
              <span className="sp-tile__sub" data-strong={unreadVoicemailCount > 0} style={{ display: 'block' }}>
                {voicemailLine(unreadVoicemailCount)}
              </span>
            </span>
          </button>
        )}
        {hasUcaas && (
          <button type="button" className="sp-tile sp-hl" onClick={() => onOpen('/conference')}>
            <span className="sp-tile__icon"><Video size={17} aria-hidden="true" /></span>
            <span className="sp-tile__body">
              <span className="sp-tile__title">Meetings</span>
              <span className="sp-tile__sub" style={{ display: 'block' }}>Start or join</span>
            </span>
          </button>
        )}
      </div>
    );
  }

  const links: { path: string; title: string; sub: string; icon: ReactNode; tone?: 'violet'; show: boolean }[] = [
    { path: '/voicemail', title: 'Voicemail', sub: voicemailLine(unreadVoicemailCount), icon: <Voicemail size={16} />, tone: 'violet', show: hasVoicemail },
    { path: '/conference', title: 'Meetings', sub: 'Start or join a meeting', icon: <Video size={16} />, show: hasUcaas },
    { path: '/chat', title: 'Chat', sub: 'Open the full chat page', icon: <MessagesSquare size={16} />, show: hasUcaas },
    { path: '/calendar', title: 'Calendar', sub: 'Your schedule', icon: <CalendarClock size={16} />, show: hasUcaas },
    { path: '/account', title: 'My account', sub: 'Profile and password', icon: <UserRound size={16} />, show: true },
  ];
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      {links.filter((l) => l.show).map((l) => (
        <button key={l.path} type="button" className="sp-row sp-link-row" onClick={() => onOpen(l.path)}>
          <span className="sp-tile__icon" data-tone={l.tone} aria-hidden="true">{l.icon}</span>
          <span className="sp-row__body">
            <span className="sp-row__title"><span>{l.title}</span></span>
            <span className="sp-row__sub" style={{ display: 'block' }}>{l.sub}</span>
          </span>
          <ChevronRight size={15} aria-hidden="true" />
        </button>
      ))}
    </div>
  );
}
