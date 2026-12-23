import { fileURLToPath } from 'node:url';

import { defineProject } from 'vitest/config';

export default defineProject({
  resolve: {
    alias: {
      // The sibling's sources, so tests need no build first.
      '@tack-kit/core': fileURLToPath(
        new URL('../core/src/index.ts', import.meta.url),
      ),
    },
  },
  test: {
    name: 'client',
    include: ['tests/**/*.test.{ts,tsx}'],
    environment: 'node',
  },
});
