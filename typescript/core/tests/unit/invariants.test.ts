import { describe, expect, it } from 'vitest';

import { TimelineBuilder, itemKey } from '../../src/index.js';

const TIME = 1_764_000_000_000;

// Seeded, so failures reproduce.
function generator(seed: number): () => number {
  let state = seed;
  return () => {
    state = (Math.imul(state, 1_664_525) + 1_013_904_223) >>> 0;
    return state / 2 ** 32;
  };
}

function pick<T>(random: () => number, values: readonly T[]): T {
  return values[Math.floor(random() * values.length)] as T;
}

const TURNS = ['t1', 't2', 't3'];
const MESSAGES = ['m1', 'm2', 'card1', 'r1'];
const TOOLS = ['x1', 'x2'];

function randomEvent(random: () => number): Record<string, unknown> {
  const turn = pick(random, TURNS);
  const message = pick(random, MESSAGES);
  const tool = pick(random, TOOLS);
  const card = {
    state: pick(random, ['open', 'answered', 'expired', 'later']),
    actions: [{ id: 'ok', label: 'OK', role: 'primary' }],
    data: {},
    action: 'ok',
    summary: 'Done.',
  };
  const info = pick(random, [
    { source: 'text', clientTurnId: `k-${turn}` },
    { source: 'intent', clientTurnId: `k-${turn}`, intent: 'summarize' },
    { source: 'server' },
  ]);
  return pick<Record<string, unknown>>(random, [
    {
      type: 'RUN_STARTED',
      threadId: 'c1',
      runId: turn,
      metadata: { 'tack-kit': info },
    },
    {
      type: 'RUN_FINISHED',
      threadId: 'c1',
      runId: turn,
      outcome: { type: 'success' },
    },
    { type: 'RUN_ERROR', code: 'turn_failed', message: 'Failed.' },
    { type: 'TEXT_MESSAGE_START', messageId: message, role: 'assistant' },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: message, delta: 'x' },
    { type: 'TEXT_MESSAGE_END', messageId: message },
    { type: 'TOOL_CALL_START', toolCallId: tool, toolCallName: 'Working' },
    { type: 'TOOL_CALL_END', toolCallId: tool },
    {
      type: 'TOOL_CALL_RESULT',
      messageId: message,
      toolCallId: tool,
      content: '',
    },
    {
      type: 'ACTIVITY_SNAPSHOT',
      messageId: message,
      activityType: 'confirm',
      content: card,
    },
    {
      type: 'CUSTOM',
      name: 'tack-kit.turn_queued',
      value: {
        turnId: turn,
        info: { source: 'text', clientTurnId: `k-${turn}` },
        text: 'Hi',
      },
    },
    {
      type: 'CUSTOM',
      name: 'tack-kit.turn_dequeued',
      value: { turnId: turn, reason: 'cancelled' },
    },
    { type: 'CUSTOM', name: 'tack-kit.conversation_archived', value: {} },
    { type: 'CUSTOM', name: 'acme.tick', value: null },
  ]);
}

describe('any sequence of events', () => {
  it('leaves a consistent timeline', () => {
    for (let seed = 1; seed <= 400; seed += 1) {
      const random = generator(seed);
      const builder = new TimelineBuilder();
      for (let seq = 1; seq <= 60; seq += 1) {
        builder.apply({
          seq,
          event: { ...randomEvent(random), timestamp: TIME },
        });
        const { items, keys, turns, openRunId, cursor } = builder.snapshot();
        const context = `seed ${String(seed)}, seq ${String(seq)}`;

        expect(cursor, context).toBe(seq);
        expect(keys, context).toStrictEqual(items.map(itemKey));
        expect(new Set(keys).size, context).toBe(keys.length);
        const running = Object.entries(turns).filter(
          ([, status]) => status === 'running',
        );
        expect(
          running.map(([id]) => id),
          context,
        ).toStrictEqual(openRunId === undefined ? [] : [openRunId]);
        for (const item of items) {
          if (item.kind === 'pending') {
            expect(turns[item.turnId], context).toBe('queued');
          }
        }
      }
    }
  });

  it('closes every item of a run when the run ends', () => {
    for (let seed = 1; seed <= 400; seed += 1) {
      const random = generator(seed);
      const builder = new TimelineBuilder();
      for (let seq = 1; seq <= 60; seq += 1) {
        builder.apply({
          seq,
          event: { ...randomEvent(random), timestamp: TIME },
        });
        const { items, turns } = builder.snapshot();
        for (const item of items) {
          if (item.kind !== 'message' && item.kind !== 'tool') continue;
          if (item.turnId === undefined || turns[item.turnId] === 'running')
            continue;
          expect(item.state, `seed ${String(seed)}, seq ${String(seq)}`).toBe(
            'done',
          );
        }
      }
    }
  });
});
