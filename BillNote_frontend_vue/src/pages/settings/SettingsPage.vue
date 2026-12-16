<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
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
import { api, type ApiProvider, type ApiModel } from '@/services/api'
import {
  formatModelDisplayLabel,
  isCliAgentProvider,
  isKeylessProvider,
  isProviderUsable,
} from '@/utils/modelPicker'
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
import TranscriberSettings from '@/components/settings/TranscriberSettings.vue'
import ApiKeyLink from '@/components/settings/ApiKeyLink.vue'
import VisualSettings from '@/components/settings/VisualSettings.vue'
import NoteStyleSettings from '@/components/settings/NoteStyleSettings.vue'
import AgentSettings from '@/components/settings/AgentSettings.vue'
import DouyinSettings from '@/components/settings/DouyinSettings.vue'
import XiaohongshuSettings from '@/components/settings/XiaohongshuSettings.vue'
import CompanionSettings from '@/components/settings/CompanionSettings.vue'
import ObsidianSettings from '@/components/settings/ObsidianSettings.vue'

const route = useRoute()
const router = useRouter()
const active = ref(String(route.query.tab || 'model'))
const nav = [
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
watch(() => route.query.tab, tab => {
  if (nav.some(item => item.key === tab)) active.value = String(tab)
})
watch(active, tab => { void router.replace({ query: { ...route.query, tab } }) })

const providers = ref<ApiProvider[]>([])
const selectedId = ref('')
const selected = computed(() => providers.value.find(p => p.id === selectedId.value) ?? null)
const selectedIsCliAgent = computed(() => Boolean(selected.value && isCliAgentProvider(selected.value)))
const form = reactive({ name: '', base_url: '', api_key: '' })
const enabledModels = ref<ApiModel[]>([])
const upstreamModels = ref<ApiModel[]>([])
const modelSearch = ref('')
const pickedModel = ref('')
const addOpen = ref(false)
const newProvider = reactive({ name: '', base_url: '', api_key: '' })
const message = ref('')
const busy = ref(false)
const testing = ref(false)
const modelsLoading = ref(false)

const filteredModels = computed(() => {
  const keyword = modelSearch.value.trim().toLowerCase()
  if (!keyword) return upstreamModels.value
  return upstreamModels.value.filter(item => {
    const idText = modelId(item).toLowerCase()
    const nameText = String(item.name ?? '').toLowerCase()
    return idText.includes(keyword) || nameText.includes(keyword)
  })
})

watch(filteredModels, list => {
  if (!list.length) {
    pickedModel.value = ''
    return
  }
  if (!list.some(item => modelId(item) === pickedModel.value)) {
    pickedModel.value = modelId(list[0])
  }
})

const cookie = ref('')
const cookieBusy = ref(false)
const cookieMessage = ref('')
const cookieError = ref('')
const activeTheme = currentTheme
const activeColorMode = colorMode
const fontSize = articleFontSize

function chooseTheme(id: ThemeId) {
  applyTheme(id)
}

function chooseColorMode(mode: ColorMode) {
  applyColorMode(mode)
}

function chooseFontSize(size: string) {
  applyArticleFontSize(size)
}

async function loadBilibiliCookie() {
  try {
    cookie.value = (await api.getDownloaderCookie('bilibili'))?.cookie ?? ''
  } catch (cause) {
    cookieError.value = cause instanceof Error ? cause.message : String(cause)
  }
}

async function saveBilibiliCookie() {
  cookieBusy.value = true
  cookieMessage.value = ''
  cookieError.value = ''
  try {
    await api.saveDownloaderCookie('bilibili', cookie.value.trim())
    cookieMessage.value = 'B 站 Cookie 已保存。'
  } catch (cause) {
    cookieError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    cookieBusy.value = false
  }
}

onMounted(() => {
  void loadProviders()
  void loadBilibiliCookie()
})

function modelId(model: ApiModel): string {
  return String(model.model_name ?? model.id)
}

function showDeepSeekKeyLink(provider: typeof form, id?: string): boolean {
  const baseUrl = provider.base_url.trim()
  if (baseUrl) return /^https:\/\/api\.deepseek\.com(?:\/|$)/i.test(baseUrl)
  return id === 'deepseek' || provider.name.trim().toLowerCase() === 'deepseek'
}

function providerConfigured(provider: ApiProvider): boolean {
  return isCliAgentProvider(provider)
    ? provider.cli_available !== false
    : Boolean(provider.api_key) || isKeylessProvider(provider)
}

function providerDotClass(provider: ApiProvider): string {
  if (isProviderUsable(provider)) return 'bg-success'
  if (isCliAgentProvider(provider) && provider.cli_available === false) return 'bg-warning'
  return 'bg-line'
}

function providerDotTitle(provider: ApiProvider): string {
  if (isProviderUsable(provider)) return isCliAgentProvider(provider) ? '本机 CLI 已就绪' : '已配置并启用'
  if (isCliAgentProvider(provider) && provider.cli_available === false) return '未检测到本机 CLI'
  return provider.enabled ? '未配置 API Key' : '已停用'
}

function sortProviders(list: ApiProvider[]): ApiProvider[] {
  return [...list].sort(
    (a, b) =>
      Number(isProviderUsable(b)) - Number(isProviderUsable(a)) ||
      Number(isCliAgentProvider(b)) - Number(isCliAgentProvider(a)) ||
      Number(providerConfigured(b)) - Number(providerConfigured(a)) ||
      a.name.localeCompare(b.name, 'zh-CN'),
  )
}

async function loadProviders() {
  try {
    const list = await api.listProviders()
    providers.value = sortProviders(list)
    const keep = providers.value.find(p => p.id === selectedId.value)
    await selectProvider(keep ?? providers.value[0])
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  }
}

function openTranscriberProvider(id: string) {
  active.value = 'model'
  selectedId.value = id
  void selectProvider(providers.value.find(provider => provider.id === id))
}

async function selectProvider(provider?: ApiProvider) {
  if (!provider) return
  selectedId.value = provider.id
  form.name = provider.name
  form.base_url = provider.base_url
  form.api_key = provider.api_key
  pickedModel.value = ''
  modelSearch.value = ''
  message.value = ''
  await loadModels()
}

async function loadModels(showFeedback = false) {
  enabledModels.value = []
  upstreamModels.value = []
  const current = selected.value
  if (!current) return
  if (!current.api_key && !isKeylessProvider(current)) return
  const targetId = current.id
  modelsLoading.value = true
  try {
    const [saved, remote] = await Promise.all([
      api.listEnabledModels(targetId),
      api.listModels(targetId).catch((err: unknown) => ({
        models: [] as ApiModel[],
        error: err instanceof Error ? err.message : String(err),
      })),
    ])
    if (selected.value?.id !== targetId) return
    enabledModels.value = saved
    upstreamModels.value = remote.models ?? []
    pickedModel.value = upstreamModels.value[0] ? modelId(upstreamModels.value[0]) : ''
    if (showFeedback) {
      message.value = upstreamModels.value.length
        ? `已刷新 ${current.name} 模型列表（共 ${upstreamModels.value.length} 个上游模型）`
        : remote.error || `未读取到 ${current.name} 上游模型`
    }
  } catch (error) {
    if (selected.value?.id === targetId) {
      message.value = error instanceof Error ? error.message : String(error)
    }
  } finally {
    if (selected.value?.id === targetId) {
      modelsLoading.value = false
    }
  }
}

async function refreshCliProvider() {
  if (!selected.value || modelsLoading.value) return
  const currentId = selected.value.id
  modelsLoading.value = true
  message.value = ''
  try {
    const list = await api.listProviders()
    providers.value = sortProviders(list)
    selectedId.value = currentId
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
    modelsLoading.value = false
    return
  }
  await loadModels(true)
}

async function saveProvider() {
  if (!selected.value) return
  busy.value = true
  try {
    await api.updateProvider({
      id: selected.value.id,
      name: form.name,
      base_url: form.base_url,
      api_key: form.api_key,
    })
    selected.value.name = form.name
    selected.value.base_url = form.base_url
    selected.value.api_key = form.api_key
    await loadModels()
    message.value = `${form.name} 已保存`
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  } finally {
    busy.value = false
  }
}

async function testProvider() {
  if (!selected.value || testing.value) return
  testing.value = true
  message.value = ''
  try {
    await api.connectTest(selected.value.id, enabledModels.value[0] ? modelId(enabledModels.value[0]) : undefined)
    message.value = `${selected.value.name} 连接成功`
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  } finally {
    testing.value = false
  }
}

async function toggleProvider(provider: ApiProvider) {
  try {
    const enabled = provider.enabled ? 0 : 1
    await api.updateProvider({ id: provider.id, enabled })
    provider.enabled = enabled
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  }
}

async function addProvider() {
  if (!newProvider.name.trim() || !newProvider.base_url.trim()) {
    message.value = '供应商名称和 Base URL 必填'
    return
  }
  try {
    await api.addProvider({
      name: newProvider.name.trim(),
      base_url: newProvider.base_url.trim(),
      api_key: newProvider.api_key,
      logo: newProvider.name.slice(0, 1).toUpperCase(),
      type: 'custom',
    })
    addOpen.value = false
    const name = newProvider.name.trim()
    newProvider.name = ''
    newProvider.base_url = ''
    newProvider.api_key = ''
    await loadProviders()
    const created = providers.value.find(p => p.name === name)
    if (created) await selectProvider(created)
    message.value = '供应商已添加'
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  }
}

async function addModel() {
  if (!selected.value || !pickedModel.value) return
  try {
    await api.addModel(selected.value.id, pickedModel.value)
    await loadModels()
    message.value = `已添加模型 ${pickedModel.value}`
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  }
}

async function removeModel(model: ApiModel) {
  if (!window.confirm(`确定移除模型 ${modelId(model)} 吗？`)) return
  try {
    await api.deleteModel(model.id)
    await loadModels()
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error)
  }
}
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="atelier-home-canvas settings-page">
      <div class="grid grid-cols-1 items-start gap-7 md:grid-cols-[200px_minmax(0,1fr)]">
        <!-- 左侧帧笺设置栏（对齐《模型服务配置页-13.png》～《关于-20.png》） -->
        <aside class="settings-nav !static !p-3">
          <h1 class="mb-3 px-2.5 font-serif text-[26px] font-bold tracking-[-0.02em] text-ink">设置</h1>
          <button
            v-for="item in nav"
            :key="item.key"
            type="button"
            :aria-selected="active === item.key"
            class="mb-1 flex w-full items-center gap-2.5 rounded-[9px] px-3 py-2.5 text-left text-[13.5px] transition-colors"
            :class="active === item.key ? 'is-active bg-accent-soft font-semibold text-accent' : 'text-ink-2 hover:bg-surface-2 hover:text-ink'"
            @click="active = item.key"
          >
            <component :is="item.icon" :size="15.5" :stroke-width="1.8" />
            <span>{{ item.label }}</span>
          </button>
        </aside>

        <section class="settings-panel min-w-0 flex-1">
          <!-- 模型服务：左供应商列表 + 右详情 -->
          <div v-if="active === 'model'" class="space-y-5">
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
                    @click="addOpen = !addOpen"
                  >
                    <Plus :size="12.5" /> 添加
                  </button>
                </div>

                <div v-if="addOpen" class="mb-3 space-y-2 rounded-xl border border-line bg-surface p-3">
                  <input v-model="newProvider.name" class="h-8 w-full rounded-[7px] border border-line px-2 text-[12px] outline-none focus:border-accent" placeholder="名称，如 DeepSeek" />
                  <input v-model="newProvider.base_url" class="h-8 w-full rounded-[7px] border border-line px-2 text-[12px] outline-none focus:border-accent" placeholder="Base URL" />
                  <input v-model="newProvider.api_key" class="h-8 w-full rounded-[7px] border border-line px-2 font-mono text-[12px] outline-none focus:border-accent" placeholder="API Key" type="password" />
                  <ApiKeyLink v-if="showDeepSeekKeyLink(newProvider)" provider="DeepSeek" />
                  <div class="flex gap-2">
                    <button type="button" class="h-8 flex-1 rounded-[7px] bg-accent text-[12px] font-medium text-white" @click="addProvider">创建</button>
                    <button type="button" class="h-8 rounded-[7px] border border-line px-2.5 text-[12px] text-muted" @click="addOpen = false">取消</button>
                  </div>
                </div>

                <button
                  v-for="p in providers"
                  :key="p.id"
                  type="button"
                  class="relative mb-1 flex w-full items-center gap-2.5 rounded-[9px] px-2.5 py-2.5 text-left transition-colors"
                  :class="selectedId === p.id ? 'bg-accent-soft font-semibold text-accent' : 'text-ink-2 hover:bg-surface hover:text-ink'"
                  @click="selectProvider(p)"
                >
                  <span
                    v-if="selectedId === p.id"
                    class="absolute left-0 top-1.5 bottom-1.5 w-[3px] rounded-full bg-accent"
                    aria-hidden="true"
                  />
                  <span class="flex h-7 w-7 shrink-0 items-center justify-center rounded-[7px] border border-line/70 bg-surface text-[12px] font-semibold text-accent">
                    <Terminal v-if="isCliAgentProvider(p)" :size="13" />
                    <template v-else>{{ p.name.slice(0, 1) }}</template>
                  </span>
                  <span class="min-w-0 flex-1 truncate text-[13px]">{{ p.name }}</span>
                  <span class="h-1.5 w-1.5 shrink-0 rounded-full" :class="providerDotClass(p)" :title="providerDotTitle(p)" />
                </button>
              </aside>

              <section v-if="selected" class="glass-card min-w-0 flex-1 rounded-[14px] p-5">
                <div class="flex items-start justify-between gap-3 border-b border-line-soft pb-4">
                  <div class="min-w-0">
                    <div class="flex flex-wrap items-center gap-2">
                      <h3 class="font-serif text-[19px] font-bold text-ink">{{ selected.name }}</h3>
                      <span
                        v-if="selectedIsCliAgent"
                        class="inline-flex items-center gap-1 rounded-full border border-accent/25 bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent"
                      >
                        <Terminal :size="11" />
                        本机 CLI
                      </span>
                    </div>
                    <p class="mt-1 truncate font-mono text-[11.5px] text-faint">{{ selected.base_url }}</p>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    :aria-checked="Boolean(selected.enabled)"
                    class="inline-flex shrink-0 items-center gap-2 text-[12.5px] font-medium text-ink-2"
                    @click="toggleProvider(selected)"
                  >
                    <span class="zj-switch-track" :class="{ 'is-on': Boolean(selected.enabled) }">
                      <span class="zj-switch-thumb" />
                    </span>
                    <span>{{ selected.enabled ? '已启用' : '已停用' }}</span>
                  </button>
                </div>

              <div
                v-if="selectedIsCliAgent"
                class="mt-5 space-y-3 rounded-[12px] border p-4"
                :class="
                  selected.cli_available !== false
                    ? 'border-success/25 bg-success/5'
                    : 'border-warning/30 bg-warning/10'
                "
              >
                <div class="flex items-start gap-2.5">
                  <CheckCircle2
                    v-if="selected.cli_available !== false"
                    :size="16"
                    class="mt-0.5 shrink-0 text-success"
                  />
                  <AlertCircle v-else :size="16" class="mt-0.5 shrink-0 text-warning" />
                  <div class="min-w-0 flex-1">
                    <p
                      class="text-[13px] font-medium"
                      :class="selected.cli_available !== false ? 'text-ink' : 'text-warning'"
                    >
                      {{
                        selected.cli_available !== false
                          ? '已检测到本机 CLI · 免 API Key 直连'
                          : '未检测到本机 CLI 可执行文件'
                      }}
                    </p>
                    <p
                      v-if="selected.cli_available !== false && selected.cli_path"
                      class="mt-1 break-all font-mono text-[11.5px] text-muted"
                    >
                      {{ selected.cli_path }}
                    </p>
                    <p
                      v-else-if="selected.cli_available !== false && selected.cli_command"
                      class="mt-1 break-all font-mono text-[11.5px] text-muted"
                    >
                      命令：{{ selected.cli_command }}
                    </p>
                    <p v-else class="mt-1 text-[12px] leading-5 text-muted">
                      {{ selected.cli_hint || '请先安装并登录对应本机 CLI，确保命令在系统 PATH 中可用后刷新。' }}
                    </p>
                  </div>
                </div>

                <p
                  v-if="selected.cli_available !== false && selected.cli_hint"
                  class="text-[11.5px] leading-5 text-muted"
                >
                  {{ selected.cli_hint }}
                </p>

                <div class="flex flex-wrap items-center gap-2 pt-0.5">
                  <button
                    type="button"
                    class="inline-flex h-9 items-center gap-1.5 rounded-[8px] bg-accent px-4 text-[12.5px] font-medium text-white disabled:opacity-50"
                    :disabled="testing || selected.cli_available === false"
                    @click="testProvider"
                  >
                    <LoaderCircle v-if="testing" :size="13" class="animate-spin" />
                    {{ testing ? '测试中…' : '测试连接' }}
                  </button>
                  <button
                    type="button"
                    class="inline-flex h-9 items-center gap-1.5 rounded-[8px] border border-line bg-surface px-3.5 text-[12.5px] text-ink-2 hover:bg-surface-2 disabled:opacity-50"
                    :disabled="modelsLoading"
                    @click="refreshCliProvider"
                  >
                    <RefreshCw :size="13" :class="{ 'animate-spin': modelsLoading }" />
                    {{ modelsLoading ? '刷新中…' : '刷新模型列表' }}
                  </button>
                </div>
              </div>

              <template v-else>
                <div class="mt-5 grid grid-cols-2 gap-3">
                  <label class="text-[12px] text-muted">
                    名称
                    <input v-model="form.name" class="mt-1 h-9 w-full rounded-[8px] border border-line bg-surface-2 px-3 text-[12.5px] outline-none focus:border-accent" />
                  </label>
                  <label class="text-[12px] text-muted">
                    Base URL
                    <input v-model="form.base_url" class="mt-1 h-9 w-full rounded-[8px] border border-line bg-surface-2 px-3 font-mono text-[12px] outline-none focus:border-accent" />
                  </label>
                </div>
                <label class="mt-3 block text-[12px] text-muted">
                  API Key
                  <input v-model="form.api_key" class="mt-1 h-9 w-full rounded-[8px] border border-line bg-surface-2 px-3 font-mono text-[12px] outline-none focus:border-accent" type="password" placeholder="sk-..." />
                </label>
                <ApiKeyLink v-if="showDeepSeekKeyLink(form, selectedId)" provider="DeepSeek" class="mt-2" />

                <div class="mt-4 flex gap-2">
                  <button type="button" class="h-9 rounded-[8px] bg-accent px-4 text-[12.5px] text-white disabled:opacity-50" :disabled="busy" @click="saveProvider">{{ busy ? '保存中…' : '保存' }}</button>
                  <button type="button" class="h-9 rounded-[8px] border border-line px-4 text-[12.5px] text-muted hover:bg-surface-2 disabled:opacity-50" :disabled="testing" @click="testProvider">{{ testing ? '测试中…' : '测试连接' }}</button>
                </div>
              </template>

              <div class="mt-6 border-t border-line-soft pt-4">
                <div class="flex items-center justify-between">
                  <h3 class="text-[13.5px] font-medium">模型</h3>
                  <span class="text-[11px] text-faint">已启用 {{ enabledModels.length }} 个</span>
                </div>

                <div class="mt-3 flex flex-wrap gap-2">
                  <span
                    v-for="model in enabledModels"
                    :key="String(model.id)"
                    class="glass-chip flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11.5px] text-ink-2"
                  >
                    {{ formatModelDisplayLabel(selected.id, modelId(model)) }}
                    <button type="button" class="text-faint hover:text-red-500" @click="removeModel(model)"><X :size="11" /></button>
                  </span>
                  <span v-if="!enabledModels.length" class="text-[12px] text-faint">
                    {{ modelsLoading ? '正在读取模型列表…' : '还没有启用模型，先从下方添加。' }}
                  </span>
                </div>

                <div class="mt-4 flex items-center gap-2">
                  <input v-model="modelSearch" class="h-9 w-[180px] rounded-[8px] border border-line bg-surface-2 px-3 text-[12px] outline-none focus:border-accent" placeholder="搜索上游模型" />
                  <select v-model="pickedModel" :disabled="modelsLoading || !filteredModels.length" class="h-9 min-w-0 flex-1 rounded-[8px] border border-line bg-surface-2 px-2 text-[12px] outline-none">
                    <option v-if="!filteredModels.length" value="">{{ modelsLoading ? '读取上游模型中…' : '暂无可选上游模型' }}</option>
                    <option v-for="model in filteredModels" :key="String(model.id)" :value="modelId(model)">
                      {{ formatModelDisplayLabel(selected.id, modelId(model)) }}
                    </option>
                  </select>
                  <button type="button" :disabled="!pickedModel || modelsLoading" class="h-9 rounded-[8px] border border-line px-3 text-[12px] text-muted hover:bg-surface-2 disabled:opacity-50" @click="addModel">添加模型</button>
                </div>
              </div>

              <p v-if="message" class="mt-3 text-[11.5px] text-muted">{{ message }}</p>
              </section>
            </div>
          </div>

          <!-- 转写引擎 -->
          <TranscriberSettings v-else-if="active === 'transcriber'" @open-models="openTranscriberProvider" />
          <VisualSettings v-else-if="active === 'visual'" @open-models="active = 'model'" />
          <NoteStyleSettings v-else-if="active === 'style'" />
          <AgentSettings v-else-if="active === 'agent'" />
          <ObsidianSettings v-else-if="active === 'obsidian'" />
          <CompanionSettings v-else-if="active === 'companion'" />
          <DouyinSettings v-else-if="active === 'douyin'" />
          <XiaohongshuSettings v-else-if="active === 'xiaohongshu'" />

          <!-- B 站设置（对齐《帧笺 B站设置界面-19.png》） -->
          <div v-else-if="active === 'bilibili'" class="space-y-5">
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
                v-model="cookie"
                rows="5"
                autocomplete="off"
                spellcheck="false"
                :disabled="cookieBusy"
                class="w-full rounded-xl border border-line bg-surface p-3.5 font-mono text-[12.5px] outline-none focus:border-accent"
                placeholder="粘贴本平台 Cookie（SESSDATA=...; bili_jct=...;）"
              />
              <p class="text-[12px] text-muted">仅保存在本机</p>
              <div>
                <button
                  type="button"
                  :disabled="cookieBusy"
                  class="h-9 rounded-lg bg-accent px-5 text-[13px] font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
                  @click="saveBilibiliCookie"
                >
                  {{ cookieBusy ? '保存中…' : '保存 Cookie' }}
                </button>
              </div>
              <p v-if="cookieMessage" class="text-xs text-accent" role="status">{{ cookieMessage }}</p>
              <p v-if="cookieError" class="text-xs text-red-600" role="alert">{{ cookieError }}</p>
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

          <!-- 外观（对齐《帧笺外观设置界面-16.png》：浅色纸感 vs 深色护眼双胶片预览卡 + 主题 + 阅读字号实时预览） -->
          <div v-else-if="active === 'appearance'" class="space-y-7">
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
                  :class="activeColorMode === 'light' ? 'border-[#14533C] shadow-sm' : 'border-[#E1DFD7] hover:border-[#14533C]/45'"
                  :aria-pressed="activeColorMode === 'light'"
                  @click="chooseColorMode('light')"
                >
                  <span
                    v-if="activeColorMode === 'light'"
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
                  :class="activeColorMode === 'dark' ? 'border-[#4EC499] shadow-sm' : 'border-[#27322E] hover:border-[#4EC499]/50'"
                  :aria-pressed="activeColorMode === 'dark'"
                  @click="chooseColorMode('dark')"
                >
                  <span
                    v-if="activeColorMode === 'dark'"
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
                  :aria-pressed="activeTheme === theme.id"
                  :style="{ '--preview-rail': theme.colors[0], '--preview-paper': theme.colors[1], '--preview-accent': theme.colors[2], '--preview-line': theme.colors[3] }"
                  :class="activeTheme === theme.id ? 'border-accent bg-accent-soft/50' : 'border-line bg-surface hover:border-accent/45'"
                  @click="chooseTheme(theme.id)"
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
                    v-if="activeTheme === theme.id"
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
                    :class="fontSize === size ? 'bg-accent-soft font-semibold text-accent' : 'text-ink-2 hover:bg-surface-2'"
                    @click="chooseFontSize(size)"
                  >
                    <span
                      class="grid h-4 w-4 place-items-center rounded-full border"
                      :class="fontSize === size ? 'border-accent' : 'border-faint'"
                    >
                      <span v-if="fontSize === size" class="h-2 w-2 rounded-full bg-accent" />
                    </span>
                    <span>{{ size }}px</span>
                  </button>
                </div>

                <div class="rounded-xl border border-line bg-paper/80 p-4">
                  <p class="font-serif font-bold text-ink" :style="{ fontSize: `${Number(fontSize) + 2}px` }">
                    镜头语言：从画面到意义
                  </p>
                  <p class="mt-1.5 leading-7 text-ink-2" :style="{ fontSize: `${fontSize}px` }">
                    00:00:00  镜头不仅是记录，更是表达。景别、运动与剪辑共同塑造叙事节奏。
                  </p>
                </div>
              </div>
            </div>
          </div>

          <!-- 关于：帧笺的影像扉页（对齐《帧笺的影像扉页-20.png》） -->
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
                  <p class="mt-2.5 font-mono text-[14px] text-muted">Windows 1.4.3 · Android 1.4.3</p>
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
