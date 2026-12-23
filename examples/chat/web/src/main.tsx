import { createChatClient } from '@tack-kit/client';
import type { Conversation } from '@tack-kit/core';
import { Chat, useConversationSession } from '@tack-kit/react';
import {
  type ReactNode,
  StrictMode,
  useCallback,
  useEffect,
  useState,
} from 'react';
import { createRoot } from 'react-dom/client';

import './style.css';

const client = createChatClient({ baseUrl: '/api' });

function App(): ReactNode {
  const [conversation, setConversation] = useState<Conversation>();
  const [error, setError] = useState<string>();
  const open = useCallback(() => {
    client
      .openCurrentConversation({ scope: 'example' })
      .then(setConversation, (failure: unknown) => {
        setError(String(failure));
      });
  }, []);
  useEffect(open, [open]);
  if (error !== undefined) return <p role="alert">{error}</p>;
  if (conversation === undefined) return null;
  return <ConversationView conversation={conversation} onGone={open} />;
}

function ConversationView({
  conversation,
  onGone,
}: {
  readonly conversation: Conversation;
  readonly onGone: () => void;
}): ReactNode {
  // The example server keeps conversations in memory, so a restart loses
  // them; open a new one instead of leaving the error on screen.
  const session = useConversationSession(client, conversation, {
    onError: (error) => {
      if (error.code === 'conversation_not_found') onGone();
    },
  });
  if (session === undefined) return null;
  return <Chat session={session} />;
}

const root = document.getElementById('root');
if (root !== null) {
  createRoot(root).render(
    <StrictMode>
      <main>
        <h1>tack-kit chat</h1>
        <App />
      </main>
    </StrictMode>,
  );
}
