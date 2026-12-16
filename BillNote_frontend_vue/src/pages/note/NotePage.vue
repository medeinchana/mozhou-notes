<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  BookOpen,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  Expand,
  FileText,
  Images,
  Link2,
  ListTree,
  MessageCircle,
  Minimize2,
  Network,
  Type,
  UserRound,
  Check,
  ChevronDown,
  Clock3,
  Copy,
  Folder,
  ImagePlus,
  Layers,
  Pencil,
  Plus,
  LoaderCircle,
  MoreHorizontal,
  PlaySquare,
  Printer,
  RefreshCw,
  RotateCcw,
  Share2,
  Sparkles,
  Trash2,
  Wand2,
  X,
  ZoomIn,
} from 'lucide-vue-next'
import {
  api,
  type ApiChatSource,
  type ApiCustomNoteStyle,
  type ApiNote,
  type ApiNoteStyleOption,
  type ApiRewriteNoteResponse,
  type ApiObsidianExportResult,
  type ApiPreparedManifest,
  type ApiPreparedSheet,
  type ApiTranscriptSegment,
  type ApiVisualConfig,
  type VisualMode,
} from '@/services/api'
import VisualModePicker from '@/components/note/VisualModePicker.vue'
import { openObsidianUri } from '@/utils/obsidian'
import { compareCourseSequence, useLibraryStore, type NoteSummary } from '@/stores/library'
import { cleanNoteTitle } from '@/utils/note'
import {
  copyTextToClipboard,
  createMarkdownRenderer,
  renderReadingArticle,
  handleArticleCodeCopy,
  scrollToArticleAnchor,
} from '@/utils/markdown'
import { FALLBACK_BUILTIN_NOTE_STYLES } from '@/utils/noteStyles'
import {
  formatModelSelectionKey,
  loadUsableModelGroups,
  parseModelSelectionKey,
  resolveDefaultModel,
  type ModelOptionGroup,
} from '@/utils/modelPicker'
import { platformDisplayLabel } from '@/utils/videoSource'
import { applyArticleFontSize, articleFontSize } from '@/design/themes'
import ReadingOutline from '@/components/note/ReadingOutline.vue'
import { useReadingPosition } from './useReadingPosition'
import './reader.css'
import { mockNote } from '@/mock/note'
import RetryTaskForm from '@/components/note/RetryTaskForm.vue'
import PlatformBadge from '@/components/common/PlatformBadge.vue'

const MarkmapViewAsync = defineAsyncComponent(() => import('@/components/note/MarkmapView.vue'))
const ChatPanelAsync = defineAsyncComponent(() => import('@/components/note/ChatPanel.vue'))

const route = useRoute()
const router = useRouter()
const library = useLibraryStore()
const md = createMarkdownRenderer()

function normalizeTab(raw: unknown): string {
  const value = String(raw || '').trim()
  if (!['illustrated', 'vision', 'organized', 'mindmap', 'chat'].includes(value)) return 'note'
  if (value === 'vision' || value === 'illustrated') return 'illustrated'
  return value
}

const note = ref<ApiNote | null>(null)
const loading = ref(true)
const error = ref('')
const activeTab = ref(normalizeTab(route.params.tab))
const exportMenu = ref<HTMLDetailsElement | null>(null)
const exporting = ref(false)
const exportError = ref('')
const obsidianBusy = ref(false)
const obsidianResult = ref<ApiObsidianExportResult | null>(null)
const obsidianNeedsSetup = ref(false)
const copiedAll = ref(false)
let copiedAllTimer: number | undefined

// 版本切换和按风格生成
const replaceCurrent = ref(false)
const versionEditor = ref<HTMLDialogElement>()
const editDraft = ref('')
const editRevision = ref('')
const editError = ref('')
const versions = computed(() => note.value?.versions ?? [])
const versionBusy = computed(() => rewriting.value || illustratingAuto.value || illustratingPrepare.value ||
  mergingLegacyVisual.value || !!visualRunningMessage.value || exporting.value || obsidianBusy.value)
const availableStyles = computed(() => [...builtinStyles.value, ...customStyles.value]
  .filter(style => !versions.value.some(v => v.style === style.value)))

function versionLabel(style?: string) {
  const choice = [...builtinStyles.value, ...customStyles.value].find(item => item.value === style)
  return (choice?.label || style || '原始笔记').replace('（推荐）', '')
}
const rewriteOpen = ref(false)
const rewriteStylesLoaded = ref(false)
const builtinStyles = ref<ApiNoteStyleOption[]>([...FALLBACK_BUILTIN_NOTE_STYLES])
const customStyles = ref<ApiCustomNoteStyle[]>([])
const rewriteStyle = ref('detailed')
const visualConfig = ref<ApiVisualConfig | null>(null)
const visualResults = ref<Partial<Record<VisualMode, string>>>({})
const hasVisualAnalysis = computed(() => Boolean(visualResults.value.keyframes || visualResults.value['agent-clips']))
const cachedVisual = computed(() => visualResults.value.keyframes)
const visualRunningMessage = ref('')
let visualPollTimer: number | undefined
const mergingLegacyVisual = ref(false)
const rewriteIncludeVisual = ref(true)
const rewriting = ref(false)
const rewriteError = ref('')
const rewriteToast = ref('')
let rewriteToastTimer: number | undefined
const rewriteModelGroups = ref<ModelOptionGroup[]>([])
const rewriteModelsLoading = ref(false)
const rewriteModelKey = ref('')
const selectedRewriteModel = computed(() => parseModelSelectionKey(rewriteModelKey.value))

// 图文笔记工作区状态（重配 / 升级 / 抽帧）
const illustrateToolsOpen = ref(false)
const illustratingAuto = ref(false)
const illustratingPrepare = ref(false)
const illustrateError = ref('')
const illustrateReady = computed(() => cachedVisual.value || visualConfig.value?.mode_ready?.keyframes)
const illustrateHandoff = ref<{
  taskId: string
  sheetCount: number
  frameCount: number
  style: string
  sheets: ApiPreparedSheet[]
} | null>(null)
const copiedHandoffPrompt = ref(false)
let copiedHandoffTimer: number | undefined

// 待写入笔记的素材清单
const preparedManifest = ref<ApiPreparedManifest | null>(null)
const preparedLoading = ref(false)
const preparedError = ref('')
const copiedAgentPrompt = ref(false)
let copiedAgentTimer: number | undefined

// Lightbox 图片放大预览
const lightboxImage = ref<{ src: string; caption: string } | null>(null)

function openLightbox(src: string, caption = '') {
  if (!src) return
  lightboxImage.value = { src, caption }
}

function closeLightbox() {
  lightboxImage.value = null
}

function onWindowKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented || outlineDialog.value?.open) return
  if (lightboxImage.value) closeLightbox()
  else if (viewport.value?.querySelector('details.reader-menu[open]')) closeMenus()
  else if (focused.value && !document.querySelector('[role="dialog"]')) toggleFocus()
}

async function handleArticleClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const anchor = target?.closest<HTMLAnchorElement>('a[data-anchor-target], a[href^="#"]')
  if (anchor) {
    event.preventDefault()
    const rawAttr = anchor.getAttribute('data-anchor-target')
    const rawHref = anchor.getAttribute('href') || ''
    const rawTarget = rawAttr != null ? rawAttr : rawHref.replace(/^#/, '')
    const matchedId = scrollToArticleAnchor(rawTarget, anchor.closest('.article-body') as HTMLElement | null)
    if (matchedId) {
      activeHeadingId.value = matchedId
    }
    return
  }
  const copied = await handleArticleCodeCopy(event)
  if (copied) return
  const img = target?.closest<HTMLImageElement>('img[data-lightbox-img]')
  if (!img) return
  const src = img.currentSrc || img.getAttribute('src') || ''
  const caption =
    img.getAttribute('alt')?.trim() ||
    img.closest('figure')?.querySelector('figcaption')?.textContent?.trim() ||
    ''
  openLightbox(src, caption)
}

function buildAgentPrompt(taskId: string, style?: string, sheetCount = 0, frameCount = 0): string {
  const styleValue = style || rewriteStyle.value || 'detailed'
  const visualSummary =
    sheetCount > 0
      ? `已生成 ${sheetCount} 张拼图和 ${frameCount} 张原帧。请检查拼图和关键原帧，对照修改前后，记录未口述的代码、公式、单位和操作结果。看不清的地方标时间待核对。`
      : '请基于完整转写撰写学习笔记，标明缺失的画面信息。'
  return [
    '请帮我在墨舟笔记中完成这篇笔记并写入笔记库。',
    `- task_id: ${taskId}`,
    `- 目标风格: ${styleValue}`,
    `- 素材状态: ${visualSummary}`,
    `请用 mozhou pending --json 找到本任务的 manifest_file，或 GET /api/notes/${taskId}/prepared。读取完整 transcript_file，按 style_prompt 撰写，再用 mozhou commit ${taskId} --file note.md 回写正文。`,
  ].join('\n')
}

const selectedRewriteStyleInfo = computed(() => {
  const custom = customStyles.value.find(item => (item.value || item.id) === rewriteStyle.value)
  if (custom) {
    return { label: custom.label || custom.name, description: custom.description || '使用你的自定义提示词重写整篇笔记。' }
  }
  const builtin = builtinStyles.value.find(item => item.value === rewriteStyle.value)
  return { label: builtin?.label || rewriteStyle.value, description: builtin?.description || '' }
})

function stripVisionImages(source: string): string {
  if (!source) return ''
  return source
    .replace(/^[ \t]*!\[[^\]]*\]\(\s*\/media\/vision\/[^)]+\)[ \t]*$/gim, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

const isImagePostNote = computed(() => Boolean(note.value?.audio_meta?.raw_info?.is_image_post))
const galleryImageCount = computed(
  () => note.value?.audio_meta?.raw_info?.gallery_images?.length || embeddedImagesCount.value,
)

const tabs = computed(() => [
  { key: 'note', label: '文字笔记', short: '文字', icon: BookOpen },
  { key: 'illustrated', label: '图文笔记', short: '图文', icon: Images, count: embeddedImagesCount.value || undefined },
  {
    key: 'organized',
    label: isImagePostNote.value ? '原文正文' : '转写整理',
    short: isImagePostNote.value ? '原文' : '转写',
    icon: FileText,
  },
  { key: 'mindmap', label: '思维导图', short: '导图', icon: Network },
  { key: 'chat', label: 'AI 问答', short: '问答', icon: MessageCircle },
])

const isPrepared = computed(() => (note.value?.status || '').toUpperCase() === 'PREPARED')
const isCompletedNote = computed(
  () => (note.value?.status || '').toUpperCase() === 'SUCCESS' && Boolean(note.value?.markdown),
)
const markdown = computed(() => note.value?.markdown || '')
const embeddedImagesCount = computed(() => {
  const matches = markdown.value.match(/!\[[^\]]*\]\(\s*\/media\/vision\/[^)]+\)/gi)
  return matches ? matches.length : 0
})
const hasEmbeddedVisionImages = computed(() => embeddedImagesCount.value > 0)
const plainMarkdown = computed(() =>
  hasEmbeddedVisionImages.value ? stripVisionImages(markdown.value) : markdown.value,
)
const preparedSegmentCount = computed(
  () => preparedManifest.value?.transcript_segments_count ?? segments.value.length,
)
const preparedFramesCount = computed(() => preparedManifest.value?.frames?.length ?? 0)
const preparedSheets = computed(() => preparedManifest.value?.contact_sheets ?? [])
const preparedFramesPreview = computed(() => (preparedManifest.value?.frames ?? []).slice(0, 8))

const displayTitle = computed(() => cleanNoteTitle(note.value?.title || '', note.value?.video_id))
const platformLabel = computed(() => platformDisplayLabel(note.value?.platform))
const author = computed(() => note.value?.audio_meta?.raw_info?.uploader)
const duration = computed(() => {
  const rawDur = note.value?.duration || note.value?.audio_meta?.duration || 0
  if (isImagePostNote.value && !rawDur) {
    return galleryImageCount.value > 0 ? `${galleryImageCount.value} 张原图` : '图文笔记'
  }
  return formatDuration(rawDur)
})
const createdAt = computed(() => formatDate(note.value?.created_at || null))
const groupName = computed(() => library.groupName(note.value?.group_id ?? null))
const episodeMenu = ref<HTMLDetailsElement | null>(null)
const episodeListEl = ref<HTMLElement | null>(null)
let preserveReadingFlowOnce = false

/**
 * 连续阅读可读序列（仅包含已生成完成的笔记，自动跳过生成中/失败项）：
 * - 专题文件夹内：按课程分集集数自然序升序（P1 → P2 → P3）
 * - 未分组单条笔记：按创建时间先后升序（createdAtTs 升序）
 */
const completedSiblingNotes = computed<NoteSummary[]>(() => {
  const current = note.value
  if (!current || current.id === 'demo') return []
  const targetGroupId = current.group_id ?? null
  const pool = library.notes.filter(
    item => (item.groupId ?? null) === targetGroupId && item.status === 'done',
  )
  // 若当前阅读的笔记刚在后台生成完成、store 尚未包含或状态未刷新，合并入列以保证精确定位
  if (isCompletedNote.value && !pool.some(item => item.id === current.id)) {
    const createdTs = current.created_at ? (Date.parse(current.created_at) || 0) : 0
    pool.push({
      id: current.id,
      videoId: current.video_id || '',
      title: cleanNoteTitle(current.title || '', current.video_id),
      sourceTitle: current.title || '',
      author: platformLabel.value,
      platform: (current.platform || '').toLowerCase(),
      platformLabel: platformLabel.value,
      coverUrl: current.cover_url || null,
      duration: duration.value,
      durationSeconds: Number(current.duration || 0),
      style: current.style || '',
      versionCount: current.version_count ?? 1,
      status: 'done',
      createdAt: createdAt.value,
      relativeDate: '',
      createdAtTs: createdTs,
      updatedAtTs: createdTs,
      groupId: targetGroupId,
    })
  }
  if (targetGroupId) {
    return [...pool].sort(compareCourseSequence)
  }
  return [...pool].sort((a, b) => {
    const diff = (a.createdAtTs || 0) - (b.createdAtTs || 0)
    if (diff !== 0) return diff
    return a.title.localeCompare(b.title, 'zh-CN', { numeric: true })
  })
})

const currentSiblingIndex = computed(() => {
  const curId = note.value?.id
  if (!curId) return -1
  return completedSiblingNotes.value.findIndex(item => item.id === curId)
})

const prevSiblingNote = computed<NoteSummary | null>(() =>
  currentSiblingIndex.value > 0 ? completedSiblingNotes.value[currentSiblingIndex.value - 1] : null,
)

const nextSiblingNote = computed<NoteSummary | null>(() =>
  currentSiblingIndex.value >= 0 && currentSiblingIndex.value + 1 < completedSiblingNotes.value.length
    ? completedSiblingNotes.value[currentSiblingIndex.value + 1]
    : null,
)

const folderLibraryRoute = computed(() =>
  note.value?.group_id
    ? { path: '/library', query: { group: note.value.group_id } }
    : { path: '/library' },
)

function navigateToSiblingNote(targetId: string) {
  if (!targetId || targetId === note.value?.id) {
    if (episodeMenu.value) episodeMenu.value.open = false
    return
  }
  if (episodeMenu.value) episodeMenu.value.open = false
  preserveReadingFlowOnce = true
  const tabSuffix =
    activeTab.value === 'note'
      ? ''
      : activeTab.value === 'illustrated'
        ? '/illustrated'
        : `/${activeTab.value}`
  void router.push(`/notes/${encodeURIComponent(targetId)}${tabSuffix}`)
}

const episodeFilterQuery = ref('')

const filteredSiblingEpisodes = computed(() => {
  const q = episodeFilterQuery.value.trim().toLowerCase()
  const rows = completedSiblingNotes.value.map((ep, idx) => ({ ep, index: idx + 1 }))
  if (!q) return rows
  return rows.filter(
    ({ ep, index }) =>
      ep.title.toLowerCase().includes(q) ||
      (ep.sourceTitle || '').toLowerCase().includes(q) ||
      String(index) === q ||
      `p${index}` === q ||
      `p0${index}` === q,
  )
})

function onEpisodeMenuToggle(event: Event) {
  const details = event.currentTarget as HTMLDetailsElement | null
  if (!details?.open) {
    episodeFilterQuery.value = ''
    return
  }
  void nextTick(() => {
    const container = episodeListEl.value
    const activeItem = container?.querySelector<HTMLElement>('[data-current-episode="true"]')
    if (container && activeItem) {
      container.scrollTop = Math.max(0, activeItem.offsetTop - container.clientHeight / 2 + activeItem.offsetHeight / 2)
    }
  })
}

const reading = computed(() =>
  (activeTab.value === 'note' && !!plainMarkdown.value) ||
  (activeTab.value === 'illustrated' && hasEmbeddedVisionImages.value),
)
const readingContent = computed(() =>
  renderReadingArticle(md, activeTab.value === 'note' ? plainMarkdown.value : markdown.value),
)
const sourceUrl = computed(() => reading.value ? readingContent.value.sourceUrl : undefined)
const headings = computed(() => reading.value ? readingContent.value.headings : [])
const {
  viewport, article, activeHeadingId, currentHeading, readingProgress, scrollToHeading, scrollToTop,
} = useReadingPosition(headings)
const focused = ref(false)
const outlineDialog = ref<HTMLDialogElement>()
const outlineOpen = ref(false)
const outlineProps = computed(() => ({
  headings: headings.value,
  current: currentHeading.value,
  progress: readingProgress.value,
  cover: note.value?.cover_url || note.value?.audio_meta?.cover_url,
  duration: duration.value,
  hasSource: !!note.value?.video_id || note.value?.platform === 'local',
}))

function goToSection(id?: string) {
  outlineDialog.value?.close()
  if (id) scrollToHeading(id)
  else scrollToTop()
}

function openOutline() {
  outlineOpen.value = true
  outlineDialog.value?.showModal()
}

function handleTabKey(event: KeyboardEvent, index: number) {
  const size = tabs.value.length
  const next = { ArrowLeft: (index + size - 1) % size, ArrowRight: (index + 1) % size, Home: 0, End: size - 1 }[event.key]
  if (next == null) return
  event.preventDefault()
  const buttons = (event.currentTarget as HTMLElement).parentElement?.querySelectorAll<HTMLButtonElement>('[role=tab]')
  buttons?.[next].focus({ preventScroll: true })
  activeTab.value = tabs.value[next].key
}

function closeMenus(event?: Event) {
  viewport.value?.querySelectorAll<HTMLDetailsElement>('details.reader-menu[open]').forEach(menu => {
    if (event?.target instanceof Node && menu.contains(event.target)) return
    if (menu.contains(document.activeElement)) menu.querySelector('summary')?.focus({ preventScroll: true })
    menu.open = false
  })
}

function toggleFocus() {
  // 以正在阅读的段落为参照，在横向扩展排版时尽量留在原位置。
  const root = viewport.value
  const top = (root?.getBoundingClientRect().top ?? 0) + 84
  const anchor = root && root.scrollTop > 0 && article.value
    ? Array.from(article.value.children).find(el => el.getBoundingClientRect().bottom > top)
    : null
  const offset = anchor?.getBoundingClientRect().top
  focused.value = !focused.value
  nextTick(() => {
    if (root && anchor && offset != null) {
      root.scrollBy({ top: anchor.getBoundingClientRect().top - offset, behavior: 'instant' })
    }
  })
}

const segments = computed<ApiTranscriptSegment[]>(() => note.value?.transcript?.segments || [])

const organized = computed(() => {
  if (isImagePostNote.value) {
    return segments.value
      .map(seg => ({ start: seg.start, end: seg.end, text: (seg.text || '').trim() }))
      .filter(seg => Boolean(seg.text))
  }
  const groups: Array<{ start: number; end: number; text: string }> = []
  let buffer: string[] = []
  let start = 0
  let end = 0
  let chars = 0
  let last = ''

  const flush = () => {
    if (!buffer.length) return
    groups.push({ start, end, text: buffer.join('') })
    buffer = []
    chars = 0
  }

  for (const segment of segments.value) {
    const text = cleanFiller(segment.text)
    if (!text || text === last) continue
    last = text
    if (!buffer.length) start = segment.start
    buffer.push(text)
    end = segment.end
    chars += text.length
    if (chars >= 180 || buffer.length >= 5) flush()
  }
  flush()
  return groups
})

function cleanFiller(text: string): string {
  return text
    .replace(
      /(嗯+|啊+|呃+|额+|哎+|哎呀|那个|那么|这个|就是说|然后呢|对吧|是吧|这个这个|就是就是|其实|反正|怎么说呢|你知道吧)/g,
      '',
    )
    .replace(/[，,]\s*[，,]+/g, '，')
    .replace(/^[，。！？、；：\s]+/, '')
    .replace(/[ \t]{2,}/g, ' ')
    .trim()
}

function formatDuration(seconds: number): string {
  if (!seconds) return '--:--'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`
}

function formatTime(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = Math.floor(seconds % 60)
  return `${m}:${String(s).padStart(2, '0')}`
}

function formatDate(value: string | null): string {
  if (!value) return ''
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? value : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

function openOriginal() {
  const directSource = (note.value?.audio_meta?.raw_info as { source_url?: string } | undefined)?.source_url?.trim()
  if (directSource && /^https?:\/\//i.test(directSource)) {
    window.open(directSource, '_blank', 'noopener')
    return
  }
  const rawId = note.value?.video_id?.trim() || ''
  const platform = note.value?.platform
  if (rawId.startsWith('/uploads/') || rawId.startsWith('/media/')) {
    window.open(rawId, '_blank', 'noopener')
    return
  }
  if (platform === 'local') {
    router.push('/media')
    return
  }
  if (!rawId) return
  if (/^https?:\/\//i.test(rawId)) {
    window.open(rawId, '_blank', 'noopener')
    return
  }
  const id = rawId.split('_')[0]
  if (platform === 'douyin') window.open(`https://www.douyin.com/${isImagePostNote.value ? 'note' : 'video'}/${id}`, '_blank', 'noopener')
  else if (platform === 'xiaohongshu') window.open(`https://www.xiaohongshu.com/explore/${id}`, '_blank', 'noopener')
  else if (platform === 'youtube') window.open(`https://www.youtube.com/watch?v=${id}`, '_blank', 'noopener')
  else if (platform === 'kuaishou') window.open(`https://www.kuaishou.com/short-video/${id}`, '_blank', 'noopener')
  else if (platform === 'bilibili') window.open(`https://www.bilibili.com/video/${id}`, '_blank', 'noopener')
}

async function copyFullMarkdown() {
  const source = activeTab.value === 'note' ? plainMarkdown.value : markdown.value
  if (!source) return
  const ok = await copyTextToClipboard(source)
  if (!ok) return
  copiedAll.value = true
  if (copiedAllTimer) window.clearTimeout(copiedAllTimer)
  copiedAllTimer = window.setTimeout(() => {
    copiedAll.value = false
  }, 2000)
}

async function printNotePdf() {
  if (exportMenu.value) exportMenu.value.open = false
  if (activeTab.value !== 'note' && activeTab.value !== 'illustrated') {
    activeTab.value = hasEmbeddedVisionImages.value ? 'illustrated' : 'note'
    await nextTick()
  }
  window.print()
}

async function loadRewriteMeta() {
  const noteId = note.value?.id
  if (!rewriteStylesLoaded.value) {
    try {
      const data = await api.getNoteStyles()
      if (Array.isArray(data.builtin) && data.builtin.length) {
        builtinStyles.value = data.builtin
      }
      customStyles.value = Array.isArray(data.custom) ? data.custom : []
      if (!replaceCurrent.value && availableStyles.value.some(item => item.value === data.default_style)) {
        rewriteStyle.value = data.default_style
      }
      rewriteStylesLoaded.value = true
    } catch {
      // 保留内置 13 套兜底风格
    }
  }
  if (!rewriteModelGroups.value.length) {
    rewriteModelsLoading.value = true
    try {
      const groups = await loadUsableModelGroups()
      rewriteModelGroups.value = groups
      const hasCurrent = groups.some(group => group.models.some(item => item.value === rewriteModelKey.value))
      if (!hasCurrent) {
        const resolved = await resolveDefaultModel(groups).catch(() => null)
        rewriteModelKey.value = resolved
          ? formatModelSelectionKey(resolved.provider.id, resolved.modelName)
          : (groups[0]?.models[0]?.value ?? '')
      }
    } catch {
      // 保留后端默认模型兜底
    } finally {
      rewriteModelsLoading.value = false
    }
  }
  if (noteId && noteId !== 'demo') {
    void checkVisualAnalysisExists(noteId)
  }
}

function clearVisualPoll() {
  if (visualPollTimer) {
    window.clearTimeout(visualPollTimer)
    visualPollTimer = undefined
  }
}

function scheduleVisualPoll(noteId: string) {
  clearVisualPoll()
  visualPollTimer = window.setTimeout(() => {
    void checkVisualAnalysisExists(noteId, true)
  }, 3500)
}

async function checkVisualAnalysisExists(noteId: string, wasRunning = false) {
  try {
    const [kf, clips] = await Promise.all([
      api.getNoteVisual(noteId, 'keyframes').catch(() => ({ status: 'idle', markdown: '', message: '' })),
      api.getNoteVisual(noteId, 'agent-clips').catch(() => ({ status: 'idle', markdown: '', message: '' })),
    ])
    if (note.value?.id !== noteId) return
    const active = [kf, clips].find(item => ['queued', 'running'].includes(item.status))
    if (active) {
      visualRunningMessage.value =
        active.message ||
        '正在自动寻找画面变化并核对细节，完成后将生成图文笔记…'
      scheduleVisualPoll(noteId)
      return
    }
    visualRunningMessage.value = ''
    clearVisualPoll()
    const hasKf = Boolean(kf.status === 'done' && kf.markdown)
    const hasClips = Boolean(clips.status === 'done' && clips.markdown)
    const stats = 'scout_stats' in kf ? kf.scout_stats : undefined
    visualResults.value = {
      keyframes: hasKf ? (stats?.ocr_frames
        ? `本机已读 ${stats.ocr_frames} 张 · LongCat 复核 ${stats.detail_reviewed ?? 0} 张`
        : stats?.detail_requested ? `已完成高清复核 ${stats.detail_reviewed ?? 0}/${stats.detail_requested} 帧` : '已有关键画面') : undefined,
      'agent-clips': hasClips ? '已有历史画面结果' : undefined,
    }
    if (wasRunning && (hasKf || hasClips)) {
      await reloadNoteSilently()
      if (hasEmbeddedVisionImages.value) {
        activeTab.value = 'illustrated'
        rewriteToast.value = '图文笔记配图已完成！点击任意配图可放大查看。'
      }
    }
  } catch {
    visualRunningMessage.value = ''
    visualResults.value = {}
  }
}

function openVersionPanel(replace = false) {
  replaceCurrent.value = replace
  rewriteOpen.value = true
  rewriteError.value = ''
  rewriteStyle.value = replace ? note.value?.style || '' : availableStyles.value[0]?.value || ''
  void loadRewriteMeta()
}

function toggleRewritePanel() {
  if (rewriteOpen.value) rewriteOpen.value = false
  else openVersionPanel()
}

function showIllustrationTools(prepare: boolean) {
  closeMenus()
  scrollToTop(true)
  if (prepare) {
    illustrateToolsOpen.value = true
    void loadRewriteMeta()
    void runPrepareIllustrateHandoff()
  } else {
    toggleIllustrateTools()
  }
}

function toggleIllustrateTools() {
  illustrateToolsOpen.value = !illustrateToolsOpen.value
  illustrateError.value = ''
  if (illustrateToolsOpen.value) {
    void loadRewriteMeta()
  }
}

async function mergeLegacyVisualToIllustrated() {
  if (!note.value || !cachedVisual.value || mergingLegacyVisual.value) return
  mergingLegacyVisual.value = true
  illustrateError.value = ''
  rewriteToast.value = ''
  try {
    const response = await api.mergeNoteVisual(note.value.id, 'keyframes')
    if (note.value && response.markdown) {
      note.value = { ...note.value, markdown: response.markdown }
    }
    illustrateToolsOpen.value = false
    activeTab.value = 'illustrated'
    rewriteToast.value = '已将已有关键画面融合生成图文笔记，点击任意配图可放大查看。'
    if (rewriteToastTimer) window.clearTimeout(rewriteToastTimer)
    rewriteToastTimer = window.setTimeout(() => {
      rewriteToast.value = ''
    }, 5500)
    void reloadNoteSilently()
  } catch (cause) {
    illustrateError.value = cause instanceof Error ? cause.message : '融合图文笔记失败，请稍后重试。'
  } finally {
    mergingLegacyVisual.value = false
  }
}

async function runAutoIllustrate() {
  if (!note.value || !illustrateReady.value || illustratingAuto.value || illustratingPrepare.value) return
  const targetId = note.value.id
  illustratingAuto.value = true
  illustrateError.value = ''
  illustrateHandoff.value = null
  rewriteToast.value = ''
  scheduleVisualPoll(targetId)
  try {
    const pickedModel = selectedRewriteModel.value
    const result = await api.illustrateNote(targetId, {
      ...(pickedModel ? { provider_id: pickedModel.providerId, model_name: pickedModel.modelName } : {}),
      style: note.value.style || undefined,
      mode: 'keyframes',
    })
    if (note.value?.id !== targetId) return
    if (note.value && result.markdown) {
      note.value = { ...note.value, markdown: result.markdown }
    }
    illustrateToolsOpen.value = false
    activeTab.value = hasEmbeddedVisionImages.value ? 'illustrated' : 'note'
    rewriteToast.value = hasEmbeddedVisionImages.value
      ? '已升级为图文笔记，点击任意配图可放大查看。'
      : '已将画面观察写入笔记，本次没有嵌入截图。'
    void checkVisualAnalysisExists(targetId)
    if (rewriteToastTimer) window.clearTimeout(rewriteToastTimer)
    rewriteToastTimer = window.setTimeout(() => {
      rewriteToast.value = ''
    }, 5500)
    void reloadNoteSilently()
  } catch (cause) {
    illustrateError.value = cause instanceof Error ? cause.message : '自动生成图文笔记失败，请稍后重试。'
  } finally {
    illustratingAuto.value = false
    visualRunningMessage.value = ''
    clearVisualPoll()
  }
}

async function runPrepareIllustrateHandoff() {
  if (!note.value || illustratingAuto.value || illustratingPrepare.value) return
  illustratingPrepare.value = true
  illustrateError.value = ''
  try {
    const prepared = await api.prepareNote({
      task_id: note.value.id,
      illustrated: true,
      style: note.value.style || undefined,
      async_mode: false,
    })
    let sheets = prepared.contact_sheets ?? []
    let framesCount = prepared.frames?.length ?? 0
    let resolvedStyle = prepared.style || rewriteStyle.value
    if (!sheets.length && !framesCount) {
      const manifest = await api.getPreparedManifest(note.value.id).catch(() => null)
      if (manifest) {
        sheets = manifest.contact_sheets ?? []
        framesCount = manifest.frames?.length ?? 0
        resolvedStyle = manifest.style || resolvedStyle
      }
    }
    illustrateHandoff.value = {
      taskId: prepared.task_id || note.value.id,
      sheetCount: sheets.length,
      frameCount: framesCount,
      style: resolvedStyle,
      sheets,
    }
  } catch (cause) {
    illustrateError.value = cause instanceof Error ? cause.message : '本地抽帧失败，请稍后重试。'
  } finally {
    illustratingPrepare.value = false
  }
}

async function copyHandoffPrompt() {
  if (!illustrateHandoff.value) return
  const info = illustrateHandoff.value
  const text = buildAgentPrompt(info.taskId, info.style, info.sheetCount, info.frameCount)
  const ok = await copyTextToClipboard(text)
  if (!ok) return
  copiedHandoffPrompt.value = true
  if (copiedHandoffTimer) window.clearTimeout(copiedHandoffTimer)
  copiedHandoffTimer = window.setTimeout(() => {
    copiedHandoffPrompt.value = false
  }, 2400)
}

async function loadPreparedManifest(taskId: string) {
  preparedLoading.value = true
  preparedError.value = ''
  try {
    const manifest = await api.getPreparedManifest(taskId)
    if (note.value?.id !== taskId) return
    preparedManifest.value = manifest
  } catch (cause) {
    if (note.value?.id !== taskId) return
    preparedError.value = cause instanceof Error ? cause.message : '读取素材清单失败，请稍后重试。'
  } finally {
    if (note.value?.id === taskId) {
      preparedLoading.value = false
    }
  }
}

async function copyPreparedAgentPrompt() {
  const taskId = preparedManifest.value?.task_id || note.value?.id
  if (!taskId) return
  const text = buildAgentPrompt(
    taskId,
    preparedManifest.value?.style,
    preparedSheets.value.length,
    preparedFramesCount.value,
  )
  const ok = await copyTextToClipboard(text)
  if (!ok) return
  copiedAgentPrompt.value = true
  if (copiedAgentTimer) window.clearTimeout(copiedAgentTimer)
  copiedAgentTimer = window.setTimeout(() => {
    copiedAgentPrompt.value = false
  }, 2400)
}

function sheetCaption(sheet: ApiPreparedSheet, index: number): string {
  const range = sheet.timestamps?.length ? ` · ${sheet.timestamps.slice(0, 4).join(' / ')}` : ''
  return `2×2 关键帧拼图 #${index + 1}${range}`
}

async function changeVersion(request: () => Promise<ApiRewriteNoteResponse>, message = '') {
  const id = note.value?.id
  if (!id || versionBusy.value) return
  rewriting.value = true
  rewriteError.value = editError.value = rewriteToast.value = ''
  try {
    const result = await request()
    if (note.value?.id !== id || route.params.id !== id) return
    const changedCount = result.version_count !== versions.value.length
    note.value = { ...note.value, ...result }
    versionEditor.value?.close()
    rewriteOpen.value = illustrateToolsOpen.value = false
    illustrateHandoff.value = null
    obsidianResult.value = null
    exportError.value = ''
    if (activeTab.value !== 'mindmap') activeTab.value = hasEmbeddedVisionImages.value ? 'illustrated' : 'note'
    scrollToTop(true)
    if (changedCount) void library.load()
    if (message) {
      rewriteToast.value = message
      if (rewriteToastTimer) window.clearTimeout(rewriteToastTimer)
      rewriteToastTimer = window.setTimeout(() => { rewriteToast.value = '' }, 4500)
    }
  } catch (cause) {
    if (note.value?.id !== id) return
    const problem = cause instanceof Error ? cause.message : '版本更新失败，请重试。'
    if (versionEditor.value?.open) editError.value = problem
    else rewriteError.value = problem
  } finally {
    rewriting.value = false
  }
}

function switchVersion(version: string) {
  const item = note.value
  if (!item?.revision || version === item.active_version_id) return
  const revision = item.revision
  void changeVersion(() => api.activateNoteVersion(item.id, version, revision))
}

function runRewriteStyle() {
  const item = note.value
  const style = rewriteStyle.value
  const replace = replaceCurrent.value
  if (!item?.revision || !style || (replace && !item.active_version_id)) return
  const label = versionLabel(style)
  if (replace && !window.confirm(`确定重新生成「${label}」？当前版本的正文和手动修改将被覆盖，其他版本保留。`)) return
  const model = selectedRewriteModel.value
  void changeVersion(() => api.rewriteNoteStyle(item.id, {
    style, revision: item.revision,
    ...(replace ? { replace_version_id: item.active_version_id } : {}),
    ...(model ? { provider_id: model.providerId, model_name: model.modelName } : {}),
    ...(hasVisualAnalysis.value ? { include_visual: rewriteIncludeVisual.value } : {}),
  }), replace ? `已重新生成「${label}」。` : `已新增「${label}」，原有版本已保留。`)
}

function openEditor() {
  editDraft.value = markdown.value
  editRevision.value = note.value?.revision || ''
  editError.value = ''
  versionEditor.value?.showModal()
}

function saveEdit() {
  const item = note.value
  const version = item?.active_version_id
  if (!item || !version) return
  void changeVersion(() => api.saveNoteVersion(item.id, version, editRevision.value, editDraft.value), '已保存当前版本。')
}

function deleteVersion() {
  const item = note.value
  const version = item?.active_version_id
  const revision = item?.revision
  if (!item || !version || !revision || versions.value.length < 2) return
  if (!window.confirm(`确定删除「${versionLabel(item.style)}」？此操作无法撤销。其余版本、字幕和画面素材会保留。`)) return
  void changeVersion(() => api.deleteNoteVersion(item.id, version, revision), '已删除所选版本。')
}

function downloadFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function importToObsidian(withMindmap = false) {
  if (!note.value || !markdown.value || obsidianBusy.value || exporting.value) return
  if (note.value.id === 'demo') {
    exportError.value = '示例笔记仅供预览，请打开真实生成的笔记后再导入 Obsidian。'
    return
  }
  const { id, revision } = note.value
  obsidianBusy.value = true
  exportError.value = ''
  obsidianNeedsSetup.value = false
  if (exportMenu.value) exportMenu.value.open = false
  try {
    let mindmapSvg: string | undefined
    if (withMindmap) {
      const { exportMindmapSvg } = await import('@/utils/mindmapExport')
      mindmapSvg = await exportMindmapSvg(markdown.value, { title: displayTitle.value })
    }
    const res = await api.exportToObsidian({
      note_id: id, revision,
      ...(mindmapSvg ? { mindmap_svg: mindmapSvg } : {}),
    })
    obsidianResult.value = res
    if (res.auto_open && res.obsidian_uri) {
      void openObsidianUri(res.obsidian_uri)
    }
  } catch (cause) {
    const msg = cause instanceof Error ? cause.message : '导入 Obsidian 失败，请稍后重试。'
    exportError.value = msg
    if (msg.includes('仓库') || msg.includes('设置') || msg.includes('目录')) {
      obsidianNeedsSetup.value = true
    }
  } finally {
    obsidianBusy.value = false
  }
}

async function exportObsidianBundleZip() {
  if (!note.value || !markdown.value || exporting.value || obsidianBusy.value) return
  if (note.value.id === 'demo') {
    exportError.value = '示例笔记仅供预览，请打开真实笔记后再打包。'
    return
  }
  exporting.value = true
  exportError.value = ''
  if (exportMenu.value) exportMenu.value.open = false
  try {
    const { blob, filename } = await api.downloadObsidianBundle({ note_id: note.value.id, revision: note.value.revision })
    downloadFile(blob, filename)
  } catch (cause) {
    exportError.value = cause instanceof Error ? cause.message : '打包 Obsidian 便携包失败，请重试。'
  } finally {
    exporting.value = false
  }
}

async function exportNote(format: 'markdown' | 'mindmap' | 'mindmap-png' | 'bundle') {
  if (!markdown.value || exporting.value) return
  const content = markdown.value
  const titleText = displayTitle.value
  const suffix = versions.value.length > 1 || (note.value?.active_version_id && note.value.active_version_id !== 'original')
    ? '-' + versionLabel(note.value?.style).replace(/[\\/:*?"<>|]/g, '_') : ''
  const filename = (titleText.replace(/[\\/:*?"<>|]/g, '_').slice(0, 110) || '学习笔记') + suffix
  exporting.value = true
  exportError.value = ''
  if (exportMenu.value) exportMenu.value.open = false
  try {
    if (format === 'markdown') {
      downloadFile(new Blob([content], { type: 'text/markdown;charset=utf-8' }), `${filename}.md`)
      return
    }
    const { exportMindmapPng, exportMindmapSvg } = await import('@/utils/mindmapExport')
    if (format === 'mindmap-png') {
      const pngBlob = await exportMindmapPng(content, { title: titleText })
      downloadFile(pngBlob, `${filename}-思维导图.png`)
      return
    }
    const svg = await exportMindmapSvg(content, { title: titleText })
    if (format === 'mindmap') {
      downloadFile(new Blob([svg], { type: 'image/svg+xml;charset=utf-8' }), `${filename}-思维导图.svg`)
    } else {
      const { zipSync, strToU8 } = await import('fflate')
      const zip = zipSync({ [`${filename}.md`]: strToU8(content), [`${filename}-思维导图.svg`]: strToU8(svg) })
      downloadFile(new Blob([new Uint8Array(zip).buffer], { type: 'application/zip' }), `${filename}-笔记与思维导图.zip`)
    }
  } catch (cause) {
    exportError.value = cause instanceof Error ? cause.message : '导出失败，请重试。'
  } finally {
    exporting.value = false
  }
}

async function deleteNote() {
  if (!note.value || !window.confirm(`确定删除整篇笔记和对应任务吗？全部 ${versions.value.length || 1} 个版本、转写和任务缓存会一并删除，原始音视频会保留。此操作无法撤销。`)) return
  try {
    await library.deleteTasks([note.value.id])
    router.push('/library')
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

function jumpToSource(source: ApiChatSource) {
  if (source.source_type === 'markdown') {
    activeTab.value = hasEmbeddedVisionImages.value ? 'illustrated' : 'note'
    return
  }
  if (source.source_type === 'vision') {
    activeTab.value = 'illustrated'
    return
  }
  if (source.start_time == null) return
  activeTab.value = 'organized'
  nextTick(() => {
    const nodes = Array.from(document.querySelectorAll<HTMLElement>('[data-org-start]'))
    const target = nodes.filter(node => Number(node.dataset.orgStart) <= source.start_time!).pop() || nodes[0]
    if (!target) return
    target.scrollIntoView({ behavior: 'smooth', block: 'center' })
    target.classList.add('ring-2', 'ring-accent/30')
    window.setTimeout(() => target.classList.remove('ring-2', 'ring-accent/30'), 1600)
  })
}

async function loadNote() {
  const keepFlow = preserveReadingFlowOnce
  preserveReadingFlowOnce = false
  const previousTab = activeTab.value
  const previousFocused = focused.value

  scrollToTop(true)
  if (!keepFlow) {
    focused.value = false
  }
  outlineOpen.value = false
  if (episodeMenu.value) episodeMenu.value.open = false
  loading.value = true
  error.value = ''
  rewriteOpen.value = false
  rewriteError.value = ''
  rewriteToast.value = ''
  exportError.value = ''
  obsidianResult.value = null
  obsidianNeedsSetup.value = false
  illustrateToolsOpen.value = false
  illustrateError.value = ''
  illustrateHandoff.value = null
  preparedManifest.value = null
  preparedError.value = ''
  visualResults.value = {}
  visualRunningMessage.value = ''
  clearVisualPoll()
  // 边跑边看时静默刷新笔记库列表，确保刚生成完的下一集立即出现在可读导航里
  if (library.loaded && !library.loading) {
    void library.load()
  }
  try {
    note.value = await api.getNote(String(route.params.id))
    if (versions.value.some(v => v.style && !builtinStyles.value.some(item => item.value === v.style))) {
      void loadRewriteMeta()
    }
    route.meta.crumb = `笔记库 / ${note.value.title}`
    const hasVisionImgs = /!\[[^\]]*\]\(\s*\/media\/vision\//i.test(note.value.markdown || '')
    if (keepFlow) {
      // 保持连续阅读心流：保留之前的标签页，若之前在图文页但新笔记无配图则平滑回退到文字笔记
      if (previousTab === 'illustrated' && !hasVisionImgs) {
        activeTab.value = 'note'
      } else {
        activeTab.value = previousTab
      }
      if (previousFocused && reading.value) {
        focused.value = true
      }
    } else if (!route.params.tab) {
      activeTab.value = hasVisionImgs ? 'illustrated' : 'note'
    } else if (activeTab.value === 'illustrated' && !hasVisionImgs) {
      activeTab.value = 'note'
    }
    if (note.value.id && note.value.id !== 'demo') {
      if ((note.value.status || '').toUpperCase() === 'PREPARED') {
        void loadPreparedManifest(note.value.id)
      } else {
        void checkVisualAnalysisExists(note.value.id)
      }
    }
  } catch (e) {
    if (String(route.params.id) === 'demo') {
      note.value = {
        id: 'demo',
        video_id: 'BV1xx411c7mD',
        platform: 'bilibili',
        title: mockNote.title,
        duration: 2538,
        cover_url: null,
        group_id: null,
        status: 'SUCCESS',
        created_at: null,
        updated_at: null,
        markdown: mockNote.markdown,
        transcript: { segments: [] },
      }
    } else {
      error.value = e instanceof Error ? e.message : String(e)
    }
  } finally {
    loading.value = false
  }
}

async function reloadNoteSilently() {
  try {
    const fresh = await api.getNote(String(route.params.id))
    note.value = fresh
    route.meta.crumb = `笔记库 / ${fresh.title}`
  } catch {
    // 已通过返回正文即时更新，静默忽略二次同步失败
  }
}

watch(() => isPrepared.value && note.value?.id, (id, _, onCleanup) => {
  if (!id) return
  const timer = window.setInterval(async () => {
    if (document.hidden || loading.value) return
    const state = await api.taskStatus(id).catch(() => null)
    if (state?.status === 'SUCCESS' && route.params.id === id && isPrepared.value) {
      await loadNote()
      void library.load()
    }
  }, 5000)
  onCleanup(() => window.clearInterval(timer))
})

const showVisualPicker = computed(() => activeTab.value === 'illustrated' && isCompletedNote.value &&
  note.value?.id !== 'demo' && (!hasEmbeddedVisionImages.value || illustrateToolsOpen.value))
watch(showVisualPicker, async visible => {
  if (!visible) return
  visualConfig.value = await api.getVisualConfig().catch(() => null)
  if (!visualConfig.value) illustrateError.value = '无法读取画面识别设置，请稍后重试。'
})

onMounted(loadNote)
onMounted(() => document.addEventListener('pointerdown', closeMenus))
onMounted(() => library.load())
onMounted(() => window.addEventListener('keydown', onWindowKeydown))
onUnmounted(() => {
  window.removeEventListener('keydown', onWindowKeydown)
  document.removeEventListener('pointerdown', closeMenus)
  clearVisualPoll()
  if (copiedAllTimer) window.clearTimeout(copiedAllTimer)
  if (rewriteToastTimer) window.clearTimeout(rewriteToastTimer)
  if (copiedAgentTimer) window.clearTimeout(copiedAgentTimer)
  if (copiedHandoffTimer) window.clearTimeout(copiedHandoffTimer)
})
watch(() => route.params.id, loadNote)
watch(() => route.params.tab, tab => {
  activeTab.value = normalizeTab(tab)
})
watch(activeTab, tab => {
  closeMenus()
  outlineDialog.value?.close()
  if (!reading.value) focused.value = false
  scrollToTop(true)
  nextTick(() => {
    const selected = viewport.value?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')
    const row = selected?.parentElement
    if (row && selected && row.scrollWidth > row.clientWidth) {
      row.scrollLeft = selected.offsetLeft - (row.clientWidth - selected.offsetWidth) / 2
    }
  })
  if (tab === 'illustrated') {
    void loadRewriteMeta()
  }
})
</script>

<template>
  <div
    ref="viewport" class="reader-viewport h-full overflow-y-auto"
    :class="{ 'is-focused': focused }"
  >
    <div class="reader-container">
      <div v-if="loading" class="reader-status" role="status">
        <LoaderCircle :size="18" class="animate-spin text-accent" /> 正在加载笔记…
      </div>
      <div v-else-if="error" class="reader-status" role="alert">
        <span>{{ error }}</span>
        <button type="button" class="text-accent hover:underline" @click="loadNote">重试</button>
        <RouterLink to="/library" class="text-accent hover:underline">返回笔记库</RouterLink>
      </div>

      <template v-else>
        <div class="reader-utils">
          <nav class="reader-path" aria-label="当前位置">
            <RouterLink to="/library" title="返回笔记库" aria-label="返回笔记库">
              <ArrowLeft :size="16" /> 笔记库
            </RouterLink>
            <ChevronRight :size="13" aria-hidden="true" />
            <details
              v-if="completedSiblingNotes.length > 0"
              ref="episodeMenu"
              name="reader-tools"
              class="reader-menu reader-episode-menu min-w-0"
              @toggle="onEpisodeMenuToggle"
            >
              <summary
                class="reader-episode-trigger"
                :title="`点击展开「${groupName}」可读分集选单`"
                :aria-label="`${groupName} 分集选单`"
              >
                <Folder :size="14" class="text-accent" />
                <span class="truncate">{{ groupName }}</span>
                <span v-if="currentSiblingIndex >= 0" class="reader-episode-pill tabular-nums">
                  {{ currentSiblingIndex + 1 }} / {{ completedSiblingNotes.length }}
                </span>
                <ChevronDown :size="13" />
              </summary>
              <div
                class="reader-episode-dropdown"
                aria-label="可读分集选单"
              >
                <div class="flex items-center justify-between gap-2 border-b border-line-soft px-3.5 py-2.5">
                  <span class="truncate text-xs font-semibold text-ink">
                    {{ note?.group_id ? groupName : '未分组笔记' }}（可读 {{ completedSiblingNotes.length }} 篇）
                  </span>
                  <RouterLink
                    :to="folderLibraryRoute"
                    class="shrink-0 text-[11.5px] font-medium text-accent hover:underline"
                    @click="episodeMenu && (episodeMenu.open = false)"
                  >
                    返回列表 →
                  </RouterLink>
                </div>
                <div v-if="completedSiblingNotes.length >= 12" class="border-b border-line-soft px-3 py-2">
                  <input
                    v-model.trim="episodeFilterQuery"
                    type="search"
                    placeholder="搜索分集标题或集数（如 85 / STM32）…"
                    aria-label="搜索分集"
                    class="h-7.5 w-full rounded-lg border border-line bg-paper px-2.5 text-xs text-ink outline-none focus:border-accent"
                  />
                </div>
                <ul ref="episodeListEl" class="max-h-[320px] divide-y divide-line-soft overflow-y-auto py-1">
                  <li v-if="!filteredSiblingEpisodes.length" class="px-3.5 py-4 text-center text-xs text-muted">
                    没有匹配的分集
                  </li>
                  <li v-for="{ ep, index } in filteredSiblingEpisodes" :key="ep.id">
                    <button
                      type="button"
                      :data-current-episode="ep.id === note?.id ? 'true' : undefined"
                      class="flex w-full items-center gap-2.5 px-3.5 py-2 text-left text-[12.5px] transition-colors"
                      :class="
                        ep.id === note?.id
                          ? 'bg-accent-soft/75 font-semibold text-accent'
                          : 'text-ink-2 hover:bg-surface-2/65 hover:text-ink'
                      "
                      @click="navigateToSiblingNote(ep.id)"
                    >
                      <span class="w-6 shrink-0 font-mono text-[11px] opacity-75 tabular-nums">
                        {{ String(index).padStart(2, '0') }}
                      </span>
                      <span class="min-w-0 flex-1 truncate" :title="ep.title">{{ ep.title }}</span>
                      <Check v-if="ep.id === note?.id" :size="13.5" class="shrink-0 text-accent" />
                      <span v-else-if="ep.duration && ep.duration !== '--:--'" class="shrink-0 font-mono text-[11px] text-faint tabular-nums">
                        {{ ep.duration }}
                      </span>
                    </button>
                  </li>
                </ul>
              </div>
            </details>
            <span v-else class="reader-folder"><Folder :size="14" /><span class="truncate">{{ groupName }}</span></span>
          </nav>
          <div class="note-actions reader-actions">
            <button
              v-if="isCompletedNote && note?.revision" type="button" class="reader-action" aria-label="笔记版本" title="笔记版本"
              :aria-expanded="rewriteOpen" :disabled="versionBusy" @click="toggleRewritePanel"
            >
              <Layers :size="15" /><span>笔记版本</span>
            </button>
            <button
              v-if="outlineProps.hasSource && !sourceUrl" class="reader-action" :class="{ 'source-shortcut': reading }"
              type="button" :aria-label="isImagePostNote ? '原链接' : '原视频'" :title="isImagePostNote ? '原链接' : '原视频'" @click="openOriginal"
            >
              <Link2 v-if="isImagePostNote" :size="15" /><PlaySquare v-else :size="15" />
              <span>{{ isImagePostNote ? '原链接' : '原视频' }}</span>
            </button>
            <button
              type="button" class="reader-action" :disabled="!markdown"
              title="复制笔记" :aria-label="copiedAll ? '已复制' : '复制笔记'" @click="copyFullMarkdown"
            >
              <Check v-if="copiedAll" :size="15" class="text-success" /><Copy v-else :size="15" />
              <span aria-live="polite">{{ copiedAll ? '已复制' : '复制' }}</span>
            </button>

            <button
              v-if="!isPrepared"
              type="button"
              class="reader-action"
              :disabled="!markdown || obsidianBusy || exporting"
              title="直接导入本机 Obsidian 仓库（自动附带关键帧配图与 YAML 文档属性）"
              aria-label="导入 Obsidian"
              @click="importToObsidian(false)"
            >
              <LoaderCircle v-if="obsidianBusy" :size="15" class="animate-spin text-accent" />
              <BookOpen v-else :size="15" class="text-accent" />
              <span>{{ obsidianBusy ? '导入中…' : '导入 Obsidian' }}</span>
            </button>

            <details ref="exportMenu" name="reader-tools" class="reader-menu">
              <summary
                class="reader-action reader-primary"
                :aria-disabled="exporting || !markdown"
                @click="(exporting || !markdown) && $event.preventDefault()"
              >
                <Share2 :size="14" /> {{ exporting ? '导出中…' : '导出' }} <ChevronDown :size="13" />
              </summary>
              <div class="absolute right-0 top-10 z-30 w-[258px] rounded-xl border border-line bg-surface p-1.5 shadow-lg" aria-label="导出格式">
                <button
                  type="button"
                  :disabled="exporting || obsidianBusy"
                  class="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-xs font-semibold text-accent hover:bg-accent-soft/60"
                  @click="importToObsidian(false)"
                >
                  <span>直连导入 Obsidian（含配图）</span>
                  <ArrowUpRight :size="13" />
                </button>
                <button
                  type="button"
                  :disabled="exporting || obsidianBusy"
                  class="block w-full rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2"
                  @click="importToObsidian(true)"
                >
                  导入 Obsidian（附带矢量导图）
                </button>
                <button
                  type="button"
                  :disabled="exporting || obsidianBusy"
                  class="block w-full rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2"
                  @click="exportObsidianBundleZip"
                >
                  Obsidian 便携包（含配图 .zip）
                </button>
                <div class="my-1 border-t border-line-soft" />
                <button type="button" :disabled="exporting" class="block w-full rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2" @click="exportNote('markdown')">Markdown（纯文本 .md）</button>
                <button type="button" :disabled="exporting" class="block w-full rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2" @click="exportNote('mindmap-png')">思维导图高清图片（.png）</button>
                <button type="button" :disabled="exporting" class="block w-full rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2" @click="exportNote('mindmap')">思维导图矢量文件（.svg）</button>
                <button type="button" :disabled="exporting" class="block w-full rounded-lg px-3 py-2 text-left text-xs font-medium text-accent hover:bg-accent-soft/60" @click="exportNote('bundle')">Markdown ＋ 思维导图（.zip）</button>
                <div class="my-1 border-t border-line-soft" />
                <button type="button" :disabled="exporting" class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2" @click="printNotePdf">
                  <Printer :size="13" class="text-muted" /> 导出 PDF / 打印
                </button>
              </div>
            </details>

            <details name="reader-tools" class="reader-menu">
              <summary
                class="reader-action reader-overflow"
                aria-label="更多操作"
                title="更多操作 · 图文工具与任务"
              >
                <MoreHorizontal :size="15" />
              </summary>
              <div class="absolute right-0 top-10 z-30 w-[180px] rounded-xl border border-line bg-surface p-1.5 shadow-lg">
                <template v-if="activeTab === 'illustrated' && isCompletedNote && note?.id !== 'demo'">
                  <div class="reader-pref-label mx-2 mt-1">图文工具</div>
                  <button type="button" class="reader-pref-action" @click="showIllustrationTools(false)">
                    <RefreshCw :size="14" />{{ illustrateToolsOpen ? '收起重配面板' : '重配图文' }}
                  </button>
                  <button type="button" class="reader-pref-action" @click="showIllustrationTools(true)">
                    <Wand2 :size="14" />抽帧精修
                  </button>
                  <div class="my-1 border-t border-line-soft" />
                </template>
                <button
                  type="button"
                  class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs text-ink-2 hover:bg-surface-2"
                  @click="router.push(`/tasks/${note?.id}`)"
                >
                  <RotateCcw :size="13" /> 重新生成任务
                </button>
                <button
                  type="button"
                  class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-xs text-red-600 hover:bg-red-50 dark:hover:bg-red-950/30"
                  @click="deleteNote"
                >
                  <Trash2 :size="13" /> {{ versions.length > 1 ? '删除整篇及所有版本' : '删除这篇笔记' }}
                </button>
              </div>
            </details>
          </div>
        </div>

        <section v-if="note?.revision && (rewriteOpen || versions.length > 1)" class="version-bar" aria-label="笔记版本">
          <div class="version-switch" role="group" aria-label="切换已保存版本">
            <button
              v-for="v in versions" :key="v.id" type="button" :aria-pressed="v.id === note.active_version_id"
              :disabled="versionBusy" :title="versionLabel(v.style)" @click="switchVersion(v.id)"
            >
              <Check v-if="v.id === note.active_version_id" :size="14" />
              <span class="truncate">{{ versionLabel(v.style) }}</span>
            </button>
            <button v-if="availableStyles.length && (!rewriteOpen || replaceCurrent)" type="button" class="new-version"
              :disabled="versionBusy" @click="openVersionPanel()">
              <Plus :size="14" />新增风格
            </button>
          </div>
          <div class="version-actions">
            <button type="button" :disabled="versionBusy" title="编辑当前版本" @click="openEditor">
              <Pencil :size="14" />编辑
            </button>
            <button v-if="note.style" type="button" :disabled="versionBusy" title="重新生成当前版本" @click="openVersionPanel(true)">
              <RefreshCw :size="14" />重新生成
            </button>
            <button v-if="versions.length > 1" type="button" class="remove-version" :disabled="versionBusy"
              aria-label="删除当前版本" title="仅删除当前版本" @click="deleteVersion"><Trash2 :size="15" /></button>
          </div>
        </section>

        <dialog ref="versionEditor" class="version-editor" aria-labelledby="version-edit-title"
          @cancel="rewriting && $event.preventDefault()">
          <form class="flex h-full flex-col gap-3" @submit.prevent="saveEdit">
            <h2 id="version-edit-title" class="font-semibold text-ink">编辑「{{ versionLabel(note?.style) }}」</h2>
            <textarea v-model="editDraft" aria-label="当前版本 Markdown 正文" :disabled="rewriting" spellcheck="false" />
            <p v-if="editError" role="alert" class="text-xs text-red-600">{{ editError }}</p>
            <div class="flex items-center justify-end gap-2">
              <span class="mr-auto text-xs text-muted">仅修改当前版本</span>
              <button type="button" class="reader-action" :disabled="rewriting" @click="versionEditor?.close()">取消</button>
              <button type="submit" class="reader-action reader-primary" :disabled="rewriting || !editDraft.trim() || editDraft === markdown">
                {{ rewriting ? '保存中…' : '保存修改' }}
              </button>
            </div>
          </form>
        </dialog>

        <section
          v-if="rewriteOpen"
          class="note-rewrite-panel mt-2 rounded-xl border border-line bg-paper p-4"
          :aria-label="replaceCurrent ? '重新生成当前版本' : '新增风格'"
        >
          <div class="flex flex-wrap items-center gap-3">
            <div class="flex items-center gap-2 text-[12.5px] font-medium text-ink">
              <Wand2 :size="14" class="text-accent" />
              <span>{{ replaceCurrent ? '重新生成「' + versionLabel(note?.style) + '」' : '新增风格' }}</span>
            </div>
            <select
              v-if="!replaceCurrent" v-model="rewriteStyle"
              aria-label="新增风格" :disabled="rewriting"
              class="h-9 min-w-[190px] flex-1 rounded-lg border border-line bg-surface px-3 text-[12.5px] font-medium text-ink outline-none focus:border-accent sm:max-w-[260px]"
            >
              <option v-for="item in availableStyles" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
              <option v-if="!availableStyles.length" value="">所有风格均已生成</option>
            </select>

            <label class="flex items-center gap-2 text-[12px] text-muted">
              <span class="shrink-0">生成模型</span>
              <select
                v-model="rewriteModelKey"
                aria-label="生成模型"
                :disabled="rewriting || rewriteModelsLoading || !rewriteModelGroups.length"
                class="h-9 min-w-[180px] max-w-[260px] rounded-lg border border-line bg-surface px-2.5 text-[12px] font-medium text-ink outline-none focus:border-accent"
              >
                <option v-if="!rewriteModelGroups.length" value="">
                  {{ rewriteModelsLoading ? '读取模型中…' : '默认模型' }}
                </option>
                <optgroup v-for="group in rewriteModelGroups" :key="group.provider.id" :label="group.provider.name">
                  <option v-for="item in group.models" :key="item.value" :value="item.value">
                    {{ item.label }}
                  </option>
                </optgroup>
              </select>
            </label>

            <label
              v-if="hasVisualAnalysis"
              class="inline-flex cursor-pointer items-center gap-2 text-[12px] text-ink-2 select-none"
            >
              <input
                v-model="rewriteIncludeVisual"
                type="checkbox"
                :disabled="rewriting"
                class="h-3.5 w-3.5 accent-[var(--color-accent)]"
              />
              <span>保留并融入已有画面识别</span>
            </label>

            <div class="ml-auto flex items-center gap-2">
              <button
                type="button"
                class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-[12.5px] font-medium text-white disabled:opacity-55"
                :disabled="versionBusy || !rewriteStyle || rewriteModelsLoading"
                @click="runRewriteStyle"
              >
                <LoaderCircle v-if="rewriting" :size="13" class="animate-spin" />
                <Wand2 v-else :size="13" />
                {{ rewriting ? '生成中…' : replaceCurrent ? '重新生成当前版本' : '生成新版本' }}
              </button>
              <button
                type="button"
                class="flex h-9 w-9 items-center justify-center rounded-lg border border-line bg-surface text-muted hover:bg-surface-2 hover:text-ink disabled:opacity-50"
                aria-label="关闭版本面板"
                :disabled="rewriting"
                @click="rewriteOpen = false"
              >
                <X :size="14" />
              </button>
            </div>
          </div>
          <p class="mt-2 text-xs leading-5 text-muted">
            <strong :class="replaceCurrent ? 'text-red-600' : 'text-accent'">
              {{ replaceCurrent ? '将覆盖当前版本的正文和手动修改。' : '保留已有版本，可随时切换。' }}
            </strong>
            {{ selectedRewriteStyleInfo.description }}
          </p>
        </section>
        <p v-if="rewriteError" class="mt-2 text-xs text-red-600" role="alert">{{ rewriteError }}</p>

        <div
          v-if="rewriteToast"
          class="note-toast mt-3 flex items-center gap-2 rounded-lg border border-success/25 bg-success/10 px-3.5 py-2.5 text-xs text-success"
          role="status"
        >
          <Check :size="14" class="shrink-0" />
          <span class="flex-1">{{ rewriteToast }}</span>
          <button type="button" class="text-muted hover:text-ink" aria-label="关闭提示" @click="rewriteToast = ''">
            <X :size="13" />
          </button>
        </div>

        <div
          v-if="obsidianResult"
          class="note-toast mt-3 flex flex-wrap items-center gap-2.5 rounded-xl border border-[#14533C]/25 bg-[#14533C]/8 px-3.5 py-2.5 text-xs text-[#14533C] dark:border-emerald-500/30 dark:bg-emerald-950/35 dark:text-emerald-300"
          role="status"
        >
          <Check :size="14" class="shrink-0" />
          <span class="min-w-[180px] flex-1">
            已导入 Obsidian「<strong>{{ obsidianResult.vault_name }}</strong>」：<code class="font-mono text-[11.5px]">{{ obsidianResult.first_relative_path }}</code>
            <template v-if="obsidianResult.image_count > 0">（已同步 {{ obsidianResult.image_count }} 个配图附件）</template>
          </span>
          <button
            v-if="obsidianResult.obsidian_uri"
            type="button"
            class="inline-flex items-center gap-1 rounded-md bg-[#14533C] px-2.5 py-1 text-[11.5px] font-semibold text-white hover:opacity-90 dark:bg-emerald-600"
            @click="openObsidianUri(obsidianResult.obsidian_uri)"
          >
            <span>在 Obsidian 中打开</span>
            <ArrowUpRight :size="12" />
          </button>
          <RouterLink
            to="/settings?tab=obsidian"
            class="underline hover:opacity-80"
          >
            仓库设置
          </RouterLink>
          <button type="button" class="text-muted hover:text-ink" aria-label="关闭提示" @click="obsidianResult = null">
            <X :size="13" />
          </button>
        </div>

        <div v-if="exportError" class="mt-3 flex flex-wrap items-center gap-2 text-xs text-red-600" role="alert">
          <span>{{ exportError }}</span>
          <RouterLink
            v-if="obsidianNeedsSetup"
            to="/settings?tab=obsidian"
            class="font-semibold text-accent underline"
          >
            前往「设置 → Obsidian」选择仓库 →
          </RouterLink>
        </div>

        <div class="reader-layout" :class="{ 'has-outline': reading && !focused }">
          <aside v-if="reading && !focused" class="reader-aside">
            <ReadingOutline v-bind="outlineProps" @jump="goToSection" @top="goToSection()" @open-source="openOriginal" />
          </aside>
          <div class="reader-sheet note-paper atelier-note-paper">
            <header class="reader-title" :class="{ 'with-art': displayTitle.length <= 16, 'short-title': displayTitle.length <= 9 }">
              <h1 :title="note?.title">{{ displayTitle }}</h1>
              <div class="reader-meta">
                <a
                  v-if="sourceUrl" class="reader-source" :href="sourceUrl" :title="sourceUrl"
                  target="_blank" rel="noopener noreferrer" :aria-label="platformLabel + '，打开原视频'"
                >
                  <PlatformBadge :platform="note?.platform" :label="platformLabel" />
                  <ArrowUpRight :size="13" />
                </a>
                <PlatformBadge v-else :platform="note?.platform" :label="platformLabel" />
                <span v-if="author" class="reader-author"><UserRound :size="13.5" /><span class="truncate">{{ author }}</span></span>
                <span v-if="duration !== '--:--'"><Clock3 :size="13.5" />{{ duration }}</span>
                <span v-if="createdAt"><CalendarDays :size="13.5" />{{ createdAt }}</span>
                <button
                  v-if="sourceUrl" type="button" class="reader-copy-source" :data-source-copy="sourceUrl"
                  title="复制原视频链接" aria-live="polite" @click="handleArticleCodeCopy"
                >
                  <Link2 :size="15" /><Check :size="15" /><span>复制链接</span>
                </button>
                <span v-if="isPrepared" class="text-accent">等待写入正文</span>
              </div>
            </header>
            <div class="reader-toolbar">
              <button
                v-if="reading" type="button" class="reader-icon mobile-outline-trigger"
                aria-label="打开目录" title="打开目录" @click="openOutline"
              ><ListTree :size="18" /></button>
              <div class="reader-tabs" role="tablist" aria-label="笔记视图">
                <button
                  v-for="(tab, index) in tabs" :id="'note-view-' + tab.key" :key="tab.key"
                  type="button" role="tab" :aria-label="tab.label" aria-controls="note-panel"
                  :tabindex="activeTab === tab.key ? 0 : -1"
                  :aria-selected="activeTab === tab.key"
                  @keydown="handleTabKey($event, index)" @click="activeTab = tab.key"
                >
                  <component :is="tab.icon" :size="16" :stroke-width="1.85" />
                  <span class="reader-tab-name">{{ tab.label }}</span>
                  <span class="reader-tab-short" aria-hidden="true">{{ tab.short }}</span>
                  <span v-if="tab.count" class="reader-count" :title="tab.count + ' 张配图'">{{ tab.count }}</span>
                </button>
              </div>
              <div v-if="reading" class="reader-settings">
                <details name="reader-tools" class="reader-menu">
                  <summary class="reader-icon" title="阅读设置" aria-label="阅读设置"><Type :size="17" /></summary>
                  <div class="reader-popover">
                    <div class="reader-pref-label">正文字号</div>
                    <div class="reader-sizes" role="group" aria-label="正文字号">
                      <button
                        v-for="(size, i) in ['15', '16.5', '18']" :key="size"
                        type="button" :aria-pressed="articleFontSize === size"
                        :style="{ fontSize: size + 'px' }" @click="applyArticleFontSize(size)"
                      >{{ ['小', '标准', '大'][i] }}</button>
                    </div>
                  </div>
                </details>
                <button
                  type="button" class="reader-icon focus-trigger" :aria-pressed="focused"
                  :aria-label="focused ? '退出专注阅读' : '专注阅读'" :title="focused ? '退出专注阅读 (Esc)' : '专注阅读'"
                  @click="toggleFocus"
                >
                  <Minimize2 v-if="focused" :size="17" /><Expand v-else :size="17" />
                </button>
              </div>
              <div v-if="reading" class="reader-progress-line" aria-hidden="true" :style="{ transform: 'scaleX(' + readingProgress / 100 + ')' }" />
            </div>
            <div id="note-panel" role="tabpanel" :aria-labelledby="'note-view-' + activeTab" tabindex="0" class="reader-content">
              <div v-if="activeTab === 'note'">
                <template v-if="isPrepared && !markdown.trim()">
                  <section class="note-prepared-card min-w-0 flex-1 space-y-5 pb-12" aria-label="素材已就绪">
                    <div class="rounded-xl border border-accent/25 bg-paper p-6">
                      <div class="flex flex-wrap items-start justify-between gap-4">
                        <div class="min-w-0 flex-1">
                          <span class="inline-flex items-center gap-1.5 rounded-full border border-accent/30 bg-accent-soft px-2.5 py-0.5 text-[11px] font-semibold text-accent">
                            <Sparkles :size="12" /> 素材已就绪
                          </span>
                          <h2 class="mt-2.5 text-[20px] font-semibold leading-snug text-ink">
                            等待写入笔记
                          </h2>
                          <p class="mt-1.5 text-[13px] leading-6 text-muted">
                            在对话中发起的任务会继续整理，写入后本页会自动更新。如果原对话已中断，可复制接续指令，在新对话中继续。
                          </p>
                        </div>
                        <div class="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-[12.5px] font-medium text-white"
                            @click="copyPreparedAgentPrompt"
                          >
                            <Check v-if="copiedAgentPrompt" :size="14" />
                            <Copy v-else :size="14" />
                            {{ copiedAgentPrompt ? '已复制指令' : '复制接续指令' }}
                          </button>
                          <button
                            type="button"
                            class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-surface px-3 text-[12.5px] text-ink-2 hover:border-accent/40 hover:bg-surface-2"
                            @click="loadNote"
                          >
                            <RefreshCw :size="13" /> 刷新状态
                          </button>
                        </div>
                      </div>

                      <div class="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
                        <div class="rounded-lg border border-line bg-surface px-3.5 py-2.5">
                          <span class="block text-[11px] text-faint">转写原话</span>
                          <strong class="mt-1 block text-[17px] font-semibold text-ink tabular-nums">
                            {{ preparedSegmentCount }} <small class="text-[11px] font-normal text-muted">段</small>
                          </strong>
                        </div>
                        <div class="rounded-lg border border-line bg-surface px-3.5 py-2.5">
                          <span class="block text-[11px] text-faint">高清关键帧</span>
                          <strong class="mt-1 block text-[17px] font-semibold text-ink tabular-nums">
                            {{ preparedFramesCount }} <small class="text-[11px] font-normal text-muted">张</small>
                          </strong>
                        </div>
                        <div class="rounded-lg border border-line bg-surface px-3.5 py-2.5">
                          <span class="block text-[11px] text-faint">2×2 关键帧拼图</span>
                          <strong class="mt-1 block text-[17px] font-semibold text-ink tabular-nums">
                            {{ preparedSheets.length }} <small class="text-[11px] font-normal text-muted">张</small>
                          </strong>
                        </div>
                        <div class="rounded-lg border border-line bg-surface px-3.5 py-2.5">
                          <span class="block text-[11px] text-faint">预设风格 / 任务 ID</span>
                          <strong class="mt-1 block truncate font-mono text-[12.5px] font-medium text-ink" :title="note?.id">
                            {{ preparedManifest?.style || 'detailed' }}
                          </strong>
                          <span class="block truncate font-mono text-[10.5px] text-faint">{{ note?.id }}</span>
                        </div>
                      </div>

                      <p v-if="preparedLoading" class="mt-4 flex items-center gap-2 text-xs text-muted" role="status">
                        <LoaderCircle :size="13" class="animate-spin text-accent" /> 正在读取素材清单与关键帧拼图…
                      </p>
                      <p v-else-if="preparedError" class="mt-4 text-xs text-red-600" role="alert">
                        {{ preparedError }}
                        <button type="button" class="ml-1.5 underline" @click="note && loadPreparedManifest(note.id)">重试</button>
                      </p>

                      <div v-if="preparedSheets.length" class="mt-5">
                        <div class="mb-2.5 flex items-center justify-between">
                          <h3 class="text-[13px] font-semibold text-ink">2×2 高清关键帧拼图预览</h3>
                          <span class="text-[11.5px] text-faint">点击任意拼图放大查看</span>
                        </div>
                        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                          <button
                            v-for="(sheet, idx) in preparedSheets"
                            :key="sheet.url || idx"
                            type="button"
                            class="group overflow-hidden rounded-xl border border-line bg-surface text-left transition-all hover:border-accent/55 hover:shadow-sm"
                            @click="openLightbox(sheet.url, sheetCaption(sheet, idx))"
                          >
                            <div class="relative aspect-video overflow-hidden bg-surface-2">
                              <img
                                :src="sheet.url"
                                :alt="sheetCaption(sheet, idx)"
                                loading="lazy"
                                class="h-full w-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                              />
                              <span class="absolute bottom-2 right-2 inline-flex h-6 w-6 items-center justify-center rounded-full bg-black/60 text-white opacity-0 transition-opacity group-hover:opacity-100">
                                <ZoomIn :size="13" />
                              </span>
                            </div>
                            <div class="flex items-center justify-between gap-2 px-3 py-2 text-[11.5px]">
                              <span class="font-medium text-ink-2">拼图 #{{ idx + 1 }}</span>
                              <span v-if="sheet.timestamps?.length" class="truncate font-mono text-[10.5px] text-faint">
                                {{ sheet.timestamps.slice(0, 4).join(' · ') }}
                              </span>
                            </div>
                          </button>
                        </div>
                      </div>

                      <div v-else-if="preparedFramesPreview.length" class="mt-5">
                        <div class="mb-2.5 flex items-center justify-between">
                          <h3 class="text-[13px] font-semibold text-ink">已抽取关键帧预览</h3>
                          <span class="text-[11.5px] text-faint">点击放大查看</span>
                        </div>
                        <div class="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                          <button
                            v-for="frame in preparedFramesPreview"
                            :key="frame.id"
                            type="button"
                            class="group overflow-hidden rounded-lg border border-line bg-surface text-left hover:border-accent/55"
                            @click="openLightbox(frame.url, `关键帧 ${frame.timestamp_label}`)"
                          >
                            <img :src="frame.url" :alt="frame.timestamp_label" loading="lazy" class="aspect-video w-full object-cover" />
                            <span class="block px-2 py-1 font-mono text-[10.5px] text-faint">{{ frame.timestamp_label }}</span>
                          </button>
                        </div>
                      </div>
                    </div>

                    <details class="rounded-xl border border-line bg-surface px-5 py-3.5">
                      <summary class="cursor-pointer list-none text-[13px] font-medium text-ink-2 select-none [&::-webkit-details-marker]:hidden">
                        或者改用后台自动模型直接生成笔记 ›
                      </summary>
                      <RetryTaskForm
                        v-if="note && note.id !== 'demo'"
                        :task-id="note.id"
                        @queued="library.load(); router.push(`/tasks/${note.id}`)"
                      />
                    </details>
                  </section>
                </template>
                <template v-else>
                  <div
                    v-if="visualRunningMessage && !hasEmbeddedVisionImages"
                    class="mb-6 flex items-center gap-2.5 rounded-xl border border-accent/25 bg-accent-soft/55 px-4 py-3 text-[12.5px] text-ink"
                    role="status"
                  >
                    <LoaderCircle :size="14" class="shrink-0 animate-spin text-accent" />
                    <span>{{ visualRunningMessage }}</span>
                  </div>
                  <article v-if="plainMarkdown" ref="article" class="article-body" v-html="readingContent.html" @click="handleArticleClick" />
                  <div v-else class="reader-status">这篇笔记还没有正文</div>
                </template>
              </div>

              <!-- 图文正文与配图工具 -->
              <div v-else-if="activeTab === 'illustrated'">
                <section v-if="showVisualPicker" class="mx-auto mb-4 max-w-[780px] rounded-2xl border border-line bg-paper p-4">
                  <VisualModePicker
                    label="已有笔记识别方式"
                    :config="visualConfig"
                    :model-name="visualConfig?.model || visualConfig?.model_name"
                    :cached-result="cachedVisual"
                    :disabled="illustratingAuto || illustratingPrepare || mergingLegacyVisual || Boolean(visualRunningMessage)"
                  />
                  <p v-if="visualConfig && !cachedVisual && !visualConfig.mode_ready?.keyframes" class="mt-2 text-xs text-warning">
                    请先<RouterLink to="/settings?tab=visual" class="underline">配置画面识别</RouterLink>。
                  </p>
                </section>
                <template v-if="isPrepared && !markdown.trim()">
                  <section class="note-prepared-card space-y-5 pb-12" aria-label="笔记素材">
                    <div class="rounded-2xl border border-accent/25 bg-paper p-6">
                      <div class="flex flex-wrap items-start justify-between gap-4">
                        <div class="min-w-0 flex-1">
                          <span class="inline-flex items-center gap-1.5 rounded-full border border-accent/30 bg-accent-soft px-2.5 py-0.5 text-[11px] font-semibold text-accent">
                            <Sparkles :size="12" /> 素材已就绪
                          </span>
                          <h2 class="mt-2.5 font-serif text-[20px] font-semibold leading-snug text-ink">
                            等待写入图文笔记
                          </h2>
                          <p class="mt-1.5 text-[13px] leading-6 text-muted">
                            写入后本页会自动更新。如果对话已中断，可复制接续指令，在新对话中继续。
                          </p>
                        </div>
                        <div class="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-[12.5px] font-medium text-white"
                            @click="copyPreparedAgentPrompt"
                          >
                            <Check v-if="copiedAgentPrompt" :size="14" />
                            <Copy v-else :size="14" />
                            {{ copiedAgentPrompt ? '已复制指令' : '复制接续指令' }}
                          </button>
                          <button
                            type="button"
                            class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-surface px-3 text-[12.5px] text-ink-2 hover:border-accent/40 hover:bg-surface-2"
                            @click="loadNote"
                          >
                            <RefreshCw :size="13" /> 刷新
                          </button>
                        </div>
                      </div>

                      <div v-if="preparedSheets.length" class="mt-5 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                        <button
                          v-for="(sheet, idx) in preparedSheets"
                          :key="sheet.url || idx"
                          type="button"
                          class="group overflow-hidden rounded-xl border border-line bg-surface text-left transition-all hover:border-accent/55 hover:shadow-sm"
                          @click="openLightbox(sheet.url, sheetCaption(sheet, idx))"
                        >
                          <div class="relative aspect-video overflow-hidden bg-surface-2">
                            <img
                              :src="sheet.url"
                              :alt="sheetCaption(sheet, idx)"
                              loading="lazy"
                              class="h-full w-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                            />
                            <span class="absolute bottom-2 right-2 inline-flex h-6 w-6 items-center justify-center rounded-full bg-black/60 text-white opacity-0 transition-opacity group-hover:opacity-100">
                              <ZoomIn :size="13" />
                            </span>
                          </div>
                          <div class="flex items-center justify-between gap-2 px-3 py-2 text-[11.5px]">
                            <span class="font-medium text-ink-2">拼图 #{{ idx + 1 }}</span>
                            <span v-if="sheet.timestamps?.length" class="truncate font-mono text-[10.5px] text-faint">
                              {{ sheet.timestamps.slice(0, 4).join(' · ') }}
                            </span>
                          </div>
                        </button>
                      </div>
                    </div>
                  </section>
                </template>

                <template v-else-if="hasEmbeddedVisionImages">
                  <section
                    v-if="illustrateToolsOpen"
                    class="note-illustrate-panel mb-7 rounded-2xl border border-line bg-paper p-5"
                    aria-label="重新生成或精修图文笔记"
                  >
                    <div class="flex flex-wrap items-center gap-2.5">
                      <label v-if="rewriteModelGroups.length" class="flex items-center gap-2 text-[12px] text-muted">
                        <span class="shrink-0">配图模型</span>
                        <select
                          v-model="rewriteModelKey"
                          aria-label="配图模型"
                          :disabled="illustratingAuto || illustratingPrepare || rewriteModelsLoading"
                          class="h-9 min-w-[170px] max-w-[240px] rounded-lg border border-line bg-surface px-2.5 text-[12px] font-medium text-ink outline-none focus:border-accent"
                        >
                          <optgroup v-for="group in rewriteModelGroups" :key="group.provider.id" :label="group.provider.name">
                            <option v-for="item in group.models" :key="item.value" :value="item.value">
                              {{ item.label }}
                            </option>
                          </optgroup>
                        </select>
                      </label>

                      <button
                        type="button"
                        class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-[12.5px] font-medium text-white disabled:opacity-55"
                        :disabled="illustratingAuto || illustratingPrepare || !illustrateReady || Boolean(visualRunningMessage)"
                        @click="runAutoIllustrate"
                      >
                        <LoaderCircle v-if="illustratingAuto" :size="13" class="animate-spin" />
                        <Sparkles v-else :size="13" />
                        {{ illustratingAuto ? '正在重新生成图文…' : '一键重新生成图文笔记' }}
                      </button>

                      <button
                        type="button"
                        class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-accent/35 bg-accent-soft px-3.5 text-[12.5px] font-medium text-accent hover:border-accent disabled:opacity-55"
                        :disabled="illustratingAuto || illustratingPrepare"
                        @click="runPrepareIllustrateHandoff"
                      >
                        <LoaderCircle v-if="illustratingPrepare" :size="13" class="animate-spin" />
                        <ImagePlus v-else :size="13" />
                        {{ illustratingPrepare ? '正在本地抽帧…' : '提取画面供对话精修' }}
                      </button>
                    </div>

                    <p v-if="illustrateError" class="mt-2.5 text-xs text-red-600" role="alert">{{ illustrateError }}</p>

                    <div
                      v-if="illustrateHandoff"
                      class="mt-4 space-y-3 rounded-xl border border-accent/25 bg-surface p-4"
                      role="status"
                    >
                      <div class="flex flex-wrap items-center justify-between gap-2">
                        <div class="text-[12.5px] text-ink">
                          <strong class="font-semibold text-accent">本地抽帧已就绪</strong>
                          <span class="ml-2 text-muted">
                            已生成 {{ illustrateHandoff.sheetCount }} 张 2×2 拼图 · {{ illustrateHandoff.frameCount }} 张高清原帧
                          </span>
                        </div>
                        <button
                          type="button"
                          class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-accent px-3 text-[12px] font-medium text-white"
                          @click="copyHandoffPrompt"
                        >
                          <Check v-if="copiedHandoffPrompt" :size="13" />
                          <Copy v-else :size="13" />
                          {{ copiedHandoffPrompt ? '已复制指令' : '复制精修指令' }}
                        </button>
                      </div>
                      <div v-if="illustrateHandoff.sheets.length" class="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                        <button
                          v-for="(sheet, idx) in illustrateHandoff.sheets"
                          :key="sheet.url || idx"
                          type="button"
                          class="group relative overflow-hidden rounded-lg border border-line bg-surface-2 text-left transition-colors hover:border-accent"
                          @click="openLightbox(sheet.url, sheetCaption(sheet, idx))"
                        >
                          <img
                            :src="sheet.url"
                            :alt="sheetCaption(sheet, idx)"
                            loading="lazy"
                            class="aspect-video w-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                          />
                          <span class="block truncate px-2 py-1 text-[11px] text-muted">拼图 #{{ idx + 1 }}</span>
                        </button>
                      </div>
                    </div>
                  </section>

                  <article ref="article" class="article-body" v-html="readingContent.html" @click="handleArticleClick" />
                </template>

                <template v-else>
                  <!-- 尚未生成图文版：整洁直观的一键升级工作室 -->
                  <section class="mx-auto max-w-[780px] space-y-5 pb-16" aria-label="生成图文笔记">
                    <div class="rounded-2xl border border-line bg-paper p-7">
                      <span class="inline-flex items-center gap-1.5 rounded-full bg-accent-soft px-3 py-1 text-[11.5px] font-semibold text-accent">
                        <ImagePlus :size="13" /> 图文笔记升级
                      </span>
                      <h2 class="mt-3 font-serif text-[22px] font-bold tracking-[-0.02em] text-ink">
                        把这篇纯文字笔记升级为图文笔记
                      </h2>
                      <p class="mt-2 text-[13.5px] leading-6 text-muted">
                        选择识别方式，工作台会自动寻找重点画面，并将截图和说明整理到对应章节。
                      </p>

                      <!-- 后台正在抽帧/识别拼图时实时展示进度 -->
                      <div
                        v-if="visualRunningMessage"
                        class="mt-5 flex items-center gap-2.5 rounded-xl border border-accent/30 bg-accent-soft/55 px-4 py-3 text-[12.5px] text-ink"
                        role="status"
                      >
                        <LoaderCircle :size="14" class="shrink-0 animate-spin text-accent" />
                        <span>{{ visualRunningMessage }}</span>
                      </div>

                      <!-- 若历史上有已完成的视觉识别结果，优先给一键融合入口 -->
                      <div
                        v-else-if="cachedVisual"
                        class="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/30 bg-accent-soft/55 px-4 py-3"
                      >
                        <span class="text-[12.5px] font-medium text-ink">
                          检测到本篇已有画面识别素材，可直接融合升级为图文笔记
                        </span>
                        <button
                          type="button"
                          class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-accent px-3.5 text-[12px] font-medium text-white disabled:opacity-55"
                          :disabled="mergingLegacyVisual || illustratingAuto"
                          @click="mergeLegacyVisualToIllustrated"
                        >
                          <LoaderCircle v-if="mergingLegacyVisual" :size="12.5" class="animate-spin" />
                          <Sparkles v-else :size="12.5" />
                          {{ mergingLegacyVisual ? '正在融合图文…' : '一键融合为图文笔记' }}
                        </button>
                      </div>

                      <div class="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2">
                        <!-- 路径一：后台模型自动一键生成 -->
                        <div class="flex flex-col justify-between rounded-xl border border-line bg-surface p-5">
                          <div>
                            <h3 class="text-[14.5px] font-semibold text-ink">一键自动生成图文笔记</h3>
                            <p class="mt-1.5 text-[12.5px] leading-5 text-muted">
                              生成模型会把识别到的画面细节和课堂讲解写进同一篇笔记，保留关键修改和操作结果。
                            </p>
                            <label v-if="rewriteModelGroups.length" class="mt-4 block space-y-1.5 text-[12px] text-muted">
                              <span>生成模型</span>
                              <select
                                v-model="rewriteModelKey"
                                aria-label="自动配图模型"
                                :disabled="illustratingAuto || illustratingPrepare || rewriteModelsLoading"
                                class="h-9 w-full rounded-lg border border-line bg-paper px-2.5 text-[12.5px] font-medium text-ink outline-none focus:border-accent"
                              >
                                <optgroup v-for="group in rewriteModelGroups" :key="group.provider.id" :label="group.provider.name">
                                  <option v-for="item in group.models" :key="item.value" :value="item.value">
                                    {{ item.label }}
                                  </option>
                                </optgroup>
                              </select>
                            </label>
                          </div>
                          <button
                            type="button"
                            class="mt-5 inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-lg bg-accent px-4 text-[13px] font-medium text-white disabled:opacity-55"
                            :disabled="illustratingAuto || illustratingPrepare || !illustrateReady || mergingLegacyVisual || Boolean(visualRunningMessage) || !isCompletedNote || note?.id === 'demo'"
                            @click="runAutoIllustrate"
                          >
                            <LoaderCircle v-if="illustratingAuto" :size="13.5" class="animate-spin" />
                            <Sparkles v-else :size="13.5" />
                            {{ illustratingAuto ? '正在自动生成图文笔记…' : '一键生成图文笔记' }}
                          </button>
                        </div>

                        <!-- 在对话中精修已有笔记 -->
                        <div class="flex flex-col justify-between rounded-xl border border-line bg-surface p-5">
                          <div>
                            <div class="flex items-center justify-between gap-2">
                              <h3 class="text-[14.5px] font-semibold text-ink">在对话中精修</h3>
                              <span class="rounded-full bg-accent-soft px-2 py-0.5 text-[10.5px] font-semibold text-accent">免视觉 Key</span>
                            </div>
                            <p class="mt-1.5 text-[12.5px] leading-5 text-muted">
                              在本机提取关键画面并拼成带时间戳的图片。将精修指令发到已接入笔记工具的对话中，保存后可在此阅读。
                            </p>
                          </div>
                          <button
                            type="button"
                            class="mt-5 inline-flex h-9 w-full items-center justify-center gap-1.5 rounded-lg border border-accent/40 bg-accent-soft px-4 text-[13px] font-medium text-accent hover:border-accent disabled:opacity-55"
                            :disabled="illustratingAuto || illustratingPrepare || note?.id === 'demo'"
                            @click="runPrepareIllustrateHandoff"
                          >
                            <LoaderCircle v-if="illustratingPrepare" :size="13.5" class="animate-spin" />
                            <ImagePlus v-else :size="13.5" />
                            {{ illustratingPrepare ? '正在本地抽帧生成拼图…' : '提取画面供对话精修' }}
                          </button>
                        </div>
                      </div>

                      <p v-if="illustrateError" class="mt-4 text-xs text-red-600" role="alert">{{ illustrateError }}</p>

                      <!-- 本地抽帧就绪结果 + 2×2 拼图预览 -->
                      <div
                        v-if="illustrateHandoff"
                        class="mt-5 space-y-3.5 rounded-xl border border-accent/25 bg-surface p-4"
                        role="status"
                      >
                        <div class="flex flex-wrap items-center justify-between gap-2">
                          <div class="text-[12.5px] text-ink">
                            <strong class="font-semibold text-accent">本地抽帧已就绪</strong>
                            <span class="ml-2 text-muted">
                              {{ illustrateHandoff.sheetCount }} 张 2×2 拼图 · {{ illustrateHandoff.frameCount }} 张高清原帧
                            </span>
                          </div>
                          <div class="flex items-center gap-2">
                            <button
                              type="button"
                              class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-accent px-3 text-[12px] font-medium text-white"
                              @click="copyHandoffPrompt"
                            >
                              <Check v-if="copiedHandoffPrompt" :size="13" />
                              <Copy v-else :size="13" />
                              {{ copiedHandoffPrompt ? '已复制指令' : '复制精修指令' }}
                            </button>
                            <button
                              type="button"
                              class="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-paper px-2.5 text-[12px] text-ink-2 hover:border-accent"
                              @click="loadNote"
                            >
                              <RefreshCw :size="12" /> 刷新
                            </button>
                          </div>
                        </div>
                        <div v-if="illustrateHandoff.sheets.length" class="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                          <button
                            v-for="(sheet, idx) in illustrateHandoff.sheets"
                            :key="sheet.url || idx"
                            type="button"
                            class="group relative overflow-hidden rounded-lg border border-line bg-surface-2 text-left transition-colors hover:border-accent"
                            @click="openLightbox(sheet.url, sheetCaption(sheet, idx))"
                          >
                            <img
                              :src="sheet.url"
                              :alt="sheetCaption(sheet, idx)"
                              loading="lazy"
                              class="aspect-video w-full object-cover transition-transform duration-200 group-hover:scale-[1.02]"
                            />
                            <span class="block truncate px-2 py-1 text-[11px] text-muted">拼图 #{{ idx + 1 }}</span>
                          </button>
                        </div>
                      </div>
                    </div>
                  </section>
                </template>
              </div>

              <!-- 按时间分组的转写文本 / 图文原文段落 -->
              <div v-else-if="activeTab === 'organized'" class="reader-transcript">
                <div class="mb-5 flex items-center justify-between border-b border-line-soft pb-3.5">
                  <h3 class="zj-section-bar-title">{{ isImagePostNote ? '图文原文段落' : '转写原话整理' }}</h3>
                  <span class="text-[13px] text-muted tabular-nums">{{ segments.length }} {{ isImagePostNote ? '段原文' : '段原话' }}</span>
                </div>
                <div v-if="organized.length" class="divide-y divide-line-soft">
                  <div
                    v-for="(group, idx) in organized"
                    :key="idx"
                    :data-org-start="group.start"
                    class="grid grid-cols-[68px_1fr] gap-5 py-4 transition-shadow"
                  >
                    <span class="pt-0.5 font-mono text-[14.5px] font-semibold text-accent tabular-nums">
                      {{ isImagePostNote ? `段 #${idx + 1}` : formatTime(group.start) }}
                    </span>
                    <p class="whitespace-pre-line text-[15.5px] leading-[1.85] text-ink-2">{{ group.text }}</p>
                  </div>
                </div>
                <div v-else class="flex h-[200px] items-center justify-center text-[13px] text-faint">
                  {{ isImagePostNote ? '暂无原文正文' : '暂无转写内容' }}
                </div>
              </div>

              <div v-else-if="activeTab === 'mindmap'" class="reader-map">
                <MarkmapViewAsync :markdown="markdown" :title="displayTitle" />
              </div>

              <div v-else>
                <ChatPanelAsync :task-id="String(note?.id || '')" @cite="jumpToSource" />
              </div>

              <!-- 文末连续阅读导航（上一篇 / 下一篇双卡片） -->
              <nav
                v-if="
                  !isPrepared &&
                  ['note', 'illustrated', 'organized'].includes(activeTab) &&
                  completedSiblingNotes.length > 1 &&
                  currentSiblingIndex >= 0
                "
                class="reader-episode-footer"
                aria-label="上下篇笔记切换"
              >
                <div class="reader-episode-footer-meta">
                  <span class="inline-flex min-w-0 items-center gap-1.5 truncate">
                    <Folder :size="13.5" class="shrink-0 text-accent" />
                    <span class="truncate">{{ note?.group_id ? groupName : '未分组笔记' }}</span>
                    <span class="shrink-0 text-faint">·</span>
                    <span class="shrink-0 tabular-nums">第 {{ currentSiblingIndex + 1 }} / {{ completedSiblingNotes.length }} 篇</span>
                  </span>
                  <RouterLink :to="folderLibraryRoute" class="shrink-0 font-medium text-accent hover:underline">
                    返回{{ note?.group_id ? '专题' : '列表' }}
                  </RouterLink>
                </div>

                <div class="reader-episode-cards">
                  <button
                    v-if="prevSiblingNote"
                    type="button"
                    class="reader-episode-card is-prev"
                    :title="prevSiblingNote.title"
                    @click="navigateToSiblingNote(prevSiblingNote.id)"
                  >
                    <span class="reader-episode-card-kicker">
                      <ChevronLeft :size="14" /> 上一篇（第 {{ currentSiblingIndex }} 篇）
                    </span>
                    <span class="reader-episode-card-title">{{ prevSiblingNote.title }}</span>
                  </button>
                  <div v-else class="reader-episode-card is-empty" aria-disabled="true">
                    <span class="reader-episode-card-kicker">上一篇</span>
                    <span class="reader-episode-card-empty">当前已是第一篇</span>
                  </div>

                  <button
                    v-if="nextSiblingNote"
                    type="button"
                    class="reader-episode-card is-next"
                    :title="nextSiblingNote.title"
                    @click="navigateToSiblingNote(nextSiblingNote.id)"
                  >
                    <span class="reader-episode-card-kicker justify-end">
                      下一篇（第 {{ currentSiblingIndex + 2 }} 篇） <ArrowRight :size="14" />
                    </span>
                    <span class="reader-episode-card-title text-right">{{ nextSiblingNote.title }}</span>
                  </button>
                  <RouterLink
                    v-else
                    :to="folderLibraryRoute"
                    class="reader-episode-card is-empty items-end text-right hover:border-accent/50"
                  >
                    <span class="reader-episode-card-kicker justify-end">已是最后一篇可读笔记</span>
                    <span class="reader-episode-card-empty text-accent">返回{{ note?.group_id ? '专题书架' : '笔记库' }} →</span>
                  </RouterLink>
                </div>
              </nav>
            </div>
          </div>
        </div>
        <dialog
          v-if="reading" ref="outlineDialog" class="reader-drawer"
          aria-label="笔记目录" @click.self="outlineDialog?.close()" @close="outlineOpen = false"
        >
          <ReadingOutline
            v-if="outlineOpen" v-bind="outlineProps" mobile
            @jump="goToSection" @top="goToSection()" @open-source="openOriginal" @close="outlineDialog?.close()"
          />
        </dialog>
      </template>
    </div>

    <Teleport to="body">
      <div
        v-if="lightboxImage"
        class="note-lightbox"
        role="dialog"
        aria-modal="true"
        :aria-label="lightboxImage.caption || '图片放大预览'"
        @click.self="closeLightbox"
      >
        <button
          type="button"
          class="note-lightbox-close"
          aria-label="关闭预览"
          @click="closeLightbox"
        >
          <X :size="18" />
        </button>
        <div class="note-lightbox-stage">
          <img
            :src="lightboxImage.src"
            :alt="lightboxImage.caption"
            class="note-lightbox-img"
          />
          <p v-if="lightboxImage.caption" class="note-lightbox-caption">
            {{ lightboxImage.caption }}
          </p>
          <span class="note-lightbox-hint">按 ESC 或点击空白处关闭</span>
        </div>
      </div>
    </Teleport>
  </div>
</template>
