/**
 * Pure date/time formatting helpers for the Conference feature. Kept in a
 * non-component module so the `components/` folder can import them without
 * tripping react-refresh's "only export components" rule.
 */

export function formatDateTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

export function formatTime(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

export function formatDate(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

/** The `*88XX` dial code for a conference room. */
export function dialCodeFor(roomNumber: string): string {
  return `*88${roomNumber}`;
}

/* ─── PINs ─────────────────────────────────────────────────────────────────
 * A conference tells most viewers only THAT it has a PIN (`has_pin`), not the
 * PIN (see types/conference.ts). These work for both response shapes. */

type PinFields = { pin?: string | null; moderator_pin?: string | null; has_pin?: boolean; has_moderator_pin?: boolean };

export function conferenceHasPin(conf: PinFields): boolean {
  return conf.has_pin ?? (conf.pin != null && conf.pin !== '');
}

export function conferenceHasModeratorPin(conf: PinFields): boolean {
  return conf.has_moderator_pin ?? (conf.moderator_pin != null && conf.moderator_pin !== '');
}

/** What to show for a PIN: the value when we were given it, else whether one is set. */
export function pinDisplay(value: string | null | undefined, isSet: boolean): string {
  if (value) return value;
  return isSet ? 'PIN required' : 'None';
}
