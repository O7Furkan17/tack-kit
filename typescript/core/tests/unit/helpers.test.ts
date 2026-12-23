import { describe, expect, it } from 'vitest';

import {
  type CardAction,
  defaultHttpErrorRetryable,
  isCompatibleContract,
  parseContractVersion,
  sortCardActions,
  stripBidiControls,
} from '../../src/index.js';

describe('sortCardActions', () => {
  it('puts dismiss first and primary or danger last, keeping server order', () => {
    const actions: CardAction[] = [
      { id: 'send', label: 'Send', role: 'primary' },
      { id: 'edit', label: 'Edit', role: 'secondary' },
      { id: 'delete', label: 'Delete', role: 'danger' },
      { id: 'cancel', label: 'Cancel', role: 'dismiss' },
      { id: 'copy', label: 'Copy', role: 'secondary' },
    ];

    expect(sortCardActions(actions).map(({ id }) => id)).toStrictEqual([
      'cancel',
      'edit',
      'copy',
      'send',
      'delete',
    ]);
  });
});

describe('stripBidiControls', () => {
  it('removes overrides and isolates but keeps other text', () => {
    const spoofed = `Pay ${String.fromCodePoint(0x202e)}gnp.exe${String.fromCodePoint(0x2069)} now`;

    expect(stripBidiControls(spoofed)).toBe('Pay gnp.exe now');
  });
});

describe('isCompatibleContract', () => {
  it.each([
    ['0.1.0', '0.1.7', true],
    ['0.1.0', '0.2.0', false],
    ['1.2.0', '1.9.3', true],
    ['1.0.0', '2.0.0', false],
    ['0.1.0', '0.1', false],
    ['01.1.0', '1.1.0', false],
    ['0.1.0', '1.1.0', false],
    ['0.1.0-rc.1', '0.1.0', false],
    ['0.1.0\n', '0.1.0', false],
    [' 0.1.0', '0.1.0', false],
    ['+1.0.0', '1.0.0', false],
    // Past 2^53, where Number would round both to one value.
    ['9007199254740993.1.0', '9007199254740992.1.0', false],
  ])('%s and %s: %s', (a, b, expected) => {
    expect(isCompatibleContract(a, b)).toBe(expected);
  });
});

describe('parseContractVersion', () => {
  it('reads the longest parts the contract allows exactly', () => {
    expect(parseContractVersion('999999999999999.0.42')).toStrictEqual({
      major: 999_999_999_999_999,
      minor: 0,
      patch: 42,
    });
  });

  it('reads every part up to 15 digits', () => {
    expect(
      parseContractVersion('0.999999999999999.999999999999999'),
    ).toStrictEqual({
      major: 0,
      minor: 999_999_999_999_999,
      patch: 999_999_999_999_999,
    });
  });

  it.each([
    '1000000000000000.0.0',
    '0.1000000000000000.0',
    '0.0.1000000000000000',
  ])('refuses %s, which has a part longer than 15 digits', (version) => {
    expect(parseContractVersion(version)).toBeUndefined();
  });
});

describe('defaultHttpErrorRetryable', () => {
  // CONTRACT.md §9.2, plus an unknown code.
  it.each([
    ['contract_unsupported', false],
    ['unauthorized', false],
    ['forbidden', false],
    ['not_found', false],
    ['scope_not_found', false],
    ['conversation_not_found', false],
    ['turn_not_found', false],
    ['card_not_found', false],
    ['method_not_allowed', false],
    ['conversation_archived', false],
    ['idempotency_conflict', false],
    ['card_answered', false],
    ['card_expired', false],
    ['turn_not_cancellable', false],
    ['turn_not_sendable', false],
    ['cursor_ahead', false],
    ['body_too_large', false],
    ['unsupported_media_type', false],
    ['invalid_request', false],
    ['card_action_unknown', false],
    ['intent_unknown', false],
    ['invalid_args', false],
    ['turn_queue_full', true],
    ['rate_limited', true],
    ['internal', true],
    ['unavailable', true],
    ['acme_quota', false],
  ])('%s: %s', (code, expected) => {
    expect(defaultHttpErrorRetryable(code)).toBe(expected);
  });
});
