import type { CardAction } from './contract.gen.js';
import type { DecodedCardContent } from './decode.js';

/**
 * How the timeline shows a card (CONTRACT.md §6.5): its renderer, a one-line
 * summary, or nothing.
 */
export type CardView = 'card' | 'summary' | 'hidden';

/** Derives a card's view from its latest content. */
export function cardView(content: DecodedCardContent): CardView {
  if (!('actions' in content)) return 'hidden';
  switch (content.state) {
    case 'open':
      return 'card';
    case 'expired':
      return 'hidden';
    case 'answered': {
      if (content.summary === undefined) return 'hidden';
      const chosen = content.actions.find(({ id }) => id === content.action);
      // A dismissal is not drawn.
      return chosen?.role === 'dismiss' ? 'hidden' : 'summary';
    }
  }
}

/**
 * Tells whether a card is in a final state, after which no snapshot applies.
 */
export function isFinalCard(content: DecodedCardContent): boolean {
  return content.state === 'answered' || content.state === 'expired';
}

const ROLE_ORDER = { dismiss: 0, secondary: 1, primary: 2, danger: 2 } as const;

/**
 * Orders card actions for display: dismiss, secondary, then primary and danger
 * (CONTRACT.md §6.3).
 */
export function sortCardActions(actions: readonly CardAction[]): CardAction[] {
  return actions.toSorted((a, b) => ROLE_ORDER[a.role] - ROLE_ORDER[b.role]);
}
