import { fileURLToPath } from 'node:url';

import { defineProject } from 'vitest/config';

const source = (name: string): string =>
  fileURLToPath(new URL(`../${name}/src/index.ts`, import.meta.url));

export default defineProject({
  resolve: {
    alias: {
      // The siblings' sources, so tests need no build first.
      '@tack-kit/client': source('client'),
      '@tack-kit/core': source('core'),
    },
  },
  test: {
    name: 'react',
    include: ['tests/**/*.test.{ts,tsx}'],
    environment: 'jsdom',
  },
});
