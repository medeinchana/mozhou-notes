<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  ArrowRight,
  AudioLines,
  CheckCircle2,
  ChevronRight,
  FileText,
  Film,
  Folder,
  FolderOpen,
  LayoutGrid,
  Image as ImageIcon,
  Info,
  LoaderCircle,
  Play,
  PlaySquare,
  Trash2,
  X,
} from 'lucide-vue-next'
import { api, type ApiMedia, type ApiMediaFolder } from '@/services/api'
import { cleanNoteTitle } from '@/utils/note'
import MediaDeleteDialog from './MediaDeleteDialog.vue'
import { formatSize, mediaKinds, totalBytes } from './mediaFiles'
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
const route = useRoute()
const router = useRouter()
const scrollRoot = ref<HTMLElement>()
const deleteDialog = ref<InstanceType<typeof MediaDeleteDialog>>()
const items = shallowRef<ApiMedia[]>([])
const folders = shallowRef<ApiMediaFolder[]>([])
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

const folderSections = [
  { kind: 'topic', label: '专题文件夹' },
  { kind: 'note', label: '单条笔记' },
  { kind: 'other', label: '其他素材' },
] as const

const currentFolder = computed(() => folders.value.find(folder => folder.id === route.query.folder))
const overview = computed(() => !currentFolder.value && route.query.view !== 'files')
const scope = computed(() => currentFolder.value
  ? items.value.filter(item => item.folder_id === currentFolder.value?.id)
  : items.value)
const filterTabs = computed(() => [
  { key: 'all' as const, label: '全部', count: scope.value.length },
  ...mediaKinds.map(type => ({ ...type, count: scope.value.filter(item => item.kind === type.key).length })),
])
const filteredItems = computed(() => activeFilter.value === 'all'
  ? scope.value
  : scope.value.filter(item => item.kind === activeFilter.value))

const sections = computed(() => {
  const byFolder = new Map<string, ApiMedia[]>()
  for (const file of filteredItems.value) {
    const files = byFolder.get(file.folder_id) ?? []
    files.push(file)
    byFolder.set(file.folder_id, files)
  }
  const entries = folders.value.map(folder => {
    const files = byFolder.get(folder.id) ?? []
    const counts = mediaKinds.map(type => ({ ...type, count: files.filter(file => file.kind === type.key).length }))
    return { ...folder, files, counts: counts.filter(type => type.count), size: totalBytes(files) }
  }).filter(folder => folder.files.length).sort((a, b) => b.size - a.size)
  return folderSections.map(section => ({
    ...section, entries: entries.filter(folder => folder.kind === section.kind),
  })).filter(section => section.entries.length)
})

const totalPages = computed(() => Math.max(1, Math.ceil(filteredItems.value.length / pageSize)))
const pagedItems = computed(() =>
  filteredItems.value.slice((page.value - 1) * pageSize, page.value * pageSize),
)

watch(totalPages, total => { page.value = Math.min(page.value, total) })
watch([() => route.query.folder, () => route.query.view, activeFilter], () => {
  page.value = 1
  if (scrollRoot.value) scrollRoot.value.scrollTop = 0
})
watch(page, () => { if (scrollRoot.value) scrollRoot.value.scrollTop = 0 })

function kindLabel(kind: ApiMedia['kind']): string {
  return kind === 'video' ? '视频' : kind === 'audio' ? '音频' : '图片'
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
    if (!result.folders) throw new Error('视频库服务尚未更新，请重启墨舟工作台后重试。')
    items.value = result.items
    folders.value = result.folders.map(folder => ({
      ...folder, name: folder.kind === 'note' ? cleanNoteTitle(folder.name) : folder.name,
    }))
    if (route.query.folder && !currentFolder.value) await router.replace({ name: 'media' })
    if (!filteredItems.value.length) activeFilter.value = 'all'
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

function cleanFolder(name: string, files: ApiMedia[]) {
  deleteDialog.value?.open(name, files, 'folder', activeFilter.value === 'image')
}

function remove(item: ApiMedia) {
  deleteDialog.value?.open(item.name, [item], 'file')
}

async function afterDelete(result: string) {
  message.value = result
  await load()
  if (scrollRoot.value) scrollRoot.value.scrollTop = 0
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && selected.value && !document.querySelector('dialog[open]')) {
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
  <div ref="scrollRoot" class="h-full overflow-y-auto">
    <div class="media-page collection-page" :class="currentTheme === 'shinchan' ? 'page-frame' : 'atelier-home-canvas'">
      <header class="library-heading">
        <div class="min-w-0">
          <h1 class="line-clamp-2 font-serif text-[32px] leading-tight font-bold wrap-anywhere text-ink">
            {{ currentFolder?.name || '视频库' }}
          </h1>
          <p class="mt-1.5 text-[13px] text-muted tabular-nums">
            <template v-if="overview">{{ folders.length }} 个文件夹 · </template>
            <strong class="text-accent">{{ scope.length }}</strong> 个文件 · {{ formatSize(totalBytes(scope)) }}
          </p>
        </div>
        <RouterLink v-if="overview" class="collection-action shrink-0" :to="{ name: 'media', query: { view: 'files' } }">
          <LayoutGrid :size="15" /> 全部文件
        </RouterLink>
        <button
          v-else-if="filteredItems.length"
          type="button"
          class="collection-action clean-media shrink-0"
          @click="currentFolder ? cleanFolder(currentFolder.name, filteredItems) : deleteDialog?.open('视频库中的所有文件夹', filteredItems, 'library', activeFilter === 'image')"
        >
          <Trash2 :size="14.5" /> {{ activeFilter !== 'all' ? '清理' + kindLabel(activeFilter) : currentFolder ? '清理文件夹' : '批量清理' }}
        </button>
      </header>

      <div class="collection-toolbar">
        <RouterLink v-if="!overview" class="folder-back inline-flex shrink-0 items-center gap-1 text-[13px] text-accent hover:underline" :to="{ name: 'media' }">
          <ArrowLeft :size="15" /> 返回文件夹
        </RouterLink>
        <div class="collection-tabs" role="group" aria-label="媒体类型筛选">
          <button
            v-for="tab in filterTabs"
            :key="tab.key"
            type="button"
            :aria-pressed="activeFilter === tab.key"
            @click="activeFilter = tab.key"
          >
            {{ tab.label }}
            <span class="text-xs tabular-nums opacity-80">{{ tab.count }}</span>
          </button>
        </div>
        <span v-if="overview" class="order-hint text-xs text-muted">组内按占用空间从大到小排列</span>
        <PaginationBar
          v-else
          class="media-page-top"
          v-model:page="page"
          :total-pages="totalPages"
          :total="filteredItems.length"
          :page-size="pageSize"
        />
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

      <!-- 媒体画廊 -->
      <div v-if="loading" class="mt-8 rounded-2xl border border-line bg-surface p-12 text-center text-[13.5px] text-faint">
        正在读取本地媒体库…
      </div>
      <div v-else-if="!filteredItems.length" class="mt-8 rounded-2xl border border-dashed border-line bg-surface/60 p-14 text-center text-[13.5px] text-muted">
        当前分类下暂无媒体文件
      </div>
      <template v-else-if="overview">
        <section v-for="section in sections" :key="section.kind" class="collection-section">
          <div class="zj-shelf-head">
            <h2><FolderOpen :size="20" /> {{ section.label }} <span class="atelier-section-pill font-sans">{{ section.entries.length }}</span></h2>
          </div>
          <ul class="folder-list divide-y divide-line-soft rounded-2xl border border-line bg-surface/65">
            <li v-for="folder in section.entries" :key="folder.id" class="folder-row" :class="section.kind">
              <RouterLink
                class="folder-link"
                :to="{ name: 'media', query: { folder: folder.id } }"
                :title="folder.name"
              >
                <Folder class="folder-icon" :size="40" :stroke-width="1.1" />
                <div class="min-w-0">
                  <h3 class="line-clamp-2 text-[15px] font-semibold wrap-anywhere">{{ folder.name }}</h3>
                  <div class="folder-counts">
                    <span v-for="type in folder.counts" :key="type.key">{{ type.label }} {{ type.count }}</span>
                  </div>
                </div>
                <span class="folder-size">
                  <strong>{{ formatSize(folder.size) }}</strong>
                  <span>{{ folder.files.length }} 个文件</span>
                </span>
                <ChevronRight :size="16" class="folder-chevron text-faint" />
              </RouterLink>
              <button
                type="button"
                class="clean-folder"
                :aria-label="`清理文件夹 ${folder.name}`"
                @click="cleanFolder(folder.name, folder.files)"
              >
                <Trash2 :size="14" /> 清理
              </button>
            </li>
          </ul>
        </section>
      </template>
      <div v-else class="collection-grid collection-section">
        <article
          v-for="item in pagedItems"
          :key="item.path"
          class="media-card group relative isolate flex min-w-0 flex-col"
        >
          <!-- 16:9 媒体视觉封面 -->
          <div class="media-cover relative overflow-hidden bg-surface">
            <!-- 视频帧预览 -->
            <template v-if="item.kind === 'video'">
              <div class="absolute inset-0 grid place-items-center bg-gradient-to-br from-[#173b36] to-[#28595a] text-white/40" aria-hidden="true">
                <Film :size="32" :stroke-width="1.4" />
              </div>
              <video
                :src="`${item.url}#t=1.2`"
                preload="metadata"
                muted
                playsinline
                class="relative h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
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
                class="h-full w-full object-contain"
              />
            </template>

            <!-- 右上角悬浮删除小按钮 -->
            <button
              type="button"
              class="media-delete absolute right-2 top-2 z-20 inline-flex size-8 items-center justify-center rounded-lg bg-black/60 text-white transition-opacity hover:bg-red-600"
              :disabled="item.busy"
              :title="item.busy ? '文件使用中' : '删除文件'"
              :aria-label="`删除文件 ${item.name}`"
              @click.stop="remove(item)"
            >
              <Trash2 :size="12" />
            </button>
          </div>

          <!-- 卡片底部文件名与体积 -->
          <div class="flex flex-1 flex-col pt-2.5">
            <h3 class="mb-auto text-[14px] leading-normal font-semibold text-ink group-hover:text-accent">
              <button type="button" class="preview-media line-clamp-2 w-full text-left wrap-anywhere" :title="item.name" @click="selected = item">
                {{ item.name }}
              </button>
            </h3>
            <div class="mt-0.5 flex items-center justify-between gap-1 text-xs text-muted">
              <span class="inline-flex items-center gap-1.5 tabular-nums">
                <PlaySquare v-if="item.kind === 'video'" :size="13" class="text-faint" />
                <AudioLines v-else-if="item.kind === 'audio'" :size="13" class="text-faint" />
                <ImageIcon v-else :size="13" class="text-faint" />
                <span>{{ kindLabel(item.kind) }} · {{ formatSize(item.size) }}</span>
              </span>
              <button
                type="button"
                class="relative z-20 min-h-[30px] shrink-0 font-medium text-accent hover:underline disabled:opacity-55"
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
        v-if="!overview && totalPages > 1"
        v-model:page="page"
        :total-pages="totalPages"
        :total="filteredItems.length"
        :page-size="pageSize"
      />

      <!-- 底部说明提示 -->
      <p class="mt-7 flex items-center gap-2 text-[12.5px] text-muted">
        <Info :size="14" class="shrink-0 text-faint" />
        <span v-if="overview">文件夹随笔记分组自动更新。清理媒体会保留笔记正文，图片默认保留。</span>
        <span v-else>点击封面预览文件，或选择「转为笔记」提取内容。</span>
      </p>
    </div>

    <MediaDeleteDialog ref="deleteDialog" @refresh="afterDelete" />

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
        <div class="max-h-[calc(100dvh-2rem)] w-full max-w-[820px] overflow-y-auto rounded-2xl border border-line bg-surface shadow-[0_28px_80px_rgba(0,0,0,0.35)]">
          <div class="flex items-center justify-between px-4 py-4 sm:px-6">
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

          <div class="px-4 sm:px-6">
            <div class="overflow-hidden rounded-xl bg-black">
              <video
                v-if="selectedKind === 'video'"
                :src="selected.url"
                controls
                autoplay
                class="aspect-video max-h-[min(460px,50dvh)] w-full"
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
                class="max-h-[min(480px,50dvh)] w-full object-contain"
              />
            </div>
          </div>

          <div class="flex flex-col gap-4 px-4 py-4 sm:flex-row sm:items-center sm:px-6">
            <div class="min-w-0 sm:flex-1">
              <h3 class="line-clamp-2 text-[17px] font-bold wrap-anywhere text-ink" :title="selected.name">{{ selected.name }}</h3>
              <div class="mt-1.5 flex flex-wrap items-center gap-3 text-[12.5px] text-muted">
                <span>大小：{{ formatSize(selected.size) }}</span>
                <template v-if="(selectedKind === 'video' || selectedKind === 'audio' || selectedKind === 'image') && modelGroups.length">
                  <label class="inline-flex min-w-0 items-center gap-1.5 max-sm:w-full">
                    <span class="shrink-0">生成模型</span>
                    <select
                      v-model="selectedModelKey"
                      aria-label="转笔记模型"
                      class="h-8 min-w-0 rounded-md border border-line bg-paper px-2 text-[12px] font-medium text-ink outline-none focus:border-accent max-sm:flex-1"
                    >
                      <optgroup v-for="group in modelGroups" :key="group.provider.id" :label="group.provider.name">
                        <option v-for="m in group.models" :key="m.value" :value="m.value">{{ m.label }}</option>
                      </optgroup>
                    </select>
                  </label>
                </template>
              </div>
            </div>

            <div class="flex shrink-0 items-center justify-end gap-2.5">
              <button
                type="button"
                class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line px-3 text-[12.5px] text-muted hover:border-red-300 hover:bg-red-50 hover:text-red-600"
                :disabled="selected.busy"
                @click="remove(selected)"
              >
                <Trash2 :size="13.5" /> {{ selected.busy ? '使用中' : '删除' }}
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

<style scoped>
.folder-row, .folder-link, .clean-folder, .folder-counts {
  display: flex;
  align-items: center;
}
.folder-row { gap: 18px; padding: 0 20px; }
.folder-link { min-width: 0; flex: 1; gap: 17px; padding-block: 15px; }
.folder-link:hover { color: var(--color-accent); }
.folder-icon {
  flex: none;
  color: var(--color-accent);
  fill: color-mix(in srgb, currentColor 17%, var(--color-surface));
}
.note .folder-icon { color: #b6873d; }
.other .folder-icon { color: var(--color-muted); }
.folder-counts, .folder-size { color: var(--color-muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.folder-counts { gap: 12px; margin-top: 4px; flex-wrap: wrap; }
.folder-size { display: grid; flex: none; gap: 3px; margin-left: auto; text-align: right; }
.folder-size strong { color: var(--color-ink); font-size: 14px; font-weight: 600; }
.folder-chevron { flex: none; }
.clean-folder {
  flex: none;
  min-height: 36px;
  gap: 6px;
  border: 1px solid var(--color-line);
  border-radius: 9px;
  padding: 0 13px;
  background: var(--color-surface);
  font-size: 13px;
  color: var(--color-muted);
}
.clean-folder:hover { border-color: currentColor; color: #b4372f; }
.folder-back { margin-right: 14px; }
.media-page-top { margin-top: 0; gap: 16px; }
.clean-media:hover { color: var(--color-warning); border-color: currentColor; }
.preview-media::after { content: ''; position: absolute; inset: 0; z-index: 10; }
.media-card:has(.preview-media:focus-visible) { outline: 2px solid var(--color-accent); outline-offset: 4px; }
@media (hover: hover) {
  .media-card:not(:hover, :focus-within) .media-delete { opacity: 0; }
}
@container collection (max-width: 785px) {
  .media-page-top { display: none; }
}
@container collection (max-width: 600px) {
  .order-hint { display: none; }
  .folder-back { width: 100%; min-height: 36px; }
  .folder-row { padding: 0 12px; gap: 10px; }
  .folder-link { display: grid; grid-template-columns: 30px minmax(0, 1fr); gap: 3px 10px; }
  .folder-link h3 { font-size: 14px; }
  .folder-icon { width: 30px; height: 30px; align-self: start; }
  .folder-chevron { display: none; }
  .folder-counts { gap: 2px 8px; }
  .folder-size { grid-column: 2; display: flex; align-items: baseline; gap: 8px; margin-left: 0; }
  .folder-size strong { font-size: 12px; }
  .clean-folder { font-size: 12px; padding: 0 8px; gap: 4px; }
}
@container collection (max-width: 490px) {
  .collection-tabs { width: 100%; justify-content: space-between; gap: 4px; }
  .collection-tabs button { font-size: 12px; }
  .collection-tabs button span { font-size: 11px; }
  .media-card h3 { font-size: 13px; }
  .media-card h3 + div svg { display: none; }
  .media-card h3 + div { font-size: 11px; }
}
</style>
