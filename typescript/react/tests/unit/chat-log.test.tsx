import type {
  ChatClient,
  ConversationSession,
  SessionState,
} from '@tack-kit/client';
import { TimelineBuilder, type Timeline } from '@tack-kit/core';
import { act } from 'react';
import { type Root, createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Chat, useConversationSession } from '../../src/index.js';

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

class FakeSession {
  readonly conversationId: string;
  constructor(id = 'c1') {
    this.conversationId = id;
  }
  current!: Timeline;
  state = IDLE;
  closed = false;
  private readonly listeners = new Set<() => void>();
  readonly sendText = vi.fn(() => Promise.resolve({}));
  readonly cancelTurn = vi.fn(() => Promise.resolve({}));
  readonly sendNow = vi.fn(() => Promise.resolve({}));
  readonly retryTurn = vi.fn(() => Promise.resolve({}));
  readonly start = vi.fn();
  readonly timeline = {
    getSnapshot: (): Timeline => this.current,
    subscribe: (l: () => void) => {
      this.listeners.add(l);
      return () => this.listeners.delete(l);
    },
  };
  getState() {
    return this.state;
  }
  subscribe(l: () => void) {
    return this.timeline.subscribe(l);
  }
  canRetry() {
    return true;
  }
  close() {
    this.closed = true;
  }
  show(next: Timeline) {
    this.current = next;
    for (const l of this.listeners) l();
  }
}

let seq = 0;
const T = 1764000000000;
const rec = (event: object) => ({
  seq: ++seq,
  event: { timestamp: T + seq, ...event },
});
const started = (runId: string) =>
  rec({
    type: 'RUN_STARTED',
    threadId: 'c1',
    runId,
    metadata: {
      'tack-kit': {
        source: 'text',
        clientTurnId: 'k' + runId,
        maxSeconds: 600,
      },
    },
  });
const user = (id: string, text: string) => [
  rec({ type: 'TEXT_MESSAGE_START', messageId: id, role: 'user' }),
  rec({ type: 'TEXT_MESSAGE_CONTENT', messageId: id, delta: text }),
  rec({ type: 'TEXT_MESSAGE_END', messageId: id }),
];
const answer = (id: string, text: string) => [
  rec({ type: 'TEXT_MESSAGE_START', messageId: id, role: 'assistant' }),
  rec({ type: 'TEXT_MESSAGE_CONTENT', messageId: id, delta: text }),
  rec({ type: 'TEXT_MESSAGE_END', messageId: id }),
];
const finished = (runId: string) =>
  rec({
    type: 'RUN_FINISHED',
    threadId: 'c1',
    runId,
    outcome: { type: 'success' },
  });
const queuedText = (turnId: string, text: string) =>
  rec({
    type: 'CUSTOM',
    name: 'tack-kit.turn_queued',
    value: {
      turnId,
      info: { source: 'text', clientTurnId: 'k' + turnId, maxSeconds: 600 },
      text,
    },
  });
const queuedCard = (turnId: string) =>
  rec({
    type: 'CUSTOM',
    name: 'tack-kit.turn_queued',
    value: {
      turnId,
      info: {
        source: 'card',
        clientTurnId: 'k' + turnId,
        cardId: 'card1',
        action: 'yes',
        maxSeconds: 600,
      },
    },
  });

function must<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error('missing');
  return value;
}

let container: HTMLDivElement;
let root: Root;
beforeEach(() => {
  seq = 0;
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

const render = (s: FakeSession) => {
  act(() => {
    root.render(<Chat session={s as unknown as ConversationSession} />);
  });
};
const button = (name: string) =>
  [...container.querySelectorAll('button')].filter(
    (b) => b.textContent === name,
  );

function typeText(text: string) {
  const box = must(container.querySelector('textarea'));
  const d = Object.getOwnPropertyDescriptor(
    HTMLTextAreaElement.prototype,
    'value',
  );
  act(() => {
    d?.set?.call(box, text);
    box.dispatchEvent(new Event('input', { bubbles: true }));
  });
}
function enter() {
  act(() => {
    must(container.querySelector('textarea')).dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }),
    );
  });
}

describe('Chat on real logs', () => {
  it('offers no send now behind a queued card answer', () => {
    const b = new TimelineBuilder();
    for (const r of [
      started('t1'),
      ...user('u1', 'Hi'),
      rec({ type: 'TEXT_MESSAGE_START', messageId: 'a1', role: 'assistant' }),
      queuedText('t2', 'First'),
      queuedCard('t3'),
      queuedText('t4', 'Next'),
    ])
      b.apply(r);
    const s = new FakeSession();
    s.current = b.snapshot();
    render(s);

    expect(button('Send now')).toHaveLength(1);
    act(() => {
      must(button('Send now')[0]).click();
    });
    expect(s.sendNow).toHaveBeenCalledWith('t2');
  });

  it('announces each answer, also one that ends like the one before', () => {
    const b = new TimelineBuilder();
    const s = new FakeSession();
    const step = (records: object[]) => {
      for (const r of records) b.apply(r);
      act(() => {
        s.show(b.snapshot());
      });
    };
    b.apply(started('t1'));
    s.current = b.snapshot();
    render(s);
    const status = must(container.querySelector('[role="status"]'));
    step([...user('u1', 'a'), ...answer('a1', 'x'), finished('t1')]);
    const first = status.firstElementChild;
    expect(status.textContent).toBe('Answer finished.');

    step([started('t2')]);
    step([...user('u2', 'b'), ...answer('a2', 'y'), finished('t2')]);

    expect(status.textContent).toBe('Answer finished.');
    expect(status.firstElementChild).not.toBe(first);
  });

  it('stays silent for an answer that ended in the replay, even with a live record in the same update', () => {
    const b = new TimelineBuilder();
    const s = new FakeSession();
    for (const r of [started('t1'), ...user('u1', 'a')]) b.apply(r);
    s.state = { ...IDLE, replayedTo: 8 };
    s.current = b.snapshot();
    render(s);
    for (const r of [
      ...answer('a1', 'x'),
      finished('t1'),
      started('t2'),
      rec({ type: 'TEXT_MESSAGE_START', messageId: 'a2', role: 'assistant' }),
    ])
      b.apply(r);
    act(() => {
      s.show(b.snapshot());
    });

    expect(b.snapshot().cursor).toBeGreaterThan(8);
    expect(must(container.querySelector('[role="status"]')).textContent).toBe(
      '',
    );
  });

  it('keeps the retry of a failed turn when the next queued turn starts', () => {
    const b = new TimelineBuilder();
    for (const r of [
      started('t1'),
      ...user('u1', 'a'),
      queuedText('t2', 'b'),
      rec({
        type: 'RUN_ERROR',
        message: 'The model server is unavailable.',
        code: 'model_unavailable',
        metadata: { 'tack-kit': { retryable: true } },
      }),
    ])
      b.apply(r);
    const s = new FakeSession();
    s.current = b.snapshot();
    render(s);
    for (const r of [started('t2'), ...user('u2', 'b')]) b.apply(r);
    act(() => {
      s.show(b.snapshot());
    });

    expect(button('Try again')).toHaveLength(1);
    act(() => {
      must(button('Try again')[0]).click();
    });
    expect(s.retryTurn).toHaveBeenCalledWith('t1');
    expect(button('Try again')).toHaveLength(0);
  });

  it('keeps both of two refused messages', async () => {
    const s = new FakeSession();
    s.current = new TimelineBuilder().snapshot();
    let rejectA!: (e: Error) => void, rejectB!: (e: Error) => void;
    s.sendText.mockReturnValueOnce(
      new Promise((_, r) => {
        rejectA = r;
      }) as never,
    );
    s.sendText.mockReturnValueOnce(
      new Promise((_, r) => {
        rejectB = r;
      }) as never,
    );
    render(s);
    typeText('First');
    enter();
    typeText('Second');
    enter();
    await act(async () => {
      rejectA(new Error('Too many messages are waiting.'));
      rejectB(new Error('Too many messages are waiting.'));
      await Promise.resolve();
      await Promise.resolve();
    });

    const value = must(container.querySelector('textarea')).value;
    expect(value).toContain('First');
    expect(value).toContain('Second');
  });

  it('says why the server refused a stop', async () => {
    const b = new TimelineBuilder();
    b.apply(
      rec({
        type: 'RUN_STARTED',
        threadId: 'c1',
        runId: 's1',
        metadata: { 'tack-kit': { source: 'server', maxSeconds: 600 } },
      }),
    );
    const s = new FakeSession();
    s.current = b.snapshot();
    s.cancelTurn.mockImplementation(() =>
      Promise.reject(new Error('This turn cannot be stopped.')),
    );
    render(s);
    await act(async () => {
      must(button('Stop')[0]).click();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(container.querySelector('[role="alert"]')?.textContent).toBe(
      'This turn cannot be stopped.',
    );
  });
});

describe('useConversationSession on a conversation object', () => {
  it('opens the session by id, so the boundary comes from the server', () => {
    const ids: unknown[] = [];
    const client = {
      createSession: (c: unknown) => {
        ids.push(c);
        const x = new FakeSession('c1');
        x.current = new TimelineBuilder().snapshot();
        return x;
      },
    } as unknown as ChatClient;
    function Probe() {
      useConversationSession(client, { id: 'c1', lastSeq: 3 } as never);
      return null;
    }
    act(() => {
      root.render(<Probe />);
    });

    expect(ids.every((c) => c === 'c1')).toBe(true);
  });
});
