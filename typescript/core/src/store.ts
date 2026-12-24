import type { DecodedRecord } from './decode.js';
import {
  type ApplyOutcome,
  type Timeline,
  TimelineBuilder,
  type TimelineBuilderOptions,
  joinTimelines,
} from './timeline.js';

/** A function that runs `flush` later, once per burst of records. */
export type FlushScheduler = (flush: () => void) => void;

/** Options of {@link createTimelineStore}. */
export interface TimelineStoreOptions {
  /**
   * When to publish after records arrive. Defaults to the next microtask, so a
   * burst publishes once.
   */
  readonly schedule?: FlushScheduler;
}

/**
 * A timeline with subscriptions, shaped for `useSyncExternalStore` and similar
 * bindings.
 */
export interface TimelineStore {
  /** Decodes and applies one raw record. */
  apply(record: unknown): ApplyOutcome;
  /** Applies one decoded record. */
  applyDecoded(record: DecodedRecord): ApplyOutcome;
  /**
   * The last published snapshot. It changes only when subscribers are notified.
   */
  getSnapshot(): Timeline;
  /** Publishes pending changes now instead of waiting for the scheduler. */
  flush(): void;
  /**
   * Starts a new, empty timeline and publishes it at once; `after` starts it
   * just before a clean start (CONTRACT.md §7.6).
   */
  reset(options?: TimelineBuilderOptions): void;
  /**
   * Puts a timeline read up to the current one's first record in front of it,
   * and publishes at once (CONTRACT.md §8.6).
   */
  prepend(earlier: Timeline): void;
  /** Calls `listener` after each publish; returns the unsubscribe function. */
  subscribe(listener: () => void): () => void;
}

const nextMicrotask: FlushScheduler = (flush) => {
  void Promise.resolve().then(flush);
};

/**
 * Creates a timeline store that coalesces changes into one publish per burst.
 */
export function createTimelineStore(
  options: TimelineStoreOptions = {},
): TimelineStore {
  const schedule = options.schedule ?? nextMicrotask;
  const listeners = new Set<() => void>();
  let builder = new TimelineBuilder();
  let earlier: Timeline | undefined;
  let published = builder.snapshot();
  // What `published` was made from.
  let source = published;
  let sourceEarlier: Timeline | undefined;
  let scheduled = false;

  const publish = (): void => {
    scheduled = false;
    const latest = builder.snapshot();
    if (latest === source && earlier === sourceEarlier) return;
    source = latest;
    sourceEarlier = earlier;
    const next =
      earlier === undefined ? latest : joinTimelines(earlier, latest);
    published = next;
    for (const listener of [...listeners]) listener();
  };

  const changed = (outcome: ApplyOutcome): ApplyOutcome => {
    if (outcome.result === 'duplicate' || outcome.result === 'gap') {
      return outcome;
    }
    if (!scheduled) {
      scheduled = true;
      schedule(() => {
        if (scheduled) publish();
      });
    }
    return outcome;
  };

  return {
    apply: (record) => changed(builder.apply(record)),
    applyDecoded: (record) => changed(builder.applyDecoded(record)),
    getSnapshot: () => published,
    flush: publish,
    reset: (options) => {
      builder = new TimelineBuilder(options);
      earlier = undefined;
      publish();
    },
    prepend: (piece) => {
      earlier = earlier === undefined ? piece : joinTimelines(piece, earlier);
      publish();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
