/**
 * Where the softphone sits on screen: the launcher pill snaps to the left or
 * right edge, the phone opens on the same side with its bottom where the
 * launcher's was, and both stay fully inside the (visual) viewport.
 */

export interface Point {
  x: number;
  y: number;
}

export interface Size {
  width: number;
  height: number;
}

/** The phone at full size: roughly a handset's proportions. */
const PHONE_WIDTH = 384;
const PHONE_HEIGHT = 690;
export const LAUNCHER_HEIGHT = 48;
/** Used before the launcher has been measured (its width follows its text). */
export const LAUNCHER_WIDTH_FALLBACK = 200;
export const EDGE_MARGIN = 8;

const POSITION_KEY = 'softphone-position';

// visualViewport excludes browser chrome and on-screen keyboards.
export function getViewport(): Size {
  if (typeof window === 'undefined') return { width: 1280, height: 800 };
  return {
    width: window.visualViewport?.width ?? window.innerWidth,
    height: window.visualViewport?.height ?? window.innerHeight,
  };
}

/** The phone's size in this viewport: full size, or whatever fits. */
export function phoneSize(viewport: Size): Size {
  return {
    width: Math.max(280, Math.min(PHONE_WIDTH, viewport.width - EDGE_MARGIN * 2)),
    height: Math.max(360, Math.min(PHONE_HEIGHT, viewport.height - EDGE_MARGIN * 2)),
  };
}

function clampInto(pos: Point, box: Size, viewport: Size): Point {
  return {
    x: Math.max(EDGE_MARGIN, Math.min(pos.x, viewport.width - box.width - EDGE_MARGIN)),
    y: Math.max(EDGE_MARGIN, Math.min(pos.y, viewport.height - box.height - EDGE_MARGIN)),
  };
}

export function launcherSize(width: number): Size {
  return { width, height: LAUNCHER_HEIGHT };
}

/** Keep a box (the phone or the launcher) fully on screen. */
export function clampPosition(pos: Point, box: Size, viewport: Size = getViewport()): Point {
  return clampInto(pos, box, viewport);
}

/** Snap a box to the nearest horizontal edge, keeping its vertical position. */
export function snapToEdge(pos: Point, box: Size, viewport: Size = getViewport()): Point {
  const onLeft = pos.x + box.width / 2 < viewport.width / 2;
  return clampInto(
    { x: onLeft ? EDGE_MARGIN : viewport.width - box.width - EDGE_MARGIN, y: pos.y },
    box,
    viewport,
  );
}

export function defaultLauncherPosition(width: number, viewport: Size = getViewport()): Point {
  return {
    x: viewport.width - width - EDGE_MARGIN,
    y: viewport.height - LAUNCHER_HEIGHT - EDGE_MARGIN,
  };
}

/** Where the phone opens for a launcher at `launcher`: same side, same bottom. */
export function phonePositionFromLauncher(launcher: Point, launcherWidth: number, viewport: Size = getViewport()): Point {
  const phone = phoneSize(viewport);
  const onLeft = launcher.x + launcherWidth / 2 < viewport.width / 2;
  return clampInto(
    {
      x: onLeft ? EDGE_MARGIN : viewport.width - phone.width - EDGE_MARGIN,
      y: launcher.y + LAUNCHER_HEIGHT - phone.height,
    },
    phone,
    viewport,
  );
}

/** Where the launcher lands when the phone at `phone` is minimised. */
export function launcherPositionFromPhone(phone: Point, launcherWidth: number, viewport: Size = getViewport()): Point {
  const size = phoneSize(viewport);
  return snapToEdge(
    { x: phone.x + (size.width - launcherWidth) / 2, y: phone.y + size.height - LAUNCHER_HEIGHT },
    launcherSize(launcherWidth),
    viewport,
  );
}

export function loadSavedPosition(): Point | null {
  try {
    const raw = localStorage.getItem(POSITION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (parsed !== null && typeof parsed === 'object') {
      const { x, y } = parsed as Record<string, unknown>;
      if (typeof x === 'number' && typeof y === 'number' && Number.isFinite(x) && Number.isFinite(y)) {
        return { x, y };
      }
    }
  } catch {
    // ignore malformed storage
  }
  return null;
}

export function savePosition(pos: Point): void {
  try {
    localStorage.setItem(POSITION_KEY, JSON.stringify(pos));
  } catch {
    // ignore storage errors
  }
}
