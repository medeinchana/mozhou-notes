import { ref } from 'vue'

export type ThemeId = 'study' | 'claude' | 'cobalt' | 'guofeng' | 'sky' | 'ghibli' | 'shinchan'
export type ColorMode = 'light' | 'dark'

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

const STORAGE_KEYS = {
  theme: 'mozhou-theme',
  colorMode: 'mozhou-color-mode',
  fontSize: 'mozhou-article-font-size',
} as const

const LEGACY_KEYS = {
  theme: 'shike-theme',
  themeMigratedV2: 'shike-theme-default-v2',
  colorMode: 'shike-color-mode',
  fontSize: 'shike-article-font-size',
} as const

const ALLOWED_FONT_SIZES = new Set(['15', '16.5', '18'])
const THEME_ID_SET = new Set<string>(THEMES.map(item => item.id))

export const currentTheme = ref<ThemeId>('study')
export const colorMode = ref<ColorMode>('light')
export const articleFontSize = ref<string>('16.5')

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function writeStorage(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // 隐私模式或存储配额耗尽时降级为内存态
  }
}

function migrateStorageValue(primaryKey: string, legacyKey: string): string | null {
  const direct = readStorage(primaryKey)
  if (direct !== null) return direct
  const legacy = readStorage(legacyKey)
  if (legacy !== null) {
    writeStorage(primaryKey, legacy)
  }
  return legacy
}

export function isThemeId(value: string | null): value is ThemeId {
  return value !== null && THEME_ID_SET.has(value)
}

export function getStoredTheme(): ThemeId {
  const queryPreview = new URLSearchParams(window.location.search).get('theme')
  if (isThemeId(queryPreview)) return queryPreview

  const mozhouStored = readStorage(STORAGE_KEYS.theme)
  if (isThemeId(mozhouStored)) return mozhouStored

  const legacyStored = readStorage(LEGACY_KEYS.theme)
  const legacyV2Done = Boolean(readStorage(LEGACY_KEYS.themeMigratedV2))
  if (!legacyV2Done && (!legacyStored || legacyStored === 'shinchan')) {
    writeStorage(STORAGE_KEYS.theme, 'study')
    return 'study'
  }

  const resolved: ThemeId = isThemeId(legacyStored) ? legacyStored : 'study'
  writeStorage(STORAGE_KEYS.theme, resolved)
  return resolved
}

export function applyTheme(id: ThemeId): void {
  currentTheme.value = id
  document.documentElement.dataset.theme = id
  writeStorage(STORAGE_KEYS.theme, id)

  const currentUrl = new URL(window.location.href)
  if (currentUrl.searchParams.has('theme')) {
    currentUrl.searchParams.delete('theme')
    window.history.replaceState(null, '', currentUrl.toString())
  }
}

export function getStoredColorMode(): ColorMode {
  const stored = migrateStorageValue(STORAGE_KEYS.colorMode, LEGACY_KEYS.colorMode)
  return stored === 'dark' ? 'dark' : 'light'
}

export function applyColorMode(mode: ColorMode): void {
  colorMode.value = mode
  document.documentElement.dataset.colorMode = mode
  writeStorage(STORAGE_KEYS.colorMode, mode)
}

export function toggleColorMode(): void {
  applyColorMode(colorMode.value === 'dark' ? 'light' : 'dark')
}

export function initArticleFontSize(): void {
  const stored = migrateStorageValue(STORAGE_KEYS.fontSize, LEGACY_KEYS.fontSize)
  if (stored && ALLOWED_FONT_SIZES.has(stored)) {
    articleFontSize.value = stored
  }
  document.documentElement.style.setProperty('--article-font-size', `${articleFontSize.value}px`)
}

export function applyArticleFontSize(size: string): void {
  const normalized = ALLOWED_FONT_SIZES.has(size) ? size : '16.5'
  articleFontSize.value = normalized
  writeStorage(STORAGE_KEYS.fontSize, normalized)
  document.documentElement.style.setProperty('--article-font-size', `${normalized}px`)
}
