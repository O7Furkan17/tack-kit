// Generates @tack-kit/core's contract types from the JSON Schema.
// Usage: node scripts/generate-contract-types.js [--check]

import { readFile, writeFile } from 'node:fs/promises';
import { dirname, relative } from 'node:path';
import process from 'node:process';
import { URL, fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

import { compile } from 'json-schema-to-typescript';
import { format, resolveConfig } from 'prettier';

const root = fileURLToPath(new URL('..', import.meta.url));
const schemaPath = fileURLToPath(
  new URL('../contract/schema/contract.schema.json', import.meta.url),
);
const outputPath = fileURLToPath(
  new URL('../typescript/core/src/contract.gen.ts', import.meta.url),
);

const ROOT_NAME = 'TackKitContract';
const ID_PATTERN = /^urn:tack-kit:contract:(\d+\.\d+\.\d+)$/;

const HEADER = `// This file is generated from contract/schema/contract.schema.json by
// scripts/generate-contract-types.js. Do not edit it by hand: change the models
// in python/src/tack_kit/contract/ and run \`pnpm contract:generate\`.
`;

const { values: flags } = parseArgs({
  options: { check: { type: 'boolean', default: false } },
});

const schema = JSON.parse(await readFile(schemaPath, 'utf8'));
const version = ID_PATTERN.exec(schema.$id)?.[1];
if (version === undefined) {
  throw new Error(`unexpected schema $id: ${String(schema.$id)}`);
}

for (const definition of Object.values(schema.$defs)) {
  // In TypeScript, `{}` would accept any non-null value.
  if (
    definition.type === 'object' &&
    definition.additionalProperties === false &&
    Object.keys(definition.properties ?? {}).length === 0
  ) {
    definition.tsType = 'Record<string, never>';
  }
}

const compiledSchema = { ...schema };
delete compiledSchema.description;

const generated = await compile(compiledSchema, ROOT_NAME, {
  bannerComment: '',
  cwd: dirname(schemaPath),
  format: false,
  // Emits every definition, not only the referenced ones.
  unreachableDefinitions: true,
  additionalProperties: false,
  // Otherwise a bounded array becomes a union of tuples.
  maxItems: -1,
});

const prettierOptions = {
  ...(await resolveConfig(outputPath)),
  filepath: outputPath,
};

// Formatted first, so the clean-up below has one layout to match.
const body = stripRootArtifacts(await format(generated, prettierOptions));

const versionDeclaration = `/**
 * The contract version these types describe. A server reports the version it
 * speaks in the \`contract\` field of {@link Health}.
 */
export const CONTRACT_VERSION = '${version}';
`;

const source = await format(
  `${HEADER}\n${versionDeclaration}\n${body}`,
  prettierOptions,
);

const displayPath = relative(root, outputPath);
if (flags.check) {
  const current = await readFile(outputPath, 'utf8').catch((error) => {
    if (isNotFound(error)) return undefined;
    throw error;
  });
  if (current !== source) {
    process.stderr.write(
      `${displayPath} is out of date; run pnpm contract:generate\n`,
    );
    process.exitCode = 1;
  }
} else {
  await writeFile(outputPath, source);
}

/**
 * Removes what json2ts emits for the schema's root, which is not a wire type.
 */
function stripRootArtifacts(code) {
  const rootInterface = `export interface ${ROOT_NAME} {}\n`;
  if (!code.includes(rootInterface)) {
    // Fail rather than ship the root when a json2ts upgrade changes its output.
    throw new Error(`json2ts output has no empty ${ROOT_NAME} interface`);
  }
  const note = `This interface was referenced by \`${ROOT_NAME}\`'s JSON-Schema\n \\* via the \`definition\` "\\w+"\\.`;
  return code
    .replace(rootInterface, '')
    .replace(new RegExp(`/\\*\\*\\n \\* ${note}\\n \\*/\\n`, 'g'), '')
    .replace(new RegExp(`\\n \\*\\n \\* ${note}`, 'g'), '');
}

function isNotFound(error) {
  return error instanceof Error && 'code' in error && error.code === 'ENOENT';
}
