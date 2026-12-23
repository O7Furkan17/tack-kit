import type {
  ChatClient,
  ConversationSession,
  SessionOptions,
  SessionState,
} from '@tack-kit/client';
import type { Conversation, Timeline } from '@tack-kit/core';
import { useEffect, useState, useSyncExternalStore } from 'react';

/**
 * Opens a session for one conversation while the component is mounted, and
 * closes it on unmount or when the conversation's id or `client` changes.
 * Returns `undefined` until the session for this id is open.
 *
 * Only the conversation's id is used: the session reads the conversation
 * itself, so its replay boundary is current. `options` is read when the
 * session opens; a later change takes effect with the next session.
 */
export function useConversationSession(
  client: ChatClient,
  conversation: Conversation | string,
  options?: SessionOptions,
): ConversationSession | undefined {
  const [session, setSession] = useState<ConversationSession>();
  const id = typeof conversation === 'string' ? conversation : conversation.id;
  useEffect(() => {
    // A closed session cannot start again, so StrictMode's second effect
    // gets a session of its own. Only the id is passed: a `Conversation`
    // object may be old, and its `lastSeq` would become the replay boundary.
    const opened = client.createSession(id, options);
    opened.start();
    setSession(opened);
    return () => {
      opened.close();
    };
  }, [client, id]);
  return session?.conversationId === id ? session : undefined;
}

/** The timeline and state of a session, kept current for rendering. */
export interface SessionView {
  readonly timeline: Timeline;
  readonly state: SessionState;
}

/** Reads a session's timeline and state, rendering again when either changes. */
export function useSessionView(session: ConversationSession): SessionView {
  const timeline = useSyncExternalStore(
    session.timeline.subscribe,
    session.timeline.getSnapshot,
  );
  const state = useSyncExternalStore(
    (listener) => session.subscribe(listener),
    () => session.getState(),
  );
  return { timeline, state };
}
