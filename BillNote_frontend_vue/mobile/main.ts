import { createApp } from 'vue'
import { applyColorMode, applyTheme, getStoredColorMode } from '@/design/themes'
import '@/design/tokens.css'
import '@/design/studio.css'
import './mobile.css'
import MobileApp from './MobileApp.vue'

applyTheme('study')
applyColorMode(getStoredColorMode())
createApp(MobileApp).mount('#app')
