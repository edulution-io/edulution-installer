import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { nxViteTsPaths } from '@nx/vite/plugins/nx-tsconfig-paths.plugin';
import { viteStaticCopy } from 'vite-plugin-static-copy';
import { resolve } from 'path';
import thirdPartyLicenses from '../../tools/thirdPartyLicenses';

export default defineConfig({
  root: import.meta.dirname,
  cacheDir: '../../node_modules/.vite/apps/public-page',

  plugins: [
    react(),
    nxViteTsPaths(),
    thirdPartyLicenses(['tailwindcss']),
    viteStaticCopy({
      targets: [
        {
          src: resolve(import.meta.dirname, '../../assets/img/*'),
          dest: 'img',
          rename: { stripBase: true },
        },
      ],
    }),
  ],

  resolve: {
    alias: {
      '@shared-ui': resolve(import.meta.dirname, '../../libs/shared-ui/src'),
    },
  },

  server: {
    port: 4200,
    host: 'localhost',
  },

  preview: {
    port: 4300,
    host: 'localhost',
  },

  build: {
    // Vite 5's default; later majors raised it past browsers the installer still supports.
    target: ['es2020', 'edge88', 'firefox78', 'chrome87', 'safari14'],
    outDir: '../../dist/apps/public-page',
    emptyOutDir: true,
    reportCompressedSize: true,
  },
});
