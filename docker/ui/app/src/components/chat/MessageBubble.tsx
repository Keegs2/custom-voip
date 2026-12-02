import type { Message } from '../../types/chat';

interface MessageBubbleProps {
  message: Message;
  isOwn: boolean;
  /** When true, hide avatar + sender name (consecutive messages from same sender) */
  isGrouped: boolean;
  /** Whether this is a group conversation — only show sender name in groups */
  isGroup: boolean;
  /** When true, this is the last message before a different sender — show avatar here */
  isLastInGroup?: boolean;
}

/* ─── Helpers ────────────────────────────────────────────── */

function formatTimestamp(iso: string, full = false): string {
  const d = new Date(iso);
  if (full) {
    return d.toLocaleString([], {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function getInitial(name: string): string {
  return name.charAt(0).toUpperCase();
}

/** Derive a stable hue from a string so each participant gets a consistent color */
function nameColor(name: string): string {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = name.charCodeAt(i) + ((hash << 5) - hash);
  }
  const hue = Math.abs(hash) % 360;
  return `hsl(${hue}, 60%, 62%)`;
}

/* ─── Component ──────────────────────────────────────────── */

export function MessageBubble({ message, isOwn, isGrouped, isGroup, isLastInGroup = false }: MessageBubbleProps) {
  const isDeleted = Boolean(message.deleted_at);
  const isEdited = Boolean(message.edited_at) && !isDeleted;
  const avatarColor = nameColor(message.sender_name);

  const bubbleStyles: React.CSSProperties = {
    padding: '9px 13px',
    borderRadius: isOwn
      ? isGrouped ? '14px 4px 4px 14px' : '14px 4px 14px 14px'
      : isGrouped ? '4px 14px 14px 4px' : '4px 14px 14px 14px',
    wordBreak: 'break-word',
    whiteSpace: 'pre-wrap',
    lineHeight: 1.55,
    fontSize: '0.875rem',
    position: 'relative',
    ...(isOwn
      ? {
          background: 'linear-gradient(135deg, var(--t-accent-hover) 0%, var(--t-accent) 100%)',
          color: 'var(--t-text-on-accent)',
          boxShadow: '0 2px 12px color-mix(in srgb, var(--t-accent) 25%, transparent)',
        }
      : {
          background: 'var(--t-hover)',
          border: '1px solid var(--t-line)',
          color: 'var(--t-text)',
        }),
    ...(isDeleted
      ? {
          background: 'transparent',
          border: '1px dashed var(--t-line)',
          color: 'var(--t-text-faint)',
          fontStyle: 'italic',
          boxShadow: 'none',
        }
      : {}),
  };

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: isOwn ? 'flex-end' : 'flex-start',
        marginTop: isGrouped ? 2 : 12,
        paddingLeft: isOwn ? 0 : 44,
        paddingRight: isOwn ? 4 : 0,
        position: 'relative',
      }}
    >
      {/* Message content column — width:100% lets the child bubble measure maxWidth:70%
          against the full padded row width rather than its own shrink-wrapped content */}
      <div
        style={{
          display: 'flex',
          flexDirection: 'column',
          alignItems: isOwn ? 'flex-end' : 'flex-start',
          width: '100%',
          minWidth: 0,
        }}
      >
        {/* Sender name — only in group conversations, not own messages, not grouped */}
        {isGroup && !isOwn && !isGrouped && (
          <span
            style={{
              fontSize: '0.7rem',
              fontWeight: 600,
              color: avatarColor,
              marginBottom: 3,
              paddingLeft: 2,
              letterSpacing: '-0.01em',
            }}
          >
            {message.sender_name}
          </span>
        )}

        {/* Bubble wrapper — position:relative so the avatar anchors to this height only.
            alignSelf + width:fit-content keeps the wrapper tight around the bubble so the
            absolute-positioned avatar centers on the bubble, not the full column width. */}
        <div style={{ position: 'relative', alignSelf: isOwn ? 'flex-end' : 'flex-start', maxWidth: '70%' }}>
          {/* Avatar — shown on the last message before sender changes, left of bubble */}
          {!isOwn && isLastInGroup && (
            <div
              style={{
                position: 'absolute',
                top: '50%',
                transform: 'translateY(-50%)',
                left: -40,            /* 32px avatar + 8px gap = 40px */
                width: 32,
                height: 32,
                borderRadius: '50%',
                background: 'var(--t-pressed)',
                border: '2px solid var(--t-line-strong)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: '0.75rem',
                fontWeight: 700,
                color: avatarColor,
                flexShrink: 0,
                userSelect: 'none',
              }}
            >
              {getInitial(message.sender_name)}
            </div>
          )}

          <div
            title={formatTimestamp(message.created_at, true)}
            style={bubbleStyles}
          >
            {isDeleted ? (
              'This message was deleted'
            ) : (
              message.content ?? <span style={{ opacity: 0.5 }}>[no content]</span>
            )}
          </div>
        </div>

        {/* Metadata row: time + edited */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 4,
            marginTop: 2,
            paddingLeft: 2,
            paddingRight: 2,
          }}
        >
          <span
            style={{
              fontSize: '0.65rem',
              color: 'var(--t-text-faint)',
              fontVariantNumeric: 'tabular-nums',
            }}
          >
            {formatTimestamp(message.created_at)}
          </span>
          {isEdited && (
            <span style={{ fontSize: '0.6rem', color: 'var(--t-text-faint)', fontStyle: 'italic' }}>
              edited
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
