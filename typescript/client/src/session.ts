import {
  type Conversation,
  type DecodedEvent,
  type DecodedRecord,
  type EventsPage,
  type FlushScheduler,
  type JsonValue,
  type OptimisticTurn,
  type Timeline,
  type TimelineStore,
  type TurnAccepted,
  type CancelResult,
  type UnknownEvent,
  createTimelineStore,
  decodeEvent,
  decodeRecord,
} from '@tack-kit/core';

import type { ChatClient } from './client.js';
import { TackKitError, clientError } from './errors.js';
import {
  type SseFrame,
  createSseParser,
  frameSeq,
  isRecordFrame,
} from './sse.js';
import type { Transport } from './transport.js';

/**
 * Where a session stands:
 *
 * - `idle`: not started.
 * - `connecting`: opening the stream or waiting to try again; `error` then
 *   holds the last failure.
 * - `open`: the stream is open, or polling works.
 * - `ended`: the conversation is archived and fully read. Not an error.
 * - `failed`: stopped for good; `error` says why.
 * - `closed`: `close` was called.
 */
export type ConnectionStatus =
  'idle' | 'connecting' | 'open' | 'ended' | 'failed' | 'closed';

/** A turn this session has sent and the log does not show yet. */
export interface SentTurn extends OptimisticTurn {
  /** `sending` until the server accepts the turn, then `sent`. */
  readonly status: 'sending' | 'sent';
  /** The server's id for the turn, once accepted. */
  readonly turnId?: string;
}

/** The state of a session besides its timeline, as an immutable snapshot. */
export interface SessionState {
  /** Where the session stands. */
  readonly connection: ConnectionStatus;
  /** The last connection failure, or the reason the session failed. */
  readonly error?: TackKitError;
  /** True once the conversation is known to be archived: it is read-only. */
  readonly archived: boolean;
  /**
   * Turns to draw after the timeline until the log shows them; pass them to
   * `withOptimisticTurns` from `@tack-kit/core`. A sent turn whose first
   * record the reader skipped as invalid is dropped once a record names its
   * `turnId`, so it is not drawn forever.
   */
  readonly sentTurns: readonly SentTurn[];
  /** Cards whose answer this session has sent and the log does not show yet. */
  readonly answeringCards: readonly string[];
}

/** An event for the app: an app `CUSTOM` event or an event of unknown type. */
export interface AppEvent {
  /** The record's `seq`. */
  readonly seq: number;
  /** The decoded event, or the event of a type the reader does not know. */
  readonly event: DecodedEvent | UnknownEvent;
  /**
   * False for a record that was already in the log when the session first
   * attached, so a side effect does not run again on reload
   * (CONTRACT.md §8.6).
   */
  readonly live: boolean;
}

/** Options of a session. */
export interface SessionOptions {
  /**
   * How to follow the log: the SSE stream, or polling `GET …/events` where a
   * stream cannot be held open. Defaults to `stream`.
   */
  readonly transport?: 'stream' | 'poll';
  /** Receives app `CUSTOM` events and events of unknown type. */
  readonly onEvent?: (event: AppEvent) => void;
  /**
   * Receives every problem the session reports: skipped or rule-breaking
   * records and stream frames without a usable id (`invalid_event`), the
   * reason the session failed, and an `idempotency_conflict`.
   */
  readonly onError?: (error: TackKitError) => void;
  /** When the timeline publishes; see `createTimelineStore`. */
  readonly schedule?: FlushScheduler;
  /** The polling interval while a turn runs or waits. Defaults to 1500 ms. */
  readonly pollActiveMs?: number;
  /** The polling interval while nothing runs. Defaults to 20 000 ms. */
  readonly pollIdleMs?: number;
  /** Returns a number in [0, 1) for the reconnect jitter. Defaults to `Math.random`. */
  readonly random?: () => number;
  /** Creates a `clientTurnId`. Defaults to 32 random hex digits. */
  readonly createId?: () => string;
}

/** What goes with a turn besides its content. */
export interface SendOptions {
  /** The page state handed to the turn's handler; never written to the log. */
  readonly pageContext?: Readonly<Record<string, JsonValue>>;
}

/** Options of {@link ConversationSession.sendIntent}. */
export interface SendIntentOptions extends SendOptions {
  /** The intent's arguments, which the server checks against the intent. */
  readonly args?: Readonly<Record<string, JsonValue>>;
  /** The label of the capability the user picked, drawn until the log answers. */
  readonly label?: string;
}

/** Options of {@link ConversationSession.answerCard}. */
export interface AnswerCardOptions extends SendOptions {
  /** The answer's arguments, which the server checks against the card kind. */
  readonly args?: Readonly<Record<string, JsonValue>>;
}

/**
 * One conversation kept up to date: it follows the log, applies the receive
 * algorithm of CONTRACT.md §8.6 and the reconnect policy of §8.7, and tracks
 * what this tab has sent.
 */
export interface ConversationSession {
  /** The conversation this session follows. */
  readonly conversationId: string;
  /** The conversation's timeline, shaped for `useSyncExternalStore`. */
  readonly timeline: Pick<TimelineStore, 'getSnapshot' | 'subscribe'>;
  /** The current state. The same object is returned until it changes. */
  getState(): SessionState;
  /** Calls `listener` after each state change; returns the unsubscribe function. */
  subscribe(listener: () => void): () => void;
  /** Starts following the log. Also restarts a failed session. */
  start(): void;
  /**
   * Stops following the log for good and releases the connection. From then
   * on the state, the timeline snapshot and every callback stay silent.
   *
   * A request already sent by {@link ConversationSession.sendText},
   * {@link ConversationSession.sendIntent},
   * {@link ConversationSession.answerCard},
   * {@link ConversationSession.retryTurn},
   * {@link ConversationSession.cancelTurn} or
   * {@link ConversationSession.archive} is not aborted: it finishes, with its
   * retries, and its promise settles with the server's answer. Turns keep
   * running on the server. A turn or a card answer asked for after close is
   * not sent: its promise rejects with a plain `Error`, so the server never
   * holds a turn that this session would not show.
   */
  close(): void;
  /**
   * Sends a typed turn, repeating it with the same `clientTurnId` after a
   * network failure or a retryable `408` or `5xx`: after 1 s, then after 3 s,
   * each time at least as long as a `Retry-After` asks. When `Retry-After`
   * asks for more than 10 s, it does not wait and rejects with that error. It
   * resolves when the server accepts the turn and rejects with a
   * `TackKitError` when the server refuses it, also after
   * {@link ConversationSession.close}; a turn that settles after close
   * changes no state. A `pageContext` that cannot be encoded as JSON is a
   * caller error: the turn is not sent and it rejects at once with the
   * `TypeError` of `JSON.stringify`.
   */
  sendText(text: string, options?: SendOptions): Promise<TurnAccepted>;
  /**
   * Sends an intent turn. It settles as {@link ConversationSession.sendText}
   * does.
   */
  sendIntent(
    intent: string,
    options?: SendIntentOptions,
  ): Promise<TurnAccepted>;
  /**
   * Answers an open card with one of its actions. It settles as
   * {@link ConversationSession.sendText} does.
   *
   * A card listed in `answeringCards` is busy: answering it again rejects with
   * a plain `Error` and sends nothing. An accepted answer keeps the card busy
   * until the log shows it, but only while the session follows the log
   * (`connecting` or `open`). In any other state the card is freed as soon
   * as the request settles, and a session that fails later frees it then.
   */
  answerCard(
    cardId: string,
    action: string,
    options?: AnswerCardOptions,
  ): Promise<TurnAccepted>;
  /**
   * Tells whether {@link ConversationSession.retryTurn} can send a failed
   * turn again: its error is retryable and its content is at hand. A typed
   * turn's text is in the log. An intent's `args` are not, so an intent can
   * be retried only by the session that sent it. A card answer never can.
   * It reads the published timeline and notifies no listener, so a render
   * may call it.
   */
  canRetry(turnId: string): boolean;
  /**
   * Sends the content of a failed turn again as a new turn. It rejects with
   * a plain `Error` when {@link ConversationSession.canRetry} is false, and
   * otherwise settles as {@link ConversationSession.sendText} does.
   */
  retryTurn(turnId: string): Promise<TurnAccepted>;
  /**
   * Cancels a turn. It rejects with a `TackKitError` when the server refuses;
   * {@link ConversationSession.close} does not abort it.
   */
  cancelTurn(turnId: string): Promise<CancelResult>;
  /**
   * Archives the conversation. It rejects with a `TackKitError` when the
   * server refuses; {@link ConversationSession.close} does not abort it, and
   * an answer that arrives after close changes no state.
   */
  archive(): Promise<Conversation>;
}

// CONTRACT.md §8.7 gives up a stream after 40 s without bytes; every other
// request the receive loop waits for gets the same limit.
const IDLE_TIMEOUT_MS = 40_000;
const RECONNECT_DELAYS_MS = [1000, 3000, 10_000] as const;
const RATE_LIMIT_DELAY_MS = 10_000;
const JITTER = 0.2;
// The contract's maximum page size; a server with a lower one clamps it (§2.7).
const EVENTS_PAGE_MAX = 500;
const POST_RETRY_DELAYS_MS = [1000, 3000] as const;
const POST_WAIT_MAX_MS = 10_000;
const MAX_TIMER_MS = 2 ** 31 - 1;

interface RememberedIntent {
  readonly intent: string;
  readonly args?: Readonly<Record<string, JsonValue>>;
  readonly label?: string;
}

function randomId(): string {
  // `randomUUID` needs a secure context in browsers; this does not.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join(
    '',
  );
}

function asTackKitError(error: unknown): TackKitError {
  return error instanceof TackKitError
    ? error
    : clientError('network', 'The connection failed.', error);
}

/**
 * Tells whether a failed connection attempt is worth repeating with the
 * backoff of CONTRACT.md §8.7.
 */
function isTransient(error: TackKitError): boolean {
  return (
    (error.code === 'network' && error.status === 0) ||
    error.status >= 500 ||
    error.status === 408
  );
}

class Session implements ConversationSession {
  readonly conversationId: string;
  readonly timeline: Pick<TimelineStore, 'getSnapshot' | 'subscribe'>;

  private readonly client: ChatClient;
  private readonly transport: Transport;
  private readonly options: SessionOptions;
  private readonly store: TimelineStore;
  private readonly listeners = new Set<() => void>();
  private readonly intents = new Map<string, RememberedIntent>();
  /** The cards whose answer request is in flight. */
  private readonly postingCards = new Set<string>();
  /**
   * The turns a record read so far names, whether the reader applied it or
   * skipped it. A turn's first record opens it (CONTRACT.md §5.2), so a sent
   * turn named here but missing from `clientTurns` started with a record the
   * reader skipped, and the log will never show it.
   */
  private readonly namedTurns = new Set<string>();
  private state: SessionState = {
    connection: 'idle',
    archived: false,
    sentTurns: [],
    answeringCards: [],
  };

  private loop: AbortController | undefined;
  private cursor = 0;
  /** The replay boundary of CONTRACT.md §8.6; undefined until captured. */
  private boundary: number | undefined;
  /**
   * The `lastSeq` a response reported together with `archived: true`.
   * Nothing is appended after an archive, so it is the end of the log.
   */
  private finalSeq: number | undefined;
  private wake: (() => void) | undefined;
  /** Set when the loop was woken while it was not waiting between polls. */
  private woken = false;
  /** The snapshot the app last saw, kept once the session is closed. */
  private closedTimeline: Timeline | undefined;

  constructor(
    client: ChatClient,
    transport: Transport,
    conversation: Conversation | string,
    options: SessionOptions,
  ) {
    this.client = client;
    this.transport = transport;
    this.options = options;
    this.store = createTimelineStore(
      options.schedule === undefined ? {} : { schedule: options.schedule },
    );
    this.timeline = {
      getSnapshot: () => this.closedTimeline ?? this.store.getSnapshot(),
      subscribe: (listener) =>
        this.store.subscribe(() => {
          if (!this.isClosed()) guarded(listener);
        }),
    };
    this.store.subscribe(() => {
      this.prune();
    });
    if (typeof conversation === 'string') {
      this.conversationId = conversation;
    } else {
      this.conversationId = conversation.id;
      this.capture(conversation);
    }
  }

  getState(): SessionState {
    return this.state;
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  start(): void {
    const { connection } = this.state;
    if (connection !== 'idle' && connection !== 'failed') return;
    const loop = new AbortController();
    this.loop = loop;
    const removeFatalListener = this.transport.onFatal((error) => {
      if (this.loop === loop) this.fail(error);
    });
    // CONTRACT.md §1.5: read /health once at startup. The session does not
    // wait for it; a mismatch stops the transport and reaches the listener.
    void this.client.health().catch(() => undefined);
    void this.run(loop.signal).finally(removeFatalListener);
  }

  close(): void {
    if (this.isClosed()) return;
    this.loop?.abort();
    this.closedTimeline = this.store.getSnapshot();
    this.setState({ connection: 'closed' }, true);
  }

  sendText(text: string, options: SendOptions = {}): Promise<TurnAccepted> {
    const clientTurnId = this.newId();
    return this.submit({ clientTurnId, source: 'text', text }, () =>
      this.client.submitTurn(this.conversationId, {
        clientTurnId,
        text,
        ...pageContextOf(options),
      }),
    );
  }

  sendIntent(
    intent: string,
    options: SendIntentOptions = {},
  ): Promise<TurnAccepted> {
    const clientTurnId = this.newId();
    const { args, label } = options;
    this.intents.set(clientTurnId, {
      intent,
      ...(args === undefined ? {} : { args }),
      ...(label === undefined ? {} : { label }),
    });
    return this.submit(
      {
        clientTurnId,
        source: 'intent',
        intent,
        ...(label === undefined ? {} : { label }),
      },
      () =>
        this.client.submitIntent(this.conversationId, {
          clientTurnId,
          intent,
          ...(args === undefined ? {} : { args }),
          ...pageContextOf(options),
        }),
    ).catch((error: unknown) => {
      this.intents.delete(clientTurnId);
      throw error;
    });
  }

  async answerCard(
    cardId: string,
    action: string,
    options: AnswerCardOptions = {},
  ): Promise<TurnAccepted> {
    this.refuseWhenClosed();
    if (this.state.answeringCards.includes(cardId)) {
      // One answer at a time, so a failure of one request can never free a
      // card that another request has answered.
      throw new Error(`Card ${cardId} is already being answered.`);
    }
    const clientTurnId = this.newId();
    const { args } = options;
    this.postingCards.add(cardId);
    this.setState({
      answeringCards: [...this.state.answeringCards, cardId],
    });
    try {
      const accepted = await this.post(() =>
        this.client.answerCard(this.conversationId, cardId, {
          clientTurnId,
          action,
          ...(args === undefined ? {} : { args }),
          ...pageContextOf(options),
        }),
      );
      if (this.isFollowing()) {
        // The card stays busy until the log shows its answer.
        this.nudge();
      } else {
        // No log will show the answer, so nothing else would free the card.
        this.setState({
          answeringCards: this.state.answeringCards.filter(
            (id) => id !== cardId,
          ),
        });
      }
      return accepted;
    } catch (error) {
      this.setState({
        answeringCards: this.state.answeringCards.filter((id) => id !== cardId),
      });
      throw this.refused(error);
    } finally {
      this.postingCards.delete(cardId);
    }
  }

  canRetry(turnId: string): boolean {
    return this.retryOf(turnId) !== undefined;
  }

  retryTurn(turnId: string): Promise<TurnAccepted> {
    const retry = this.retryOf(turnId);
    if (retry === undefined) {
      return Promise.reject(
        new Error(`Turn ${turnId} cannot be retried by this session.`),
      );
    }
    return retry();
  }

  cancelTurn(turnId: string): Promise<CancelResult> {
    return this.client.cancelTurn(this.conversationId, turnId);
  }

  async archive(): Promise<Conversation> {
    const conversation = await this.client.archiveConversation(
      this.conversationId,
    );
    if (conversation.archived) this.setState({ archived: true });
    this.nudge();
    return conversation;
  }

  // State ---------------------------------------------------------------------

  private setState(patch: Partial<SessionState>, clearError = false): void {
    // A closed session is silent; requests that finish later change nothing.
    if (this.isClosed()) return;
    const { error, ...rest } = { ...this.state, ...patch };
    const next: SessionState =
      clearError || error === undefined ? rest : { ...rest, error };
    const previous = this.state;
    if (
      next.connection === previous.connection &&
      next.error === previous.error &&
      next.archived === previous.archived &&
      next.sentTurns === previous.sentTurns &&
      next.answeringCards === previous.answeringCards
    ) {
      return;
    }
    this.state = next;
    for (const listener of [...this.listeners]) guarded(listener);
  }

  private report(error: TackKitError): void {
    const { onError } = this.options;
    if (onError !== undefined && !this.isClosed()) {
      guarded(() => {
        onError(error);
      });
    }
  }

  private fail(error: TackKitError): void {
    if (this.isClosed()) return;
    this.loop?.abort();
    // No log will show an accepted answer now, so nothing else would free
    // its card; an answer still on its way frees its card when it settles.
    this.setState({
      connection: 'failed',
      error,
      answeringCards: this.state.answeringCards.filter((cardId) =>
        this.postingCards.has(cardId),
      ),
    });
    this.report(error);
  }

  // Methods, because the state changes while a caller awaits and TypeScript
  // would otherwise keep an earlier check's result.
  private isClosed(): boolean {
    return this.state.connection === 'closed';
  }

  /** True while a receive loop runs, so the log will show what was sent. */
  private isFollowing(): boolean {
    const { connection } = this.state;
    return connection === 'connecting' || connection === 'open';
  }

  /**
   * Ends the wait between two polls, or the next one when a poll is in
   * flight, so that polling picks up a change at once.
   */
  private nudge(): void {
    if (this.wake === undefined) this.woken = true;
    else this.wake();
  }

  /**
   * Refuses a new turn after close: the server would run it and this
   * session, which shows nothing any more, would never show it.
   */
  private refuseWhenClosed(): void {
    if (this.isClosed()) throw new Error('The session is closed.');
  }

  private newId(): string {
    return (this.options.createId ?? randomId)();
  }

  /** Takes what a `Conversation` says about the log: its end and its archive flag. */
  private capture(conversation: Conversation): void {
    this.boundary ??= conversation.lastSeq;
    if (conversation.archived) {
      this.finalSeq = conversation.lastSeq;
      if (!this.state.archived) this.setState({ archived: true });
    }
  }

  /**
   * Drops the optimistic state that the published timeline now shows, and
   * the intents that can no longer be retried.
   */
  private prune(): void {
    const timeline = this.store.getSnapshot();
    for (const clientTurnId of this.intents.keys()) {
      const turnId = timeline.clientTurns[clientTurnId];
      if (turnId !== undefined && isSettledForGood(timeline, turnId)) {
        this.intents.delete(clientTurnId);
      }
    }
    const { sentTurns, answeringCards } = this.state;
    const unseen = sentTurns.filter((turn) => !this.isLogged(turn));
    const busy = answeringCards.filter((cardId) =>
      isOpenCard(timeline, cardId),
    );
    if (
      unseen.length !== sentTurns.length ||
      busy.length !== answeringCards.length
    ) {
      this.setState({ sentTurns: unseen, answeringCards: busy });
    }
  }

  /** True when the log has shown the turn, or never will. */
  private isLogged(turn: SentTurn): boolean {
    return (
      Object.hasOwn(this.store.getSnapshot().clientTurns, turn.clientTurnId) ||
      (turn.turnId !== undefined && this.namedTurns.has(turn.turnId))
    );
  }

  // Sending -------------------------------------------------------------------

  private async submit(
    turn: OptimisticTurn,
    send: () => Promise<TurnAccepted>,
  ): Promise<TurnAccepted> {
    this.refuseWhenClosed();
    const { clientTurnId } = turn;
    this.setState({
      sentTurns: [...this.state.sentTurns, { ...turn, status: 'sending' }],
    });
    try {
      const accepted = await this.post(send);
      this.setState({
        sentTurns: this.state.sentTurns
          .map((sent): SentTurn =>
            sent.clientTurnId === clientTurnId
              ? { ...sent, status: 'sent', turnId: accepted.turnId }
              : sent,
          )
          .filter(
            (sent) =>
              sent.clientTurnId !== clientTurnId || !this.isLogged(sent),
          ),
      });
      // When the log showed the turn before this response, it is already
      // gone from the list and stays gone.
      this.nudge();
      return accepted;
    } catch (error) {
      this.setState({
        sentTurns: this.state.sentTurns.filter(
          (sent) => sent.clientTurnId !== clientTurnId,
        ),
      });
      throw this.refused(error);
    }
  }

  /**
   * Sends a turn, repeating it after a network or server failure that the
   * error calls retryable. Every attempt carries the same `clientTurnId`, so
   * the server never creates the turn twice (CONTRACT.md §7.4). Closing the
   * session does not stop it: the caller is owed the server's answer.
   */
  private async post(send: () => Promise<TurnAccepted>): Promise<TurnAccepted> {
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await send();
      } catch (error) {
        const scheduled = POST_RETRY_DELAYS_MS[attempt];
        if (
          scheduled === undefined ||
          !(error instanceof TackKitError) ||
          !isTransient(error) ||
          !error.retryable
        ) {
          throw error;
        }
        // §7.9: a 503 may say how long the server needs. Someone waits for
        // this promise, so a longer wait is handed back to them as the error.
        const delay = Math.max(scheduled, error.retryAfterMs ?? 0);
        if (delay > POST_WAIT_MAX_MS) throw error;
        await this.sleep(delay);
      }
    }
  }

  /** Acts on a refused turn and returns the error to reject with. */
  private refused(error: unknown): unknown {
    if (error instanceof TackKitError) {
      if (error.code === 'conversation_archived') {
        this.setState({ archived: true });
        this.nudge();
      }
      // The same id was sent with other content: a bug in the caller.
      if (error.code === 'idempotency_conflict') this.report(error);
    }
    return error;
  }

  private retryOf(turnId: string): (() => Promise<TurnAccepted>) | undefined {
    // The published snapshot is what the app shows; publishing here would
    // notify listeners while a render calls `canRetry`.
    const timeline = this.store.getSnapshot();
    const retryable = timeline.items.some(
      (item) =>
        item.kind === 'error' && item.turnId === turnId && item.retryable,
    );
    if (!retryable) return undefined;
    for (const item of timeline.items) {
      if (
        item.kind === 'message' &&
        item.role === 'user' &&
        item.turnId === turnId
      ) {
        const { text } = item;
        return () => this.sendText(text);
      }
    }
    for (const [clientTurnId, remembered] of this.intents) {
      if (timeline.clientTurns[clientTurnId] === turnId) {
        const { intent, ...options } = remembered;
        return () => this.sendIntent(intent, options);
      }
    }
    return undefined;
  }

  // Receiving -----------------------------------------------------------------

  private async run(signal: AbortSignal): Promise<void> {
    let failures = 0;
    let wasReset = false;
    this.setState({ connection: 'connecting' }, true);
    while (!isAborted(signal)) {
      let delay: number;
      // Only the wait between two polls may be cut short by a send. A
      // reconnect delay is owed to the server (§8.7).
      let polling = false;
      try {
        if (this.boundary === undefined) {
          const conversation = await bounded(signal, (limited) =>
            this.client.getConversation(this.conversationId, limited),
          );
          if (isAborted(signal)) return;
          this.capture(conversation);
        }
        if (this.atEnd()) {
          this.setState({ connection: 'ended' }, true);
          return;
        }
        if (this.state.archived || this.options.transport === 'poll') {
          // This read sees every change made so far.
          this.woken = false;
          await this.readPages(signal);
          if (isAborted(signal)) return;
          failures = 0;
          if (this.atEnd()) {
            this.setState({ connection: 'ended' }, true);
            return;
          }
          this.setState({ connection: 'open' }, true);
          delay = this.pollDelay();
          polling = true;
        } else {
          await this.readStream(signal, () => {
            failures = 0;
          });
          if (isAborted(signal)) return;
          // The server closed the stream, which is not an error (§8.5). An
          // archived conversation is finished through its pages at once.
          delay = this.isArchived() ? 0 : this.backoff(failures);
          failures += 1;
          this.setState({ connection: 'connecting' }, true);
        }
      } catch (error) {
        if (isAborted(signal)) return;
        const problem = asTackKitError(error);
        if (problem.code === 'cursor_ahead') {
          this.reset();
          // A server that keeps refusing a cursor of its own log would
          // otherwise be asked again without a pause (§8.7).
          if (!wasReset) {
            wasReset = true;
            continue;
          }
          delay = this.backoff(failures);
          failures += 1;
        } else if (!problem.retryable) {
          // §8.7: an error body that calls the failure permanent overrides
          // the status, as it does for a turn (§7.4).
          this.fail(problem);
          return;
        } else if (problem.status === 429) {
          // A Retry-After of 0 must not turn into a reconnect loop.
          delay = Math.max(
            problem.retryAfterMs ?? RATE_LIMIT_DELAY_MS,
            RECONNECT_DELAYS_MS[0],
          );
        } else if (isTransient(problem)) {
          // §7.9: a 503 may say how long the server needs.
          delay = Math.max(this.backoff(failures), problem.retryAfterMs ?? 0);
          failures += 1;
        } else {
          this.fail(problem);
          return;
        }
        this.setState({ connection: 'connecting', error: problem });
      }
      await this.sleep(delay, signal, polling);
    }
  }

  // A method, because the flag changes while the loop awaits and TypeScript
  // would otherwise keep an earlier check's result.
  private isArchived(): boolean {
    return this.state.archived;
  }

  /** True when the conversation is archived and every record is applied. */
  private atEnd(): boolean {
    return this.finalSeq !== undefined && this.cursor >= this.finalSeq;
  }

  /**
   * Forgets the timeline after `cursor_ahead`: the server holds a different
   * log than this session (CONTRACT.md §8.6). The loop then reads the
   * conversation again for a new boundary and attaches from 0.
   */
  private reset(): void {
    this.cursor = 0;
    this.boundary = undefined;
    this.finalSeq = undefined;
    this.store.reset();
    this.namedTurns.clear();
    // A turn or an answer the old log accepted may not exist in the new one.
    // Only requests still in flight keep their optimistic state.
    this.setState({
      archived: false,
      sentTurns: this.state.sentTurns.filter(
        (turn) => turn.status === 'sending',
      ),
      answeringCards: this.state.answeringCards.filter((cardId) =>
        this.postingCards.has(cardId),
      ),
    });
  }

  private backoff(failures: number): number {
    const base = RECONNECT_DELAYS_MS[failures] ?? RECONNECT_DELAYS_MS[2];
    const random = (this.options.random ?? Math.random)();
    return Math.round(base * (1 - JITTER + 2 * JITTER * random));
  }

  private pollDelay(): number {
    this.store.flush();
    const timeline = this.store.getSnapshot();
    const active =
      timeline.openRunId !== undefined ||
      this.state.sentTurns.length > 0 ||
      this.state.answeringCards.length > 0;
    return active
      ? (this.options.pollActiveMs ?? 1500)
      : (this.options.pollIdleMs ?? 20_000);
  }

  /**
   * Waits, ending early when the signal aborts. The wait between two polls
   * is `wakeable`: {@link Session.nudge} ends it, so polling picks a change
   * up at once.
   */
  private sleep(
    ms: number,
    signal?: AbortSignal,
    wakeable = false,
  ): Promise<void> {
    if (ms <= 0 || signal?.aborted === true) return Promise.resolve();
    if (wakeable && this.woken) {
      this.woken = false;
      return Promise.resolve();
    }
    // A longer delay overflows the timer and fires at once.
    const wait = Math.min(ms, MAX_TIMER_MS);
    return new Promise((resolve) => {
      const done = (): void => {
        clearTimeout(timer);
        signal?.removeEventListener('abort', done);
        if (this.wake === done) this.wake = undefined;
        resolve();
      };
      const timer = setTimeout(done, wait);
      signal?.addEventListener('abort', done);
      if (wakeable) this.wake = done;
    });
  }

  private async readStream(
    signal: AbortSignal,
    onRecordFrame: () => void,
  ): Promise<void> {
    const connection = new AbortController();
    const either = AbortSignal.any([signal, connection.signal]);
    let idle: ReturnType<typeof setTimeout> | undefined;
    const watch = (): void => {
      clearTimeout(idle);
      idle = setTimeout(() => {
        connection.abort();
      }, IDLE_TIMEOUT_MS);
    };
    try {
      const response = await bounded(either, (limited) =>
        this.client.openStream(this.conversationId, this.cursor, limited),
      );
      const { body } = response;
      if (body === null) return;
      const reader = body.getReader();
      // A fetch that ignores its signal never ends a pending read; cancelling
      // the body does, so the idle limit and close hold whatever fetch does.
      either.addEventListener(
        'abort',
        () => {
          reader.cancel().catch(() => undefined);
        },
        { once: true },
      );
      watch();
      this.setState({ connection: 'open' }, true);
      const decoder = new TextDecoder();
      const frames: SseFrame[] = [];
      const parser = createSseParser((frame) => {
        frames.push(frame);
      });
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          // A body cancelled above ends as if the server had closed it.
          either.throwIfAborted();
          return;
        }
        watch();
        const intact = parser.feed(decoder.decode(value, { stream: true }));
        if (intact && frames.length === 0) continue;
        // Filling a gap can take longer than the idle limit, and the stream
        // is not read meanwhile, so the watch pauses; each page request has
        // its own limit.
        clearTimeout(idle);
        for (const frame of frames.splice(0)) {
          await this.takeFrame(frame, either, onRecordFrame);
        }
        // The frames before the broken one still count.
        if (!intact) this.refuseFrame('A stream frame is too long.');
        watch();
      }
    } catch (error) {
      if (isAborted(connection.signal) && !isAborted(signal)) {
        throw clientError('network', 'The stream was silent for 40 s.', error);
      }
      throw error;
    } finally {
      clearTimeout(idle);
      // Releases the response when the loop left it early.
      connection.abort();
    }
  }

  /**
   * Gives up the stream over a protocol error (CONTRACT.md §8.3).
   * Reconnecting from the cursor fetches the record the frame should have
   * carried.
   */
  private refuseFrame(message: string): never {
    this.report(clientError('invalid_event', message));
    throw clientError('network', message);
  }

  private async takeFrame(
    frame: SseFrame,
    signal: AbortSignal,
    onRecordFrame: () => void,
  ): Promise<void> {
    // Frames of one chunk wait their turn; after close or a failure, and in
    // a loop that a restart replaced, none of them may reach the app.
    signal.throwIfAborted();
    if (!isRecordFrame(frame)) return;
    const seq = frameSeq(frame);
    if (seq === undefined) {
      this.refuseFrame('A stream frame has no usable id.');
    }
    onRecordFrame();
    let event: unknown;
    try {
      event = JSON.parse(frame.data);
    } catch {
      event = undefined;
    }
    const record = decodeEvent(seq, event);
    if (this.take(record, event) !== 'gap') return;
    if (!(await this.fill(seq, signal))) {
      throw clientError(
        'network',
        `The records before ${String(seq)} could not be read.`,
      );
    }
    this.take(record, event);
  }

  /**
   * Reads the records between the cursor and a record that arrived early
   * (CONTRACT.md §8.6).
   *
   * @returns True when the cursor reached the record just before `seq`.
   */
  private async fill(seq: number, signal: AbortSignal): Promise<boolean> {
    for (;;) {
      const before = this.cursor;
      const page = await this.readPage(signal);
      if (this.cursor >= seq - 1) return true;
      if (!page.hasMore || this.cursor === before) return false;
    }
  }

  /** Reads pages from the cursor until the server has no more. */
  private async readPages(signal: AbortSignal): Promise<void> {
    for (;;) {
      const before = this.cursor;
      const page = await this.readPage(signal);
      if (!page.hasMore) return;
      if (this.cursor === before) {
        throw clientError('network', 'An events page did not move the cursor.');
      }
    }
  }

  private async readPage(signal: AbortSignal): Promise<EventsPage> {
    const page = await bounded(signal, (limited) =>
      this.client.getEvents(
        this.conversationId,
        {
          after: this.cursor,
          limit: this.client.limits?.eventsPageMax ?? EVENTS_PAGE_MAX,
        },
        limited,
      ),
    );
    for (const record of page.events as readonly unknown[]) {
      // An app callback may close the session between two records.
      signal.throwIfAborted();
      // A record past a gap is never applied; the next page starts there.
      const raw = isObject(record) ? record.event : undefined;
      if (this.take(decodeRecord(record), raw) === 'gap') break;
    }
    if (page.archived) {
      this.finalSeq = page.lastSeq;
      if (!this.state.archived) this.setState({ archived: true });
    }
    return page;
  }

  /**
   * Applies one record with the receive algorithm of CONTRACT.md §8.6.
   *
   * @param record - The decoded record.
   * @param event - The record's event as it arrived, read only for the turn
   *   it names, even when it failed to decode.
   */
  private take(
    record: DecodedRecord,
    event: unknown,
  ): 'taken' | 'duplicate' | 'gap' {
    // Noted before the record is applied, because applying it publishes the
    // timeline and that drops the sent turns the log accounts for. A record
    // past a gap does not count yet: the turn's first record may still be
    // in the gap.
    const named = namedTurn(event);
    if (named !== undefined && (record.seq ?? Infinity) <= this.cursor + 1) {
      this.namedTurns.add(named);
    }
    const outcome = this.store.applyDecoded(record);
    if (outcome.result === 'gap' || outcome.result === 'duplicate') {
      return outcome.result;
    }
    if (record.seq !== undefined) this.cursor = record.seq;
    if (outcome.reported) {
      const where =
        record.seq === undefined ? 'A record' : `Record ${String(record.seq)}`;
      this.report(
        clientError(
          'invalid_event',
          `${where}: ${outcome.issue ?? 'broke a rule'}`,
        ),
      );
    }
    if (record.kind !== 'invalid') {
      const { seq, event } = record;
      const { onEvent } = this.options;
      // An app callback or `onError` may have closed the session meanwhile.
      if (outcome.app && onEvent !== undefined && !this.isClosed()) {
        const live = seq > (this.boundary ?? 0);
        guarded(() => {
          onEvent({ seq, event, live });
        });
      }
      if (
        record.kind === 'event' &&
        record.notice?.name === 'tack-kit.conversation_archived' &&
        outcome.result === 'applied' &&
        !this.state.archived
      ) {
        this.setState({ archived: true });
      }
    }
    return 'taken';
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Returns the turn a raw event names: the `runId` of a run event, or the
 * `turnId` in the value of a library CUSTOM event such as `turn_queued`.
 */
function namedTurn(event: unknown): string | undefined {
  if (!isObject(event)) return undefined;
  if (typeof event.runId === 'string') return event.runId;
  const { name, value } = event;
  if (
    event.type === 'CUSTOM' &&
    typeof name === 'string' &&
    name.startsWith('tack-kit.') &&
    isObject(value) &&
    typeof value.turnId === 'string'
  ) {
    return value.turnId;
  }
  return undefined;
}

function pageContextOf(options: SendOptions): {
  pageContext?: Record<string, JsonValue>;
} {
  return options.pageContext === undefined
    ? {}
    : { pageContext: { ...options.pageContext } };
}

/**
 * Tells whether a turn has ended in a way no retry can follow: it succeeded,
 * was cancelled, or failed with an error that is not retryable.
 */
function isSettledForGood(timeline: Timeline, turnId: string): boolean {
  const status = timeline.turns[turnId];
  if (status === 'succeeded' || status === 'cancelled') return true;
  return (
    status === 'failed' &&
    !timeline.items.some(
      (item) =>
        item.kind === 'error' && item.turnId === turnId && item.retryable,
    )
  );
}

/**
 * Runs a request the receive loop waits for with the idle limit of
 * CONTRACT.md §8.7. The wait ends at the limit or when `signal` aborts even
 * if the request ignores its own signal, as a custom `fetch` or a stuck token
 * provider may.
 *
 * @param signal - Ends the wait with its abort reason.
 * @param request - Sends the request with a signal that also aborts at the limit.
 * @returns The request's result.
 * @throws TackKitError `network` when the limit passes first.
 */
async function bounded<T>(
  signal: AbortSignal,
  request: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  const limit = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stop: (() => void) | undefined;
  const ended = new Promise<never>((_resolve, reject) => {
    stop = (): void => {
      reject(signal.reason as Error);
    };
    signal.addEventListener('abort', stop);
    timer = setTimeout(() => {
      reject(clientError('network', 'The server did not answer in 40 s.'));
      limit.abort();
    }, IDLE_TIMEOUT_MS);
  });
  try {
    signal.throwIfAborted();
    return await Promise.race([
      request(AbortSignal.any([signal, limit.signal])),
      ended,
    ]);
  } finally {
    clearTimeout(timer);
    if (stop !== undefined) signal.removeEventListener('abort', stop);
  }
}

function isOpenCard(timeline: Timeline, cardId: string): boolean {
  const card = timeline.items.find(
    (item) => item.kind === 'card' && item.id === cardId,
  );
  // A card the timeline has not drawn yet is still waiting for its answer.
  return (
    card === undefined ||
    (card.kind === 'card' && card.content.state === 'open')
  );
}

// TypeScript narrows `signal.aborted` after a check and does not see that an
// await can change it, so checks after an await read it through this function.
function isAborted(signal: AbortSignal): boolean {
  return signal.aborted;
}

/** Runs an app callback so that its failure cannot break the receive loop. */
function guarded(callback: () => void): void {
  try {
    callback();
  } catch (error) {
    queueMicrotask(() => {
      throw error;
    });
  }
}

/**
 * Creates a session for one conversation. Apps call
 * `ChatClient.createSession` instead.
 *
 * @param client - The routes to use.
 * @param transport - The transport behind `client`, watched for a contract mismatch.
 * @param conversation - The conversation, or only its id.
 * @param options - The session's options.
 * @returns An idle session.
 */
export function createConversationSession(
  client: ChatClient,
  transport: Transport,
  conversation: Conversation | string,
  options: SessionOptions,
): ConversationSession {
  return new Session(client, transport, conversation, options);
}
