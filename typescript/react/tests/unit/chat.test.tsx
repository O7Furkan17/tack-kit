import {
  type ChatClient,
  type ConversationSession,
  type SessionOptions,
  type SessionState,
  TackKitError,
} from '@tack-kit/client';
import type { Timeline, TimelineItem } from '@tack-kit/core';
import { StrictMode, act } from 'react';
import { type Root, createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  type ChatHandle,
  Chat,
  useChat,
  useConversationSession,
} from '../../src/index.js';

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const IDLE: SessionState = {
  connection: 'open',
  archived: false,
  sentTurns: [],
  answeringCards: [],
  replayedTo: 0,
};

function timeline(
  items: readonly TimelineItem[],
  turns: Record<string, Timeline['turns'][string]> = {},
  openRunId?: string,
): Timeline {
  return {
    items,
    keys: items.map((_, index) => String(index)),
    turns,
    clientTurns: {},
    archived: false,
    cursor: items.length,
    after: 0,
    ...(openRunId === undefined ? {} : { openRunId }),
  };
}

class FakeSession {
  constructor(readonly conversationId = 'c1') {}
  current = timeline([]);
  state = IDLE;
  closed = false;
  private readonly listeners = new Set<() => void>();
  readonly sendText = vi.fn(() => Promise.resolve({}));
  readonly cancelTurn = vi.fn(() => Promise.resolve({}));
  readonly sendNow = vi.fn(() => Promise.resolve({}));
  readonly retryTurn = vi.fn(() => Promise.resolve({}));
  readonly loadEarlier = vi.fn(() => Promise.resolve());
  readonly start = vi.fn();
  readonly timeline = {
    getSnapshot: (): Timeline => this.current,
    subscribe: (listener: () => void): (() => void) => {
      this.listeners.add(listener);
      return () => this.listeners.delete(listener);
    },
  };
  getState(): SessionState {
    return this.state;
  }
  subscribe(listener: () => void): () => void {
    return this.timeline.subscribe(listener);
  }
  canRetry(): boolean {
    return true;
  }
  close(): void {
    this.closed = true;
  }
  show(next: Timeline): void {
    this.current = next;
    for (const listener of this.listeners) listener();
  }
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  act(() => {
    root.unmount();
  });
  container.remove();
});

function render(session: FakeSession): void {
  act(() => {
    root.render(<Chat session={session as unknown as ConversationSession} />);
  });
}

function box(): HTMLTextAreaElement {
  const found = container.querySelector('textarea');
  if (found === null) throw new Error('no message box');
  return found;
}

function button(name: string): HTMLButtonElement | undefined {
  return [...container.querySelectorAll('button')].find(
    (element) => element.textContent === name,
  );
}

function type(text: string): void {
  // React tracks the value it last set, so set it through the prototype.
  const descriptor = Object.getOwnPropertyDescriptor(
    HTMLTextAreaElement.prototype,
    'value',
  );
  act(() => {
    descriptor?.set?.call(box(), text);
    box().dispatchEvent(new Event('input', { bubbles: true }));
  });
}

function press(key: string, init: KeyboardEventInit = {}): void {
  act(() => {
    box().dispatchEvent(
      new KeyboardEvent('keydown', { key, bubbles: true, ...init }),
    );
  });
}

const RUNNING = timeline(
  [
    {
      kind: 'message',
      id: 'm1',
      role: 'user',
      text: 'Hi',
      state: 'done',
      turnId: 't1',
    },
    {
      kind: 'message',
      id: 'm2',
      role: 'assistant',
      text: 'Hel',
      state: 'streaming',
      turnId: 't1',
    },
  ],
  { t1: 'running' },
  't1',
);

describe('Chat', () => {
  it('sends on Enter, clears the box and keeps Shift+Enter for a new line', () => {
    const session = new FakeSession();
    render(session);

    type('Hello');
    press('Enter', { shiftKey: true });
    expect(session.sendText).not.toHaveBeenCalled();

    press('Enter');
    expect(session.sendText).toHaveBeenCalledWith('Hello');
    expect(box().value).toBe('');
  });

  it('puts a refused message back and says why', async () => {
    const session = new FakeSession();
    session.sendText.mockReturnValueOnce(
      Promise.reject(
        new TackKitError({
          code: 'queue_full',
          message: 'Too many messages are waiting.',
          status: 409,
          retryable: false,
        }),
      ),
    );
    render(session);

    type('Sixth');
    press('Enter');
    await act(async () => {
      await Promise.resolve();
    });

    expect(box().value).toBe('Sixth');
    expect(container.querySelector('[role="alert"]')?.textContent).toBe(
      'Too many messages are waiting.',
    );
    type('Sixth!');
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it('does not send blank text', () => {
    const session = new FakeSession();
    render(session);

    type('   ');
    press('Enter');

    expect(session.sendText).not.toHaveBeenCalled();
  });

  it('stops the running turn with the Stop button and with Escape', () => {
    const session = new FakeSession();
    session.current = RUNNING;
    render(session);

    act(() => {
      button('Stop')?.click();
    });
    expect(document.activeElement).toBe(box());
    press('Escape');

    expect(session.cancelTurn.mock.calls).toStrictEqual([['t1'], ['t1']]);
  });

  it('shows Stop only while a turn runs', () => {
    const session = new FakeSession();
    session.current = RUNNING;
    render(session);
    expect(button('Stop')).toBeDefined();

    act(() => {
      session.show(timeline(RUNNING.items, { t1: 'succeeded' }));
    });

    expect(button('Stop')).toBeUndefined();
  });

  it('offers send now on the last queued text turn before an intent', () => {
    const session = new FakeSession();
    session.current = timeline(
      [
        ...RUNNING.items,
        { kind: 'pending', turnId: 't2', source: 'text', text: 'One' },
        { kind: 'pending', turnId: 't3', source: 'text', text: 'Two' },
        { kind: 'pending', turnId: 't4', source: 'intent', intent: 'go' },
        { kind: 'pending', turnId: 't5', source: 'text', text: 'Three' },
      ],
      { t1: 'running', t2: 'queued', t3: 'queued', t4: 'queued', t5: 'queued' },
      't1',
    );
    render(session);

    const offers = [...container.querySelectorAll('li')].map(
      (row) => row.querySelector('button')?.textContent,
    );
    act(() => {
      button('Send now')?.click();
    });

    expect(offers).toStrictEqual(['Remove', 'Send now', 'Remove', 'Remove']);
    expect(session.sendNow).toHaveBeenCalledWith('t3');
  });

  it('marks the answer of a stopped turn', () => {
    const session = new FakeSession();
    session.current = timeline(RUNNING.items, { t1: 'cancelled' });
    render(session);

    expect(container.querySelector('.tk-assistant')?.textContent).toBe(
      'Assistant: Hel Stopped',
    );
    expect(container.querySelector('.tk-user')?.textContent).toBe('You: Hi');
  });

  it('removes a queued turn by cancelling it', () => {
    const session = new FakeSession();
    session.current = timeline(
      [{ kind: 'pending', turnId: 't2', source: 'text', text: 'One' }],
      { t2: 'queued' },
    );
    render(session);

    act(() => {
      button('Remove')?.click();
    });

    expect(session.cancelTurn).toHaveBeenCalledWith('t2');
  });

  it('says the queue is paused when only a card answer waits', () => {
    const session = new FakeSession();
    session.current = timeline(RUNNING.items, {
      t1: 'cancelled',
      t2: 'queued',
    });
    render(session);

    expect(container.querySelector('.tk-paused')?.textContent).toBe(
      'Paused. Send a message to continue.',
    );
    expect(container.querySelector('.tk-queue')).toBeNull();
  });

  describe('after a stop', () => {
    const waiting = {
      kind: 'pending',
      turnId: 't2',
      source: 'text',
      text: 'Next',
    } as const;
    const paused = 'Paused. Send a message to continue.';
    const status = (): string | null | undefined =>
      container.querySelector('[role="status"]')?.textContent;

    beforeEach(() => {
      vi.useFakeTimers();
    });
    afterEach(() => {
      vi.useRealTimers();
    });

    it('says the queue is paused once no turn has started for a moment', () => {
      const session = new FakeSession();
      session.current = timeline(
        [...RUNNING.items, waiting],
        { t1: 'running', t2: 'queued' },
        't1',
      );
      render(session);

      act(() => {
        session.show(
          timeline([...RUNNING.items, waiting], {
            t1: 'cancelled',
            t2: 'queued',
          }),
        );
      });
      expect(status()).toBe('Answer stopped.');
      expect(container.querySelector('.tk-paused')).toBeNull();
      act(() => {
        vi.advanceTimersByTime(300);
      });

      expect(container.querySelector('.tk-paused')?.textContent).toBe(paused);
      expect(status()).toBe(paused);
      expect(button('Send now')).toBeDefined();
    });

    it('says nothing of a pause when the next turn starts right after', () => {
      const session = new FakeSession();
      session.current = timeline(
        [...RUNNING.items, waiting],
        { t1: 'running', t2: 'queued' },
        't1',
      );
      render(session);

      act(() => {
        session.show(
          timeline([...RUNNING.items, waiting], {
            t1: 'succeeded',
            t2: 'queued',
          }),
        );
      });
      act(() => {
        vi.advanceTimersByTime(100);
      });
      expect(container.querySelector('.tk-paused')).toBeNull();
      act(() => {
        session.show(
          timeline(RUNNING.items, { t1: 'succeeded', t2: 'running' }, 't2'),
        );
        vi.advanceTimersByTime(1000);
      });

      expect(container.querySelector('.tk-paused')).toBeNull();
      expect(status()).toBe('Answer finished.');
    });

    it('does not announce a pause it finds when it opens', () => {
      const session = new FakeSession();
      session.current = timeline([...RUNNING.items, waiting], {
        t1: 'cancelled',
        t2: 'queued',
      });
      render(session);
      act(() => {
        vi.advanceTimersByTime(1000);
      });

      expect(container.querySelector('.tk-paused')?.textContent).toBe(paused);
      expect(status()).toBe('');
    });
  });

  it('keeps the transcript quiet and announces once how an answer ended', () => {
    const session = new FakeSession();
    session.current = RUNNING;
    render(session);
    const log = container.querySelector('[role="log"]');
    const status = container.querySelector('[role="status"]');
    expect(log?.getAttribute('aria-live')).toBe('off');
    expect(status?.textContent).toBe('');

    act(() => {
      session.show(timeline(RUNNING.items, { t1: 'cancelled' }));
    });

    expect(status?.textContent).toBe('Answer stopped.');
  });

  it('announces nothing for answers that ended before the page opened', () => {
    const session = new FakeSession();
    session.state = { ...IDLE, replayedTo: 40 };
    session.current = { ...RUNNING, cursor: 30 };
    render(session);

    act(() => {
      session.show({
        ...timeline(RUNNING.items, { t1: 'succeeded' }),
        cursor: 40,
      });
    });
    expect(container.querySelector('[role="status"]')?.textContent).toBe('');

    act(() => {
      session.show({
        ...RUNNING,
        turns: { t1: 'running' },
        openRunId: 't1',
        cursor: 41,
      });
    });
    act(() => {
      session.show({
        ...timeline(RUNNING.items, { t1: 'succeeded' }),
        cursor: 42,
      });
    });
    expect(container.querySelector('[role="status"]')?.textContent).toBe(
      'Answer finished.',
    );
  });

  it('offers no retry for a turn the session cannot resend', () => {
    const session = new FakeSession();
    session.canRetry = (): boolean => false;
    session.current = timeline(
      [
        {
          kind: 'error',
          turnId: 't1',
          code: 'model_unavailable',
          message: 'The model server is unavailable. Try again.',
          retryable: true,
        },
      ],
      { t1: 'failed' },
    );
    render(session);

    expect(button('Try again')).toBeUndefined();
  });

  it('offers to retry a failed turn the session can resend', () => {
    const session = new FakeSession();
    session.current = timeline(
      [
        {
          kind: 'error',
          turnId: 't1',
          code: 'model_unavailable',
          message: 'The model server is unavailable. Try again.',
          retryable: true,
        },
      ],
      { t1: 'failed' },
    );
    render(session);

    act(() => {
      button('Try again')?.click();
    });
    expect(session.retryTurn).toHaveBeenCalledWith('t1');

    act(() => {
      session.show(
        timeline(
          [
            ...session.current.items,
            {
              kind: 'message',
              id: 'm9',
              role: 'user',
              text: 'Again',
              state: 'done',
              turnId: 't2',
            },
          ],
          { t1: 'failed', t2: 'running' },
          't2',
        ),
      );
    });
    expect(button('Try again')).toBeUndefined();
  });

  it('shows the text of a turn the log does not show yet', () => {
    const session = new FakeSession();
    session.state = {
      ...IDLE,
      sentTurns: [
        {
          clientTurnId: 'k1',
          source: 'text',
          text: 'Queued hi',
          status: 'sending',
        },
      ],
    };
    render(session);

    expect(container.querySelector('[role="log"]')?.textContent).toContain(
      'Queued hi',
    );
  });
});

describe('Chat connection line', () => {
  it('says reconnecting only after the session was open', () => {
    const session = new FakeSession();
    session.state = { ...IDLE, connection: 'connecting' };
    render(session);
    const line = (): string | null | undefined =>
      container.querySelector('.tk-connection')?.textContent;
    expect(line()).toBe('');

    act(() => {
      session.state = IDLE;
      session.show(session.current);
    });
    act(() => {
      session.state = { ...IDLE, connection: 'connecting' };
      session.show(session.current);
    });

    expect(line()).toBe('Reconnecting…');

    const next = new FakeSession();
    next.state = { ...IDLE, connection: 'connecting' };
    render(next);
    expect(line()).toBe('');
  });
});

describe('Chat failure', () => {
  it('says why the session stopped and restarts it on request', () => {
    const session = new FakeSession();
    session.state = {
      ...IDLE,
      connection: 'failed',
      error: new TackKitError({
        code: 'conversation_not_found',
        message: 'This conversation was not found.',
        status: 404,
        retryable: false,
      }),
    };
    render(session);

    expect(container.querySelector('[role="alert"]')?.textContent).toContain(
      'This conversation was not found.',
    );
    act(() => {
      button('Reconnect')?.click();
    });
    expect(session.start).toHaveBeenCalledOnce();
  });
});

describe('useConversationSession', () => {
  it('leaves exactly one started session open under StrictMode', () => {
    const sessions: FakeSession[] = [];
    const client = {
      createSession: () => {
        const session = new FakeSession();
        sessions.push(session);
        return session;
      },
    } as unknown as ChatClient;
    let seen: ConversationSession | undefined;
    function Probe(): null {
      seen = useConversationSession(client, 'c1');
      return null;
    }

    act(() => {
      root.render(
        <StrictMode>
          <Probe />
        </StrictMode>,
      );
    });

    const open = sessions.filter((session) => !session.closed);
    expect(open).toHaveLength(1);
    expect(open[0]?.start).toHaveBeenCalledOnce();
    expect(seen).toBe(open[0]);

    act(() => {
      root.unmount();
    });
    root = createRoot(container);
    expect(sessions.every((session) => session.closed)).toBe(true);
  });
});

describe('Chat earlier turns', () => {
  const later = (after: number): Timeline => ({
    ...timeline([
      {
        kind: 'message',
        id: 'u9',
        role: 'user',
        text: 'Latest',
        state: 'done',
      },
    ]),
    after,
  });

  it('offers the turns before the first one shown and loads them', async () => {
    const session = new FakeSession();
    session.current = later(18);
    let finish!: () => void;
    session.loadEarlier.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
    );
    render(session);

    act(() => button('Show earlier messages')?.click());
    expect(session.loadEarlier).toHaveBeenCalledOnce();
    expect(button('Loading earlier messages…')?.disabled).toBe(true);
    await act(async () => {
      session.show(later(0));
      finish();
      await Promise.resolve();
    });

    expect(button('Show earlier messages')).toBeUndefined();
    expect(document.activeElement?.getAttribute('role')).toBe('log');
  });

  it('keeps the row the reader saw in place when earlier rows go in on top', async () => {
    const session = new FakeSession();
    session.current = later(18);
    render(session);
    const log = container.querySelector<HTMLElement>('[role="log"]');
    const row = button('Show earlier messages')?.nextElementSibling;
    if (!log || !row) throw new Error('No transcript.');
    let top = 100;
    vi.spyOn(row, 'getBoundingClientRect').mockImplementation(
      () => ({ top }) as DOMRect,
    );
    log.scrollTop = 40;

    act(() => button('Show earlier messages')?.click());
    top = 420;
    await act(async () => {
      session.show({
        ...later(0),
        items: [
          {
            kind: 'message',
            id: 'u1',
            role: 'user',
            text: 'Earlier',
            state: 'done',
          },
          ...later(0).items,
        ],
      });
      await Promise.resolve();
    });

    expect(log.scrollTop).toBe(360);
    expect(row.isConnected).toBe(true);
  });

  it("starts another conversation without the last one's refusal or load", async () => {
    const first = new FakeSession();
    first.current = later(18);
    let fail!: (error: Error) => void;
    first.loadEarlier.mockReturnValueOnce(
      new Promise<void>((_, reject) => {
        fail = reject;
      }),
    );
    render(first);
    act(() => button('Show earlier messages')?.click());
    const second = new FakeSession();
    second.current = later(18);

    render(second);
    await act(async () => {
      fail(new Error('The network failed.'));
      await Promise.resolve();
    });

    expect(container.querySelector('[role="alert"]')).toBeNull();
    expect(button('Show earlier messages')?.disabled).toBe(false);
  });

  it('offers nothing when the whole log is shown', () => {
    const session = new FakeSession();
    session.current = later(0);
    render(session);

    expect(button('Show earlier messages')).toBeUndefined();
  });

  it('says why earlier turns did not load', async () => {
    const session = new FakeSession();
    session.current = later(18);
    session.loadEarlier.mockRejectedValueOnce(new Error('The network failed.'));
    render(session);

    await act(async () => {
      button('Show earlier messages')?.click();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(container.querySelector('[role="alert"]')?.textContent).toBe(
      'The network failed.',
    );
    expect(button('Show earlier messages')?.disabled).toBe(false);
  });
});

describe('useChat', () => {
  function fakeClient(): {
    client: ChatClient;
    sessions: FakeSession[];
    options: SessionOptions[];
    opens: ReturnType<typeof vi.fn>;
  } {
    const sessions: FakeSession[] = [];
    const options: SessionOptions[] = [];
    let conversations = 0;
    const opens = vi.fn((body: { scope: string }) => {
      conversations += 1;
      return Promise.resolve({ id: `c${String(conversations)}`, ...body });
    });
    const client = {
      openCurrentConversation: opens,
      createSession: (id: string, given: SessionOptions = {}) => {
        const session = new FakeSession(id);
        sessions.push(session);
        options.push(given);
        return session;
      },
    } as unknown as ChatClient;
    return { client, sessions, options, opens };
  }

  let handle: ChatHandle | undefined;
  function Probe({
    client,
    scope = 'help',
    onError,
  }: {
    readonly client: ChatClient;
    readonly scope?: string;
    readonly onError?: (error: TackKitError) => void;
  }): null {
    handle = useChat(client, scope, onError === undefined ? {} : { onError });
    return null;
  }

  async function mount(element: React.ReactElement): Promise<void> {
    await act(async () => {
      root.render(element);
      await Promise.resolve();
    });
  }

  it('opens the current conversation of the scope and one started session for it', async () => {
    const { client, sessions, opens } = fakeClient();

    await mount(
      <StrictMode>
        <Probe client={client} />
      </StrictMode>,
    );

    expect(opens).toHaveBeenCalledWith({ scope: 'help' });
    const open = sessions.filter((session) => !session.closed);
    expect(open).toHaveLength(1);
    expect(open[0]?.start).toHaveBeenCalledOnce();
    expect(handle?.session).toBe(open[0]);
    expect(handle?.error).toBeUndefined();
  });

  it('gives the reason the conversation did not open, and opens it on retry', async () => {
    const { client, sessions, opens } = fakeClient();
    const refused = new TackKitError({
      code: 'network',
      message: 'Offline.',
      status: 0,
      retryable: true,
    });
    opens.mockRejectedValueOnce(refused);

    await mount(<Probe client={client} />);
    expect(handle?.error).toBe(refused);
    expect(handle?.session).toBeUndefined();
    await act(async () => {
      handle?.retry();
      await Promise.resolve();
    });

    expect(handle?.error).toBeUndefined();
    expect(sessions).toHaveLength(1);
    expect(handle?.session).toBe(sessions[0]);
  });

  it('opens the current conversation again when the server no longer knows it', async () => {
    const { client, sessions, options } = fakeClient();
    const seen: string[] = [];
    await mount(
      <Probe client={client} onError={(error) => seen.push(error.code)} />,
    );
    const gone = new TackKitError({
      code: 'conversation_not_found',
      message: 'Gone.',
      status: 404,
      retryable: false,
    });

    await act(async () => {
      options[0]?.onError?.(gone);
      await Promise.resolve();
    });

    expect(seen).toStrictEqual(['conversation_not_found']);
    expect(sessions[0]?.closed).toBe(true);
    expect(handle?.session).toBe(sessions[1]);
    expect(handle?.session?.conversationId).toBe('c2');
  });

  it('returns no session of another scope while the new one opens', async () => {
    const { client, sessions, opens } = fakeClient();
    await mount(<Probe client={client} />);
    let finish!: (value: unknown) => void;
    opens.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );

    await mount(<Probe client={client} scope="billing" />);
    expect(handle?.session).toBeUndefined();
    await act(async () => {
      finish({ id: 'c9', scope: 'billing' });
      await Promise.resolve();
    });

    expect(sessions[0]?.closed).toBe(true);
    expect(handle?.session?.conversationId).toBe('c9');
  });

  it('keeps the newer scope when the older answer comes last', async () => {
    const { client, opens } = fakeClient();
    const answers: ((value: unknown) => void)[] = [];
    const pending = (): Promise<never> =>
      new Promise((resolve) => {
        answers.push(resolve as (value: unknown) => void);
      });
    opens.mockReturnValueOnce(pending()).mockReturnValueOnce(pending());
    await mount(<Probe client={client} />);
    await mount(<Probe client={client} scope="billing" />);

    await act(async () => {
      answers[1]?.({ id: 'c9', scope: 'billing' });
      await Promise.resolve();
      answers[0]?.({ id: 'c1', scope: 'help' });
      await Promise.resolve();
    });

    expect(handle?.session?.conversationId).toBe('c9');
  });
});
