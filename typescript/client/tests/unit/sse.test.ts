import { describe, expect, it } from 'vitest';

import { type SseFrame, createSseParser } from '../../src/index.js';

const LIMIT = 262_144;

function read(chunks: readonly string[]): {
  frames: SseFrame[];
  intact: boolean;
} {
  const frames: SseFrame[] = [];
  const parser = createSseParser((frame) => {
    frames.push(frame);
  });
  let intact = true;
  for (const chunk of chunks) intact = parser.feed(chunk);
  return { frames, intact };
}

function inPieces(text: string, size: number): string[] {
  const pieces: string[] = [];
  for (let at = 0; at < text.length; at += size) {
    pieces.push(text.slice(at, at + size));
  }
  return pieces;
}

describe('the frame size limit', () => {
  const line = (length: number): string =>
    `data:${'x'.repeat(length - 'data:'.length)}`;

  it.each([
    ['in one piece', LIMIT * 3],
    ['in pieces', 1000],
  ])('takes a line up to the limit and refuses a longer one, %s', (_, size) => {
    const fits = read(inPieces(`${line(LIMIT)}\n\n`, size));
    expect(fits.intact).toBe(true);
    expect(fits.frames).toHaveLength(1);

    const tooLong = read(inPieces(`${line(LIMIT + 1)}\n\n`, size));
    expect(tooLong).toStrictEqual({ frames: [], intact: false });
  });

  it('refuses a line before it ends', () => {
    expect(read([line(LIMIT + 1)]).intact).toBe(false);
  });

  it('counts all data lines of one frame, and each frame on its own', () => {
    const half = `${line(LIMIT / 2)}\n`;
    expect(read([half, half, half]).intact).toBe(false);
    expect(read([half, '\n', half, '\n', half, '\n']).intact).toBe(true);
  });

  it('keeps the frames before the broken one and reads nothing after it', () => {
    const { frames, intact } = read([
      `data: a\n\n${line(LIMIT + 1)}\n\ndata: b\n\n`,
      'data: c\n\n',
    ]);
    expect(frames).toStrictEqual([{ data: 'a' }]);
    expect(intact).toBe(false);
  });
});
