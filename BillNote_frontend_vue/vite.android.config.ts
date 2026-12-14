import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { copyFileSync, mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const path = (file: string) => fileURLToPath(new URL(file, import.meta.url))
const output = path('../output/android-build/web/')

export default defineConfig({
  root: path('./mobile'),
  publicDir: path('./public'),
  resolve: { alias: { '@': path('./src') } },
  plugins: [
    vue(), tailwindcss(),
    {
      name: 'mozhou-art',
      writeBundle() {
        mkdirSync(output + 'brand', { recursive: true })
        copyFileSync(path('./node_modules/jsqr/LICENSE'), output + 'jsqr-LICENSE.txt')
        for (const file of ['mozhou.svg', 'qinglu.webp', 'mozhou.webp', 'seasons.webp', 'gardens.webp', 'voyages.webp', 'study.webp']) {
          copyFileSync(path('./public/brand/' + file), output + 'brand/' + file)
        }
      },
    },
  ],
  build: { outDir: output, copyPublicDir: false, emptyOutDir: true, target: 'chrome100' },
})
