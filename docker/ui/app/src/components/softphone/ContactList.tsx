import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Phone } from 'lucide-react';
import { getDirectory } from '../../api/extensions';
import { useSoftphone } from '../../contexts/useSoftphone';
import { PresenceIndicator } from './PresenceIndicator';
import type { Extension, PresenceStatus } from '../../types/softphone';
import { useAuth } from '../../contexts/useAuth';

const IconSearch = () => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} style={{ width: 14, height: 14 }}>
    <path d="m21 21-5.197-5.197m0 0A7.5 7.5 0 1 0 5.196 5.196a7.5 7.5 0 0 0 10.607 10.607Z" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

/** Format an E.164 number for human display. "+17743260301" → "+1 (774) 326-0301" */
function formatPhoneNumber(did: string): string {
  const match = did.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  if (match) return `+1 (${match[1]}) ${match[2]}-${match[3]}`;
  return did;
}

/**
 * How often the directory (and with it everyone's presence) is re-read while
 * the contacts tab is open. The server treats a user as offline 60 s after
 * their last heartbeat, so a 10 s poll shows a sign-in within seconds and a
 * closed tab within about a minute.
 */
const DIRECTORY_REFRESH_MS = 10_000;

/** List order: people you can reach now first, offline last. */
const PRESENCE_RANK: Record<PresenceStatus, number> = {
  available: 0,
  busy: 1,
  away: 2,
  dnd: 3,
  offline: 4,
};

function presenceOf(ext: Extension): PresenceStatus {
  const status = ext.presence_status ?? 'offline';
  // An unknown status from a newer API sorts (and renders) as offline.
  return status in PRESENCE_RANK ? status : 'offline';
}

/** Presence group first, then name (A-Z, "Ext 2" before "Ext 10"), then extension. */
function byPresenceThenName(a: Extension, b: Extension): number {
  return (
    PRESENCE_RANK[presenceOf(a)] - PRESENCE_RANK[presenceOf(b)] ||
    (a.display_name ?? '').localeCompare(b.display_name ?? '', undefined, { sensitivity: 'base', numeric: true }) ||
    a.extension.localeCompare(b.extension, undefined, { numeric: true })
  );
}

function matchesQuery(ext: Extension, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const digits = q.replace(/\D/g, '');
  return (
    ext.extension.includes(q) ||
    (ext.display_name ?? '').toLowerCase().includes(q) ||
    (ext.user_name ?? '').toLowerCase().includes(q) ||
    (ext.customer_name ?? '').toLowerCase().includes(q) ||
    // Allow searching by raw digits or formatted DID
    (digits !== '' && !!ext.assigned_did && ext.assigned_did.replace(/\D/g, '').includes(digits))
  );
}

export function ContactList() {
  const { makeCall, connectionState } = useSoftphone();
  // The directory of the customer the app is rendering for (the previewed
  // customer while an admin is in customer view).
  const { effectiveUser } = useAuth();
  const [query, setQuery] = useState('');
  const customerId = effectiveUser?.customer_id ?? undefined;

  // Presence is part of the directory rows, so the list is only as live as
  // this query: poll while the tab is open (it unmounts with the tab), and
  // again on window focus. Earlier rows stay on screen during a refetch.
  const { data: extensions, isPending, isError } = useQuery({
    queryKey: ['softphone', 'directory', customerId ?? null],
    queryFn: () => getDirectory(customerId),
    refetchInterval: DIRECTORY_REFRESH_MS,
    refetchOnWindowFocus: true,
    staleTime: 0,
  });
  const isLoading = isPending;

  // Re-sorted whenever a poll brings a presence change.
  const filtered = useMemo(
    () => (extensions ?? []).filter((ext) => matchesQuery(ext, query)).sort(byPresenceThenName),
    [extensions, query],
  );

  const canDial = connectionState === 'registered';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8, height: '100%' }}>
      {/* Search */}
      <div style={{ position: 'relative', display: 'flex', alignItems: 'center' }}>
        <span
          style={{
            position: 'absolute',
            left: 10,
            color: 'var(--t-text-faint)',
            pointerEvents: 'none',
            display: 'flex',
          }}
        >
          <IconSearch />
        </span>
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search contacts..."
          aria-label="Search contacts"
          style={{
            width: '100%',
            background: 'var(--t-hover)',
            border: '1px solid var(--t-line)',
            borderRadius: 8,
            color: 'var(--t-text)',
            fontSize: '0.8rem',
            padding: '7px 10px 7px 30px',
            outline: 'none',
            boxSizing: 'border-box',
          }}
        />
      </div>

      {/* Extension list */}
      <div style={{ flex: 1, overflowY: 'auto' }}>
        {isLoading ? (
          <div style={{ display: 'flex', justifyContent: 'center', padding: 20 }}>
            <div style={{ width: 18, height: 18, border: '2px solid var(--t-line)', borderTopColor: 'var(--t-accent-line)', borderRadius: '50%', animation: 'spin 0.8s linear infinite' }} />
          </div>
        ) : filtered.length === 0 ? (
          <div style={{ textAlign: 'center', color: 'var(--t-text-faint)', fontSize: '0.8rem', padding: 20 }}>
            {isError && !extensions
              ? 'Could not load contacts'
              : query ? 'No contacts match your search' : 'No extensions in directory'}
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            {filtered.map((ext) => (
              <div
                key={ext.id}
                className="sp-contact-row"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  padding: '7px 6px',
                  borderRadius: 8,
                }}
              >
                {/* Avatar with presence dot */}
                <div style={{ position: 'relative', flexShrink: 0 }}>
                  <div
                    style={{
                      width: 32,
                      height: 32,
                      borderRadius: '50%',
                      background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-violet) 25%, transparent) 0%, color-mix(in srgb, var(--t-accent) 20%, transparent) 100%)',
                      border: '1px solid color-mix(in srgb, var(--t-violet) 25%, transparent)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: '0.75rem',
                      fontWeight: 700,
                      color: 'var(--t-violet)',
                    }}
                  >
                    {(ext.display_name || ext.extension).charAt(0).toUpperCase()}
                  </div>
                  <div style={{ position: 'absolute', bottom: 0, right: 0 }}>
                    <PresenceIndicator status={presenceOf(ext)} size={9} showLabel />
                  </div>
                </div>

                {/* Name + customer + extension + DID */}
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--t-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {ext.display_name || `Ext. ${ext.extension}`}
                  </div>
                  <div style={{ fontSize: '0.68rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {ext.customer_name && (
                      <span style={{ color: 'var(--t-violet)', fontWeight: 500 }}>{ext.customer_name}</span>
                    )}
                    <span style={{ color: 'var(--t-text-faint)' }}>
                      {ext.customer_name ? ' · ' : ''}
                      {ext.assigned_did
                        ? `Ext. ${ext.extension} · ${formatPhoneNumber(ext.assigned_did)}`
                        : `Ext. ${ext.extension}`}
                    </span>
                  </div>
                </div>

                {/* Call button */}
                {canDial && (
                  <button
                    type="button"
                    // makeCall never rejects: a failed start is rolled back and
                    // toasted inside the softphone context.
                    onClick={() => void makeCall(ext.extension)}
                    aria-label={`Call ${ext.display_name || ext.extension}`}
                    className="sp-contact-call-btn"
                    style={{
                      flexShrink: 0,
                      width: 28,
                      height: 28,
                      borderRadius: '50%',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      background: 'color-mix(in srgb, var(--t-ok-solid) 10%, transparent)',
                      border: '1px solid color-mix(in srgb, var(--t-ok-solid) 25%, transparent)',
                      color: 'var(--t-ok-fg)',
                      cursor: 'pointer',
                    }}
                  >
                    <Phone size={14} />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
