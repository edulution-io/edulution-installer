import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { nxViteTsPaths } from '@nx/vite/plugins/nx-tsconfig-paths.plugin';
import { viteStaticCopy } from 'vite-plugin-static-copy';
import { resolve } from 'path';
import thirdPartyLicenses from '../../tools/thirdPartyLicenses';

export default defineConfig({
  root: import.meta.dirname,
  cacheDir: '../../node_modules/.vite/apps/webinstaller',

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
    port: 4201,
    host: 'localhost',
    proxy: {
      '/api': {
        target: 'https://localhost:8000',
        changeOrigin: true,
        secure: false,
      },
      '/ws': {
        target: 'wss://localhost:8000',
        ws: true,
        secure: false,
      },
    },
  },

  preview: {
    port: 4301,
    host: 'localhost',
  },

  build: {
    // Vite 5's default; later majors raised it past browsers the installer still supports.
    target: ['es2020', 'edge88', 'firefox78', 'chrome87', 'safari14'],
    outDir: '../../dist/apps/webinstaller',
    emptyOutDir: true,
    reportCompressedSize: true,
  },
});
