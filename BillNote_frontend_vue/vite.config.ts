import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig, type ProxyOptions } from 'vite'

const BACKEND_ORIGIN = process.env.VITE_BACKEND_ORIGIN || 'http://127.0.0.1:8484'
const SRC_ROOT = fileURLToPath(new URL('./src', import.meta.url))

function buildDevProxy(origin: string): Record<string, ProxyOptions> {
  // /api 保留客户端 Host 以便局域网/Tailscale 多端互联校验来源，静态媒体路由开启 changeOrigin
  const passthroughPaths = ['/media', '/static', '/uploads'] as const
  const table: Record<string, ProxyOptions> = {
    '/api': { target: origin, changeOrigin: false },
  }
  for (const prefix of passthroughPaths) {
    table[prefix] = { target: origin, changeOrigin: true }
  }
  return table
}

export default defineConfig({
  base: './',
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: { '@': SRC_ROOT },
  },
  server: {
    host: '0.0.0.0',
    port: 3017,
    allowedHosts: true,
    fs: {
      allow: ['.', '../backend/skills/note_styles'],
    },
    proxy: buildDevProxy(BACKEND_ORIGIN),
  },
})
