<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  ArrowUpRight,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  Download,
  FileText,
  Image as ImageIcon,
  LayoutGrid,
  LibraryBig,
  List,
  LoaderCircle,
  Pencil,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-vue-next'
import { canDeleteTask, useLibraryStore, type NoteSummary } from '@/stores/library'
import { topicCoverStyle } from '@/utils/topicCover'
import {
  api,
  type ApiObsidianExportResult,
  type ApiObsidianStatus,
  type ApiVisualConfig,
  type VisualBatchItem,
  type VisualMode,
} from '@/services/api'
import { openObsidianUri } from '@/utils/obsidian'
import { currentTheme } from '@/design/themes'
import PaginationBar from '@/components/common/PaginationBar.vue'
import NoteCard from '@/components/common/NoteCard.vue'
import PlatformBadge from '@/components/common/PlatformBadge.vue'
import VisualModePicker from '@/components/note/VisualModePicker.vue'
import DeleteTasksDialog from '@/components/note/DeleteTasksDialog.vue'

const router = useRouter()
const route = useRoute()
const library = useLibraryStore()
const deleteDialog = ref<InstanceType<typeof DeleteTasksDialog>>()
const scrollRoot = ref<HTMLElement>()
const inTopic = computed(() => route.query.group !== undefined)
const currentGroup = computed(() => library.groups.find(group => group.id === route.query.group))
const scopedNotes = computed(() => {
  if (!inTopic.value) return library.notes
  const id = currentGroup.value?.id
  return id ? library.notesOfGroup(id) : []
})
const query = ref('')
const statusFilter = ref<'all' | 'standalone' | 'prepared'>('all')
const viewMode = ref<'grid' | 'list'>((localStorage.getItem('shizhi_library_view') as 'grid' | 'list') || 'grid')
const page = ref(1)
const pageSize = 36

const expandedFolders = ref<Record<string, boolean>>({})
const brokenThumbs = ref<Record<string, boolean>>({})
const renamingGroupId = ref<string | null>(null)
const renamingName = ref('')

// 批量配图弹窗状态（帧笺批量配图确认界面-23.png）
const batchModalOpen = ref(false)
const batchDialog = ref<HTMLDialogElement>()
const selected = ref<string[]>([])
const batch = ref<VisualBatchItem[]>([])
const batchError = ref('')
const submittingBatch = ref(false)
const batchMode = ref<VisualMode>('keyframes')
const uploadConsent = ref(false)
const visualConfig = ref<ApiVisualConfig | null>(null)
const batchModeReady = computed(() => visualConfig.value?.mode_ready?.[batchMode.value]
  ?? (batchMode.value === 'keyframes' && visualConfig.value?.ready))

const failedBatchMode = computed(() => batch.value.find(item => item.status === 'failed')?.mode ?? 'keyframes')
const activeBatch = computed(() => batch.value.some(item => item.status === 'running' || item.status === 'queued'))
const batchLabels = { queued: '排队中', running: '配图中', done: '已完成', failed: '失败', skipped: '已跳过' }
let timer: number | undefined
let batchVersion = 0

watch(viewMode, mode => {
  localStorage.setItem('shizhi_library_view', mode)
})

async function refreshBatch() {
  if (submittingBatch.value) return
  const wasActive = activeBatch.value
  const version = batchVersion
  try {
    const items = await api.getVisualBatch()
    if (version === batchVersion) {
      batch.value = items
      batchError.value = ''
      if (wasActive && !items.some(item => item.status === 'running' || item.status === 'queued')) {
        void library.load()
      }
    }
  } catch (error) {
    if (activeBatch.value) batchError.value = error instanceof Error ? error.message : String(error)
  }
}

async function submitBatch(ids: string[], mode = batchMode.value) {
  if (!ids.length || submittingBatch.value || activeBatch.value || (mode === 'agent-clips' && !uploadConsent.value)) return
  batchVersion++
  submittingBatch.value = true
  batchError.value = ''
  try {
    batch.value = await api.startVisualBatch(ids, mode, mode === 'agent-clips' && uploadConsent.value)
    uploadConsent.value = false
    selected.value = []
    batchDialog.value?.close()
  } catch (error) {
    batchError.value = error instanceof Error ? error.message : String(error)
  } finally {
    submittingBatch.value = false
  }
}

// 批量同步 Obsidian 弹窗与通知状态
const obsidianDialog = ref<HTMLDialogElement>()
const obsidianStatus = ref<ApiObsidianStatus | null>(null)
const obsidianSelected = ref<string[]>([])
const obsidianSyncing = ref(false)
const obsidianGroupBusyId = ref<string | null>(null)
const obsidianModalError = ref('')
const obsidianBanner = ref<ApiObsidianExportResult | null>(null)

const allObsidianSelected = computed(
  () =>
    completedCandidates.value.length > 0 &&
    completedCandidates.value.every(n => obsidianSelected.value.includes(n.id)),
)

function toggleSelectAllObsidian() {
  if (allObsidianSelected.value) {
    obsidianSelected.value = []
  } else {
    obsidianSelected.value = completedCandidates.value.map(n => n.id)
  }
}

async function openObsidianModal() {
  obsidianModalError.value = ''
  obsidianSelected.value = completedCandidates.value.map(n => n.id)
  void api
    .getObsidianStatus()
    .then(st => {
      obsidianStatus.value = st
    })
    .catch(() => {})
  await nextTick()
  obsidianDialog.value?.showModal()
}

async function submitObsidianBatchSync() {
  if (!obsidianSelected.value.length || obsidianSyncing.value) return
  obsidianSyncing.value = true
  obsidianModalError.value = ''
  try {
    const res = await api.exportToObsidian({ note_ids: obsidianSelected.value })
    obsidianBanner.value = res
    obsidianDialog.value?.close()
  } catch (cause) {
    obsidianModalError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    obsidianSyncing.value = false
  }
}

async function downloadObsidianSelectedZip() {
  if (!obsidianSelected.value.length || obsidianSyncing.value) return
  obsidianSyncing.value = true
  obsidianModalError.value = ''
  try {
    const { blob, filename } = await api.downloadObsidianBundle({ note_ids: obsidianSelected.value })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    obsidianDialog.value?.close()
  } catch (cause) {
    obsidianModalError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    obsidianSyncing.value = false
  }
}

async function syncGroupToObsidian(groupId: string, groupName: string) {
  if (obsidianGroupBusyId.value) return
  obsidianGroupBusyId.value = groupId
  obsidianModalError.value = ''
  try {
    const res = await api.exportToObsidian({ group_id: groupId })
    obsidianBanner.value = res
  } catch (cause) {
    const msg = cause instanceof Error ? cause.message : String(cause)
    if (msg.includes('仓库') || msg.includes('设置') || msg.includes('目录')) {
      if (window.confirm(`导入专题「${groupName}」需要先确认 Obsidian 仓库路径，是否前往设置？\n\n（${msg}）`)) {
        void router.push('/settings?tab=obsidian')
      }
    } else {
      window.alert(msg)
    }
  } finally {
    obsidianGroupBusyId.value = null
  }
}

function retryFailedBatch() {
  const ids = batch.value.filter(item => item.status === 'failed').map(item => item.id)
  if (failedBatchMode.value === 'agent-clips') {
    batchMode.value = 'agent-clips'
    selected.value = ids
    return openBatchModal()
  }
  return submitBatch(ids, 'keyframes')
}

async function openBatchModal() {
  batchError.value = ''
  uploadConsent.value = false
  visualConfig.value = null
  selected.value = selected.value.filter(id => completedCandidates.value.some(note => note.id === id))
  batchModalOpen.value = true
  await nextTick()
  batchDialog.value?.showModal()
  try {
    visualConfig.value = await api.getVisualConfig()
  } catch {
    batchError.value = '无法读取画面识别配置，请重新打开批量配图。'
  }
}

onMounted(() => {
  void library.load()
  void refreshBatch()
  timer = window.setInterval(() => { if (activeBatch.value) void refreshBatch() }, 3000)
})
onUnmounted(() => window.clearInterval(timer))

const preparedCount = computed(() => scopedNotes.value.filter(n => n.status === 'prepared').length)
const standaloneTotal = computed(() => library.ungrouped.length)

function matchesQueryAndStatus(note: NoteSummary): boolean {
  if (statusFilter.value === 'standalone' && note.groupId !== null) return false
  if (statusFilter.value === 'prepared' && note.status !== 'prepared') return false
  const q = query.value.trim().toLowerCase()
  if (!q) return true
  const groupName = note.groupId ? library.groupName(note.groupId).toLowerCase() : ''
  return (
    note.title.toLowerCase().includes(q) ||
    note.sourceTitle?.toLowerCase().includes(q) ||
    note.author.toLowerCase().includes(q) ||
    note.platform.toLowerCase().includes(q) ||
    note.platformLabel?.toLowerCase().includes(q) ||
    groupName.includes(q)
  )
}

const orderedStandalone = computed(() => inTopic.value ? [] : library.ungrouped.filter(matchesQueryAndStatus))

const orderedGroupBuckets = computed(() => {
  if (statusFilter.value === 'standalone') return []
  return library.sortedGroups
    .filter(group => !inTopic.value || group.id === currentGroup.value?.id)
    .map(group => {
      const notes = library.notesOfGroup(group.id).filter(matchesQueryAndStatus)
      const latest = notes.reduce((prev, note) => note.updatedAtTs > prev.updatedAtTs ? note : prev, notes[0])
      return {
        ...group,
        notes,
        latestLabel: latest?.relativeDate,
      }
    })
    .filter(bucket => bucket.notes.length > 0)
})

const combinedOrderedNotes = computed<NoteSummary[]>(() => [
  ...orderedStandalone.value,
  ...orderedGroupBuckets.value.flatMap(bucket => bucket.notes),
])

const completedCandidates = computed(() =>
  combinedOrderedNotes.value.filter(n => n.status === 'done'),
)

const allModalCandidatesSelected = computed(
  () =>
    completedCandidates.value.length > 0 &&
    completedCandidates.value.slice(0, 50).every(n => selected.value.includes(n.id)),
)

function toggleSelectAllModal() {
  if (allModalCandidatesSelected.value) {
    selected.value = []
  } else {
    selected.value = completedCandidates.value.slice(0, 50).map(n => n.id)
  }
}

const totalPages = computed(() => Math.max(1, Math.ceil(combinedOrderedNotes.value.length / pageSize)))
const pagedNotes = computed(() =>
  combinedOrderedNotes.value.slice((page.value - 1) * pageSize, page.value * pageSize),
)
const pagedIdSet = computed(() => new Set(pagedNotes.value.map(n => n.id)))

const pageUngrouped = computed(() =>
  orderedStandalone.value.filter(note => pagedIdSet.value.has(note.id)),
)

const pageGroups = computed(() =>
  orderedGroupBuckets.value
    .map(bucket => ({
      ...bucket,
      total: bucket.notes.length,
      notes: bucket.notes.filter(note => pagedIdSet.value.has(note.id)),
    }))
    .filter(bucket => bucket.notes.length > 0),
)

const allFoldersExpanded = computed(
  () => pageGroups.value.length > 0 && pageGroups.value.every(g => isFolderOpen(g.id)),
)

function isFolderOpen(groupId: string): boolean {
  if (query.value.trim()) return true
  return Boolean(expandedFolders.value[groupId])
}

function toggleFolder(groupId: string) {
  expandedFolders.value[groupId] = !expandedFolders.value[groupId]
}

function toggleAllFolders() {
  const target = !allFoldersExpanded.value
  for (const g of pageGroups.value) {
    expandedFolders.value[g.id] = target
  }
}

watch(() => route.query.group, id => {
  query.value = ''
  statusFilter.value = 'all'
  page.value = 1
  expandedFolders.value = typeof id === 'string' ? { [id]: true } : {}
  renamingGroupId.value = null
  selected.value = []
  if (scrollRoot.value) scrollRoot.value.scrollTop = 0
}, { immediate: true })

watch(preparedCount, count => {
  if (!count && statusFilter.value === 'prepared') statusFilter.value = 'all'
})

watch([query, statusFilter], () => {
  page.value = 1
})
watch(totalPages, total => {
  if (page.value > total) page.value = total
})

function startRename(groupId: string, name: string) {
  renamingGroupId.value = groupId
  renamingName.value = name
}

async function submitRename(groupId: string) {
  const next = renamingName.value.trim()
  if (next) {
    await library.renameGroup(groupId, next)
  }
  renamingGroupId.value = null
}

async function moveToGroup(noteId: string, event: Event) {
  const value = (event.target as HTMLSelectElement).value
  await library.moveNote(noteId, value || null)
}

async function downloadGroup(groupId: string | null, name: string) {
  try {
    const blob = await api.exportGroup(groupId ?? 'ungrouped')
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${name.replace(/[\\/:*?"<>|]/g, '_')}-笔记.zip`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch (error) {
    window.alert(error instanceof Error ? error.message : String(error))
  }
}

function openNote(note: NoteSummary) {
  router.push(note.status === 'done' || note.status === 'prepared' ? `/notes/${note.id}` : `/tasks/${note.id}`)
}

function statusLabel(status: NoteSummary['status']): string {
  if (status === 'done') return '已完成'
  if (status === 'prepared') return '待写入'
  if (status === 'running') return '整理中'
  if (status === 'pending') return '排队中'
  return '需重试'
}
</script>

<template>
  <div ref="scrollRoot" class="h-full overflow-y-auto">
    <div :class="currentTheme === 'shinchan' ? 'page-frame library-page' : 'atelier-home-canvas library-page'">
      <header class="library-heading flex flex-col justify-center gap-1.5">
        <h1 class="line-clamp-2 max-w-[62%] font-serif text-[26px] leading-tight font-bold wrap-anywhere text-ink sm:max-w-[70%] sm:text-[32px]" :title="currentGroup?.name">
          {{ inTopic ? currentGroup?.name || '专题' : '笔记库' }}
        </h1>
        <p class="text-xs text-muted tabular-nums sm:text-sm">
          <strong class="text-accent">{{ scopedNotes.length }}</strong> 篇笔记
          <template v-if="!inTopic"> · {{ standaloneTotal }} 篇未分组 · {{ library.groups.length }} 个专题</template>
        </p>
      </header>

      <!-- 全宽筛选 + 搜索 + 视图切换 + 批量配图控制栏 -->
      <div class="mt-4 grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2.5 md:flex md:gap-3">
        <div class="atelier-seg-pills" role="group" aria-label="筛选笔记">
          <RouterLink v-if="inTopic" :to="{ name: 'library' }" class="inline-flex h-9 items-center gap-1.5 px-1 text-[13px] font-medium whitespace-nowrap text-accent hover:underline">
            <ArrowLeft :size="15" /> 全部笔记
          </RouterLink>
          <button
            v-if="!inTopic || preparedCount"
            type="button"
            :class="{ 'is-active': statusFilter === 'all' }"
            :aria-pressed="statusFilter === 'all'"
            @click="statusFilter = 'all'"
          >
            全部
          </button>
          <button
            v-if="!inTopic"
            type="button"
            :class="{ 'is-active': statusFilter === 'standalone' }"
            :aria-pressed="statusFilter === 'standalone'"
            @click="statusFilter = 'standalone'"
          >
            单条视频
          </button>
          <button
            v-if="preparedCount > 0"
            type="button"
            :class="{ 'is-active': statusFilter === 'prepared' }"
            :aria-pressed="statusFilter === 'prepared'"
            @click="statusFilter = 'prepared'"
          >
            待写入 {{ preparedCount }}
          </button>
        </div>

        <div class="search-bar flex h-10 min-w-0 flex-1 items-center gap-2 rounded-[10px] border border-line bg-surface px-3 transition-colors max-md:order-first">
          <Search :size="15" class="shrink-0 text-muted" />
          <input
            v-model="query"
            type="search"
            class="min-w-0 flex-1 bg-transparent text-[13.5px] text-ink outline-none placeholder:text-faint"
            aria-label="搜索标题、平台或专题"
            placeholder="搜索标题、平台或专题"
          />
          <button
            v-if="query"
            type="button"
            class="grid size-8 shrink-0 place-items-center text-muted hover:text-ink"
            aria-label="清除搜索"
            @click="query = ''"
          >
            <X :size="14" />
          </button>
        </div>

        <div class="contents md:flex md:items-center md:gap-3">
          <div class="atelier-view-toggle justify-self-end" role="group" aria-label="切换视图">
            <button
              type="button"
              :class="{ 'is-active': viewMode === 'grid' }"
              :aria-pressed="viewMode === 'grid'"
              title="视觉画廊视图"
              aria-label="视觉画廊视图"
              @click="viewMode = 'grid'"
            >
              <LayoutGrid :size="15" />
            </button>
            <button
              type="button"
              :class="{ 'is-active': viewMode === 'list' }"
              :aria-pressed="viewMode === 'list'"
              title="紧凑目录视图"
              aria-label="紧凑列表视图"
              @click="viewMode = 'list'"
            >
              <List :size="15" />
            </button>
          </div>

          <span class="h-4 w-px bg-line max-md:hidden" aria-hidden="true" />

          <button
            type="button"
            class="inline-flex h-10 items-center justify-center gap-1.5 rounded-[10px] border border-line bg-surface px-2.5 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent max-md:order-first md:px-3.5"
            aria-haspopup="dialog"
            @click="openBatchModal"
          >
            <ImageIcon :size="14.5" />
            <span>批量配图</span>
          </button>

          <button
            type="button"
            class="inline-flex h-10 items-center justify-center gap-1.5 rounded-[10px] border border-line bg-surface px-2.5 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent max-md:order-first md:px-3.5"
            aria-haspopup="dialog"
            title="批量将笔记及关键帧配图同步到本机 Obsidian 仓库"
            @click="openObsidianModal"
          >
            <BookOpen :size="14.5" class="text-accent" />
            <span>导入 Obsidian</span>
          </button>
        </div>
      </div>

      <!-- Obsidian 同步结果提示条 -->
      <section
        v-if="obsidianBanner"
        role="status"
        class="mt-4 flex flex-wrap items-center gap-2.5 rounded-xl border border-[#14533C]/25 bg-[#14533C]/8 px-4 py-3 text-xs text-[#14533C] dark:border-emerald-500/30 dark:bg-emerald-950/35 dark:text-emerald-300"
      >
        <Check :size="14.5" class="shrink-0" />
        <span class="min-w-[200px] flex-1">
          已将 <strong>{{ obsidianBanner.exported_count }}</strong> 篇笔记<template v-if="obsidianBanner.image_count > 0">（连同 {{ obsidianBanner.image_count }} 张关键帧配图）</template>直接导入 Obsidian「<strong>{{ obsidianBanner.vault_name }}</strong>」
        </span>
        <button
          v-if="obsidianBanner.obsidian_uri"
          type="button"
          class="inline-flex items-center gap-1 rounded-lg bg-[#14533C] px-3 py-1.5 text-[11.5px] font-semibold text-white hover:opacity-90 dark:bg-emerald-600"
          @click="openObsidianUri(obsidianBanner.obsidian_uri)"
        >
          <span>在 Obsidian 中打开</span>
          <ArrowUpRight :size="12" />
        </button>
        <RouterLink to="/settings?tab=obsidian" class="underline hover:opacity-80">仓库设置</RouterLink>
        <button type="button" class="text-muted hover:text-ink" aria-label="关闭提示" @click="obsidianBanner = null">
          <X :size="13.5" />
        </button>
      </section>

      <!-- 后台正在执行或刚完成的批量配图进度条 -->
      <section v-if="batch.length" class="mt-4 rounded-xl border border-line bg-surface p-3.5 text-xs space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p role="status" class="font-medium text-ink-2">
            批量配图进度：{{ batch.filter(item => item.status !== 'queued' && item.status !== 'running').length }} / {{ batch.length }} 已处理
          </p>
          <button
            v-if="!activeBatch && batch.some(item => item.status === 'failed')"
            type="button"
            class="font-medium text-accent hover:underline disabled:opacity-50"
            :disabled="submittingBatch"
            @click="retryFailedBatch"
          >
            重试失败项
          </button>
        </div>
        <ul class="flex flex-wrap gap-2">
          <li v-for="item in batch" :key="item.id" class="inline-flex max-w-full items-center gap-1.5 rounded-lg bg-paper px-2.5 py-1 wrap-anywhere">
            <RouterLink
              v-if="item.status === 'done'"
              :to="{ path: '/notes/' + item.id + '/illustrated' }"
              class="font-medium text-accent underline"
            >
              {{ item.title }}
            </RouterLink>
            <span v-else class="text-ink-2">{{ item.title }}</span>
            <span class="shrink-0 text-muted">· {{ batchLabels[item.status] }}</span>
          </li>
        </ul>
      </section>

      <!-- 空状态 -->
      <div
        v-if="!pageUngrouped.length && !pageGroups.length && !library.loading"
        class="mt-10 flex flex-col items-center justify-center rounded-2xl border border-dashed border-line bg-surface/60 px-6 py-16 text-center"
      >
        <Sparkles :size="24" class="text-accent/75" />
        <p v-if="library.error" role="alert" class="mt-3 text-sm text-ink">
          笔记暂时无法加载。<button type="button" class="text-accent underline" @click="library.load()">重试</button>
        </p>
        <p v-else-if="inTopic && !currentGroup" class="mt-3 text-sm text-ink">找不到该专题，请返回全部笔记。</p>
        <p v-else-if="query.trim()" class="mt-3 text-sm text-ink">没有找到匹配的笔记，试试其他关键词。</p>
        <p v-else-if="inTopic" class="mt-3 text-sm text-ink">专题里还没有笔记，可以从全部笔记移入。</p>
        <p v-else class="mt-3 text-sm text-ink">还没有笔记，去工作台粘贴视频链接或导入文件吧。</p>
      </div>

      <!-- ① 置顶区：最新单条视频（永远排在专题文件夹之前） -->
      <section v-if="pageUngrouped.length" class="mt-5 md:mt-7">
        <div class="zj-shelf-head">
          <h2><FileText :size="20" /> 单条笔记 <span class="atelier-section-pill font-sans">{{ orderedStandalone.length }}</span></h2>
        </div>

        <div v-if="viewMode === 'grid'" class="zj-note-list">
          <NoteCard v-for="note in pageUngrouped" :key="note.id" :note="note" @open="openNote(note)" />
        </div>

        <!-- 紧凑目录表格模式（帧笺笔记库目录-22.png） -->
        <div v-else class="overflow-hidden rounded-xl border border-line bg-surface">
          <div class="library-row border-b border-line bg-paper/80 px-4 py-2.5 text-[12.5px] font-medium text-muted max-md:hidden">
            <span>标题</span>
            <span>平台</span>
            <span>归入文件夹</span>
            <span>状态</span>
            <span>更新时间 ↓</span>
          </div>
          <ul class="divide-y divide-line-soft">
            <li
              v-for="note in pageUngrouped"
              :key="note.id"
              class="library-row flex cursor-pointer flex-wrap items-center gap-2 px-3 py-3 transition-colors hover:bg-surface-2/60 md:px-4"
              @click="openNote(note)"
            >
              <button type="button" class="flex w-full min-w-0 items-center gap-3 text-left" @click.stop="openNote(note)">
                <span class="relative h-[46px] w-[82px] shrink-0 overflow-hidden rounded-lg border border-line bg-[#182822] max-sm:hidden">
                  <img
                    v-if="note.coverUrl && !brokenThumbs[note.coverUrl]"
                    :src="note.coverUrl"
                    referrerpolicy="no-referrer"
                    alt=""
                    class="h-full w-full object-cover"
                    @error="brokenThumbs[note.coverUrl!] = true"
                  />
                  <span
                    v-if="note.duration && note.duration !== '--:--'"
                    class="absolute bottom-1 right-1 rounded bg-black/70 px-1 py-px font-mono text-[9.5px] text-white"
                  >
                    {{ note.duration }}
                  </span>
                </span>
                <span class="min-w-0 text-[14.5px] font-semibold wrap-anywhere text-ink max-md:line-clamp-2 md:truncate" :title="note.title">{{ note.title }}</span>
                <span v-if="note.duration !== '--:--'" class="ml-auto text-xs tabular-nums text-muted sm:hidden">{{ note.duration }}</span>
              </button>

              <div class="min-w-0 text-xs text-ink-2 md:text-[13px]">
                <PlatformBadge class="max-w-full" :platform="note.platform" :label="note.platformLabel || note.author" />
              </div>

              <div @click.stop>
                <select
                  class="h-8 max-w-[84px] rounded-md border border-line bg-paper px-1.5 text-xs text-ink-2 hover:border-accent md:max-w-[118px]"
                  :value="note.groupId ?? ''"
                  aria-label="移入文件夹"
                  @change="moveToGroup(note.id, $event)"
                >
                  <option value="">单条置顶</option>
                  <option v-for="g in library.sortedGroups" :key="g.id" :value="g.id">{{ g.name }}</option>
                </select>
              </div>

              <div>
                <span
                  class="zj-status-pill"
                  :class="note.status === 'done' ? 'is-done' : note.status === 'failed' ? 'is-fail' : 'is-warn'"
                >
                  <Check v-if="note.status === 'done'" :size="11" />
                  <Clock3 v-else :size="11" />
                  {{ statusLabel(note.status) }}
                </span>
              </div>

              <span class="ml-auto text-xs text-muted tabular-nums md:ml-0">{{ note.relativeDate }}</span>
            </li>
          </ul>
        </div>
      </section>

      <section v-if="pageGroups.length" class="mt-6 md:mt-8">
        <div v-if="!inTopic" class="zj-shelf-head">
          <h2><LibraryBig :size="20" /> 专题书架 <span class="atelier-section-pill font-sans">{{ orderedGroupBuckets.length }}</span></h2>
          <button
            v-if="!query.trim()"
            type="button"
            class="text-[12.5px] font-medium text-muted transition-colors hover:text-accent"
            @click="toggleAllFolders"
          >
            {{ allFoldersExpanded ? '全部收起' : '全部展开' }}
          </button>
        </div>

        <div class="space-y-3">
          <div
            v-for="group in pageGroups"
            :key="group.id"
            class="zj-folder-strip-card"
          >
            <div
              class="flex items-center justify-between gap-2 px-3 py-3 select-none transition-colors sm:gap-4 sm:px-5 sm:py-3.5"
              :class="{ 'border-b border-line-soft': isFolderOpen(group.id), 'cursor-pointer hover:bg-surface-2/45': !query.trim() }"
              @click="!query.trim() && toggleFolder(group.id)"
            >
              <div class="flex min-w-0 flex-1 items-center gap-2.5 sm:gap-4">
                <span class="topic-cover topic-swatch" :style="topicCoverStyle(group)" aria-hidden="true" />

                <div class="min-w-0 flex-1">
                  <div v-if="renamingGroupId === group.id" class="flex items-center gap-2" @click.stop>
                    <input
                      v-model="renamingName"
                      class="h-9 min-w-0 flex-1 rounded-lg border border-accent bg-surface px-2.5 text-sm font-semibold text-ink outline-none"
                      aria-label="专题名称"
                      @keyup.enter="submitRename(group.id)"
                      @keyup.esc="renamingGroupId = null"
                    />
                    <button
                      type="button"
                      class="h-9 shrink-0 rounded-lg bg-accent px-3 text-xs font-medium text-white"
                      @click="submitRename(group.id)"
                    >
                      保存
                    </button>
                  </div>
                  <template v-else>
                    <h3 class="line-clamp-2 text-sm font-semibold wrap-anywhere text-ink sm:text-base" :title="group.name">
                      {{ inTopic ? '专题笔记' : group.name }}
                    </h3>
                    <p class="mt-0.5 text-[12.5px] text-muted">{{ group.total }} 篇笔记<span v-if="group.total > group.notes.length"> · 本页 {{ group.notes.length }} 篇</span></p>
                  </template>
                </div>
              </div>

              <!-- 专题操作 -->
              <div v-if="renamingGroupId !== group.id" class="flex shrink-0 items-center gap-0.5 sm:gap-2.5" @click.stop>
                <span v-if="group.latestLabel" class="w-[132px] text-right text-[12.5px] tabular-nums text-muted max-sm:hidden">
                  更新：{{ group.latestLabel }}
                </span>
                <span class="h-4 w-px bg-line max-sm:hidden" aria-hidden="true" />
                <button
                  type="button"
                  class="flex size-9 items-center justify-center rounded-lg text-muted hover:bg-surface-2 hover:text-ink"
                  title="重命名专题"
                  :aria-label="`重命名文件夹 ${group.name}`"
                  @click="startRename(group.id, group.name)"
                >
                  <Pencil :size="13.5" />
                </button>
                <button
                  v-if="!query.trim()"
                  type="button"
                  class="order-last flex size-9 items-center justify-center rounded-lg text-muted hover:bg-surface-2 hover:text-ink"
                  :aria-expanded="isFolderOpen(group.id)"
                  :aria-label="`${isFolderOpen(group.id) ? '收起' : '展开'}文件夹 ${group.name}`"
                  @click="toggleFolder(group.id)"
                >
                  <ChevronDown v-if="isFolderOpen(group.id)" :size="17" />
                  <ChevronRight v-else :size="17" />
                </button>
                <button
                  type="button"
                  :disabled="obsidianGroupBusyId === group.id"
                  class="inline-flex h-9 min-w-9 items-center justify-center gap-1.5 rounded-lg text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent disabled:opacity-50 sm:border sm:border-line sm:bg-surface sm:px-3"
                  title="将本专题全部笔记与关键帧配图一键导入本机 Obsidian"
                  :aria-label="`导入专题 ${group.name} 到 Obsidian`"
                  @click="syncGroupToObsidian(group.id, group.name)"
                >
                  <LoaderCircle v-if="obsidianGroupBusyId === group.id" :size="14" class="animate-spin text-accent" />
                  <BookOpen v-else :size="14.5" class="text-accent" />
                  <span class="max-sm:hidden">Obsidian</span>
                </button>
                <button
                  type="button"
                  class="inline-flex h-9 min-w-9 items-center justify-center gap-1.5 rounded-lg text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent sm:border sm:border-line sm:bg-surface sm:px-3"
                  title="打包下载本组全部 Markdown"
                  :aria-label="`下载专题 ${group.name} 的 ZIP 文件`"
                  @click="downloadGroup(group.id, group.name)"
                >
                  <Download :size="15" /> <span class="max-sm:hidden">ZIP</span>
                </button>
                <button
                  v-if="!query.trim() && statusFilter === 'all'"
                  type="button"
                  class="flex size-9 items-center justify-center rounded-lg text-muted enabled:hover:bg-red-500/10 enabled:hover:text-red-600 disabled:opacity-45"
                  :aria-label="`删除文件夹「${group.name}」`"
                  :disabled="!library.notesOfGroup(group.id).every(canDeleteTask)"
                  :title="library.notesOfGroup(group.id).every(canDeleteTask) ? '删除文件夹和其中所有任务、笔记' : '文件夹内还有任务正在处理'"
                  @click="deleteDialog?.open(library.notesOfGroup(group.id), group)"
                >
                  <Trash2 :size="15" />
                </button>
              </div>
              <button v-else type="button" class="h-9 shrink-0 text-xs text-muted hover:text-ink" @click.stop="renamingGroupId = null">取消</button>
            </div>

            <div v-if="isFolderOpen(group.id)">
              <div v-if="viewMode === 'grid'" class="zj-note-list bg-paper/60 p-2 sm:p-4">
                <NoteCard v-for="note in group.notes" :key="note.id" :note="note" @open="openNote(note)" />
              </div>

              <ul v-else class="divide-y divide-line-soft">
                <li
                  v-for="(note, epIdx) in group.notes"
                  :key="note.id"
                  class="episode-row flex cursor-pointer flex-wrap items-center gap-2 px-3 py-3 transition-colors hover:bg-surface-2/60 md:px-5"
                  @click="openNote(note)"
                >
                  <span class="inline-flex w-fit items-center rounded-md bg-accent-soft/75 px-2 py-0.5 font-mono text-[11.5px] font-medium text-accent">
                    分集 {{ String(epIdx + 1).padStart(2, '0') }}
                  </span>

                  <button type="button" class="flex min-w-0 items-center gap-3 text-left max-md:basis-[calc(100%-72px)]" @click.stop="openNote(note)">
                    <span class="relative h-[42px] w-[76px] shrink-0 overflow-hidden rounded-md border border-line bg-[#182822] max-sm:hidden">
                      <img
                        v-if="note.coverUrl && !brokenThumbs[note.coverUrl]"
                        :src="note.coverUrl"
                        referrerpolicy="no-referrer"
                        alt=""
                        class="h-full w-full object-cover"
                        @error="brokenThumbs[note.coverUrl!] = true"
                      />
                      <span
                        v-if="note.duration && note.duration !== '--:--'"
                        class="absolute bottom-0.5 right-1 rounded bg-black/70 px-1 font-mono text-[9px] text-white"
                      >
                        {{ note.duration }}
                      </span>
                    </span>
                    <span class="min-w-0 text-sm font-medium wrap-anywhere text-ink max-md:line-clamp-2 md:truncate" :title="note.title">{{ note.title }}</span>
                  </button>

                  <div class="min-w-0 text-xs text-ink-2">
                    <PlatformBadge class="max-w-full" :platform="note.platform" :label="note.platformLabel || note.author" />
                  </div>

                  <div>
                    <span
                      class="zj-status-pill"
                      :class="note.status === 'done' ? 'is-done' : note.status === 'failed' ? 'is-fail' : 'is-warn'"
                    >
                      <Check v-if="note.status === 'done'" :size="11" />
                      <Clock3 v-else :size="11" />
                      {{ statusLabel(note.status) }}
                    </span>
                  </div>

                  <span class="text-xs text-muted tabular-nums">{{ note.relativeDate }}</span>
                  <select
                    class="h-8 min-w-0 rounded-md border border-line bg-paper px-1.5 text-xs text-ink-2 hover:border-accent max-md:ml-auto max-md:max-w-[84px]"
                    :value="note.groupId ?? ''"
                    aria-label="调整分组"
                    @click.stop
                    @change="moveToGroup(note.id, $event)"
                  >
                    <option value="">移出单条</option>
                    <option v-for="g in library.sortedGroups" :key="g.id" :value="g.id">{{ g.name }}</option>
                  </select>
                </li>
              </ul>
            </div>
          </div>
        </div>
      </section>

      <PaginationBar
        v-if="totalPages > 1"
        v-model:page="page"
        :total-pages="totalPages"
        :total="combinedOrderedNotes.length"
        :page-size="pageSize"
      />
    </div>

    <DeleteTasksDialog ref="deleteDialog" @deleted="inTopic && router.replace('/library')" />

    <!-- 帧笺批量配图确认弹窗（对齐《帧笺批量配图确认界面-23.png》） -->
    <Teleport to="body">
      <dialog
        ref="batchDialog"
        class="m-auto w-[calc(100%-24px)] max-w-[660px] rounded-2xl bg-transparent p-0 backdrop:bg-black/40 backdrop:backdrop-blur-[2px]"
        aria-label="批量配图"
        @click.self="batchDialog?.close()"
        @close="batchModalOpen = false"
      >
        <div v-if="batchModalOpen" class="flex max-h-[calc(100dvh-32px)] flex-col overflow-hidden rounded-2xl border border-line bg-surface">
          <div class="flex shrink-0 items-start justify-between px-4 pt-4 pb-3 sm:px-6 sm:pt-5">
            <div>
              <h2 class="font-serif text-[22px] font-bold text-ink">批量配图</h2>
              <p class="mt-1 text-[13px] text-muted">选择已完成的笔记，每次最多 50 篇</p>
            </div>
            <button
              type="button"
              class="rounded-lg p-1.5 text-muted hover:bg-surface-2 hover:text-ink"
              aria-label="关闭弹窗"
              @click="batchDialog?.close()"
            >
              <X :size="18" />
            </button>
          </div>

          <div class="min-h-0 overflow-y-auto px-4 pb-4 sm:px-6">
            <VisualModePicker
              v-model="batchMode"
              v-model:consent="uploadConsent"
              label="批量识别方式"
              :config="visualConfig"
              :model-name="visualConfig?.model || visualConfig?.model_name"
              :disabled="submittingBatch || activeBatch"
            />
            <p v-if="visualConfig && !batchModeReady" class="mt-2 text-xs text-warning" role="status">
              当前方式尚未配置，请先<RouterLink to="/settings?tab=visual" class="underline">设置画面识别</RouterLink>。
            </p>
            <div class="my-3 flex flex-wrap items-center justify-between gap-2 text-xs">
              <span class="text-muted">选择笔记</span>
              <button
                v-if="completedCandidates.length"
                type="button"
                class="py-1 font-medium text-accent hover:underline"
                @click="toggleSelectAllModal"
              >
                {{ allModalCandidatesSelected ? '清空选择' : completedCandidates.length > 50 ? '全选前 50 篇' : '全选' }}
              </button>
            </div>

            <div v-if="completedCandidates.length" class="max-h-[min(40dvh,300px)] overflow-y-auto rounded-xl border border-line">
              <div class="sticky top-0 grid grid-cols-[36px_minmax(0,1fr)_130px_96px] items-center gap-2 border-b border-line bg-paper px-3.5 py-2.5 text-[12.5px] font-semibold text-ink-2 max-sm:hidden">
                <input
                  type="checkbox"
                  :checked="allModalCandidatesSelected"
                  aria-label="全选"
                  class="h-4 w-4 accent-[var(--color-accent)]"
                  @change="toggleSelectAllModal"
                />
                <span>笔记标题</span>
                <span>专题</span>
                <span>笔记状态</span>
              </div>
              <ul class="divide-y divide-line-soft">
                <li v-for="cand in completedCandidates" :key="cand.id">
                  <label
                    class="grid cursor-pointer grid-cols-[20px_minmax(0,1fr)] items-center gap-x-2 gap-y-1 px-3 py-2.5 text-[13.5px] transition-colors sm:grid-cols-[36px_minmax(0,1fr)_130px_96px] sm:px-3.5"
                    :class="selected.includes(cand.id) ? 'bg-accent-soft/55' : 'hover:bg-surface-2/60'"
                  >
                    <input
                      v-model="selected"
                      :value="cand.id"
                      :disabled="selected.length >= 50 && !selected.includes(cand.id)"
                      type="checkbox"
                      class="h-4 w-4 accent-[var(--color-accent)] max-sm:row-span-2"
                    />
                    <span class="font-medium text-ink max-sm:line-clamp-2 sm:truncate" :title="cand.title">{{ cand.title }}</span>
                    <span class="truncate text-[11.5px] text-muted">
                      {{ cand.groupId ? library.groupName(cand.groupId) : '单条视频' }}
                    </span>
                    <span class="max-sm:hidden">
                      <span class="zj-status-pill is-done"><Check :size="11" /> 已完成</span>
                    </span>
                  </label>
                </li>
              </ul>
            </div>
            <p v-else class="py-6 text-center text-sm text-muted">当前筛选下没有已完成的笔记</p>

            <p v-if="batchError" role="alert" class="mt-2.5 text-xs text-red-600">{{ batchError }}</p>
          </div>

          <div class="flex shrink-0 items-center justify-between border-t border-line-soft bg-paper/60 px-4 py-3.5 sm:px-6">
            <span class="text-[13.5px] text-ink-2">
              已选 <strong class="font-bold text-accent tabular-nums">{{ selected.length }}</strong> 篇
            </span>
            <div class="flex items-center gap-2.5">
              <button
                type="button"
                class="h-9 rounded-lg border border-line bg-surface px-3 text-[13px] font-medium text-ink-2 hover:bg-surface-2 sm:px-4"
                @click="batchDialog?.close()"
              >
                取消
              </button>
              <button
                type="button"
                class="h-9 rounded-lg bg-accent px-3 text-[13px] font-semibold text-white disabled:opacity-50 sm:px-5"
                :disabled="!selected.length || selected.length > 50 || !batchModeReady || activeBatch || submittingBatch || (batchMode === 'agent-clips' && !uploadConsent)"
                @click="submitBatch(selected)"
              >
                {{ submittingBatch ? '提交中…' : '开始配图' }}
              </button>
            </div>
          </div>
        </div>
      </dialog>

      <!-- 批量同步到 Obsidian 弹窗 -->
      <dialog
        ref="obsidianDialog"
        aria-labelledby="obsidian-sync-title"
        class="m-auto w-[min(640px,calc(100vw-24px))] rounded-2xl border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-black/45"
        @click.self="obsidianDialog?.close()"
      >
        <div class="flex max-h-[85dvh] flex-col">
          <div class="flex items-start justify-between gap-3 border-b border-line-soft px-5 py-4 sm:px-6">
            <div>
              <h2 id="obsidian-sync-title" class="font-serif text-[19px] font-bold text-ink">
                批量导入本机 Obsidian 仓库
              </h2>
              <p class="mt-1 text-xs text-muted">
                <template v-if="obsidianStatus?.vault_ready">
                  目标仓库：<strong class="text-ink">{{ obsidianStatus.vault_name }}</strong>
                  <template v-if="obsidianStatus.subfolder"> · 子目录 <code class="font-mono">{{ obsidianStatus.subfolder }}</code></template>
                  （自动同步关键帧配图与 YAML 属性）
                </template>
                <template v-else>
                  尚未绑定本机仓库，可前往
                  <RouterLink to="/settings?tab=obsidian" class="font-semibold text-accent underline" @click="obsidianDialog?.close()">
                    设置 → Obsidian
                  </RouterLink>
                  绑定目录，或直接下载下方便携包。
                </template>
              </p>
            </div>
            <button
              type="button"
              class="grid size-8 place-items-center rounded-lg text-muted hover:bg-surface-2 hover:text-ink"
              aria-label="关闭"
              @click="obsidianDialog?.close()"
            >
              <X :size="16" />
            </button>
          </div>

          <div class="min-h-0 flex-1 overflow-y-auto px-5 py-4 sm:px-6">
            <div class="mb-3 flex flex-wrap items-center justify-between gap-2 text-xs">
              <RouterLink
                to="/settings?tab=obsidian"
                class="font-medium text-accent hover:underline"
                @click="obsidianDialog?.close()"
              >
                调整目录层级 / 双链 / YAML 属性设置 →
              </RouterLink>
              <button
                v-if="completedCandidates.length"
                type="button"
                class="font-medium text-accent hover:underline"
                @click="toggleSelectAllObsidian"
              >
                {{ allObsidianSelected ? '清空选择' : `全选全部 (${completedCandidates.length} 篇)` }}
              </button>
            </div>

            <div v-if="completedCandidates.length" class="max-h-[min(42dvh,320px)] overflow-y-auto rounded-xl border border-line">
              <ul class="divide-y divide-line-soft">
                <li v-for="cand in completedCandidates" :key="cand.id">
                  <label
                    class="flex cursor-pointer items-center gap-3 px-3.5 py-2.5 text-[13px] transition-colors"
                    :class="obsidianSelected.includes(cand.id) ? 'bg-accent-soft/55' : 'hover:bg-surface-2/60'"
                  >
                    <input
                      v-model="obsidianSelected"
                      :value="cand.id"
                      type="checkbox"
                      class="h-4 w-4 shrink-0 accent-[var(--color-accent)]"
                    />
                    <span class="min-w-0 flex-1 truncate font-medium text-ink" :title="cand.title">{{ cand.title }}</span>
                    <span class="shrink-0 text-[11.5px] text-muted">
                      {{ cand.groupId ? library.groupName(cand.groupId) : '单条笔记' }}
                    </span>
                  </label>
                </li>
              </ul>
            </div>
            <p v-else class="py-8 text-center text-sm text-muted">当前列表暂无已完成的笔记</p>

            <p v-if="obsidianModalError" role="alert" class="mt-3 text-xs text-red-600">{{ obsidianModalError }}</p>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 border-t border-line-soft bg-paper/60 px-5 py-3.5 sm:px-6">
            <span class="text-[13px] text-ink-2">
              已选 <strong class="font-bold text-accent tabular-nums">{{ obsidianSelected.length }}</strong> 篇
            </span>
            <div class="flex flex-wrap items-center gap-2">
              <button
                type="button"
                :disabled="!obsidianSelected.length || obsidianSyncing"
                class="h-9 rounded-lg border border-line bg-surface px-3 text-xs font-medium text-ink-2 hover:border-accent hover:text-accent disabled:opacity-50"
                @click="downloadObsidianSelectedZip"
              >
                下载便携包 (.zip)
              </button>
              <button
                type="button"
                :disabled="!obsidianSelected.length || obsidianSyncing"
                class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-[13px] font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
                @click="submitObsidianBatchSync"
              >
                <LoaderCircle v-if="obsidianSyncing" :size="14" class="animate-spin" />
                <BookOpen v-else :size="14" />
                <span>{{ obsidianSyncing ? '正在导入…' : '立即导入本机 Obsidian' }}</span>
              </button>
            </div>
          </div>
        </div>
      </dialog>
    </Teleport>
  </div>
</template>

<style scoped>
.search-bar input::-webkit-search-cancel-button { display: none; }

@media (min-width: 48rem) {
  .library-row, .episode-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 84px 124px 84px 110px;
    align-items: center;
    gap: 12px;
  }

  .episode-row {
    grid-template-columns: 62px minmax(0, 1fr) 78px 80px 100px 108px;
  }
}

.topic-cover {
  flex: none;
  width: clamp(44px, 6vw, 78px);
  aspect-ratio: 1.6;
  border-radius: 4px 7px 7px 4px;
  box-shadow: inset 0 0 0 1px #162e2410, 0 2px 3px #162e2412;
}

@media (max-width: 399px) {
  .library-row, .episode-row { column-gap: 5px; }
  :is(.library-row, .episode-row) .zj-status-pill { padding-inline: 6px; }
  :is(.library-row, .episode-row) :deep(.truncate) { display: none; }
  :is(.library-row, .episode-row) select { max-width: 78px; }
}
</style>
