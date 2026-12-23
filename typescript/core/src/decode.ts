import type {
  CardAction,
  CardActionRole,
  CardSource,
  Custom,
  IntentSource,
  JsonValue,
  RunFinished,
  RunErrorInfo,
  TextMessageContent,
  TextMessageEnd,
  TextMessageStart,
  TextSource,
  ToolCallEnd,
  ToolCallStart,
} from './contract.gen.js';

/** A reader treats `maxSeconds` as optional (CONTRACT.md §4.1). */
type ReadDuration<T> = Omit<T, 'maxSeconds'> & { readonly maxSeconds?: number };

/**
 * A run source after decoding; an unknown one falls back to `server`
 * (CONTRACT.md §1.4).
 */
export type DecodedRunInfo =
  | ReadDuration<TextSource>
  | ReadDuration<IntentSource>
  | ReadDuration<CardSource>
  | {
      readonly source: 'server';
      readonly clientTurnId?: string;
      readonly maxSeconds?: number;
    };

/** `RUN_STARTED` after decoding. Unknown `metadata` keys are kept. */
export interface DecodedRunStarted {
  readonly type: 'RUN_STARTED';
  readonly timestamp: number;
  readonly threadId: string;
  readonly runId: string;
  readonly metadata: {
    readonly 'tack-kit': DecodedRunInfo;
    readonly [key: string]: unknown;
  };
}

/** `RUN_ERROR` after decoding. Unknown `metadata` keys are kept. */
export interface DecodedRunError {
  readonly type: 'RUN_ERROR';
  readonly timestamp: number;
  readonly code: string;
  readonly message: string;
  readonly metadata?: {
    readonly 'tack-kit'?: RunErrorInfo;
    readonly [key: string]: unknown;
  };
}

/**
 * `TOOL_CALL_RESULT` after decoding; readers do not check that `content` is
 * empty.
 */
export interface DecodedToolCallResult {
  readonly type: 'TOOL_CALL_RESULT';
  readonly timestamp: number;
  readonly messageId: string;
  readonly toolCallId: string;
  readonly content: string;
}

/**
 * Card content in an unknown state: hidden and not answerable (CONTRACT.md
 * §1.4).
 */
export interface UnknownCardContent {
  readonly state: string;
}

/**
 * An open card after decoding. `actions` may be empty: readers do not check
 * lengths (CONTRACT.md §2.6).
 */
export interface DecodedOpenCard {
  readonly state: 'open';
  readonly actions: readonly CardAction[];
  readonly data: Readonly<Record<string, JsonValue>>;
}

/** An answered card after decoding; `action` may name no listed action. */
export interface DecodedAnsweredCard {
  readonly state: 'answered';
  readonly actions: readonly CardAction[];
  readonly data: Readonly<Record<string, JsonValue>>;
  readonly action: string;
  readonly summary?: string;
}

/** An expired card after decoding. */
export interface DecodedExpiredCard {
  readonly state: 'expired';
  readonly actions: readonly CardAction[];
  readonly data: Readonly<Record<string, JsonValue>>;
}

/**
 * Card content after decoding. `'actions' in content` tells a known state from
 * an unknown one.
 */
export type DecodedCardContent =
  | DecodedOpenCard
  | DecodedAnsweredCard
  | DecodedExpiredCard
  | UnknownCardContent;

/** `ACTIVITY_SNAPSHOT` after decoding. */
export interface DecodedActivitySnapshot {
  readonly type: 'ACTIVITY_SNAPSHOT';
  readonly timestamp: number;
  readonly messageId: string;
  readonly activityType: string;
  readonly content: DecodedCardContent;
}

/** A known event after lenient decoding (CONTRACT.md §2.6). */
export type DecodedEvent =
  | DecodedRunStarted
  | RunFinished
  | DecodedRunError
  | TextMessageStart
  | TextMessageContent
  | TextMessageEnd
  | ToolCallStart
  | ToolCallEnd
  | DecodedToolCallResult
  | DecodedActivitySnapshot
  | Custom;

/** An event whose `type` this reader does not know, passed on unchanged. */
export interface UnknownEvent {
  readonly type: string;
  readonly [key: string]: unknown;
}

/** The value of `tack-kit.turn_queued` after decoding. */
export interface DecodedTurnQueued {
  readonly turnId: string;
  readonly info: DecodedRunInfo;
  readonly text?: string;
}

/**
 * The value of `tack-kit.turn_dequeued`; an unknown reason means `cancelled`.
 */
export interface DecodedTurnDequeued {
  readonly turnId: string;
  readonly reason: 'cancelled' | 'archived' | 'steered';
  /** The user message that follows a `steered` notice (§5.2). */
  readonly messageId?: string;
}

/**
 * The value of `tack-kit.turn_sent_now`: the last of the queued turns sent now.
 */
export interface DecodedTurnSentNow {
  readonly turnId: string;
}

/** A library CUSTOM event (`tack-kit.*`) with its typed value. */
export type LibraryNotice =
  | { readonly name: 'tack-kit.turn_queued'; readonly value: DecodedTurnQueued }
  | {
      readonly name: 'tack-kit.turn_dequeued';
      readonly value: DecodedTurnDequeued;
    }
  | {
      readonly name: 'tack-kit.turn_sent_now';
      readonly value: DecodedTurnSentNow;
    }
  | { readonly name: 'tack-kit.conversation_archived' };

/** A known event. `notice` is set when the event is a library notice. */
export interface DecodedKnownRecord {
  readonly kind: 'event';
  readonly seq: number;
  readonly event: DecodedEvent;
  readonly notice?: LibraryNotice;
}

/** An event whose type this reader does not know. */
export interface DecodedUnknownRecord {
  readonly kind: 'unknown';
  readonly seq: number;
  readonly event: UnknownEvent;
}

/**
 * A record that fails decoding. Without a `seq`, the cursor cannot move past
 * it.
 */
export interface DecodedInvalidRecord {
  readonly kind: 'invalid';
  readonly seq?: number;
  readonly reason: string;
}

/** The three results of decoding a record (CONTRACT.md §2.6). */
export type DecodedRecord =
  DecodedKnownRecord | DecodedUnknownRecord | DecodedInvalidRecord;

type JsonObject = Record<string, unknown>;

class DecodeError extends Error {}

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isSeq(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 1;
}

function fail(reason: string): never {
  throw new DecodeError(reason);
}

function str(source: JsonObject, key: string): string {
  const value = source[key];
  return typeof value === 'string' ? value : fail(`${key} is not a string`);
}

function optionalStr(source: JsonObject, key: string): string | undefined {
  // A wrong type, null included, reads as absent (CONTRACT.md §2.6).
  const value = source[key];
  return typeof value === 'string' ? value : undefined;
}

function optionalInt(source: JsonObject, key: string): number | undefined {
  const value = source[key];
  return Number.isInteger(value) ? (value as number) : undefined;
}

function int(source: JsonObject, key: string): number {
  const value = source[key];
  return Number.isInteger(value)
    ? (value as number)
    : fail(`${key} is not an integer`);
}

function bool(source: JsonObject, key: string): boolean {
  const value = source[key];
  return typeof value === 'boolean' ? value : fail(`${key} is not a boolean`);
}

function obj(source: JsonObject, key: string): JsonObject {
  const value = source[key];
  return isObject(value) ? value : fail(`${key} is not an object`);
}

function arr(source: JsonObject, key: string): unknown[] {
  const value = source[key];
  return Array.isArray(value) ? value : fail(`${key} is not an array`);
}

function runInfo(source: JsonObject): DecodedRunInfo {
  const kind = str(source, 'source');
  const maxSeconds = optionalInt(source, 'maxSeconds');
  const duration = maxSeconds === undefined ? {} : { maxSeconds };
  switch (kind) {
    case 'text':
      return {
        source: kind,
        clientTurnId: str(source, 'clientTurnId'),
        ...duration,
      };
    case 'intent': {
      const label = optionalStr(source, 'label');
      return {
        source: kind,
        clientTurnId: str(source, 'clientTurnId'),
        intent: str(source, 'intent'),
        ...(label === undefined ? {} : { label }),
        ...duration,
      };
    }
    case 'card':
      return {
        source: kind,
        clientTurnId: str(source, 'clientTurnId'),
        cardId: str(source, 'cardId'),
        action: str(source, 'action'),
        ...duration,
      };
    case 'server':
      return { source: 'server', ...duration };
    default: {
      const clientTurnId = source.clientTurnId;
      return typeof clientTurnId === 'string'
        ? { source: 'server', clientTurnId, ...duration }
        : { source: 'server', ...duration };
    }
  }
}

const ROLES: ReadonlySet<string> = new Set<CardActionRole>([
  'primary',
  'secondary',
  'danger',
  'dismiss',
]);

function cardAction(value: unknown): CardAction {
  if (!isObject(value)) fail('card action is not an object');
  const role = str(value, 'role');
  return {
    id: str(value, 'id'),
    label: str(value, 'label'),
    role: ROLES.has(role) ? (role as CardActionRole) : 'secondary',
  };
}

function cardContent(source: JsonObject): DecodedCardContent {
  const state = str(source, 'state');
  if (state !== 'open' && state !== 'answered' && state !== 'expired') {
    return { state };
  }
  const actions = arr(source, 'actions').map(cardAction);
  const data = obj(source, 'data') as Record<string, JsonValue>;
  if (state !== 'answered') return { state, actions, data };
  const summary = optionalStr(source, 'summary');
  return {
    state,
    actions,
    data,
    action: str(source, 'action'),
    ...(summary === undefined ? {} : { summary }),
  };
}

function knownMetadata(
  source: JsonObject,
  key: string,
  library: unknown,
): Record<string, unknown> {
  // AG-UI keeps other metadata keys, so only this one is replaced.
  return { ...obj(source, key), 'tack-kit': library };
}

function runError(event: JsonObject, timestamp: number): DecodedRunError {
  const base = {
    type: 'RUN_ERROR',
    timestamp,
    code: str(event, 'code'),
    message: str(event, 'message'),
  } as const;
  // A wrong type reads as absent, but a `tack-kit` object must be well formed.
  const { metadata } = event;
  if (!isObject(metadata)) return base;
  const { 'tack-kit': info, ...others } = metadata;
  if (!isObject(info)) return { ...base, metadata: others };
  return {
    ...base,
    metadata: { ...others, 'tack-kit': { retryable: bool(info, 'retryable') } },
  };
}

function knownEvent(event: JsonObject): DecodedEvent | undefined {
  const type = event.type;
  switch (type) {
    case 'RUN_STARTED': {
      const timestamp = int(event, 'timestamp');
      const info = runInfo(obj(obj(event, 'metadata'), 'tack-kit'));
      return {
        type,
        timestamp,
        threadId: str(event, 'threadId'),
        runId: str(event, 'runId'),
        metadata: knownMetadata(
          event,
          'metadata',
          info,
        ) as DecodedRunStarted['metadata'],
      };
    }
    case 'RUN_FINISHED': {
      const outcome = str(obj(event, 'outcome'), 'type');
      return {
        type,
        timestamp: int(event, 'timestamp'),
        threadId: str(event, 'threadId'),
        runId: str(event, 'runId'),
        outcome: { type: outcome === 'cancelled' ? 'cancelled' : 'success' },
      };
    }
    case 'RUN_ERROR':
      return runError(event, int(event, 'timestamp'));
    case 'TEXT_MESSAGE_START': {
      const role = str(event, 'role');
      if (role !== 'user' && role !== 'assistant') fail('role is not known');
      return {
        type,
        timestamp: int(event, 'timestamp'),
        messageId: str(event, 'messageId'),
        role,
      };
    }
    case 'TEXT_MESSAGE_CONTENT':
      return {
        type,
        timestamp: int(event, 'timestamp'),
        messageId: str(event, 'messageId'),
        delta: str(event, 'delta'),
      };
    case 'TEXT_MESSAGE_END':
      return {
        type,
        timestamp: int(event, 'timestamp'),
        messageId: str(event, 'messageId'),
      };
    case 'TOOL_CALL_START': {
      const parentMessageId = optionalStr(event, 'parentMessageId');
      return {
        type,
        timestamp: int(event, 'timestamp'),
        toolCallId: str(event, 'toolCallId'),
        toolCallName: str(event, 'toolCallName'),
        ...(parentMessageId === undefined ? {} : { parentMessageId }),
      };
    }
    case 'TOOL_CALL_END':
      return {
        type,
        timestamp: int(event, 'timestamp'),
        toolCallId: str(event, 'toolCallId'),
      };
    case 'TOOL_CALL_RESULT':
      return {
        type,
        timestamp: int(event, 'timestamp'),
        messageId: str(event, 'messageId'),
        toolCallId: str(event, 'toolCallId'),
        content: str(event, 'content'),
      };
    case 'ACTIVITY_SNAPSHOT':
      return {
        type,
        timestamp: int(event, 'timestamp'),
        messageId: str(event, 'messageId'),
        activityType: str(event, 'activityType'),
        content: cardContent(obj(event, 'content')),
      };
    case 'CUSTOM':
      if (!Object.hasOwn(event, 'value')) fail('value is missing');
      return {
        type,
        timestamp: int(event, 'timestamp'),
        name: str(event, 'name'),
        value: event.value as JsonValue,
      };
    default:
      return undefined;
  }
}

function turnQueued(value: unknown): DecodedTurnQueued {
  if (!isObject(value)) fail('turn_queued value is not an object');
  const turnId = str(value, 'turnId');
  const info = obj(value, 'info');
  const declared = str(info, 'source');
  if (declared === 'server') fail('a server turn is never queued');
  const decoded = runInfo(info);
  const text = optionalStr(value, 'text');
  if (decoded.source === 'text') {
    if (text === undefined) fail('a queued text turn has no text');
    return { turnId, info: decoded, text };
  }
  // An unknown source falls back to server, and its text is not read.
  if (declared !== decoded.source) return { turnId, info: decoded };
  if (text !== undefined) fail('only a text turn carries text');
  return { turnId, info: decoded };
}

const DEQUEUE_REASONS: ReadonlySet<string> = new Set([
  'cancelled',
  'archived',
  'steered',
]);

function turnDequeued(value: unknown): DecodedTurnDequeued {
  if (!isObject(value)) fail('turn_dequeued value is not an object');
  const turnId = str(value, 'turnId');
  const reason = str(value, 'reason');
  const messageId = optionalStr(value, 'messageId');
  if (reason === 'steered') {
    if (messageId === undefined) fail('a steered turn names no message');
    return { turnId, reason, messageId };
  }
  // An unknown reason falls back to cancelled, and its messageId is not read.
  if (!DEQUEUE_REASONS.has(reason)) return { turnId, reason: 'cancelled' };
  if (messageId !== undefined) fail('only a steered turn names a message');
  return { turnId, reason: reason === 'archived' ? 'archived' : 'cancelled' };
}

function turnSentNow(value: unknown): DecodedTurnSentNow {
  if (!isObject(value)) fail('turn_sent_now value is not an object');
  return { turnId: str(value, 'turnId') };
}

function libraryNotice(event: Custom): LibraryNotice | undefined {
  switch (event.name) {
    case 'tack-kit.turn_queued':
      return { name: event.name, value: turnQueued(event.value) };
    case 'tack-kit.turn_dequeued':
      return { name: event.name, value: turnDequeued(event.value) };
    case 'tack-kit.turn_sent_now':
      return { name: event.name, value: turnSentNow(event.value) };
    case 'tack-kit.conversation_archived':
      if (!isObject(event.value))
        fail('conversation_archived value is not an object');
      return { name: event.name };
    default:
      return undefined;
  }
}

/**
 * Decodes an event whose `seq` is already known, as in an SSE frame. Never
 * throws.
 */
export function decodeEvent(seq: number, event: unknown): DecodedRecord {
  if (!isSeq(seq)) {
    return { kind: 'invalid', reason: 'seq is not an integer of at least 1' };
  }
  if (!isObject(event) || typeof event.type !== 'string') {
    return {
      kind: 'invalid',
      seq,
      reason: 'event is not an object with a string type',
    };
  }
  try {
    const decoded = knownEvent(event);
    if (decoded === undefined) {
      return { kind: 'unknown', seq, event: event as UnknownEvent };
    }
    if (decoded.type !== 'CUSTOM')
      return { kind: 'event', seq, event: decoded };
    const notice = libraryNotice(decoded);
    return notice === undefined
      ? { kind: 'event', seq, event: decoded }
      : { kind: 'event', seq, event: decoded, notice };
  } catch (error) {
    if (error instanceof DecodeError) {
      return {
        kind: 'invalid',
        seq,
        reason: `${event.type}: ${error.message}`,
      };
    }
    throw error;
  }
}

/**
 * Decodes a `{seq, event}` record leniently (CONTRACT.md §2.6). Never throws.
 */
export function decodeRecord(record: unknown): DecodedRecord {
  if (!isObject(record)) {
    return { kind: 'invalid', reason: 'record is not an object' };
  }
  // `decodeEvent` checks `seq`.
  return decodeEvent(record.seq as number, record.event);
}
