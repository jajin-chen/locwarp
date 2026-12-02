import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { env } from 'node:process'

export default defineConfig({
  plugins: [
    react(),
    {
      name: 'locwarp-launcher-readiness',
      configureServer(server) {
        server.middlewares.use('/__locwarp_ready__', (_request, response) => {
          response.setHeader('Content-Type', 'application/json')
          response.setHeader('Cache-Control', 'no-store')
          response.end(JSON.stringify({
            name: 'LocWarp',
            service: 'frontend',
            launch_id: env.LOCWARP_LAUNCH_ID ?? null,
          }))
        })
      },
    },
  ],
  base: './',
  server: { port: 5173 },
})
