import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import {
  type SseFrame,
  createSseParser,
  frameSeq,
  isRecordFrame,
} from '../../src/sse.js';

const streamDir = fileURLToPath(
  new URL('../../../../contract/fixtures/stream/', import.meta.url),
);

interface StreamFixture {
  chunks: string[];
  frames: { id?: string; data: string; seq: number | null }[];
}

const names = readdirSync(streamDir)
  .filter((name) => name.endsWith('.json'))
  .map((name) => name.slice(0, -'.json'.length))
  .sort();

function load(name: string): StreamFixture {
  return JSON.parse(
    readFileSync(join(streamDir, `${name}.json`), 'utf8'),
  ) as StreamFixture;
}

function read(chunks: readonly string[]): StreamFixture['frames'] {
  const frames: SseFrame[] = [];
  const parser = createSseParser((frame) => {
    frames.push(frame);
  });
  for (const chunk of chunks) parser.feed(chunk);
  return frames.filter(isRecordFrame).map((frame) => ({
    ...(frame.id === undefined ? {} : { id: frame.id }),
    data: frame.data,
    seq: frameSeq(frame) ?? null,
  }));
}

describe('stream fixtures', () => {
  it('cover the framing rules', () => {
    expect(names.length).toBeGreaterThanOrEqual(5);
  });

  it.each(names)('%s gives its frames', (name) => {
    const fixture = load(name);
    expect(read(fixture.chunks)).toStrictEqual(fixture.frames);
  });

  it.each(names)('%s gives the same frames however it is cut', (name) => {
    const fixture = load(name);
    const text = fixture.chunks.join('');
    expect(read([text]), 'in one piece').toStrictEqual(fixture.frames);
    expect(read(Array.from(text)), 'one character at a time').toStrictEqual(
      fixture.frames,
    );
  });
});
