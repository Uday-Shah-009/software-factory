import { defineConfig } from 'vite';

// No React plugin is installed: esbuild's automatic JSX runtime is enough. In dev, /api is proxied to the local API.
export default defineConfig({
  esbuild: { jsx: 'automatic' },
  server: { host: '127.0.0.1', port: 5173, proxy: { '/api': 'http://127.0.0.1:8000' } },
});
