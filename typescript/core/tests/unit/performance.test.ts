import { describe, expect, it } from 'vitest';

import { TimelineBuilder } from '../../src/index.js';

const TIME = 1_764_000_000_000;

function record(seq: number, event: Record<string, unknown>): unknown {
  return { seq, event: { ...event, timestamp: TIME } };
}

function log(messages: number, deltas: number): unknown[] {
  const records: unknown[] = [];
  const push = (event: Record<string, unknown>): void => {
    records.push(record(records.length + 1, event));
  };
  push({
    type: 'RUN_STARTED',
    threadId: 'c1',
    runId: 't1',
    metadata: { 'tack-kit': { source: 'server' } },
  });
  for (let i = 0; i < messages; i += 1) {
    push({
      type: 'TEXT_MESSAGE_START',
      messageId: `m${String(i)}`,
      role: 'assistant',
    });
    push({
      type: 'TEXT_MESSAGE_CONTENT',
      messageId: `m${String(i)}`,
      delta: 'Earlier text.',
    });
    push({ type: 'TEXT_MESSAGE_END', messageId: `m${String(i)}` });
  }
  push({ type: 'TEXT_MESSAGE_START', messageId: 'live', role: 'assistant' });
  for (let i = 0; i < deltas; i += 1) {
    push({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'live', delta: 'token ' });
  }
  return records;
}

function streamingRound(records: unknown[], deltas: number): number {
  const streamed = records.length - deltas;
  const builder = new TimelineBuilder();
  for (let i = 0; i < streamed; i += 1) builder.apply(records[i]);
  const start = performance.now();
  for (let i = streamed; i < records.length; i += 1) {
    builder.apply(records[i]);
    // Stands in for a UI frame.
    if (i % 50 === 0) builder.snapshot();
  }
  return performance.now() - start;
}

/** The best time of each case, with rounds interleaved so load hits both. */
function streamingCosts(
  cases: readonly (readonly [number, number])[],
): number[] {
  const logs = cases.map(([messages, deltas]) => log(messages, deltas));
  const best = cases.map(() => Infinity);
  for (let round = 0; round < 9; round += 1) {
    cases.forEach(([, deltas], index) => {
      best[index] = Math.min(
        best[index] ?? Infinity,
        streamingRound(logs[index] ?? [], deltas),
      );
    });
  }
  return best;
}

describe('streaming cost', () => {
  // Ratios keep the test stable on slow machines.
  it('does not grow with the length of the conversation', () => {
    const [short = 0, long = 0] = streamingCosts([
      [100, 5_000],
      [10_000, 5_000],
    ]);

    expect(long / short).toBeLessThan(4);
  });

  it('grows linearly with the number of deltas', () => {
    const [single = 0, double = 0] = streamingCosts([
      [10, 10_000],
      [10, 20_000],
    ]);

    expect(double / single).toBeLessThan(3);
  });
});
