import type { ConversationSession } from '@tack-kit/client';
import {
  type OptimisticItem,
  type PendingItem,
  type Timeline,
  type TimelineItem,
  withOptimisticTurns,
} from '@tack-kit/core';
import {
  type CSSProperties,
  type SubmitEvent,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from 'react';

import { useSessionView } from './hooks.js';

/** The words a chat shows; pass some to translate or rename them. */
export interface ChatLabels {
  readonly transcript: string;
  readonly message: string;
  readonly placeholder: string;
  readonly send: string;
  readonly stop: string;
  readonly queued: string;
  readonly sendNow: string;
  readonly cancel: string;
  readonly retry: string;
  readonly thinking: string;
  readonly finished: string;
  readonly stopped: string;
  readonly stoppedMark: string;
  readonly you: string;
  readonly assistant: string;
  readonly failed: string;
  readonly reconnecting: string;
  readonly offline: string;
  readonly reconnect: string;
  readonly archived: string;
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
  you: 'You',
  assistant: 'Assistant',
  failed: 'The answer failed.',
  reconnecting: 'Reconnecting…',
  offline: 'The connection stopped.',
  reconnect: 'Reconnect',
  archived: 'This conversation is archived.',
};

/** Props of {@link Chat}. */
export interface ChatProps {
  readonly session: ConversationSession;
  readonly labels?: Partial<ChatLabels>;
  /** Draws a row the chat does not draw itself, such as a card. */
  readonly renderItem?: (item: TimelineItem) => ReactNode;
}

/**
 * A complete chat: the transcript, the queue with stop and send now, the
 * message box and a status line for screen readers.
 */
export function Chat({ session, labels, renderItem }: ChatProps): ReactNode {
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
  const announcement = useAnnouncement(timeline, state.replayedTo, words);
  const openedFor = useRef<ConversationSession>(undefined);
  if (state.connection === 'open') openedFor.current = session;
  const stop = (): void => {
    if (running !== undefined) void session.cancelTurn(running);
  };

  return (
    <div className="tk-chat">
      <Transcript
        rows={rows}
        turns={timeline.turns}
        session={session}
        words={words}
        thinking={running !== undefined && !hasAnswerText(timeline, running)}
        renderItem={renderItem}
      />
      {queue.length > 0 && (
        <Queue queue={queue} session={session} words={words} />
      )}
      <Composer
        disabled={state.archived}
        running={running !== undefined}
        onSend={(text) => session.sendText(text)}
        onStop={stop}
        words={words}
      />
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

// Inline, so the page reads right without the app's stylesheet.
const visuallyHidden: CSSProperties = {
  position: 'absolute',
  width: 1,
  height: 1,
  overflow: 'hidden',
  clipPath: 'inset(50%)',
  whiteSpace: 'nowrap',
};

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
// read out; this says once how each live answer ended.
function useAnnouncement(
  timeline: Timeline,
  replayedTo: number | undefined,
  words: ChatLabels,
): string {
  const [said, setSaid] = useState('');
  const last = useRef<string | undefined>(undefined);
  const open = timeline.openRunId;
  useEffect(() => {
    const ended = last.current;
    last.current = open;
    if (ended === undefined || ended === open) return;
    if (replayedTo === undefined || timeline.cursor <= replayedTo) return;
    const status = timeline.turns[ended];
    if (status === 'succeeded') setSaid(words.finished);
    else if (status === 'cancelled') setSaid(words.stopped);
    else if (status === 'failed') setSaid(words.failed);
  }, [open, timeline.turns, timeline.cursor, replayedTo, words]);
  return said;
}

interface TranscriptProps {
  readonly rows: readonly (TimelineItem | OptimisticItem)[];
  readonly turns: Timeline['turns'];
  readonly session: ConversationSession;
  readonly words: ChatLabels;
  readonly thinking: boolean;
  readonly renderItem: ((item: TimelineItem) => ReactNode) | undefined;
}

function Transcript({
  rows,
  turns,
  session,
  words,
  thinking,
  renderItem,
}: TranscriptProps): ReactNode {
  const end = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  useEffect(() => {
    if (pinned.current) end.current?.scrollIntoView({ block: 'end' });
  });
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
          last={index === rows.length - 1}
          session={session}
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
  /** Only the latest failure offers a retry, so a retried turn is not sent twice. */
  readonly last: boolean;
  readonly session: ConversationSession;
  readonly words: ChatLabels;
  readonly renderItem: ((item: TimelineItem) => ReactNode) | undefined;
}

function Row({
  item,
  stopped,
  last,
  session,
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
      const retry =
        last &&
        item.retryable &&
        turnId !== undefined &&
        session.canRetry(turnId);
      return (
        <div className="tk-row tk-error">
          {item.message}
          {retry && (
            <button
              type="button"
              onClick={() => void session.retryTurn(turnId)}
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
  readonly session: ConversationSession;
  readonly words: ChatLabels;
}

function Queue({ queue, session, words }: QueueProps): ReactNode {
  // Send now sends the text turns at the head of the queue together, up to the
  // one pressed (CONTRACT.md §7.5), so only the last of them offers it.
  let head = -1;
  while (queue[head + 1]?.source === 'text') head += 1;
  return (
    <ol className="tk-queue" aria-label={words.queued}>
      {queue.map((item, index) => (
        <li key={item.turnId} className="tk-queued">
          <span>{item.text ?? item.label ?? item.intent}</span>
          {index === head && (
            <button
              type="button"
              aria-label={`${words.sendNow}: ${item.text ?? ''}`}
              onClick={() => void session.sendNow(item.turnId)}
            >
              {words.sendNow}
            </button>
          )}
          <button
            type="button"
            aria-label={`${words.cancel}: ${item.text ?? item.label ?? ''}`}
            onClick={() => void session.cancelTurn(item.turnId)}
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
      // A refused message goes back into an empty box, so it is not lost.
      setText((current) => (current === '' ? value : current));
      setRefusal(error instanceof Error ? error.message : String(error));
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
