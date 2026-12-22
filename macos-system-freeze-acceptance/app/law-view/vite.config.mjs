import { defineConfig } from 'vite';

export default defineConfig({
  base: './',
  oxc: { jsx: { runtime: 'automatic' } },
  build: { target: ['chrome110', 'safari16'] },
  server: { fs: { strict: true } },
});
