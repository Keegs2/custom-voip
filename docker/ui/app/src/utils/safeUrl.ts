/**
 * URL allow-listing for values that come from OUTSIDE the app and end up in
 * an `href` — a calendar provider's event link, a meeting "join" URL typed by
 * whoever created the event.
 *
 * React does not stop `javascript:` (or `data:`, `vbscript:`, `file:`, an
 * app-scheme…) in an href, and `target="_blank"` does not make one safe. So
 * the rule is an allow-list, not a block-list: a third-party value is
 * rendered as a link ONLY when it parses as an absolute `https:` URL.
 * Anything else is not a link.
 */

/**
 * The value as a normalised absolute `https:` URL, or null when it is not one
 * (missing, relative, unparseable, or any other scheme).
 *
 *   const joinUrl = httpsUrl(event.conferencing?.join_url);
 *   {joinUrl && <a href={joinUrl} target="_blank" rel="noopener noreferrer">Join</a>}
 */
export function httpsUrl(value: string | null | undefined): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  let parsed: URL;
  try {
    // No base: a relative value must not resolve against this origin.
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:' || !parsed.hostname) return null;
  return parsed.href;
}
