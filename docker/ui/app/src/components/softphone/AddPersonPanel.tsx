import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { UserPlus } from 'lucide-react';
import { getDirectory } from '../../api/extensions';
import { cancelAddPerson } from '../../api/softphoneCalls';
import { useAuth } from '../../contexts/useAuth';
import { useToast } from '../ui/Toast';
import type { Extension, PresenceStatus } from '../../types/softphone';
import { PresenceIndicator } from './PresenceIndicator';
import { callConferenceKey, inviteToCall, useAddPersonStore } from './callConference';

/** People you can reach now first, offline last (same order as Contacts). */
const PRESENCE_RANK: Record<PresenceStatus, number> = {
  available: 0,
  busy: 1,
  away: 2,
  dnd: 3,
  offline: 4,
};

function presenceOf(ext: Extension): PresenceStatus {
  const status = ext.presence_status ?? 'offline';
  return status in PRESENCE_RANK ? status : 'offline';
}

function byPresenceThenName(a: Extension, b: Extension): number {
  return (
    PRESENCE_RANK[presenceOf(a)] - PRESENCE_RANK[presenceOf(b)] ||
    (a.display_name ?? '').localeCompare(b.display_name ?? '', undefined, { sensitivity: 'base', numeric: true }) ||
    a.extension.localeCompare(b.extension, undefined, { numeric: true })
  );
}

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

  const { data: extensions, isPending, isError } = useQuery({
    queryKey: ['softphone', 'directory', customerId ?? null],
    queryFn: () => getDirectory(customerId),
    refetchInterval: 10_000,
    staleTime: 0,
  });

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
      <div
        role="status"
        style={{ width: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12, padding: '8px 0' }}
      >
        <div
          style={{
            width: 22,
            height: 22,
            border: '2px solid var(--t-line)',
            borderTopColor: 'var(--t-accent-line)',
            borderRadius: '50%',
            animation: 'spin 0.8s linear infinite',
          }}
        />
        <div style={{ textAlign: 'center' }}>
          <div style={{ fontSize: '0.875rem', fontWeight: 600, color: 'var(--t-text)' }}>
            Calling {pending.label}…
          </div>
          <div style={{ fontSize: '0.7rem', color: 'var(--t-text-dim)', marginTop: 2 }}>
            Your call continues. They join when they answer.
          </div>
        </div>
        <button
          type="button"
          onClick={() => void cancel()}
          disabled={cancelling}
          className="sp-back-btn"
          style={{
            background: 'var(--t-hover)',
            border: '1px solid var(--t-line)',
            borderRadius: 8,
            color: 'var(--t-text)',
            cursor: cancelling ? 'not-allowed' : 'pointer',
            fontSize: '0.75rem',
            fontWeight: 600,
            padding: '6px 14px',
            opacity: cancelling ? 0.6 : 1,
          }}
        >
          Cancel
        </button>
      </div>
    );
  }

  /* ─── Choose a person ─── */
  return (
    <div style={{ width: '100%', display: 'flex', flexDirection: 'column', gap: 8 }}>
      <button
        type="button"
        onClick={onClose}
        className="sp-back-btn"
        style={{ background: 'none', border: 'none', color: 'var(--t-text-dim)', cursor: 'pointer', fontSize: '0.75rem', textAlign: 'left', padding: '0 4px' }}
      >
        ← Back to controls
      </button>

      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Name or extension"
        aria-label="Find a person to add"
        autoFocus
        style={{
          width: '100%',
          background: 'var(--t-hover)',
          border: '1px solid var(--t-line)',
          borderRadius: 8,
          color: 'var(--t-text)',
          fontSize: '0.8rem',
          padding: '7px 10px',
          outline: 'none',
          boxSizing: 'border-box',
        }}
      />

      <div style={{ maxHeight: 200, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 1 }}>
        {typedExtension && (
          <PersonRow
            initial="#"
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
              initial={(ext.display_name || ext.extension).charAt(0).toUpperCase()}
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
          <div style={{ textAlign: 'center', color: 'var(--t-text-faint)', fontSize: '0.78rem', padding: 14 }}>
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
  initial: string;
  presence?: PresenceStatus;
  title: string;
  subtitle: string;
  dim?: boolean;
  onAdd: () => void;
  addLabel: string;
}

function PersonRow({ initial, presence, title, subtitle, dim, onAdd, addLabel }: PersonRowProps) {
  return (
    <div
      className="sp-contact-row"
      style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '6px 6px', borderRadius: 8, opacity: dim ? 0.75 : 1 }}
    >
      <div style={{ position: 'relative', flexShrink: 0 }}>
        <div
          style={{
            width: 30,
            height: 30,
            borderRadius: '50%',
            background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-violet) 25%, transparent) 0%, color-mix(in srgb, var(--t-accent) 20%, transparent) 100%)',
            border: '1px solid color-mix(in srgb, var(--t-violet) 25%, transparent)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: '0.72rem',
            fontWeight: 700,
            color: 'var(--t-violet)',
          }}
        >
          {initial}
        </div>
        {presence && (
          <div style={{ position: 'absolute', bottom: 0, right: 0 }}>
            <PresenceIndicator status={presence} size={9} showLabel />
          </div>
        )}
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: '0.8rem', fontWeight: 600, color: 'var(--t-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {title}
        </div>
        <div style={{ fontSize: '0.68rem', color: 'var(--t-text-faint)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {subtitle}
        </div>
      </div>
      <button
        type="button"
        onClick={onAdd}
        aria-label={addLabel}
        className="sp-contact-call-btn"
        style={{
          flexShrink: 0,
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          height: 28,
          padding: '0 10px',
          borderRadius: 14,
          background: 'color-mix(in srgb, var(--t-ok-solid) 10%, transparent)',
          border: '1px solid color-mix(in srgb, var(--t-ok-solid) 25%, transparent)',
          color: 'var(--t-ok-fg)',
          cursor: 'pointer',
          fontSize: '0.7rem',
          fontWeight: 600,
        }}
      >
        <UserPlus size={13} />
        Add
      </button>
    </div>
  );
}
