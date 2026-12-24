import type { ConversationSession } from '@tack-kit/client';
import {
  type OptimisticItem,
  type PendingItem,
  type Timeline,
  type TimelineItem,
  type TurnStatus,
  withOptimisticTurns,
} from '@tack-kit/core';
import {
  type CSSProperties,
  type SubmitEvent,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';

import { useSessionView } from './hooks.js';

/** The words a chat shows or reads out; pass some to translate or rename them. */
export interface ChatLabels {
  /** Names the transcript for screen readers. */
  readonly transcript: string;
  /** Names the message box for screen readers. */
  readonly message: string;
  readonly placeholder: string;
  readonly send: string;
  readonly stop: string;
  /** Names the queue for screen readers. */
  readonly queued: string;
  readonly sendNow: string;
  /** Removes a queued turn. */
  readonly cancel: string;
  readonly retry: string;
  readonly thinking: string;
  /** Announced when an answer finishes. */
  readonly finished: string;
  /** Announced when an answer is stopped. */
  readonly stopped: string;
  /** Shown after a stopped answer. */
  readonly stoppedMark: string;
  /** Shown while a stop holds the queued messages (CONTRACT.md §5.1 rule 6). */
  readonly paused: string;
  /** Names the speaker for screen readers. */
  readonly you: string;
  /** Names the speaker for screen readers. */
  readonly assistant: string;
  /** Announced when an answer fails. */
  readonly failed: string;
  readonly reconnecting: string;
  /** Shown when the session stopped without a message. */
  readonly offline: string;
  readonly reconnect: string;
  readonly archived: string;
  /** Loads the turns before the first one shown. */
  readonly earlier: string;
  /** Shown while earlier turns load. */
  readonly loadingEarlier: string;
}

/** The English labels {@link Chat} uses by default. */
export const defaultChatLabels: ChatLabels = {
  transcript: 'Conversation',
  message: 'Message',
  placeholder: 'Write a message',
  send: 'Send',
  stop: 'Stop',
  queued: 'Waiting to send',
  sendNow: 'Send now',
  cancel: 'Remove',
  retry: 'Try again',
  thinking: 'Thinking',
  finished: 'Answer finished.',
  stopped: 'Answer stopped.',
  stoppedMark: 'Stopped',
  paused: 'Paused. Send a message to continue.',
  you: 'You',
  assistant: 'Assistant',
  failed: 'The answer failed.',
  reconnecting: 'Reconnecting…',
  offline: 'The connection stopped.',
  reconnect: 'Reconnect',
  archived: 'This conversation is archived.',
  earlier: 'Show earlier messages',
  loadingEarlier: 'Loading earlier messages…',
};

/** Props of {@link Chat}. */
export interface ChatProps {
  readonly session: ConversationSession;
  readonly labels?: Partial<ChatLabels>;
  /** Draws a row the chat does not draw itself, such as a card. */
  readonly renderItem?: (item: TimelineItem) => ReactNode;
}

/**
 * A chat: the transcript, the queue with send now and remove, the message box
 * with Stop, and a status line for screen readers. Cards are drawn only
 * through `renderItem`.
 */
export function Chat(props: ChatProps): ReactNode {
  // A new session starts with no refusal, load or scroll state of the last.
  return <ChatView key={sessionKey(props.session)} {...props} />;
}

const sessionKeys = new WeakMap<ConversationSession, string>();
let sessionCount = 0;

function sessionKey(session: ConversationSession): string {
  let key = sessionKeys.get(session);
  if (key === undefined) {
    sessionCount += 1;
    key = String(sessionCount);
    sessionKeys.set(session, key);
  }
  return key;
}

function ChatView({ session, labels, renderItem }: ChatProps): ReactNode {
  const words = { ...defaultChatLabels, ...labels };
  const { timeline, state } = useSessionView(session);
  // A run is open exactly while its turn runs; `turnId` equals `runId`.
  const running = timeline.openRunId;
  const queue = timeline.items.filter(
    (item): item is PendingItem => item.kind === 'pending',
  );
  const rows = withOptimisticTurns(timeline, state.sentTurns).filter(
    (item) => item.kind !== 'pending',
  );
  const paused = useSettled(isPaused(timeline));
  const announcement = useAnnouncement(
    timeline,
    state.replayedTo,
    paused,
    words,
  );
  const [refusal, setRefusal] = useState<string>();
  const [retried, setRetried] = useState<ReadonlySet<string>>(new Set());
  // Shows why the server refused a button's request.
  const attempt = (request: () => Promise<unknown>): void => {
    setRefusal(undefined);
    request().catch((error: unknown) => {
      setRefusal(messageOf(error));
    });
  };
  const retry = (turnId: string): void => {
    setRetried((before) => new Set(before).add(turnId));
    attempt(() => session.retryTurn(turnId));
  };
  const lastError = rows.findLastIndex((item) => item.kind === 'error');
  const openedFor = useRef<ConversationSession>(undefined);
  if (state.connection === 'open') openedFor.current = session;
  const stop = (): void => {
    if (running !== undefined) attempt(() => session.cancelTurn(running));
  };

  return (
    <div className="tk-chat">
      <Transcript
        rows={rows}
        turns={timeline.turns}
        lastError={lastError}
        retried={retried}
        onRetry={retry}
        hasEarlier={timeline.after > 0}
        onLoadEarlier={() => session.loadEarlier()}
        onRefused={(error) => {
          setRefusal(messageOf(error));
        }}
        session={session}
        words={words}
        thinking={running !== undefined && !hasAnswerText(timeline, running)}
        renderItem={renderItem}
      />
      {paused && <p className="tk-paused">{words.paused}</p>}
      {queue.length > 0 && (
        <Queue
          queue={queue}
          head={sendableHead(timeline, queue)}
          onSendNow={(turnId) => {
            attempt(() => session.sendNow(turnId));
          }}
          onRemove={(turnId) => {
            attempt(() => session.cancelTurn(turnId));
          }}
          words={words}
        />
      )}
      <Composer
        disabled={state.archived}
        running={running !== undefined}
        onSend={(text) => session.sendText(text)}
        onStop={stop}
        words={words}
      />
      {refusal !== undefined && (
        <p className="tk-refusal" role="alert">
          {refusal}
        </p>
      )}
      {state.connection === 'failed' ? (
        <p className="tk-connection" role="alert">
          {state.error?.message ?? words.offline}{' '}
          <button
            type="button"
            onClick={() => {
              session.start();
            }}
          >
            {words.reconnect}
          </button>
        </p>
      ) : (
        <p className="tk-connection" aria-hidden="true">
          {connectionLine(
            state.connection,
            openedFor.current === session,
            state.archived,
            words,
          )}
        </p>
      )}
      <div role="status" style={visuallyHidden}>
        {announcement}
      </div>
    </div>
  );
}

// Inline, so this text stays hidden without the app's stylesheet.
const visuallyHidden: CSSProperties = {
  position: 'absolute',
  width: 1,
  height: 1,
  overflow: 'hidden',
  clipPath: 'inset(50%)',
  whiteSpace: 'nowrap',
};

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

// Send now sends a text turn and every queued turn before it, and only when
// all of them are text turns (CONTRACT.md §7.5). A queued card answer draws no
// row, so the queue's order is read from `turns`, whose keys keep the order in
// which the log first named each turn.
function sendableHead(
  timeline: Timeline,
  queue: readonly PendingItem[],
): string | undefined {
  const texts = new Set(
    queue.filter((item) => item.source === 'text').map((item) => item.turnId),
  );
  let head: string | undefined;
  for (const [turnId, status] of Object.entries(timeline.turns)) {
    if (status !== 'queued') continue;
    if (!texts.has(turnId)) break;
    head = turnId;
  }
  return head;
}

function hasAnswerText(timeline: Timeline, turnId: string): boolean {
  return timeline.items.some(
    (item) =>
      item.kind === 'message' &&
      item.role === 'assistant' &&
      item.turnId === turnId &&
      item.text !== '',
  );
}

function connectionLine(
  connection: string,
  connected: boolean,
  archived: boolean,
  words: ChatLabels,
): string {
  if (archived) return words.archived;
  if (connection === 'connecting' && connected) return words.reconnecting;
  return '';
}

// The transcript does not announce itself, since every streamed word would be
// read out; this says once how each live answer ended. Only a run seen open
// past the replay boundary counts as live (CONTRACT.md §8.6), and each
// announcement gets a new element so a repeated text is read again.
function useAnnouncement(
  timeline: Timeline,
  replayedTo: number | undefined,
  paused: boolean,
  words: ChatLabels,
): ReactNode {
  const [said, setSaid] = useState({ text: '', count: 0 });
  const liveOpen = useRef<string | undefined>(undefined);
  const open = timeline.openRunId;
  const live = replayedTo !== undefined && timeline.cursor > replayedTo;
  useEffect(() => {
    const ended = liveOpen.current;
    liveOpen.current = live ? open : undefined;
    if (ended === undefined || ended === open) return;
    const text = endingText(timeline.turns[ended], words);
    if (text !== undefined) {
      setSaid((before) => ({ text, count: before.count + 1 }));
    }
  }, [open, live, timeline.turns, words]);
  // Only a pause seen happening is announced, not one found on opening.
  const wasPaused = useRef(paused);
  useEffect(() => {
    if (paused && !wasPaused.current) {
      setSaid((before) => ({ text: words.paused, count: before.count + 1 }));
    }
    wasPaused.current = paused;
  }, [paused, words]);
  return <span key={said.count}>{said.text}</span>;
}

// A run's end and the next turn's start are one append but may arrive apart,
// so a state that lasts only between them is not shown or announced.
function useSettled(value: boolean, ms = 300): boolean {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    if (!value) {
      setSettled(false);
      return;
    }
    const timer = setTimeout(() => {
      setSettled(true);
    }, ms);
    return () => {
      clearTimeout(timer);
    };
  }, [value, ms]);
  return value && settled;
}

// A stop holds the queue: no run is open while turns wait (CONTRACT.md §5.1
// rule 6). A queued card answer draws no row but holds the queue too.
function isPaused(timeline: Timeline): boolean {
  return (
    timeline.openRunId === undefined &&
    Object.values(timeline.turns).includes('queued')
  );
}

function endingText(
  status: TurnStatus | undefined,
  words: ChatLabels,
): string | undefined {
  if (status === 'succeeded') return words.finished;
  if (status === 'cancelled') return words.stopped;
  if (status === 'failed') return words.failed;
  return undefined;
}

interface TranscriptProps {
  readonly rows: readonly (TimelineItem | OptimisticItem)[];
  readonly turns: Timeline['turns'];
  readonly lastError: number;
  readonly retried: ReadonlySet<string>;
  readonly onRetry: (turnId: string) => void;
  readonly hasEarlier: boolean;
  readonly onLoadEarlier: () => Promise<void>;
  readonly onRefused: (error: unknown) => void;
  readonly session: ConversationSession;
  readonly words: ChatLabels;
  readonly thinking: boolean;
  readonly renderItem: ((item: TimelineItem) => ReactNode) | undefined;
}

function Transcript({
  rows,
  turns,
  lastError,
  retried,
  onRetry,
  hasEarlier,
  onLoadEarlier,
  onRefused,
  session,
  words,
  thinking,
  renderItem,
}: TranscriptProps): ReactNode {
  const end = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const [loading, setLoading] = useState(false);
  const earlier = useRef<HTMLButtonElement>(null);
  // The element below the button and where it stood before earlier rows went
  // in on top: it is moved back there, so the reader stays at the same row
  // even when the answer below grows meanwhile.
  const keep = useRef<{ anchor: Element; top: number; first: string }>(
    undefined,
  );
  const first = rows[0] === undefined ? '' : rowKey(rows[0], 0);
  useLayoutEffect(() => {
    const el = box.current;
    const kept = keep.current;
    if (el && kept !== undefined && kept.first !== first) {
      keep.current = undefined;
      if (kept.anchor.isConnected) {
        el.scrollTop += kept.anchor.getBoundingClientRect().top - kept.top;
      }
    }
  });
  useEffect(() => {
    if (pinned.current) end.current?.scrollIntoView({ block: 'end' });
  });
  const loadEarlier = (): void => {
    const anchor = earlier.current?.nextElementSibling;
    if (anchor) {
      keep.current = { anchor, top: anchor.getBoundingClientRect().top, first };
    }
    setLoading(true);
    onLoadEarlier().then(
      () => {
        // The button goes away with the last earlier turn; focus stays near.
        if (session.timeline.getSnapshot().after === 0) box.current?.focus();
        setLoading(false);
      },
      (error: unknown) => {
        keep.current = undefined;
        setLoading(false);
        onRefused(error);
      },
    );
  };
  return (
    <div
      ref={box}
      className="tk-transcript"
      role="log"
      aria-live="off"
      aria-label={words.transcript}
      tabIndex={0}
      onScroll={() => {
        const el = box.current;
        // Following the answer stops once the reader scrolls up.
        if (el) {
          pinned.current =
            el.scrollHeight - el.scrollTop - el.clientHeight < 48;
        }
      }}
    >
      {hasEarlier && (
        <button
          ref={earlier}
          type="button"
          className="tk-earlier"
          disabled={loading}
          onClick={loadEarlier}
        >
          {loading ? words.loadingEarlier : words.earlier}
        </button>
      )}
      {rows.map((item, index) => (
        <Row
          key={rowKey(item, index)}
          item={item}
          stopped={
            item.kind === 'message' &&
            item.role === 'assistant' &&
            item.turnId !== undefined &&
            turns[item.turnId] === 'cancelled'
          }
          retryable={
            index === lastError &&
            item.kind === 'error' &&
            item.retryable &&
            item.turnId !== undefined &&
            !retried.has(item.turnId) &&
            session.canRetry(item.turnId)
          }
          onRetry={onRetry}
          words={words}
          renderItem={renderItem}
        />
      ))}
      {thinking && (
        <p className="tk-row tk-thinking" aria-hidden="true">
          {words.thinking}…
        </p>
      )}
      <div ref={end} />
    </div>
  );
}

function rowKey(item: TimelineItem | OptimisticItem, index: number): string {
  switch (item.kind) {
    case 'message':
    case 'tool':
    case 'card':
      return `${item.kind}:${item.id}`;
    case 'intent':
    case 'pending':
      return `${item.kind}:${item.turnId}`;
    case 'optimistic':
      return `optimistic:${item.clientTurnId}`;
    case 'error':
      return `error:${item.turnId ?? String(index)}`;
  }
}

interface RowProps {
  readonly item: TimelineItem | OptimisticItem;
  readonly stopped: boolean;
  /**
   * Only the latest failure offers a retry, and only until it is retried, so
   * a turn is not sent twice.
   */
  readonly retryable: boolean;
  readonly onRetry: (turnId: string) => void;
  readonly words: ChatLabels;
  readonly renderItem: ((item: TimelineItem) => ReactNode) | undefined;
}

function Row({
  item,
  stopped,
  retryable,
  onRetry,
  words,
  renderItem,
}: RowProps): ReactNode {
  switch (item.kind) {
    case 'message':
      return (
        <div className={`tk-row tk-${item.role}`} data-state={item.state}>
          <span style={visuallyHidden}>
            {item.role === 'user' ? words.you : words.assistant}:{' '}
          </span>
          {item.text}
          {stopped && <span className="tk-stopped"> {words.stoppedMark}</span>}
        </div>
      );
    case 'optimistic':
      return (
        <div className="tk-row tk-user" data-state="sending">
          <span style={visuallyHidden}>{words.you}: </span>
          {item.text ?? item.label ?? item.intent}
        </div>
      );
    case 'tool':
      return (
        <div className="tk-row tk-tool" data-state={item.state}>
          {item.label}
        </div>
      );
    case 'intent':
      return (
        <div className="tk-row tk-user tk-intent">
          {item.label ?? item.intent}
        </div>
      );
    case 'error': {
      const turnId = item.turnId;
      return (
        <div className="tk-row tk-error">
          {item.message}
          {retryable && turnId !== undefined && (
            <button
              type="button"
              onClick={() => {
                onRetry(turnId);
              }}
            >
              {words.retry}
            </button>
          )}
        </div>
      );
    }
    default:
      return renderItem?.(item) ?? null;
  }
}

interface QueueProps {
  readonly queue: readonly PendingItem[];
  /** The one turn that offers send now; it sends the turns before it too. */
  readonly head: string | undefined;
  readonly onSendNow: (turnId: string) => void;
  readonly onRemove: (turnId: string) => void;
  readonly words: ChatLabels;
}

function Queue({
  queue,
  head,
  onSendNow,
  onRemove,
  words,
}: QueueProps): ReactNode {
  return (
    <ol className="tk-queue" aria-label={words.queued}>
      {queue.map((item) => (
        <li key={item.turnId} className="tk-queued">
          <span>{item.text ?? item.label ?? item.intent}</span>
          {item.turnId === head && (
            <button
              type="button"
              aria-label={`${words.sendNow}: ${item.text ?? ''}`}
              onClick={() => {
                onSendNow(item.turnId);
              }}
            >
              {words.sendNow}
            </button>
          )}
          <button
            type="button"
            aria-label={`${words.cancel}: ${item.text ?? item.label ?? ''}`}
            onClick={() => {
              onRemove(item.turnId);
            }}
          >
            {words.cancel}
          </button>
        </li>
      ))}
    </ol>
  );
}

interface ComposerProps {
  readonly disabled: boolean;
  readonly running: boolean;
  readonly onSend: (text: string) => Promise<unknown>;
  readonly onStop: () => void;
  readonly words: ChatLabels;
}

function Composer({
  disabled,
  running,
  onSend,
  onStop,
  words,
}: ComposerProps): ReactNode {
  const [text, setText] = useState('');
  const box = useRef<HTMLTextAreaElement>(null);
  const [refusal, setRefusal] = useState<string>();
  const send = (): void => {
    const value = text.trim();
    if (value === '' || disabled) return;
    setText('');
    setRefusal(undefined);
    onSend(value).catch((error: unknown) => {
      // A message that was not accepted goes back into the box, before
      // anything typed since.
      setText((current) => (current === '' ? value : `${value}\n${current}`));
      setRefusal(messageOf(error));
    });
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>): void => {
    if (
      event.key === 'Enter' &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      send();
    } else if (event.key === 'Escape' && running) {
      event.preventDefault();
      onStop();
    }
  };
  return (
    <form
      className="tk-composer"
      onSubmit={(event: SubmitEvent) => {
        event.preventDefault();
        send();
      }}
    >
      <textarea
        ref={box}
        aria-label={words.message}
        placeholder={words.placeholder}
        value={text}
        rows={2}
        disabled={disabled}
        onChange={(event) => {
          setText(event.target.value);
          setRefusal(undefined);
        }}
        onKeyDown={onKeyDown}
      />
      {running && (
        <button
          type="button"
          className="tk-stop"
          onClick={() => {
            // The button goes away when the answer ends; keep focus nearby.
            box.current?.focus();
            onStop();
          }}
        >
          {words.stop}
        </button>
      )}
      <button type="submit" disabled={disabled || text.trim() === ''}>
        {words.send}
      </button>
      {refusal !== undefined && (
        <p className="tk-refusal" role="alert">
          {refusal}
        </p>
      )}
    </form>
  );
}
