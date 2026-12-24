import {
  type AnswerCard,
  CONTRACT_VERSION,
  type CancelResult,
  type SendNowResult,
  type CapabilityList,
  type Conversation,
  type ConversationList,
  type CreateConversation,
  type EventsPage,
  type TailPage,
  type Health,
  type Limits,
  type SubmitIntent,
  type SubmitTurn,
  type TurnAccepted,
  type TurnStatus,
  isCompatibleContract,
  parseContractVersion,
} from '@tack-kit/core';

import { TackKitError, clientError } from './errors.js';
import {
  type ConversationSession,
  type SessionOptions,
  createConversationSession,
} from './session.js';
import { Transport, type TransportOptions } from './transport.js';

/** Options of {@link createChatClient}. */
export interface ChatClientOptions extends TransportOptions {
  /**
   * The health route's URL when it is not `<baseUrl>/health`; never joined to
   * `baseUrl`.
   */
  readonly healthUrl?: string;
}

/** The filters of {@link ChatClient.listConversations}. */
export interface ListConversationsQuery {
  /** Only this scope. Defaults to every scope. */
  readonly scope?: string;
  /** True lists only archived conversations. Defaults to false. */
  readonly archived?: boolean;
  /** Kept within 1 to 100. */
  readonly limit?: number;
  /** The `nextCursor` of the page before. */
  readonly cursor?: string;
}

/** The range of {@link ChatClient.getEvents}. */
export interface EventsQuery {
  /** Return the records after this `seq`. Defaults to 0. */
  readonly after?: number;
  /** Return only the records below this `seq`. */
  readonly before?: number;
  /** Kept within 1 to 500. */
  readonly limit?: number;
}

/** The range of {@link ChatClient.getTail} (CONTRACT.md §7.6). */
export interface TailQuery {
  /** How many runs to reach back. Defaults to the server's 20. */
  readonly turns?: number;
  /** Return only the records below this `seq`, and count runs among them. */
  readonly before?: number;
  /** Kept within 1 to 500. */
  readonly limit?: number;
}

/**
 * The routes of a tack-kit server (CONTRACT.md §7). Requests reject with a
 * `TackKitError`, or with the abort reason when aborted.
 */
export interface ChatClient {
  /** The negotiated contract version (CONTRACT.md §1.5), once known. */
  readonly contractVersion: string | undefined;
  /**
   * The server's limits, once {@link ChatClient.health} has answered; undefined
   * when they cannot be read.
   */
  readonly limits: Limits | undefined;
  /**
   * Reads `GET /health` and remembers a successful answer. Rejects with
   * `contract_mismatch` when no listed version is compatible.
   */
  health(): Promise<Health>;
  /**
   * Returns the caller's current conversation in a scope, creating it if
   * needed.
   */
  openCurrentConversation(body: CreateConversation): Promise<Conversation>;
  /** Returns the caller's current conversation in a scope. */
  getCurrentConversation(scope: string): Promise<Conversation>;
  /** Always creates a new conversation ("New chat"). */
  createConversation(body: CreateConversation): Promise<Conversation>;
  /** Lists conversations, most recently active first. */
  listConversations(query?: ListConversationsQuery): Promise<ConversationList>;
  /** Reads one conversation. */
  getConversation(id: string, signal?: AbortSignal): Promise<Conversation>;
  /** Archives a conversation. Idempotent. */
  archiveConversation(id: string): Promise<Conversation>;
  /** Submits a typed turn. */
  submitTurn(
    id: string,
    body: SubmitTurn,
    signal?: AbortSignal,
  ): Promise<TurnAccepted>;
  /** Submits an intent turn. */
  submitIntent(
    id: string,
    body: SubmitIntent,
    signal?: AbortSignal,
  ): Promise<TurnAccepted>;
  /** Answers a card. */
  answerCard(
    id: string,
    cardId: string,
    body: AnswerCard,
    signal?: AbortSignal,
  ): Promise<TurnAccepted>;
  /** Cancels a turn. Idempotent. */
  cancelTurn(id: string, turnId: string): Promise<CancelResult>;
  /**
   * Sends the queued text turn `turnId` and every queued text turn before it
   * now, together (CONTRACT.md §7.5).
   */
  sendNow(id: string, turnId: string): Promise<SendNowResult>;
  /** Reads one page of a conversation's log. */
  getEvents(
    id: string,
    query?: EventsQuery,
    signal?: AbortSignal,
  ): Promise<EventsPage>;
  /**
   * Reads the last runs of a conversation's log from a clean start
   * (CONTRACT.md §7.6).
   */
  getTail(
    id: string,
    query?: TailQuery,
    signal?: AbortSignal,
  ): Promise<TailPage>;
  /**
   * Opens the raw SSE response after a `seq`. Most apps use
   * {@link ChatClient.createSession} instead.
   */
  openStream(
    id: string,
    after: number,
    signal?: AbortSignal,
  ): Promise<Response>;
  /** Lists what the caller can start in a scope. */
  getCapabilities(scope: string): Promise<CapabilityList>;
  /**
   * Creates an idle session for one conversation. Passing the `Conversation`
   * saves a request.
   */
  createSession(
    conversation: Conversation | string,
    options?: SessionOptions,
  ): ConversationSession;
}

const TURN_STATUSES: ReadonlySet<string> = new Set<TurnStatus>([
  'queued',
  'running',
  'succeeded',
  'cancelled',
  'failed',
]);

function malformed(what: string): never {
  throw clientError('network', `The server sent a malformed ${what}.`);
}

function isSeqCount(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 0;
}

function conversationOf(body: Record<string, unknown>): Conversation {
  if (
    typeof body.id !== 'string' ||
    typeof body.archived !== 'boolean' ||
    !isSeqCount(body.lastSeq)
  ) {
    malformed('conversation');
  }
  return body as unknown as Conversation;
}

function eventsPageOf(body: Record<string, unknown>): EventsPage {
  if (
    !Array.isArray(body.events) ||
    typeof body.hasMore !== 'boolean' ||
    typeof body.archived !== 'boolean' ||
    !isSeqCount(body.lastSeq)
  ) {
    malformed('events page');
  }
  return body as unknown as EventsPage;
}

function tailPageOf(body: Record<string, unknown>): TailPage {
  eventsPageOf(body);
  if (!isSeqCount(body.from) || body.from < 1) malformed('tail page');
  return body as unknown as TailPage;
}

// An unknown status means `running` (CONTRACT.md §1.4).
function withKnownStatus(
  body: Record<string, unknown>,
  what: string,
): Record<string, unknown> {
  if (typeof body.turnId !== 'string') malformed(what);
  const status =
    typeof body.status === 'string' && TURN_STATUSES.has(body.status)
      ? body.status
      : 'running';
  return { ...body, status };
}

function turnAcceptedOf(body: Record<string, unknown>): TurnAccepted {
  return withKnownStatus(body, 'turn') as unknown as TurnAccepted;
}

const EVENTS_PAGE_MAX = 500;
const CONVERSATIONS_PAGE_MAX = 100;

// The server refuses an unusable limit with 422 (CONTRACT.md §7.8).
function pageLimit(limit: number | undefined, max: number): number | undefined {
  if (limit === undefined) return undefined;
  // Flooring also turns a non-numeric string from an untyped caller into NaN.
  const size = Math.floor(limit);
  if (Number.isNaN(size)) return max;
  return Math.min(max, Math.max(1, size));
}

const REQUIRED_LIMITS = [
  'bodyMaxBytes',
  'textMaxChars',
  'jsonMaxBytes',
  'jsonMaxDepth',
  'queuedTurnsMax',
  'eventsPageMax',
  'conversationsPageMax',
  'turnMaxSeconds',
  'turnDefaultSeconds',
  'streamMaxSeconds',
] as const satisfies readonly (keyof Limits)[];

const OPTIONAL_LIMITS = [
  'activeTurnsMaxPerCaller',
  'conversationsCreatePerMinute',
  'streamsMaxPerCaller',
  'turnRequestMaxSeconds',
] as const satisfies readonly (keyof Limits)[];
const OPTIONAL_KEYS: ReadonlySet<string> = new Set(OPTIONAL_LIMITS);

function isLimit(value: unknown): boolean {
  return Number.isSafeInteger(value) && (value as number) >= 1;
}

// A bad required limit makes the whole object unusable; a bad optional one
// reads as absent (CONTRACT.md §7.8).
function limitsOf(value: unknown): Limits | undefined {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return undefined;
  }
  const record = value as Record<string, unknown>;
  if (!REQUIRED_LIMITS.every((key) => isLimit(record[key]))) return undefined;
  return Object.fromEntries(
    Object.entries(record).filter(
      ([key, entry]) => !OPTIONAL_KEYS.has(key) || isLimit(entry),
    ),
  ) as unknown as Limits;
}

// Prefers the client's own MAJOR.MINOR (CONTRACT.md §1.5).
function highestCompatible(versions: readonly string[]): string | undefined {
  const own = parseContractVersion(CONTRACT_VERSION);
  let best: { version: string; rank: readonly number[] } | undefined;
  for (const version of versions) {
    const parsed = parseContractVersion(version);
    if (
      own === undefined ||
      parsed === undefined ||
      !isCompatibleContract(version, CONTRACT_VERSION)
    ) {
      continue;
    }
    const rank = [
      parsed.minor === own.minor ? 1 : 0,
      parsed.minor,
      parsed.patch,
    ];
    if (best === undefined || ranksAbove(rank, best.rank)) {
      best = { version, rank };
    }
  }
  return best?.version;
}

function ranksAbove(a: readonly number[], b: readonly number[]): boolean {
  const index = a.findIndex((part, at) => part !== b[at]);
  return index !== -1 && (a[index] ?? 0) > (b[index] ?? 0);
}

function isEventStream(contentType: string | null): boolean {
  return (
    contentType?.split(';', 1)[0]?.trim().toLowerCase() === 'text/event-stream'
  );
}

// CONTRACT.md §2.3.
const ID = /^[A-Za-z0-9_-]{1,128}$/;

// Refused here, because URL parsing resolves `..` even when it is escaped
// (CONTRACT.md §7.0).
function segment(
  resource: 'conversation' | 'turn' | 'card',
  id: string,
): string {
  // `/conversations/current` is a route of its own.
  if (ID.test(id) && !(resource === 'conversation' && id === 'current')) {
    return id;
  }
  throw new TackKitError({
    code: `${resource}_not_found`,
    message: `The ${resource} does not exist.`,
    status: 404,
    retryable: false,
  });
}

/**
 * Creates a client for one tack-kit server. It sends nothing until a method is
 * called.
 */
export function createChatClient(options: ChatClientOptions): ChatClient {
  const transport = new Transport(options);
  let health: Promise<Health> | undefined;
  let limits: Limits | undefined;

  const readHealth = async (): Promise<Health> => {
    const body = await transport.json({
      method: 'GET',
      ...(options.healthUrl === undefined
        ? { path: '/health' }
        : { url: options.healthUrl }),
      authenticated: false,
      checkVersion: false,
    });
    const listed: unknown[] = Array.isArray(body.contracts)
      ? body.contracts
      : [];
    const versions = [...listed, body.contract].filter(
      (version): version is string => typeof version === 'string',
    );
    const served = highestCompatible(versions);
    if (served === undefined) {
      // Warns when no version is usable; stops the client when none is compatible.
      transport.acceptVersion(
        versions.find(
          (version) => parseContractVersion(version) !== undefined,
        ) ?? null,
      );
    } else {
      transport.negotiate(served);
    }
    limits = limitsOf(body.limits);
    return body as unknown as Health;
  };

  const client: ChatClient = {
    get contractVersion() {
      return transport.contractVersion;
    },
    get limits() {
      return limits;
    },
    health() {
      health ??= readHealth().catch((error: unknown) => {
        // A failed read is not remembered.
        health = undefined;
        throw error;
      });
      return health;
    },
    async openCurrentConversation(body) {
      return conversationOf(
        await transport.json({
          method: 'POST',
          path: '/conversations/current',
          body,
        }),
      );
    },
    async getCurrentConversation(scope) {
      return conversationOf(
        await transport.json({
          method: 'GET',
          path: '/conversations/current',
          query: { scope },
        }),
      );
    },
    async createConversation(body) {
      return conversationOf(
        await transport.json({ method: 'POST', path: '/conversations', body }),
      );
    },
    async listConversations(query = {}) {
      const body = await transport.json({
        method: 'GET',
        path: '/conversations',
        query: {
          ...query,
          limit: pageLimit(query.limit, CONVERSATIONS_PAGE_MAX),
        },
      });
      if (!Array.isArray(body.conversations)) malformed('conversation list');
      return body as unknown as ConversationList;
    },
    async getConversation(id, signal) {
      return conversationOf(
        await transport.json({
          method: 'GET',
          path: `/conversations/${segment('conversation', id)}`,
          ...(signal === undefined ? {} : { signal }),
        }),
      );
    },
    async archiveConversation(id) {
      return conversationOf(
        await transport.json({
          method: 'POST',
          path: `/conversations/${segment('conversation', id)}/archive`,
          body: {},
        }),
      );
    },
    async submitTurn(id, body, signal) {
      return turnAcceptedOf(
        await transport.json({
          method: 'POST',
          path: `/conversations/${segment('conversation', id)}/turns`,
          body,
          ...(signal === undefined ? {} : { signal }),
        }),
      );
    },
    async submitIntent(id, body, signal) {
      return turnAcceptedOf(
        await transport.json({
          method: 'POST',
          path: `/conversations/${segment('conversation', id)}/intents`,
          body,
          ...(signal === undefined ? {} : { signal }),
        }),
      );
    },
    async answerCard(id, cardId, body, signal) {
      return turnAcceptedOf(
        await transport.json({
          method: 'POST',
          path: `/conversations/${segment('conversation', id)}/cards/${segment('card', cardId)}/answer`,
          body,
          ...(signal === undefined ? {} : { signal }),
        }),
      );
    },
    async cancelTurn(id, turnId) {
      return withKnownStatus(
        await transport.json({
          method: 'POST',
          path: `/conversations/${segment('conversation', id)}/turns/${segment('turn', turnId)}/cancel`,
          body: {},
        }),
        'cancel result',
      ) as unknown as CancelResult;
    },
    async sendNow(id, turnId) {
      return withKnownStatus(
        await transport.json({
          method: 'POST',
          path: `/conversations/${segment('conversation', id)}/turns/${segment('turn', turnId)}/send-now`,
          body: {},
        }),
        'send-now result',
      ) as unknown as SendNowResult;
    },
    async getEvents(id, query = {}, signal) {
      return eventsPageOf(
        await transport.json({
          method: 'GET',
          path: `/conversations/${segment('conversation', id)}/events`,
          query: {
            after: query.after,
            before: query.before,
            limit: pageLimit(query.limit, EVENTS_PAGE_MAX),
          },
          ...(signal === undefined ? {} : { signal }),
        }),
      );
    },
    async getTail(id, query = {}, signal) {
      return tailPageOf(
        await transport.json({
          method: 'GET',
          path: `/conversations/${segment('conversation', id)}/tail`,
          query: {
            turns: query.turns,
            before: query.before,
            limit: pageLimit(query.limit, EVENTS_PAGE_MAX),
          },
          ...(signal === undefined ? {} : { signal }),
        }),
      );
    },
    async openStream(id, after, signal) {
      const response = await transport.send({
        method: 'GET',
        path: `/conversations/${segment('conversation', id)}/stream`,
        // Never `Last-Event-ID` (CONTRACT.md §8.4).
        query: { after },
        accept: 'text/event-stream',
        ...(signal === undefined ? {} : { signal }),
      });
      if (
        response.body === null ||
        !isEventStream(response.headers.get('Content-Type'))
      ) {
        await response.body?.cancel();
        throw clientError('network', 'The response is not an event stream.');
      }
      return response;
    },
    async getCapabilities(scope) {
      const body = await transport.json({
        method: 'GET',
        path: '/capabilities',
        query: { scope },
      });
      if (!Array.isArray(body.capabilities)) malformed('capability list');
      return body as unknown as CapabilityList;
    },
    createSession(conversation, sessionOptions = {}) {
      return createConversationSession(
        client,
        transport,
        conversation,
        sessionOptions,
      );
    },
  };
  return client;
}
