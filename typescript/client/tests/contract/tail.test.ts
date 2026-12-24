import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { createChatClient } from '../../src/index.js';
import { FakeServer, json, settle } from '../support/fake-server.js';

interface Exchange {
  request: { method: string; path: string };
  response: { status: number; body?: Record<string, unknown> };
}

// Read from the server's fixture, so a rename on one side fails here.
const fixture = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL('../../../../contract/fixtures/http/tail.json', import.meta.url),
    ),
    'utf8',
  ),
) as { steps: { exchange?: Exchange }[] };
const reads = fixture.steps.flatMap(({ exchange }) =>
  exchange?.response.status === 200 ? [exchange] : [],
);

function numbers(search: URLSearchParams): Record<string, number> {
  return Object.fromEntries(
    [...search].map(([name, value]) => [name, Number(value)]),
  );
}

describe('the tail fixture', () => {
  it.each(reads.map((exchange) => [exchange.request.path, exchange]))(
    'reads %s with the names the server uses',
    async (_, exchange) => {
      const server = new FakeServer();
      const client = createChatClient({
        baseUrl: server.baseUrl,
        fetch: server.fetch,
      });
      const url = new URL(exchange.request.path, 'https://x.test');
      const id = url.pathname.split('/')[2] ?? '';
      const query = numbers(url.searchParams);

      const read = url.pathname.endsWith('/tail')
        ? client.getTail(id, query)
        : client.getEvents(id, query);
      await settle();
      server
        .take('GET', exchange.request.path)
        .respond(json(200, exchange.response.body));

      expect(await read).toStrictEqual(exchange.response.body);
    },
  );
});
