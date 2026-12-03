import { useCallback, useEffect, useRef, useState } from 'react';
import { X, Check, UserPlus, Users, MessageSquare, Search } from 'lucide-react';
import { apiRequest } from '../../api/client';
import { createConversation } from '../../api/chat';
import type { Conversation, DirectoryUser } from '../../types/chat';

interface NewConversationModalProps {
  onClose: () => void;
  onCreated: (conv: Conversation) => void;
}
import { useAuth } from '../../contexts/useAuth';

/** Format an E.164 number for human display. "+17743260301" → "+1 (774) 326-0301" */
function formatPhoneNumber(did: string): string {
  const match = did.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
  if (match) return `+1 (${match[1]}) ${match[2]}-${match[3]}`;
  return did; // Return as-is if not a US number
}

type ConvType = 'direct' | 'group';

export function NewConversationModal({ onClose, onCreated }: NewConversationModalProps) {
  const { user, effectiveUser } = useAuth();

  const [convType, setConvType] = useState<ConvType>('direct');
  const [groupName, setGroupName] = useState('');
  const [search, setSearch] = useState('');
  const [directory, setDirectory] = useState<DirectoryUser[]>([]);
  const [isLoadingDir, setIsLoadingDir] = useState(true);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [isCreating, setIsCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const searchRef = useRef<HTMLInputElement>(null);

  /* ─── Load directory ─────────────────────────────────────── */

  useEffect(() => {
    const custParam = effectiveUser?.customer_id ? `&customer_id=${effectiveUser.customer_id}` : '';
    void apiRequest<Record<string, unknown>[]>('GET', `/extensions/directory?include_presence=true${custParam}`)
      .then((raw) => {
        // Map API shape to DirectoryUser: API returns {id, extension, display_name, user_name, assigned_did, ...}
        const users: DirectoryUser[] = raw.map((r) => ({
          user_id: (r.user_id ?? r.id) as number,
          name: (r.display_name || r.user_name || r.extension || 'Unknown') as string,
          email: (r.email || '') as string,
          extension_number: r.extension as string | undefined,
          assigned_did: (r.assigned_did || undefined) as string | undefined,
        }));
        // Exclude the current user from the list
        setDirectory(users.filter((u) => u.user_id !== user?.id));
        setIsLoadingDir(false);
      })
      .catch(() => {
        setIsLoadingDir(false);
      });
    // Focus search on open
    setTimeout(() => searchRef.current?.focus(), 80);
  }, [user?.id, effectiveUser?.customer_id]);

  /* ─── Filter users ───────────────────────────────────────── */

  const filtered = search.trim()
    ? directory.filter((u) => {
        const q = search.toLowerCase();
        return (
          u.name.toLowerCase().includes(q) ||
          u.email.toLowerCase().includes(q) ||
          u.extension_number?.includes(q) ||
          u.department?.toLowerCase().includes(q) ||
          // Allow searching by DID: raw E.164 or formatted digits (strip non-digits for comparison)
          (u.assigned_did != null && u.assigned_did.replace(/\D/g, '').includes(q.replace(/\D/g, '')))
        );
      })
    : directory;

  /* ─── Selection ──────────────────────────────────────────── */

  const toggleUser = useCallback((userId: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(userId)) {
        next.delete(userId);
      } else {
        // For direct messages, only one participant
        if (convType === 'direct') {
          next.clear();
        }
        next.add(userId);
      }
      return next;
    });
  }, [convType]);

  // When switching to direct, clear multi-selections
  const handleTypeSwitch = useCallback((t: ConvType) => {
    setConvType(t);
    if (t === 'direct' && selectedIds.size > 1) {
      setSelectedIds(new Set());
    }
  }, [selectedIds.size]);

  /* ─── Create ─────────────────────────────────────────────── */

  const canCreate =
    selectedIds.size > 0 &&
    (convType === 'direct' || groupName.trim().length > 0);

  const handleCreate = useCallback(async () => {
    if (!canCreate || isCreating) return;
    setError(null);
    setIsCreating(true);
    try {
      const conv = await createConversation(
        convType,
        [...selectedIds],
        convType === 'group' ? groupName.trim() : undefined,
      );
      onCreated(conv);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create conversation');
    } finally {
      setIsCreating(false);
    }
  }, [canCreate, isCreating, convType, selectedIds, groupName, onCreated]);

  /* ─── Keyboard: close on Escape ─────────────────────────── */

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [onClose]);

  /* ─── Render ─────────────────────────────────────────────── */

  const selectedUsers = directory.filter((u) => selectedIds.has(u.user_id));

  return (
    <>
      {/* Backdrop */}
      <div
        onClick={onClose}
        aria-hidden="true"
        style={{
          position: 'fixed',
          inset: 0,
          background: 'var(--t-scrim)',
          backdropFilter: 'blur(4px)',
          zIndex: 300,
        }}
      />

      {/* Modal panel */}
      <div
        role="dialog"
        aria-modal="true"
        aria-label="New conversation"
        style={{
          position: 'fixed',
          top: '50%',
          left: '50%',
          transform: 'translate(-50%, -50%)',
          zIndex: 301,
          width: 480,
          maxWidth: 'calc(100vw - 32px)',
          maxHeight: 'calc(100vh - 64px)',
          display: 'flex',
          flexDirection: 'column',
          background: 'linear-gradient(180deg, #141720 0%, var(--t-canvas) 100%)',
          border: '1px solid var(--t-line)',
          borderRadius: 16,
          boxShadow: '0 24px 64px color-mix(in srgb, var(--u-shadow) 60%, transparent), 0 0 0 1px var(--t-line-soft)',
        }}
      >
        {/* Header */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '18px 20px 14px',
            borderBottom: '1px solid var(--t-line-soft)',
            flexShrink: 0,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
            <div
              style={{
                width: 36,
                height: 36,
                borderRadius: 10,
                background: 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 20%, transparent) 0%, color-mix(in srgb, var(--t-violet) 12%, transparent) 100%)',
                border: '1px solid color-mix(in srgb, var(--t-accent) 24%, transparent)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                color: 'var(--t-accent-text)',
                flexShrink: 0,
              }}
            >
              <UserPlus size={17} strokeWidth={2} />
            </div>
            <div>
              <div style={{ fontSize: '1rem', fontWeight: 700, color: 'var(--t-text)', letterSpacing: '-0.02em' }}>
                New Conversation
              </div>
              <div style={{ fontSize: '0.75rem', color: 'var(--t-text-dim)', marginTop: 2 }}>
                Start a direct message or group chat
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            style={{
              width: 28,
              height: 28,
              borderRadius: 8,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: 'var(--t-hover)',
              border: '1px solid var(--t-line)',
              color: 'var(--t-text-dim)',
              cursor: 'pointer',
              transition: 'background 0.15s, color 0.15s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--t-pressed)'; e.currentTarget.style.color = 'var(--t-text)'; }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'var(--t-hover)'; e.currentTarget.style.color = 'var(--t-text-dim)'; }}
          >
            <X size={14} strokeWidth={2} />
          </button>
        </div>

        {/* Body */}
        <div style={{ flex: 1, overflowY: 'auto', padding: '16px 20px', display: 'flex', flexDirection: 'column', gap: 14 }}>

          {/* Type toggle */}
          <div
            style={{
              display: 'flex',
              background: 'var(--t-hover)',
              border: '1px solid var(--t-line-soft)',
              borderRadius: 10,
              padding: 3,
            }}
          >
            {(['direct', 'group'] as ConvType[]).map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => handleTypeSwitch(t)}
                style={{
                  flex: 1,
                  padding: '8px 0',
                  borderRadius: 7,
                  border: 'none',
                  cursor: 'pointer',
                  fontSize: '0.8rem',
                  fontWeight: 600,
                  transition: 'background 0.15s, color 0.15s',
                  background: convType === t
                    ? 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 22%, transparent) 0%, color-mix(in srgb, var(--t-violet) 14%, transparent) 100%)'
                    : 'transparent',
                  color: convType === t ? 'var(--t-text)' : 'var(--t-text-faint)',
                  boxShadow: convType === t ? '0 0 0 1px color-mix(in srgb, var(--t-accent) 25%, transparent)' : 'none',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 6,
                }}
              >
                {t === 'direct' ? (
                  <>
                    <MessageSquare size={14} strokeWidth={2} />
                    Direct Message
                  </>
                ) : (
                  <>
                    <Users size={14} strokeWidth={2} />
                    Group Chat
                  </>
                )}
              </button>
            ))}
          </div>

          {/* Group name input (group only) */}
          {convType === 'group' && (
            <div>
              <label
                htmlFor="group-name"
                style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--t-text-dim)', display: 'block', marginBottom: 6, textTransform: 'uppercase', letterSpacing: '0.08em' }}
              >
                Group Name
              </label>
              <input
                id="group-name"
                type="text"
                value={groupName}
                onChange={(e) => setGroupName(e.target.value)}
                placeholder="e.g. Engineering Team"
                style={{
                  width: '100%',
                  padding: '9px 12px',
                  borderRadius: 9,
                  background: 'var(--t-hover)',
                  border: '1px solid var(--t-line)',
                  color: 'var(--t-text)',
                  fontSize: '0.875rem',
                  outline: 'none',
                  fontFamily: 'inherit',
                  boxSizing: 'border-box',
                }}
              />
            </div>
          )}

          {/* Selected chips */}
          {selectedUsers.length > 0 && (
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {selectedUsers.map((u) => (
                <button
                  key={u.user_id}
                  type="button"
                  onClick={() => toggleUser(u.user_id)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 5,
                    padding: '4px 8px 4px 6px',
                    borderRadius: 20,
                    background: 'color-mix(in srgb, var(--t-accent) 14%, transparent)',
                    border: '1px solid color-mix(in srgb, var(--t-accent) 28%, transparent)',
                    color: 'var(--t-accent-text)',
                    fontSize: '0.75rem',
                    fontWeight: 500,
                    cursor: 'pointer',
                    transition: 'background 0.12s',
                  }}
                  onMouseEnter={(e) => { e.currentTarget.style.background = 'color-mix(in srgb, var(--t-accent) 24%, transparent)'; }}
                  onMouseLeave={(e) => { e.currentTarget.style.background = 'color-mix(in srgb, var(--t-accent) 14%, transparent)'; }}
                >
                  <span
                    style={{
                      width: 18,
                      height: 18,
                      borderRadius: '50%',
                      background: 'color-mix(in srgb, var(--t-accent) 30%, transparent)',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontSize: '0.6rem',
                      fontWeight: 700,
                      color: 'var(--t-accent-text)',
                      flexShrink: 0,
                    }}
                  >
                    {(u.name || '?').charAt(0).toUpperCase()}
                  </span>
                  {u.name}
                  <span style={{ opacity: 0.6, marginLeft: 2, display: 'flex', alignItems: 'center' }}>
                    <X size={11} strokeWidth={2.5} />
                  </span>
                </button>
              ))}
            </div>
          )}

          {/* User search */}
          <div>
            <label
              htmlFor="user-search"
              style={{ fontSize: '0.72rem', fontWeight: 600, color: 'var(--t-text-dim)', display: 'block', marginBottom: 6, textTransform: 'uppercase', letterSpacing: '0.08em' }}
            >
              {convType === 'direct' ? 'Select Person' : 'Add Members'}
            </label>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 8,
                background: 'var(--t-hover)',
                border: '1px solid var(--t-line)',
                borderRadius: 9,
                padding: '0 12px',
                marginBottom: 8,
                boxSizing: 'border-box',
                width: '100%',
              }}
            >
              <Search size={14} strokeWidth={2} style={{ color: 'var(--t-text-faint)', flexShrink: 0 }} />
              <input
                id="user-search"
                ref={searchRef}
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search by name, email, or extension..."
                style={{
                  flex: 1,
                  padding: '9px 0',
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--t-text)',
                  fontSize: '0.875rem',
                  outline: 'none',
                  fontFamily: 'inherit',
                  width: '100%',
                }}
              />
            </div>

            {/* Directory list */}
            <div
              style={{
                maxHeight: 220,
                overflowY: 'auto',
                display: 'flex',
                flexDirection: 'column',
                gap: 2,
                scrollbarWidth: 'thin',
                scrollbarColor: 'var(--t-text-faint) transparent',
              }}
            >
              {isLoadingDir && (
                <div style={{ display: 'flex', justifyContent: 'center', padding: 24 }}>
                  <div style={{ width: 20, height: 20, border: '2px solid var(--t-line)', borderTopColor: 'var(--t-accent-line)', borderRadius: '50%', animation: 'spin 0.8s linear infinite' }} />
                </div>
              )}

              {!isLoadingDir && filtered.length === 0 && (
                <div style={{ fontSize: '0.8rem', color: 'var(--t-text-faint)', padding: '12px 4px', textAlign: 'center' }}>
                  No users found
                </div>
              )}

              {filtered.map((u) => {
                const isSelected = selectedIds.has(u.user_id);
                return (
                  <button
                    key={u.user_id}
                    type="button"
                    onClick={() => toggleUser(u.user_id)}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 10,
                      padding: '8px 10px',
                      borderRadius: 9,
                      border: '1px solid transparent',
                      background: isSelected
                        ? 'color-mix(in srgb, var(--t-accent) 10%, transparent)'
                        : 'transparent',
                      cursor: 'pointer',
                      textAlign: 'left',
                      width: '100%',
                      transition: 'background 0.12s',
                    }}
                    onMouseEnter={(e) => {
                      if (!isSelected) e.currentTarget.style.background = 'var(--t-hover)';
                    }}
                    onMouseLeave={(e) => {
                      if (!isSelected) e.currentTarget.style.background = 'transparent';
                    }}
                  >
                    {/* Avatar */}
                    <div
                      style={{
                        width: 32,
                        height: 32,
                        borderRadius: '50%',
                        background: 'color-mix(in srgb, var(--t-violet) 15%, transparent)',
                        border: '1px solid color-mix(in srgb, var(--t-violet) 25%, transparent)',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        fontSize: '0.8rem',
                        fontWeight: 700,
                        color: 'var(--t-violet)',
                        flexShrink: 0,
                        userSelect: 'none',
                      }}
                    >
                      {(u.name || '?').charAt(0).toUpperCase()}
                    </div>

                    {/* Info */}
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: '0.85rem', fontWeight: 500, color: 'var(--t-text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {u.name}
                      </div>
                      <div style={{ fontSize: '0.7rem', color: 'var(--t-text-dim)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {u.extension_number
                          ? u.assigned_did
                            ? `ext. ${u.extension_number} · ${formatPhoneNumber(u.assigned_did)}`
                            : `ext. ${u.extension_number}`
                          : u.assigned_did
                            ? formatPhoneNumber(u.assigned_did)
                            : u.email}
                        {u.department && ` · ${u.department}`}
                      </div>
                    </div>

                    {/* Checkmark */}
                    {isSelected && (
                      <div
                        style={{
                          width: 20,
                          height: 20,
                          borderRadius: '50%',
                          background: 'var(--t-accent)',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'center',
                          flexShrink: 0,
                          color: 'var(--t-text-strong)',
                        }}
                      >
                        <Check size={11} strokeWidth={2.5} />
                      </div>
                    )}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Error */}
          {error && (
            <div
              style={{
                padding: '10px 14px',
                borderRadius: 9,
                background: 'color-mix(in srgb, var(--t-danger-solid) 8%, transparent)',
                border: '1px solid color-mix(in srgb, var(--t-danger-solid) 20%, transparent)',
                color: 'var(--t-danger-fg)',
                fontSize: '0.8rem',
              }}
            >
              {error}
            </div>
          )}
        </div>

        {/* Footer */}
        <div
          style={{
            display: 'flex',
            justifyContent: 'flex-end',
            gap: 10,
            padding: '14px 20px 18px',
            borderTop: '1px solid var(--t-line-soft)',
            flexShrink: 0,
          }}
        >
          <button
            type="button"
            onClick={onClose}
            style={{
              padding: '8px 18px',
              borderRadius: 9,
              background: 'var(--t-hover)',
              border: '1px solid var(--t-line)',
              color: 'var(--t-text-dim)',
              fontSize: '0.85rem',
              fontWeight: 500,
              cursor: 'pointer',
              transition: 'background 0.15s, color 0.15s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--t-pressed)'; e.currentTarget.style.color = 'var(--t-text-dim)'; }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'var(--t-hover)'; e.currentTarget.style.color = 'var(--t-text-dim)'; }}
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void handleCreate()}
            disabled={!canCreate || isCreating}
            style={{
              padding: '8px 20px',
              borderRadius: 9,
              background: canCreate && !isCreating
                ? 'linear-gradient(135deg, var(--t-accent-hover) 0%, var(--t-accent) 100%)'
                : 'var(--t-pressed)',
              border: 'none',
              color: canCreate && !isCreating ? 'var(--t-text-strong)' : 'var(--t-line-strong)',
              fontSize: '0.85rem',
              fontWeight: 600,
              cursor: canCreate && !isCreating ? 'pointer' : 'not-allowed',
              transition: 'background 0.15s, opacity 0.15s',
              opacity: canCreate && !isCreating ? 1 : 0.6,
              boxShadow: canCreate && !isCreating ? '0 2px 10px color-mix(in srgb, var(--t-accent) 30%, transparent)' : 'none',
              display: 'flex',
              alignItems: 'center',
              gap: 6,
            }}
          >
            {isCreating ? (
              <>
                <div style={{ width: 13, height: 13, border: '2px solid var(--t-line-strong)', borderTopColor: 'var(--t-line-strong)', borderRadius: '50%', animation: 'spin 0.7s linear infinite' }} />
                Creating...
              </>
            ) : (
              convType === 'direct' ? 'Open Chat' : 'Create Group'
            )}
          </button>
        </div>
      </div>
    </>
  );
}
