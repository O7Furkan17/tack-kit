import {
  type ChatClient,
  type ConversationSession,
  type SessionOptions,
  type SessionState,
  TackKitError,
} from '@tack-kit/client';
import type { Conversation, Timeline } from '@tack-kit/core';
import { useEffect, useState, useSyncExternalStore } from 'react';

/** What {@link useChat} returns. */
export interface ChatHandle {
  /** The open session, or `undefined` while the conversation opens. */
  readonly session: ConversationSession | undefined;
  /** Why the conversation could not be opened, until {@link retry}. */
  readonly error: TackKitError | undefined;
  /** Tries to open the conversation again after an error. */
  readonly retry: () => void;
}

/**
 * Opens the caller's current conversation in `scope` and a session for it,
 * for as long as the component is mounted.
 *
 * When the server no longer knows the conversation (`conversation_not_found`),
 * the current conversation is opened again, which gives a new one. `options`
 * is read when a session opens, like {@link useConversationSession}.
 */
export function useChat(
  client: ChatClient,
  scope: string,
  options?: SessionOptions,
): ChatHandle {
  const [opened, setOpened] = useState<{
    readonly client: ChatClient;
    readonly scope: string;
    readonly id: string;
  }>();
  const [error, setError] = useState<TackKitError>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    setError(undefined);
    client.openCurrentConversation({ scope }).then(
      (conversation) => {
        if (live) setOpened({ client, scope, id: conversation.id });
      },
      (failure: unknown) => {
        if (live) setError(asError(failure));
      },
    );
    return () => {
      live = false;
    };
  }, [client, scope, attempt]);
  const id =
    opened?.client === client && opened.scope === scope ? opened.id : undefined;
  const [session, setSession] = useState<ConversationSession>();
  useEffect(() => {
    if (id === undefined) return;
    const created = client.createSession(id, {
      ...options,
      onError: (failure) => {
        options?.onError?.(failure);
        if (failure.code === 'conversation_not_found') {
          setAttempt((count) => count + 1);
        }
      },
    });
    created.start();
    setSession(created);
    return () => {
      created.close();
    };
  }, [client, id]);
  return {
    session:
      id !== undefined && session?.conversationId === id ? session : undefined,
    error,
    retry: () => {
      setAttempt((count) => count + 1);
    },
  };
}

function asError(failure: unknown): TackKitError {
  return failure instanceof TackKitError
    ? failure
    : new TackKitError({
        code: 'network',
        message: 'The conversation could not be opened.',
        status: 0,
        retryable: true,
        cause: failure,
      });
}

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
