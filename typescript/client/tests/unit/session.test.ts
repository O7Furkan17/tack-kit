import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

import type { Conversation, Timeline } from '@tack-kit/core';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  type AppEvent,
  type ChatClient,
  TackKitError,
  type ConversationSession,
  type SessionOptions,
  createChatClient,
} from '../../src/index.js';
import {
  FakeServer,
  type StreamHandle,
  advance,
  failure,
  json,
  settle,
} from '../support/fake-server.js';

const validDir = fileURLToPath(
  new URL('../../../../contract/fixtures/valid/', import.meta.url),
);

interface LogRecord {
  seq: number;
  event: Record<string, unknown>;
}

function log(name: string): LogRecord[] {
  return readFileSync(join(validDir, `${name}.records.jsonl`), 'utf8')
    .split('\n')
    .slice(0, -1)
    .map((line) => JSON.parse(line) as LogRecord);
}

function expectedTimeline(name: string): unknown {
  const { checkpoints } = JSON.parse(
    readFileSync(join(validDir, `${name}.timeline.json`), 'utf8'),
  ) as { checkpoints: { timeline: unknown }[] };
  return checkpoints.at(-1)?.timeline;
}

function view(timeline: Timeline): unknown {
  const { items, turns, openRunId, archived, cursor } = timeline;
  return {
    items,
    turns: { ...turns },
    ...(openRunId === undefined ? {} : { openRunId }),
    archived,
    cursor,
  };
}

function conversation(over: Partial<Conversation> = {}): Conversation {
  return {
    id: 'c1',
    scope: 'help',
    archived: false,
    lastSeq: 0,
    createdAt: 1,
    lastActiveAt: 1,
    ...over,
  };
}

function page(
  events: readonly LogRecord[],
  over: { hasMore?: boolean; lastSeq?: number; archived?: boolean } = {},
): Response {
  return json(200, {
    events,
    hasMore: false,
    lastSeq: events.at(-1)?.seq ?? 0,
    archived: false,
    ...over,
  });
}

const STREAM = '/conversations/c1/stream';
const EVENTS = '/conversations/c1/events';
const TURNS = '/conversations/c1/turns';
const accepted = (turnId: string, created = true): Response =>
  json(created ? 202 : 200, { turnId, status: 'running', created });

let server: FakeServer;
let errors: TackKitError[];
let events: AppEvent[];
let client: ChatClient;

function open(
  options: SessionOptions = {},
  subject: Conversation | string = conversation(),
  fetchWith: typeof fetch = server.fetch,
): ConversationSession {
  client = createChatClient({
    baseUrl: server.baseUrl,
    fetch: fetchWith,
  });
  let ids = 0;
  return client.createSession(subject, {
    // The middle of the jitter range: delays are exactly the base values.
    random: () => 0.5,
    createId: () => {
      ids += 1;
      return `new${String(ids)}`;
    },
    onError: (error) => errors.push(error),
    onEvent: (event) => events.push(event),
    // Most tests follow the whole log; the tail has its own tests.
    initialTurns: Infinity,
    ...options,
  });
}

async function attach(
  session: ConversationSession,
  after = 0,
): Promise<StreamHandle> {
  session.start();
  await settle();
  return server.take('GET', `${STREAM}?after=${String(after)}`).stream();
}

function send(stream: StreamHandle, records: readonly LogRecord[]): void {
  for (const { seq, event } of records) stream.record(seq, event);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
  server = new FakeServer();
  errors = [];
  events = [];
});

afterEach(() => {
  vi.useRealTimers();
});

describe('a recorded log read from the stream', () => {
  const names = readdirSync(validDir)
    .filter((name) => name.endsWith('.records.jsonl'))
    .map((name) => name.slice(0, -'.records.jsonl'.length))
    .sort();

  it.each(names)('%s gives its timeline', async (name) => {
    const records = log(name);
    const expected = expectedTimeline(name) as { archived: boolean };
    const session = open();

    const stream = await attach(session);
    send(stream, records);
    await settle();

    expect(view(session.timeline.getSnapshot())).toStrictEqual(expected);
    expect(errors).toStrictEqual([]);
    expect(session.getState()).toMatchObject({
      connection: 'open',
      archived: expected.archived,
    });

    if (expected.archived) {
      stream.close();
      await settle();
      server
        .take('GET', `${EVENTS}?after=${String(records.length)}&limit=500`)
        .respond(page([], { lastSeq: records.length, archived: true }));
      await settle();
      expect(session.getState().connection).toBe('ended');
      await advance(60_000);
      expect(server.pending).toStrictEqual([]);
    }
  });
});

describe('a gap in the stream', () => {
  const records = log('text-turn');

  it('is filled from the events route before the early record is applied', async () => {
    const session = open();
    const stream = await attach(session);

    send(stream, [records[0], records[3]] as LogRecord[]);
    await settle();
    const fill = server.take('GET', `${EVENTS}?after=1&limit=500`);
    expect(session.timeline.getSnapshot().cursor).toBe(1);
    send(stream, [records[4]] as LogRecord[]);
    fill.respond(page(records.slice(1, 3), { hasMore: true, lastSeq: 5 }));
    await settle();

    expect(session.timeline.getSnapshot().cursor).toBe(5);
    expect(session.timeline.getSnapshot().items).toMatchObject([
      { kind: 'message', id: 'u1', text: 'What does this page cover?' },
      { kind: 'message', id: 'a1' },
    ]);
    expect(server.pending).toStrictEqual([]);
    expect(errors).toStrictEqual([]);
  });

  it('reads page after page until the gap is closed', async () => {
    const session = open();
    const stream = await attach(session);

    send(stream, [records[0], records[4]] as LogRecord[]);
    await settle();
    server
      .take('GET', `${EVENTS}?after=1&limit=500`)
      .respond(page(records.slice(1, 2), { hasMore: true, lastSeq: 5 }));
    await settle();
    server
      .take('GET', `${EVENTS}?after=2&limit=500`)
      .respond(page(records.slice(2, 4), { hasMore: true, lastSeq: 5 }));
    await settle();

    expect(session.timeline.getSnapshot().cursor).toBe(5);
    expect(server.pending).toStrictEqual([]);
  });

  it('applies no record twice when a page overlaps the stream', async () => {
    const session = open();
    const stream = await attach(session);

    send(stream, [...records.slice(0, 3), records[4]] as LogRecord[]);
    await settle();
    server
      .take('GET', `${EVENTS}?after=3&limit=500`)
      .respond(page(records.slice(0, 5)));
    await settle();

    expect(session.timeline.getSnapshot().cursor).toBe(5);
    expect(session.timeline.getSnapshot().items[0]).toMatchObject({
      text: 'What does this page cover?',
    });
  });

  it('drops the stream and reconnects from the cursor when it cannot be filled', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const stream = call.stream();

    send(stream, [records[0], records[3]] as LogRecord[]);
    await settle();
    server
      .take('GET', `${EVENTS}?after=1&limit=500`)
      .respond(page(records.slice(1, 2)));
    await settle();

    expect(call.signal?.aborted).toBe(true);
    expect(session.timeline.getSnapshot().cursor).toBe(2);
    expect(session.getState()).toMatchObject({
      connection: 'connecting',
      error: { code: 'network' },
    });
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=2`]);
  });
});

describe('reconnecting', () => {
  const records = log('text-turn');

  it('waits 1 s, 3 s, then 10 s, and starts over after a frame', async () => {
    const session = open();
    let stream = await attach(session);

    for (const delay of [1000, 3000, 10_000, 10_000]) {
      stream.close();
      await advance(delay - 1);
      expect(server.pending, `before ${String(delay)} ms`).toStrictEqual([]);
      await advance(1);
      stream = server.take('GET', `${STREAM}?after=0`).stream();
    }
    send(stream, records.slice(0, 2));
    await settle();
    stream.close();
    await advance(1000);

    expect(server.pending).toStrictEqual([`${STREAM}?after=2`]);
  });

  it.each([
    [0, 800],
    [1, 1200],
  ])('spreads the delay by 20 %% (random %d)', async (random, delay) => {
    const session = open({ random: () => random });
    const stream = await attach(session);

    stream.close();
    await advance(delay - 1);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });

  it.each([
    ['a dropped connection', (): Response | undefined => undefined],
    ['503', (): Response => failure(503, 'unavailable')],
    ['408', (): Response => failure(408, 'request_timeout')],
    [
      'an answer without an error body',
      (): Response => new Response('', { status: 502 }),
    ],
    [
      'an answer that is not an event stream',
      (): Response => json(200, { events: [] }),
    ],
  ])('retries after %s', async (_name, answer) => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const response = answer();
    if (response === undefined) call.fail();
    else call.respond(response);
    await settle();

    expect(session.getState().connection).toBe('connecting');
    expect(session.getState().error).toBeInstanceOf(TackKitError);
    await advance(1000);
    server.take('GET', `${STREAM}?after=0`).stream();
    await settle();
    expect(session.getState()).toStrictEqual({
      connection: 'open',
      archived: false,
      sentTurns: [],
      answeringCards: [],
      replayedTo: 0,
    });
    expect(errors).toStrictEqual([]);
  });

  it.each([
    [{ 'Retry-After': '7' }, 7000],
    [{}, 10_000],
  ])('waits as long as a 429 asks (%o)', async (headers, delay) => {
    const session = open();
    session.start();
    await settle();
    server
      .take('GET', `${STREAM}?after=0`)
      .respond(failure(429, 'rate_limited', headers));

    await advance(delay - 1);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });

  it('gives up a stream that is silent for 40 s', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const stream = call.stream();

    await advance(30_000);
    stream.write(': keepalive\n\n');
    await advance(39_999);
    expect(call.signal?.aborted).toBe(false);
    await advance(1);
    expect(call.signal?.aborted).toBe(true);
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });

  it.each([
    [401, 'unauthorized'],
    [403, 'forbidden'],
    [404, 'conversation_not_found'],
  ])('stops for good after %d', async (status, code) => {
    const session = open();
    session.start();
    await settle();
    server.take('GET', `${STREAM}?after=0`).respond(failure(status, code));
    await settle();

    expect(session.getState()).toMatchObject({
      connection: 'failed',
      error: { code, status },
    });
    expect(errors).toMatchObject([{ code }]);
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });

  it('can be started again after it failed', async () => {
    const session = open();
    session.start();
    await settle();
    server
      .take('GET', `${STREAM}?after=0`)
      .respond(failure(401, 'unauthorized'));
    await settle();

    const stream = await attach(session);
    send(stream, records.slice(0, 1));
    await settle();

    expect(session.getState().connection).toBe('open');
    expect(session.getState().error).toBeUndefined();
  });

  it('stops when the session is closed', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    call.stream();
    await settle();

    session.close();
    await advance(60_000);

    expect(call.signal?.aborted).toBe(true);
    expect(session.getState().connection).toBe('closed');
    expect(server.pending).toStrictEqual([]);
    session.start();
    await settle();
    expect(server.pending).toStrictEqual([]);
  });

  it('starts over from 0 with a new boundary after cursor_ahead', async () => {
    const custom = (seq: number): LogRecord => ({
      seq,
      event: { type: 'CUSTOM', timestamp: 1, name: 'acme.note', value: seq },
    });
    const session = open({}, conversation({ lastSeq: 1 }));
    let stream = await attach(session);
    expect(session.getState().replayedTo).toBe(1);
    send(stream, [custom(1), custom(2), custom(3)]);
    await settle();
    stream.close();
    await advance(1000);

    server
      .take('GET', `${STREAM}?after=3`)
      .respond(failure(409, 'cursor_ahead'));
    await settle();
    expect(session.timeline.getSnapshot().cursor).toBe(0);
    expect(session.getState().replayedTo).toBeUndefined();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation({ lastSeq: 2 })));
    await settle();
    expect(session.getState().replayedTo).toBe(2);
    stream = server.take('GET', `${STREAM}?after=0`).stream();
    send(stream, [custom(1), custom(2), custom(3)]);
    await settle();

    expect(events.map(({ seq, live }) => [seq, live])).toStrictEqual([
      [1, false],
      [2, true],
      [3, true],
      [1, false],
      [2, false],
      [3, true],
    ]);
    expect(errors).toStrictEqual([]);
  });

  it('waits with growing delays when cursor_ahead comes back after the reset', async () => {
    const session = open();
    session.start();
    await settle();
    const refuse = async (): Promise<void> => {
      server
        .take('GET', `${STREAM}?after=0`)
        .respond(failure(409, 'cursor_ahead'));
      await settle();
    };
    const reread = async (): Promise<void> => {
      server
        .take('GET', '/conversations/c1')
        .respond(json(200, conversation()));
      await settle();
    };

    await refuse();
    // The first reset is free: the server was restored.
    await reread();
    for (const delay of [1000, 3000, 10_000, 10_000]) {
      await refuse();
      expect(session.getState()).toMatchObject({
        connection: 'connecting',
        error: { code: 'cursor_ahead' },
      });
      await advance(delay - 1);
      expect(server.pending).toStrictEqual([]);
      await advance(1);
      await reread();
    }
  });

  it('waits after a second cursor_ahead even when records arrive in between', async () => {
    const custom = (seq: number): LogRecord => ({
      seq,
      event: { type: 'CUSTOM', timestamp: 1, name: 'acme.note', value: seq },
    });
    const session = open();
    session.start();
    await settle();
    const round = async (): Promise<void> => {
      const stream = server.take('GET', `${STREAM}?after=0`).stream();
      send(stream, [custom(1), custom(3)]);
      await settle();
      server
        .take('GET', `${EVENTS}?after=1&limit=500`)
        .respond(failure(409, 'cursor_ahead'));
      await settle();
    };

    await round();
    server.take('GET', '/conversations/c1').respond(json(200, conversation()));
    await settle();
    await round();
    await advance(999);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual(['/conversations/c1']);
  });
});

describe('records for the app', () => {
  it('are app events and unknown events, live only past the log end the session first saw', async () => {
    const custom = (seq: number, name: string): LogRecord => ({
      seq,
      event: { type: 'CUSTOM', timestamp: 1, name, value: seq },
    });
    const records: LogRecord[] = [
      {
        seq: 1,
        event: {
          type: 'RUN_STARTED',
          timestamp: 1,
          threadId: 'c1',
          runId: 't1',
          metadata: { 'tack-kit': { source: 'server' } },
        },
      },
      custom(2, 'acme.a'),
      { seq: 3, event: { type: 'STATE_DELTA', timestamp: 1, delta: [] } },
      custom(4, 'acme.b'),
      custom(5, 'acme.c'),
    ];
    const session = open({}, 'c1');
    session.start();
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation({ lastSeq: 3 })));
    await settle();
    let stream = server.take('GET', `${STREAM}?after=0`).stream();
    send(stream, records.slice(0, 4));
    await settle();
    stream.close();
    await advance(1000);
    stream = server.take('GET', `${STREAM}?after=4`).stream();
    send(stream, records.slice(4));
    await settle();

    expect(
      events.map(({ seq, live, event }) => [seq, live, event.type]),
    ).toStrictEqual([
      [2, false, 'CUSTOM'],
      [3, false, 'STATE_DELTA'],
      [4, true, 'CUSTOM'],
      [5, true, 'CUSTOM'],
    ]);
    expect(errors).toStrictEqual([]);
  });
});

describe('broken frames', () => {
  const records = log('text-turn');

  it('skip a record whose data is not JSON and move the cursor past it', async () => {
    const session = open();
    const stream = await attach(session);

    stream.write('id: 1\ndata: {"type":\n\n');
    send(stream, records.slice(1, 2));
    await settle();
    stream.close();
    await advance(1000);

    expect(errors).toMatchObject([{ code: 'invalid_event', status: 0 }]);
    expect(session.getState().connection).toBe('connecting');
    expect(server.pending).toStrictEqual([`${STREAM}?after=2`]);
  });

  it('report a line that never ends and reconnect from the cursor', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const stream = call.stream();

    // One write, so the record and the oversized line share a chunk.
    stream.write(
      `id: 1\ndata: ${JSON.stringify(records[0]?.event)}\n\ndata: ${'x'.repeat(300_000)}`,
    );
    await settle();

    expect(errors).toMatchObject([{ code: 'invalid_event' }]);
    expect(call.signal?.aborted).toBe(true);
    expect(session.timeline.getSnapshot().cursor).toBe(1);
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=1`]);
  });

  it('report a frame without a usable id and reconnect from the cursor', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const stream = call.stream();

    send(stream, records.slice(0, 1));
    stream.write(`data: ${JSON.stringify(records[1]?.event)}\n\n`);
    send(stream, records.slice(2, 3));
    await settle();

    expect(errors).toMatchObject([{ code: 'invalid_event' }]);
    expect(call.signal?.aborted).toBe(true);
    expect(session.timeline.getSnapshot().cursor).toBe(1);
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=1`]);
  });

  it('ignore a frame with an event name the reader does not know', async () => {
    const session = open();
    const stream = await attach(session);

    stream.write('event: ping\ndata: {}\n\n');
    send(stream, records.slice(0, 1));
    await settle();

    expect(errors).toStrictEqual([]);
    expect(session.timeline.getSnapshot().cursor).toBe(1);
    expect(session.getState().connection).toBe('open');
  });

  it('put together a character that arrives in two pieces', async () => {
    const session = open();
    const stream = await attach(session);
    const frame = new TextEncoder().encode(
      `id: 1\ndata: ${JSON.stringify({
        type: 'TEXT_MESSAGE_START',
        timestamp: 1,
        messageId: 'a1',
        role: 'assistant',
      })}\n\nid: 2\ndata: ${JSON.stringify({
        type: 'TEXT_MESSAGE_CONTENT',
        timestamp: 1,
        messageId: 'a1',
        delta: 'Crème brûlée',
      })}\n\n`,
    );
    const cut = frame.indexOf(0xc3) + 1;

    stream.bytes(frame.slice(0, cut));
    await settle();
    stream.bytes(frame.slice(cut));
    await settle();

    expect(session.timeline.getSnapshot().items).toMatchObject([
      { text: 'Crème brûlée' },
    ]);
  });
});

describe('an incompatible contract version', () => {
  it('closes the stream and stops every later request', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    call.stream();
    await settle();

    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    expect(await sent).toMatchObject({ turnId: 't1' });

    const refused = session.sendText('Again').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).respond(
      json(
        400,
        { code: 'contract_unsupported', message: 'No.' },
        {
          'Tack-Kit-Contract': '0.3.0',
        },
      ),
    );

    expect(await refused).toMatchObject({ code: 'contract_mismatch' });
    expect(call.signal?.aborted).toBe(true);
    expect(session.getState()).toMatchObject({
      connection: 'failed',
      error: { code: 'contract_mismatch' },
    });
    expect(errors).toMatchObject([{ code: 'contract_mismatch' }]);
    expect(
      await session.sendText('Once more').catch((error: unknown) => error),
    ).toMatchObject({ code: 'contract_mismatch' });
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });
});

describe('an archived conversation', () => {
  const records = log('archive-while-idle');

  it('opens no stream when the whole log is already read', async () => {
    const session = open({}, conversation({ archived: true }));

    session.start();
    await settle();

    expect(session.getState()).toMatchObject({
      connection: 'ended',
      archived: true,
    });
    expect(server.sent).toStrictEqual([]);
  });

  it('is read through the events route, never the stream', async () => {
    const session = open({}, conversation({ archived: true, lastSeq: 11 }));

    session.start();
    await settle();
    server
      .take('GET', `${EVENTS}?after=0&limit=500`)
      .respond(page(records, { archived: true }));
    await settle();

    expect(view(session.timeline.getSnapshot())).toStrictEqual(
      expectedTimeline('archive-while-idle'),
    );
    expect(session.getState().connection).toBe('ended');
    expect(server.sent).toStrictEqual([`${EVENTS}?after=0&limit=500`]);
  });

  it('gets the end of the archive run when the stream breaks after the notice', async () => {
    const session = open();
    const stream = await attach(session);

    send(stream, records.slice(0, 10));
    await settle();
    expect(session.getState().archived).toBe(true);
    expect(session.timeline.getSnapshot().openRunId).toBe('t2');
    stream.drop();
    await advance(1000);
    server
      .take('GET', `${EVENTS}?after=10&limit=500`)
      .respond(page(records.slice(10), { archived: true }));
    await settle();

    expect(view(session.timeline.getSnapshot())).toStrictEqual(
      expectedTimeline('archive-while-idle'),
    );
    expect(session.getState().connection).toBe('ended');
    expect(errors).toStrictEqual([]);
  });
});

describe('polling', () => {
  const records = log('text-turn');

  it('reads every page, then asks again sooner while a turn runs', async () => {
    server.answerHealth = false;
    const session = open({ transport: 'poll' });

    session.start();
    await settle();
    server.take('GET', '/health').respond(
      json(200, {
        status: 'ok',
        contract: '0.2.0',
        limits: {
          bodyMaxBytes: 65_536,
          textMaxChars: 8000,
          jsonMaxBytes: 16_384,
          jsonMaxDepth: 16,
          queuedTurnsMax: 4,
          eventsPageMax: 200,
          conversationsPageMax: 100,
          turnMaxSeconds: 300,
          turnDefaultSeconds: 300,
          streamMaxSeconds: 3600,
        },
      }),
    );
    server
      .take('GET', `${EVENTS}?after=0&limit=500`)
      .respond(page(records.slice(0, 5), { hasMore: true, lastSeq: 9 }));
    await settle();
    server
      .take('GET', `${EVENTS}?after=5&limit=200`)
      .respond(page(records.slice(5, 9)));
    await settle();
    expect(session.getState().connection).toBe('open');
    expect(session.timeline.getSnapshot().openRunId).toBe('t1');

    await advance(1499);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    server
      .take('GET', `${EVENTS}?after=9&limit=200`)
      .respond(page(records.slice(9)));
    await settle();
    expect(session.timeline.getSnapshot().openRunId).toBeUndefined();

    await advance(19_999);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual([`${EVENTS}?after=10&limit=200`]);
  });

  it('asks at once after a turn is sent, and stops when the archive is read', async () => {
    const session = open({ transport: 'poll' });
    session.start();
    await settle();
    server.take('GET', `${EVENTS}?after=0&limit=500`).respond(page([]));
    await settle();

    const sent = session.sendText('Hi');
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;
    await settle();
    server
      .take('GET', `${EVENTS}?after=0&limit=500`)
      .respond(page(log('archive-while-idle'), { archived: true }));
    await settle();

    expect(session.getState()).toMatchObject({
      connection: 'ended',
      archived: true,
    });
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });
});

describe('a turn this tab sends', () => {
  const records = log('text-turn');

  it('is shown at once, marked sent when accepted and dropped when the log has it', async () => {
    const session = open({ createId: () => 'k1' });
    const stream = await attach(session);

    const sent = session.sendText('What does this page cover?', {
      pageContext: { path: '/docs' },
    });
    expect(session.getState().sentTurns).toStrictEqual([
      {
        clientTurnId: 'k1',
        source: 'text',
        text: 'What does this page cover?',
        status: 'sending',
      },
    ]);
    await settle();
    const call = server.take('POST', TURNS);
    expect(call.body).toStrictEqual({
      clientTurnId: 'k1',
      text: 'What does this page cover?',
      pageContext: { path: '/docs' },
    });
    call.respond(accepted('t1'));

    expect(await sent).toMatchObject({ turnId: 't1', created: true });
    expect(session.getState().sentTurns).toMatchObject([
      { clientTurnId: 'k1', status: 'sent', turnId: 't1' },
    ]);
    send(stream, records.slice(0, 1));
    await settle();
    expect(session.getState().sentTurns).toStrictEqual([]);
  });

  it('is dropped when the log is faster than the response', async () => {
    const session = open({ createId: () => 'k1' });
    const stream = await attach(session);

    const sent = session.sendText('What does this page cover?');
    await settle();
    send(stream, records.slice(0, 1));
    await settle();
    expect(session.getState().sentTurns).toStrictEqual([]);
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;

    expect(session.getState().sentTurns).toStrictEqual([]);
  });

  it('is dropped when the log queues it', async () => {
    const queued = log('queued-then-dequeued');
    const session = open({ createId: () => 'k2' });
    const stream = await attach(session);

    const sent = session.sendText('Actually, make it German.');
    await settle();
    server.take('POST', TURNS).respond(accepted('t2'));
    await sent;
    send(stream, queued.slice(0, 7));
    await settle();

    expect(session.getState().sentTurns).toStrictEqual([]);
    expect(session.timeline.getSnapshot().items.at(-1)).toMatchObject({
      kind: 'pending',
      turnId: 't2',
    });
  });

  it.each([
    [422, 'invalid_request'],
    [429, 'turn_queue_full'],
  ])(
    'is taken back when the server refuses it with %d',
    async (status, code) => {
      const session = open();

      const sent = session.sendText('Hi').catch((error: unknown) => error);
      await settle();
      server.take('POST', TURNS).respond(failure(status, code));

      expect(await sent).toMatchObject({ code, status });
      expect(session.getState().sentTurns).toStrictEqual([]);
      await advance(60_000);
      expect(server.pending).toStrictEqual([]);
    },
  );

  it('is sent again with the same id after a network failure', async () => {
    const session = open();

    const sent = session.sendText('Hi');
    await settle();
    server.take('POST', TURNS).fail();
    await advance(999);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    server.take('POST', TURNS).respond(failure(503, 'unavailable'));
    await advance(3000);
    const third = server.take('POST', TURNS);
    third.respond(accepted('t1', false));

    expect(third.body).toStrictEqual({ clientTurnId: 'new1', text: 'Hi' });
    expect(await sent).toMatchObject({ turnId: 't1', created: false });
    expect(session.getState().sentTurns).toMatchObject([{ status: 'sent' }]);
  });

  it('is given up after three failed attempts', async () => {
    const session = open();

    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).fail();
    await advance(1000);
    server.take('POST', TURNS).fail();
    await advance(3000);
    server.take('POST', TURNS).fail();

    expect(await sent).toMatchObject({ code: 'network' });
    expect(session.getState().sentTurns).toStrictEqual([]);
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });

  it('makes the session read-only when the conversation is archived', async () => {
    const session = open();

    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).respond(failure(409, 'conversation_archived'));

    expect(await sent).toMatchObject({ code: 'conversation_archived' });
    expect(session.getState()).toMatchObject({ archived: true, sentTurns: [] });
  });

  it('is dropped when the log names its turn in a record the reader skips', async () => {
    const session = open({ createId: () => 'k1' });
    const stream = await attach(session);

    const sent = session.sendText('What does this page cover?');
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;
    const [started] = records as [LogRecord];
    // This start fails to decode, but its runId still names the turn.
    send(stream, [{ seq: 1, event: { ...started.event, threadId: 5 } }]);
    await settle();

    expect(errors).toMatchObject([{ code: 'invalid_event' }]);
    expect(session.getState().sentTurns).toStrictEqual([]);
  });

  it('is dropped when the response comes after a record the reader skipped', async () => {
    const session = open({ createId: () => 'k1' });
    const stream = await attach(session);

    const sent = session.sendText('What does this page cover?');
    await settle();
    const [started] = records as [LogRecord];
    send(stream, [{ seq: 1, event: { ...started.event, threadId: 5 } }]);
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;

    expect(session.getState().sentTurns).toStrictEqual([]);
  });

  it('stays drawn while a gap before a record that names it is filled', async () => {
    const session = open({ createId: () => 'k1' });
    const stream = await attach(session);

    const sent = session.sendText('What does this page cover?');
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;
    const [started] = records as [LogRecord];
    // The turn's start is still in the gap.
    stream.record(3, {
      type: 'RUN_FINISHED',
      timestamp: 1,
      threadId: 'c1',
      runId: 't1',
      outcome: { type: 'success' },
    });
    await settle();
    server.take('GET', `${EVENTS}?after=0&limit=500`).respond(
      page(
        [{ seq: 1, event: { type: 'CUSTOM', name: 'acme.ping', value: 1 } }],
        {
          hasMore: true,
          lastSeq: 3,
        },
      ),
    );
    await settle();
    expect(session.timeline.getSnapshot().cursor).toBe(1);
    expect(session.getState().sentTurns).toMatchObject([
      { clientTurnId: 'k1', status: 'sent' },
    ]);
    server
      .take('GET', `${EVENTS}?after=1&limit=500`)
      .respond(page([{ seq: 2, event: started.event }], { lastSeq: 3 }));
    await settle();

    expect(session.getState().sentTurns).toStrictEqual([]);
  });

  it('is refused at once, unsent, when its page context cannot be encoded', async () => {
    const session = open();
    const circular: Record<string, unknown> = {};
    circular.self = circular;

    const sent = session
      .sendText('Hi', { pageContext: circular as never })
      .catch((error: unknown) => error);
    let settled = false;
    void sent.then(() => {
      settled = true;
    });
    await settle();

    expect(settled).toBe(true);
    expect(await sent).toBeInstanceOf(TypeError);
    expect(server.sent).toStrictEqual([]);
    expect(session.getState().sentTurns).toStrictEqual([]);
  });

  it('reports an id that was reused with other content', async () => {
    const session = open();

    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).respond(failure(409, 'idempotency_conflict'));
    await sent;

    expect(errors).toMatchObject([{ code: 'idempotency_conflict' }]);
  });
});

describe('a card answer', () => {
  const records = log('card-open-answered');
  const ANSWER = '/conversations/c1/cards/card1/answer';

  it('keeps the card busy until the log shows the answer', async () => {
    const session = open();
    const stream = await attach(session);
    send(stream, records.slice(0, 9));
    await settle();

    const answered = session.answerCard('card1', 'yes');
    expect(session.getState().answeringCards).toStrictEqual(['card1']);
    await settle();
    const call = server.take('POST', ANSWER);
    call.respond(accepted('t2'));
    await answered;

    expect(call.body).toStrictEqual({ clientTurnId: 'new1', action: 'yes' });
    expect(session.getState().answeringCards).toStrictEqual(['card1']);
    send(stream, records.slice(9, 11));
    await settle();
    expect(session.getState().answeringCards).toStrictEqual([]);
  });

  it.each(['card_answered', 'card_expired'])(
    'frees the card when the server answers %s',
    async (code) => {
      const session = open();
      const stream = await attach(session);
      send(stream, records.slice(0, 9));
      await settle();

      const answered = session
        .answerCard('card1', 'yes')
        .catch((error: unknown) => error);
      await settle();
      server.take('POST', ANSWER).respond(failure(409, code));

      expect(await answered).toMatchObject({ code, status: 409 });
      expect(session.getState().answeringCards).toStrictEqual([]);
    },
  );
});

describe('retrying a failed turn', () => {
  it('sends the text of the log again as a new turn', async () => {
    const session = open();
    const stream = await attach(session);
    send(stream, log('run-error-turn-lost'));
    await settle();

    expect(session.canRetry('t1')).toBe(true);
    expect(session.canRetry('t2')).toBe(false);
    const retried = session.retryTurn('t1');
    await settle();
    const call = server.take('POST', TURNS);
    call.respond(accepted('t3'));

    expect(call.body).toStrictEqual({
      clientTurnId: 'new1',
      text: 'Explain the setup steps.',
    });
    expect(await retried).toMatchObject({ turnId: 't3' });
  });

  const failedIntent: LogRecord[] = [
    {
      seq: 1,
      event: {
        type: 'RUN_STARTED',
        timestamp: 1,
        threadId: 'c1',
        runId: 't1',
        metadata: {
          'tack-kit': {
            source: 'intent',
            clientTurnId: 'new1',
            intent: 'summarize_page',
          },
        },
      },
    },
    {
      seq: 2,
      event: {
        type: 'RUN_ERROR',
        timestamp: 1,
        code: 'turn_failed',
        message: 'Failed.',
      },
    },
  ];

  it('sends an intent again only from the session that holds its args', async () => {
    let ids = 0;
    const session = open({
      createId: () => {
        ids += 1;
        return ['other', 'new1', 'new2'][ids - 1] ?? 'none';
      },
    });
    const stream = await attach(session);
    const other = session.sendIntent('translate_page', { args: { to: 'de' } });
    await settle();
    server.take('POST', '/conversations/c1/intents').respond(accepted('t0'));
    await other;
    const sent = session.sendIntent('summarize_page', {
      args: { depth: 2 },
      label: 'Summarize',
    });
    await settle();
    server.take('POST', '/conversations/c1/intents').respond(accepted('t1'));
    await sent;
    send(stream, failedIntent);
    await settle();

    expect(session.canRetry('t1')).toBe(true);
    const retried = session.retryTurn('t1');
    await settle();
    const call = server.take('POST', '/conversations/c1/intents');
    call.respond(accepted('t2'));
    await retried;
    expect(call.body).toStrictEqual({
      clientTurnId: 'new2',
      intent: 'summarize_page',
      args: { depth: 2 },
    });

    // After a reload the args are gone: they are never in the log.
    const reloaded = open();
    const replay = await attach(reloaded);
    send(replay, failedIntent);
    await settle();
    expect(reloaded.canRetry('t1')).toBe(false);
    await expect(reloaded.retryTurn('t1')).rejects.toThrow('cannot be retried');
  });

  it('is offered for the turn that failed, not for one that succeeded', async () => {
    const session = open();
    const stream = await attach(session);
    const second: LogRecord[] = log('text-turn')
      .slice(0, 4)
      .map(({ seq, event }) => ({
        seq: seq + 10,
        event: JSON.parse(
          JSON.stringify(event)
            .replace('"t1"', '"t2"')
            .replace('"k1"', '"k2"')
            .replace('"u1"', '"u2"'),
        ) as Record<string, unknown>,
      }));
    send(stream, [
      ...log('text-turn'),
      ...second,
      {
        seq: 15,
        event: {
          type: 'RUN_ERROR',
          timestamp: 1,
          code: 'turn_failed',
          message: 'Failed.',
        },
      },
    ]);
    await settle();

    expect(session.timeline.getSnapshot().turns).toMatchObject({
      t1: 'succeeded',
      t2: 'failed',
    });
    expect(session.canRetry('t1')).toBe(false);
    expect(session.canRetry('t2')).toBe(true);
    expect(errors).toStrictEqual([]);
  });

  it('is not offered when the error says retrying cannot help', async () => {
    const session = open();
    const stream = await attach(session);
    const records = log('text-turn').slice(0, 4);
    send(stream, [
      ...records,
      {
        seq: 5,
        event: {
          type: 'RUN_ERROR',
          timestamp: 1,
          code: 'acme_quota',
          message: 'Quota used up.',
        },
      },
    ]);
    await settle();

    expect(session.timeline.getSnapshot().turns).toMatchObject({
      t1: 'failed',
    });
    expect(session.canRetry('t1')).toBe(false);
  });
});

describe('a log that starts over after cursor_ahead', () => {
  it('forgets what the server lost when the log starts over after cursor_ahead', async () => {
    const cards = log('card-open-answered').slice(0, 9);
    const session = open({}, conversation({ lastSeq: 9 }));
    let stream = await attach(session);
    send(stream, cards);
    await settle();
    const answered = session.answerCard('card1', 'yes');
    const sent = session.sendText('Hi');
    await settle();
    server
      .take('POST', '/conversations/c1/cards/card1/answer')
      .respond(accepted('t2'));
    server.take('POST', TURNS).respond(accepted('t3'));
    await Promise.all([answered, sent]);
    expect(session.getState()).toMatchObject({
      answeringCards: ['card1'],
      sentTurns: [{ status: 'sent' }],
    });

    // The server was restored from a backup that has neither turn.
    stream.close();
    await advance(1000);
    server
      .take('GET', `${STREAM}?after=9`)
      .respond(failure(409, 'cursor_ahead'));
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation({ lastSeq: 9 })));
    await settle();
    stream = server.take('GET', `${STREAM}?after=0`).stream();
    send(stream, cards);
    await settle();

    expect(session.getState()).toMatchObject({
      answeringCards: [],
      sentTurns: [],
    });
  });

  it('keeps what is still on its way to the server when the log starts over', async () => {
    const cards = log('card-open-answered').slice(0, 9);
    const session = open({}, conversation({ lastSeq: 9 }));
    let stream = await attach(session);
    send(stream, cards);
    await settle();
    const answered = session.answerCard('card1', 'yes');
    const sent = session.sendText('Hi');
    await settle();
    const answer = server.take('POST', '/conversations/c1/cards/card1/answer');
    const turn = server.take('POST', TURNS);
    stream.record(10, {
      type: 'RUN_FINISHED',
      timestamp: 1,
      threadId: 'c1',
      runId: 't3',
      outcome: { type: 'success' },
    });
    await settle();

    stream.close();
    await advance(1000);
    server
      .take('GET', `${STREAM}?after=10`)
      .respond(failure(409, 'cursor_ahead'));
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation({ lastSeq: 9 })));
    await settle();
    stream = server.take('GET', `${STREAM}?after=0`).stream();
    send(stream, cards);
    await settle();

    expect(session.getState()).toMatchObject({
      answeringCards: ['card1'],
      sentTurns: [{ status: 'sending', text: 'Hi' }],
    });
    answer.respond(accepted('t2'));
    turn.respond(accepted('t3'));
    await Promise.all([answered, sent]);
    expect(session.getState()).toMatchObject({
      answeringCards: ['card1'],
      sentTurns: [{ status: 'sent', turnId: 't3' }],
    });
  });
});

describe('a busy card', () => {
  it('refuses a second answer while a card is busy', async () => {
    const session = open();
    const stream = await attach(session);
    send(stream, log('card-open-answered').slice(0, 9));
    await settle();

    const first = session.answerCard('card1', 'yes').catch((e: unknown) => e);
    await expect(session.answerCard('card1', 'no')).rejects.toThrow(
      'already being answered',
    );
    await settle();
    expect(server.pending).toStrictEqual([
      '/conversations/c1/cards/card1/answer',
    ]);
    expect(session.getState().answeringCards).toStrictEqual(['card1']);
    server
      .take('POST', '/conversations/c1/cards/card1/answer')
      .respond(failure(422, 'invalid_args'));

    expect(await first).toMatchObject({ code: 'invalid_args' });
    expect(session.getState().answeringCards).toStrictEqual([]);
  });
});

describe('a restored conversation', () => {
  it('reads on with the stream when a restored conversation is no longer archived', async () => {
    const archive = log('archive-while-idle');
    const session = open({}, conversation({ archived: true, lastSeq: 11 }));
    session.start();
    await settle();
    server
      .take('GET', `${EVENTS}?after=0&limit=500`)
      .respond(page(archive.slice(0, 10), { hasMore: true, lastSeq: 11 }));
    await settle();
    server
      .take('GET', `${EVENTS}?after=10&limit=500`)
      .respond(failure(409, 'cursor_ahead'));
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation({ lastSeq: 8 })));
    await settle();

    expect(session.getState().archived).toBe(false);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });
});

describe('a refused stream', () => {
  it.each([403, 404])(
    'stops for good after %d without an error body',
    async (status) => {
      const session = open();
      session.start();
      await settle();
      server
        .take('GET', `${STREAM}?after=0`)
        .respond(new Response('<html></html>', { status }));
      await settle();

      expect(session.getState()).toMatchObject({
        connection: 'failed',
        error: { code: 'network', status },
      });
      expect(errors).toMatchObject([{ code: 'network', status }]);
      await advance(60_000);
      expect(server.pending).toStrictEqual([]);
    },
  );

  it('waits as long as a 429 without an error body asks', async () => {
    const session = open();
    session.start();
    await settle();
    server.take('GET', `${STREAM}?after=0`).respond(
      new Response('Slow down', {
        status: 429,
        headers: { 'Retry-After': '30' },
      }),
    );

    await advance(29_999);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });

  it('keeps waiting for the stream when a turn is sent meanwhile', async () => {
    const session = open();
    session.start();
    await settle();
    server
      .take('GET', `${STREAM}?after=0`)
      .respond(failure(429, 'rate_limited', { 'Retry-After': '30' }));
    await settle();

    const sent = session.sendText('Hi');
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;
    await advance(29_000);
    expect(server.pending).toStrictEqual([]);
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });

  it('does not reconnect at once when the server asks for a very long wait', async () => {
    const session = open();
    session.start();
    await settle();
    server
      .take('GET', `${STREAM}?after=0`)
      .respond(failure(429, 'rate_limited', { 'Retry-After': '3000000' }));

    await advance(3_600_000);
    expect(server.pending).toStrictEqual([]);
  });
});

describe('a listener that throws', () => {
  const records = log('text-turn');

  it('keeps reconnecting when a state listener throws', async () => {
    const thrown: unknown[] = [];
    const schedule = globalThis.queueMicrotask;
    // Stands in for the runtime's error handler.
    const spy = vi
      .spyOn(globalThis, 'queueMicrotask')
      .mockImplementation((callback) => {
        schedule(() => {
          try {
            callback();
          } catch (error) {
            thrown.push(error);
          }
        });
      });
    const session = open();
    session.subscribe(() => {
      if (session.getState().error !== undefined) throw new Error('listener');
    });
    session.start();
    await settle();
    server.take('GET', `${STREAM}?after=0`).fail();
    await advance(1000);
    spy.mockRestore();

    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
    expect(thrown).toMatchObject([{ message: 'listener' }]);
  });

  it('keeps reading when a timeline listener throws', async () => {
    const thrown: unknown[] = [];
    const schedule = globalThis.queueMicrotask;
    const spy = vi
      .spyOn(globalThis, 'queueMicrotask')
      .mockImplementation((callback) => {
        schedule(() => {
          try {
            callback();
          } catch (error) {
            thrown.push(error);
          }
        });
      });
    const session = open();
    session.timeline.subscribe(() => {
      throw new Error('listener');
    });
    const stream = await attach(session);
    send(stream, records.slice(0, 1));
    await settle();
    send(stream, records.slice(1, 2));
    await settle();
    spy.mockRestore();

    expect(session.timeline.getSnapshot().cursor).toBe(2);
    expect(session.getState().connection).toBe('open');
    expect(thrown).toMatchObject([
      { message: 'listener' },
      { message: 'listener' },
    ]);
  });
});

describe('a slow gap fill', () => {
  const records = log('text-turn');

  it('gives a slow gap fill more than the idle limit', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const stream = call.stream();

    send(stream, [records[0], records[3]] as LogRecord[]);
    await settle();
    // Together the pages take longer than the stream's idle limit.
    await advance(30_000);
    server
      .take('GET', `${EVENTS}?after=1&limit=500`)
      .respond(page(records.slice(1, 2), { hasMore: true, lastSeq: 4 }));
    await settle();
    await advance(30_000);
    expect(call.signal?.aborted).toBe(false);
    server
      .take('GET', `${EVENTS}?after=2&limit=500`)
      .respond(page(records.slice(2, 3), { hasMore: true, lastSeq: 4 }));
    await settle();

    expect(session.timeline.getSnapshot().cursor).toBe(4);
    expect(session.getState().connection).toBe('open');
  });
});

describe('a session closed while requests are in flight', () => {
  it('stays closed when the client stops right after the session closed', async () => {
    const session = open();
    session.start();
    await settle();
    server.take('GET', `${STREAM}?after=0`).stream();
    await settle();
    const read = client.getConversation('c2').catch((error: unknown) => error);
    await settle();
    const call = server.take('GET', '/conversations/c2');

    call.respond(
      json(200, conversation({ id: 'c2' }), { 'Tack-Kit-Contract': '0.3.0' }),
    );
    session.close();

    expect(await read).toMatchObject({ code: 'contract_mismatch' });
    await settle();
    expect(session.getState().connection).toBe('closed');
    expect(errors).toStrictEqual([]);
  });

  it('finishes sending a turn that failed once when the session is closed', async () => {
    const session = open();

    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).fail();
    await settle();
    session.close();
    const before = session.getState();
    await advance(1000);
    server.take('POST', TURNS).respond(failure(422, 'invalid_request'));

    expect(await sent).toMatchObject({ code: 'invalid_request' });
    expect(await sent).toBeInstanceOf(TackKitError);
    expect(session.getState()).toBe(before);
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });
});

describe('a request that never answers', () => {
  const records = log('text-turn');
  // A `fetch` that ignores the abort signal.
  const deaf: typeof fetch = (input, init) =>
    server.fetch(input, { ...init, signal: null });

  it('ends a gap fill after 40 s and reconnects from the cursor', async () => {
    const session = open();
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const stream = call.stream();
    send(stream, [records[0], records[3]] as LogRecord[]);
    await settle();
    const fill = server.take('GET', `${EVENTS}?after=1&limit=500`);

    await advance(39_999);
    expect(fill.signal?.aborted).toBe(false);
    expect(session.getState().connection).toBe('open');
    await advance(1);
    expect(fill.signal?.aborted).toBe(true);
    expect(call.signal?.aborted).toBe(true);
    expect(session.getState()).toMatchObject({
      connection: 'connecting',
      error: { code: 'network', status: 0 },
    });
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=1`]);
    expect(errors).toStrictEqual([]);
  });

  it('ends a poll after 40 s and polls again after the backoff', async () => {
    const session = open({ transport: 'poll' });
    session.start();
    await settle();
    const poll = server.take('GET', `${EVENTS}?after=0&limit=500`);

    await advance(40_000);
    expect(poll.signal?.aborted).toBe(true);
    expect(session.getState().connection).toBe('connecting');
    await advance(1000);
    expect(server.pending).toStrictEqual([`${EVENTS}?after=0&limit=500`]);
  });

  it('ends reading the conversation after 40 s even when fetch ignores the abort', async () => {
    const session = open({}, 'c1', deaf);
    session.start();
    await settle();
    server.take('GET', '/conversations/c1');

    await advance(40_000);
    expect(session.getState()).toMatchObject({
      connection: 'connecting',
      error: { code: 'network' },
    });
    await advance(1000);
    expect(server.pending).toStrictEqual(['/conversations/c1']);
  });

  it('gives up a silent stream after 40 s even when fetch ignores the abort', async () => {
    const session = open({}, conversation(), deaf);
    const stream = await attach(session);
    send(stream, records.slice(0, 1));
    await settle();

    await advance(39_999);
    expect(session.getState().connection).toBe('open');
    await advance(1);
    expect(session.getState()).toMatchObject({
      connection: 'connecting',
      error: { code: 'network', status: 0 },
    });
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=1`]);
  });

  it('ends opening a stream after 40 s even when fetch ignores the abort', async () => {
    const session = open({}, conversation(), deaf);
    session.start();
    await settle();
    server.take('GET', `${STREAM}?after=0`);

    await advance(40_000);
    expect(session.getState().connection).toBe('connecting');
    await advance(1000);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });
});

describe('a loop that was stopped', () => {
  it('stays failed when a stream that fetch did not abort opens late', async () => {
    const deaf: typeof fetch = (input, init) =>
      server.fetch(input, { ...init, signal: null });
    const session = open({}, conversation(), deaf);
    session.start();
    await settle();
    const call = server.take('GET', `${STREAM}?after=0`);
    const read = client.getConversation('c2').catch((error: unknown) => error);
    await settle();
    server
      .take('GET', '/conversations/c2')
      .respond(
        json(200, conversation({ id: 'c2' }), { 'Tack-Kit-Contract': '0.3.0' }),
      );
    await read;
    await settle();
    expect(session.getState().connection).toBe('failed');

    call.stream();
    await settle();

    expect(session.getState()).toMatchObject({
      connection: 'failed',
      error: { code: 'contract_mismatch' },
    });
  });
});

describe('after close', () => {
  const records = log('text-turn');

  it('calls no app callback, not even for a later frame of the same chunk', async () => {
    const seen: number[] = [];
    const session = open({
      onEvent: ({ seq }) => {
        seen.push(seq);
        session.close();
      },
    });
    const stream = await attach(session);
    await settle();
    let published = 0;
    session.timeline.subscribe(() => {
      published += 1;
    });
    let changed = 0;
    session.subscribe(() => {
      changed += 1;
    });
    stream.write(
      'id: 1\ndata: {"type":"X_ONE","timestamp":1}\n\nid: 2\ndata: {"type":"X_TWO","timestamp":2}\n\n',
    );
    await settle();

    expect(seen).toStrictEqual([1]);
    expect(changed).toBe(1);
    expect(session.getState().connection).toBe('closed');
    expect(published).toBe(0);
  });

  it('calls no app callback for a later record of the same page', async () => {
    const seen: number[] = [];
    const session = open({
      transport: 'poll',
      onEvent: ({ seq }) => {
        seen.push(seq);
        session.close();
      },
    });
    session.start();
    await settle();
    server.take('GET', `${EVENTS}?after=0&limit=500`).respond(
      page([
        { seq: 1, event: { type: 'X_ONE', timestamp: 1 } },
        { seq: 2, event: { type: 'X_TWO', timestamp: 2 } },
      ]),
    );
    await settle();

    expect(seen).toStrictEqual([1]);
  });

  it('publishes no timeline that was waiting for its scheduler', async () => {
    const flushes: (() => void)[] = [];
    const session = open({ schedule: (flush) => flushes.push(flush) });
    const stream = await attach(session);
    let published = 0;
    session.timeline.subscribe(() => {
      published += 1;
    });
    send(stream, records.slice(0, 2));
    await settle();
    const shown = session.timeline.getSnapshot();

    session.close();
    for (const flush of flushes) flush();

    expect(published).toBe(0);
    expect(session.timeline.getSnapshot()).toBe(shown);
  });

  it('applies no frame that a fetch ignoring the abort still delivers', async () => {
    const deaf: typeof fetch = (input, init) =>
      server.fetch(input, { ...init, signal: null });
    const session = open({}, conversation(), deaf);
    const stream = await attach(session);
    send(stream, records.slice(0, 1));
    await settle();

    session.close();
    stream.write(
      'id: 2\ndata: {"type":"X_TWO","timestamp":2}\n\nid: 3\ndata: {"type":"X_THREE","timestamp":3}\n\n',
    );
    await settle();

    expect(events).toStrictEqual([]);
    expect(errors).toStrictEqual([]);
  });

  const ANSWER = '/conversations/c1/cards/card1/answer';
  it.each([
    [
      'sendText',
      TURNS,
      (session: ConversationSession): Promise<unknown> =>
        session.sendText('Hi'),
    ],
    [
      'sendIntent',
      '/conversations/c1/intents',
      (session: ConversationSession): Promise<unknown> =>
        session.sendIntent('summarize_page'),
    ],
    [
      'answerCard',
      ANSWER,
      (session: ConversationSession): Promise<unknown> =>
        session.answerCard('card1', 'yes'),
    ],
  ])(
    '%s in flight still settles with the server answer',
    async (_name, path, act) => {
      const session = open();
      const stream = await attach(session);
      const sent = act(session);
      await settle();
      const call = server.take('POST', path);

      session.close();
      const closed = session.getState();
      let changed = 0;
      session.subscribe(() => {
        changed += 1;
      });
      call.respond(accepted('t1'));

      expect(call.signal?.aborted ?? false).toBe(false);
      expect(await sent).toMatchObject({ turnId: 't1' });
      send(stream, records.slice(0, 1));
      await settle();
      expect(session.getState()).toBe(closed);
      expect(changed).toBe(0);
    },
  );

  it('calls no app callback for the early record once a gap fill closed the session', async () => {
    const seen: number[] = [];
    const session = open({
      onEvent: ({ seq }) => {
        seen.push(seq);
        if (seq === 2) session.close();
      },
    });
    const stream = await attach(session);
    stream.write(
      'id: 1\ndata: {"type":"X_ONE","timestamp":1}\n\nid: 3\ndata: {"type":"X_THREE","timestamp":3}\n\n',
    );
    await settle();
    server.take('GET', `${EVENTS}?after=1&limit=500`).respond(
      page([{ seq: 2, event: { type: 'X_TWO', timestamp: 2 } }], {
        lastSeq: 3,
      }),
    );
    await settle();

    expect(session.getState().connection).toBe('closed');
    expect(seen).toStrictEqual([1, 2]);
  });

  it('calls no app callback for a record whose report closed the session', async () => {
    const seen: number[] = [];
    const session = open({
      onError: () => {
        session.close();
      },
      onEvent: ({ seq }) => seen.push(seq),
    });
    const stream = await attach(session);
    // Leaves the assistant message open.
    send(stream, records.slice(0, 5));
    await settle();
    stream.record(6, {
      type: 'CUSTOM',
      timestamp: 9,
      name: 'app.ping',
      value: {},
    });
    await settle();

    expect(session.getState().connection).toBe('closed');
    expect(seen).toStrictEqual([]);
  });

  it.each([
    [
      'sendText',
      (session: ConversationSession): Promise<unknown> =>
        session.sendText('Hi'),
    ],
    [
      'sendIntent',
      (session: ConversationSession): Promise<unknown> =>
        session.sendIntent('summarize_page'),
    ],
    [
      'answerCard',
      (session: ConversationSession): Promise<unknown> =>
        session.answerCard('card1', 'yes'),
    ],
    [
      'retryTurn',
      (session: ConversationSession): Promise<unknown> =>
        session.retryTurn('t1'),
    ],
  ])('%s sends no new turn', async (_name, act) => {
    const session = open();
    const stream = await attach(session);
    send(stream, log('run-error-turn-lost'));
    await settle();
    expect(session.canRetry('t1')).toBe(true);

    session.close();
    const closed = session.getState();
    const sent = act(session).catch((error: unknown) => error);
    await settle();

    expect(server.pending).toStrictEqual([]);
    expect(await sent).toBeInstanceOf(Error);
    expect(await sent).not.toBeInstanceOf(TackKitError);
    expect(session.getState()).toBe(closed);
  });

  it('rejects a turn the server refuses after close with its error and reports nothing', async () => {
    const session = open();
    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    const call = server.take('POST', TURNS);

    session.close();
    const closed = session.getState();
    call.respond(failure(409, 'idempotency_conflict'));

    expect(await sent).toMatchObject({ code: 'idempotency_conflict' });
    expect(await sent).toBeInstanceOf(TackKitError);
    expect(errors).toStrictEqual([]);
    expect(session.getState()).toBe(closed);
  });

  it('sends queued turns now in its own conversation', async () => {
    const session = open();
    const sent = session.sendNow('t3');
    await settle();
    server
      .take('POST', '/conversations/c1/turns/t3/send-now')
      .respond(json(200, { turnId: 't3', status: 'running' }));

    expect(await sent).toStrictEqual({ turnId: 't3', status: 'running' });
  });

  it('lets an archive in flight finish without changing the state', async () => {
    const session = open();
    const archived = session.archive();
    await settle();
    const call = server.take('POST', '/conversations/c1/archive');

    session.close();
    call.respond(json(200, conversation({ archived: true, lastSeq: 2 })));

    expect(await archived).toMatchObject({ archived: true });
    expect(session.getState()).toMatchObject({
      connection: 'closed',
      archived: false,
    });
  });
});

describe('a refusal with Retry-After', () => {
  it('is never followed by a reconnect sooner than 1 s', async () => {
    const session = open();
    session.start();
    await settle();
    server
      .take('GET', `${STREAM}?after=0`)
      .respond(failure(429, 'rate_limited', { 'Retry-After': '0' }));
    await settle();

    expect(server.pending).toStrictEqual([]);
    await advance(999);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
  });

  it.each([
    ['60', 60_000],
    ['0', 1000],
  ])(
    'after a 503 waits for the longer of Retry-After %s and the backoff',
    async (header, delay) => {
      const session = open();
      session.start();
      await settle();
      server
        .take('GET', `${STREAM}?after=0`)
        .respond(failure(503, 'unavailable', { 'Retry-After': header }));

      await advance(delay - 1);
      expect(server.pending).toStrictEqual([]);
      await advance(1);
      expect(server.pending).toStrictEqual([`${STREAM}?after=0`]);
    },
  );

  it('repeats a turn after a 503 no sooner than its Retry-After', async () => {
    const session = open();
    const sent = session.sendText('Hi');
    await settle();
    server
      .take('POST', TURNS)
      .respond(failure(503, 'unavailable', { 'Retry-After': '5' }));

    await advance(4999);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    server.take('POST', TURNS).respond(accepted('t1'));
    expect(await sent).toMatchObject({ turnId: 't1' });
  });

  it('rejects a turn at once when a 503 asks for more than 10 s', async () => {
    const session = open();
    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server
      .take('POST', TURNS)
      .respond(failure(503, 'unavailable', { 'Retry-After': '11' }));
    let settled = false;
    void sent.then(() => {
      settled = true;
    });
    await settle();

    expect(settled).toBe(true);
    expect(await sent).toMatchObject({
      code: 'unavailable',
      retryAfterMs: 11_000,
    });
    expect(session.getState().sentTurns).toStrictEqual([]);
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });

  it('does not repeat a turn whose 5xx error says it is not retryable', async () => {
    const session = open();

    const sent = session.sendText('Hi').catch((error: unknown) => error);
    await settle();
    server.take('POST', TURNS).respond(
      json(503, {
        code: 'unavailable',
        message: 'Down for good.',
        retryable: false,
      }),
    );

    expect(await sent).toMatchObject({ code: 'unavailable', retryable: false });
    await advance(60_000);
    expect(server.pending).toStrictEqual([]);
  });

  it.each([
    [503, 'unavailable'],
    [429, 'rate_limited'],
  ])(
    'stops reconnecting when a %d on the stream says it is not retryable',
    async (status, code) => {
      const session = open();
      session.start();
      await settle();
      server.take('GET', `${STREAM}?after=0`).respond(
        json(status, {
          code,
          message: 'Down for good.',
          retryable: false,
        }),
      );
      await settle();

      expect(session.getState()).toMatchObject({
        connection: 'failed',
        error: { code, retryable: false },
      });
      expect(errors).toMatchObject([{ code }]);
      await advance(60_000);
      expect(server.pending).toStrictEqual([]);
    },
  );

  it('repeats a turn whose 5xx error has a code of its own and no retryable', async () => {
    const session = open();

    const sent = session.sendText('Hi');
    await settle();
    const first = server.take('POST', TURNS);
    first.respond(json(503, { code: 'acme_busy', message: 'Busy.' }));
    await advance(1000);
    const second = server.take('POST', TURNS);
    second.respond(accepted('t1'));

    await sent;
    expect(second.body).toStrictEqual(first.body);
  });
});

describe('small state rules', () => {
  it('reads the archive as soon as a poll in flight returns after archive()', async () => {
    const session = open({ transport: 'poll' });
    session.start();
    await settle();
    const poll = server.take('GET', `${EVENTS}?after=0&limit=500`);

    const archived = session.archive();
    await settle();
    server
      .take('POST', '/conversations/c1/archive')
      .respond(json(200, conversation({ archived: true, lastSeq: 3 })));
    await archived;
    poll.respond(page([]));
    await settle();

    expect(server.pending).toStrictEqual([`${EVENTS}?after=0&limit=500`]);
  });

  it('waits the full poll interval after a poll that a send made before start', async () => {
    const session = open({ transport: 'poll' });
    const sent = session.sendText('Hi');
    await settle();
    server.take('POST', TURNS).respond(accepted('t1'));
    await sent;

    session.start();
    await settle();
    server.take('GET', `${EVENTS}?after=0&limit=500`).respond(page([]));
    await settle();

    await advance(1499);
    expect(server.pending).toStrictEqual([]);
    await advance(1);
    expect(server.pending).toStrictEqual([`${EVENTS}?after=0&limit=500`]);
  });

  it('frees a card accepted while following once the session fails', async () => {
    const session = open();
    const stream = await attach(session);
    send(stream, log('card-open-answered').slice(0, 9));
    await settle();
    const answered = session.answerCard('card1', 'yes');
    await settle();
    server
      .take('POST', '/conversations/c1/cards/card1/answer')
      .respond(accepted('t2'));
    await answered;
    expect(session.getState().answeringCards).toStrictEqual(['card1']);

    stream.close();
    await advance(1000);
    server.take('GET', `${STREAM}?after=9`).respond(failure(403, 'forbidden'));
    await settle();

    expect(session.getState()).toMatchObject({
      connection: 'failed',
      answeringCards: [],
    });
  });

  it('keeps a card busy while its answer is on its way when the session fails', async () => {
    const session = open();
    session.start();
    await settle();
    const answered = session.answerCard('card1', 'yes');
    await settle();
    server.take('GET', `${STREAM}?after=0`).respond(failure(403, 'forbidden'));
    await settle();

    expect(session.getState()).toMatchObject({
      connection: 'failed',
      answeringCards: ['card1'],
    });
    server
      .take('POST', '/conversations/c1/cards/card1/answer')
      .respond(accepted('t2'));
    await answered;
    expect(session.getState().answeringCards).toStrictEqual([]);
  });

  it('canRetry notifies no timeline listener', async () => {
    const flushes: (() => void)[] = [];
    const session = open({ schedule: (flush) => flushes.push(flush) });
    const stream = await attach(session);
    let published = 0;
    session.timeline.subscribe(() => {
      published += 1;
    });
    send(stream, log('run-error-turn-lost'));
    await settle();

    session.canRetry('t1');

    expect(published).toBe(0);
  });

  it.each([
    ['not started', (): void => undefined],
    [
      'failed',
      (): void => {
        server
          .take('GET', `${STREAM}?after=0`)
          .respond(failure(401, 'unauthorized'));
      },
    ],
  ])(
    'frees an answered card on a session that is %s',
    async (_name, prepare) => {
      const session = open();
      if (_name === 'failed') {
        session.start();
        await settle();
        prepare();
        await settle();
        expect(session.getState().connection).toBe('failed');
      }

      const answered = session.answerCard('card1', 'yes');
      await settle();
      server
        .take('POST', '/conversations/c1/cards/card1/answer')
        .respond(accepted('t2'));
      await answered;

      expect(session.getState().answeringCards).toStrictEqual([]);
    },
  );
});

describe('a session that starts from the tail', () => {
  // Run starts at 1, 11 and 19, all of them clean starts (CONTRACT.md §7.6).
  const records = log('send-now-ahead-of-server-run');
  const TAIL = '/conversations/c1/tail';
  const tail = (
    from: number,
    events: readonly LogRecord[],
    over: { hasMore?: boolean; lastSeq?: number; archived?: boolean } = {},
  ): Response =>
    json(200, {
      from,
      events,
      hasMore: false,
      lastSeq: records.length,
      archived: false,
      ...over,
    });

  it('reads the last turns, then follows the log from them', async () => {
    const session = open({ initialTurns: 20 }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=20&limit=500`)
      .respond(tail(11, records.slice(10)));
    await settle();

    const timeline = session.timeline.getSnapshot();
    expect(timeline.after).toBe(10);
    expect(timeline.cursor).toBe(21);
    expect(
      timeline.items.map((item) => item.kind === 'message' && item.id),
    ).toStrictEqual(['u2', 'a2']);
    expect(session.getState().replayedTo).toBe(21);
    expect(server.pending).toStrictEqual([`${STREAM}?after=21`]);
    session.close();
  });

  it('reads the rest of a full tail page before it shows any of it', async () => {
    const session = open({ initialTurns: 2 }, 'c1');
    const published: number[] = [];
    session.timeline.subscribe(() => {
      published.push(session.timeline.getSnapshot().cursor);
    });
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=2&limit=500`)
      .respond(tail(11, records.slice(10, 13), { hasMore: true }));
    await settle();
    expect(session.timeline.getSnapshot().cursor).toBe(0);
    server
      .take('GET', `${EVENTS}?after=13&before=22&limit=500`)
      .respond(page(records.slice(13), { lastSeq: 21 }));
    await settle();

    // Only the empty start of the reset shows before the whole tail.
    expect(published).toStrictEqual([10, 21]);
    expect(server.pending).toStrictEqual([`${STREAM}?after=21`]);
    session.close();
  });

  it('puts the earlier turns in front, as a reader of the whole log draws them', async () => {
    const session = open({ initialTurns: 1 }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(19, records.slice(18)));
    await settle();
    expect(events).toHaveLength(1);
    const stream = server.take('GET', `${STREAM}?after=21`).stream();

    const first = session.loadEarlier();
    const again = session.loadEarlier();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&before=19&limit=500`)
      .respond(tail(11, records.slice(10, 18)));
    await settle();
    expect(session.timeline.getSnapshot().after).toBe(10);
    void session.loadEarlier();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&before=11&limit=500`)
      .respond(tail(1, records.slice(0, 10)));
    await Promise.all([first, again]);
    await settle();

    expect(view(session.timeline.getSnapshot())).toStrictEqual(
      expectedTimeline('send-now-ahead-of-server-run'),
    );
    expect(session.timeline.getSnapshot().after).toBe(0);
    // The app saw the tail's event; earlier records are not passed again.
    expect(events).toHaveLength(1);
    await session.loadEarlier();
    expect(server.pending).toStrictEqual([]);
    stream.close();
    session.close();
  });

  it('drops an earlier piece that a reset made stale', async () => {
    const session = open({ initialTurns: 1 }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(19, records.slice(18)));
    await settle();
    const opening = server.take('GET', `${STREAM}?after=21`);
    const earlier = session.loadEarlier();
    await settle();
    const piece = server.take('GET', `${TAIL}?turns=1&before=19&limit=500`);
    opening.respond(json(409, { code: 'cursor_ahead', message: 'Ahead.' }));
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(19, records.slice(18)));
    await settle();
    piece.respond(tail(11, records.slice(10, 18)));
    await earlier;

    expect(session.timeline.getSnapshot().after).toBe(18);
    session.close();
  });

  it('reads an empty log once, not again on each poll', async () => {
    const session = open({ initialTurns: 1, transport: 'poll' }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(1, [], { lastSeq: 0 }));
    await settle();
    const poll = server.take('GET', `${EVENTS}?after=0&limit=500`);

    await advance(40_000);
    expect(poll.signal?.aborted).toBe(true);
    await advance(1000);
    expect(server.pending).toStrictEqual([`${EVENTS}?after=0&limit=500`]);
    session.close();
  });

  it.each([
    [0, 1],
    [1.5, 1],
    [Number.NaN, 20],
    [1e20, Number.MAX_SAFE_INTEGER],
  ])(
    'asks for a whole number of runs when initialTurns is %s',
    async (given, sent) => {
      const session = open({ initialTurns: given }, 'c1');
      session.start();
      await settle();

      expect(server.pending).toStrictEqual([
        `${TAIL}?turns=${String(sent)}&limit=500`,
      ]);
      session.close();
    },
  );

  it('resolves loadEarlier without a change when the session closes', async () => {
    const session = open({ initialTurns: 1 }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(19, records.slice(18)));
    await settle();
    const earlier = session.loadEarlier();
    await settle();
    expect(server.pending).toContain(`${TAIL}?turns=1&before=19&limit=500`);

    session.close();

    await expect(earlier).resolves.toBeUndefined();
    expect(session.timeline.getSnapshot().after).toBe(18);
  });

  it('passes on a failed earlier read while the session stays open', async () => {
    const session = open({ initialTurns: 1 }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(19, records.slice(18)));
    await settle();
    const stream = server.take('GET', `${STREAM}?after=21`).stream();
    const earlier = session.loadEarlier();
    await settle();

    server
      .take('GET', `${TAIL}?turns=1&before=19&limit=500`)
      .respond(json(500, { code: 'internal', message: 'No.' }));

    await expect(earlier).rejects.toMatchObject({ code: 'internal' });
    stream.close();
    session.close();
  });

  it('reads the tail with polling too', async () => {
    const session = open({ initialTurns: 1, transport: 'poll' }, 'c1');
    session.start();
    await settle();
    server
      .take('GET', `${TAIL}?turns=1&limit=500`)
      .respond(tail(19, records.slice(18)));
    await settle();

    expect(server.pending).toStrictEqual([`${EVENTS}?after=21&limit=500`]);
    session.close();
  });
});
