import { useEffect, useRef, useState, type MouseEvent, type TouchEvent } from 'react';
import { Check, ChevronDown, Minus } from 'lucide-react';
import type { PresenceStatus, SoftphoneConnectionState } from '../../types/softphone';
import { Avatar } from './HubParts';
import { PresenceIndicator } from './PresenceIndicator';
import { PRESENCE_LABEL } from './hubData';

const PRESENCE_OPTIONS: { value: PresenceStatus; label: string }[] = [
  { value: 'available', label: 'Available' },
  { value: 'away', label: 'Away' },
  { value: 'busy', label: 'Busy' },
  { value: 'dnd', label: 'Do not disturb' },
  { value: 'offline', label: 'Appear offline' },
];

type Tone = 'ok' | 'warn' | 'danger' | 'neutral';

/** The line's registration state, in words. */
const CONNECTION: Record<SoftphoneConnectionState, { label: string; tone: Tone }> = {
  disconnected: { label: 'Not connected', tone: 'neutral' },
  connecting: { label: 'Connecting…', tone: 'warn' },
  connected: { label: 'Signing in…', tone: 'warn' },
  registered: { label: 'Registered', tone: 'ok' },
  error: { label: 'Connection problem', tone: 'danger' },
};

export interface DragHandlers {
  onMouseDown: (e: MouseEvent) => void;
  onTouchStart: (e: TouchEvent) => void;
  onTouchMove: (e: TouchEvent) => void;
  onTouchEnd: (e: TouchEvent) => void;
}

interface PhoneHeaderProps {
  /** The signed-in person's name. */
  name: string;
  /** Their extension, or null for a chat-only user. */
  extension: string | null;
  connectionState: SoftphoneConnectionState;
  presence: PresenceStatus;
  onPresence: (status: PresenceStatus) => void;
  /** What the phone is doing right now, shown in place of the registration state. */
  callStatus: 'ringing' | 'on-call' | null;
  onMinimize: () => void;
  /** The header is the phone's drag handle. */
  drag: DragHandlers;
}

/**
 * The phone's status header: who is signed in, their extension and its
 * registration, their own presence with a quick switch, and Minimize.
 */
export function PhoneHeader({
  name,
  extension,
  connectionState,
  presence,
  onPresence,
  callStatus,
  onMinimize,
  drag,
}: PhoneHeaderProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  // Close the presence menu on a press outside it, and on Escape.
  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node;
      if (menuRef.current?.contains(target) || triggerRef.current?.contains(target)) return;
      setMenuOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      setMenuOpen(false);
      triggerRef.current?.focus();
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    // Keyboard users land on the current choice.
    menuRef.current?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus();
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

  const hasLine = extension !== null;
  const conn = CONNECTION[connectionState];
  const reg: { label: string; tone: Tone; pulse: boolean } =
    callStatus === 'ringing' ? { label: 'Incoming call', tone: 'ok', pulse: true }
    : callStatus === 'on-call' ? { label: 'On a call', tone: 'ok', pulse: true }
    : { ...conn, pulse: conn.tone === 'warn' };

  // A press on a control inside the header is that control's, not a drag.
  const startDrag = (e: MouseEvent) => {
    if ((e.target as HTMLElement).closest('button, [role="menu"]')) return;
    drag.onMouseDown(e);
  };
  const startTouchDrag = (e: TouchEvent) => {
    if ((e.target as HTMLElement).closest('button, [role="menu"]')) return;
    drag.onTouchStart(e);
  };

  const moveInMenu = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitemradio"]') ?? []);
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = (at + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
    items[next]?.focus();
  };

  return (
    <header
      className="sp-status"
      onMouseDown={startDrag}
      onTouchStart={startTouchDrag}
      onTouchMove={drag.onTouchMove}
      onTouchEnd={drag.onTouchEnd}
    >
      <span className="sp-grabber" aria-hidden="true" />

      <Avatar name={name} presence={hasLine ? presence : undefined} />

      <div className="sp-status__who">
        <div className="sp-status__name">{name}</div>
        <div className="sp-status__meta">
          {hasLine ? (
            <>
              <button
                ref={triggerRef}
                type="button"
                className="sp-presence-btn sp-hl"
                onClick={() => setMenuOpen((v) => !v)}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-label={`Your status: ${PRESENCE_LABEL[presence]}. Change status`}
              >
                <PresenceIndicator status={presence} size={7} />
                <span aria-hidden="true">{PRESENCE_LABEL[presence]}</span>
                <ChevronDown size={11} aria-hidden="true" />
              </button>
              <span className="sp-status__ext">Ext. {extension}</span>
              <span className="sp-sep" aria-hidden="true" />
              <span className="sp-reg" data-tone={reg.tone} role="status">
                <span className="sp-dot" data-tone={reg.tone === 'neutral' ? undefined : reg.tone} data-pulse={reg.pulse} aria-hidden="true" />
                {reg.label}
              </span>
            </>
          ) : (
            <span className="sp-reg" data-tone="neutral">Chat and contacts · no phone line</span>
          )}
        </div>
      </div>

      <button type="button" className="sp-iconbtn sp-hl" onClick={onMinimize} aria-label="Minimize softphone" title="Minimize">
        <Minus size={16} aria-hidden="true" />
      </button>

      {menuOpen && (
        <div ref={menuRef} className="sp-menu" role="menu" aria-label="Your status" onKeyDown={moveInMenu}>
          {PRESENCE_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              role="menuitemradio"
              aria-checked={presence === opt.value}
              className="sp-menu__item sp-hl"
              onClick={() => {
                onPresence(opt.value);
                setMenuOpen(false);
                triggerRef.current?.focus();
              }}
            >
              <PresenceIndicator status={opt.value} size={9} />
              {opt.label}
              {presence === opt.value && <Check size={14} aria-hidden="true" />}
            </button>
          ))}
        </div>
      )}
    </header>
  );
}
