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
 * closes it on unmount or when `conversation` changes. Returns `undefined`
 * until the first effect has run.
 *
 * `options` is read when the session opens; a change takes effect with the
 * next conversation.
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
    // gets a session of its own. `conversation` and `options` are left out of
    // the dependencies: only the id decides which session is open.
    const opened = client.createSession(conversation, options);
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
