import { createChatClient } from '@tack-kit/client';
import { Chat, useChat } from '@tack-kit/react';
import { type ReactNode, StrictMode } from 'react';
import { createRoot } from 'react-dom/client';

import './style.css';

const client = createChatClient({ baseUrl: '/api' });

function App(): ReactNode {
  const { session, error, retry } = useChat(client, 'example');
  if (error !== undefined) {
    return (
      <p role="alert">
        {error.message}{' '}
        <button type="button" onClick={retry}>
          Try again
        </button>
      </p>
    );
  }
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
