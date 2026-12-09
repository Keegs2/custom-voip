import { useMemo, useState, type ReactNode } from 'react';
import { MessageSquareText, Phone, Search, Users } from 'lucide-react';
import { useSoftphone } from '../../contexts/useSoftphone';
import { useAuth } from '../../contexts/useAuth';
import type { Extension } from '../../types/softphone';
import { Avatar, EmptyState, Loading } from './HubParts';
import { byPresenceThenName, formatPhoneNumber, presenceOf, useDirectory } from './hubData';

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

interface ContactListProps {
  /** Above the list: the suite shortcuts (voicemail, meetings). */
  shortcuts?: ReactNode;
  /**
   * Start (or reopen) a chat with this person. Offered on a row only when the
   * prop is given AND `canMessage(ext)`; without it the list is call-only.
   */
  onMessage?: (ext: Extension) => void;
  canMessage?: (ext: Extension) => boolean;
  /** The row whose chat is being opened (its button shows it). */
  messagingExtensionId?: number | null;
}

export function ContactList({ shortcuts, onMessage, canMessage, messagingExtensionId = null }: ContactListProps) {
  const { makeCall, connectionState, activeCall } = useSoftphone();
  // The directory of the customer the app is rendering for (the previewed
  // customer while an admin is in customer view). `user` is the person.
  const { effectiveUser, user } = useAuth();
  const [query, setQuery] = useState('');
  const customerId = effectiveUser?.customer_id ?? undefined;

  const { data: extensions, isPending, isError } = useDirectory(customerId);

  // Re-sorted whenever a poll brings a presence change.
  const filtered = useMemo(
    () => (extensions ?? []).filter((ext) => matchesQuery(ext, query)).sort(byPresenceThenName),
    [extensions, query],
  );
  const online = filtered.filter((ext) => presenceOf(ext) !== 'offline');
  const offline = filtered.filter((ext) => presenceOf(ext) === 'offline');

  // One call at a time: no call buttons while a call is up.
  const canDial = connectionState === 'registered' && (activeCall === null || activeCall.state === 'ended');

  const renderRow = (ext: Extension) => {
    const name = ext.display_name || `Ext. ${ext.extension}`;
    const status = presenceOf(ext);
    const isMe = user != null && ext.user_id === user.id;
    const showMessage = !isMe && onMessage !== undefined && (canMessage?.(ext) ?? true);
    return (
      <div key={ext.id} className="sp-row" data-dim={status === 'offline'}>
        <Avatar name={ext.display_name || ext.extension} presence={status} />
        <div className="sp-row__body">
          <div className="sp-row__title">
            <span>{name}</span>
            {isMe && <span className="sp-tag">You</span>}
          </div>
          <div className="sp-row__sub">
            {ext.customer_name && <b>{ext.customer_name}</b>}
            {ext.customer_name ? ' · ' : ''}
            {ext.assigned_did
              ? `Ext. ${ext.extension} · ${formatPhoneNumber(ext.assigned_did)}`
              : `Ext. ${ext.extension}`}
          </div>
        </div>
        {!isMe && (showMessage || canDial) && (
          <div className="sp-row__actions">
            {showMessage && (
              <button
                type="button"
                className="sp-act sp-hl"
                data-kind="message"
                disabled={messagingExtensionId === ext.id}
                onClick={() => onMessage(ext)}
                aria-label={`Message ${name}`}
                title="Message"
              >
                <MessageSquareText size={15} aria-hidden="true" />
              </button>
            )}
            {canDial && (
              <button
                type="button"
                className="sp-act sp-hl"
                data-kind="call"
                // makeCall never rejects: a failed start is rolled back and
                // toasted inside the softphone context.
                onClick={() => void makeCall(ext.extension)}
                aria-label={`Call ${name}`}
                title="Call"
              >
                <Phone size={15} aria-hidden="true" />
              </button>
            )}
          </div>
        )}
      </div>
    );
  };

  return (
    <>
      <div className="sp-field">
        <Search size={15} aria-hidden="true" />
        <input
          type="search"
          className="sp-input"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search people, extensions, numbers"
          aria-label="Search contacts"
        />
      </div>

      {shortcuts}

      <div className="sp-scroll">
        {isPending ? (
          <Loading label="Loading contacts" />
        ) : filtered.length === 0 ? (
          <EmptyState icon={<Users size={24} />} title={query ? 'No match' : 'No contacts yet'}>
            {isError && !extensions
              ? 'Your contacts could not be loaded.'
              : query
                ? 'Nobody matches that search.'
                : 'People in your organization appear here once they have an extension.'}
          </EmptyState>
        ) : (
          <>
            {online.length > 0 && (
              <div className="sp-section-label">Online <em>{online.length}</em></div>
            )}
            {online.map(renderRow)}
            {offline.length > 0 && (
              <div className="sp-section-label">Offline <em>{offline.length}</em></div>
            )}
            {offline.map(renderRow)}
          </>
        )}
      </div>
    </>
  );
}
