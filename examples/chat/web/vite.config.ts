import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// The page and the server share one origin through this proxy, so the
// server needs no CORS settings.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
});
