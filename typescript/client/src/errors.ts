import { type ClientErrorCode } from '@tack-kit/core';

/** The fields of a {@link TackKitError}. */
export interface TackKitErrorInit {
  /** A wire error code (CONTRACT.md §9.2) or a client-only code (§9.4). */
  readonly code: string;
  /** Text that is safe to show to the user. */
  readonly message: string;
  /**
   * The HTTP status, or 0 when no response arrived or its body could not be
   * read.
   */
  readonly status: number;
  /** Whether doing the same thing again can succeed. */
  readonly retryable: boolean;
  /** How long the server asked the client to wait, from `Retry-After`. */
  readonly retryAfterMs?: number;
  /** The error that caused this one. */
  readonly cause?: unknown;
}

/** A failure of a request or of the connection. */
export class TackKitError extends Error {
  /** A wire error code (CONTRACT.md §9.2) or a client-only code (§9.4). */
  readonly code: string;
  /**
   * The HTTP status, or 0 when no response arrived or its body could not be
   * read.
   */
  readonly status: number;
  /** Whether doing the same thing again can succeed. */
  readonly retryable: boolean;
  /** How long the server asked the client to wait, from `Retry-After`. */
  readonly retryAfterMs?: number;

  constructor(init: TackKitErrorInit) {
    super(
      init.message,
      init.cause === undefined ? undefined : { cause: init.cause },
    );
    this.name = 'TackKitError';
    this.code = init.code;
    this.status = init.status;
    this.retryable = init.retryable;
    if (init.retryAfterMs !== undefined) this.retryAfterMs = init.retryAfterMs;
  }
}

/** Builds an error with a client-only code; only `network` is retryable. */
export function clientError(
  code: ClientErrorCode,
  message: string,
  cause?: unknown,
): TackKitError {
  return new TackKitError({
    code,
    message,
    status: 0,
    retryable: code === 'network',
    cause,
  });
}
