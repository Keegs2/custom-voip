import { useState } from 'react';
import { Search, Plus, Users } from 'lucide-react';
import type { Conversation } from '../../types/chat';
import { useAuth } from '../../contexts/useAuth';

interface ConversationListProps {
  conversations: Conversation[];
  selectedId: number | null;
  onSelect: (id: number) => void;
  onNewChat: () => void;
  isLoading: boolean;
}

/* ─── Helpers ────────────────────────────────────────────── */

function formatRelativeTime(iso: string): string {
  const d = new Date(iso);
  const now = new Date();
  const diffMs = now.getTime() - d.getTime();
  const diffMins = Math.floor(diffMs / 60000);
  const diffHours = Math.floor(diffMs / 3600000);
  const diffDays = Math.floor(diffMs / 86400000);

  if (diffMins < 1) return 'now';
  if (diffMins < 60) return `${diffMins}m`;
  if (diffHours < 24) return `${diffHours}h`;
  if (diffDays < 7) return `${diffDays}d`;
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

/** Derive a stable hue for avatar background — consistent across the app */
function nameColor(name: string): string {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = name.charCodeAt(i) + ((hash << 5) - hash);
  }
  const hue = Math.abs(hash) % 360;
  return `hsl(${hue}, 55%, 58%)`;
}

/* ─── Single conversation row ────────────────────────────── */

interface ConvRowProps {
  conversation: Conversation;
  isSelected: boolean;
  currentUserId: number | undefined;
  onSelect: () => void;
}

function ConvRow({ conversation, isSelected, currentUserId, onSelect }: ConvRowProps) {
  const isGroup = conversation.type === 'group';

  const displayName = isGroup
    ? (conversation.name ?? 'Group')
    : (conversation.participants.find((p) => p.user_id !== currentUserId)?.name ?? 'Direct Message');

  const avatarColor = nameColor(displayName);
  const initial = displayName.charAt(0).toUpperCase();

  const preview = conversation.last_message?.content ?? null;
  const previewSender = conversation.last_message?.sender_name ?? null;
  const timestamp = conversation.last_message?.created_at ?? conversation.updated_at;
  const unread = conversation.unread_count;

  const previewText = preview
    ? (isGroup && previewSender ? `${previewSender.split(' ')[0]}: ${preview}` : preview)
    : 'No messages yet';

  return (
    <button
      type="button"
      onClick={onSelect}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '8px 14px',
        borderRadius: 8,
        background: isSelected
          ? 'linear-gradient(135deg, color-mix(in srgb, var(--t-accent) 16%, transparent) 0%, color-mix(in srgb, var(--t-accent) 8%, transparent) 100%)'
          : 'transparent',
        border: 'none',
        cursor: 'pointer',
        textAlign: 'left',
        width: '100%',
        transition: 'background 0.12s, color 0.12s',
      }}
      onMouseEnter={(e) => {
        if (!isSelected) {
          e.currentTarget.style.background = 'var(--t-hover)';
        }
      }}
      onMouseLeave={(e) => {
        if (!isSelected) {
          e.currentTarget.style.background = 'transparent';
        }
      }}
    >
      {/* Avatar with optional group icon overlay */}
      <div style={{ position: 'relative', flexShrink: 0 }}>
        <div
          style={{
            width: 40,
            height: 40,
            borderRadius: isGroup ? 11 : '50%',
            background: `color-mix(in srgb, ${avatarColor} 12%, transparent)`,
            border: `1.5px solid color-mix(in srgb, ${avatarColor} 22%, transparent)`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: '0.9rem',
            fontWeight: 700,
            color: avatarColor,
            userSelect: 'none',
            flexShrink: 0,
          }}
        >
          {isGroup ? (
            <Users size={17} strokeWidth={2} style={{ color: avatarColor }} />
          ) : (
            initial
          )}
        </div>

        {/* Unread notification dot on avatar corner */}
        {unread > 0 && (
          <div
            style={{
              position: 'absolute',
              top: -2,
              right: -2,
              width: 11,
              height: 11,
              borderRadius: '50%',
              background: 'var(--t-accent)',
              border: '2px solid var(--t-line)',
              boxShadow: '0 0 6px color-mix(in srgb, var(--t-accent) 60%, transparent)',
            }}
          />
        )}

        {/* Presence dot — shown on DMs when no unread badge (avoid overlap) */}
        {!isGroup && unread === 0 && (() => {
          const other = conversation.participants.find((p) => p.user_id !== currentUserId);
          const isOnline = other?.presence_status === 'available';
          return (
            <div
              style={{
                position: 'absolute',
                bottom: 0,
                right: 0,
                width: 10,
                height: 10,
                borderRadius: '50%',
                background: isOnline ? 'var(--t-ok-solid)' : 'var(--t-line-strong)',
                border: '2px solid var(--t-line)',
              }}
            />
          );
        })()}
      </div>

      {/* Text content */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 4 }}>
          <span
            style={{
              fontSize: '0.825rem',
              fontWeight: (isSelected || unread > 0) ? 700 : 500,
              color: isSelected ? 'var(--t-text)' : (unread > 0 ? 'var(--t-text-dim)' : 'var(--t-text-faint)'),
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              flex: 1,
              letterSpacing: '-0.01em',
            }}
          >
            {displayName}
          </span>
          <span
            style={{
              fontSize: '0.68rem',
              color: unread > 0 ? 'var(--t-accent-text)' : 'var(--t-line-strong)',
              flexShrink: 0,
              fontVariantNumeric: 'tabular-nums',
              fontWeight: unread > 0 ? 600 : 400,
            }}
          >
            {formatRelativeTime(timestamp)}
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 4, marginTop: 2 }}>
          <span
            style={{
              fontSize: '0.775rem',
              color: unread > 0 ? 'var(--t-text-dim)' : '#3d4f63',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              flex: 1,
            }}
          >
            {previewText}
          </span>

          {/* Unread count badge */}
          {unread > 0 && (
            <span
              style={{
                minWidth: 19,
                height: 19,
                borderRadius: 10,
                background: 'linear-gradient(135deg, var(--t-accent-hover) 0%, var(--t-accent) 100%)',
                color: 'var(--t-text-on-accent)',
                fontSize: '0.62rem',
                fontWeight: 700,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                padding: '0 5px',
                flexShrink: 0,
                letterSpacing: '0.02em',
                boxShadow: '0 1px 6px color-mix(in srgb, var(--t-accent) 45%, transparent)',
              }}
            >
              {unread > 99 ? '99+' : unread}
            </span>
          )}
        </div>
      </div>
    </button>
  );
}

/* ─── Main component ─────────────────────────────────────── */

export function ConversationList({
  conversations,
  selectedId,
  onSelect,
  onNewChat,
  isLoading,
}: ConversationListProps) {
  const { user } = useAuth();
  const [search, setSearch] = useState('');
  const [searchFocused, setSearchFocused] = useState(false);

  const currentUserId = user?.id;

  const filtered = search.trim()
    ? conversations.filter((c) => {
        const q = search.toLowerCase();
        if (c.name?.toLowerCase().includes(q)) return true;
        return c.participants.some(
          (p) => p.name.toLowerCase().includes(q) || p.email.toLowerCase().includes(q),
        );
      })
    : conversations;

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        minHeight: 0,
      }}
    >
      {/* Header bar */}
      <div
        style={{
          padding: '18px 16px 12px',
          flexShrink: 0,
          borderBottom: '1px solid var(--t-line-soft)',
        }}
      >
        {/* Title row */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            marginBottom: 12,
          }}
        >
          <span
            style={{
              fontSize: '0.7rem',
              fontWeight: 700,
              color: 'var(--t-text-faint)',
              textTransform: 'uppercase',
              letterSpacing: '0.12em',
            }}
          >
            Messages
          </span>

          {/* New conversation button */}
          <button
            type="button"
            onClick={onNewChat}
            title="New conversation"
            aria-label="New conversation"
            style={{
              background: 'color-mix(in srgb, var(--t-accent) 12%, transparent)',
              border: '1px solid color-mix(in srgb, var(--t-accent) 25%, transparent)',
              borderRadius: 7,
              cursor: 'pointer',
              color: 'var(--t-accent-text)',
              display: 'flex',
              alignItems: 'center',
              gap: 5,
              padding: '5px 9px',
              fontSize: '0.72rem',
              fontWeight: 600,
              transition: 'background 0.15s',
              flexShrink: 0,
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = 'color-mix(in srgb, var(--t-accent) 20%, transparent)'; }}
            onMouseLeave={(e) => { e.currentTarget.style.background = 'color-mix(in srgb, var(--t-accent) 12%, transparent)'; }}
          >
            <Plus size={13} strokeWidth={2} />
            New
          </button>
        </div>

        {/* Search input */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 8,
            background: searchFocused ? 'var(--t-pressed)' : 'var(--t-hover)',
            border: searchFocused
              ? '1px solid color-mix(in srgb, var(--t-accent) 30%, transparent)'
              : '1px solid var(--t-line-soft)',
            borderRadius: 9,
            padding: '7px 11px',
            transition: 'border-color 0.15s, background 0.15s',
          }}
        >
          <Search
            size={13}
            strokeWidth={2}
            style={{ color: searchFocused ? 'var(--t-accent-text)' : 'var(--t-line-strong)', flexShrink: 0, transition: 'color 0.15s' }}
          />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onFocus={() => setSearchFocused(true)}
            onBlur={() => setSearchFocused(false)}
            placeholder="Search conversations"
            aria-label="Search conversations"
            style={{
              flex: 1,
              background: 'transparent',
              border: 'none',
              outline: 'none',
              color: 'var(--t-text)',
              fontSize: '0.8rem',
              fontFamily: 'inherit',
            }}
          />
        </div>
      </div>

      {/* Conversation list */}
      <div
        style={{
          flex: 1,
          overflowY: 'auto',
          padding: '8px 8px 16px',
          display: 'flex',
          flexDirection: 'column',
          gap: 2,
          scrollbarWidth: 'thin',
          scrollbarColor: 'var(--t-text-faint) transparent',
        }}
      >
        {isLoading && (
          <div style={{ display: 'flex', justifyContent: 'center', padding: 32 }}>
            <div
              style={{
                width: 22,
                height: 22,
                border: '2px solid var(--t-line-soft)',
                borderTopColor: 'var(--t-accent-line)',
                borderRadius: '50%',
                animation: 'spin 0.8s linear infinite',
              }}
            />
          </div>
        )}

        {!isLoading && filtered.length === 0 && (
          <div
            style={{
              padding: '36px 16px',
              textAlign: 'center',
              fontSize: '0.8rem',
              color: 'var(--t-text-faint)',
              lineHeight: 1.7,
            }}
          >
            {search
              ? `No conversations match "${search}".`
              : 'No conversations yet. Hit the + button to start one.'}
          </div>
        )}

        {filtered.map((c) => (
          <ConvRow
            key={c.id}
            conversation={c}
            isSelected={c.id === selectedId}
            currentUserId={currentUserId}
            onSelect={() => onSelect(c.id)}
          />
        ))}
      </div>
    </div>
  );
}
