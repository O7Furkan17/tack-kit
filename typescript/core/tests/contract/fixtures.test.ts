import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';

const contractDir = fileURLToPath(
  new URL('../../../../contract/', import.meta.url),
);
const fixturesDir = join(contractDir, 'fixtures');

const schema = JSON.parse(
  readFileSync(join(contractDir, 'schema/contract.schema.json'), 'utf8'),
) as { $id: string };
const ajv = new Ajv2020({ discriminator: true, strict: true, allErrors: true });
ajv.addSchema(schema);
const validateRecord = ajv.getSchema(`${schema.$id}#/$defs/EventRecord`);
if (validateRecord === undefined) {
  throw new Error('contract.schema.json has no EventRecord definition');
}

function fixtureNames(folder: string, suffix: string): string[] {
  return readdirSync(join(fixturesDir, folder))
    .filter((name) => name.endsWith(suffix))
    .sort();
}

function read(folder: string, name: string): string {
  return readFileSync(join(fixturesDir, folder, name), 'utf8');
}

describe('valid fixtures', () => {
  it.each(fixtureNames('valid', '.records.jsonl'))(
    '%s matches contract.schema.json',
    (name) => {
      const lines = read('valid', name).split('\n').slice(0, -1);
      for (const line of lines) {
        const valid = validateRecord(JSON.parse(line));
        expect(valid, ajv.errorsText(validateRecord.errors)).toBe(true);
      }
    },
  );
});

describe('invalid fixtures', () => {
  it.each(fixtureNames('invalid', '.json'))(
    '%s gets the verdict it declares',
    (name) => {
      const fixture = JSON.parse(read('invalid', name)) as {
        rejectedBySchema: boolean;
        record: unknown;
      };
      // The other records break a rule only the models can check.
      expect(validateRecord(fixture.record)).toBe(!fixture.rejectedBySchema);
    },
  );
});
