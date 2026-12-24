import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { TackKitError, createChatClient } from '../../src/index.js';
import { FakeServer, json, settle } from '../support/fake-server.js';

interface Exchange {
  request: { headers: Record<string, string> };
  response: { headers?: Record<string, string> };
}

// Read from the server's fixture, so a rename on one side fails here.
const fixture = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL(
        '../../../../contract/fixtures/http/version-negotiation.json',
        import.meta.url,
      ),
    ),
    'utf8',
  ),
) as { steps: { exchange: Exchange }[] };
const names = new Set(
  fixture.steps.flatMap(({ exchange }) => [
    ...Object.keys(exchange.request.headers),
    ...Object.keys(exchange.response.headers ?? {}),
  ]),
);
names.delete('Authorization');
const header = [...names].join();

const conversation = {
  id: 'c1',
  scope: 'help',
  archived: false,
  lastSeq: 0,
  createdAt: 1,
  lastActiveAt: 1,
};

describe('the contract version header', () => {
  it('is the one header the fixture names besides Authorization', () => {
    expect(names.size).toBe(1);
  });

  it('is sent with every request and read from every response', async () => {
    const server = new FakeServer();
    const client = createChatClient({
      baseUrl: server.baseUrl,
      fetch: server.fetch,
      getToken: () => 'secret',
    });

    const read = client.getConversation('c1');
    await settle();
    const call = server.take('GET', '/conversations/c1');
    call.respond(json(200, conversation, { [header]: '0.3.0' }));

    expect(call.headers.get(header)).toBe('0.2.0');
    const error = await read.then(
      () => undefined,
      (reason: unknown) => reason,
    );
    expect(error).toBeInstanceOf(TackKitError);
    expect(error).toMatchObject({ code: 'contract_mismatch' });
  });
});
