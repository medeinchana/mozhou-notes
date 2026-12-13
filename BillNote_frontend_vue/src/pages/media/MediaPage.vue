<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  ArrowRight,
  AudioLines,
  CheckCircle2,
  FileText,
  Image as ImageIcon,
  Info,
  LoaderCircle,
  Play,
  PlaySquare,
  Trash2,
  X,
} from 'lucide-vue-next'
import { api, type ApiMedia } from '@/services/api'
import { useLibraryStore } from '@/stores/library'
import {
  formatModelSelectionKey,
  loadUsableModelGroups,
  parseModelSelectionKey,
  resolveDefaultModel,
  type ModelOptionGroup,
} from '@/utils/modelPicker'
import { DEFAULT_NOTE_FORMATS, FALLBACK_BUILTIN_NOTE_STYLES } from '@/utils/noteStyles'
import { currentTheme } from '@/design/themes'
import PaginationBar from '@/components/common/PaginationBar.vue'

type MediaFilter = 'all' | 'video' | 'audio' | 'image'

const library = useLibraryStore()
const items = ref<ApiMedia[]>([])
const totalSize = ref(0)
const selected = ref<ApiMedia | null>(null)
const loading = ref(false)
const activeFilter = ref<MediaFilter>('all')
const page = ref(1)
const pageSize = 24
const message = ref('')
const errorMessage = ref('')

// 默认模型与风格（供弹窗和卡片「转为笔记」直接调用）
const modelGroups = ref<ModelOptionGroup[]>([])
const selectedModelKey = ref('')
const defaultStyleValue = ref('detailed')
const defaultStyleLabel = ref('深度精读')
const generatingPath = ref('')
const generatedBanner = ref<{ taskId: string; title: string; model: string; styleLabel: string } | null>(null)

const selectedKind = computed(() => selected.value?.kind)

const filterTabs = computed(() => [
  { key: 'all' as const, label: '全部', count: items.value.length },
  { key: 'video' as const, label: '视频', count: items.value.filter(item => item.kind === 'video').length },
  { key: 'audio' as const, label: '音频', count: items.value.filter(item => item.kind === 'audio').length },
  { key: 'image' as const, label: '截图', count: items.value.filter(item => item.kind === 'image').length },
])

const filteredItems = computed(() =>
  activeFilter.value === 'all' ? items.value : items.value.filter(item => item.kind === activeFilter.value),
)

const totalPages = computed(() => Math.max(1, Math.ceil(filteredItems.value.length / pageSize)))
const pagedItems = computed(() =>
  filteredItems.value.slice((page.value - 1) * pageSize, page.value * pageSize),
)

function formatSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
}

function kindLabel(kind: ApiMedia['kind']): string {
  return kind === 'video' ? '视频' : kind === 'audio' ? '音频' : '截图'
}

/** 根据文件名确定性生成 36 根声波柱高度，呈现《帧笺视频库界面-1.png》墨绿声波封面 */
function waveformBars(name: string): number[] {
  let seed = 0
  for (let i = 0; i < name.length; i++) {
    seed = (seed * 31 + name.charCodeAt(i)) >>> 0
  }
  const bars: number[] = []
  const count = 36
  for (let i = 0; i < count; i++) {
    seed = (seed * 1664525 + 1013904223) >>> 0
    const centerWeight = 1 - Math.abs(i - count / 2) / (count / 1.75)
    const rand = (seed % 100) / 100
    const h = Math.max(10, Math.min(92, Math.round((16 + rand * 74) * Math.max(0.28, centerWeight))))
    bars.push(h)
  }
  return bars
}

async function loadDefaults() {
  const [groups, resolvedModel, styleData] = await Promise.all([
    loadUsableModelGroups().catch(() => [] as ModelOptionGroup[]),
    resolveDefaultModel().catch(() => null),
    api.getNoteStyles().catch(() => null),
  ])
  modelGroups.value = groups
  if (resolvedModel) {
    selectedModelKey.value = formatModelSelectionKey(resolvedModel.provider.id, resolvedModel.modelName)
  } else if (groups[0]?.models[0]) {
    selectedModelKey.value = groups[0].models[0].value
  }
  if (styleData) {
    const target = styleData.default_style || 'detailed'
    defaultStyleValue.value = target
    const customMatch = styleData.custom?.find(item => (item.value || item.id) === target)
    const builtinMatch = (styleData.builtin?.length ? styleData.builtin : FALLBACK_BUILTIN_NOTE_STYLES).find(
      item => item.value === target,
    )
    defaultStyleLabel.value = customMatch?.label || customMatch?.name || builtinMatch?.label || target
  }
}

async function load() {
  loading.value = true
  errorMessage.value = ''
  try {
    const result = await api.listMedia()
    items.value = result.items
    totalSize.value = result.total_size
    if (selected.value && !items.value.find(item => item.path === selected.value?.path)) selected.value = null
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : String(error)
  } finally {
    loading.value = false
  }
}

async function generateFromMedia(item: ApiMedia) {
  if (generatingPath.value || (item.kind !== 'video' && item.kind !== 'audio' && item.kind !== 'image')) return
  generatingPath.value = item.path
  errorMessage.value = ''
  message.value = ''
  try {
    if (!selectedModelKey.value) {
      await loadDefaults()
    }
    const parsed = parseModelSelectionKey(selectedModelKey.value)
    if (!parsed) {
      errorMessage.value = '还没有配置可用的笔记生成模型，请先前往「设置 → 模型服务」启用模型。'
      return
    }
    const { task_id } = await api.generateNote({
      platform: 'local',
      video_url: item.url,
      quality: 'medium',
      provider_id: parsed.providerId,
      model_name: parsed.modelName,
      style: defaultStyleValue.value,
      format: [...DEFAULT_NOTE_FORMATS],
    })
    const cleanName = item.name.replace(/\.[^.]+$/, '') || item.name
    library.addPendingNote({
      id: task_id,
      title: cleanName,
      author: '本地文件',
      platform: 'local',
      platformLabel: '本地文件',
      duration: '--:--',
      style: defaultStyleLabel.value || '本地文件笔记',
      groupId: null,
    })
    generatedBanner.value = {
      taskId: task_id,
      title: item.name,
      model: parsed.modelName,
      styleLabel: defaultStyleLabel.value,
    }
    selected.value = null
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : String(error)
  } finally {
    generatingPath.value = ''
  }
}

async function remove(item: ApiMedia) {
  errorMessage.value = ''
  try {
    await api.deleteMedia(item.path)
    if (selected.value?.path === item.path) selected.value = null
    await load()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : String(error)
  }
}

async function cleanAll() {
  if (!window.confirm('确定清理全部视频、音频和截图吗？笔记本身不会删除。')) return
  errorMessage.value = ''
  try {
    const result = await api.cleanMedia()
    message.value = `已清理 ${result.deleted} 个文件，释放 ${formatSize(result.freed)}`
    selected.value = null
    await load()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : String(error)
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && selected.value) {
    selected.value = null
  }
}

onMounted(() => {
  void load()
  void loadDefaults()
  window.addEventListener('keydown', onKeydown)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div :class="currentTheme === 'shinchan' ? 'page-frame media-page' : 'atelier-home-canvas media-page'">
      <!-- 顶部标题行（与《帧笺视频库界面-1.png》完全一致） -->
      <header class="library-heading flex flex-col gap-1.5">
        <h1 class="font-serif text-[32px] font-bold tracking-[-0.025em] text-ink">视频库</h1>
        <p class="text-[14.5px] text-muted">
          {{ items.length }} 个文件，{{ formatSize(totalSize) }}
        </p>
      </header>

      <!-- 分段类型筛选框 + 右侧清理全部 -->
      <div class="mt-5 flex flex-wrap items-center justify-between gap-3">
        <div
          class="inline-flex flex-wrap items-center gap-1 rounded-xl border border-line bg-surface p-1.5"
          role="group"
          aria-label="媒体类型筛选"
        >
          <button
            v-for="tab in filterTabs"
            :key="tab.key"
            type="button"
            :aria-pressed="activeFilter === tab.key"
            class="inline-flex h-8 items-center gap-1.5 rounded-lg px-4 text-[13px] transition-colors"
            :class="
              activeFilter === tab.key
                ? 'bg-accent font-semibold text-white'
                : 'text-ink-2 hover:bg-surface-2'
            "
            @click="activeFilter = tab.key; page = 1"
          >
            <span>{{ tab.label }}</span>
            <span class="font-mono text-[12px] opacity-85 tabular-nums">{{ tab.count }}</span>
          </button>
        </div>

        <button
          v-if="items.length"
          type="button"
          class="inline-flex h-9 items-center gap-1.5 rounded-lg px-3 text-[13px] text-muted transition-colors hover:bg-surface-2 hover:text-red-600"
          @click="cleanAll"
        >
          <Trash2 :size="14.5" /> 清理全部
        </button>
      </div>

      <!-- 转笔记成功确认条 -->
      <div
        v-if="generatedBanner"
        class="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-success/30 bg-success/10 px-4 py-3 text-[12.5px] text-success"
        role="status"
      >
        <div class="flex min-w-0 items-center gap-2">
          <CheckCircle2 :size="15" class="shrink-0" />
          <span class="min-w-0 break-words">
            已将「{{ generatedBanner.title }}」加入笔记生成队列（{{ generatedBanner.model }} · {{ generatedBanner.styleLabel }}）
          </span>
        </div>
        <div class="flex shrink-0 items-center gap-3">
          <RouterLink
            :to="`/tasks/${generatedBanner.taskId}`"
            class="inline-flex items-center gap-1 font-medium text-accent underline"
          >
            查看进度 <ArrowRight :size="12" />
          </RouterLink>
          <button
            type="button"
            class="rounded p-0.5 text-muted hover:text-ink"
            aria-label="关闭确认提示"
            @click="generatedBanner = null"
          >
            <X :size="14" />
          </button>
        </div>
      </div>

      <p v-if="message" class="mt-4 text-[12.5px] text-accent" role="status">{{ message }}</p>
      <p v-if="errorMessage" class="mt-4 text-[12.5px] text-red-600" role="alert">
        {{ errorMessage }}
        <RouterLink v-if="errorMessage.includes('设置')" to="/settings" class="ml-1.5 font-medium text-accent underline">
          前往设置
        </RouterLink>
      </p>

      <!-- 4 列视觉媒体卡片画廊（《帧笺视频库界面-1.png》同款） -->
      <div v-if="loading" class="mt-8 rounded-2xl border border-line bg-surface p-12 text-center text-[13.5px] text-faint">
        正在读取本地媒体库…
      </div>
      <div v-else-if="!filteredItems.length" class="mt-8 rounded-2xl border border-dashed border-line bg-surface/60 p-14 text-center text-[13.5px] text-muted">
        当前分类下暂无媒体文件
      </div>
      <div v-else class="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <article
          v-for="item in pagedItems"
          :key="item.path"
          class="group flex cursor-pointer flex-col overflow-hidden rounded-2xl border border-line bg-surface p-2.5 shadow-2xs transition-all hover:-translate-y-0.5 hover:border-accent/45 hover:shadow-md"
          @click="selected = item"
        >
          <!-- 16:9 媒体视觉封面 -->
          <div class="relative aspect-[16/9] w-full overflow-hidden rounded-xl bg-[#142720]">
            <!-- 视频帧预览 -->
            <template v-if="item.kind === 'video'">
              <video
                :src="`${item.url}#t=1.2`"
                preload="metadata"
                muted
                playsinline
                class="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
              />
              <span class="pointer-events-none absolute bottom-2 left-2 inline-flex h-6 w-7 items-center justify-center rounded-md bg-black/55 text-white backdrop-blur-xs">
                <Play :size="11" class="ml-0.5 fill-current" />
              </span>
            </template>

            <!-- 音频松石墨绿声波封面（《帧笺视频库界面-1.png》同款） -->
            <template v-else-if="item.kind === 'audio'">
              <div class="flex h-full w-full items-center justify-center bg-gradient-to-br from-[#0E4A34] via-[#135C41] to-[#0D432F] px-4">
                <div class="flex h-14 w-full items-center justify-between gap-[2px]">
                  <span
                    v-for="(barH, bIdx) in waveformBars(item.name)"
                    :key="bIdx"
                    class="w-[3px] rounded-full bg-[#6AE8A8]/85"
                    :style="{ height: `${barH}%` }"
                  />
                </div>
              </div>
              <span class="pointer-events-none absolute bottom-2 left-2 inline-flex h-6 w-7 items-center justify-center rounded-md bg-black/45 text-white backdrop-blur-xs">
                <Play :size="11" class="ml-0.5 fill-current" />
              </span>
            </template>

            <!-- 截图 / 2×2 拼图原图缩略图 -->
            <template v-else>
              <img
                :src="item.url"
                :alt="item.name"
                loading="lazy"
                class="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
              />
            </template>

            <!-- 右上角悬浮删除小按钮 -->
            <button
              type="button"
              class="absolute right-2 top-2 inline-flex h-6 w-6 items-center justify-center rounded-md bg-black/55 text-white/85 opacity-0 transition-opacity hover:bg-red-600 group-hover:opacity-100"
              title="删除文件"
              aria-label="删除文件"
              @click.stop="remove(item)"
            >
              <Trash2 :size="12" />
            </button>
          </div>

          <!-- 卡片底部文件名与体积 -->
          <div class="px-1 pt-2.5 pb-1">
            <h3 class="truncate text-[14px] font-semibold text-ink" :title="item.name">{{ item.name }}</h3>
            <div class="mt-1 flex items-center justify-between gap-2 text-[12px] text-muted">
              <span class="inline-flex items-center gap-1.5">
                <PlaySquare v-if="item.kind === 'video'" :size="13" class="text-faint" />
                <AudioLines v-else-if="item.kind === 'audio'" :size="13" class="text-faint" />
                <ImageIcon v-else :size="13" class="text-faint" />
                <span>{{ kindLabel(item.kind) }} · {{ formatSize(item.size) }}</span>
              </span>
              <button
                v-if="item.kind === 'video' || item.kind === 'audio' || item.kind === 'image'"
                type="button"
                class="text-[11.5px] font-medium text-accent opacity-0 transition-opacity hover:underline group-hover:opacity-100"
                :disabled="generatingPath === item.path"
                @click.stop="generateFromMedia(item)"
              >
                {{ generatingPath === item.path ? '提交中…' : '转为笔记' }}
              </button>
            </div>
          </div>
        </article>
      </div>

      <PaginationBar
        v-if="totalPages > 1"
        v-model:page="page"
        :total-pages="totalPages"
        :total="filteredItems.length"
        :page-size="pageSize"
      />

      <!-- 底部说明提示 -->
      <p class="mt-7 flex items-center gap-2 text-[12.5px] text-muted">
        <Info :size="14" class="shrink-0 text-faint" />
        <span>新导入或缓存的视频、音频支持直接预览，或使用所选模型一键提取内容生成结构化笔记。</span>
      </p>
    </div>

    <!-- 媒体预览弹窗（对齐《帧笺视频库媒体预览-24.png》） -->
    <Teleport to="body">
      <div
        v-if="selected"
        class="fixed inset-0 z-[95] flex items-center justify-center bg-black/50 px-4 backdrop-blur-[2px]"
        role="dialog"
        aria-modal="true"
        aria-label="媒体预览"
        @click.self="selected = null"
      >
        <div class="w-full max-w-[820px] overflow-hidden rounded-2xl border border-line bg-surface shadow-[0_28px_80px_rgba(0,0,0,0.35)]">
          <div class="flex items-center justify-between px-6 py-4">
            <h2 class="font-serif text-[20px] font-bold text-ink">媒体预览</h2>
            <button
              type="button"
              class="rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-ink"
              aria-label="关闭预览"
              @click="selected = null"
            >
              <X :size="18" />
            </button>
          </div>

          <div class="px-6">
            <div class="overflow-hidden rounded-xl bg-black">
              <video
                v-if="selectedKind === 'video'"
                :src="selected.url"
                controls
                autoplay
                class="aspect-video max-h-[460px] w-full"
              />
              <div
                v-else-if="selectedKind === 'audio'"
                class="flex flex-col items-center justify-center gap-5 bg-gradient-to-br from-[#0E4A34] via-[#135C41] to-[#0D432F] px-8 py-12"
              >
                <div class="flex h-20 w-full max-w-[520px] items-center justify-between gap-[3px]">
                  <span
                    v-for="(barH, bIdx) in waveformBars(selected.name)"
                    :key="bIdx"
                    class="w-[4px] rounded-full bg-[#6AE8A8]/90"
                    :style="{ height: `${barH}%` }"
                  />
                </div>
                <audio :src="selected.url" controls autoplay class="w-full max-w-[560px]" />
              </div>
              <img
                v-else
                :src="selected.url"
                :alt="selected.name"
                class="max-h-[480px] w-full object-contain"
              />
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-4 px-6 py-4">
            <div class="min-w-0 flex-1">
              <h3 class="truncate text-[17px] font-bold text-ink" :title="selected.name">{{ selected.name }}</h3>
              <div class="mt-1.5 flex flex-wrap items-center gap-3 text-[12.5px] text-muted">
                <span>大小：{{ formatSize(selected.size) }}</span>
                <template v-if="(selectedKind === 'video' || selectedKind === 'audio' || selectedKind === 'image') && modelGroups.length">
                  <span class="text-line">|</span>
                  <label class="inline-flex items-center gap-1.5">
                    <span>生成模型：</span>
                    <select
                      v-model="selectedModelKey"
                      aria-label="转笔记模型"
                      class="h-7 rounded-md border border-line bg-paper px-2 text-[12px] font-medium text-ink outline-none focus:border-accent"
                    >
                      <optgroup v-for="group in modelGroups" :key="group.provider.id" :label="group.provider.name">
                        <option v-for="m in group.models" :key="m.value" :value="m.value">{{ m.label }}</option>
                      </optgroup>
                    </select>
                  </label>
                </template>
              </div>
            </div>

            <div class="flex shrink-0 items-center gap-2.5">
              <button
                type="button"
                class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line px-3 text-[12.5px] text-muted hover:border-red-300 hover:bg-red-50 hover:text-red-600"
                @click="remove(selected)"
              >
                <Trash2 :size="13.5" /> 删除
              </button>
              <button
                v-if="selectedKind === 'video' || selectedKind === 'audio' || selectedKind === 'image'"
                type="button"
                class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-[13px] font-semibold text-white disabled:opacity-55"
                :disabled="generatingPath === selected.path"
                @click="generateFromMedia(selected)"
              >
                <LoaderCircle v-if="generatingPath === selected.path" :size="14" class="animate-spin" />
                <FileText v-else :size="14" />
                <span>{{ generatingPath === selected.path ? '提交中…' : '转为笔记' }}</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>
