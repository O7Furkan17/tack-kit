import { describe, expect, it } from 'vitest';

import {
  type OptimisticTurn,
  TimelineBuilder,
  createTimelineStore,
  withOptimisticTurns,
} from '../../src/index.js';

const TIME = 1_764_000_000_000;

function textTurnRecords(): unknown[] {
  const events = [
    {
      type: 'RUN_STARTED',
      threadId: 'c1',
      runId: 't1',
      metadata: { 'tack-kit': { source: 'text', clientTurnId: 'k1' } },
    },
    { type: 'TEXT_MESSAGE_START', messageId: 'u1', role: 'user' },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: 'u1', delta: 'Hi' },
    { type: 'TEXT_MESSAGE_END', messageId: 'u1' },
    { type: 'TEXT_MESSAGE_START', messageId: 'a1', role: 'assistant' },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: 'a1', delta: 'Hel' },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: 'a1', delta: 'lo' },
  ];
  return events.map((event, index) => ({
    seq: index + 1,
    event: { ...event, timestamp: TIME },
  }));
}

describe('snapshots', () => {
  it('give a new object only to the item that changed', () => {
    const records = textTurnRecords();
    const builder = new TimelineBuilder();
    records.slice(0, 6).forEach((record) => builder.apply(record));
    const before = builder.snapshot();

    builder.apply(records[6]);
    const after = builder.snapshot();

    expect(after.items[0]).toBe(before.items[0]);
    expect(after.items[1]).not.toBe(before.items[1]);
    expect(after.items[1]).toMatchObject({ text: 'Hello' });
    expect(after.keys).toBe(before.keys);
    expect(after.turns).toBe(before.turns);
  });

  it('stay the same object until a record changes them', () => {
    const records = textTurnRecords();
    const builder = new TimelineBuilder();
    records.forEach((record) => builder.apply(record));
    const before = builder.snapshot();

    expect(builder.apply(records[2]).result).toBe('duplicate');
    expect(builder.snapshot()).toBe(before);
  });
});

describe('createTimelineStore', () => {
  it('publishes a burst of records once', () => {
    const flushes: (() => void)[] = [];
    const store = createTimelineStore({
      schedule: (flush) => flushes.push(flush),
    });
    let notified = 0;
    store.subscribe(() => {
      notified += 1;
    });

    textTurnRecords().forEach((record) => store.apply(record));

    expect(store.getSnapshot().cursor).toBe(0);
    expect(flushes).toHaveLength(1);
    flushes[0]?.();
    expect(notified).toBe(1);
    expect(store.getSnapshot().cursor).toBe(7);
  });

  it('reset publishes an empty timeline at once and reads the log anew', () => {
    const flushes: (() => void)[] = [];
    const store = createTimelineStore({
      schedule: (flush) => flushes.push(flush),
    });
    const records = textTurnRecords();
    records.forEach((record) => store.apply(record));
    flushes[0]?.();
    let notified = 0;
    store.subscribe(() => {
      notified += 1;
    });

    store.reset();

    expect(notified).toBe(1);
    expect(store.getSnapshot()).toMatchObject({
      items: [],
      turns: {},
      archived: false,
      cursor: 0,
    });
    expect(store.apply(records[0]).result).toBe('applied');
  });

  it('puts an earlier piece in front until the next reset', () => {
    const store = createTimelineStore({ schedule: () => undefined });
    const records = textTurnRecords();
    const earlier = new TimelineBuilder();
    records.slice(0, 4).forEach((record) => earlier.apply(record));
    store.reset({ after: 4 });
    records.slice(4).forEach((record) => store.apply(record));
    let notified = 0;
    store.subscribe(() => {
      notified += 1;
    });

    store.prepend(earlier.snapshot());
    expect(notified).toBe(1);
    expect(store.getSnapshot()).toMatchObject({ after: 0, cursor: 7 });
    expect(store.getSnapshot().items[0]).toMatchObject({ id: 'u1' });
    store.reset();

    expect(store.getSnapshot()).toMatchObject({
      items: [],
      after: 0,
      cursor: 0,
    });
  });

  it('publishes on the next microtask by default', async () => {
    const store = createTimelineStore();
    textTurnRecords().forEach((record) => store.apply(record));

    await Promise.resolve();

    expect(store.getSnapshot().cursor).toBe(7);
  });
});

describe('withOptimisticTurns', () => {
  const sent: OptimisticTurn = {
    clientTurnId: 'k1',
    source: 'text',
    text: 'Hi',
  };

  it('draws a sent turn until the log names its clientTurnId', () => {
    const builder = new TimelineBuilder();
    const empty = builder.snapshot();

    expect(withOptimisticTurns(empty, [sent])).toStrictEqual([
      { kind: 'optimistic', clientTurnId: 'k1', source: 'text', text: 'Hi' },
    ]);

    builder.apply(textTurnRecords()[0]);
    const started = builder.snapshot();
    expect(withOptimisticTurns(started, [sent])).toBe(started.items);
  });

  it('hands over to the pending item when the turn is queued', () => {
    const builder = new TimelineBuilder();
    builder.apply(textTurnRecords()[0]);
    builder.apply({
      seq: 2,
      event: {
        type: 'CUSTOM',
        timestamp: TIME,
        name: 'tack-kit.turn_queued',
        value: {
          turnId: 't2',
          info: { source: 'text', clientTurnId: 'k2' },
          text: 'Next',
        },
      },
    });
    const queued = builder.snapshot();

    const rows = withOptimisticTurns(queued, [
      { clientTurnId: 'k2', source: 'text', text: 'Next' },
    ]);

    expect(rows).toBe(queued.items);
    expect(rows).toStrictEqual([
      { kind: 'pending', turnId: 't2', source: 'text', text: 'Next' },
    ]);
  });
});

describe('turn lookups', () => {
  function run(events: Record<string, unknown>[]): TimelineBuilder {
    const builder = new TimelineBuilder();
    events.forEach((event, index) =>
      builder.apply({ seq: index + 1, event: { ...event, timestamp: TIME } }),
    );
    return builder;
  }

  it('map each clientTurnId the log names to its turn', () => {
    const builder = run([
      {
        type: 'RUN_STARTED',
        threadId: 'c1',
        runId: 't1',
        metadata: {
          'tack-kit': { source: 'intent', clientTurnId: 'k1', intent: 'go' },
        },
      },
      {
        type: 'RUN_FINISHED',
        threadId: 'c1',
        runId: 't1',
        outcome: { type: 'success' },
      },
      {
        type: 'RUN_STARTED',
        threadId: 'c1',
        runId: 't2',
        metadata: {
          'tack-kit': {
            source: 'card',
            clientTurnId: 'k2',
            cardId: 'card1',
            action: 'yes',
          },
        },
      },
      {
        type: 'CUSTOM',
        name: 'tack-kit.turn_queued',
        value: {
          turnId: 't3',
          info: { source: 'voice', clientTurnId: 'k3' },
        },
      },
    ]);

    expect({ ...builder.snapshot().clientTurns }).toStrictEqual({
      k1: 't1',
      k2: 't2',
      k3: 't3',
    });
  });

  it('find nothing for an id the log never named', () => {
    const builder = new TimelineBuilder();
    builder.apply(textTurnRecords()[0]);
    const { turns, clientTurns } = builder.snapshot();

    // These exist on Object.prototype.
    const ids = ['constructor', 'toString'];
    expect(turns.t1).toBe('running');
    expect(ids.map((id) => turns[id])).toStrictEqual([undefined, undefined]);
    expect(ids.map((id) => clientTurns[id])).toStrictEqual([
      undefined,
      undefined,
    ]);
  });
});

describe('steered turns', () => {
  it('end with the run they joined, and later runs leave them alone', () => {
    const text = (clientTurnId: string): unknown => ({
      source: 'text',
      clientTurnId,
      maxSeconds: 600,
    });
    const events = [
      {
        type: 'RUN_STARTED',
        threadId: 'c1',
        runId: 't1',
        metadata: { 'tack-kit': text('k1') },
      },
      {
        type: 'CUSTOM',
        name: 'tack-kit.turn_queued',
        value: { turnId: 't2', info: text('k2'), text: 'Shorter.' },
      },
      {
        type: 'CUSTOM',
        name: 'tack-kit.turn_queued',
        value: { turnId: 't3', info: text('k3'), text: 'Next.' },
      },
      {
        type: 'CUSTOM',
        name: 'tack-kit.turn_dequeued',
        value: { turnId: 't2', reason: 'steered', messageId: 'u2' },
      },
      { type: 'TEXT_MESSAGE_START', messageId: 'u2', role: 'user' },
      {
        type: 'RUN_ERROR',
        code: 'turn_lost',
        message: 'Lost.',
        metadata: { 'tack-kit': { retryable: true } },
      },
      {
        type: 'RUN_STARTED',
        threadId: 'c1',
        runId: 't3',
        metadata: { 'tack-kit': text('k3') },
      },
      {
        type: 'RUN_FINISHED',
        threadId: 'c1',
        runId: 't3',
        outcome: { type: 'success' },
      },
    ];
    const builder = new TimelineBuilder();
    const apply = (event: object, index: number): string =>
      builder.apply({ seq: index + 1, event: { ...event, timestamp: TIME } })
        .result;
    const results = events.slice(0, 6).map(apply);
    expect(builder.snapshot().items[0]).toMatchObject({
      kind: 'message',
      id: 'u2',
      turnId: 't2',
      state: 'done',
    });
    results.push(...events.slice(6).map((event, n) => apply(event, n + 6)));

    expect(results.every((result) => result === 'applied')).toBe(true);
    expect(builder.snapshot().turns).toMatchObject({
      t1: 'failed',
      t2: 'failed',
      t3: 'succeeded',
    });
  });
});
