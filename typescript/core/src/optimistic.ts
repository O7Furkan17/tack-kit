import type { Timeline, TimelineItem } from './timeline.js';

/**
 * A turn this tab has sent but the log does not show yet, matched by
 * `clientTurnId` (CONTRACT.md §4.1).
 */
export interface OptimisticTurn {
  readonly clientTurnId: string;
  readonly source: 'text' | 'intent';
  readonly text?: string;
  readonly intent?: string;
  readonly label?: string;
}

/** The row drawn for an {@link OptimisticTurn}. */
export interface OptimisticItem extends OptimisticTurn {
  readonly kind: 'optimistic';
}

/**
 * Appends the turns the log does not show yet after the timeline's rows. Drop a
 * turn from `turns` when its `POST` fails or it times out, not when it
 * succeeds.
 */
export function withOptimisticTurns(
  timeline: Timeline,
  turns: readonly OptimisticTurn[],
): readonly (TimelineItem | OptimisticItem)[] {
  const unseen = turns.filter(
    ({ clientTurnId }) => !Object.hasOwn(timeline.clientTurns, clientTurnId),
  );
  if (unseen.length === 0) return timeline.items;
  return [
    ...timeline.items,
    ...unseen.map((turn): OptimisticItem => ({ ...turn, kind: 'optimistic' })),
  ];
}
