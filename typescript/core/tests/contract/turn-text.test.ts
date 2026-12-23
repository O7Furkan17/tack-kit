import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';

const schema = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL(
        '../../../../contract/schema/contract.schema.json',
        import.meta.url,
      ),
    ),
    'utf8',
  ),
) as { $id: string };
const ajv = new Ajv2020({ discriminator: true, strict: true });
ajv.addSchema(schema);
const validateSubmitTurn = ajv.getSchema(`${schema.$id}#/$defs/SubmitTurn`);
if (validateSubmitTurn === undefined) {
  throw new Error('contract.schema.json has no SubmitTurn definition');
}

// CONTRACT.md §2.7; regex engines disagree on `\s`.
const whitespace = [
  0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x20, 0x85, 0xa0, 0x1680, 0x2000, 0x2001,
  0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a,
  0x2028, 0x2029, 0x202f, 0x205f, 0x3000, 0xfeff,
];
const notWhitespace = [0x1c, 0x1d, 0x1e, 0x1f, 0x180e, 0x200b];

const cases = [
  ...whitespace.map((codePoint) => ({ codePoint, accepted: false })),
  ...notWhitespace.map((codePoint) => ({ codePoint, accepted: true })),
].map((entry) => ({
  ...entry,
  hex: entry.codePoint.toString(16).toUpperCase().padStart(4, '0'),
}));

describe('SubmitTurn text', () => {
  it.each(cases)(
    'made only of U+$hex: accepted is $accepted',
    ({ codePoint, accepted }) => {
      const text = String.fromCodePoint(codePoint).repeat(2);
      expect(validateSubmitTurn({ clientTurnId: 'k1', text })).toBe(accepted);
    },
  );
});
