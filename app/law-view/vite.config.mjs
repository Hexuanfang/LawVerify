import { defineConfig } from 'vite';
import { cpSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const publicRoot=fileURLToPath(new URL('public/',import.meta.url));

export default defineConfig({
  base: './',
  oxc: { jsx: { runtime: 'automatic' } },
  build: { target: ['chrome110', 'safari16'], copyPublicDir: false },
  plugins: [{
    name: 'desktop-public-resources',
    apply: 'build',
    writeBundle({dir}){
      for(const folder of ['brand','pdfjs']){
        cpSync(join(publicRoot,folder),join(dir,folder),{recursive:true});
      }
    },
  }],
  server: { fs: { strict: true } },
});
