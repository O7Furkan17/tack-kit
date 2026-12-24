import { setImmediate } from 'node:timers';

import { vi } from 'vitest';
import { CONTRACT_VERSION } from '@tack-kit/core';

export interface Call {
  readonly method: string;
  readonly url: URL;
  readonly headers: Headers;
  readonly body: unknown;
  readonly signal: AbortSignal | undefined;
  respond(response: Response): void;
  fail(): void;
  /** Answers with an open SSE response the test then writes to. */
  stream(): StreamHandle;
}

export interface StreamHandle {
  write(text: string): void;
  bytes(bytes: Uint8Array): void;
  /** Writes one record frame (CONTRACT.md §8.3). */
  record(seq: number, event: unknown): void;
  close(): void;
  drop(): void;
}

const BASE = 'https://chat.test/api';
// Read from core, so a test that plays another client version sees its own.
const VERSION = CONTRACT_VERSION;

export function json(
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json',
      'Tack-Kit-Contract': VERSION,
      ...headers,
    },
  });
}

export function failure(
  status: number,
  code: string,
  headers: Record<string, string> = {},
): Response {
  return json(status, { code, message: `Refused: ${code}.` }, headers);
}

/** Runs everything that is ready. Timers are faked, so time does not move. */
export async function settle(): Promise<void> {
  for (let round = 0; round < 6; round += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

export async function advance(ms: number): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await settle();
}

/** A `fetch` that hands every request to the test. */
export class FakeServer {
  readonly baseUrl = BASE;
  readonly sent: string[] = [];
  /** When false, `/health` requests wait for the test like any other. */
  answerHealth = true;
  private readonly waiting: Call[] = [];

  readonly fetch: typeof fetch = (input, init) => {
    const url = new URL(input as string);
    const path = url.pathname.slice(new URL(BASE).pathname.length) + url.search;
    return new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      const abort = (): void => {
        reject(signal?.reason as Error);
      };
      if (signal?.aborted === true) {
        abort();
        return;
      }
      signal?.addEventListener('abort', abort);
      if (this.answerHealth && path === '/health') {
        resolve(json(200, { status: 'ok', contract: VERSION, limits: {} }));
        return;
      }
      this.sent.push(path);
      this.waiting.push({
        method: init?.method ?? 'GET',
        url,
        headers: new Headers(init?.headers),
        body:
          typeof init?.body === 'string'
            ? (JSON.parse(init.body) as unknown)
            : undefined,
        signal,
        respond: resolve,
        fail: () => {
          reject(new TypeError('fetch failed'));
        },
        stream: () => openStream(resolve, signal),
      });
    });
  };

  get pending(): string[] {
    return this.waiting.map(
      (call) =>
        call.url.pathname.slice(new URL(BASE).pathname.length) +
        call.url.search,
    );
  }

  /** Takes the oldest waiting request, which must match. */
  take(method: 'GET' | 'POST', path: string): Call {
    const call = this.waiting.shift();
    const actual =
      call === undefined
        ? 'nothing'
        : `${call.method} ${call.url.pathname.slice(new URL(BASE).pathname.length)}${call.url.search}`;
    if (call === undefined || actual !== `${method} ${path}`) {
      throw new Error(`Expected ${method} ${path}, the client sent ${actual}.`);
    }
    return call;
  }
}

function openStream(
  resolve: (response: Response) => void,
  signal: AbortSignal | undefined,
): StreamHandle {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | undefined;
  let ended = false;
  const body = new ReadableStream<Uint8Array>({
    start(started) {
      controller = started;
    },
    cancel() {
      ended = true;
    },
  });
  const end = (action: () => void): void => {
    if (ended) return;
    ended = true;
    action();
  };
  // A real fetch errors the body when its request is aborted.
  signal?.addEventListener('abort', () => {
    end(() => controller?.error(signal.reason));
  });
  resolve(
    new Response(body, {
      status: 200,
      headers: {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Tack-Kit-Contract': VERSION,
      },
    }),
  );
  const handle: StreamHandle = {
    write: (text) => {
      handle.bytes(encoder.encode(text));
    },
    bytes: (bytes) => {
      if (!ended) controller?.enqueue(bytes);
    },
    record: (seq, event) => {
      handle.write(`id: ${String(seq)}\ndata: ${JSON.stringify(event)}\n\n`);
    },
    close: () => {
      end(() => controller?.close());
    },
    drop: () => {
      end(() => controller?.error(new TypeError('terminated')));
    },
  };
  return handle;
}
