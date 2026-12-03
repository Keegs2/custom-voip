import { useEffect, useState, useCallback } from 'react';
import { Phone } from 'lucide-react';
import { getDirectory } from '../../api/extensions';
import { useSoftphone } from '../../contexts/useSoftphone';
import { PresenceIndicator } from './PresenceIndicator';
import type { Extension } from '../../types/softphone';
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

export function ContactList() {
  const { makeCall, connectionState } = useSoftphone();
  // The directory of the customer the app is rendering for (the previewed
  // customer while an admin is in customer view).
  const { effectiveUser } = useAuth();
  const [extensions, setExtensions] = useState<Extension[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [query, setQuery] = useState('');

  const loadDirectory = useCallback(async () => {
    setIsLoading(true);
    try {
      const data = await getDirectory(effectiveUser?.customer_id ?? undefined);
      setExtensions(data);
    } catch {
      setExtensions([]);
    } finally {
      setIsLoading(false);
    }
  }, [effectiveUser?.customer_id]);

  useEffect(() => {
    void loadDirectory();
  }, [loadDirectory]);

  const filtered = extensions.filter((ext) => {
    if (!query) return true;
    const q = query.toLowerCase();
    return (
      ext.extension.includes(q) ||
      ext.display_name.toLowerCase().includes(q) ||
      (ext.user_name ?? '').toLowerCase().includes(q) ||
      (ext.customer_name ?? '').toLowerCase().includes(q) ||
      // Allow searching by raw digits or formatted DID
      (ext.assigned_did !== undefined && ext.assigned_did.replace(/\D/g, '').includes(q.replace(/\D/g, '')))
    );
  });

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
            {query ? 'No contacts match your search' : 'No extensions in directory'}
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
                    {ext.display_name.charAt(0).toUpperCase()}
                  </div>
                  <div style={{ position: 'absolute', bottom: 0, right: 0 }}>
                    <PresenceIndicator status={ext.presence_status ?? 'offline'} size={9} />
                  </div>
                </div>

                {/* Name + customer + extension + DID */}
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--t-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {ext.display_name}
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
                    aria-label={`Call ${ext.display_name}`}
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
