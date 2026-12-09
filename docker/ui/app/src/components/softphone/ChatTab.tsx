import { useRef } from 'react';
import { ChevronLeft, Phone, Users } from 'lucide-react';
import { useChat } from '../../contexts/useChat';
import { useAuth } from '../../contexts/useAuth';
import { useSoftphone } from '../../contexts/useSoftphone';
import type { Conversation } from '../../types/chat';
import { ConversationList } from '../chat/ConversationList';
import { MessageThread, type ThreadHeaderInfo } from '../chat/MessageThread';
import { Avatar } from './HubParts';
import { PRESENCE_LABEL, toPresence, useDirectory } from './hubData';

/** The conversation open in the phone. `seed` covers the moment between
 *  creating a conversation and the list reloading with it. */
export interface ChatTarget {
  id: number;
  seed?: Conversation;
}

interface ChatTabProps {
  target: ChatTarget | null;
  onTarget: (target: ChatTarget | null) => void;
  onNewChat: () => void;
}

/**
 * Chat, phone-sized: the conversation list, and a thread you tap into. It is
 * the Chat page's own list, thread, bubbles and composer on the same
 * ChatContext (one socket, one unread count), in a narrower frame, so the two
 * can be open together without a second subscription.
 */
export function ChatTab({ target, onTarget, onNewChat }: ChatTabProps) {
  const { conversations, isLoading } = useChat();
  // Chat belongs to the person signed in (never a previewed customer).
  const { user } = useAuth();
  const { makeCall, connectionState, activeCall } = useSoftphone();
  const rootRef = useRef<HTMLDivElement>(null);

  const conversation: Conversation | null =
    target === null ? null : conversations.find((c) => c.id === target.id) ?? target.seed ?? null;

  // The other person's extension, to offer Call from the thread header. Read
  // only while a thread is open (same cache entry as Contacts).
  const { data: directory } = useDirectory(user?.customer_id ?? undefined, conversation !== null);

  const canDial = connectionState === 'registered' && (activeCall === null || activeCall.state === 'ended');

  const back = () => {
    onTarget(null);
    // The Back button is about to unmount: keep focus inside the phone.
    rootRef.current?.focus();
  };

  const renderHeader = ({ title, isGroup, other }: ThreadHeaderInfo) => {
    const presence = toPresence(other?.presence_status);
    const extension = other ? directory?.find((ext) => ext.user_id === other.user_id)?.extension : undefined;
    return (
      <div className="sp-thread-head">
        <button type="button" className="sp-iconbtn sp-iconbtn--ghost sp-hl" onClick={back} aria-label="Back to conversations" autoFocus>
          <ChevronLeft size={19} aria-hidden="true" />
        </button>
        <Avatar name={title} size="sm" shape={isGroup ? 'square' : 'circle'} presence={isGroup ? undefined : presence}>
          {isGroup ? <Users size={15} /> : undefined}
        </Avatar>
        <div className="sp-thread-head__who">
          <div className="sp-thread-head__name">{title}</div>
          <div className="sp-thread-head__sub" data-online={!isGroup && presence === 'available'}>
            {isGroup
              ? `${conversation?.participants.length ?? 0} members`
              : presence === 'available' ? 'Active now' : PRESENCE_LABEL[presence]}
          </div>
        </div>
        {!isGroup && extension && canDial && (
          <button
            type="button"
            className="sp-act sp-hl"
            data-kind="call"
            // makeCall never rejects (see SoftphoneContext).
            onClick={() => void makeCall(extension)}
            aria-label={`Call ${title}`}
            title="Call"
          >
            <Phone size={15} aria-hidden="true" />
          </button>
        )}
      </div>
    );
  };

  return (
    <div ref={rootRef} tabIndex={-1} className="sp-thread" style={{ outline: 'none' }}>
      {conversation ? (
        // Keyed by conversation: switching threads remounts with fresh state.
        <MessageThread key={conversation.id} conversation={conversation} renderHeader={renderHeader} compact />
      ) : (
        <ConversationList
          conversations={conversations}
          selectedId={null}
          onSelect={(id) => onTarget({ id })}
          onNewChat={onNewChat}
          isLoading={isLoading}
        />
      )}
    </div>
  );
}
