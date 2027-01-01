import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 5173,
    proxy: {
      // Trailing slash matters: a bare '/api' prefix would also capture the
      // SPA route /api-dids. Production nginx proxies '/api/' the same way.
      '/api/': {
        // Default: the API from `docker compose up` (published on 8088).
        // Set VITE_API_PROXY_TARGET to point at another API, for example a
        // bare uvicorn on http://localhost:8000. The /api prefix is always
        // stripped, as the production nginx does: the API serves its routes
        // at the root, so forwarding /api/... unchanged can only 404.
        target: process.env.VITE_API_PROXY_TARGET || 'http://localhost:8088',
        changeOrigin: true,
        rewrite: (path: string) => path.replace(/^\/api/, ''),
      },
    },
  },
})
