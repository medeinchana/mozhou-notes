import { createPinia } from 'pinia'
import { createApp } from 'vue'

import '@/design/tokens.css'
import '@/design/interface.css'
import '@/design/studio.css'
import '@/design/shinchan.css'
import '@/design/theme-polish.css'

import App from '@/App.vue'
import {
  applyColorMode,
  applyTheme,
  getStoredColorMode,
  getStoredTheme,
  initArticleFontSize,
} from '@/design/themes'
import router from '@/router'

function bootstrapWorkbench(): void {
  applyTheme(getStoredTheme())
  applyColorMode(getStoredColorMode())
  initArticleFontSize()

  const app = createApp(App)
  app.use(createPinia())
  app.use(router)
  app.mount('#app')
}

bootstrapWorkbench()
