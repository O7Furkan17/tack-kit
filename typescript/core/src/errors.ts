/**
 * Error codes the client reports that never travel on the wire (CONTRACT.md
 * §9.4).
 */
export type ClientErrorCode = 'network' | 'contract_mismatch' | 'invalid_event';

// CONTRACT.md §9.3.
const RETRYABLE_RUN_ERRORS: ReadonlySet<string> = new Set([
  'turn_failed',
  'turn_lost',
  'turn_timeout',
]);

/** The `retryable` a reader assumes when a `RUN_ERROR` does not carry one. */
export function defaultRunErrorRetryable(code: string): boolean {
  return RETRYABLE_RUN_ERRORS.has(code);
}

// CONTRACT.md §9.2.
const RETRYABLE_HTTP_ERRORS: ReadonlySet<string> = new Set([
  'turn_queue_full',
  'rate_limited',
  'internal',
  'unavailable',
]);

/** The `retryable` a client assumes when an error body does not carry one. */
export function defaultHttpErrorRetryable(code: string): boolean {
  return RETRYABLE_HTTP_ERRORS.has(code);
}
