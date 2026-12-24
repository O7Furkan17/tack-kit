// This file is generated from contract/schema/contract.schema.json by
// scripts/generate-contract-types.js. Do not edit it by hand: change the models
// in python/src/tack_kit/contract/ and run `pnpm contract:generate`.

/**
 * The contract version these types describe. A server reports the version it
 * speaks in the `contract` field of {@link Health}.
 */
export const CONTRACT_VERSION = '0.1.0';

/**
 * The content of a card snapshot, tagged by `state`.
 */
export type CardContent = OpenCard | AnsweredCard | ExpiredCard;
/**
 * What choosing an action means. The UI derives look and order from it.
 */
export type CardActionRole = 'primary' | 'secondary' | 'danger' | 'dismiss';
/**
 * Any JSON value. Numbers are finite; whole numbers lie between -(2^53 - 1) and 2^53 - 1.
 */
export type JsonValue =
  | string
  | number
  | boolean
  | null
  | JsonValue[]
  | {
      [k: string]: JsonValue;
    };
/**
 * A turn's status, derived from the event log.
 */
export type TurnStatus =
  'queued' | 'running' | 'succeeded' | 'cancelled' | 'failed';
/**
 * Every event type tack-kit emits, tagged by `type`.
 */
export type ChatEvent =
  | RunStarted
  | RunFinished
  | RunError
  | TextMessageStart
  | TextMessageContent
  | TextMessageEnd
  | ToolCallStart
  | ToolCallEnd
  | ToolCallResult
  | ActivitySnapshot
  | Custom;
/**
 * What started a run, tagged by `source`.
 */
export type RunInfo = TextSource | IntentSource | CardSource | ServerSource;
/**
 * Who a text message is from.
 */
export type MessageRole = 'user' | 'assistant';
/**
 * The value of `tack-kit.conversation_archived`: always an empty object.
 */
export type ConversationArchivedValue = Record<string, never>;
/**
 * The body of routes that take no input: exactly `{}`.
 */
export type EmptyBody = Record<string, never>;

/**
 * A card opens, is answered or expires. Every change is a full snapshot.
 */
export interface ActivitySnapshot {
  type: 'ACTIVITY_SNAPSHOT';
  timestamp: number;
  messageId: string;
  activityType: string;
  content: CardContent;
}
/**
 * A card waiting for an answer.
 */
export interface OpenCard {
  state: 'open';
  /**
   * @minItems 1
   * @maxItems 8
   */
  actions: [CardAction, ...CardAction[]];
  data: {
    [k: string]: JsonValue;
  };
}
/**
 * One button on a card.
 */
export interface CardAction {
  id: string;
  label: string;
  role: CardActionRole;
}
/**
 * A card the user answered.
 */
export interface AnsweredCard {
  state: 'answered';
  /**
   * @minItems 1
   * @maxItems 8
   */
  actions: [CardAction, ...CardAction[]];
  data: {
    [k: string]: JsonValue;
  };
  action: string;
  summary?: string;
}
/**
 * A card replaced by a newer card of the same kind.
 */
export interface ExpiredCard {
  state: 'expired';
  /**
   * @minItems 1
   * @maxItems 8
   */
  actions: [CardAction, ...CardAction[]];
  data: {
    [k: string]: JsonValue;
  };
}
/**
 * Request body of a card answer.
 */
export interface AnswerCard {
  clientTurnId: string;
  action: string;
  args?: {
    [k: string]: JsonValue;
  };
  maxSeconds?: number;
  pageContext?: {
    [k: string]: JsonValue;
  };
}
/**
 * Response of the cancel route.
 */
export interface CancelResult {
  turnId: string;
  status: TurnStatus;
}
/**
 * An entry the UI offers, for example in a menu, that starts an intent.
 */
export interface Capability {
  id: string;
  label: string;
  intent: string;
  args?: {
    [k: string]: JsonValue;
  };
  description?: string;
  icon?: string;
}
/**
 * Response of the capabilities route, already filtered for the caller.
 */
export interface CapabilityList {
  capabilities: Capability[];
}
/**
 * A run started by the answer to a card.
 */
export interface CardSource {
  source: 'card';
  clientTurnId: string;
  cardId: string;
  action: string;
  maxSeconds: number;
}
/**
 * A turn starts. The first event of every turn.
 */
export interface RunStarted {
  type: 'RUN_STARTED';
  timestamp: number;
  threadId: string;
  runId: string;
  metadata: RunStartedMeta;
}
/**
 * The `metadata` of `RUN_STARTED`.
 */
export interface RunStartedMeta {
  'tack-kit': RunInfo;
}
/**
 * A run started by text the user typed.
 */
export interface TextSource {
  source: 'text';
  clientTurnId: string;
  maxSeconds: number;
}
/**
 * A run started by an intent, for example a menu item.
 */
export interface IntentSource {
  source: 'intent';
  clientTurnId: string;
  intent: string;
  label?: string;
  maxSeconds: number;
}
/**
 * A run the server started on its own, without a request.
 */
export interface ServerSource {
  source: 'server';
  maxSeconds: number;
}
/**
 * A turn ends normally or after a cancel.
 */
export interface RunFinished {
  type: 'RUN_FINISHED';
  timestamp: number;
  threadId: string;
  runId: string;
  outcome: RunOutcome;
}
/**
 * Why a run ended without failing.
 */
export interface RunOutcome {
  type: 'success' | 'cancelled';
}
/**
 * A turn fails. Closes the open run, which it does not name.
 */
export interface RunError {
  type: 'RUN_ERROR';
  timestamp: number;
  code: string;
  message: string;
  metadata?: RunErrorMeta;
}
/**
 * The `metadata` of `RUN_ERROR`.
 */
export interface RunErrorMeta {
  'tack-kit': RunErrorInfo;
}
/**
 * The tack-kit part of a `RUN_ERROR`'s metadata.
 */
export interface RunErrorInfo {
  retryable: boolean;
}
/**
 * User text is recorded, or the assistant starts a reply.
 */
export interface TextMessageStart {
  type: 'TEXT_MESSAGE_START';
  timestamp: number;
  messageId: string;
  role: MessageRole;
}
/**
 * Text to append to an open message.
 */
export interface TextMessageContent {
  type: 'TEXT_MESSAGE_CONTENT';
  timestamp: number;
  messageId: string;
  delta: string;
}
/**
 * A text message is closed.
 */
export interface TextMessageEnd {
  type: 'TEXT_MESSAGE_END';
  timestamp: number;
  messageId: string;
}
/**
 * A tool with a status label starts.
 */
export interface ToolCallStart {
  type: 'TOOL_CALL_START';
  timestamp: number;
  toolCallId: string;
  toolCallName: string;
  parentMessageId?: string;
}
/**
 * A tool call finished, successfully or not.
 */
export interface ToolCallEnd {
  type: 'TOOL_CALL_END';
  timestamp: number;
  toolCallId: string;
}
/**
 * Closes a tool call for AG-UI consumers without revealing its result.
 */
export interface ToolCallResult {
  type: 'TOOL_CALL_RESULT';
  timestamp: number;
  messageId: string;
  toolCallId: string;
  content: '';
}
/**
 * An app event, or a `tack-kit.*` library notice.
 */
export interface Custom {
  type: 'CUSTOM';
  timestamp: number;
  name: string;
  value: JsonValue;
}
/**
 * A conversation.
 */
export interface Conversation {
  id: string;
  scope: string;
  title?: string;
  context?: {
    [k: string]: JsonValue;
  };
  archived: boolean;
  lastSeq: number;
  openRunSeq?: number;
  createdAt: number;
  lastActiveAt: number;
}
/**
 * One page of conversations, most recently active first.
 */
export interface ConversationList {
  conversations: Conversation[];
  nextCursor?: string;
}
/**
 * Request body to create, or get or create, a conversation.
 */
export interface CreateConversation {
  scope: string;
  context?: {
    [k: string]: JsonValue;
  };
}
/**
 * The body of every non-2xx response.
 */
export interface ErrorBody {
  code: string;
  message: string;
  retryable?: boolean;
}
/**
 * One entry of a conversation's event log.
 */
export interface EventRecord {
  seq: number;
  event: ChatEvent;
}
/**
 * One page of the event log.
 */
export interface EventsPage {
  events: EventRecord[];
  hasMore: boolean;
  lastSeq: number;
  archived: boolean;
}
/**
 * Response of `GET /health`.
 */
export interface Health {
  status: 'ok';
  contract: string;
  /**
   * @minItems 1
   */
  contracts?: [string, ...string[]];
  server?: ServerInfo;
  limits: Limits;
}
/**
 * The server implementation, sent only when the host opts in.
 */
export interface ServerInfo {
  name: string;
  version: string;
}
/**
 * The limits the server enforces, as published by `GET /health`.
 */
export interface Limits {
  bodyMaxBytes: number;
  textMaxChars: number;
  jsonMaxBytes: number;
  jsonMaxDepth: number;
  queuedTurnsMax: number;
  activeTurnsMaxPerCaller?: number;
  conversationsCreatePerMinute?: number;
  streamsMaxPerCaller?: number;
  eventsPageMax: number;
  conversationsPageMax: number;
  turnMaxSeconds: number;
  turnDefaultSeconds: number;
  turnRequestMaxSeconds?: number;
  streamMaxSeconds: number;
}
/**
 * Response of the send-now route (CONTRACT.md §7.5).
 */
export interface SendNowResult {
  turnId: string;
  status: TurnStatus;
}
/**
 * Request body of an intent turn.
 */
export interface SubmitIntent {
  clientTurnId: string;
  intent: string;
  args?: {
    [k: string]: JsonValue;
  };
  maxSeconds?: number;
  pageContext?: {
    [k: string]: JsonValue;
  };
}
/**
 * Request body of a typed turn.
 */
export interface SubmitTurn {
  clientTurnId: string;
  text: string;
  maxSeconds?: number;
  pageContext?: {
    [k: string]: JsonValue;
  };
}
/**
 * The last turns of the event log, from a clean start (CONTRACT.md §7.6).
 */
export interface TailPage {
  from: number;
  events: EventRecord[];
  hasMore: boolean;
  lastSeq: number;
  archived: boolean;
}
/**
 * Response of the three turn routes.
 */
export interface TurnAccepted {
  turnId: string;
  status: TurnStatus;
  created: boolean;
}
/**
 * The value of `tack-kit.turn_dequeued`.
 */
export interface TurnDequeuedValue {
  turnId: string;
  reason: 'cancelled' | 'archived' | 'steered';
  messageId?: string;
}
/**
 * The value of `tack-kit.turn_queued`.
 */
export interface TurnQueuedValue {
  turnId: string;
  info: RunInfo;
  text?: string;
}
/**
 * The value of `tack-kit.turn_sent_now`.
 */
export interface TurnSentNowValue {
  turnId: string;
}
