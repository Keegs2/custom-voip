import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const SERVICE = 'http://localhost:8402';

export default defineConfig({
  plugins: [react()],
  build: { outDir: 'dist', emptyOutDir: true },
  server: {
    proxy: {
      '/v1': SERVICE,
      '/health': SERVICE,
    },
  },
});
