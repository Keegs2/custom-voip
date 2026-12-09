import { useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, UserPlus } from 'lucide-react';
import { cancelAddPerson } from '../../api/softphoneCalls';
import { useAuth } from '../../contexts/useAuth';
import { useToast } from '../ui/Toast';
import type { PresenceStatus } from '../../types/softphone';
import { Avatar } from './HubParts';
import { callConferenceKey, inviteToCall, useAddPersonStore } from './callConference';
import { byPresenceThenName, presenceOf, useDirectory } from './hubData';

/** What the server accepts as a person to add: an extension number. */
const EXTENSION_PATTERN = /^\d{2,6}$/;

interface AddPersonPanelProps {
  callId: string;
  /** The user's own extension (never offered). */
  ownExtension: string | null;
  /** Extensions already on the call (never offered). */
  onCall: ReadonlySet<string>;
  onClose: () => void;
}

/**
 * Pick a colleague (or type an extension) to add to the call in progress.
 * Their phone rings; the people already talking are not interrupted, and
 * nothing changes for them unless the new person answers.
 */
export function AddPersonPanel({ callId, ownExtension, onCall, onClose }: AddPersonPanelProps) {
  // The softphone is the signed-in PERSON's, so the directory is their own
  // customer's (not a customer being previewed).
  const { user } = useAuth();
  const { toastOk, toastErr } = useToast();
  const queryClient = useQueryClient();
  const pending = useAddPersonStore((s) => s.pending);
  const [query, setQuery] = useState('');
  const [cancelling, setCancelling] = useState(false);
  const customerId = user?.customer_id ?? undefined;

  const { data: extensions, isPending, isError } = useDirectory(customerId);

  const q = query.trim().toLowerCase();
  const candidates = useMemo(
    () =>
      (extensions ?? [])
        .filter((ext) => ext.extension !== ownExtension && !onCall.has(ext.extension))
        .filter(
          (ext) =>
            !q ||
            ext.extension.includes(q) ||
            (ext.display_name ?? '').toLowerCase().includes(q) ||
            (ext.user_name ?? '').toLowerCase().includes(q),
        )
        .sort(byPresenceThenName),
    [extensions, ownExtension, onCall, q],
  );

  // A typed extension that is not in the list can still be rung.
  const typedExtension =
    EXTENSION_PATTERN.test(q) &&
    q !== ownExtension &&
    !onCall.has(q) &&
    !candidates.some((ext) => ext.extension === q)
      ? q
      : null;

  const invite = async (extension: string, label: string) => {
    const result = await inviteToCall({ callId, extension, label });
    void queryClient.invalidateQueries({ queryKey: callConferenceKey(callId) });
    if (result.status === 'joined') {
      toastOk(`${label} joined the call.`);
      onClose();
    } else if (result.status === 'failed') {
      // "The call ended" needs no toast: the call view already shows it.
      if (result.reason !== 'call_ended') toastErr(`${result.message} You are still connected.`);
    } else {
      toastErr(result.message);
    }
  };

  const cancel = async () => {
    setCancelling(true);
    try {
      await cancelAddPerson(callId);
    } catch {
      toastErr('The invitation could not be cancelled.');
    } finally {
      setCancelling(false);
    }
  };

  /* ─── Somebody's phone is ringing ─── */
  if (pending && pending.callId === callId) {
    return (
      <div role="status" className="sp-pending">
        <div className="sp-spinner" />
        <div>
          <strong>Calling {pending.label}…</strong>
          <div className="sp-note">Your call continues. They join when they answer.</div>
        </div>
        <button type="button" onClick={() => void cancel()} disabled={cancelling} className="sp-btn sp-hl">
          Cancel
        </button>
      </div>
    );
  }

  /* ─── Choose a person ─── */
  return (
    <div className="sp-call__sub">
      <button type="button" onClick={onClose} className="sp-back-btn sp-hl">
        <ChevronLeft size={15} aria-hidden="true" />
        Back to controls
      </button>

      <input
        type="search"
        className="sp-input sp-input--plain"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Name or extension"
        aria-label="Find a person to add"
        autoFocus
      />

      <div className="sp-add-list">
        {typedExtension && (
          <PersonRow
            name="#"
            title={`Extension ${typedExtension}`}
            subtitle="Call this extension"
            onAdd={() => void invite(typedExtension, `extension ${typedExtension}`)}
            addLabel={`Add extension ${typedExtension} to the call`}
          />
        )}
        {candidates.map((ext) => {
          const label = ext.display_name || `extension ${ext.extension}`;
          const status = presenceOf(ext);
          return (
            <PersonRow
              key={ext.id}
              name={ext.display_name || ext.extension}
              presence={status}
              title={ext.display_name || `Ext. ${ext.extension}`}
              subtitle={status === 'offline' ? `Ext. ${ext.extension} · offline` : `Ext. ${ext.extension}`}
              dim={status === 'offline'}
              onAdd={() => void invite(ext.extension, label)}
              addLabel={`Add ${label} to the call`}
            />
          );
        })}
        {!typedExtension && candidates.length === 0 && (
          <div className="sp-note" style={{ padding: 14 }}>
            {isPending
              ? 'Loading people…'
              : isError && !extensions
                ? 'Could not load your contacts. Type an extension number.'
                : q
                  ? 'Nobody matches. Type a name or an extension number.'
                  : 'Nobody else to add.'}
          </div>
        )}
      </div>
    </div>
  );
}

interface PersonRowProps {
  /** Drives the avatar's initials and tone. */
  name: string;
  presence?: PresenceStatus;
  title: string;
  subtitle: string;
  dim?: boolean;
  onAdd: () => void;
  addLabel: string;
}

function PersonRow({ name, presence, title, subtitle, dim, onAdd, addLabel }: PersonRowProps) {
  return (
    <div className="sp-row" data-dim={dim === true}>
      <Avatar name={name} size="sm" presence={presence} />
      <div className="sp-row__body">
        <div className="sp-row__title"><span>{title}</span></div>
        <div className="sp-row__sub">{subtitle}</div>
      </div>
      <button type="button" onClick={onAdd} aria-label={addLabel} className="sp-act sp-act--pill sp-hl" data-kind="call">
        <UserPlus size={13} aria-hidden="true" />
        Add
      </button>
    </div>
  );
}
