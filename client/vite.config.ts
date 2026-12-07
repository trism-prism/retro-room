import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The browser only ever talks to this dev server; /api and /ws are proxied to FastAPI, so cookies are
// same-origin and CORS isn't needed (PRD §5.1). In docker-compose API_TARGET points at the server service.
const target = process.env.API_TARGET ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target },
      '/ws': { target: target.replace(/^http/, 'ws'), ws: true },
    },
  },
})
