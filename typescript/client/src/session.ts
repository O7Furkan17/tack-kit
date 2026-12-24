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
  type SendNowResult,
  type TailPage,
  TimelineBuilder,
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
 * Where a session stands. `open` also means that polling works, `ended` that
 * the conversation is archived and fully read, and `failed` that `error` says
 * why.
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
   * Turns to draw until the log shows them; pass them to `withOptimisticTurns`.
   */
  readonly sentTurns: readonly SentTurn[];
  /** Cards whose answer this session has sent and the log does not show yet. */
  readonly answeringCards: readonly string[];
  /**
   * The replay boundary (CONTRACT.md §8.6): records up to this `seq` count as
   * replayed, later ones as live. Taken from the conversation the session was
   * created with or first reads, and again after a `cursor_ahead` reset.
   * Undefined until then.
   */
  readonly replayedTo: number | undefined;
}

/** An event for the app: an app `CUSTOM` event or an event of unknown type. */
export interface AppEvent {
  readonly seq: number;
  /** The decoded event, or the event of a type the reader does not know. */
  readonly event: DecodedEvent | UnknownEvent;
  /**
   * False for a record already in the log when the session first attached
   * (CONTRACT.md §8.6).
   */
  readonly live: boolean;
}

/** Options of a session. */
export interface SessionOptions {
  /**
   * Follow the log over SSE, or by polling `GET …/events`. Defaults to
   * `stream`.
   */
  readonly transport?: 'stream' | 'poll';
  /** Receives app `CUSTOM` events and events of unknown type. */
  readonly onEvent?: (event: AppEvent) => void;
  /**
   * Receives skipped records, unusable frames, the reason the session failed
   * and an `idempotency_conflict`.
   */
  readonly onError?: (error: TackKitError) => void;
  /** When the timeline publishes; see `createTimelineStore`. */
  readonly schedule?: FlushScheduler;
  /** The polling interval while a turn runs or waits. Defaults to 1500 ms. */
  readonly pollActiveMs?: number;
  /** The polling interval while nothing runs. Defaults to 20 000 ms. */
  readonly pollIdleMs?: number;
  /**
   * Returns a number in [0, 1) for the reconnect jitter. Defaults to
   * `Math.random`.
   */
  readonly random?: () => number;
  /** Creates a `clientTurnId`. Defaults to 32 random hex digits. */
  readonly createId?: () => string;
  /**
   * How many runs to reach back first, from the end of the log; the read
   * starts at a clean start, so it may hold more. Earlier ones come with
   * {@link ConversationSession.loadEarlier} (CONTRACT.md §7.6). Defaults to
   * 20; a fraction rounds down and a value below 1 counts as 1. `Infinity`
   * reads the whole log.
   */
  readonly initialTurns?: number;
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
  /**
   * The label of the capability the user picked, drawn until the log answers.
   */
  readonly label?: string;
}

/** Options of {@link ConversationSession.answerCard}. */
export interface AnswerCardOptions extends SendOptions {
  /** The answer's arguments, which the server checks against the card kind. */
  readonly args?: Readonly<Record<string, JsonValue>>;
}

/**
 * One conversation kept up to date (CONTRACT.md §8.6, §8.7), with the turns
 * this tab has sent.
 */
export interface ConversationSession {
  /** The conversation this session follows. */
  readonly conversationId: string;
  /** The conversation's timeline, shaped for `useSyncExternalStore`. */
  readonly timeline: Pick<TimelineStore, 'getSnapshot' | 'subscribe'>;
  /** The current state. The same object is returned until it changes. */
  getState(): SessionState;
  /**
   * Calls `listener` after each state change; returns the unsubscribe function.
   */
  subscribe(listener: () => void): () => void;
  /** Starts following the log. Also restarts a failed session. */
  start(): void;
  /**
   * Stops following the log for good. Requests already sent still settle; a
   * turn or card answer asked for later rejects.
   */
  close(): void;
  /**
   * Sends a typed turn and resolves once the server accepts it. Transient
   * failures are retried after 1 s and 3 s with the same `clientTurnId`; a
   * `Retry-After` above 10 s rejects instead.
   */
  sendText(text: string, options?: SendOptions): Promise<TurnAccepted>;
  /**
   * Sends an intent turn. Settles as {@link ConversationSession.sendText} does.
   */
  sendIntent(
    intent: string,
    options?: SendIntentOptions,
  ): Promise<TurnAccepted>;
  /**
   * Answers an open card. Settles as {@link ConversationSession.sendText} does,
   * and rejects while the card is in `answeringCards`.
   */
  answerCard(
    cardId: string,
    action: string,
    options?: AnswerCardOptions,
  ): Promise<TurnAccepted>;
  /**
   * Tells whether {@link ConversationSession.retryTurn} can resend a failed
   * turn. Only the session that sent an intent can retry it; a card answer
   * never can. Safe to call during a render.
   */
  canRetry(turnId: string): boolean;
  /**
   * Sends a failed turn's content again as a new turn. Rejects when
   * {@link ConversationSession.canRetry} is false.
   */
  retryTurn(turnId: string): Promise<TurnAccepted>;
  /** Cancels a turn. {@link ConversationSession.close} does not abort it. */
  cancelTurn(turnId: string): Promise<CancelResult>;
  /**
   * Reads the turns before the first one the timeline holds and puts them in
   * front (CONTRACT.md §8.6). Does nothing while `timeline.after` is 0. Their
   * app events do not go to `onEvent`. Resolves without a change when the
   * session closes or reads the log again meanwhile.
   */
  loadEarlier(): Promise<void>;
  /**
   * Sends the queued text turn `turnId` and every queued text turn before it
   * now, together (CONTRACT.md §7.5).
   */
  sendNow(turnId: string): Promise<SendNowResult>;
  /**
   * Archives the conversation. {@link ConversationSession.close} does not abort
   * it.
   */
  archive(): Promise<Conversation>;
}

// CONTRACT.md §8.7.
const IDLE_TIMEOUT_MS = 40_000;
const RECONNECT_DELAYS_MS = [1000, 3000, 10_000] as const;
const RATE_LIMIT_DELAY_MS = 10_000;
const JITTER = 0.2;
const EVENTS_PAGE_MAX = 500;
const DEFAULT_INITIAL_TURNS = 20;

// The server refuses a `turns` that is not a positive integer with 422.
function initialTurns(turns: number | undefined): number {
  if (turns === undefined || Number.isNaN(turns)) return DEFAULT_INITIAL_TURNS;
  if (turns === Infinity) return turns;
  return Math.min(Number.MAX_SAFE_INTEGER, Math.max(1, Math.floor(turns)));
}
const POST_RETRY_DELAYS_MS = [1000, 3000] as const;
const POST_WAIT_MAX_MS = 10_000;
const MAX_TIMER_MS = 2 ** 31 - 1;

interface RememberedIntent {
  readonly intent: string;
  readonly args?: Readonly<Record<string, JsonValue>>;
  readonly label?: string;
}

function randomId(): string {
  // `randomUUID` needs a secure context in browsers.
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
  /** Turns named by any record read so far, even one the reader skipped. */
  private readonly namedTurns = new Set<string>();
  private state: SessionState = {
    connection: 'idle',
    archived: false,
    sentTurns: [],
    answeringCards: [],
    replayedTo: undefined,
  };

  private loop: AbortController | undefined;
  private loadingEarlier: Promise<void> | undefined;
  /** Set once the tail was read, so that an empty log is not read again. */
  private tailRead = false;
  /** Counts resets, so that a piece read before one is dropped. */
  private resets = 0;
  private cursor = 0;
  /** The replay boundary of CONTRACT.md §8.6; undefined until captured. */
  private boundary: number | undefined;
  /** The end of the log, known once the conversation is archived. */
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
    // Not awaited: a mismatch stops the transport and reaches the listener.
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
        // No log will show the answer, so the card is freed here.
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

  sendNow(turnId: string): Promise<SendNowResult> {
    return this.client.sendNow(this.conversationId, turnId);
  }

  async archive(): Promise<Conversation> {
    const conversation = await this.client.archiveConversation(
      this.conversationId,
    );
    if (conversation.archived) this.setState({ archived: true });
    this.nudge();
    return conversation;
  }

  private setState(patch: Partial<SessionState>, clearError = false): void {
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
      next.answeringCards === previous.answeringCards &&
      next.replayedTo === previous.replayedTo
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
    // No log will show an accepted answer now, so its card is freed here.
    this.setState({
      connection: 'failed',
      error,
      answeringCards: this.state.answeringCards.filter((cardId) =>
        this.postingCards.has(cardId),
      ),
    });
    this.report(error);
  }

  // A method, so that TypeScript does not narrow the state across an await.
  private isClosed(): boolean {
    return this.state.connection === 'closed';
  }

  /** True while a receive loop runs, so the log will show what was sent. */
  private isFollowing(): boolean {
    const { connection } = this.state;
    return connection === 'connecting' || connection === 'open';
  }

  /** Ends the current or the next wait between two polls. */
  private nudge(): void {
    if (this.wake === undefined) this.woken = true;
    else this.wake();
  }

  /** The server would run a turn that this session never shows. */
  private refuseWhenClosed(): void {
    if (this.isClosed()) throw new Error('The session is closed.');
  }

  private newId(): string {
    return (this.options.createId ?? randomId)();
  }

  private capture(conversation: Conversation): void {
    if (this.boundary === undefined) {
      this.boundary = conversation.lastSeq;
      this.setState({ replayedTo: this.boundary });
    }
    if (conversation.archived) {
      this.finalSeq = conversation.lastSeq;
      if (!this.state.archived) this.setState({ archived: true });
    }
  }

  /** Drops the optimistic state that the published timeline now shows. */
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
      // The log may have shown the turn before this response arrived.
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
   * Retries with the same `clientTurnId`, so the server never creates the turn
   * twice (CONTRACT.md §7.4). Closing the session does not stop it.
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
        // The caller is waiting, so a longer `Retry-After` is thrown back.
        const delay = Math.max(scheduled, error.retryAfterMs ?? 0);
        if (delay > POST_WAIT_MAX_MS) throw error;
        await this.sleep(delay);
      }
    }
  }

  private refused(error: unknown): unknown {
    if (error instanceof TackKitError) {
      if (error.code === 'conversation_archived') {
        this.setState({ archived: true });
        this.nudge();
      }
      // A bug in the caller: the id was sent before with other content.
      if (error.code === 'idempotency_conflict') this.report(error);
    }
    return error;
  }

  private retryOf(turnId: string): (() => Promise<TurnAccepted>) | undefined {
    // Not flushed: a render may call `canRetry`.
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

  async loadEarlier(): Promise<void> {
    this.loadingEarlier ??= this.readEarlier().finally(() => {
      this.loadingEarlier = undefined;
    });
    return this.loadingEarlier;
  }

  private async readEarlier(): Promise<void> {
    const loop = this.loop;
    const resets = this.resets;
    const before = this.store.getSnapshot().after + 1;
    if (before === 1 || loop === undefined) return;
    const signal = loop.signal;
    // A reset meanwhile, or a close, makes the piece belong to another log.
    const stale = (): boolean =>
      this.loop !== loop || isAborted(signal) || this.resets !== resets;
    let page: TailPage;
    try {
      page = await this.readTail(signal, before);
    } catch (error) {
      if (stale()) return;
      throw error;
    }
    if (stale()) return;
    const builder = new TimelineBuilder({ after: page.from - 1 });
    for (const record of page.events) builder.apply(record);
    this.store.prepend(builder.snapshot());
  }

  /**
   * Reads the tail below `before`, with every page it needs, so that it can
   * be applied at once.
   */
  private async readTail(
    signal: AbortSignal,
    before?: number,
  ): Promise<TailPage> {
    const limit = this.client.limits?.eventsPageMax ?? EVENTS_PAGE_MAX;
    const first = await bounded(signal, (limited) =>
      this.client.getTail(
        this.conversationId,
        {
          turns: initialTurns(this.options.initialTurns),
          ...(before === undefined ? {} : { before }),
          limit,
        },
        limited,
      ),
    );
    const events = [...first.events];
    const end = before ?? first.lastSeq + 1;
    let more = first.hasMore;
    while (more) {
      const after = first.from - 1 + events.length;
      const page = await bounded(signal, (limited) =>
        this.client.getEvents(
          this.conversationId,
          { after, before: end, limit },
          limited,
        ),
      );
      if (page.events.length === 0) {
        throw clientError('network', 'An events page did not move the cursor.');
      }
      events.push(...page.events);
      more = page.hasMore;
    }
    return { ...first, events, hasMore: false };
  }

  private async startFromTail(signal: AbortSignal): Promise<void> {
    const page = await this.readTail(signal);
    if (isAborted(signal)) return;
    if (this.boundary === undefined) {
      this.boundary = page.lastSeq;
      this.setState({ replayedTo: this.boundary });
    }
    if (page.archived) {
      this.finalSeq = page.lastSeq;
      if (!this.state.archived) this.setState({ archived: true });
    }
    this.store.reset({ after: page.from - 1 });
    this.tailRead = true;
    for (const record of page.events as readonly unknown[]) {
      signal.throwIfAborted();
      const raw = isObject(record) ? record.event : undefined;
      if (this.take(decodeRecord(record), raw) === 'gap') break;
    }
  }

  private async run(signal: AbortSignal): Promise<void> {
    let failures = 0;
    let wasReset = false;
    this.setState({ connection: 'connecting' }, true);
    while (!isAborted(signal)) {
      let delay: number;
      // Only a poll wait may be cut short, never a reconnect delay (§8.7).
      let polling = false;
      try {
        if (
          !this.tailRead &&
          initialTurns(this.options.initialTurns) !== Infinity
        ) {
          await this.startFromTail(signal);
          if (isAborted(signal)) return;
        } else if (this.boundary === undefined) {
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
          // A closed stream is not an error (§8.5).
          delay = this.isArchived() ? 0 : this.backoff(failures);
          failures += 1;
          this.setState({ connection: 'connecting' }, true);
        }
      } catch (error) {
        if (isAborted(signal)) return;
        const problem = asTackKitError(error);
        if (problem.code === 'cursor_ahead') {
          this.reset();
          // Back off from a server that keeps refusing its own cursor.
          if (!wasReset) {
            wasReset = true;
            continue;
          }
          delay = this.backoff(failures);
          failures += 1;
        } else if (!problem.retryable) {
          // A permanent error body overrides the status (§8.7).
          this.fail(problem);
          return;
        } else if (problem.status === 429) {
          // A `Retry-After` of 0 must not turn into a reconnect loop.
          delay = Math.max(
            problem.retryAfterMs ?? RATE_LIMIT_DELAY_MS,
            RECONNECT_DELAYS_MS[0],
          );
        } else if (isTransient(problem)) {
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

  // A method, so that TypeScript does not narrow the flag across an await.
  private isArchived(): boolean {
    return this.state.archived;
  }

  /** True when the conversation is archived and every record is applied. */
  private atEnd(): boolean {
    return this.finalSeq !== undefined && this.cursor >= this.finalSeq;
  }

  /**
   * Starts over after `cursor_ahead`: the server holds a different log
   * (CONTRACT.md §8.6).
   */
  private reset(): void {
    this.resets += 1;
    this.tailRead = false;
    this.cursor = 0;
    this.boundary = undefined;
    this.finalSeq = undefined;
    this.store.reset();
    this.namedTurns.clear();
    // The new log may lack accepted turns; keep only requests in flight.
    this.setState({
      archived: false,
      replayedTo: undefined,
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
   * Waits `ms`, or less when the signal aborts or, if `wakeable`, when
   * {@link Session.nudge} runs.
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
      // A fetch may ignore its signal; cancelling the body still ends the read.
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
          // A cancelled body ends as if the server had closed it.
          either.throwIfAborted();
          return;
        }
        watch();
        const intact = parser.feed(decoder.decode(value, { stream: true }));
        if (intact && frames.length === 0) continue;
        // Paused while a gap is filled; each page request has its own limit.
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
   * Gives up the stream; reconnecting fetches the lost record (CONTRACT.md
   * §8.3).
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
    // A close or a restart drops the remaining frames of the chunk.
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
   * Fills the gap before `seq` (CONTRACT.md §8.6); true when it is complete.
   */
  private async fill(seq: number, signal: AbortSignal): Promise<boolean> {
    for (;;) {
      const before = this.cursor;
      const page = await this.readPage(signal);
      if (this.cursor >= seq - 1) return true;
      if (!page.hasMore || this.cursor === before) return false;
    }
  }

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
   * Applies one record (CONTRACT.md §8.6). `event` is the raw event, read for
   * its turn even when it failed to decode.
   */
  private take(
    record: DecodedRecord,
    event: unknown,
  ): 'taken' | 'duplicate' | 'gap' {
    // Noted before applying, which publishes and drops the sent turns the log
    // accounts for. A record past a gap does not count yet.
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
      // A callback may have closed the session meanwhile.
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

/** Returns the turn that a raw run event or library notice names. */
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

/** Tells whether a turn ended in a way no retry can follow. */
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
 * Applies the idle limit of CONTRACT.md §8.7, even when the request ignores its
 * signal.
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
  // A card the timeline has not drawn yet still waits for its answer.
  return (
    card === undefined ||
    (card.kind === 'card' && card.content.state === 'open')
  );
}

// A function, so that TypeScript does not narrow `aborted` across an await.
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

/** Creates an idle session. Apps call `ChatClient.createSession` instead. */
export function createConversationSession(
  client: ChatClient,
  transport: Transport,
  conversation: Conversation | string,
  options: SessionOptions,
): ConversationSession {
  return new Session(client, transport, conversation, options);
}
