import type { DecodedRecord } from './decode.js';
import {
  type ApplyOutcome,
  type Timeline,
  TimelineBuilder,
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
  /** Starts a new, empty timeline and publishes it at once. */
  reset(): void;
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
  let published = builder.snapshot();
  let scheduled = false;

  const publish = (): void => {
    scheduled = false;
    const next = builder.snapshot();
    if (next === published) return;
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
    reset: () => {
      builder = new TimelineBuilder();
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
