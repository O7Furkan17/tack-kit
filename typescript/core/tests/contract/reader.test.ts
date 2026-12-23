import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { type Timeline, TimelineBuilder, itemKey } from '../../src/index.js';

const fixturesDir = fileURLToPath(
  new URL('../../../../contract/fixtures/', import.meta.url),
);

interface Checkpoint {
  afterSeq: number;
  timeline: unknown;
}

interface ToleranceStep {
  record: unknown;
  result: string;
  reported: boolean;
  app: boolean;
}

interface ToleranceFixture {
  steps: ToleranceStep[];
  timeline: unknown;
}

function names(folder: string, suffix: string): string[] {
  return readdirSync(join(fixturesDir, folder))
    .filter((name) => name.endsWith(suffix))
    .map((name) => name.slice(0, -suffix.length))
    .sort();
}

function read(path: string): string {
  return readFileSync(join(fixturesDir, path), 'utf8');
}

// `keys` and `clientTurns` are not part of the contract (CONTRACT.md §5.9).
function contractView(timeline: Timeline): unknown {
  const { items, turns, openRunId, archived, cursor } = timeline;
  expect(timeline.keys).toStrictEqual(items.map(itemKey));
  return {
    items,
    turns: { ...turns },
    ...(openRunId === undefined ? {} : { openRunId }),
    archived,
    cursor,
  };
}

describe('valid logs', () => {
  it.each(names('valid', '.records.jsonl'))(
    '%s builds its expected timelines',
    (name) => {
      const records = read(`valid/${name}.records.jsonl`)
        .split('\n')
        .slice(0, -1)
        .map((line) => JSON.parse(line) as unknown);
      const { checkpoints } = JSON.parse(
        read(`valid/${name}.timeline.json`),
      ) as { checkpoints: Checkpoint[] };
      const builder = new TimelineBuilder();

      let applied = 0;
      for (const { afterSeq, timeline } of checkpoints) {
        for (; applied < afterSeq; applied += 1) {
          const outcome = builder.apply(records[applied]);
          expect(outcome.result, `seq ${String(applied + 1)}`).toBe('applied');
          expect(outcome.reported, `seq ${String(applied + 1)}`).toBe(false);
        }
        expect(
          contractView(builder.snapshot()),
          `after seq ${String(afterSeq)}`,
        ).toStrictEqual(timeline);
      }
    },
  );
});

describe('tolerance fixtures', () => {
  it.each(names('tolerance', '.json'))('%s', (name) => {
    const fixture = JSON.parse(
      read(`tolerance/${name}.json`),
    ) as ToleranceFixture;
    const builder = new TimelineBuilder();

    fixture.steps.forEach((step, index) => {
      const { result, reported, app } = builder.apply(step.record);
      expect(
        { result, reported, app },
        `step ${String(index + 1)}`,
      ).toStrictEqual({
        result: step.result,
        reported: step.reported,
        app: step.app,
      });
    });
    expect(contractView(builder.snapshot())).toStrictEqual(fixture.timeline);
  });
});
