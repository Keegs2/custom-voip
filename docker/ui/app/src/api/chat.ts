import { ApiError, apiRequest, getAuthToken, handleUnauthorized } from './client';
import { validateUpload, CHAT_ATTACHMENT_CONSTRAINTS } from '../lib/uploadValidation';
import type { Attachment, Conversation, Message } from '../types/chat';

/**
 * List all conversations the current user is a participant of.
 */
export async function listConversations(): Promise<Conversation[]> {
  return apiRequest<Conversation[]>('GET', '/chat/conversations');
}

/**
 * Create a new direct or group conversation.
 */
export async function createConversation(
  type: 'direct' | 'group',
  participantIds: number[],
  name?: string,
): Promise<Conversation> {
  return apiRequest<Conversation>('POST', '/chat/conversations', {
    type,
    participant_user_ids: participantIds,
    name: name ?? null,
  });
}

/**
 * Get a single conversation by ID (includes participants).
 */
export async function getConversation(id: number): Promise<Conversation> {
  return apiRequest<Conversation>('GET', `/chat/conversations/${id}`);
}

/**
 * List messages for a conversation. Pass beforeId for cursor-based pagination
 * to fetch older messages (messages with id < beforeId).
 */
export async function listMessages(conversationId: number, beforeId?: number): Promise<Message[]> {
  const qs = beforeId !== undefined ? `?before_id=${beforeId}` : '';
  return apiRequest<Message[]>('GET', `/chat/conversations/${conversationId}/messages${qs}`);
}

/**
 * Send a new message to a conversation.
 */
export async function sendMessage(
  conversationId: number,
  content: string,
  messageType: Message['message_type'] = 'text',
  replyToId?: number,
): Promise<Message> {
  return apiRequest<Message>('POST', `/chat/conversations/${conversationId}/messages`, {
    content,
    message_type: messageType,
    reply_to_id: replyToId ?? null,
  });
}

/**
 * Edit an existing message (sender only). Contract C6: `PUT /chat/messages/{id}`.
 * The other participants receive a `message_edited` event over the chat socket.
 */
export async function editMessage(messageId: number, content: string): Promise<Message> {
  return apiRequest<Message>('PUT', `/chat/messages/${messageId}`, { content });
}

/**
 * Soft-delete a message. The message remains but deleted_at is set.
 */
export async function deleteMessage(conversationId: number, messageId: number): Promise<void> {
  return apiRequest<void>('DELETE', `/chat/conversations/${conversationId}/messages/${messageId}`);
}

/**
 * Mark all messages in a conversation as read for the current user.
 */
export async function markConversationRead(conversationId: number): Promise<void> {
  return apiRequest<void>('PUT', `/chat/conversations/${conversationId}/read`);
}

/**
 * Send a typing indicator for the current user in a conversation.
 */
export async function sendTypingIndicator(conversationId: number): Promise<void> {
  return apiRequest<void>('POST', `/chat/conversations/${conversationId}/typing`);
}

/**
 * Get the total unread message count across all conversations.
 * Returns 0 on failure so it never breaks the UI badge.
 */
export async function getUnreadCount(): Promise<number> {
  try {
    const result = await apiRequest<{ total_unread: number }>('GET', '/chat/unread');
    return result.total_unread ?? 0;
  } catch {
    return 0;
  }
}

/**
 * Upload a file into a conversation. Contract C6:
 * `POST /chat/upload?conversation_id=<id>`, multipart field `file`.
 *
 * Without `messageId` the server creates the file/image message itself; with
 * it, the attachment is linked to that message (which must belong to the same
 * conversation — the server rejects anything else).
 */
export async function uploadFile(
  conversationId: number,
  file: File,
  messageId?: number,
): Promise<Attachment> {
  // Client-side guard mirroring the server: reject oversized or disallowed
  // attachments before sending. The server remains the source of truth.
  const validation = validateUpload(file, CHAT_ATTACHMENT_CONSTRAINTS);
  if (!validation.ok) {
    throw new Error(validation.error);
  }

  const query = new URLSearchParams({ conversation_id: String(conversationId) });
  if (messageId !== undefined) query.set('message_id', String(messageId));
  const path = `/chat/upload?${query.toString()}`;

  const token = getAuthToken();
  const formData = new FormData();
  formData.append('file', file);

  const response = await fetch(`/api${path}`, {
    method: 'POST',
    headers: {
      Accept: 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: formData,
  });

  if (response.status === 401 && handleUnauthorized(path, token !== null)) {
    throw new ApiError(401, 'Session expired. Please sign in again.');
  }

  if (!response.ok) {
    let detail = `Upload failed (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') detail = body.detail;
    } catch {
      /* non-JSON error body — keep the status message */
    }
    throw new ApiError(response.status, detail);
  }

  return response.json() as Promise<Attachment>;
}
