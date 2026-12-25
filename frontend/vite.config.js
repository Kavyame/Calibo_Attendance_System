import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const server = {
  host: '127.0.0.1',
  port: 5173,
  strictPort: true,
  proxy: {
    '/auth/': process.env.CALIBO_API || 'http://127.0.0.1:8000',
    '/api': {
      target: process.env.CALIBO_API || 'http://127.0.0.1:8000',
      rewrite: path => path.slice(4),
    },
  },
}

export default defineConfig({ plugins: [react()], server, preview: server })
