import { ref } from 'vue'

export type ThemeId = 'study' | 'claude' | 'cobalt' | 'guofeng' | 'sky' | 'ghibli' | 'shinchan'
export type ColorMode = 'light' | 'dark'
export const currentTheme = ref<ThemeId>('study')
export const colorMode = ref<ColorMode>('light')

export interface ThemeOption {
  id: ThemeId
  name: string
  subtitle: string
  colors: [string, string, string, string]
}

export const THEMES: ThemeOption[] = [
  {
    id: 'study',
    name: '墨舟笔记 · 素笔书房',
    subtitle: '素宣暖纸 + 松石墨绿 + 青绿山水',
    colors: ['#103B34', '#F9F7F0', '#104E40', '#D6B879'],
  },
  {
    id: 'claude',
    name: 'Claude 暖纸',
    subtitle: '米白纸 + 陶土橙 + 暖棕',
    colors: ['#EAE4D9', '#FFFCF7', '#AA5033', '#E0D7CA'],
  },
  {
    id: 'cobalt',
    name: 'Cobalt Graphite',
    subtitle: '深海军蓝 + 纸白 + 钴蓝',
    colors: ['#17243B', '#F4F6FA', '#315BCE', '#DCE3ED'],
  },
  {
    id: 'guofeng',
    name: '国风',
    subtitle: '宣纸 + 朱砂 + 墨色',
    colors: ['#EEE5D4', '#FFFCF5', '#9C3C2E', '#DDD0BB'],
  },
  {
    id: 'sky',
    name: '天空蓝',
    subtitle: '冷白 + 天蓝 + 深海蓝',
    colors: ['#E7F2F9', '#FFFFFF', '#076B9D', '#D6E6F1'],
  },
  {
    id: 'ghibli',
    name: '宫崎骏风',
    subtitle: '森系手绘 + 森林绿 + 夕照橙',
    colors: ['#293E30', '#FFFDF5', '#507240', '#DCDCC8'],
  },
  {
    id: 'shinchan',
    name: '蜡笔日常',
    subtitle: '奶油黄 + 蜡笔红 + 手绘小新与小白',
    colors: ['#FFF1BB', '#FFFCF5', '#E73545', '#B6DAEC'],
  },
]

const STORAGE_KEY = 'shike-theme'
const MIGRATION_V2_KEY = 'shike-theme-default-v2'
const COLOR_MODE_KEY = 'shike-color-mode'
const FONT_SIZE_KEY = 'shike-article-font-size'

export const articleFontSize = ref<string>('16.5')

export function isThemeId(value: string | null): value is ThemeId {
  return THEMES.some(theme => theme.id === value)
}

export function getStoredTheme(): ThemeId {
  const preview = new URLSearchParams(window.location.search).get('theme')
  if (isThemeId(preview)) return preview

  const stored = localStorage.getItem(STORAGE_KEY)
  if (!localStorage.getItem(MIGRATION_V2_KEY)) {
    localStorage.setItem(MIGRATION_V2_KEY, '1')
    if (!stored || stored === 'shinchan') {
      localStorage.setItem(STORAGE_KEY, 'study')
      return 'study'
    }
  }

  return isThemeId(stored) ? stored : 'study'
}

export function applyTheme(id: ThemeId) {
  currentTheme.value = id
  document.documentElement.dataset.theme = id
  localStorage.setItem(STORAGE_KEY, id)
  localStorage.setItem(MIGRATION_V2_KEY, '1')
  // 预览用 ?theme= 只生效一次，避免后续刷新覆盖用户选择
  const url = new URL(window.location.href)
  if (url.searchParams.has('theme')) {
    url.searchParams.delete('theme')
    window.history.replaceState(null, '', url.toString())
  }
}

export function getStoredColorMode(): ColorMode {
  const stored = localStorage.getItem(COLOR_MODE_KEY)
  return stored === 'dark' ? 'dark' : 'light'
}

export function applyColorMode(mode: ColorMode) {
  colorMode.value = mode
  document.documentElement.dataset.colorMode = mode
  localStorage.setItem(COLOR_MODE_KEY, mode)
}

export function toggleColorMode() {
  applyColorMode(colorMode.value === 'dark' ? 'light' : 'dark')
}

export function initArticleFontSize() {
  const stored = localStorage.getItem(FONT_SIZE_KEY)
  if (stored && ['15', '16.5', '18'].includes(stored)) {
    articleFontSize.value = stored
  }
  document.documentElement.style.setProperty('--article-font-size', `${articleFontSize.value}px`)
}

export function applyArticleFontSize(size: string) {
  articleFontSize.value = size
  localStorage.setItem(FONT_SIZE_KEY, size)
  document.documentElement.style.setProperty('--article-font-size', `${size}px`)
}
