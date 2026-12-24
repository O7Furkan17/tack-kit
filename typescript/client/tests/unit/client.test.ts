import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { TackKitError, createChatClient } from '../../src/index.js';
import { parseRetryAfter } from '../../src/transport.js';
import { FakeServer, failure, json, settle } from '../support/fake-server.js';

// Lets a test play a later client.
const own = vi.hoisted(() => ({ version: '0.1.0' }));
vi.mock('@tack-kit/core', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@tack-kit/core')>()),
  get CONTRACT_VERSION() {
    return own.version;
  },
}));

const conversation = {
  id: 'c1',
  scope: 'help',
  archived: false,
  lastSeq: 0,
  createdAt: 1,
  lastActiveAt: 1,
};

const limits = {
  bodyMaxBytes: 65_536,
  textMaxChars: 4000,
  jsonMaxBytes: 16_384,
  jsonMaxDepth: 32,
  queuedTurnsMax: 5,
  eventsPageMax: 500,
  conversationsPageMax: 100,
  turnMaxSeconds: 7200,
  turnDefaultSeconds: 600,
  streamMaxSeconds: 300,
};

function healthWith(body: Record<string, unknown>): Response {
  return json(200, { status: 'ok', contract: '0.1.0', limits, ...body });
}

async function rejection(promise: Promise<unknown>): Promise<TackKitError> {
  const error = await promise.then(
    () => undefined,
    (reason: unknown) => reason,
  );
  expect(error).toBeInstanceOf(TackKitError);
  return error as TackKitError;
}

let server: FakeServer;

beforeEach(() => {
  server = new FakeServer();
});

afterEach(() => {
  vi.useRealTimers();
  own.version = '0.1.0';
});

describe('requests', () => {
  it('carry the token, the contract version and a JSON body', async () => {
    const client = createChatClient({
      baseUrl: `${server.baseUrl}/`,
      fetch: server.fetch,
      getToken: () => 'secret',
    });

    const sent = client.submitTurn('c1', { clientTurnId: 'k1', text: 'Hi' });
    await settle();
    const call = server.take('POST', '/conversations/c1/turns');
    call.respond(json(202, { turnId: 't1', status: 'running', created: true }));

    expect(call.headers.get('Authorization')).toBe('Bearer secret');
    expect(call.headers.get('Tack-Kit-Contract')).toBe('0.1.0');
    expect(call.headers.get('Content-Type')).toBe('application/json');
    expect(call.body).toStrictEqual({ clientTurnId: 'k1', text: 'Hi' });
    expect(await sent).toStrictEqual({
      turnId: 't1',
      status: 'running',
      created: true,
    });
  });

  it('put ids in the path and leave unset query parameters out', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    void client.answerCard('c-1', 'm_2', { clientTurnId: 'k1', action: 'ok' });
    void client.listConversations({ scope: 'page:42', archived: true });
    void client.getEvents('c1', { after: 7 });
    void client.getEvents('c1', { after: 7, before: 12 });
    void client.getTail('c1');
    void client.getTail('c1', { turns: 3, before: 40, limit: 50 });
    await settle();

    expect(server.pending).toStrictEqual([
      '/conversations/c-1/cards/m_2/answer',
      '/conversations?scope=page%3A42&archived=true',
      '/conversations/c1/events?after=7',
      '/conversations/c1/events?after=7&before=12',
      '/conversations/c1/tail',
      '/conversations/c1/tail?turns=3&before=40&limit=50',
    ]);
    expect(
      server.take('POST', server.pending[0] ?? '').headers.has('Authorization'),
    ).toBe(false);
  });

  it('send nothing for an id no server mints and reject with its 404', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });
    const longest = 'a'.repeat(128);
    const answer = { clientTurnId: 'k1', action: 'ok' };

    // `current` names a route of its own (CONTRACT.md §2.3).
    for (const id of ['..', '.', '', 'a/b', 'c1\n', `${longest}a`, 'current']) {
      for (const refused of [
        client.getConversation(id),
        client.archiveConversation(id),
        client.submitTurn(id, { clientTurnId: 'k1', text: 'Hi' }),
        client.submitIntent(id, { clientTurnId: 'k1', intent: 'go' }),
        client.answerCard(id, 'm1', answer),
        client.cancelTurn(id, 't1'),
        client.sendNow(id, 't1'),
        client.getEvents(id),
        client.getTail(id),
        client.openStream(id, 0),
      ]) {
        expect(await rejection(refused)).toMatchObject({
          code: 'conversation_not_found',
          status: 404,
          retryable: false,
        });
      }
    }
    expect(await rejection(client.cancelTurn('c1', '..'))).toMatchObject({
      code: 'turn_not_found',
      status: 404,
    });
    expect(
      await rejection(client.answerCard('c1', '..', answer)),
    ).toMatchObject({ code: 'card_not_found', status: 404 });
    expect(server.sent).toStrictEqual([]);

    // Only a conversation id is ever `current`.
    void client.cancelTurn(longest, 'current');
    await settle();
    expect(server.pending).toStrictEqual([
      `/conversations/${longest}/turns/current/cancel`,
    ]);
  });

  it('send queued turns now through the send-now route', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const sent = client.sendNow('c1', 't3');
    await settle();
    const request = server.take('POST', '/conversations/c1/turns/t3/send-now');
    expect(request.body).toStrictEqual({});
    request.respond(json(200, { turnId: 't3', status: 'queued' }));

    expect(await sent).toStrictEqual({ turnId: 't3', status: 'queued' });
  });

  it('read an unknown turn status as running', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const cancelled = client.cancelTurn('c1', 't1');
    await settle();
    server
      .take('POST', '/conversations/c1/turns/t1/cancel')
      .respond(json(200, { turnId: 't1', status: 'paused' }));

    expect(await cancelled).toStrictEqual({ turnId: 't1', status: 'running' });
  });
});

describe('errors', () => {
  it('carry the error body, the status and the default retryable', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const full = client.submitTurn('c1', { clientTurnId: 'k1', text: 'Hi' });
    const gone = client.getConversation('c9');
    const explicit = client.getConversation('c8');
    await settle();
    server
      .take('POST', '/conversations/c1/turns')
      .respond(failure(429, 'turn_queue_full', { 'Retry-After': '7' }));
    server
      .take('GET', '/conversations/c9')
      .respond(failure(404, 'conversation_not_found'));
    server
      .take('GET', '/conversations/c8')
      .respond(
        json(404, { code: 'app_gone', message: 'Gone.', retryable: true }),
      );

    expect(await rejection(full)).toMatchObject({
      code: 'turn_queue_full',
      message: 'Refused: turn_queue_full.',
      status: 429,
      retryable: true,
      retryAfterMs: 7000,
    });
    expect(await rejection(gone)).toMatchObject({
      code: 'conversation_not_found',
      status: 404,
      retryable: false,
    });
    expect(await rejection(explicit)).toMatchObject({
      code: 'app_gone',
      retryable: true,
    });
  });

  it.each([
    [503, true],
    [500, true],
    [408, true],
    [429, true],
    [404, false],
    [409, false],
  ])(
    'take the default retryable of an unlisted code from status %i',
    async (status, retryable) => {
      const client = createChatClient({
        baseUrl: server.baseUrl,
        fetch: server.fetch,
      });

      const answer = client.getConversation('c1');
      await settle();
      server
        .take('GET', '/conversations/c1')
        .respond(json(status, { code: 'acme_busy', message: 'Busy.' }));

      expect(await rejection(answer)).toMatchObject({
        code: 'acme_busy',
        status,
        retryable,
      });
    },
  );

  it('are network errors when the server is unreachable or does not answer JSON', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const dropped = client.getConversation('c1');
    const proxy = client.getConversation('c2');
    const page = client.getConversation('c3');
    const missing = client.getConversation('c4');
    await settle();
    server.take('GET', '/conversations/c1').fail();
    server
      .take('GET', '/conversations/c2')
      .respond(new Response('<html>Bad gateway</html>', { status: 502 }));
    server.take('GET', '/conversations/c3').respond(
      new Response('<html></html>', {
        status: 200,
        headers: { 'Tack-Kit-Contract': '0.1.0' },
      }),
    );
    server
      .take('GET', '/conversations/c4')
      .respond(new Response('<html>Not found</html>', { status: 404 }));

    for (const failed of [dropped, page]) {
      expect(await rejection(failed)).toMatchObject({
        code: 'network',
        status: 0,
        retryable: true,
      });
    }
    expect(await rejection(proxy)).toMatchObject({
      code: 'network',
      status: 502,
      retryable: true,
    });
    expect(await rejection(missing)).toMatchObject({
      code: 'network',
      status: 404,
      retryable: false,
    });
  });

  it('read Retry-After as seconds or as a date', () => {
    const now = Date.parse('2026-11-26T10:00:00Z');

    expect(parseRetryAfter('120', now)).toBe(120_000);
    expect(parseRetryAfter('Thu, 26 Nov 2026 10:00:30 GMT', now)).toBe(30_000);
    expect(parseRetryAfter('Thu, 26 Nov 2026 09:00:00 GMT', now)).toBe(0);
    // A leap second.
    expect(parseRetryAfter('Thu, 26 Nov 2026 10:00:60 GMT', now)).toBe(60_000);
    expect(parseRetryAfter('soon', now)).toBeUndefined();
    expect(parseRetryAfter('1.5', now)).toBeUndefined();
    expect(parseRetryAfter(null, now)).toBeUndefined();
  });

  it('read Retry-After in the two obsolete HTTP-date forms as GMT', () => {
    const now = Date.parse('2026-11-26T10:00:00Z');

    expect(parseRetryAfter('Thursday, 26-Nov-26 10:00:30 GMT', now)).toBe(
      30_000,
    );
    expect(parseRetryAfter('Thu Nov 26 10:00:30 2026', now)).toBe(30_000);
    expect(parseRetryAfter('Tue Dec  1 10:00:00 2026', now)).toBe(
      5 * 86_400_000,
    );
    // More than 50 years ahead means the century before.
    expect(parseRetryAfter('Sunday, 06-Nov-94 08:49:37 GMT', now)).toBe(0);
  });

  it.each([
    'abc 2030',
    'Retry 5',
    'Dec 2026',
    'Soon 1',
    'Thu, 26 Nov 2026 10:00:30',
    'Thu, 31 Feb 2026 10:00:30 GMT',
    'Thu, 26 Nov 2026 25:00:30 GMT',
    'Thu, 26 Nov 2026 10:60:30 GMT',
  ])('ignore a Retry-After of %j, which is no HTTP-date', (value) => {
    expect(
      parseRetryAfter(value, Date.parse('2026-11-26T10:00:00Z')),
    ).toBeUndefined();
  });
});

describe('a 401 answer', () => {
  it('is retried once with a refreshed token', async () => {
    const getToken = vi.fn(({ refresh }: { refresh: boolean }) =>
      refresh ? 'new' : 'old',
    );
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken,
    });

    const read = client.getConversation('c1');
    await settle();
    const first = server.take('GET', '/conversations/c1');
    first.respond(failure(401, 'unauthorized'));
    await settle();
    const second = server.take('GET', '/conversations/c1');
    second.respond(json(200, conversation));

    expect(first.headers.get('Authorization')).toBe('Bearer old');
    expect(second.headers.get('Authorization')).toBe('Bearer new');
    expect(await read).toMatchObject({ id: 'c1' });
  });

  it('is an error when the refreshed token is refused too', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken: () => 'old',
    });

    const read = client.getConversation('c1');
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(failure(401, 'unauthorized'));
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(failure(401, 'unauthorized'));

    expect(await rejection(read)).toMatchObject({
      code: 'unauthorized',
      status: 401,
    });
    expect(server.pending).toStrictEqual([]);
  });

  it('is not retried once another response has stopped the client', async () => {
    const getToken = vi.fn(() => 'old');
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken,
    });

    const first = client.getConversation('c1');
    const second = client.getConversation('c1');
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation, { 'Tack-Kit-Contract': '0.2.0' }));
    expect(await rejection(first)).toMatchObject({ code: 'contract_mismatch' });
    server
      .take('GET', '/conversations/c1')
      .respond(failure(401, 'unauthorized'));

    expect(await rejection(second)).toMatchObject({
      code: 'contract_mismatch',
    });
    expect(getToken).not.toHaveBeenCalledWith({ refresh: true });
    expect(server.pending).toStrictEqual([]);
  });
});

describe('a token provider that fails', () => {
  it('makes the request fail as unauthorized, without sending it', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken: () => Promise.reject(new Error('The login expired.')),
    });

    expect(await rejection(client.getConversation('c1'))).toMatchObject({
      code: 'unauthorized',
      status: 401,
      retryable: false,
    });
    expect(server.pending).toStrictEqual([]);
  });
});

describe('the contract version', () => {
  it('stops the client when a response names an incompatible one', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const first = client.getConversation('c1');
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation, { 'Tack-Kit-Contract': '0.2.0' }));
    expect(await rejection(first)).toMatchObject({
      code: 'contract_mismatch',
      status: 0,
      retryable: false,
    });

    const second = client.submitTurn('c1', { clientTurnId: 'k1', text: 'Hi' });
    expect(await rejection(second)).toMatchObject({
      code: 'contract_mismatch',
    });
    expect(server.pending).toStrictEqual([]);
  });

  it('sends nothing once it stopped while the token provider ran', async () => {
    let release: (token: string) => void = () => undefined;
    const getToken = vi
      .fn<() => string | Promise<string>>()
      .mockReturnValueOnce('first')
      .mockReturnValueOnce(
        new Promise((resolve) => {
          release = resolve;
        }),
      );
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken,
    });

    const first = client.getConversation('c1');
    await settle();
    const second = client.getConversation('c2');
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation, { 'Tack-Kit-Contract': '0.2.0' }));
    expect(await rejection(first)).toMatchObject({ code: 'contract_mismatch' });
    release('second');

    expect(await rejection(second)).toMatchObject({
      code: 'contract_mismatch',
    });
    expect(server.pending).toStrictEqual([]);
  });

  it('accepts a higher patch silently', async () => {
    const onWarning = vi.fn();
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      onWarning,
    });

    const read = client.getConversation('c1');
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation, { 'Tack-Kit-Contract': '0.1.7' }));

    expect(await read).toMatchObject({ id: 'c1' });
    expect(client.contractVersion).toBe('0.1.7');
    expect(onWarning).not.toHaveBeenCalled();
  });

  it('warns once when responses carry no usable version, and goes on', async () => {
    const onWarning = vi.fn();
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      onWarning,
    });
    const bare = (version?: string): Response =>
      new Response(JSON.stringify(conversation), {
        status: 200,
        headers: version === undefined ? {} : { 'Tack-Kit-Contract': version },
      });

    const reads = [
      client.getConversation('c1'),
      client.getConversation('c1'),
      client.getConversation('c1'),
    ];
    await settle();
    server.take('GET', '/conversations/c1').respond(bare());
    server.take('GET', '/conversations/c1').respond(bare('latest'));
    server.take('GET', '/conversations/c1').respond(bare());

    expect(await Promise.all(reads)).toHaveLength(3);
    expect(onWarning).toHaveBeenCalledTimes(1);
    expect(client.contractVersion).toBeUndefined();
  });

  it('is taken from /health, which is read once and without credentials', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken: () => 'secret',
    });

    const first = client.health();
    const second = client.health();
    await settle();
    const call = server.take('GET', '/health');
    call.respond(
      json(
        200,
        {
          status: 'ok',
          contract: '0.2.0',
          contracts: ['0.2.0', '0.1.3'],
          limits,
        },
        { 'Tack-Kit-Contract': '0.2.0' },
      ),
    );

    expect(await first).toMatchObject({ contract: '0.2.0' });
    expect(await second).toMatchObject({ contract: '0.2.0' });
    expect(call.headers.has('Authorization')).toBe(false);
    expect(client.contractVersion).toBe('0.1.3');
    expect(client.limits).toStrictEqual(limits);
    expect(server.pending).toStrictEqual([]);
  });

  it('stops the client when /health serves no compatible version', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const health = client.health();
    await settle();
    server
      .take('GET', '/health')
      .respond(json(200, { status: 'ok', contract: '1.0.0', limits: {} }));

    expect(await rejection(health)).toMatchObject({
      code: 'contract_mismatch',
    });
    expect(await rejection(client.getConversation('c1'))).toMatchObject({
      code: 'contract_mismatch',
    });
    expect(server.pending).toStrictEqual([]);
  });
});

describe('/health', () => {
  it('is read from healthUrl as given, never joined to the base URL', async () => {
    const urls: string[] = [];
    const recording: typeof fetch = (input) => {
      urls.push(input as string);
      return Promise.resolve(healthWith({}));
    };

    await createChatClient({
      baseUrl: 'https://chat.test/api',
      healthUrl: '/health',
      fetch: recording,
    }).health();
    await createChatClient({
      baseUrl: 'https://chat.test/api/',
      fetch: recording,
    }).health();

    expect(urls).toStrictEqual(['/health', 'https://chat.test/api/health']);
  });

  it('rejects an unhealthy 503 as retryable and reads again next time', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    // No `retryable`: the default of §9.2 applies.
    const first = client.health();
    await settle();
    server.take('GET', '/health').respond(
      json(503, {
        code: 'unavailable',
        message: 'The service is not available.',
      }),
    );

    expect(await rejection(first)).toMatchObject({
      code: 'unavailable',
      status: 503,
      retryable: true,
    });
    const second = client.health();
    await settle();
    server.take('GET', '/health').respond(healthWith({}));
    expect(await second).toMatchObject({ contract: '0.1.0' });
  });

  it('negotiates the highest compatible version it lists', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const read = client.getConversation('c1');
    await settle();
    server.take('GET', '/conversations/c1').respond(json(200, conversation));
    await read;
    const health = client.health();
    await settle();
    server.take('GET', '/health').respond(
      healthWith({
        contract: '0.1.1',
        contracts: ['0.1.1', '0.1.4', '0.1.2'],
      }),
    );
    await health;

    expect(client.contractVersion).toBe('0.1.4');
  });

  it('keeps its choice when a later response names another patch', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });
    server.answerHealth = false;

    const health = client.health();
    await settle();
    server
      .take('GET', '/health')
      .respond(healthWith({ contract: '0.1.4', contracts: ['0.1.4'] }));
    await health;
    const read = client.getConversation('c1');
    await settle();
    server.take('GET', '/conversations/c1').respond(json(200, conversation));
    await read;

    expect(client.contractVersion).toBe('0.1.4');
  });

  it('lets a response header name the version when it lists no version string', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      onWarning: () => undefined,
    });

    const health = client.health();
    await settle();
    server
      .take('GET', '/health')
      .respond(healthWith({ contract: 'latest', contracts: ['next'] }));
    await health;
    expect(client.contractVersion).toBeUndefined();
    const read = client.getConversation('c1');
    await settle();
    server
      .take('GET', '/conversations/c1')
      .respond(json(200, conversation, { 'Tack-Kit-Contract': '0.1.2' }));
    await read;

    expect(client.contractVersion).toBe('0.1.2');
  });

  it('compares versions numerically', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: () =>
        Promise.resolve(healthWith({ contracts: ['0.1.9', '0.1.10'] })),
    });

    await client.health();

    expect(client.contractVersion).toBe('0.1.10');
  });

  it("prefers the client's MAJOR.MINOR, which the server answers in", async () => {
    own.version = '1.2.5';
    const negotiated = async (contracts: string[]): Promise<unknown> => {
      const client = createChatClient({
        baseUrl: server.baseUrl,
        fetch: () =>
          Promise.resolve(healthWith({ contract: contracts[0], contracts })),
      });
      await client.health();
      return client.contractVersion;
    };

    expect(await negotiated(['1.3.0', '1.2.1', '1.2.0'])).toBe('1.2.1');
    expect(await negotiated(['1.1.4', '1.3.0', '2.0.0'])).toBe('1.3.0');
  });

  it('warns once and goes on when it lists no version string at all', async () => {
    server.answerHealth = false;
    const onWarning = vi.fn();
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      onWarning,
    });

    const health = client.health();
    await settle();
    server
      .take('GET', '/health')
      .respond(healthWith({ contract: 'latest', contracts: ['next'] }));
    await health;
    const read = client.getConversation('c1');
    await settle();
    server.take('GET', '/conversations/c1').respond(json(200, conversation));

    expect(await read).toMatchObject({ id: 'c1' });
    expect(onWarning).toHaveBeenCalledTimes(1);
  });

  it('stops the client when the only versions it lists are unusable or incompatible', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const health = client.health();
    await settle();
    server
      .take('GET', '/health')
      .respond(
        healthWith({ contract: 'latest', contracts: ['latest', '1.0.0'] }),
      );

    expect(await rejection(health)).toMatchObject({
      code: 'contract_mismatch',
    });
  });

  it('gives limits only when every required one is a positive integer', async () => {
    const read = async (value: unknown): Promise<unknown> => {
      const client = createChatClient({
        baseUrl: server.baseUrl,
        fetch: () => Promise.resolve(healthWith({ limits: value })),
      });
      await client.health();
      return client.limits;
    };

    for (const unusable of [
      {},
      [],
      0,
      { ...limits, eventsPageMax: 0 },
      { ...limits, eventsPageMax: 2.5 },
      { ...limits, eventsPageMax: '500' },
      { ...limits, eventsPageMax: 2 ** 53 },
      { ...limits, textMaxChars: undefined },
    ]) {
      expect(await read(unusable)).toBeUndefined();
    }
    for (const key of Object.keys(limits)) {
      const rest = Object.fromEntries(
        Object.entries(limits).filter(([other]) => other !== key),
      );
      expect(await read(rest), key).toBeUndefined();
    }
    expect(
      await read({
        ...limits,
        streamsMaxPerCaller: 20,
        activeTurnsMaxPerCaller: 0,
        conversationsCreatePerMinute: 'ten',
        turnRequestMaxSeconds: 0,
        futureLimit: 7,
      }),
    ).toStrictEqual({ ...limits, streamsMaxPerCaller: 20, futureLimit: 7 });
    expect(await read({ ...limits, turnRequestMaxSeconds: 900 })).toStrictEqual(
      { ...limits, turnRequestMaxSeconds: 900 },
    );
  });
});

describe('page limits', () => {
  it('stay within what each route accepts', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    void client.getEvents('c1', { after: 0, limit: 10_000 });
    void client.getEvents('c1', { after: 0, limit: 0 });
    void client.getEvents('c1', { after: 0, limit: 20.5 });
    void client.getEvents('c1', { after: 0, limit: Number.NaN });
    void client.getEvents('c1', { after: 0, limit: 'many' as never });
    void client.listConversations({ limit: 1000 });
    await settle();

    expect(server.pending).toStrictEqual([
      '/conversations/c1/events?after=0&limit=500',
      '/conversations/c1/events?after=0&limit=1',
      '/conversations/c1/events?after=0&limit=20',
      '/conversations/c1/events?after=0&limit=500',
      '/conversations/c1/events?after=0&limit=500',
      '/conversations?limit=100',
    ]);
  });

  it('keep a polling session working when /health names a page size above the route maximum', async () => {
    server.answerHealth = false;
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });
    const health = client.health();
    await settle();
    server
      .take('GET', '/health')
      .respond(healthWith({ limits: { ...limits, eventsPageMax: 10_000 } }));
    await health;

    const session = client.createSession(conversation, { transport: 'poll' });
    session.start();
    await settle();

    expect(server.pending).toStrictEqual([
      '/conversations/c1/tail?turns=20&limit=500',
    ]);
    session.close();
  });
});

describe('openStream', () => {
  it('accepts an event stream whatever the case of its media type', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });
    const answer = (contentType: string): Response =>
      new Response('', {
        status: 200,
        headers: { 'Content-Type': contentType, 'Tack-Kit-Contract': '0.1.0' },
      });

    const upper = client.openStream('c1', 0);
    const plain = client.openStream('c1', 0);
    const other = client.openStream('c1', 0);
    await settle();
    server
      .take('GET', '/conversations/c1/stream?after=0')
      .respond(answer('Text/Event-Stream ; Charset=UTF-8'));
    server
      .take('GET', '/conversations/c1/stream?after=0')
      .respond(answer('text/event-stream'));
    server
      .take('GET', '/conversations/c1/stream?after=0')
      .respond(answer('text/event-streams'));

    expect((await upper).ok).toBe(true);
    expect((await plain).ok).toBe(true);
    expect(await rejection(other)).toMatchObject({ code: 'network' });
  });

  it('rejects a stream response that names no media type', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });

    const opened = client.openStream('c1', 0);
    await settle();
    // A stream body, unlike a string, sets no Content-Type.
    server.take('GET', '/conversations/c1/stream?after=0').respond(
      new Response(new ReadableStream(), {
        status: 200,
        headers: { 'Tack-Kit-Contract': '0.1.0' },
      }),
    );

    expect(await rejection(opened)).toMatchObject({ code: 'network' });
  });
});

describe('getTail', () => {
  it('rejects a page that does not say where it starts', async () => {
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
    });
    const page = { events: [], hasMore: false, lastSeq: 0, archived: false };

    const read = (from: unknown): Promise<unknown> => {
      const answer = client.getTail('c1');
      void settle().then(() => {
        server
          .take('GET', '/conversations/c1/tail')
          .respond(
            json(200, { ...page, ...(from === undefined ? {} : { from }) }),
          );
      });
      return answer;
    };

    expect(await read(1)).toMatchObject({ from: 1 });
    for (const from of [undefined, 0, -1, 1.5, '1']) {
      expect(await rejection(read(from))).toMatchObject({ code: 'network' });
    }
  });
});
