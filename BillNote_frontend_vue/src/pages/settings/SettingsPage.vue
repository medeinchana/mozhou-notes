<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch, type Component } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  AlertCircle,
  AudioLines,
  BookMarked,
  BookOpen,
  Boxes,
  Check,
  CheckCircle2,
  Image as ImageIcon,
  Info,
  LoaderCircle,
  Music2,
  Palette,
  PenLine,
  Plus,
  RefreshCw,
  Smartphone,
  Sparkles,
  Terminal,
  Tv,
  X,
} from 'lucide-vue-next'
import AgentSettings from '@/components/settings/AgentSettings.vue'
import ApiKeyLink from '@/components/settings/ApiKeyLink.vue'
import CompanionSettings from '@/components/settings/CompanionSettings.vue'
import DouyinSettings from '@/components/settings/DouyinSettings.vue'
import NoteStyleSettings from '@/components/settings/NoteStyleSettings.vue'
import ObsidianSettings from '@/components/settings/ObsidianSettings.vue'
import TranscriberSettings from '@/components/settings/TranscriberSettings.vue'
import VisualSettings from '@/components/settings/VisualSettings.vue'
import XiaohongshuSettings from '@/components/settings/XiaohongshuSettings.vue'
import {
  THEMES,
  applyArticleFontSize,
  applyColorMode,
  applyTheme,
  articleFontSize,
  colorMode,
  currentTheme,
  type ColorMode,
  type ThemeId,
} from '@/design/themes'
import { api, type ApiModel, type ApiProvider } from '@/services/api'
import {
  formatModelDisplayLabel,
  isCliAgentProvider,
  isKeylessProvider,
  isProviderUsable,
} from '@/utils/modelPicker'

interface SettingsSection {
  key: string
  label: string
  icon: Component
}

const SETTINGS_SECTIONS: ReadonlyArray<SettingsSection> = [
  { key: 'model', label: '模型服务', icon: Boxes },
  { key: 'transcriber', label: '转写引擎', icon: AudioLines },
  { key: 'visual', label: '画面识别', icon: ImageIcon },
  { key: 'style', label: '笔记风格', icon: PenLine },
  { key: 'agent', label: 'AI 助手', icon: Sparkles },
  { key: 'obsidian', label: 'Obsidian', icon: BookOpen },
  { key: 'companion', label: '多端互联', icon: Smartphone },
  { key: 'bilibili', label: 'B 站设置', icon: Tv },
  { key: 'douyin', label: '抖音设置', icon: Music2 },
  { key: 'xiaohongshu', label: '小红书设置', icon: BookMarked },
  { key: 'appearance', label: '外观', icon: Palette },
  { key: 'about', label: '关于', icon: Info },
]

const route = useRoute()
const router = useRouter()

function resolveValidTab(raw: unknown): string {
  const candidate = String(raw || '')
  return SETTINGS_SECTIONS.some(sec => sec.key === candidate) ? candidate : 'model'
}

const activeTabKey = ref(resolveValidTab(route.query.tab))

watch(
  () => route.query.tab,
  nextTab => {
    activeTabKey.value = resolveValidTab(nextTab)
  },
)

watch(activeTabKey, tab => {
  if (route.query.tab !== tab) {
    void router.replace({ query: { ...route.query, tab } })
  }
})

// ==================== 模型供应商与模型注册表 ====================

const providerList = ref<ApiProvider[]>([])
const currentProviderId = ref('')
const activeProvider = computed(
  () => providerList.value.find(item => item.id === currentProviderId.value) ?? null,
)
const activeIsCli = computed(() =>
  Boolean(activeProvider.value && isCliAgentProvider(activeProvider.value)),
)

const providerDraft = reactive({ name: '', base_url: '', api_key: '' })
const customProviderDraft = reactive({ name: '', base_url: '', api_key: '' })
const createModalOpen = ref(false)

const enabledModelList = ref<ApiModel[]>([])
const remoteModelCatalog = ref<ApiModel[]>([])
const catalogFilter = ref('')
const candidateModelId = ref('')

const feedbackNotice = ref('')
const savingProvider = ref(false)
const verifyingConnection = ref(false)
const fetchingCatalog = ref(false)

function resolveModelIdentifier(entry: ApiModel): string {
  return String(entry.model_name ?? entry.id)
}

const visibleCatalogModels = computed(() => {
  const needle = catalogFilter.value.trim().toLowerCase()
  if (!needle) return remoteModelCatalog.value
  return remoteModelCatalog.value.filter(entry => {
    const code = resolveModelIdentifier(entry).toLowerCase()
    const alias = String(entry.name ?? '').toLowerCase()
    return code.includes(needle) || alias.includes(needle)
  })
})

watch(visibleCatalogModels, candidates => {
  if (!candidates.length) {
    candidateModelId.value = ''
    return
  }
  if (!candidates.some(entry => resolveModelIdentifier(entry) === candidateModelId.value)) {
    candidateModelId.value = resolveModelIdentifier(candidates[0])
  }
})

function isDeepSeekEndpoint(draft: { name: string; base_url: string }, providerId?: string): boolean {
  const endpoint = draft.base_url.trim()
  if (endpoint) return /^https:\/\/api\.deepseek\.com(?:\/|$)/i.test(endpoint)
  return providerId === 'deepseek' || draft.name.trim().toLowerCase() === 'deepseek'
}

function hasCredentialsReady(provider: ApiProvider): boolean {
  if (isCliAgentProvider(provider)) return provider.cli_available !== false
  return Boolean(provider.api_key) || isKeylessProvider(provider)
}

function statusIndicatorTone(provider: ApiProvider): string {
  if (isProviderUsable(provider)) return 'bg-success'
  if (isCliAgentProvider(provider) && provider.cli_available === false) return 'bg-warning'
  return 'bg-line'
}

function statusIndicatorHint(provider: ApiProvider): string {
  if (isProviderUsable(provider)) {
    return isCliAgentProvider(provider) ? '本机 CLI 已就绪' : '已配置并启用'
  }
  if (isCliAgentProvider(provider) && provider.cli_available === false) {
    return '未检测到本机 CLI'
  }
  return provider.enabled ? '未配置 API Key' : '已停用'
}

function rankProviders(items: ReadonlyArray<ApiProvider>): ApiProvider[] {
  return [...items].sort(
    (lhs, rhs) =>
      Number(isProviderUsable(rhs)) - Number(isProviderUsable(lhs)) ||
      Number(isCliAgentProvider(rhs)) - Number(isCliAgentProvider(lhs)) ||
      Number(hasCredentialsReady(rhs)) - Number(hasCredentialsReady(lhs)) ||
      lhs.name.localeCompare(rhs.name, 'zh-CN'),
  )
}

function formatError(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

async function fetchProviderRegistry() {
  try {
    const rawList = await api.listProviders()
    providerList.value = rankProviders(rawList)
    const retained = providerList.value.find(item => item.id === currentProviderId.value)
    await focusProvider(retained ?? providerList.value[0])
  } catch (err) {
    feedbackNotice.value = formatError(err)
  }
}

function jumpToTranscriberProvider(providerId: string) {
  activeTabKey.value = 'model'
  currentProviderId.value = providerId
  void focusProvider(providerList.value.find(item => item.id === providerId))
}

async function focusProvider(target?: ApiProvider) {
  if (!target) return
  currentProviderId.value = target.id
  providerDraft.name = target.name
  providerDraft.base_url = target.base_url
  providerDraft.api_key = target.api_key
  candidateModelId.value = ''
  catalogFilter.value = ''
  feedbackNotice.value = ''
  await syncProviderModels()
}

async function syncProviderModels(announceResult = false) {
  enabledModelList.value = []
  remoteModelCatalog.value = []

  const target = activeProvider.value
  if (!target) return
  if (!target.api_key && !isKeylessProvider(target)) return

  const lockedId = target.id
  fetchingCatalog.value = true
  try {
    const [enabled, upstream] = await Promise.all([
      api.listEnabledModels(lockedId),
      api.listModels(lockedId).catch((err: unknown) => ({
        models: [] as ApiModel[],
        error: formatError(err),
      })),
    ])
    if (activeProvider.value?.id !== lockedId) return

    enabledModelList.value = enabled
    remoteModelCatalog.value = upstream.models ?? []
    candidateModelId.value = remoteModelCatalog.value[0]
      ? resolveModelIdentifier(remoteModelCatalog.value[0])
      : ''

    if (announceResult) {
      feedbackNotice.value = remoteModelCatalog.value.length
        ? `已刷新 ${target.name} 模型列表（共 ${remoteModelCatalog.value.length} 个上游模型）`
        : upstream.error || `未读取到 ${target.name} 上游模型`
    }
  } catch (err) {
    if (activeProvider.value?.id === lockedId) {
      feedbackNotice.value = formatError(err)
    }
  } finally {
    if (activeProvider.value?.id === lockedId) {
      fetchingCatalog.value = false
    }
  }
}

async function reloadCliProviderState() {
  const target = activeProvider.value
  if (!target || fetchingCatalog.value) return
  const lockedId = target.id
  fetchingCatalog.value = true
  feedbackNotice.value = ''
  try {
    providerList.value = rankProviders(await api.listProviders())
    currentProviderId.value = lockedId
  } catch (err) {
    feedbackNotice.value = formatError(err)
    fetchingCatalog.value = false
    return
  }
  await syncProviderModels(true)
}

async function commitProviderChanges() {
  const target = activeProvider.value
  if (!target) return
  savingProvider.value = true
  try {
    await api.updateProvider({
      id: target.id,
      name: providerDraft.name,
      base_url: providerDraft.base_url,
      api_key: providerDraft.api_key,
    })
    target.name = providerDraft.name
    target.base_url = providerDraft.base_url
    target.api_key = providerDraft.api_key
    await syncProviderModels()
    feedbackNotice.value = `${providerDraft.name} 配置已保存`
  } catch (err) {
    feedbackNotice.value = formatError(err)
  } finally {
    savingProvider.value = false
  }
}

async function verifyProviderConnectivity() {
  const target = activeProvider.value
  if (!target || verifyingConnection.value) return
  verifyingConnection.value = true
  feedbackNotice.value = ''
  try {
    const sampleModel = enabledModelList.value[0]
      ? resolveModelIdentifier(enabledModelList.value[0])
      : undefined
    await api.connectTest(target.id, sampleModel)
    feedbackNotice.value = `${target.name} 连接正常`
  } catch (err) {
    feedbackNotice.value = formatError(err)
  } finally {
    verifyingConnection.value = false
  }
}

async function flipProviderEnabled(target: ApiProvider) {
  try {
    const nextFlag = target.enabled ? 0 : 1
    await api.updateProvider({ id: target.id, enabled: nextFlag })
    target.enabled = nextFlag
  } catch (err) {
    feedbackNotice.value = formatError(err)
  }
}

async function registerCustomProvider() {
  const cleanName = customProviderDraft.name.trim()
  const cleanUrl = customProviderDraft.base_url.trim()
  if (!cleanName || !cleanUrl) {
    feedbackNotice.value = '请填写供应商名称与 Base URL'
    return
  }
  try {
    await api.addProvider({
      name: cleanName,
      base_url: cleanUrl,
      api_key: customProviderDraft.api_key,
      logo: cleanName.slice(0, 1).toUpperCase(),
      type: 'custom',
    })
    createModalOpen.value = false
    customProviderDraft.name = ''
    customProviderDraft.base_url = ''
    customProviderDraft.api_key = ''
    await fetchProviderRegistry()
    const inserted = providerList.value.find(item => item.name === cleanName)
    if (inserted) await focusProvider(inserted)
    feedbackNotice.value = `已添加供应商 ${cleanName}`
  } catch (err) {
    feedbackNotice.value = formatError(err)
  }
}

async function enablePickedModel() {
  const target = activeProvider.value
  if (!target || !candidateModelId.value) return
  try {
    const chosen = candidateModelId.value
    await api.addModel(target.id, chosen)
    await syncProviderModels()
    feedbackNotice.value = `已启用模型 ${chosen}`
  } catch (err) {
    feedbackNotice.value = formatError(err)
  }
}

async function disableSavedModel(entry: ApiModel) {
  const code = resolveModelIdentifier(entry)
  if (!window.confirm(`确定移除模型 ${code} 吗？`)) return
  try {
    await api.deleteModel(entry.id)
    await syncProviderModels()
  } catch (err) {
    feedbackNotice.value = formatError(err)
  }
}

// ==================== B 站 Cookie 与外观偏好 ====================

const bilibiliCookie = ref('')
const savingBilibiliCookie = ref(false)
const bilibiliCookieNotice = ref('')
const bilibiliCookieErr = ref('')

async function fetchBilibiliCookie() {
  try {
    bilibiliCookie.value = (await api.getDownloaderCookie('bilibili'))?.cookie ?? ''
  } catch (err) {
    bilibiliCookieErr.value = formatError(err)
  }
}

async function persistBilibiliCookie() {
  savingBilibiliCookie.value = true
  bilibiliCookieNotice.value = ''
  bilibiliCookieErr.value = ''
  try {
    await api.saveDownloaderCookie('bilibili', bilibiliCookie.value.trim())
    bilibiliCookieNotice.value = 'B 站 Cookie 已保存。'
  } catch (err) {
    bilibiliCookieErr.value = formatError(err)
  } finally {
    savingBilibiliCookie.value = false
  }
}

function selectThemeOption(id: ThemeId) {
  applyTheme(id)
}

function selectColorScheme(mode: ColorMode) {
  applyColorMode(mode)
}

function selectReaderFontSize(size: string) {
  applyArticleFontSize(size)
}

onMounted(() => {
  void fetchProviderRegistry()
  void fetchBilibiliCookie()
})
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="atelier-home-canvas settings-page">
      <div class="grid grid-cols-1 items-start gap-7 md:grid-cols-[200px_minmax(0,1fr)]">
        <!-- 左侧帧笺设置栏（对齐《模型服务配置页-13.png》～《关于-20.png》） -->
        <aside class="settings-nav !static !p-3">
          <h1 class="mb-3 px-2.5 font-serif text-[26px] font-bold tracking-[-0.02em] text-ink">设置</h1>
          <button
            v-for="sec in SETTINGS_SECTIONS"
            :key="sec.key"
            type="button"
            :aria-selected="activeTabKey === sec.key"
            class="mb-1 flex w-full items-center gap-2.5 rounded-[9px] px-3 py-2.5 text-left text-[13.5px] transition-colors"
            :class="
              activeTabKey === sec.key
                ? 'is-active bg-accent-soft font-semibold text-accent'
                : 'text-ink-2 hover:bg-surface-2 hover:text-ink'
            "
            @click="activeTabKey = sec.key"
          >
            <component :is="sec.icon" :size="15.5" :stroke-width="1.8" />
            <span>{{ sec.label }}</span>
          </button>
        </aside>

        <section class="settings-panel min-w-0 flex-1">
          <!-- 模型服务：左供应商列表 + 右详情 -->
          <div v-if="activeTabKey === 'model'" class="space-y-5">
            <div>
              <h2 class="font-serif !text-[24px] font-bold text-ink">模型服务</h2>
              <p class="mt-1 text-[13px] text-muted">
                无需连接 Agent，工作台可直接调用本机 CLI 或模型 API 生成笔记。CLI 使用已登录的账号，也可能联网并消耗账号额度。
              </p>
            </div>

            <div class="provider-layout">
              <aside class="provider-nav rounded-xl border border-line bg-paper/65 p-3">
                <div class="mb-2.5 flex items-center justify-between px-1">
                  <span class="font-serif text-[14.5px] font-bold text-ink">供应商</span>
                  <button
                    type="button"
                    class="inline-flex h-7 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[12px] font-medium text-ink-2 hover:border-accent hover:text-accent"
                    @click="createModalOpen = !createModalOpen"
                  >
                    <Plus :size="12.5" /> 添加
                  </button>
                </div>

                <div v-if="createModalOpen" class="mb-3 space-y-2 rounded-xl border border-line bg-surface p-3">
                  <input
                    v-model="customProviderDraft.name"
                    class="h-8 w-full rounded-[7px] border border-line px-2 text-[12px] outline-none focus:border-accent"
                    placeholder="名称，如 DeepSeek"
                  />
                  <input
                    v-model="customProviderDraft.base_url"
                    class="h-8 w-full rounded-[7px] border border-line px-2 text-[12px] outline-none focus:border-accent"
                    placeholder="Base URL"
                  />
                  <input
                    v-model="customProviderDraft.api_key"
                    type="password"
                    class="h-8 w-full rounded-[7px] border border-line px-2 font-mono text-[12px] outline-none focus:border-accent"
                    placeholder="API Key"
                  />
                  <ApiKeyLink v-if="isDeepSeekEndpoint(customProviderDraft)" provider="DeepSeek" />
                  <div class="flex gap-2">
                    <button
                      type="button"
                      class="h-8 flex-1 rounded-[7px] bg-accent text-[12px] font-medium text-white"
                      @click="registerCustomProvider"
                    >
                      创建
                    </button>
                    <button
                      type="button"
                      class="h-8 rounded-[7px] border border-line px-2.5 text-[12px] text-muted"
                      @click="createModalOpen = false"
                    >
                      取消
                    </button>
                  </div>
                </div>

                <button
                  v-for="prov in providerList"
                  :key="prov.id"
                  type="button"
                  class="relative mb-1 flex w-full items-center gap-2.5 rounded-[9px] px-2.5 py-2.5 text-left transition-colors"
                  :class="
                    currentProviderId === prov.id
                      ? 'bg-accent-soft font-semibold text-accent'
                      : 'text-ink-2 hover:bg-surface hover:text-ink'
                  "
                  @click="focusProvider(prov)"
                >
                  <span
                    v-if="currentProviderId === prov.id"
                    class="absolute left-0 top-1.5 bottom-1.5 w-[3px] rounded-full bg-accent"
                    aria-hidden="true"
                  />
                  <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-[7px] border border-line/70 bg-surface text-[12px] font-semibold text-accent">
                    <Terminal v-if="isCliAgentProvider(prov)" :size="13" />
                    <template v-else>{{ prov.name.slice(0, 1) }}</template>
                  </span>
                  <span class="min-w-0 flex-1 truncate text-[13px]">{{ prov.name }}</span>
                  <span
                    class="h-1.5 w-1.5 shrink-0 rounded-full"
                    :class="statusIndicatorTone(prov)"
                    :title="statusIndicatorHint(prov)"
                  />
                </button>
              </aside>

              <section v-if="activeProvider" class="glass-card min-w-0 flex-1 rounded-[14px] p-5">
                <div class="flex items-start justify-between gap-3 border-b border-line-soft pb-4">
                  <div class="min-w-0">
                    <div class="flex flex-wrap items-center gap-2">
                      <h3 class="font-serif text-[19px] font-bold text-ink">{{ activeProvider.name }}</h3>
                      <span
                        v-if="activeIsCli"
                        class="inline-flex items-center gap-1 rounded-full border border-accent/25 bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent"
                      >
                        <Terminal :size="11" />
                        本机 CLI
                      </span>
                    </div>
                    <p class="mt-1 truncate font-mono text-[11.5px] text-faint">{{ activeProvider.base_url }}</p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="Boolean(activeProvider.enabled)"
                    class="inline-flex shrink-0 items-center gap-2 text-[12.5px] font-medium text-ink-2"
                    @click="flipProviderEnabled(activeProvider)"
                  >
                    <span class="zj-switch-track" :class="{ 'is-on': Boolean(activeProvider.enabled) }">
                      <span class="zj-switch-thumb" />
                    </span>
                    <span>{{ activeProvider.enabled ? '已启用' : '已停用' }}</span>
                  </button>
                </div>

                <div
                  v-if="activeIsCli"
                  class="mt-5 space-y-3 rounded-[12px] border p-4"
                  :class="
                    activeProvider.cli_available !== false
                      ? 'border-success/25 bg-success/5'
                      : 'border-warning/30 bg-warning/10'
                  "
                >
                  <div class="flex items-start gap-2.5">
                    <CheckCircle2
                      v-if="activeProvider.cli_available !== false"
                      :size="16"
                      class="mt-0.5 shrink-0 text-success"
                    />
                    <AlertCircle v-else :size="16" class="mt-0.5 shrink-0 text-warning" />
                    <div class="min-w-0 flex-1">
                      <p
                        class="text-[13px] font-medium"
                        :class="activeProvider.cli_available !== false ? 'text-ink' : 'text-warning'"
                      >
                        {{
                          activeProvider.cli_available !== false
                            ? '已检测到本机 CLI · 免 API Key 直连'
                            : '未检测到本机 CLI 可执行文件'
                        }}
                      </p>
                      <p
                        v-if="activeProvider.cli_available !== false && activeProvider.cli_path"
                        class="mt-1 break-all font-mono text-[11.5px] text-muted"
                      >
                        {{ activeProvider.cli_path }}
                      </p>
                      <p
                        v-else-if="activeProvider.cli_available !== false && activeProvider.cli_command"
                        class="mt-1 break-all font-mono text-[11.5px] text-muted"
                      >
                        命令：{{ activeProvider.cli_command }}
                      </p>
                      <p v-else class="mt-1 text-[12px] leading-5 text-muted">
                        {{ activeProvider.cli_hint || '请先安装并登录对应本机 CLI，确保命令在系统 PATH 中可用后刷新。' }}
                      </p>
                    </div>
                  </div>

                  <p
                    v-if="activeProvider.cli_available !== false && activeProvider.cli_hint"
                    class="text-[11.5px] leading-5 text-muted"
                  >
                    {{ activeProvider.cli_hint }}
                  </p>

                  <div class="flex flex-wrap items-center gap-2 pt-0.5">
                    <button
                      type="button"
                      class="inline-flex h-9 items-center gap-1.5 rounded-[8px] bg-accent px-4 text-[12.5px] font-medium text-white disabled:opacity-50"
                      :disabled="verifyingConnection || activeProvider.cli_available === false"
                      @click="verifyProviderConnectivity"
                    >
                      <LoaderCircle v-if="verifyingConnection" :size="13" class="animate-spin" />
                      {{ verifyingConnection ? '测试中…' : '测试连接' }}
                    </button>
                    <button
                      type="button"
                      class="inline-flex h-9 items-center gap-1.5 rounded-[8px] border border-line bg-surface px-3.5 text-[12.5px] text-ink-2 hover:bg-surface-2 disabled:opacity-50"
                      :disabled="fetchingCatalog"
                      @click="reloadCliProviderState"
                    >
                      <RefreshCw :size="13" :class="{ 'animate-spin': fetchingCatalog }" />
                      {{ fetchingCatalog ? '刷新中…' : '刷新模型列表' }}
                    </button>
                  </div>
                </div>

                <template v-else>
                  <div class="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label class="text-[12px] text-muted">
                      显示名称
                      <input
                        v-model="providerDraft.name"
                        class="mt-1 h-9 w-full rounded-[8px] border border-line bg-surface-2 px-3 text-[12.5px] outline-none focus:border-accent"
                      />
                    </label>
                    <label class="text-[12px] text-muted">
                      接口地址 (Base URL)
                      <input
                        v-model="providerDraft.base_url"
                        class="mt-1 h-9 w-full rounded-[8px] border border-line bg-surface-2 px-3 font-mono text-[12px] outline-none focus:border-accent"
                      />
                    </label>
                  </div>
                  <label class="mt-3 block text-[12px] text-muted">
                    API Key
                    <input
                      v-model="providerDraft.api_key"
                      type="password"
                      placeholder="sk-..."
                      class="mt-1 h-9 w-full rounded-[8px] border border-line bg-surface-2 px-3 font-mono text-[12px] outline-none focus:border-accent"
                    />
                  </label>
                  <ApiKeyLink
                    v-if="isDeepSeekEndpoint(providerDraft, currentProviderId)"
                    provider="DeepSeek"
                    class="mt-2"
                  />

                  <div class="mt-4 flex flex-wrap gap-2">
                    <button
                      type="button"
                      class="h-9 rounded-[8px] bg-accent px-4 text-[12.5px] font-medium text-white disabled:opacity-50"
                      :disabled="savingProvider"
                      @click="commitProviderChanges"
                    >
                      {{ savingProvider ? '保存中…' : '保存配置' }}
                    </button>
                    <button
                      type="button"
                      class="h-9 rounded-[8px] border border-line px-4 text-[12.5px] text-muted hover:bg-surface-2 disabled:opacity-50"
                      :disabled="verifyingConnection"
                      @click="verifyProviderConnectivity"
                    >
                      {{ verifyingConnection ? '测试中…' : '测试连接' }}
                    </button>
                  </div>
                </template>

                <div class="mt-6 border-t border-line-soft pt-4">
                  <div class="flex items-center justify-between">
                    <h4 class="text-[13.5px] font-semibold text-ink">已启用模型</h4>
                    <span class="text-[11.5px] text-faint">{{ enabledModelList.length }} 个可用</span>
                  </div>

                  <div class="mt-3 flex flex-wrap gap-2">
                    <span
                      v-for="entry in enabledModelList"
                      :key="String(entry.id)"
                      class="glass-chip inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11.5px] text-ink-2"
                    >
                      {{ formatModelDisplayLabel(activeProvider.id, resolveModelIdentifier(entry)) }}
                      <button
                        type="button"
                        class="text-faint hover:text-red-500"
                        :aria-label="`移除模型 ${resolveModelIdentifier(entry)}`"
                        @click="disableSavedModel(entry)"
                      >
                        <X :size="11" />
                      </button>
                    </span>
                    <span v-if="!enabledModelList.length" class="text-[12px] text-faint">
                      {{ fetchingCatalog ? '正在读取模型目录…' : '暂未启用模型，请从下方上游目录中选择并添加。' }}
                    </span>
                  </div>

                  <div class="mt-4 flex flex-wrap items-center gap-2">
                    <input
                      v-model="catalogFilter"
                      placeholder="筛选上游模型…"
                      aria-label="筛选上游模型"
                      class="h-9 w-[180px] rounded-[8px] border border-line bg-surface-2 px-3 text-[12px] outline-none focus:border-accent"
                    />
                    <select
                      v-model="candidateModelId"
                      :disabled="fetchingCatalog || !visibleCatalogModels.length"
                      aria-label="选择要启用的上游模型"
                      class="h-9 min-w-[180px] flex-1 rounded-[8px] border border-line bg-surface-2 px-2 text-[12px] outline-none"
                    >
                      <option v-if="!visibleCatalogModels.length" value="">
                        {{ fetchingCatalog ? '正在读取上游目录…' : '暂无可选上游模型' }}
                      </option>
                      <option
                        v-for="entry in visibleCatalogModels"
                        :key="String(entry.id)"
                        :value="resolveModelIdentifier(entry)"
                      >
                        {{ formatModelDisplayLabel(activeProvider.id, resolveModelIdentifier(entry)) }}
                      </option>
                    </select>
                    <button
                      type="button"
                      :disabled="!candidateModelId || fetchingCatalog"
                      class="h-9 rounded-[8px] border border-line px-3.5 text-[12px] font-medium text-ink-2 hover:border-accent hover:text-accent disabled:opacity-50"
                      @click="enablePickedModel"
                    >
                      启用模型
                    </button>
                  </div>
                </div>

                <p v-if="feedbackNotice" class="mt-3 text-[12px] text-muted" role="status">
                  {{ feedbackNotice }}
                </p>
              </section>
            </div>
          </div>

          <!-- 子模块设置面板 -->
          <TranscriberSettings v-else-if="activeTabKey === 'transcriber'" @open-models="jumpToTranscriberProvider" />
          <VisualSettings v-else-if="activeTabKey === 'visual'" @open-models="activeTabKey = 'model'" />
          <NoteStyleSettings v-else-if="activeTabKey === 'style'" />
          <AgentSettings v-else-if="activeTabKey === 'agent'" />
          <ObsidianSettings v-else-if="activeTabKey === 'obsidian'" />
          <CompanionSettings v-else-if="activeTabKey === 'companion'" />
          <DouyinSettings v-else-if="activeTabKey === 'douyin'" />
          <XiaohongshuSettings v-else-if="activeTabKey === 'xiaohongshu'" />

          <!-- B 站设置 -->
          <div v-else-if="activeTabKey === 'bilibili'" class="space-y-5">
            <div class="flex flex-wrap items-center gap-3">
              <span class="inline-grid h-9 w-9 place-items-center rounded-xl bg-[#FCEEF2] text-[#EB5783]">
                <Tv :size="20" />
              </span>
              <h2 class="font-serif !text-[24px] font-bold text-ink">B 站设置</h2>
              <span class="text-line">|</span>
              <span class="text-[13.5px] text-muted">支持字幕与高清音频</span>
            </div>

            <div class="space-y-3 rounded-2xl border border-line bg-paper/75 p-5">
              <h3 class="font-serif text-[16px] font-bold text-ink">B 站 Cookie</h3>
              <textarea
                v-model="bilibiliCookie"
                rows="5"
                autocomplete="off"
                spellcheck="false"
                :disabled="savingBilibiliCookie"
                class="w-full rounded-xl border border-line bg-surface p-3.5 font-mono text-[12.5px] outline-none focus:border-accent"
                placeholder="粘贴本平台 Cookie（SESSDATA=...; bili_jct=...;）"
              />
              <p class="text-[12px] text-muted">仅保存在本机</p>
              <div>
                <button
                  type="button"
                  :disabled="savingBilibiliCookie"
                  class="h-9 rounded-lg bg-accent px-5 text-[13px] font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
                  @click="persistBilibiliCookie"
                >
                  {{ savingBilibiliCookie ? '保存中…' : '保存 Cookie' }}
                </button>
              </div>
              <p v-if="bilibiliCookieNotice" class="text-xs text-accent" role="status">{{ bilibiliCookieNotice }}</p>
              <p v-if="bilibiliCookieErr" class="text-xs text-red-600" role="alert">{{ bilibiliCookieErr }}</p>
            </div>

            <details class="rounded-xl border border-line bg-paper/65 px-5 py-3.5">
              <summary class="cursor-pointer font-serif text-[14.5px] font-semibold text-ink select-none">
                连接说明
              </summary>
              <p class="mt-2.5 text-[12.5px] leading-6 text-muted">
                在浏览器登录 bilibili.com 后打开开发者工具（F12 → Network），复制任意请求头中的完整 Cookie 字符串粘贴到上方保存即可解锁 1080P 视频与 AI 字幕获取。
              </p>
            </details>
          </div>

          <!-- 外观设置 -->
          <div v-else-if="activeTabKey === 'appearance'" class="space-y-7">
            <div>
              <h2 class="font-serif !text-[24px] font-bold text-ink">外观</h2>
              <p class="mt-1 text-[13px] text-muted">自定义笔记的阅读效果与界面风格，获得更舒适、专注的视频学习体验。</p>
            </div>

            <div>
              <p class="mb-3 font-serif text-[14.5px] font-bold text-ink">阅读效果</p>
              <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <!-- 浅色纸感预览卡 -->
                <button
                  type="button"
                  class="relative overflow-hidden rounded-2xl border-2 bg-[#FAF9F4] text-left transition-all"
                  :class="colorMode === 'light' ? 'border-[#14533C] shadow-sm' : 'border-[#E1DFD7] hover:border-[#14533C]/45'"
                  :aria-pressed="colorMode === 'light'"
                  @click="selectColorScheme('light')"
                >
                  <span
                    v-if="colorMode === 'light'"
                    class="absolute right-3.5 top-3.5 grid h-6 w-6 place-items-center rounded-full bg-[#14533C] text-white"
                  >
                    <Check :size="13.5" />
                  </span>
                  <div class="flex items-center gap-4 p-4">
                    <div class="relative h-[86px] w-[124px] shrink-0 overflow-hidden rounded-lg bg-gradient-to-br from-[#2B4F66] via-[#4C738B] to-[#D4A97E]">
                      <div
                        class="absolute inset-y-0 left-0 w-3.5 bg-black/65"
                        style="background-image: repeating-linear-gradient(180deg, transparent 0 5px, rgba(255,255,255,0.85) 5px 10px, transparent 10px 15px); background-size: 6px 15px; background-repeat: repeat-y; background-position: center;"
                      />
                    </div>
                    <div class="min-w-0 flex-1 pr-4">
                      <p class="font-serif text-[15px] font-bold text-[#171D1A]">镜头语言：从画面到意义</p>
                      <div class="mt-2 space-y-1 font-mono text-[11.5px] text-[#454F4A]">
                        <p class="truncate">00:00:00  镜头不仅是记录，更是表达。</p>
                        <p class="truncate">00:02:16  景别、运动与剪辑共同塑造节奏。</p>
                        <p class="truncate">00:05:08  通过画面组织传递情绪与主题。</p>
                      </div>
                    </div>
                  </div>
                  <div class="border-t border-[#E6E4DC] bg-[#E8F1EB] px-4 py-2 text-[13px] font-semibold text-[#14533C]">
                    浅色纸感
                  </div>
                </button>

                <!-- 深色护眼预览卡 -->
                <button
                  type="button"
                  class="relative overflow-hidden rounded-2xl border-2 bg-[#17211E] text-left transition-all"
                  :class="colorMode === 'dark' ? 'border-[#4EC499] shadow-sm' : 'border-[#27322E] hover:border-[#4EC499]/50'"
                  :aria-pressed="colorMode === 'dark'"
                  @click="selectColorScheme('dark')"
                >
                  <span
                    v-if="colorMode === 'dark'"
                    class="absolute right-3.5 top-3.5 grid h-6 w-6 place-items-center rounded-full bg-[#4EC499] text-[#0D1A15]"
                  >
                    <Check :size="13.5" />
                  </span>
                  <div class="flex items-center gap-4 p-4">
                    <div class="relative h-[86px] w-[124px] shrink-0 overflow-hidden rounded-lg bg-gradient-to-br from-[#23332C] via-[#3A5244] to-[#8C6D46]">
                      <div
                        class="absolute inset-y-0 left-0 w-3.5 bg-black/75"
                        style="background-image: repeating-linear-gradient(180deg, transparent 0 5px, rgba(255,255,255,0.75) 5px 10px, transparent 10px 15px); background-size: 6px 15px; background-repeat: repeat-y; background-position: center;"
                      />
                    </div>
                    <div class="min-w-0 flex-1 pr-4">
                      <p class="font-serif text-[15px] font-bold text-[#EEF2F0]">镜头语言：从画面到意义</p>
                      <div class="mt-2 space-y-1 font-mono text-[11.5px] text-[#B9C5BF]">
                        <p class="truncate">00:00:00  镜头不仅是记录，更是表达。</p>
                        <p class="truncate">00:02:16  景别、运动与剪辑共同塑造节奏。</p>
                        <p class="truncate">00:05:08  通过画面组织传递情绪与主题。</p>
                      </div>
                    </div>
                  </div>
                  <div class="border-t border-white/10 bg-[#212D29] px-4 py-2 text-[13px] font-semibold text-[#D6E3DD]">
                    深色护眼
                  </div>
                </button>
              </div>
            </div>

            <div>
              <p class="mb-3 font-serif text-[14.5px] font-bold text-ink">主题风格</p>
              <div class="theme-gallery grid grid-cols-2 gap-3.5 sm:grid-cols-3 lg:grid-cols-4">
                <button
                  v-for="theme in THEMES"
                  :key="theme.id"
                  type="button"
                  class="theme-choice relative rounded-[12px] border p-3 text-left transition-colors"
                  :aria-pressed="currentTheme === theme.id"
                  :style="{
                    '--preview-rail': theme.colors[0],
                    '--preview-paper': theme.colors[1],
                    '--preview-accent': theme.colors[2],
                    '--preview-line': theme.colors[3],
                  }"
                  :class="
                    currentTheme === theme.id
                      ? 'border-accent bg-accent-soft/50'
                      : 'border-line bg-surface hover:border-accent/45'
                  "
                  @click="selectThemeOption(theme.id)"
                >
                  <div class="theme-choice-preview !h-[96px]" aria-hidden="true">
                    <span class="preview-rail"><i /><i /><i /></span>
                    <span class="preview-body">
                      <i class="preview-hero">
                        <img v-if="theme.id === 'shinchan'" src="/illustrations/shinchan-study-v2.png" alt="" />
                      </i>
                      <span class="preview-stats"><i /><i /><i /></span>
                      <span class="preview-panels"><i /><i /></span>
                    </span>
                  </div>
                  <p class="text-[13px] font-semibold text-ink">{{ theme.name }}</p>
                  <p class="mt-0.5 line-clamp-1 text-[11px] text-muted">{{ theme.subtitle }}</p>
                  <span
                    v-if="currentTheme === theme.id"
                    class="absolute right-2.5 top-2.5 flex h-5 w-5 items-center justify-center rounded-full bg-accent text-white shadow-xs"
                  >
                    <Check :size="11.5" />
                  </span>
                </button>
              </div>
            </div>

            <div class="border-t border-line-soft pt-5">
              <p class="mb-3 font-serif text-[14.5px] font-bold text-ink">笔记阅读字号</p>
              <div class="grid grid-cols-1 items-center gap-4 lg:grid-cols-[180px_minmax(0,1fr)]">
                <div class="space-y-1.5">
                  <button
                    v-for="size in ['15', '16.5', '18']"
                    :key="size"
                    type="button"
                    class="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-[13.5px] transition-colors"
                    :class="
                      articleFontSize === size
                        ? 'bg-accent-soft font-semibold text-accent'
                        : 'text-ink-2 hover:bg-surface-2'
                    "
                    @click="selectReaderFontSize(size)"
                  >
                    <span
                      class="grid h-4 w-4 place-items-center rounded-full border"
                      :class="articleFontSize === size ? 'border-accent' : 'border-faint'"
                    >
                      <span v-if="articleFontSize === size" class="h-2 w-2 rounded-full bg-accent" />
                    </span>
                    <span>{{ size }}px</span>
                  </button>
                </div>

                <div class="rounded-xl border border-line bg-paper/80 p-4">
                  <p class="font-serif font-bold text-ink" :style="{ fontSize: `${Number(articleFontSize) + 2}px` }">
                    镜头语言：从画面到意义
                  </p>
                  <p class="mt-1.5 leading-7 text-ink-2" :style="{ fontSize: `${articleFontSize}px` }">
                    00:00:00  镜头不仅是记录，更是表达。景别、运动与剪辑共同塑造叙事节奏。
                  </p>
                </div>
              </div>
            </div>
          </div>

          <!-- 关于：墨舟笔记扉页 -->
          <div v-else class="relative min-h-[470px] overflow-hidden rounded-xl">
            <div class="relative z-10 max-w-[440px] space-y-6 py-2">
              <div>
                <h2 class="font-serif !text-[26px] font-bold text-ink">关于</h2>
                <p class="mt-1 text-[13.5px] text-muted">了解墨舟笔记的版本信息。</p>
              </div>

              <div class="flex items-center gap-5 pt-6">
                <img src="/brand/mozhou.svg" alt="" class="w-16 shrink-0 rounded-[18px] shadow-sm sm:w-20" />
                <div>
                  <h3 class="font-serif !text-[26px] leading-none font-bold tracking-[0.04em] text-ink sm:!text-[36px]">墨舟笔记</h3>
                  <p class="mt-2.5 font-mono text-[14px] text-muted">Windows 1.4.6 · Android 1.4.6</p>
                </div>
              </div>

              <div class="h-[2px] w-9 rounded-full bg-line" />

              <p class="font-serif text-[20px] font-semibold tracking-[-0.01em] text-ink">
                把视频变成可检索的知识笔记。
              </p>
            </div>

            <img
              src="/brand/mozhou.webp"
              alt=""
              aria-hidden="true"
              class="pointer-events-none absolute inset-x-0 bottom-0 h-[38%] w-full object-cover object-right [mask-image:linear-gradient(transparent,black_28%)]"
            />
          </div>
        </section>
      </div>
    </div>
  </div>
</template>
