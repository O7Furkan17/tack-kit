// Measures @tack-kit/core against its budgets; run it with `pnpm bench`.

import { performance } from 'node:perf_hooks';
import process from 'node:process';

import { TimelineBuilder } from '../typescript/core/dist/index.js';

const TIME = 1_764_000_000_000;

function conversation(prefix, turns, deltas, firstSeq = 1) {
  const records = [];
  const push = (event) => {
    records.push({
      seq: firstSeq + records.length,
      event: { ...event, timestamp: TIME },
    });
  };
  for (let t = 0; t < turns; t += 1) {
    const turn = `${prefix}t${t}`;
    push({
      type: 'RUN_STARTED',
      threadId: 'c1',
      runId: turn,
      metadata: {
        'tack-kit': { source: 'text', clientTurnId: `${prefix}k${t}` },
      },
    });
    push({
      type: 'TEXT_MESSAGE_START',
      messageId: `${prefix}u${t}`,
      role: 'user',
    });
    push({
      type: 'TEXT_MESSAGE_CONTENT',
      messageId: `${prefix}u${t}`,
      delta: 'A question?',
    });
    push({ type: 'TEXT_MESSAGE_END', messageId: `${prefix}u${t}` });
    push({
      type: 'TEXT_MESSAGE_START',
      messageId: `${prefix}a${t}`,
      role: 'assistant',
    });
    for (let d = 0; d < deltas; d += 1) {
      push({
        type: 'TEXT_MESSAGE_CONTENT',
        messageId: `${prefix}a${t}`,
        delta: 'a token ',
      });
    }
    push({ type: 'TEXT_MESSAGE_END', messageId: `${prefix}a${t}` });
    push({
      type: 'RUN_FINISHED',
      threadId: 'c1',
      runId: turn,
      outcome: { type: 'success' },
    });
  }
  return records;
}

function best(rounds, run) {
  let fastest = Infinity;
  for (let i = 0; i < rounds; i += 1) fastest = Math.min(fastest, run());
  return fastest;
}

const replay = conversation('r', 1_000, 93);
const replayMs = best(10, () => {
  const start = performance.now();
  const builder = new TimelineBuilder();
  for (const record of replay) builder.apply(record);
  builder.snapshot();
  return performance.now() - start;
});

const history = conversation('h', 5_000, 3);
const live = conversation('l', 1, 10_000, history.length + 1);
// The records that open the live run and its reply.
const opening = live.slice(0, 5);
const deltas = live.slice(5, -2);
const deltaUs = best(10, () => {
  const builder = new TimelineBuilder();
  for (const record of [...history, ...opening]) builder.apply(record);
  const start = performance.now();
  for (let i = 0; i < deltas.length; i += 1) {
    if (builder.apply(deltas[i]).result !== 'applied') {
      throw new Error(`delta ${i} was not applied`);
    }
    if (i % 16 === 0) builder.snapshot();
  }
  return ((performance.now() - start) * 1000) / deltas.length;
});

const snapshotUs = best(10, () => {
  const builder = new TimelineBuilder();
  for (const record of [...history, ...opening]) builder.apply(record);
  const start = performance.now();
  for (const record of deltas) {
    builder.apply(record);
    builder.snapshot();
  }
  return ((performance.now() - start) * 1000) / deltas.length;
});

const rows = [
  [
    'Replay 100,000 records, one snapshot',
    `${replayMs.toFixed(1)} ms`,
    '< 200 ms',
    replayMs < 200,
  ],
  [
    'Stream a delta after 10,000 messages, a snapshot per 16 deltas',
    `${deltaUs.toFixed(2)} µs`,
    '< 5 µs',
    deltaUs < 5,
  ],
  [
    'Stream a delta after 10,000 messages, a snapshot per delta',
    `${snapshotUs.toFixed(2)} µs`,
    '< 30 µs',
    snapshotUs < 30,
  ],
];
for (const [name, value, budget, ok] of rows) {
  process.stdout.write(
    `${ok ? 'ok  ' : 'OVER'} ${name}: ${value} (budget ${budget})\n`,
  );
}
process.exitCode = rows.every((row) => row[3]) ? 0 : 1;
