import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import './design/tokens.css'
import './design/interface.css'
import './design/studio.css'
import './design/shinchan.css'
import './design/theme-polish.css'
import {
  applyColorMode,
  applyTheme,
  getStoredColorMode,
  getStoredTheme,
  initArticleFontSize,
} from './design/themes'

applyTheme(getStoredTheme())
applyColorMode(getStoredColorMode())
initArticleFontSize()

createApp(App).use(createPinia()).use(router).mount('#app')
