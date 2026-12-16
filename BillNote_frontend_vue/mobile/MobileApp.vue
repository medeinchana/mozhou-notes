<script setup lang="ts">
import { computed, h, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, toRaw, watch } from 'vue'
import DOMPurify from 'dompurify'
import {
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  ClipboardPaste,
  Clock3,
  CloudDownload,
  Download,
  Feather,
  FileDown,
  FileText,
  Film,
  FolderInput,
  GitBranch,
  ImagePlus,
  Layers,
  LayoutDashboard,
  LibraryBig,
  ListChecks,
  LoaderCircle,
  MessageSquareText,
  Moon,
  Pencil,
  Plus,
  RefreshCw,
  ScanLine,
  Search,
  Send,
  Square,
  SquareCheck,
  Settings2,
  Smartphone,
  Sparkles,
  Sun,
  Trash2,
  Unlink,
  Wifi,
  WifiOff,
  X,
} from 'lucide-vue-next'
import { colorMode, toggleColorMode } from '@/design/themes'
import PairScanner from './PairScanner.vue'
import { createMarkdownRenderer, handleArticleCodeCopy, scrollToArticleAnchor, type ReadingHeading } from '@/utils/markdown'
import { FALLBACK_BUILTIN_NOTE_STYLES as builtinStyles } from '@/utils/noteStyles'
import { topicCoverStyle } from '@/utils/topicCover'
import {
  archive,
  clearPictures,
  draft,
  duration,
  fileName,
  importDocument,
  list,
  markdown,
  read,
  readVersion,
  save,
  withPictures,
  type Entry,
  type Summary,
} from './notebook'
import {
  buildMobileMindmapTree,
  buildMobileObsidianPayload,
  extractRemoteMediaPaths,
  organizeTranscriptSegments,
  pairingUri,
  parsePairingInput,
  rewriteRemoteMediaMarkdown,
  type CompanionPingInfo,
  type MobileMindmapBranch,
  type RemoteNoteDetail,
  type RemoteNoteSummary,
} from './companion'
import {
  deletable,
  deletionPlan,
  fetchLibrary,
  formatBytes,
  formatMobileEpisodeTitle,
  imageBudget,
  imageLimits,
  incomingNotes,
  localEpisodeContext,
  pictureSize,
  remoteEpisodeContext,
  rewriteCandidatesForScope,
  sortMobileLocalLibrary,
  sortMobilePcGroups,
  sortMobilePcLibrary,
  syncAction,
  type EpisodeNeighbors,
} from './library'
import {
  MOBILE_AI_PRESETS,
  buildMobileNoteMessages,
  maskApiKey,
  parseSseDeltaLine,
  resolveChatCompletionsUrl,
  streamBrowserChatCompletion,
  type MobileAiConfig,
} from './ai'

interface NativeApiEnvelope {
  id: string
  ok: boolean
  raw?: string
  error?: string
}

interface NativeAiEnvelope {
  id: string
  ok: boolean
  lines?: string
  done?: boolean
  error?: string
}

interface MediaSelection {
  id: string
  name: string
  bytes: number
  uploaded?: string
}

interface DiskInfo {
  used?: number
  apk?: number
  free?: number
  model?: number
  temporary?: number
}

interface IncomingIntentPayload {
  file?: MediaSelection
  kind: 'share' | 'pair' | 'media'
  text?: string
  uri?: string
}

declare global {
  interface Window {
    Mozhou?: {
      pickMedia(): void
      uploadMedia(id: string): void
      inspectStorage?(): void
      storageAction?(action: string): void

      save(filename: string, base64: string): void
      getCompanion?(): string
      setCompanion?(baseUrl: string, token: string): string
      apiCall?(reqId: string, method: string, path: string, body: string): void
      cacheMedia?(reqId: string, mediaPath: string, available: number): void
      consumePendingIntent?(): string
      readClipboard?(): string
      openExternal?(uri: string): boolean
      getAiConfig?(): string
      setAiConfig?(rawJson: string): string
      aiAsk?(reqId: string, payloadJson: string): void
      aiCancel?(reqId: string): void
    }
    mozhouBack(): boolean
    mozhouEvent(type: string, data: unknown): void
  }
}

const native = typeof window !== 'undefined' ? window.Mozhou : undefined
const sections = [
  { title: '工作台', icon: LayoutDashboard },
  { title: '笔记库', icon: BookOpen },
  { title: '任务', icon: ListChecks },
  { title: '设置', icon: Settings2 },
]

const tab = ref(0)
const librarySource = ref<'pc' | 'local'>('local')
const catalog = shallowRef<Summary[]>([])
const current = shallowRef<Entry>()
const editing = ref<Entry>()

// 电脑互联状态
const pcUrl = ref(localStorage.getItem('mozhou-pc-url') || '')
const pcToken = ref(localStorage.getItem('mozhou-pc-token') || '')
const manualUrl = ref(pcUrl.value)
const manualToken = ref(pcToken.value)
const pairCodeInput = ref('')
const pairError = ref('')
watch(pairCodeInput, () => { pairError.value = '' }, { flush: 'sync' })
const pairTarget = computed(() => {
  try {
    const uri = new URL(pairCodeInput.value)
    return new URL(uri.searchParams.get('r') || uri.searchParams.get('url') || '').host
  } catch {
    return ''
  }
})
const pcConnected = ref(false)
const pairing = ref(false)
const secureLink = computed(() => pcToken.value.startsWith('linked:'))
const activeRoute = ref('')
const hasOtherRoute = ref(false)
const routeLabel = computed(() => secureLink.value
  ? (activeRoute.value === 'relay' ? '墨舟中继' : 'Tailscale') : '直接连接')
let pendingDelivery: { form: string; id: string } | undefined
const pcSyncing = ref(false)
const pcInfo = ref<CompanionPingInfo | null>(null)
const pcNotes = shallowRef<RemoteNoteSummary[]>([])
const remoteCurrent = shallowRef<RemoteNoteDetail>()
const loadingRemoteNote = ref(false)
const cachingOffline = ref(false)
const cachingBatch = ref(false)
const receiveNew = ref(localStorage.getItem('mozhou-receive') !== 'off')
const autoPair = ref(localStorage.getItem('mozhou-sync-pair') || '')
const workspace = computed(() => pcInfo.value?.workspace || '')
const autoSync = computed(() => !!autoPair.value && (!pcConnected.value || autoPair.value === workspace.value))
const syncingNotes = ref(false)
const syncStatus = ref('')
const conflictIds = ref(new Set<string>())
const pictureBytes = computed(() => catalog.value.reduce((total, row) => total + (row.cachedBytes || 0), 0))
const storageUsage = ref(0)
const disk = shallowRef<DiskInfo>({})
const storedLimit = Number(localStorage.getItem('mozhou-picture-limit') ?? 64)
const imageLimit = ref(imageLimits.includes(storedLimit) ? storedLimit : 64)
watch(imageLimit, value => localStorage.setItem('mozhou-picture-limit', String(value)))
const remainingImages = computed(() => imageBudget(imageLimit.value, pictureBytes.value))
const textBytes = computed(() => catalog.value.reduce((sum, row) => sum + (row.contentBytes || 0), 0))
const frameBytes = computed(() => catalog.value.reduce((sum, row) => sum + (row.frameBytes || 0), 0))
const includeImages = ref(false)
const cacheBatch = ref(false)
const syncCopy = ref(false)

// 向电脑投递链接或文件
const shareUrl = ref('')
const selectedFile = shallowRef<MediaSelection>()

const incoming = shallowRef<IncomingIntentPayload>()
const shareIllustrated = ref(true)
const shareStyle = ref('detailed')
const shareGroupId = ref('')
const submittingShare = ref(false)

// 阅读器子页签：图文正文 / 思维导图 / 整理转写 / AI 问答
const readerTab = ref<'body' | 'mindmap' | 'organized' | 'chat'>('body')
const mindmapMode = ref<'concise' | 'detailed'>('concise')
const collapsedBranches = ref<Record<string, boolean>>({})
const lightboxSrc = ref('')
const lightboxCap = ref('')

// 手机直连 AI 问答与电脑检索问答状态
interface ChatUiMessage {
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
  streaming?: boolean
  error?: boolean
  sources?: Array<{ label?: string; snippet?: string }>
}

const WEB_AI_STORAGE_KEY = 'mozhou-web-ai-config'
const aiConfig = ref<MobileAiConfig>({
  preset: 'deepseek',
  baseUrl: 'https://api.deepseek.com/v1',
  model: 'deepseek-chat',
  configured: false,
  maskedKey: '',
})
const webAiKey = ref('')
const aiFormPreset = ref('deepseek')
const aiFormBaseUrl = ref('https://api.deepseek.com/v1')
const aiFormModel = ref('deepseek-chat')
const aiFormKey = ref('')
const aiTesting = ref(false)
const aiStatusMsg = ref('')
const aiStatusError = ref(false)

const chatMode = ref<'direct' | 'pc'>('direct')
const chatQuestion = ref('')
const chatAsking = ref(false)
const chatCanStop = ref(false)
const chatHistory = ref<ChatUiMessage[]>([])
const CHAT_QUICK_PROMPTS = [
  '总结本节核心知识点',
  '梳理关键步骤与参数',
  '提炼易错点并出 2 道自测题',
]

const styles = ref<Array<{ value: string; label: string; description?: string }>>([...builtinStyles])

const query = ref('')
const topic = ref('')
const episodeSearch = ref('')
const documentPicker = ref<HTMLInputElement>()
const scroll = ref<HTMLElement>()
const articleEl = ref<HTMLElement>()
const epListEl = ref<HTMLElement>()
const prompt = ref<'delete' | 'discard' | 'pair' | 'scan' | 'pictures' | 'cache' | 'sync' | 'model' | 'temporary' | 'episodes' | 'outline' | 'rewrite' | 'ai' | ''>('')
const selecting = ref(false)
const selected = ref(new Set<string>())

interface MobileRewriteBatchItem {
  id: string
  title: string
  status: 'queued' | 'running' | 'done' | 'skipped' | 'failed'
  style?: string
  reused?: boolean
  message?: string
}

interface MobileRewriteBatchSnapshot {
  style: string
  style_label: string
  group_id: string | null
  group_name: string
  items: MobileRewriteBatchItem[]
}

const rewriteScope = ref('all')
const rewriteStyle = ref('skill')
const rewriteForce = ref(false)
const rewriteSelectedIds = ref(new Set<string>())
const rewriteSubmitting = ref(false)
const rewriteCancelling = ref(false)
const rewriteSnapshot = shallowRef<MobileRewriteBatchSnapshot | null>(null)
let rewritePollTimer: number | undefined
const deletion = shallowRef<{
  rows: { id: string; title: string }[]
  plan?: ReturnType<typeof deletionPlan>
  folder?: string
  connection: number
}>()
const removeFolders = ref(false)
const deleting = ref(false)
let connection = 0
const progress = ref<[string, number]>()
const notice = ref('')
watch(prompt, value => { if (value) notice.value = '' })

const date = new Date().toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' })

// 原生异步请求池
let reqSeq = 0
const pendingCalls = new Map<
  string,
  { resolve: (val: any) => void; reject: (err: Error) => void; timer: number }
>()
const pendingAiStreams = new Map<
  string,
  { onLines: (rawLines: string) => void; resolve: () => void; reject: (err: Error) => void }
>()
let activeChatCancel: (() => void) | null = null
let activeTestCancel: (() => void) | null = null

function pcApi<T = any>(method: 'GET' | 'POST' | 'PATCH' | 'DELETE' | 'PAIR', path: string, bodyObj?: unknown): Promise<T> {
  const cleanUrl = pcUrl.value.trim().replace(/\/+$/, '')
  const cleanToken = pcToken.value.trim()
  if (method === 'PAIR' && !native?.apiCall) return Promise.reject(new Error('请在墨舟安卓应用内完成远程配对'))
  if (method !== 'PAIR' && (!cleanUrl || !cleanToken)) {
    return Promise.reject(new Error('请先配对电脑工作台'))
  }
  const bodyStr = bodyObj !== undefined ? JSON.stringify(bodyObj) : ''

  if (native?.apiCall) {
    return new Promise<T>((resolve, reject) => {
      const id = `req-${++reqSeq}-${Date.now()}`
      const timer = window.setTimeout(() => {
        pendingCalls.delete(id)
        reject(new Error('连接电脑工作台超时'))
      }, 98000)
      pendingCalls.set(id, { resolve, reject, timer })
      native.apiCall!(id, method, path, bodyStr)
    })
  }

  return fetch(cleanUrl + path, {
    method,
    headers: {
      Accept: 'application/json',
      'X-Mozhou-Token': cleanToken,
      ...(bodyStr ? { 'Content-Type': 'application/json' } : {}),
    },
    ...(bodyStr ? { body: bodyStr } : {}),
  }).then(async res => {
    const json = await res.json().catch(() => null)
    if (!res.ok || !json || json.code !== 0) {
      throw Object.assign(new Error(json?.msg || `请求失败 (${res.status})`), { code: json?.code })
    }
    return json.data as T
  })
}

function fetchMediaDataUrl(mediaPath: string, available: number): Promise<string> {
  const cleanUrl = pcUrl.value.trim().replace(/\/+$/, '')
  const cleanToken = pcToken.value.trim()
  if (native?.cacheMedia) {
    return new Promise<string>((resolve, reject) => {
      const id = `img-${++reqSeq}-${Date.now()}`
      const timer = window.setTimeout(() => {
        pendingCalls.delete(id)
        reject(new Error('配图下载超时'))
      }, 30000)
      pendingCalls.set(id, { resolve, reject, timer })
      native.cacheMedia!(id, mediaPath, available)
    })
  }
  const sep = mediaPath.includes('?') ? '&' : '?'
  return fetch(`${cleanUrl}${mediaPath}${sep}token=${encodeURIComponent(cleanToken)}`)
    .then(r => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      if (Number(r.headers.get('Content-Length')) > available) throw new Error('图片超出空间上限')
      return r.blob()
    })
    .then(
      blob =>
        new Promise<string>((resolve, reject) => {
          const reader = new FileReader()
          reader.onload = () => resolve(String(reader.result))
          reader.onerror = () => reject(new Error('图片读取失败'))
          reader.readAsDataURL(blob)
        }),
    )
}

const renderer = createMarkdownRenderer()
const SANITIZE_OPTS = {
  FORBID_TAGS: ['iframe', 'object', 'form', 'input', 'style'],
  ADD_ATTR: [
    'data-anchor-target',
    'data-source-copy',
    'data-code-copy',
    'data-lightbox-img',
    'data-heading-slug',
    'target',
    'rel',
  ],
}

const previewId = ref('')
const reading = computed(() => readVersion(remoteCurrent.value || current.value, previewId.value))
const localReading = computed(() => current.value && { ...current.value, body: reading.value.body })
const refreshingVersions = ref(false)

function versionName(row?: { label?: string; style: string }) {
  return row?.label || styles.value.find(style => style.value === row?.style)?.label.replace(/（推荐）$/, '') ||
    row?.style || (row ? '原始笔记' : '风格未标注')
}

function VersionCount({ count }: { count?: number }) {
  return count && count > 1 ? h('em', { class: 'version-count' }, [h(Layers), count + ' 个版本']) : null
}

watch([() => remoteCurrent.value?.id, () => current.value?.id], () => {
  previewId.value = ''
})
watch(() => reading.value.preview?.id, id => {
  if (!id) previewId.value = ''
  collapsedBranches.value = {}
  if (id && chatMode.value === 'pc') chatMode.value = 'direct'
  if (readerTab.value !== 'mindmap' && readerTab.value !== 'chat') readerTab.value = 'body'
})

const activeMarkdown = computed(() => {
  if (remoteCurrent.value) {
    return rewriteRemoteMediaMarkdown(
      reading.value.body,
      pcUrl.value,
      pcToken.value,
      Boolean(native?.apiCall),
    )
  }
  const note = localReading.value
  if (!note) return ''
  const live = !!(note.workspace && note.workspace === workspace.value && pcConnected.value)
  const text = withPictures(note, !live)
  return live ? rewriteRemoteMediaMarkdown(text, pcUrl.value, pcToken.value, Boolean(native?.apiCall)) : text
})

const rawActiveTitle = computed(() => remoteCurrent.value?.title || current.value?.title || '')
const activeTitle = computed(() =>
  formatMobileEpisodeTitle(
    rawActiveTitle.value,
    remoteCurrent.value?.video_id ?? current.value?.video_id,
  ),
)
const exportTitle = computed(() => activeTitle.value + (reading.value.preview ? ' - ' + versionName(reading.value.preview) : ''))

const html = computed(() => DOMPurify.sanitize(renderer.render(activeMarkdown.value), SANITIZE_OPTS))

const articleHeadings = computed<ReadingHeading[]>(() => {
  const src = activeMarkdown.value
  if (!src.trim()) return []
  const tokens = renderer.parse(src, {})
  const out: ReadingHeading[] = []
  for (let i = 0; i < tokens.length; i++) {
    if (tokens[i].type !== 'heading_open') continue
    const id = tokens[i].attrGet('id')
    const level = Number(tokens[i].tag.slice(1))
    if (!id || level > 3) continue
    const raw = (tokens[i + 1]?.content || '').replace(/[`*_~]+/g, '').trim()
    if (!raw || /^(目录|章节目录|内容目录|toc|tableofcontents)$/i.test(raw.replace(/\s+/g, ''))) continue
    out.push({ id, level, text: raw })
  }
  return out
})

function jumpToHeading(headingId: string) {
  prompt.value = ''
  nextTick(() => {
    scrollToArticleAnchor(headingId, articleEl.value || null)
  })
}

function MindmapLabel({ node }: { node: MobileMindmapBranch }) {
  if (!node.parts) return node.title
  return node.parts.map((text, i) => i % 2
    ? h('span', { class: 'mm-formula', innerHTML: DOMPurify.sanitize(renderer.renderInline(text), SANITIZE_OPTS) })
    : text)
}

const mindmapTree = computed(() =>
  buildMobileMindmapTree(
    reading.value.body,
    activeTitle.value,
    mindmapMode.value,
  ),
)

const activeOrganized = computed(() => {
  const segs = remoteCurrent.value?.transcript?.segments ?? current.value?.segments
  return organizeTranscriptSegments(segs)
})

const cachedByRemoteId = computed(() => {
  const map = new Map<string, Summary>()
  for (const item of catalog.value) {
    if (!item.remoteId || (item.workspace && item.workspace !== workspace.value)) continue
    if (!map.has(item.remoteId) || (item.revision && !map.get(item.remoteId)?.revision)) map.set(item.remoteId, item)
  }
  return map
})

const refreshableNoteId = computed(() => {
  if (!pcConnected.value) return
  if (remoteCurrent.value?.status === 'SUCCESS') return remoteCurrent.value.id
  const note = current.value
  if (note?.remoteId && note.revision && !note.pending && workspace.value && note.workspace === workspace.value &&
      cachedByRemoteId.value.get(note.remoteId)?.id === note.id) return note.remoteId
})

const pcGroupsMap = computed(() => {
  const map = new Map<string, string>()
  for (const g of pcInfo.value?.groups ?? []) {
    map.set(g.id, g.name)
  }
  return map
})

function pcGroupName(groupId: string | null | undefined): string {
  if (!groupId) return ''
  return pcGroupsMap.value.get(groupId) || ''
}

// 首页与任务页：进行中任务与最新生成优先（保留最新动态视图）
const orderedPcNotes = computed(() => {
  return [...pcNotes.value].sort((a, b) => {
    const aLive = deletable(a) ? 1 : 0
    const bLive = deletable(b) ? 1 : 0
    if (aLive !== bLive) return aLive - bLive
    const ta = Date.parse(a.updated_at || a.created_at || '') || 0
    const tb = Date.parse(b.updated_at || b.created_at || '') || 0
    return tb - ta
  })
})

const pcActiveTasks = computed(() =>
  pcNotes.value.filter(n => !deletable(n)),
)

const localTopics = computed(() => {
  const counts = new Map<string, number>()
  const latest = new Map<string, number>()
  for (const note of catalog.value) {
    if (!note.topic) continue
    counts.set(note.topic, (counts.get(note.topic) || 0) + 1)
    if (note.updated > (latest.get(note.topic) || 0)) latest.set(note.topic, note.updated)
  }
  return Array.from(counts, ([name, count]) => {
    let hash = 0
    for (const char of name) hash = ((hash * 31 + char.charCodeAt(0)) >>> 0)
    return { id: name, name, count, order: (hash % 128) + 1, latest: latest.get(name) || 0 }
  }).sort((a, b) => b.latest - a.latest || a.name.localeCompare(b.name, 'zh-CN'))
})

const pcTopics = computed(() => sortMobilePcGroups(pcNotes.value, pcInfo.value?.groups ?? []))

const activeTopics = computed(() =>
  librarySource.value === 'pc' && pcConnected.value ? pcTopics.value : localTopics.value,
)

// 笔记库（电脑工作台）：单条按最新在前，专题合集按文件夹分组且内部严格按 P01 -> P02 -> P03 课程集数升序
const libraryPcNotes = computed(() => sortMobilePcLibrary(pcNotes.value, pcInfo.value?.groups ?? []))

const filteredPcNotes = computed(() => {
  const q = query.value.trim().toLowerCase()
  return libraryPcNotes.value.filter(n => {
    const gname = pcGroupName(n.group_id)
    if (topic.value === '__standalone__' && n.group_id) return false
    if (topic.value && topic.value !== '__standalone__' && gname !== topic.value) return false
    if (!q) return true
    return (
      (n.title || '').toLowerCase().includes(q) ||
      formatMobileEpisodeTitle(n.title, n.video_id).toLowerCase().includes(q) ||
      gname.toLowerCase().includes(q) ||
      (n.platform || '').toLowerCase().includes(q)
    )
  })
})

const orderedLocalLibrary = computed(() => sortMobileLocalLibrary(catalog.value))

const visibleLocal = computed(() => {
  if (tab.value === 0) return catalog.value.slice(0, 5)
  const q = query.value.trim().toLowerCase()
  const sourceRows = tab.value === 1 ? orderedLocalLibrary.value : catalog.value
  return sourceRows.filter(
    n =>
      (!topic.value || n.topic === topic.value) &&
      (tab.value !== 2 || ['视频', '音频'].includes(n.source)) &&
      [n.title, formatMobileEpisodeTitle(n.title, n.video_id), n.topic, n.excerpt].some(s => s.toLowerCase().includes(q)),
  )
})

let toastTimer: number | undefined
let pollTimer: number | undefined

function notify(message: string) {
  notice.value = message
  window.clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => {
    notice.value = ''
  }, 4200)
}

function error(e: unknown) {
  notify(e instanceof Error ? e.message : '操作失败，请稍后再试')
}

function top() {
  nextTick(() => scroll.value?.scrollTo(0, 0))
}

function go(index: number, name = '') {
  stopActiveChat(true)
  chatHistory.value = []
  chatQuestion.value = ''
  exitSelection()
  if (index === 3) void refreshStorage()
  tab.value = index
  topic.value = name
  query.value = ''
  current.value = undefined
  remoteCurrent.value = undefined
  lightboxSrc.value = ''
  top()
}

function isReadingOrEditing() {
  return Boolean(editing.value || current.value || remoteCurrent.value)
}

function back(): boolean {
  if (deleting.value || pairing.value) return true
  if (lightboxSrc.value) {
    lightboxSrc.value = ''
    return true
  }
  if (progress.value) {
    notify('请保持墨舟在前台，等待当前处理完成')
    return true
  }
  if (prompt.value) {
    if (prompt.value === 'pair') pairCodeInput.value = ''
    if (prompt.value === 'ai') {
      activeTestCancel?.()
      activeTestCancel = null
    }
    prompt.value = ''
    return true
  }
  if (selecting.value) {
    exitSelection()
    return true
  }
  if (editing.value) {
    const note = editing.value
    const original = current.value
    if (
      note.title !== (original?.title || '') ||
      note.body !== (original?.body || '') ||
      note.topic !== (original?.topic ?? topic.value) ||
      note.media?.text !== original?.media?.text
    ) {
      prompt.value = 'discard'
    } else {
      editing.value = undefined
    }
    return true
  }
  if (current.value || remoteCurrent.value) {
    stopActiveChat(true)
    chatHistory.value = []
    chatQuestion.value = ''
    current.value = undefined
    remoteCurrent.value = undefined
    top()
    return true
  }
  if (tab.value !== 0) {
    go(0)
    return true
  }
  return false
}
window.mozhouBack = back

function readRoute() {
  if (!native?.getCompanion) return
  const config = JSON.parse(native.getCompanion())
  activeRoute.value = config.route || ''
  hasOtherRoute.value = Boolean(config.alternate)
}

function persistCompanionConfig(nextUrl: string, nextToken: string, paired = false) {
  const cleanU = nextUrl.trim().replace(/\/+$/, '')
  const cleanT = nextToken.trim()
  if (cleanU && !cleanT) throw new Error('请填写配对令牌')
  if (!paired && native?.setCompanion) {
    const parsed = JSON.parse(native.setCompanion(cleanU, cleanT))
    if (!parsed.ok) throw new Error(parsed.error || '地址格式无效')
  }
  if (cleanU !== pcUrl.value || cleanT !== pcToken.value) {
    setAutoSync(false)
    if (selectedFile.value?.uploaded) selectedFile.value = { ...selectedFile.value, uploaded: undefined }
    shareGroupId.value = ''
    pendingDelivery = undefined
    conflictIds.value.clear()
  }
  connection++
  exitSelection()
  pcSyncing.value = false
  pcConnected.value = false
  pcNotes.value = []
  pcInfo.value = null
  syncStatus.value = ''
  pcUrl.value = cleanU
  pcToken.value = cleanT
  manualUrl.value = paired ? '' : cleanU
  manualToken.value = paired ? '' : cleanT
  readRoute()
  if (cleanU && cleanT && !native?.setCompanion) {
    localStorage.setItem('mozhou-pc-url', cleanU)
    localStorage.setItem('mozhou-pc-token', cleanT)
  } else {
    localStorage.removeItem('mozhou-pc-url')
    localStorage.removeItem('mozhou-pc-token')
  }
}

async function syncPcWorkspace(silent = false, reconcile = true, poll = false) {
  if (!pcUrl.value.trim() || !pcToken.value.trim()) {
    pcConnected.value = false
    return
  }
  const session = connection
  if (pcSyncing.value) return
  pcSyncing.value = true
  try {
    const known = poll && pcConnected.value && pcInfo.value?.catalog_version
    const ping = await pcApi<CompanionPingInfo | { unchanged: true }>('GET',
      '/api/companion/ping' + (known ? '?known=' + encodeURIComponent(known) : ''))
    if (session !== connection) return
    if (secureLink.value) readRoute()
    if (!('unchanged' in ping)) {
      const notes = await fetchLibrary(page => pcApi('GET', `/api/notes?page=${page}&page_size=200&mobile=true`))
      if (session !== connection) return
      pcInfo.value = ping
      pcNotes.value = notes
      if (ping.workspace) {
        const key = 'mozhou-received-' + ping.workspace
        if (localStorage.getItem(key) === null) localStorage.setItem(key, JSON.stringify([...incomingNotes(notes, null).seen]))
      }
      const wasDisconnected = !pcConnected.value
      if (!pcConnected.value && !current.value && !editing.value && !selecting.value && !prompt.value) {
        librarySource.value = 'pc'
      }
      pcConnected.value = true
      if (ping.default_style && !shareStyle.value) shareStyle.value = ping.default_style
      if (wasDisconnected) {
        void refreshPcNoteStyles()
        void pollRewriteStatus(true)
      }
    }

  } catch (cause) {
    if (session !== connection) return
    pcConnected.value = false
    if (!silent) error(cause)
  } finally {
    if (session === connection) pcSyncing.value = false
  }
  if (pcConnected.value && reconcile && session === connection && (!silent || receiveNew.value || autoSync.value)) {
    await reconcileNotes(!silent)
  }
}

async function refreshPcNoteStyles() {
  try {
    const res = await pcApi<{
      default_style?: string
      builtin?: Array<{ value: string; label: string; description?: string }>
      custom?: Array<{ value?: string; id?: string; label?: string; name?: string; description?: string }>
    }>('GET', '/api/note_styles')
    const merged: Array<{ value: string; label: string; description?: string }> = []
    for (const item of res?.builtin?.length ? res.builtin : builtinStyles) {
      if (item?.value && item?.label) merged.push({ value: item.value, label: item.label, description: item.description })
    }
    for (const c of res?.custom || []) {
      const val = (c.value || c.id || '').trim()
      const lbl = (c.label || c.name || val).trim()
      if (val && lbl && !merged.some(m => m.value === val)) {
        merged.push({ value: val, label: lbl, description: c.description })
      }
    }
    if (merged.length) styles.value = merged
  } catch {
    // 离线或旧版电脑端时保留内置风格列表
  }
}

function offerPairing(uri: string) {
  pairCodeInput.value = uri
  prompt.value = 'pair'
}

function cancelScan(reason?: string) {
  prompt.value = 'pair'
  if (reason) notify(reason)
}

async function connectWithPairInput() {
  if (syncingNotes.value || deleting.value || submittingShare.value || progress.value) return notify('请等待当前操作完成后再更换电脑')
  if (pairing.value) return
  pairing.value = true
  pairError.value = ''
  const raw = pairingUri(pairCodeInput.value) || pairCodeInput.value.trim()
  try {
    if (/^mozhou:\/\/pair\?r=/i.test(raw)) {
      const config = await pcApi<{ url: string; token: string }>('PAIR', '/api/companion/link', { invite: raw })
      persistCompanionConfig(config.url, config.token, true)
    } else if (raw) {
      const parsed = parsePairingInput(raw)
      if (!parsed) throw new Error('未识别到有效配对码，请从电脑端「设置 → 多端互联」复制完整配对码')
      persistCompanionConfig(parsed.url, parsed.token)
    } else {
      if (!manualUrl.value || !manualToken.value) throw new Error('请填写电脑地址和配对令牌')
      persistCompanionConfig(manualUrl.value, manualToken.value)
    }
    pairCodeInput.value = ''
  } catch (cause) {
    pairError.value = cause instanceof Error ? cause.message : '配对未完成，请重新扫码'
    if (prompt.value !== 'pair') error(cause)
    return
  } finally {
    pairing.value = false
  }

  await syncPcWorkspace(false)
  if (pcConnected.value) {
    prompt.value = ''
    librarySource.value = 'pc'
    if (receiveNew.value || autoSync.value) void reconcileNotes()
    notify(`已连接电脑工作台（共 ${pcInfo.value?.note_count ?? pcNotes.value.length} 篇笔记）`)
  }
}

async function readClipboardText(): Promise<string> {
  if (native?.readClipboard) {
    const text = native.readClipboard()
    if (text) return text.trim()
  }
  if (navigator.clipboard?.readText) {
    try {
      return (await navigator.clipboard.readText()).trim()
    } catch {
      // ignore permission rejection
    }
  }
  return ''
}

async function pasteAndPair() {
  const clip = await readClipboardText()
  if (!clip) {
    notify('剪贴板为空，请先复制电脑端配对码')
    return
  }
  pairCodeInput.value = clip
  await connectWithPairInput()
}

function disconnectPc() {
  if (pairing.value || deleting.value || submittingShare.value || syncingNotes.value || progress.value) return notify('请等待当前操作完成')
  setAutoSync(false)
  persistCompanionConfig('', '')
  pcConnected.value = false
  pcInfo.value = null
  pcNotes.value = []
  librarySource.value = 'local'
  notify('已断开与电脑工作台的连接，本机离线笔记不受影响')
}

async function pasteShareClipboard() {
  const clip = await readClipboardText()
  if (!clip) {
    notify('剪贴板暂无内容，请手动长按粘贴链接')
    return
  }
  const uri = pairingUri(clip)
  if (uri) return offerPairing(uri)
  const maybePair = parsePairingInput(clip)
  if (maybePair) {
    pairCodeInput.value = clip
    await connectWithPairInput()
    return
  }
  selectedFile.value = undefined
  shareUrl.value = clip
}

async function submitShareToPc() {
  if (submittingShare.value) return
  if (!pcConnected.value) {
    prompt.value = 'pair'
    return
  }
  const file = selectedFile.value
  if (file && secureLink.value) return notify('发送文件请使用局域网。通过远程连接可以直接投递链接。')
  if (file && !file.uploaded) {
    if (!native?.uploadMedia) return notify('请更新安卓应用后再发送音视频')
    progress.value = ['正在发送到电脑', 0]
    native.uploadMedia(file.id)
    return
  }
  const raw = file?.uploaded || shareUrl.value.trim()
  if (!raw) return notify('先粘贴链接或选择音视频文件')
  if (pairingUri(raw)) {
    shareUrl.value = ''
    return offerPairing(pairingUri(raw))
  }
  submittingShare.value = true
  try {
    const payload = { video_url: raw, style: shareStyle.value, group_id: shareGroupId.value || null, illustrated: shareIllustrated.value }
    const form = JSON.stringify(payload)
    if (pendingDelivery?.form !== form) pendingDelivery = { form, id: crypto.randomUUID() }
    await pcApi('POST', '/api/companion/submit', { ...payload, request_id: pendingDelivery.id })
    pendingDelivery = undefined
    if (file) selectedFile.value = undefined
    else if (shareUrl.value.trim() === raw) shareUrl.value = ''
    notify('已交给电脑处理，可在「任务」里查看进度')
    await syncPcWorkspace(true)
  } catch (cause) {
    error(cause)
  } finally {
    submittingShare.value = false
  }
}


async function openRemoteNote(summary: RemoteNoteSummary, preserveTab = false) {
  const upStatus = (summary.status || '').toUpperCase()
  if (upStatus !== 'SUCCESS' && upStatus !== 'PREPARED') {
    go(2)
    notify(`该任务当前状态：${remoteStatusLabel(summary.status)}`)
    return
  }
  const prevTab = readerTab.value
  loadingRemoteNote.value = true
  try {
    const detail = await getRemoteNote(summary.id, summary.status === 'SUCCESS')
    current.value = undefined
    remoteCurrent.value = detail
    if (
      preserveTab &&
      (prevTab === 'mindmap' ||
        prevTab === 'chat' ||
        (prevTab === 'organized' && Boolean(detail.transcript?.segments?.length)))
    ) {
      readerTab.value = prevTab
    } else {
      readerTab.value = 'body'
    }
    stopActiveChat(true)
    collapsedBranches.value = {}
    chatHistory.value = []
    chatQuestion.value = ''
    chatAsking.value = false
    lightboxSrc.value = ''
    top()
  } catch (cause) {
    const cached = cachedByRemoteId.value.get(summary.id)
    if (cached) {
      await show(cached.id, preserveTab)
      notify('电脑暂不可达，已自动打开本机离线缓存版')
    } else {
      error(cause)
    }
  } finally {
    loadingRemoteNote.value = false
  }
}

async function getRemoteNote(id: string, complete = true) {
  const route = workspace.value && complete ? '/api/companion/notes/' : '/api/notes/'
  return pcApi<RemoteNoteDetail>('GET', route + encodeURIComponent(id))
}

async function refreshVersions(silent = false) {
  const id = refreshableNoteId.value
  const opened = remoteCurrent.value || current.value
  if (!id || refreshingVersions.value || syncingNotes.value || cachingOffline.value) return
  const session = connection
  refreshingVersions.value = true
  try {
    const detail = await getRemoteNote(id)
    if (session !== connection || opened !== (remoteCurrent.value || current.value) || editing.value ||
        refreshableNoteId.value !== id) return
    if (detail.id !== id || detail.status !== 'SUCCESS' || !detail.markdown?.trim()) throw new Error('笔记暂不可用，已保留当前内容')
    if (!detail.versions?.length) {
      if (!silent) notify('电脑未返回版本信息，请更新电脑工作台')
      return
    }
    if (remoteCurrent.value) {
      if (remoteCurrent.value.active_version_id !== detail.active_version_id) {
        stopActiveChat(true)
        chatHistory.value = []
        chatAsking.value = false
      }
      remoteCurrent.value = detail
    } else {
      await cacheNoteDetailToPhone(detail)
      catalog.value = await list()
    }
    if (!silent) notify('已刷新笔记版本')
  } catch (cause) {
    if (!silent) error(cause)
  } finally { refreshingVersions.value = false }
}

async function refreshStorage() {
  native?.inspectStorage?.()

  const info = await navigator.storage?.estimate?.().catch(() => undefined)
  storageUsage.value = info?.usage || 0
}

async function clearOfflinePictures() {
  if (syncingNotes.value || cachingBatch.value || cachingOffline.value) return
  prompt.value = ''
  try {
    await clearPictures(catalog.value.filter(n => n.cachedBytes).map(n => n.id))
    catalog.value = await list()
    await refreshStorage()
    notify('已清理电脑笔记的离线配图，正文和本机文件已保留')
  } catch (cause) { error(cause) }
}

async function cacheNoteDetailToPhone(detail: RemoteNoteDetail, budget?: { remaining: number }) {
  if (!detail.markdown?.trim() || detail.status !== 'SUCCESS') throw new Error('这篇笔记还没有可保存的正文')
  const session = connection
  const old = cachedByRemoteId.value.get(detail.id)
  if (old?.pending) throw new Error('本机有待同步的改动，请先同步，避免覆盖')
  // 旧缓存无基线，首次关联时保留原版，不用电脑内容覆盖。
  const existing = old?.revision ? old : undefined
  const local = existing ? await read(existing.id) : undefined
  const pictures: Record<string, string> = {}
  const { versions, active, incomplete } = readVersion(detail)
  if (incomplete) throw new Error('部分版本缺少正文，请刷新后再缓存')
  const paths = new Set(extractRemoteMediaPaths(detail.markdown))
  for (const version of versions) {
    if (version.id !== active && version.markdown) extractRemoteMediaPaths(version.markdown).forEach(path => paths.add(path))
  }
  let bytes = existing?.cachedBytes || 0
  for (const path of paths) {
    if (session !== connection) throw new Error('连接已更改，请重新保存')
    const cached = local?.pictures?.[path]
    if (cached) pictures[path] = cached
    else if (budget && budget.remaining > 0 && bytes < 8 * 1048576) {
      try {
        const src = await fetchMediaDataUrl(path, Math.min(budget.remaining, 8 * 1048576 - bytes))
        const added = pictureSize(src)
        if (bytes + added <= 8 * 1048576 && added <= budget.remaining) {
          pictures[path] = src
          bytes += added
          budget.remaining -= added
        }
      } catch { /* 单张配图失败仍可离线阅读正文 */ }
    }
  }
  if (session !== connection) throw new Error('连接已更改，请重新保存')

  const parsedCreated = detail.created_at ? Date.parse(detail.created_at) : NaN
  const entry: Entry = {
    id: existing?.id || crypto.randomUUID(),
    remoteId: detail.id,
    video_id: detail.video_id || local?.video_id,
    createdAt: Number.isFinite(parsedCreated) ? parsedCreated : local?.createdAt,
    workspace: workspace.value || undefined,
    revision: detail.revision,
    stamp: detail.stamp,
    title: detail.title || '未命名笔记',
    topic: detail.topic ?? pcGroupName(detail.group_id),
    updated: Date.now(),
    source: local?.source || platformName(detail.platform),
    media: local?.media,
    body: detail.markdown,
    active_version_id: active,
    versions: versions.length ? versions : undefined,
    pictures,
    segments: detail.transcript?.segments ?? [],
  }
  await save([entry], [], existing)
  if (current.value?.id === entry.id && !editing.value) current.value = entry
  return budget ? paths.size - Object.keys(pictures).length : 0
}

function chooseCache(batch: boolean) {
  cacheBatch.value = batch
  includeImages.value = false
  prompt.value = 'cache'
}

async function cacheOffline() {
  if (cachingBatch.value || cachingOffline.value || syncingNotes.value || !pcConnected.value) return
  const batch = cacheBatch.value
  const items = batch ? filteredPcNotes.value.filter(n => {
    const cached = cachedByRemoteId.value.get(n.id)
    return n.status === 'SUCCESS' && (!cached || (includeImages.value && !cached.cachedBytes && !cached.pending))
  }) : remoteCurrent.value ? [remoteCurrent.value] : []
  prompt.value = ''
  if (!items.length) return notify('当前没有需要保存的笔记')
  cachingBatch.value = batch
  cachingOffline.value = !batch
  const budget = includeImages.value ? { remaining: remainingImages.value } : undefined
  let missed = 0
  let failed = 0
  const session = connection
  try {
    for (let i = 0; i < items.length; i++) {
      if (session !== connection) throw new Error('连接已更改，离线保存已停止')
      progress.value = [`正在保存第 ${i + 1} / ${items.length} 篇`, Math.round(i * 100 / items.length)]
      try {
        const detail = await getRemoteNote(items[i].id)
        if (session !== connection) throw new Error('电脑连接已变化')
        missed += await cacheNoteDetailToPhone(detail, budget)
      } catch (cause) {
        if (!batch) throw cause
        failed++
      }
    }
    notify(`已保存 ${items.length - failed} 篇` + (failed ? `，${failed} 篇未保存` : '') + (missed ? `，${missed} 张配图未缓存` : ''))
  } catch (cause) { error(cause) }
  finally {
    cachingBatch.value = cachingOffline.value = false
    progress.value = undefined
    catalog.value = await list()
  }
}

function setReceive(enabled: boolean) {
  receiveNew.value = enabled
  localStorage.setItem('mozhou-receive', enabled ? 'on' : 'off')
  if (enabled) void syncPcWorkspace(true)
}

function setAutoSync(enabled: boolean) {
  autoPair.value = enabled ? workspace.value : ''
  if (autoPair.value) localStorage.setItem('mozhou-sync-pair', autoPair.value)
  else localStorage.removeItem('mozhou-sync-pair')
  syncStatus.value = ''
  if (enabled) void syncPcWorkspace(true)
}

async function pushToPc(row: Summary, copy = false) {
  const session = connection
  const pair = workspace.value
  const note = await read(row.id)
  if (!pair || session !== connection || (note.workspace && note.workspace !== pair && !copy)) {
    throw new Error('配对已变化，请重新确认')
  }
  const retryKey = `mozhou-copy-${pair}-${note.id}`
  const localId = copy ? localStorage.getItem(retryKey) || crypto.randomUUID() : note.id
  if (copy) localStorage.setItem(retryKey, localId)
  const data = await pcApi<{ id: string; revision: string; stamp: string }>('POST', '/api/companion/sync', {
    workspace: pair,
    local_id: localId,
    task_id: copy ? undefined : note.remoteId,
    revision: copy ? undefined : note.revision,
    title: note.title, topic: note.topic, markdown: note.body,
  })
  if (session !== connection) throw new Error('配对已变化，请核对电脑记录')
  const updated = { ...note, remoteId: data.id, revision: data.revision, stamp: data.stamp, workspace: pair, pending: false }
  if (copy) {
    delete updated.active_version_id
    delete updated.versions
  }
  await save([updated], [], row)
  if (copy) localStorage.removeItem(retryKey)
  conflictIds.value.delete(row.id)
  if (current.value?.id === row.id && !editing.value) current.value = updated
}

async function syncCurrent() {
  const row = catalog.value.find(n => n.id === current.value?.id)
  if (!row || syncingNotes.value || !pcConnected.value) return
  syncingNotes.value = true
  prompt.value = ''
  try {
    await pushToPc(row, syncCopy.value)
    catalog.value = await list()
    await syncPcWorkspace(true, false)
    notify('已将文字同步到电脑笔记库')
  } catch (cause) {
    if ([404, 409].includes((cause as { code: number }).code)) conflictIds.value.add(row.id)
    error(cause)
  } finally { syncingNotes.value = false }
}

function chooseSync() {
  const note = current.value
  if (!note) return
  syncCopy.value = !!note.remoteId && (!note.revision || note.workspace !== workspace.value ||
    conflictIds.value.has(note.id) || !pcNotes.value.some(n => n.id === note.remoteId))
  prompt.value = 'sync'
}

async function reconcileNotes(manual = false) {
  if (syncingNotes.value || progress.value || editing.value || selecting.value || prompt.value || deleting.value) return
  const session = connection
  const pair = workspace.value
  if (!pair || !pcConnected.value) return
  const key = 'mozhou-received-' + pair
  const saved = localStorage.getItem(key)
  const { seen, fresh } = incomingNotes(pcNotes.value, saved)
  const remote = new Map(pcNotes.value.map(n => [n.id, n]))
  const downloading = () => manual || receiveNew.value
  const interrupted = () => session !== connection || document.hidden || editing.value || deleting.value || selecting.value || progress.value
  syncingNotes.value = true
  let pushed = 0, pulled = 0, failed = 0
  async function receive(id: string) {
    const detail = await getRemoteNote(id)
    if (interrupted() || !downloading()) return false
    // 队列状态可能早于正文落盘，只延后当前笔记。
    if (!detail.markdown?.trim() || detail.status !== 'SUCCESS') {
      failed++
      return false
    }
    await cacheNoteDetailToPhone(detail)
    pulled++
    return true
  }
  try {
    for (const row of catalog.value) {
      if (interrupted()) break
      const pc = remote.get(row.remoteId || '')
      const action = syncAction(row, pc, pcGroupName(pc?.group_id), pair)
      if (row.pending && row.workspace === pair && row.remoteId && !pc) conflictIds.value.add(row.id)
      if (action === 'skip' || conflictIds.value.has(row.id)) continue
      try {
        if (action === 'push' && autoPair.value === pair) {
          await pushToPc(row)
          pushed++
        } else if (action === 'pull' && pc && downloading()) {
          await receive(pc.id)
        }
      } catch (cause) {
        const code = (cause as {code?: number}).code
        if (action === 'push' && (code === 409 || code === 404)) conflictIds.value.add(row.id)
        else {
          failed++
          if (!code) break
        }
      }
    }
    if (pushed) catalog.value = await list()
    for (const pc of fresh.reverse()) {
      if (interrupted() || !downloading()) break
      if (cachedByRemoteId.value.has(pc.id)) {
        seen.add(pc.id)
        continue
      }
      try {
        if (await receive(pc.id)) seen.add(pc.id)
      } catch (cause) {
        failed++
        if (!(cause as {code?: number}).code) break
      }
    }
    if (pulled) catalog.value = await list()
    if (session !== connection) return
    const snapshot = JSON.stringify([...seen])
    if (snapshot !== saved) localStorage.setItem(key, snapshot)
    if (pushed) await syncPcWorkspace(true, false)
    syncStatus.value = conflictIds.value.size ? `${conflictIds.value.size} 篇有冲突，请在本机笔记库核对` :
      failed ? '部分内容未同步，下次连接时重试' : `上次检查 ${new Date().toLocaleTimeString('zh-CN')}`
    if (pulled) notify(`已同步 ${pulled} 篇笔记，可离线阅读`)
    else if (manual) notify(syncStatus.value)
  } catch (cause) {
    syncStatus.value = '同步中断，已保存的笔记仍可阅读'
    if (manual) error(cause)
  } finally { syncingNotes.value = false }
}


const activeAiPreset = computed(() => MOBILE_AI_PRESETS.find(p => p.id === aiFormPreset.value) || MOBILE_AI_PRESETS[0])
const canUsePcChat = computed(() => Boolean(remoteCurrent.value && pcConnected.value && !reading.value.preview))
const pcChatModelLabel = computed(
  () => pcInfo.value?.chat_model_name || pcInfo.value?.default_model_name || '电脑默认模型',
)

function isLocalAiHost(rawBaseUrl: string): boolean {
  try {
    const endpoint = resolveChatCompletionsUrl(rawBaseUrl)
    const host = new URL(endpoint).hostname.toLowerCase()
    return (
      host === 'localhost' ||
      host === '127.0.0.1' ||
      /^10\.\d+\.\d+\.\d+$/.test(host) ||
      /^192\.168\.\d+\.\d+$/.test(host) ||
      /^172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+$/.test(host) ||
      /^100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+$/.test(host)
    )
  } catch {
    return false
  }
}

function syncAiFormFromConfig() {
  aiFormPreset.value = aiConfig.value.preset || 'deepseek'
  aiFormBaseUrl.value = aiConfig.value.baseUrl || 'https://api.deepseek.com/v1'
  aiFormModel.value = aiConfig.value.model || 'deepseek-chat'
  aiFormKey.value = ''
}

function loadAiConfig() {
  if (native?.getAiConfig) {
    try {
      const parsed = JSON.parse(native.getAiConfig()) as Partial<MobileAiConfig>
      aiConfig.value = {
        preset: parsed.preset || 'deepseek',
        baseUrl: parsed.baseUrl || 'https://api.deepseek.com/v1',
        model: parsed.model || 'deepseek-chat',
        configured: Boolean(parsed.configured),
        maskedKey: parsed.maskedKey || '',
      }
      syncAiFormFromConfig()
    } catch {
      // ignore
    }
    return
  }

  try {
    const raw = sessionStorage.getItem(WEB_AI_STORAGE_KEY)
    if (!raw) return
    const saved = JSON.parse(raw) as { preset?: string; baseUrl?: string; model?: string; apiKey?: string }
    const baseUrl = (saved.baseUrl || 'https://api.deepseek.com/v1').trim()
    const model = (saved.model || 'deepseek-chat').trim()
    const key = (saved.apiKey || '').trim()
    const configured = Boolean(baseUrl && model && (key || isLocalAiHost(baseUrl)))
    webAiKey.value = key
    aiConfig.value = {
      preset: saved.preset || 'custom',
      baseUrl,
      model,
      configured,
      maskedKey: maskApiKey(key),
    }
    syncAiFormFromConfig()
  } catch {
    // ignore
  }
}

function onSelectAiPreset() {
  aiStatusMsg.value = ''
  const found = MOBILE_AI_PRESETS.find(p => p.id === aiFormPreset.value)
  if (found && found.id !== 'custom') {
    aiFormBaseUrl.value = found.baseUrl
    aiFormModel.value = found.defaultModel
  }
}

async function pasteAiKey() {
  const clip = await readClipboardText()
  if (!clip) {
    notify('剪贴板为空，请先复制 API Key')
    return
  }
  aiFormKey.value = clip
  aiStatusMsg.value = ''
}

function openExternalUrl(url: string) {
  if (!url) return
  if (native?.openExternal) {
    native.openExternal(url)
  } else {
    window.open(url, '_blank', 'noopener,noreferrer')
  }
}

function openAiKeyPage() {
  openExternalUrl(activeAiPreset.value.keyUrl || '')
}

function openAiSheet() {
  syncAiFormFromConfig()
  aiStatusMsg.value = ''
  aiStatusError.value = false
  prompt.value = 'ai'
}

function startDirectAiStream(options: {
  messages: Array<{ role: 'system' | 'user' | 'assistant'; content: string }>
  maxTokens?: number
  onDelta: (delta: { content?: string; reasoning?: string }) => void
}): { promise: Promise<void>; cancel: () => void } {
  if (native?.aiAsk) {
    const reqId = `ai-${++reqSeq}-${Date.now()}`
    let settled = false
    let resolveFn: () => void = () => {}
    const promise = new Promise<void>((resolve, reject) => {
      resolveFn = resolve
      pendingAiStreams.set(reqId, {
        onLines: rawLines => {
          for (const line of rawLines.split(/\r?\n/)) {
            const parsed = parseSseDeltaLine(line)
            if (parsed && (parsed.content || parsed.reasoning)) {
              options.onDelta(parsed)
            }
          }
        },
        resolve: () => {
          settled = true
          resolve()
        },
        reject: err => {
          settled = true
          reject(err)
        },
      })
      native.aiAsk!(
        reqId,
        JSON.stringify({
          body: {
            messages: options.messages,
            stream: true,
            temperature: 0.3,
            ...(options.maxTokens ? { max_tokens: options.maxTokens } : {}),
          },
        }),
      )
    })
    return {
      promise,
      cancel: () => {
        if (settled) return
        settled = true
        pendingAiStreams.delete(reqId)
        native.aiCancel?.(reqId)
        resolveFn()
      },
    }
  }

  const controller = new AbortController()
  const promise = streamBrowserChatCompletion({
    baseUrl: aiConfig.value.baseUrl,
    apiKey: webAiKey.value,
    model: aiConfig.value.model,
    messages: options.messages,
    maxTokens: options.maxTokens,
    signal: controller.signal,
    onDelta: options.onDelta,
  }).catch(err => {
    if (controller.signal.aborted) return
    throw err
  })
  return {
    promise,
    cancel: () => controller.abort(),
  }
}

async function saveAiSettings(andTest = false) {
  if (aiTesting.value) return
  aiStatusMsg.value = ''
  aiStatusError.value = false
  try {
    const cleanBase = aiFormBaseUrl.value.trim().replace(/\/+$/, '')
    resolveChatCompletionsUrl(cleanBase)
    const cleanModel = aiFormModel.value.trim()
    if (!cleanModel) throw new Error('请填写模型名称（如 deepseek-chat）')

    if (native?.setAiConfig) {
      const res = JSON.parse(
        native.setAiConfig(
          JSON.stringify({
            preset: aiFormPreset.value || 'custom',
            baseUrl: cleanBase,
            model: cleanModel,
            apiKey: aiFormKey.value.trim(),
            keepKey: true,
          }),
        ),
      ) as { ok?: boolean; error?: string; config?: MobileAiConfig }
      if (!res.ok) throw new Error(res.error || 'AI 配置保存失败')
      if (res.config) aiConfig.value = res.config
    } else {
      const finalKey = aiFormKey.value.trim() || webAiKey.value
      if (!finalKey && !isLocalAiHost(cleanBase)) {
        throw new Error('请填写 API Key')
      }
      const preset = aiFormPreset.value || 'custom'
      sessionStorage.setItem(
        WEB_AI_STORAGE_KEY,
        JSON.stringify({ preset, baseUrl: cleanBase, model: cleanModel, apiKey: finalKey }),
      )
      webAiKey.value = finalKey
      aiConfig.value = {
        preset,
        baseUrl: cleanBase,
        model: cleanModel,
        configured: true,
        maskedKey: maskApiKey(finalKey),
      }
    }
    aiFormKey.value = ''
    chatMode.value = 'direct'

    if (!andTest) {
      aiStatusError.value = false
      aiStatusMsg.value = `已保存直连配置（${aiConfig.value.model}）`
      notify(`已保存手机直连 AI（${aiConfig.value.model}）`)
      if (prompt.value === 'ai') prompt.value = ''
      return
    }

    aiTesting.value = true
    const t0 = performance.now()
    let sample = ''
    let firstTokenMs = 0
    let timedOut = false
    const handle = startDirectAiStream({
      messages: [{ role: 'user', content: '请只回复“连接正常”四个字' }],
      maxTokens: 20,
      onDelta: delta => {
        if (!firstTokenMs && (delta.content || delta.reasoning)) {
          firstTokenMs = Math.max(1, Math.round(performance.now() - t0))
        }
        if (delta.content) sample += delta.content
      },
    })
    activeTestCancel = handle.cancel
    const timeoutId = window.setTimeout(() => {
      timedOut = true
      handle.cancel()
    }, 20000)
    try {
      await handle.promise
    } finally {
      window.clearTimeout(timeoutId)
      activeTestCancel = null
    }
    if (timedOut && !firstTokenMs) {
      throw new Error('连接测试超时（20 秒无响应），请检查网络或接口地址')
    }
    const elapsed = firstTokenMs || Math.max(1, Math.round(performance.now() - t0))
    const preview = sample.replace(/\s+/g, ' ').trim().slice(0, 24) || '已响应'
    aiStatusError.value = false
    aiStatusMsg.value = `连接成功 · 首字延迟 ${elapsed} ms（${preview}）`
    notify(`AI 直连测试通过（首字 ${elapsed} ms）`)
  } catch (cause) {
    aiStatusError.value = true
    aiStatusMsg.value = cause instanceof Error ? cause.message : String(cause)
    notify(aiStatusMsg.value)
  } finally {
    aiTesting.value = false
  }
}

function clearAiSettings() {
  stopActiveChat(true)
  activeTestCancel?.()
  activeTestCancel = null
  if (native?.setAiConfig) {
    try {
      const res = JSON.parse(native.setAiConfig(JSON.stringify({ clear: true }))) as { config?: MobileAiConfig }
      if (res.config) aiConfig.value = res.config
    } catch {
      // ignore
    }
  } else {
    sessionStorage.removeItem(WEB_AI_STORAGE_KEY)
    webAiKey.value = ''
    aiConfig.value = {
      preset: 'deepseek',
      baseUrl: 'https://api.deepseek.com/v1',
      model: 'deepseek-chat',
      configured: false,
      maskedKey: '',
    }
  }
  syncAiFormFromConfig()
  aiStatusError.value = false
  aiStatusMsg.value = '已清除本机保存的 AI API Key'
  if (canUsePcChat.value) chatMode.value = 'pc'
  notify('已清除本机 AI 密钥')
}

function renderChatMarkdown(content: string): string {
  return DOMPurify.sanitize(renderer.render(content || ''), SANITIZE_OPTS)
}

function stopActiveChat(silent = false) {
  if (activeChatCancel) {
    const cancel = activeChatCancel
    activeChatCancel = null
    chatCanStop.value = false
    cancel()
  } else {
    chatCanStop.value = false
  }
  for (const msg of chatHistory.value) {
    if (msg.streaming) {
      msg.streaming = false
      if (!msg.content.trim() && !silent) {
        msg.content = '（已停止回答）'
      }
    }
  }
  chatAsking.value = false
  if (!silent) notify('已停止生成')
}

async function askNoteQuestion(presetQuestion?: string) {
  const q = (typeof presetQuestion === 'string' ? presetQuestion : chatQuestion.value).trim()
  const hasNote = Boolean(remoteCurrent.value || current.value)
  if (!q || !hasNote || chatAsking.value) return

  const usePc = chatMode.value === 'pc' && canUsePcChat.value
  if (!usePc && !aiConfig.value.configured) {
    openAiSheet()
    notify('请先配置手机直连 AI API Key')
    return
  }

  // 切换笔记会创建新的对话，迟到的回复只属于提问时的那一篇。
  const history = chatHistory.value
  const priorTurns = history
    .filter(m => !m.error && m.content.trim())
    .map(m => ({ role: m.role, content: m.content }))

  history.push({ role: 'user', content: q })
  if (typeof presetQuestion !== 'string' || chatQuestion.value.trim() === q) {
    chatQuestion.value = ''
  }
  chatAsking.value = true

  if (usePc && remoteCurrent.value) {
    const detail = remoteCurrent.value
    const pid = pcInfo.value?.chat_provider_id || pcInfo.value?.default_provider_id || 'agy'
    const mname = pcInfo.value?.chat_model_name || pcInfo.value?.default_model_name || 'agy-default'
    try {
      const res = await pcApi<{ answer: string; sources?: Array<{ label?: string; snippet?: string }> }>('POST', '/api/chat/ask', {
        task_id: detail.id,
        question: q,
        history: priorTurns,
        provider_id: pid,
        model_name: mname,
      })
      history.push({
        role: 'assistant',
        content: res.answer || '未获取到回答',
        sources: res.sources || [],
      })
    } catch (cause) {
      history.push({
        role: 'assistant',
        error: true,
        content: `电脑端问答未完成：${cause instanceof Error ? cause.message : String(cause)}`,
      })
    } finally {
      if (history === chatHistory.value) chatAsking.value = false
    }
    return
  }

  const segments = remoteCurrent.value?.transcript?.segments ?? current.value?.segments
  const topicName = remoteCurrent.value
    ? pcGroupName(remoteCurrent.value.group_id)
    : current.value?.topic
  const { messages, sources } = buildMobileNoteMessages({
    title: activeTitle.value,
    topic: topicName,
    markdown: reading.value.body,
    segments,
    plainMediaText: current.value?.media?.text,
    history: priorTurns,
    question: q,
  })

  history.push({
    role: 'assistant',
    content: '',
    reasoning: '',
    streaming: true,
    sources,
  })
  const reply = history[history.length - 1]
  let cancelledByUser = false
  const handle = startDirectAiStream({
    messages,
    onDelta: delta => {
      if (history !== chatHistory.value) return
      if (delta.reasoning) reply.reasoning = (reply.reasoning || '') + delta.reasoning
      if (delta.content) reply.content += delta.content
    },
  })
  chatCanStop.value = true
  activeChatCancel = () => {
    cancelledByUser = true
    handle.cancel()
  }

  try {
    await handle.promise
    if (history === chatHistory.value) {
      reply.streaming = false
      if (!reply.content.trim() && !cancelledByUser) {
        reply.content = reply.reasoning?.trim()
          ? '（模型仅返回了思考过程，未输出正文）'
          : '未获取到模型回复，请检查模型名称是否正确。'
      }
    }
  } catch (cause) {
    if (history === chatHistory.value && !cancelledByUser) {
      reply.streaming = false
      reply.error = true
      const msg = cause instanceof Error ? cause.message : String(cause)
      reply.content = reply.content.trim()
        ? `${reply.content}\n\n> 连接中断：${msg}`
        : `直连问答失败：${msg}`
    }
  } finally {
    if (activeChatCancel) {
      activeChatCancel = null
      chatCanStop.value = false
    }
    if (history === chatHistory.value) chatAsking.value = false
  }
}

async function onReaderArticleClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const anchor = target?.closest<HTMLAnchorElement>('a[data-anchor-target], a[href^="#"]')
  if (anchor) {
    event.preventDefault()
    const raw = anchor.getAttribute('data-anchor-target') ?? (anchor.getAttribute('href') || '').replace(/^#/, '')
    scrollToArticleAnchor(raw, anchor.closest('.article-body') as HTMLElement | null)
    return
  }
  const handled = await handleArticleCodeCopy(event)
  if (handled) return
  const extLink = target?.closest<HTMLAnchorElement>('a[href]')
  if (extLink && native?.openExternal) {
    const href = (extLink.getAttribute('href') || '').trim()
    if (/^https?:\/\//i.test(href)) {
      event.preventDefault()
      native.openExternal(href)
      return
    }
  }
  const img = target?.closest<HTMLImageElement>('img')
  if (img && img.src) {
    lightboxSrc.value = img.currentSrc || img.src
    lightboxCap.value = img.alt || img.closest('figure')?.querySelector('figcaption')?.textContent || ''
  }
}

function toggleBranch(id: string) {
  collapsedBranches.value[id] = !collapsedBranches.value[id]
}

function expandOrCollapseAll(collapse: boolean) {
  const next: Record<string, boolean> = {}
  if (collapse) {
    for (const b of mindmapTree.value.branches) next[b.id] = true
  }
  collapsedBranches.value = next
}

function platformName(raw?: string | null): string {
  const p = (raw || '').toLowerCase()
  if (p === 'bilibili') return 'B 站'
  if (p === 'douyin') return '抖音'
  if (p === 'xiaohongshu') return '小红书'
  if (p === 'youtube') return 'YouTube'
  if (p === 'kuaishou') return '快手'
  if (p === 'local') return '本地媒体'
  if (p === 'mobile') return '本机笔记'
  return raw || '云端笔记'
}

function remoteStatusLabel(raw?: string | null): string {
  const s = (raw || '').toUpperCase()
  if (s === 'SUCCESS') return '已完成'
  if (s === 'PREPARED') return '待精写'
  if (s === 'FAILED') return '失败'
  if (s === 'TRANSCRIBING') return '转写中'
  if (s === 'VISUAL_ANALYZING') return '画面识别中'
  if (s === 'SUMMARIZING') return '撰写中'
  if (s === 'DOWNLOADING') return '下载中'
  return '排队中'
}

async function show(id: string, preserveTab = false) {
  const prevTab = readerTab.value
  try {
    remoteCurrent.value = undefined
    current.value = await read(id)
    if (receiveNew.value && !current.value.versions?.length) void refreshVersions(true)
    if (
      preserveTab &&
      (prevTab === 'mindmap' ||
        prevTab === 'chat' ||
        (prevTab === 'organized' && Boolean(current.value.segments?.length || current.value.media?.text)))
    ) {
      readerTab.value = prevTab
    } else {
      readerTab.value = 'body'
    }
    stopActiveChat(true)
    chatHistory.value = []
    chatQuestion.value = ''
    collapsedBranches.value = {}
    lightboxSrc.value = ''
    top()
  } catch (e) {
    error(e)
  }
}

function edit() {
  if (reading.value.preview) return
  const old = current.value
  editing.value = old ? { ...old, media: old.media && { ...old.media } } : draft(topic.value === '__standalone__' ? '' : topic.value)
  remoteCurrent.value = undefined
  top()
}

async function write(entries: Entry[]) {
  await save(entries)
  catalog.value = await list()
  editing.value = undefined
  remoteCurrent.value = undefined
  current.value = entries.length === 1 ? entries[0] : undefined
  readerTab.value = 'body'
  collapsedBranches.value = {}
  if (entries.length > 1) {
    librarySource.value = 'local'
    go(1, entries[0].topic)
    notify('已导入 ' + entries.length + ' 篇笔记')
  }
  top()
}

async function commit() {
  if (!editing.value) return
  const { title, body, topic: name } = editing.value
  if (!body.trim()) return notify('请先写下笔记内容')
  const entry: Entry = {
    ...toRaw(editing.value),
    title: title.trim() || body.replace(/^#+\s*/, '').slice(0, 30),
    topic: name.trim(),
    body: body.trim(),
    updated: Date.now(),
  }
  if (!current.value && autoSync.value) entry.workspace = autoPair.value
  if (entry.workspace) entry.pending = true
  try {
    await write([entry])
    notify(entry.pending && autoSync.value ? '已保存，连接电脑后同步' : '已保存到本机')
    if (entry.pending && pcConnected.value && autoSync.value) void reconcileNotes()
  } catch (e) {
    error(e)
  }
}

const onPc = computed(() => librarySource.value === 'pc' && pcConnected.value)
const libraryPage = ref(1)
const pageSize = 40
const tablet = window.matchMedia('(min-width: 940px)')
const wide = ref(tablet.matches)
function resizeReader() { wide.value = tablet.matches }

const episodeContext = computed<EpisodeNeighbors<RemoteNoteSummary | Summary>>(() => {
  if (remoteCurrent.value) {
    return remoteEpisodeContext(pcNotes.value, remoteCurrent.value)
  }
  if (current.value) {
    return localEpisodeContext(catalog.value, current.value)
  }
  return { items: [], index: -1, prev: undefined, next: undefined }
})

const episodeScopeLabel = computed(() => {
  if (remoteCurrent.value) return pcGroupName(remoteCurrent.value.group_id) || '单条视频'
  if (current.value) return current.value.topic || '未分组'
  return '当前专题'
})

const filteredEpisodeItems = computed(() => {
  const q = episodeSearch.value.trim().toLowerCase()
  const rows = episodeContext.value.items.map((item, idx) => ({ item, index: idx + 1 }))
  if (!q) return rows
  return rows.filter(({ item, index }) => {
    const short = formatMobileEpisodeTitle(item.title, item.video_id).toLowerCase()
    const raw = (item.title || '').toLowerCase()
    return short.includes(q) || raw.includes(q) || String(index) === q || `p${index}` === q || `p0${index}` === q
  })
})

watch(prompt, val => {
  if (val === 'episodes') {
    episodeSearch.value = ''
    void nextTick(() => {
      epListEl.value?.querySelector<HTMLElement>('[aria-current="true"]')?.scrollIntoView({ block: 'center' })
    })
  }
})

async function jumpToEpisode(target?: RemoteNoteSummary | Summary) {
  if (!target || loadingRemoteNote.value) return
  if (prompt.value === 'episodes') prompt.value = ''
  if ('status' in target) {
    await openRemoteNote(target, true)
  } else {
    await show(target.id, true)
  }
}

const nearby = computed(() => {
  if (episodeContext.value.items.length > 1 && episodeContext.value.index >= 0) {
    const rows = episodeContext.value.items
    const index = episodeContext.value.index
    const start = Math.min(Math.max(0, index - 10), Math.max(0, rows.length - pageSize))
    return rows.slice(start, start + pageSize)
  }
  const remote = remoteCurrent.value
  const local = current.value
  const rows = remote ? filteredPcNotes.value : visibleLocal.value
  const index = rows.findIndex(item => item.id === (remote?.id ?? local?.id))
  const start = Math.min(Math.max(0, index - 10), Math.max(0, rows.length - pageSize))
  return rows.slice(start, start + pageSize).filter(item => !('status' in item) || item.status === 'SUCCESS')
})
const pageCount = computed(() => Math.max(1, Math.ceil((onPc.value ? filteredPcNotes.value : visibleLocal.value).length / pageSize)))
watch([query, topic, onPc, tab], () => { libraryPage.value = 1 })
watch(pageCount, count => { libraryPage.value = Math.min(libraryPage.value, count) })

function pageOf<T>(rows: T[]) {
  const start = (libraryPage.value - 1) * pageSize
  return rows.slice(start, start + pageSize)
}

function turnPage(delta: number) {
  libraryPage.value += delta
  top()
}
const visibleIds = computed(() => (onPc.value ? filteredPcNotes.value.filter(deletable) : visibleLocal.value).map(n => n.id))
const allSelected = computed(() => visibleIds.value.length > 0 && visibleIds.value.every(id => selected.value.has(id)))
const activeFolder = computed(() => activeTopics.value.find(group => group.name === topic.value))

const completedPcNotes = computed(() => pcNotes.value.filter(n => n.status === 'SUCCESS'))
const ungroupedCompletedCount = computed(() => completedPcNotes.value.filter(n => !n.group_id).length)
const pcGroupCompletedCount = computed(() => {
  const counts = new Map<string, number>()
  for (const n of completedPcNotes.value) {
    if (n.group_id) counts.set(n.group_id, (counts.get(n.group_id) || 0) + 1)
  }
  return counts
})
const selectedCompletedPcIds = computed(() =>
  filteredPcNotes.value.filter(n => selected.value.has(n.id) && n.status === 'SUCCESS').map(n => n.id),
)
const rewriteCandidates = computed(() => rewriteCandidatesForScope(pcNotes.value, rewriteScope.value))
const rewriteAllSelected = computed(
  () => rewriteCandidates.value.length > 0 && rewriteCandidates.value.every(n => rewriteSelectedIds.value.has(n.id)),
)
const rewriteSelectedCount = computed(
  () => rewriteCandidates.value.filter(n => rewriteSelectedIds.value.has(n.id)).length,
)
const rewriteActiveCount = computed(
  () => (rewriteSnapshot.value?.items || []).filter(i => i.status === 'queued' || i.status === 'running').length,
)
const rewriteQueuedCount = computed(
  () => (rewriteSnapshot.value?.items || []).filter(i => i.status === 'queued').length,
)
const rewriteFinishedCount = computed(
  () => (rewriteSnapshot.value?.items || []).filter(i => i.status === 'done' || i.status === 'skipped' || i.status === 'failed').length,
)

function selectRewriteScope(scopeId: string) {
  rewriteScope.value = scopeId
  const candidates = rewriteCandidatesForScope(pcNotes.value, scopeId)
  rewriteSelectedIds.value = new Set(candidates.map(n => n.id))
}

function toggleRewriteNote(id: string) {
  if (rewriteSelectedIds.value.has(id)) rewriteSelectedIds.value.delete(id)
  else rewriteSelectedIds.value.add(id)
}

function rewriteSelectAll() {
  for (const n of rewriteCandidates.value) rewriteSelectedIds.value.add(n.id)
}

function rewriteInvertSelection() {
  for (const n of rewriteCandidates.value) {
    if (rewriteSelectedIds.value.has(n.id)) rewriteSelectedIds.value.delete(n.id)
    else rewriteSelectedIds.value.add(n.id)
  }
}

function rewriteClearSelection() {
  for (const n of rewriteCandidates.value) rewriteSelectedIds.value.delete(n.id)
}

function openRewriteSheet(fromSelection = false) {
  if (!pcConnected.value) {
    prompt.value = 'pair'
    return
  }
  const preferredStyle = pcInfo.value?.default_style || 'skill'
  if (styles.value.some(s => s.value === preferredStyle)) rewriteStyle.value = preferredStyle
  rewriteForce.value = false

  const defaultScope = activeFolder.value
    ? activeFolder.value.id
    : topic.value === '__standalone__'
      ? 'ungrouped'
      : 'all'

  if (fromSelection && selectedCompletedPcIds.value.length) {
    rewriteScope.value = defaultScope
    rewriteSelectedIds.value = new Set(selectedCompletedPcIds.value)
  } else {
    selectRewriteScope(defaultScope)
  }
  prompt.value = 'rewrite'
}

async function pollRewriteStatus(silent = true) {
  window.clearTimeout(rewritePollTimer)
  if (!pcConnected.value) return
  const wasActive = rewriteActiveCount.value > 0
  try {
    const snap = await pcApi<MobileRewriteBatchSnapshot>('GET', '/api/notes/batch-rewrite')
    rewriteSnapshot.value = snap?.items?.length ? snap : null
    const stillActive = (snap?.items || []).some(i => i.status === 'queued' || i.status === 'running')
    if (stillActive) {
      rewritePollTimer = window.setTimeout(() => {
        void pollRewriteStatus(true)
      }, 2500)
    } else if (wasActive && snap?.items?.length) {
      const done = snap.items.filter(i => i.status === 'done').length
      const failed = snap.items.filter(i => i.status === 'failed').length
      await syncPcWorkspace(true)
      if (remoteCurrent.value && snap.items.some(i => i.id === remoteCurrent.value?.id && i.status === 'done')) {
        void refreshVersions(true)
      }
      notify(`批量转「${snap.style_label || snap.style}」完成：成功 ${done} 篇` + (failed ? `，失败 ${failed} 篇` : ''))
    }
  } catch (cause) {
    if (!silent) error(cause)
  }
}

async function submitBatchRewrite() {
  if (rewriteSubmitting.value || !pcConnected.value) return
  const ids = rewriteCandidates.value.filter(n => rewriteSelectedIds.value.has(n.id)).map(n => n.id)
  if (!ids.length) {
    notify('请至少勾选一篇已完成的笔记')
    return
  }
  rewriteSubmitting.value = true
  try {
    const snap = await pcApi<MobileRewriteBatchSnapshot>('POST', '/api/notes/batch-rewrite', {
      style: rewriteStyle.value,
      group_id: rewriteScope.value,
      note_ids: ids,
      include_visual: true,
      force_regenerate: rewriteForce.value,
      provider_id: pcInfo.value?.default_provider_id || undefined,
      model_name: pcInfo.value?.default_model_name || undefined,
    })
    rewriteSnapshot.value = snap
    prompt.value = ''
    if (selecting.value) exitSelection()
    notify(`已开始批量转换 ${ids.length} 篇笔记`)
    void pollRewriteStatus(true)
  } catch (cause) {
    error(cause)
  } finally {
    rewriteSubmitting.value = false
  }
}

async function cancelBatchRewrite() {
  if (rewriteCancelling.value || !pcConnected.value) return
  rewriteCancelling.value = true
  try {
    const snap = await pcApi<MobileRewriteBatchSnapshot & { cancelled?: number }>('DELETE', '/api/notes/batch-rewrite')
    rewriteSnapshot.value = snap?.items?.length ? snap : null
    notify(`已取消 ${snap?.cancelled ?? 0} 篇排队中的转换任务`)
    void pollRewriteStatus(true)
  } catch (cause) {
    error(cause)
  } finally {
    rewriteCancelling.value = false
  }
}

function exitSelection() {
  selecting.value = false
  selected.value.clear()
}

watch(onPc, () => {
  exitSelection()
  topic.value = ''
  if (prompt.value === 'delete' && !deleting.value) prompt.value = ''
}, { flush: 'sync' })

function toggleIds(ids: string[], checked: boolean) {
  for (const id of ids) {
    if (checked) selected.value.add(id)
    else selected.value.delete(id)
  }
}

function previewDelete(ids: Set<string>, folder = '', remote = onPc.value) {
  try {
    const plan = remote ? deletionPlan(pcNotes.value, pcTopics.value, ids, folder) : undefined
    const rows = plan?.rows ?? catalog.value.filter(n => ids.has(n.id))
    if ((!plan && !rows.length) || rows.length !== ids.size) throw new Error('笔记已变化，请刷新后重试')
    deletion.value = { rows, plan, folder, connection }
    removeFolders.value = !!folder
    prompt.value = 'delete'
  } catch (e) {
    error(e)
  }
}

function deleteTopic() {
  const group = activeFolder.value
  if (!group || query.value.trim()) return
  const rows = onPc.value ? pcNotes.value.filter(n => n.group_id === group.id) : visibleLocal.value
  previewDelete(new Set(rows.map(n => n.id)), group.name)
}

async function remove() {
  const preview = deletion.value
  if (!preview || deleting.value) return
  deleting.value = true
  try {
    if (preview.plan) {
      if (!pcConnected.value || connection !== preview.connection) throw new Error('电脑连接已变化，请重新确认')
      await pcApi('POST', '/api/notes/batch-delete', preview.plan.payload(removeFolders.value))
      remoteCurrent.value = undefined
      await syncPcWorkspace()
    } else {
      // 手动保存后立刻删除，也不能被下一次自动接收重新下载。
      const removed = new Set(preview.rows.map(n => n.id))
      const byPair = new Map<string, Set<string>>()
      for (const row of catalog.value) {
        if (!removed.has(row.id) || !row.workspace || !row.remoteId) continue
        const key = 'mozhou-received-' + row.workspace
        if (!byPair.has(key)) byPair.set(key, incomingNotes([], localStorage.getItem(key)).seen)
        byPair.get(key)!.add(row.remoteId)
      }
      for (const [key, seen] of byPair) localStorage.setItem(key, JSON.stringify([...seen]))
      await save([], [...removed])
      for (const row of preview.rows) conflictIds.value.delete(row.id)
      catalog.value = await list()
      current.value = undefined
    }
    if (preview.folder || removeFolders.value || !activeFolder.value) topic.value = ''
    exitSelection()
    notify(!preview.rows.length ? '已删除空专题' : `已删除 ${preview.rows.length} ${preview.plan ? '条电脑任务和对应笔记' : '篇本机笔记'}`)
  } catch (e) {
    error(e)
    if (preview.plan) await syncPcWorkspace(true)
  } finally {
    deleting.value = false
    prompt.value = ''
    deletion.value = undefined
  }
}

async function importFiles() {
  const input = documentPicker.value!
  const file = input.files?.[0]
  if (!file) return
  input.value = ''
  try {
    await write(await importDocument(file, topic.value === '__standalone__' ? '' : topic.value))
  } catch (e) {
    error(e)
  }
}

async function sendFile(name: string, bytes: Uint8Array) {
  const blob = new Blob([new Uint8Array(bytes)], { type: 'application/octet-stream' })
  if (native) {
    const reader = new FileReader()
    reader.onload = () => native.save(name, String(reader.result).split(',')[1])
    reader.readAsDataURL(blob)
  } else {
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = name
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 5000)
  }
}

const obsidianSyncingMobile = ref(false)

async function syncNoteToPcObsidian() {
  const targetRemoteId = remoteCurrent.value?.id || current.value?.remoteId
  if (!targetRemoteId || !pcConnected.value || obsidianSyncingMobile.value) return
  obsidianSyncingMobile.value = true
  try {
    const res = await pcApi<{ exported_count: number; image_count: number; vault_name: string }>(
      'POST',
      '/api/obsidian/export',
      { note_id: targetRemoteId },
    )
    const imgPart = res.image_count > 0 ? `（含 ${res.image_count} 张配图）` : ''
    notify(`已导入电脑 Obsidian「${res.vault_name}」${imgPart}`)
  } catch (cause) {
    error(cause)
  } finally {
    obsidianSyncingMobile.value = false
  }
}

function sendNoteToMobileObsidian() {
  const titleText = exportTitle.value || '学习笔记'
  const topicText = remoteCurrent.value
    ? pcGroupName(remoteCurrent.value.group_id)
    : current.value?.topic || ''
  const platformText = remoteCurrent.value
    ? platformName(remoteCurrent.value.platform)
    : current.value?.source || ''
  const rawBody = reading.value.body

  if (!rawBody.trim()) {
    notify('当前笔记尚无正文可导入')
    return
  }

  const payload = buildMobileObsidianPayload({
    title: titleText,
    topic: topicText,
    platform: platformText,
    body: rawBody,
  })

  if (native?.openExternal) {
    const opened = native.openExternal(payload.obsidianUri)
    if (opened) {
      notify(
        payload.strippedImages && !reading.value.preview
          ? '已唤起本机 Obsidian（如需完整原图附件可点「同步电脑 Obsidian」）'
          : '已唤起本机 Obsidian 导入笔记',
      )
      return
    }
  } else if (typeof window !== 'undefined' && !native) {
    const link = document.createElement('a')
    link.href = payload.obsidianUri
    link.style.display = 'none'
    document.body.appendChild(link)
    link.click()
    link.remove()
    notify('已尝试唤起本机 Obsidian')
    return
  }

  const encoder = new TextEncoder()
  void sendFile(`${payload.safeName}-Obsidian.md`, encoder.encode(payload.fullMarkdown))
  notify('未检测到本机版 Obsidian，已导出含 YAML 属性的 Obsidian Markdown 文件')
}

function exportActiveMarkdown() {
  const name = fileName(exportTitle.value) + '.md'
  if (remoteCurrent.value) {
    void sendFile(name, new TextEncoder().encode(reading.value.body))
  } else if (localReading.value) {
    void sendFile(name, markdown(localReading.value))
  }
}

async function backup() {
  try {
    const filtered = tab.value === 1 && librarySource.value === 'local'
    const name = filtered ? fileName(topic.value || '选中笔记') : '墨舟笔记'
    await sendFile(name + '.zip', await archive(filtered ? visibleLocal.value : catalog.value))
  } catch (e) {
    error(e)
  }
}

async function handleIncomingIntent(payload: IncomingIntentPayload) {
  if (editing.value || progress.value || prompt.value || deleting.value || loadingRemoteNote.value || submittingShare.value) {
    incoming.value = payload
    notify('已收到分享，当前操作完成后再打开')
    return
  }
  const uri = pairingUri(payload.uri || payload.text || '')
  if (uri) return offerPairing(uri)
  go(0)
  if (payload.kind === 'media' && payload.file) {
    selectedFile.value = payload.file
    notify('已选好文件，确认发送后才会上传')
  } else if (payload.kind === 'share' && payload.text) {
    selectedFile.value = undefined
    shareUrl.value = payload.text.slice(0, 8192)
    notify('已填入链接，请确认笔记风格')
  }
}

watch([editing, progress, prompt, deleting, loadingRemoteNote, submittingShare], () => {
  if (!incoming.value || editing.value || progress.value || prompt.value || deleting.value || loadingRemoteNote.value || submittingShare.value) return
  const payload = incoming.value
  incoming.value = undefined
  void handleIncomingIntent(payload)
})


window.mozhouEvent = async (type, data) => {
  if (type === 'resume') {
    checkSync()
    return
  }
  if (type === 'api') {
    const env = data as NativeApiEnvelope
    const slot = pendingCalls.get(env.id)
    if (!slot) return
    pendingCalls.delete(env.id)
    window.clearTimeout(slot.timer)
    if (!env.ok) {
      slot.reject(new Error(env.error || '请求电脑工作台失败'))
      return
    }
    try {
      const parsed = JSON.parse(env.raw || 'null')
      if (parsed && typeof parsed === 'object' && 'code' in parsed) {
        if (parsed.code !== 0) {
          slot.reject(Object.assign(new Error(parsed.msg || '操作未成功'), { code: parsed.code }))
        } else {
          slot.resolve(parsed.data)
        }
      } else {
        slot.resolve(parsed)
      }
    } catch (e) {
      slot.reject(e instanceof Error ? e : new Error('响应解析失败'))
    }
    return
  }

  if (type === 'ai') {
    const env = data as NativeAiEnvelope
    const slot = pendingAiStreams.get(env.id)
    if (!slot) return
    if (!env.ok) {
      pendingAiStreams.delete(env.id)
      slot.reject(new Error(env.error || 'AI 问答请求失败'))
      return
    }
    if (env.lines) {
      slot.onLines(env.lines)
    }
    if (env.done) {
      pendingAiStreams.delete(env.id)
      slot.resolve()
    }
    return
  }

  if (type === 'intent') {
    if (data && typeof data === 'object') {
      native?.consumePendingIntent?.()
      await handleIncomingIntent(data as IncomingIntentPayload)
    }
    return
  }

  if (type === 'progress') {
    progress.value = data as [string, number]
    return
  }

  if (type === 'disk') {
    disk.value = data as DiskInfo
    return
  }
  progress.value = undefined
  if (type === 'uploaded') {
    const result = data as { id: string; url: string }
    const file = selectedFile.value
    if (!file || file.id !== result.id || !result.url?.startsWith('/uploads/')) return notify('请重新选择文件')
    selectedFile.value = { ...file, uploaded: result.url }
    await submitShareToPc()
  } else if (type === 'storage') {
    await refreshStorage()
    notify('已清理旧版文件，笔记已保留')
  } else {
    notify(String(data))
  }
}


onMounted(async () => {
  loadAiConfig()
  try {
    catalog.value = await list()
  } catch (e) {
    error(e)
  }

  if (native?.getCompanion) {
    try {
      const saved = JSON.parse(native.getCompanion()) as { url?: string; token?: string }
      if (saved.url && saved.token) {
        pcUrl.value = saved.url
        pcToken.value = saved.token
        if (secureLink.value) readRoute()
        else {
          manualUrl.value = saved.url
          manualToken.value = saved.token
        }
      }
    } catch {
      // ignore
    }
  }

  if (pcUrl.value && pcToken.value) {
    void syncPcWorkspace(true)
  }

  if (native?.consumePendingIntent) {
    const pendingRaw = native.consumePendingIntent()
    if (pendingRaw) {
      try {
        await handleIncomingIntent(JSON.parse(pendingRaw) as IncomingIntentPayload)
      } catch {
        // ignore
      }
    }
  }

  tablet.addEventListener('change', resizeReader)
  document.addEventListener('visibilitychange', checkSync)
  window.addEventListener('online', checkSync)
  let ticks = 0
  pollTimer = window.setInterval(() => {
    if (document.hidden || deleting.value || selecting.value || prompt.value || progress.value || syncingNotes.value) return
    if (!pcUrl.value || pairing.value) return
    ticks++
    if ((pcConnected.value && pcActiveTasks.value.length > 0) || ticks % 3 === 0) {
      // 由电脑生成任务时每 4 秒检查进度，空闲每 12 秒。定期核对外部编辑的正文。
      void syncPcWorkspace(true, true, ticks % 15 !== 0)
    }
  }, 4000)
})

function checkSync() {
  if (!document.hidden && !pairing.value && !deleting.value && !progress.value && !syncingNotes.value) void syncPcWorkspace(true)
}

onBeforeUnmount(() => {
  stopActiveChat(true)
  activeTestCancel?.()
  activeTestCancel = null
  tablet.removeEventListener('change', resizeReader)
  document.removeEventListener('visibilitychange', checkSync)
  window.removeEventListener('online', checkSync)
  window.clearInterval(pollTimer)
  window.clearTimeout(rewritePollTimer)
  window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="phone-app" :class="{ browsing: !isReadingOrEditing(), 'split-reader': wide && !editing && (current || remoteCurrent) && nearby.length > 1 }">
    <!-- 顶栏：墨舟品牌 + 实时电脑连接胶囊 + 搜索与明暗切换 -->
    <header class="phone-bar">
      <template v-if="isReadingOrEditing()">
        <button aria-label="返回" @click="back"><ArrowLeft /></button>
        <strong class="truncate text-[17px]">
          {{ editing ? '写笔记' : remoteCurrent ? '电脑图文笔记' : '本机笔记' }}
        </strong>
        <button v-if="editing" class="save" @click="commit"><Check />保存</button>
        <template v-else-if="remoteCurrent">
          <button
            class="conn-pill is-gold"
            :disabled="cachingOffline || syncingNotes || remoteCurrent.status !== 'SUCCESS'"
            aria-label="离线缓存到本机"
            @click="chooseCache(false)"
          >
            <LoaderCircle v-if="cachingOffline" class="spin" />
            <Check v-else-if="cachedByRemoteId.has(remoteCurrent.id)" />
            <CloudDownload v-else />
            <span>{{ cachedByRemoteId.has(remoteCurrent.id) ? '已缓存' : '离线缓存' }}</span>
          </button>
          <button aria-label="导出 Markdown" @click="exportActiveMarkdown"><Download /></button>
          <button v-if="!secureLink && !reading.preview" aria-label="删除电脑任务和笔记" :disabled="!pcConnected" @click="previewDelete(new Set([remoteCurrent.id]), '', true)"><Trash2 /></button>
        </template>
        <template v-else-if="current">
          <button aria-label="导出 Markdown" @click="exportActiveMarkdown"><Download /></button>
          <button v-if="!reading.preview" aria-label="编辑" @click="edit"><Pencil /></button>
          <button v-if="!reading.preview" aria-label="删除" @click="previewDelete(new Set([current.id]), '', false)"><Trash2 /></button>
        </template>
      </template>

      <template v-else>
        <img src="/brand/mozhou.svg" alt="" width="32" height="32" />
        <strong>墨舟笔记</strong>
        <button
          type="button"
          class="conn-pill"
          :class="pcConnected ? 'is-online' : 'is-offline'"
          @click="prompt = 'pair'"
        >
          <Wifi v-if="pcConnected" />
          <WifiOff v-else />
          <span>{{ pcConnected ? `电脑 ${pcNotes.length}` : '连电脑' }}</span>
        </button>
        <button
          aria-label="搜索笔记"
          @click="go(1); nextTick(() => scroll?.querySelector<HTMLInputElement>('input[type=search]')?.focus())"
        >
          <Search />
        </button>
        <button aria-label="切换明暗" @click="toggleColorMode">
          <Sun v-if="colorMode === 'dark'" />
          <Moon v-else />
        </button>
      </template>
    </header>

    <aside v-if="wide && !editing && (current || remoteCurrent) && nearby.length > 1" class="reader-shelf" aria-label="切换笔记">
      <h2><LibraryBig />{{ topic && topic !== '__standalone__' ? topic : remoteCurrent ? '电脑笔记' : '本机笔记' }}</h2>
      <button v-for="note in nearby" :key="note.id" :aria-current="(remoteCurrent || current)?.id === note.id"
        :disabled="loadingRemoteNote" @click="'status' in note ? openRemoteNote(note) : show(note.id)">
        <span>{{ formatMobileEpisodeTitle(note.title, note.video_id) }}</span>
        <small>{{ 'status' in note ? pcGroupName(note.group_id) || platformName(note.platform) : note.topic || note.source }}
          <VersionCount :count="note.version_count" />
        </small>
      </button>
    </aside>

    <main ref="scroll" class="phone-main">
      <div class="page" :class="{ 'reader-page': isReadingOrEditing(), 'library-page': tab === 1 && !isReadingOrEditing() }">
        <!-- 1. 笔记编辑页 -->
        <section v-if="editing" class="writing">
          <input v-model="editing.title" aria-label="标题" class="title" placeholder="笔记标题" maxlength="120" />
          <input v-model="editing.topic" aria-label="专题" list="topics" placeholder="专题名称（选填）" maxlength="48" />
          <datalist id="topics">
            <option v-for="t in localTopics" :key="t.name" :value="t.name" />
          </datalist>
          <textarea v-model="editing.body" aria-label="笔记正文" placeholder="写下此刻的想法，支持 Markdown…" />
          <template v-if="editing.media">
            <h2>校对转写</h2>
            <textarea v-model="editing.media.text" aria-label="校对转写" placeholder="在这里校对语音识别结果" />
          </template>
        </section>

        <!-- 2. 全功能阅读页（兼容电脑图文笔记 & 本机离线缓存笔记：正文 / 导图 / 整理 / AI问答） -->
        <section v-else-if="remoteCurrent || current" class="reading">
          <div class="paint">
            <small>
              <template v-if="remoteCurrent">
                {{ pcGroupName(remoteCurrent.group_id) || '单条视频' }} · {{ platformName(remoteCurrent.platform) }}
                <template v-if="cachedByRemoteId.has(remoteCurrent.id)"> · 已离线缓存</template>
              </template>
              <template v-else-if="current">
                {{ current.topic || '未分组' }} · {{ current.source }}
              </template>
            </small>
            <div v-if="episodeContext.items.length > 1 && episodeContext.index >= 0" class="ep-top-row">
              <button
                type="button"
                class="ep-pill"
                aria-label="打开选集目录"
                @click="prompt = 'episodes'"
              >
                <ListChecks />
                <span>第 {{ episodeContext.index + 1 }} / {{ episodeContext.items.length }} 篇 · 选集</span>
                <ChevronDown />
              </button>
            </div>
            <h1>{{ activeTitle }}</h1>
            <small v-if="remoteCurrent">
              {{ remoteCurrent.duration ? duration(remoteCurrent.duration) : '' }}
              <template v-if="remoteCurrent.updated_at"> · {{ remoteCurrent.updated_at.slice(0, 16).replace('T', ' ') }}</template>
            </small>
            <small v-else-if="current">
              {{ new Date(current.updated).toLocaleString('zh-CN') }}
              <template v-if="current.media"> · {{ duration(current.media.seconds) }}</template>
            </small>
            <section v-if="remoteCurrent?.status === 'SUCCESS' || current?.remoteId || reading.versions.length"
              class="reader-version" aria-label="笔记版本">
              <div class="version-heading">
                <span><Layers />笔记版本</span>
                <strong v-if="reading.versions.length < 2">{{ versionName(reading.versions[0]) }}</strong>
                <small v-else>{{ reading.versions.length }} 个版本</small>
                <small v-if="reading.preview" aria-live="polite">只读预览</small>
                <small v-else-if="current?.pending">本机草稿</small>
                <button v-if="refreshableNoteId" type="button" aria-label="刷新笔记版本"
                  :disabled="refreshingVersions || syncingNotes || cachingOffline" @click="refreshVersions()">
                  <RefreshCw :class="{ spin: refreshingVersions }" />刷新
                </button>
              </div>
              <div v-if="reading.versions.length > 1" class="version-options" role="group" aria-label="切换笔记版本">
                <button v-for="v in reading.versions" :key="v.id" type="button"
                  :aria-pressed="v.id === reading.selected"
                  @click="previewId = v.id === reading.active ? '' : v.id">
                  <Check v-if="v.id === reading.selected" />
                  {{ versionName(v) }}
                  <small v-if="v.id === reading.active && reading.preview">{{ remoteCurrent ? '电脑当前' : current?.pending ? '草稿' : '可编辑' }}</small>
                </button>
              </div>
              <small v-if="reading.incomplete" class="version-hint">部分版本缺少正文，请连接新版电脑工作台后刷新。</small>
              <small v-else-if="current?.remoteId && !reading.versions.length && !pcConnected" class="version-hint">
                这份缓存没有版本信息，连接电脑后可刷新。
              </small>
            </section>
          </div>

          <!-- 阅读器四视图切换栏 -->
          <div class="reader-subtabs" role="tablist">
            <button :class="{ active: readerTab === 'body' }" @click="readerTab = 'body'">
              <BookOpen />图文正文
            </button>
            <button :class="{ active: readerTab === 'mindmap' }" @click="readerTab = 'mindmap'">
              <GitBranch />思维导图
            </button>
            <button
              v-if="activeOrganized.length || current?.media?.text"
              :class="{ active: readerTab === 'organized' }"
              @click="readerTab = 'organized'"
            >
              <Clock3 />整理 {{ activeOrganized.length || '' }}
            </button>
            <button
              :class="{ active: readerTab === 'chat' }"
              @click="readerTab = 'chat'"
            >
              <MessageSquareText />AI 问答
            </button>
          </div>

          <!-- 子页签 A：图文正文 -->
          <template v-if="readerTab === 'body'">
            <div class="flex flex-wrap gap-2 mb-3">
              <button
                v-if="pcConnected && !secureLink && !reading.preview && !current?.pending && (remoteCurrent?.id || current?.remoteId)"
                type="button"
                class="conn-pill is-online"
                :disabled="obsidianSyncingMobile"
                @click="syncNoteToPcObsidian"
              >
                <LoaderCircle v-if="obsidianSyncingMobile" class="spin" />
                <FolderInput v-else />
                <span>{{ obsidianSyncingMobile ? '正在写入电脑仓库…' : '存入电脑 Obsidian' }}</span>
              </button>
              <button
                type="button"
                class="conn-pill is-offline"
                @click="sendNoteToMobileObsidian"
              >
                <BookOpen />
                <span>唤起本机 Obsidian</span>
              </button>
              <button
                v-if="articleHeadings.length >= 2"
                type="button"
                class="conn-pill is-offline"
                @click="prompt = 'outline'"
              >
                <ListChecks />
                <span>章节目录 ({{ articleHeadings.length }})</span>
              </button>
            </div>
            <button v-if="current && pcConnected && workspace && !reading.preview" class="sub-btn sync-one" :disabled="syncingNotes" @click="chooseSync">
              <RefreshCw />{{ conflictIds.has(current.id) ? '两端内容有变化 · 另存到电脑' : '同步文字到电脑' }}
            </button>
            <article ref="articleEl" class="article-body" v-html="html" @click="onReaderArticleClick"></article>
            <template v-if="current?.media?.frames?.length">
              <h2>视频画面</h2>
              <figure v-for="frame in current.media.frames" :key="frame.seconds">
                <img :src="frame.src" alt="视频画面" loading="lazy" decoding="async" @click="lightboxSrc = frame.src; lightboxCap = duration(frame.seconds)" />
                <figcaption>{{ duration(frame.seconds) }}</figcaption>
              </figure>
            </template>
          </template>

          <!-- 子页签 B：移动端触控知识导图树 -->
          <div v-else-if="readerTab === 'mindmap'" class="mm-mobile-panel">
            <div class="mm-mobile-bar">
              <div class="seg-mini">
                <button :class="{ active: mindmapMode === 'concise' }" @click="mindmapMode = 'concise'">知识精简</button>
                <button :class="{ active: mindmapMode === 'detailed' }" @click="mindmapMode = 'detailed'">完整细节</button>
              </div>
              <div class="mm-mobile-actions">
                <span>{{ mindmapTree.totalNodes }} 节点</span>
                <button type="button" @click="expandOrCollapseAll(false)">全展开</button>
                <button type="button" @click="expandOrCollapseAll(true)">全收起</button>
              </div>
            </div>

            <div v-if="!mindmapTree.branches.length" class="paper empty">
              <p>当前笔记内容较短，暂无章节层级结构。</p>
            </div>
            <div v-else class="mm-branch-list">
              <section
                v-for="(branch, bIdx) in mindmapTree.branches"
                :key="branch.id"
                class="mm-branch-card paper"
                :style="{ borderLeftColor: branch.color }"
              >
                <button
                  type="button"
                  class="mm-branch-head"
                  :disabled="!branch.children.length"
                  :aria-expanded="branch.children.length ? !collapsedBranches[branch.id] : undefined"
                  @click="toggleBranch(branch.id)"
                >
                  <span class="mm-badge" :style="{ background: branch.color }">{{ String(bIdx + 1).padStart(2, '0') }}</span>
                  <strong><MindmapLabel :node="branch" /></strong>
                  <template v-if="branch.children.length">
                    <ChevronDown v-if="!collapsedBranches[branch.id]" />
                    <ChevronRight v-else />
                  </template>
                </button>
                <div v-if="!collapsedBranches[branch.id] && branch.children.length" class="mm-branch-body">
                  <div v-for="child in branch.children" :key="child.id" class="mm-subnode">
                    <div class="mm-subtitle">
                      <i :style="{ background: branch.color }" />
                      <span :class="{ 'mm-code': child.code }"><MindmapLabel :node="child" /></span>
                    </div>
                    <ul v-if="child.children.length" class="mm-leaf-list">
                      <li v-for="leaf in child.children" :key="leaf.id" :class="{ 'mm-code': leaf.code }">
                        <template v-if="leaf.children.length">
                          <strong><MindmapLabel :node="leaf" /></strong>
                          <div v-for="detail in leaf.children" :key="detail.id"><MindmapLabel :node="detail" /></div>
                        </template>
                        <MindmapLabel v-else :node="leaf" />
                      </li>
                    </ul>
                  </div>
                </div>
              </section>
            </div>
          </div>

          <!-- 子页签 C：带时间戳的口播整理 -->
          <div v-else-if="readerTab === 'organized'" class="org-mobile-list">
            <template v-if="activeOrganized.length">
              <div v-for="(item, idx) in activeOrganized" :key="idx" class="org-row paper">
                <span class="org-ts">{{ item.time }}</span>
                <p>{{ item.text }}</p>
              </div>
            </template>
            <div v-else-if="current?.media?.text" class="paper p-4 leading-7 whitespace-pre-wrap text-[14px]">
              {{ current.media.text }}
            </div>
          </div>

          <!-- 子页签 D：手机直连流式 AI 问答 + 电脑端检索问答 -->
          <div v-else-if="readerTab === 'chat'" class="chat-mobile-box">
            <div class="chat-mode-bar">
              <div class="seg-mini" role="group" aria-label="问答模式">
                <button
                  type="button"
                  :class="{ active: chatMode === 'direct' || !canUsePcChat }"
                  @click="chatMode = 'direct'"
                >
                  {{ aiConfig.configured ? `手机直连 · ${aiConfig.model}` : '手机直连' }}
                </button>
                <button
                  v-if="canUsePcChat"
                  type="button"
                  :class="{ active: chatMode === 'pc' && canUsePcChat }"
                  @click="chatMode = 'pc'"
                >
                  电脑端 · {{ pcChatModelLabel }}
                </button>
              </div>
              <div class="chat-mode-actions">
                <button type="button" @click="openAiSheet">
                  <Settings2 />{{ aiConfig.configured ? '换模型' : '配置 API' }}
                </button>
                <button v-if="chatHistory.length && !chatAsking" type="button" @click="chatHistory = []">
                  <Trash2 />清空
                </button>
              </div>
            </div>

            <div v-if="(chatMode === 'direct' || !canUsePcChat) && !aiConfig.configured" class="paper p-4 space-y-2.5">
              <strong class="block text-[14.5px] text-ink">配置手机直连 AI API，流式秒回不绕电脑</strong>
              <p class="text-[13px] leading-6 text-muted">
                支持 DeepSeek、美团 LongCat、硅基流动、阿里云百炼（通义千问）、Google Gemini 及任意 OpenAI 兼容接口。手机直接发起流式请求，无需等待电脑中转，离线阅读本机笔记也能随时提问。
              </p>
              <button type="button" class="primary" @click="openAiSheet">
                <Sparkles /><span>配置手机直连 AI API</span>
              </button>
              <button
                v-if="canUsePcChat"
                type="button"
                class="sub-btn w-full justify-center"
                @click="chatMode = 'pc'"
              >
                暂用电脑端问答（{{ pcChatModelLabel }}）
              </button>
            </div>

            <div v-else-if="!chatHistory.length" class="paper p-4 space-y-2.5">
              <p class="text-[13.5px] leading-6 text-muted">
                <template v-if="chatMode === 'direct' || !canUsePcChat">
                  手机直连 <strong>{{ aiConfig.model }}</strong> 流式秒回，自动结合当前笔记正文与相关时间戳转写。
                </template>
                <template v-else>
                  向电脑端这篇笔记的知识索引提问（当前模型：<strong>{{ pcChatModelLabel }}</strong>）。
                </template>
              </p>
              <div class="chat-quick-chips">
                <button
                  v-for="presetQ in CHAT_QUICK_PROMPTS"
                  :key="presetQ"
                  type="button"
                  :disabled="chatAsking"
                  @click="askNoteQuestion(presetQ)"
                >
                  {{ presetQ }}
                </button>
              </div>
            </div>

            <div
              v-for="(msg, mIdx) in chatHistory"
              :key="mIdx"
              class="chat-bubble"
              :class="[msg.role, { 'is-error': msg.error }]"
            >
              <p v-if="msg.role === 'user'" class="whitespace-pre-wrap leading-7">{{ msg.content }}</p>
              <template v-else>
                <div v-if="msg.streaming && !msg.content && !msg.reasoning" class="chat-thinking">
                  <LoaderCircle class="spin" />
                  <span>正在流式连接 {{ chatMode === 'pc' && canUsePcChat ? pcChatModelLabel : aiConfig.model }}…</span>
                </div>
                <details v-if="msg.reasoning" class="chat-reasoning" :open="msg.streaming && !msg.content">
                  <summary>思考过程{{ msg.streaming && !msg.content ? '（生成中…）' : '' }}</summary>
                  <div class="whitespace-pre-wrap">{{ msg.reasoning }}</div>
                </details>
                <div
                  v-if="msg.content"
                  class="article-body chat-md"
                  v-html="renderChatMarkdown(msg.content)"
                  @click="onReaderArticleClick"
                ></div>
                <div v-if="msg.sources?.length" class="chat-sources">
                  <span v-for="(src, sIdx) in msg.sources.slice(0, 3)" :key="sIdx">
                    {{ src.label || `参考 #${sIdx + 1}` }}
                  </span>
                </div>
              </template>
            </div>

            <div class="chat-input-bar paper">
              <input
                v-model="chatQuestion"
                :placeholder="(chatMode === 'direct' || !canUsePcChat) && !aiConfig.configured ? '先点击上方配置直连 API Key…' : '继续问这篇笔记…'"
                :disabled="chatAsking"
                aria-label="提问内容"
                @keydown.enter="askNoteQuestion()"
              />
              <button
                v-if="chatAsking && chatCanStop"
                type="button"
                class="send-btn is-stop"
                aria-label="停止回答"
                @click="stopActiveChat()"
              >
                <Square />
              </button>
              <button
                v-else
                type="button"
                class="send-btn"
                aria-label="发送问题"
                :disabled="chatAsking || !chatQuestion.trim()"
                @click="askNoteQuestion()"
              >
                <LoaderCircle v-if="chatAsking" class="spin" />
                <Send v-else />
              </button>
            </div>
          </div>

          <!-- 底部连续阅读上一篇 / 下一篇双卡（对齐桌面端阅读流，自动跳过未完成任务并保持当前视图） -->
          <nav
            v-if="readerTab !== 'chat' && episodeContext.items.length > 1 && episodeContext.index >= 0"
            class="ep-nav-footer"
            aria-label="连续分集导航"
          >
            <div class="ep-nav-meta">
              <span>{{ episodeScopeLabel }} · 第 {{ episodeContext.index + 1 }} / {{ episodeContext.items.length }} 篇</span>
              <div class="ep-nav-meta-actions">
                <button type="button" aria-label="回到顶部" @click="top">
                  <ArrowUp />顶部
                </button>
                <button type="button" @click="prompt = 'episodes'">
                  <ListChecks />选集目录
                </button>
              </div>
            </div>
            <div class="ep-nav-cards">
              <button
                type="button"
                class="ep-nav-card paper"
                :disabled="!episodeContext.prev || loadingRemoteNote"
                @click="jumpToEpisode(episodeContext.prev)"
              >
                <small><ArrowLeft />上一篇</small>
                <strong>{{ episodeContext.prev ? formatMobileEpisodeTitle(episodeContext.prev.title, episodeContext.prev.video_id) : '已是第一篇' }}</strong>
              </button>
              <button
                type="button"
                class="ep-nav-card paper is-next"
                :disabled="!episodeContext.next || loadingRemoteNote"
                @click="jumpToEpisode(episodeContext.next)"
              >
                <small>下一篇<ArrowRight /></small>
                <strong>{{ episodeContext.next ? formatMobileEpisodeTitle(episodeContext.next.title, episodeContext.next.video_id) : '已是最后一篇' }}</strong>
              </button>
            </div>
          </nav>
          <div v-else-if="readerTab !== 'chat' && articleHeadings.length >= 2" class="ep-nav-footer">
            <div class="ep-nav-meta">
              <span>{{ activeTitle }}</span>
              <div class="ep-nav-meta-actions">
                <button type="button" @click="prompt = 'outline'"><ListChecks />章节目录</button>
                <button type="button" @click="top"><ArrowUp />回到顶部</button>
              </div>
            </div>
          </div>
        </section>

        <!-- 3. 设置页（电脑扫码/一键配对 + 手机直连 AI API + 本机离线备份） -->
        <section v-else-if="tab === 3" class="preferences">
          <div class="paint">
            <small>墨舟笔记 · 1.4.6</small>
            <h1>多端互联与设置</h1>
          </div>

          <div class="paper settings space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="!m-0"><Smartphone />电脑工作台互联</h2>
              <span class="status-tag" :class="pcConnected ? 'is-ok' : ''">
                {{ pcConnected ? routeLabel + ' · 已连接' : '未连接' }}
              </span>
            </div>
            <p v-if="pcConnected && pcInfo">
              已连接「{{ pcInfo.app }}」，共 <strong>{{ pcInfo.note_count }}</strong> 条记录。音视频转写和笔记生成由电脑处理。
            </p>
            <p v-else>
              在电脑「设置 → 多端互联」生成配对码，扫码或粘贴到这里。新笔记可自动接收，历史笔记按需保存。
            </p>
            <p v-if="secureLink">当前已配对远程连接。{{ hasOtherRoute ? '网络变化时会自动尝试另一条通道。' : '' }}发送本机音视频和删除电脑笔记请用局域网。</p>
            <p v-else>
              外出时可用墨舟中继，无需安装其他应用。使用 Tailscale 时，两端需加入同一个网络：
              <a href="https://tailscale.com/download" class="ai-key-link" @click.prevent="openExternalUrl('https://tailscale.com/download')">官网下载 Tailscale ↗</a>
              ·
              <a href="https://github.com/tailscale/tailscale-android/releases" class="ai-key-link" @click.prevent="openExternalUrl('https://github.com/tailscale/tailscale-android/releases')">安卓直装 APK ↗</a>
            </p>

            <div class="pair-fields">
              <input
                v-model.trim="pairCodeInput"
                :disabled="pairing"
                type="password" autocomplete="off"
                placeholder="粘贴电脑端配对码"
                aria-label="一键配对码"
              />
              <div class="pair-btn-row">
                <button v-if="native && (!pairCodeInput || pairError)" type="button" class="primary !w-auto flex-1" :disabled="pairing" @click="prompt = 'scan'">
                  <ScanLine />{{ pairError ? '重新扫码' : '扫码连接' }}
                </button>
                <button type="button" class="sub-btn flex-1" :disabled="pairing" @click="pairCodeInput ? connectWithPairInput() : pasteAndPair()">
                  <ClipboardPaste />{{ pairing ? '正在配对…' : pairCodeInput ? '确认连接' : '粘贴配对码' }}
                </button>
              </div>
              <p v-if="pairTarget" class="break-all">即将连接 {{ pairTarget }}</p>
              <p v-if="pairError && prompt !== 'pair'" class="pair-error" role="alert">{{ pairError }}</p>
            </div>

            <div v-if="secureLink" class="pair-btn-row">
              <button class="sub-btn" :disabled="pcSyncing || pairing" @click="syncPcWorkspace(false)">重新连接</button>
              <button class="sub-btn is-danger" :disabled="pairing" @click="disconnectPc"><Unlink />断开</button>
            </div>
            <details v-else class="manual-pair">
              <summary>手动填写电脑局域网 IP 与令牌</summary>
              <div class="mt-2.5 space-y-2">
                <input v-model.trim="manualUrl" type="url" placeholder="http://192.168.1.5:38484" />
                <input v-model.trim="manualToken" type="password" autocomplete="off" placeholder="32 位配对令牌" />
                <div class="pair-btn-row">
                  <button type="button" class="sub-btn flex-1" @click="connectWithPairInput">保存并测试连接</button>
                  <button v-if="pcUrl || pcConnected" type="button" class="sub-btn is-danger" @click="disconnectPc">
                    <Unlink />断开
                  </button>
                </div>
              </div>
            </details>
          </div>

          <div class="paper settings space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="!m-0"><Sparkles />手机直连 AI 问答</h2>
              <span class="status-tag" :class="aiConfig.configured ? 'is-ok' : ''">
                {{ aiConfig.configured ? `${aiConfig.model} · 已就绪` : '未配置' }}
              </span>
            </div>
            <p>
              由手机直接向大模型接口发起流式问答（SSE），首字毫秒级响应，无需绕行电脑中转，离线阅读本机笔记也能随时提问。密钥仅保存在本机沙盒。
            </p>
            <div class="ai-config-fields">
              <label class="ai-field">
                <span>服务商预设</span>
                <select v-model="aiFormPreset" aria-label="AI 服务商预设" @change="onSelectAiPreset">
                  <option v-for="p in MOBILE_AI_PRESETS" :key="p.id" :value="p.id">{{ p.label }}</option>
                </select>
              </label>
              <label class="ai-field">
                <span>接口地址（Base URL）</span>
                <input
                  v-model.trim="aiFormBaseUrl"
                  type="url"
                  autocomplete="off"
                  aria-label="AI 接口地址"
                  placeholder="https://api.deepseek.com/v1"
                />
              </label>
              <label class="ai-field">
                <span>模型名称</span>
                <input
                  v-model.trim="aiFormModel"
                  type="text"
                  autocomplete="off"
                  aria-label="AI 模型名称"
                  placeholder="例如 deepseek-chat"
                />
              </label>
              <div v-if="activeAiPreset.models.length > 1" class="ai-model-chips">
                <button
                  v-for="m in activeAiPreset.models"
                  :key="m"
                  type="button"
                  :class="{ active: aiFormModel === m }"
                  @click="aiFormModel = m"
                >
                  {{ m }}
                </button>
              </div>
              <label class="ai-field">
                <span class="flex items-center justify-between">
                  <em>API Key {{ aiConfig.maskedKey ? `（已存 ${aiConfig.maskedKey}）` : '' }}</em>
                  <a v-if="activeAiPreset.keyUrl" href="" class="ai-key-link" @click.prevent="openAiKeyPage">获取 Key ↗</a>
                </span>
                <div class="ai-key-row">
                  <input
                    v-model.trim="aiFormKey"
                    type="password"
                    autocomplete="off"
                    aria-label="AI API Key"
                    :placeholder="aiConfig.configured ? '留空保持当前已保存的密钥，或粘贴新 Key' : (activeAiPreset.placeholder || 'sk-...')"
                  />
                  <button type="button" class="sub-btn" @click="pasteAiKey">
                    <ClipboardPaste />粘贴
                  </button>
                </div>
              </label>
              <p v-if="aiStatusMsg" class="ai-status-msg" :class="{ 'is-err': aiStatusError }" role="status">
                {{ aiStatusMsg }}
              </p>
              <div class="pair-btn-row">
                <button type="button" class="primary !w-auto flex-1" :disabled="aiTesting" @click="saveAiSettings(true)">
                  <LoaderCircle v-if="aiTesting" class="spin" />
                  <Check v-else />
                  <span>{{ aiTesting ? '正在测速…' : '保存并测速' }}</span>
                </button>
                <button type="button" class="sub-btn" :disabled="aiTesting" @click="saveAiSettings(false)">
                  仅保存
                </button>
                <button v-if="aiConfig.configured" type="button" class="sub-btn is-danger" :disabled="aiTesting" @click="clearAiSettings">
                  <Trash2 />清除
                </button>
              </div>
            </div>
          </div>

          <div class="paper settings">
            <h2><RefreshCw />笔记同步</h2>
            <p v-if="!pcConnected">{{ pcUrl ? '暂时离线，重新连上电脑时会继续。' : '配对后即可接收电脑生成的笔记。' }}</p>
            <p v-else-if="!workspace">请更新并重启电脑工作台，以启用自动同步。</p>
            <label class="check-line">
              <input type="checkbox" :checked="receiveNew" @change="setReceive(!receiveNew)" />
              自动接收电脑新笔记
            </label>
            <p>打开应用或恢复连接时，补齐配对后新完成的正文和转写，更新已关联的笔记。历史笔记可在笔记库按专题保存。</p>
            <label v-if="workspace || autoSync" class="check-line">
              <input type="checkbox" :checked="autoSync" :disabled="!autoSync && !pcConnected" @change="setAutoSync(!autoSync)" />
              自动上传本机修改
            </label>
            <p>开启上传后，新写的手记及已关联笔记的文字修改会发回这台电脑。删除只影响你选择的一端。</p>
            <p v-if="syncStatus">{{ syncStatus }}</p>
            <button v-if="pcUrl" :disabled="syncingNotes || pcSyncing" @click="syncPcWorkspace()">
              <RefreshCw :class="{ spin: syncingNotes || pcSyncing }" />{{ syncingNotes || pcSyncing ? '正在同步' : '立即同步' }}<ChevronRight />
            </button>
          </div>

          <div class="paper settings storage-card">
            <h2><Smartphone />本机存储</h2>
            <p v-if="disk.used">墨舟共占 {{ formatBytes(disk.used) }}，设备可用 {{ formatBytes(disk.free || 0) }}。</p>
            <p v-else-if="storageUsage">本机网页数据约 {{ formatBytes(storageUsage) }}，不含安装包。</p>
            <dl class="storage-list">
              <template v-if="disk.apk"><dt>安装包</dt><dd>{{ formatBytes(disk.apk) }}</dd></template>
              <dt>文字与转写 · {{ catalog.length }} 篇</dt><dd>{{ formatBytes(textBytes) }}</dd>
              <template v-if="frameBytes"><dt>旧版视频画面</dt><dd>{{ formatBytes(frameBytes) }}</dd></template>
              <dt>离线配图</dt><dd>{{ formatBytes(pictureBytes) }}</dd>
              <dt>配图上限</dt>
              <dd>
                <select v-model.number="imageLimit" aria-label="配图上限">
                  <option v-for="mb in imageLimits" :key="mb" :value="mb">{{ mb ? mb + ' MB' : '不再保存' }}</option>
                </select>
              </dd>
            </dl>
            <p>配图只在手动选择时下载。调低上限会暂停新增，不会删除已有图片。原视频留在电脑上。</p>
            <p v-if="catalog.some(n => n.contentBytes == null)">旧版笔记未计入分类大小，重新保存后更新统计。</p>
            <button v-if="pictureBytes" :disabled="syncingNotes" @click="prompt = 'pictures'"><Trash2 />清理离线配图<ChevronRight /></button>
            <button v-if="disk.model" @click="prompt = 'model'"><Trash2 />释放旧版转写模型 · {{ formatBytes(disk.model) }}<ChevronRight /></button>
            <button v-if="disk.temporary" @click="prompt = 'temporary'"><Trash2 />清理旧版临时文件 · {{ formatBytes(disk.temporary) }}<ChevronRight /></button>
          </div>
          <div class="paper settings">
            <h2><FileDown />导入与备份</h2>
            <p>本机已保存 {{ catalog.length }} 篇笔记。卸载或换机前可导出 ZIP 备份。</p>

            <button @click="documentPicker?.click()"><FolderInput />导入笔记或桌面版专题 ZIP<ChevronRight /></button>
            <button :disabled="!catalog.length" @click="backup"><FileDown />全部本机笔记导出为 ZIP<ChevronRight /></button>
            <button @click="toggleColorMode"><Moon />{{ colorMode === 'dark' ? '切换浅色纸感' : '切换深色护眼' }}<ChevronRight /></button>
          </div>

        </section>

        <template v-else>
          <template v-if="tab === 0">

            <div class="paint hero">
              <small>
                {{ date }} ·
                <template v-if="pcConnected">电脑 {{ pcNotes.length }} 篇 · 本机离线 {{ catalog.length }} 篇</template>
                <template v-else>本机 {{ catalog.length }} 篇</template>
              </small>
              <h1>今天，记点什么？<span class="zj-seal">墨舟</span></h1>
            </div>

            <div class="home-columns">
              <div class="home-tools">
            <section class="paper launch remote-launch">
              <div class="remote-head">
                <strong><Sparkles />{{ selectedFile ? '音视频转笔记' : '链接转笔记' }}</strong>
                <button v-if="!selectedFile" type="button" class="mini-paste" :disabled="submittingShare" @click="pasteShareClipboard">
                  <ClipboardPaste />粘贴
                </button>
              </div>
              <div v-if="selectedFile" class="chosen-file">
                <Film />
                <div><strong>{{ selectedFile.name }}</strong>
                  <small>{{ selectedFile.bytes > 0 ? formatBytes(selectedFile.bytes) + ' · ' : '' }}{{ selectedFile.uploaded ? '已发到电脑，重试无需再传' : '确认后将原文件发送到已配对电脑' }}</small>
                </div>
                <button aria-label="移除文件" :disabled="submittingShare" @click="selectedFile = undefined"><X /></button>
              </div>
              <textarea v-else v-model="shareUrl" rows="2" class="share-textarea" maxlength="8192"
                :disabled="submittingShare" placeholder="粘贴课程视频、图文链接或分享文案" />
              <div class="share-controls">

                <button
                  type="button"
                  class="illus-chip"
                  :class="{ on: shareIllustrated }"
                  @click="shareIllustrated = !shareIllustrated"
                >
                  <ImagePlus />图文笔记 {{ shareIllustrated ? '开' : '关' }}
                </button>
                <select v-model="shareStyle" aria-label="笔记风格">
                  <option v-for="s in styles" :key="s.value" :value="s.value">{{ s.label.split('（')[0] }}</option>
                </select>
                <select v-if="pcTopics.length" v-model="shareGroupId" aria-label="保存专题">
                  <option value="">未分组</option>
                  <option v-for="g in pcTopics" :key="g.id" :value="g.id">{{ g.name }}</option>
                </select>
              </div>
              <button
                type="button"
                class="primary mt-2"
                :disabled="submittingShare"
                @click="submitShareToPc"
              >
                <LoaderCircle v-if="submittingShare" class="spin" />
                <Send v-else />
                <span>{{ submittingShare ? '正在投递…' : !pcConnected ? '连接电脑工作台' : selectedFile && !selectedFile.uploaded ? '发送文件到电脑并生成笔记' : '交给电脑生成笔记' }}</span>
              </button>
              <p class="route-help">{{ pcConnected && workspace && receiveNew ? '电脑完成后，笔记文字将自动保存到本机。' : '转写和生成由电脑完成，本机可离线阅读已保存的笔记。' }}</p>


              <!-- 电脑进行中队列实时提醒 -->
              <div v-if="pcActiveTasks.length" class="active-queue-banner" @click="go(2)">
                <LoaderCircle class="spin" />
                <span>电脑正在处理 {{ pcActiveTasks.length }} 个任务（{{ remoteStatusLabel(pcActiveTasks[0].status) }}）</span>
                <ChevronRight />
              </div>
            </section>

            <section class="paper offline-box mt-3.5">
              <div class="quick !mt-0">
                <button v-if="native && !secureLink" :disabled="submittingShare" @click="native.pickMedia()"><Film />选音视频</button>
                <button @click="edit"><Feather />写手记</button>
                <button @click="documentPicker?.click()"><FolderInput />导入笔记</button>
              </div>
            </section>


            <!-- 专题书架 -->
            <template v-if="activeTopics.length">
              <h2><LibraryBig />专题书架</h2>
              <div class="volumes">
                <button
                  v-for="(item, i) in activeTopics"
                  :key="item.id"
                  class="zj-topic-row"
                  :style="topicCoverStyle(item)"
                  @click="go(1, item.name)"
                >
                  <span class="zj-volume">卷 {{ String(i + 1).padStart(2, '0') }}</span>
                  <span class="zj-topic-name">{{ item.name }}</span>
                  <span class="zj-topic-meta">{{ item.count }} 篇笔记</span>
                </button>
              </div>
            </template>

              </div>
              <div class="home-recent">
            <h2>
              <Clock3 />{{ pcConnected ? '最新图文笔记' : '最近本机笔记' }}
              <button @click="go(1)">全部 <ChevronRight /></button>
            </h2>

            <template v-if="pcConnected && orderedPcNotes.length">
              <button
                v-for="rn in orderedPcNotes.slice(0, 6)"
                :key="rn.id"
                class="entry"
                @click="openRemoteNote(rn)"
              >
                <span class="entry-mark"><Film /></span>
                <span class="min-w-0 flex-1">
                  <strong>{{ formatMobileEpisodeTitle(rn.title, rn.video_id) }}</strong>
                  <small>
                    {{ platformName(rn.platform) }} · {{ pcGroupName(rn.group_id) || '最新单条' }} ·
                    <em class="not-italic text-accent">{{ remoteStatusLabel(rn.status) }}</em>
                    <VersionCount :count="rn.version_count" />
                    <template v-if="cachedByRemoteId.has(rn.id)"> · ✓ 已存本机</template>
                  </small>
                </span>
                <ChevronRight />
              </button>
            </template>

            <template v-else>
              <div v-if="!visibleLocal.length" class="paper empty">
                <h3>从第一篇笔记开始</h3>
                <p>连接电脑获取新笔记，离线时也能导入文档、写手记。</p>
                <div class="flex flex-wrap gap-2">
                  <button @click="prompt = 'pair'"><Wifi />连接电脑工作台</button>
                  <button @click="edit"><Plus />新建离线手记</button>
                </div>
              </div>
              <button v-for="n in visibleLocal" :key="n.id" class="entry" @click="show(n.id)">
                <span class="entry-mark"><Film v-if="['视频', '音频'].includes(n.source)" /><FileText v-else /></span>
                <span>
                  <strong>{{ n.title }}</strong>
                  <small>{{ n.topic || n.source }} · {{ new Date(n.updated).toLocaleDateString('zh-CN') }}
                    <VersionCount :count="n.version_count" />
                  </small>
                </span>
                <ChevronRight />
              </button>
            </template>
              </div>
            </div>
          </template>

          <!-- Tab 1：双源笔记库（电脑工作台 / 本机离线） -->
          <template v-else-if="tab === 1">
            <div class="paint">
              <small>
                {{ librarySource === 'pc' && pcConnected ? `电脑实时同步 · ${filteredPcNotes.length} 篇` : `本机离线存储 · ${visibleLocal.length} 篇` }}
              </small>
              <h1>笔记库</h1>
            </div>

            <!-- 数据源切换条 -->
            <div class="source-switch paper">
              <button
                type="button"
                :class="{ active: onPc }"
                @click="pcConnected ? (librarySource = 'pc') : (prompt = 'pair')"
              >
                <Wifi />电脑工作台 ({{ pcNotes.length }})
              </button>
              <button
                type="button"
                :class="{ active: !onPc }"
                @click="librarySource = 'local'"
              >
                <Smartphone />本机离线 ({{ catalog.length }})
              </button>
              <button
                v-if="librarySource === 'pc' && pcConnected"
                type="button"
                class="icon-refresh"
                aria-label="刷新电脑笔记库"
                @click="syncPcWorkspace(false)"
              >
                <RefreshCw :class="{ spin: pcSyncing }" />
              </button>
            </div>

            <label class="paper search">
              <Search />
              <input v-model="query" type="search" placeholder="搜索标题、专题或平台" />
            </label>

            <div class="filters">
              <button :class="{ active: !topic }" @click="topic = ''">全部</button>
              <button
                v-if="librarySource === 'pc' && pcConnected"
                :class="{ active: topic === '__standalone__' }"
                @click="topic = '__standalone__'"
              >
                最新单条
              </button>
              <button
                v-for="t in activeTopics"
                :key="t.id"
                :class="{ active: topic === t.name }"
                @click="topic = t.name"
              >
                {{ t.name }} ({{ t.count }})
              </button>
            </div>

            <div v-if="onPc && rewriteSnapshot && rewriteActiveCount > 0" class="active-queue-banner mb-2.5">
              <LoaderCircle class="spin" />
              <span>
                正在批量转「{{ rewriteSnapshot.style_label || rewriteSnapshot.style }}」：{{ rewriteFinishedCount }} / {{ rewriteSnapshot.items.length }} 篇
              </span>
              <button
                v-if="rewriteQueuedCount > 0"
                type="button"
                class="mini-paste"
                :disabled="rewriteCancelling"
                @click="cancelBatchRewrite"
              >
                取消排队
              </button>
            </div>

            <div v-if="selecting" class="batch-bar paper">
              <button :disabled="!visibleIds.length" @click="toggleIds(visibleIds, !allSelected)">
                <SquareCheck v-if="allSelected" /><Square v-else />
                {{ allSelected ? '取消全选' : '全选当前' }}
              </button>
              <button
                v-if="onPc"
                type="button"
                :disabled="!selectedCompletedPcIds.length"
                @click="openRewriteSheet(true)"
              >
                <Sparkles />转风格 ({{ selectedCompletedPcIds.length }})
              </button>
              <button v-if="!onPc || !secureLink" class="erase" :disabled="!selected.size" @click="previewDelete(selected)">
                <Trash2 />删除 ({{ selected.size }})
              </button>
              <button @click="exitSelection">退出</button>
            </div>
            <div v-else-if="(onPc && completedPcNotes.length) || ((!onPc || !secureLink) && (visibleIds.length || activeFolder))" class="batch-bar">
              <button v-if="onPc && completedPcNotes.length" type="button" @click="openRewriteSheet(false)">
                <Sparkles />{{ activeFolder && !query.trim() ? '本专题转风格' : '批量转风格' }}
              </button>
              <button v-if="!onPc || !secureLink" :disabled="!visibleIds.length" @click="selecting = true"><ListChecks />批量删除</button>
              <button v-if="(!onPc || !secureLink) && activeFolder && !query.trim()" class="erase" @click="deleteTopic">
                <Trash2 />删除整个专题
              </button>
            </div>
            <small v-if="selecting">全选包含当前筛选的 {{ visibleIds.length }} 项{{ pageCount > 1 ? '，包含其他页' : '' }}。{{ onPc ? '处理中任务不可选。' : '' }}</small>

            <!-- 电脑工作台列表 -->
            <template v-if="librarySource === 'pc' && pcConnected">
              <div v-if="!filteredPcNotes.length" class="paper empty">
                <h3>没有匹配的电脑笔记</h3>
                <p>试试其他关键词，或在工作台投递一条新视频链接。</p>
                <button v-if="query || topic" @click="query = ''; topic = ''">清除筛选</button>
              </div>
              <div class="library-entries">
              <button
                v-for="rn in pageOf(filteredPcNotes)"
                :key="rn.id"
                class="entry"
                :aria-pressed="selecting ? selected.has(rn.id) : undefined"
                :disabled="selecting && !deletable(rn)"
                @click="selecting ? toggleIds([rn.id], !selected.has(rn.id)) : openRemoteNote(rn)"
              >
                <span v-if="selecting" class="mark"><SquareCheck v-if="selected.has(rn.id)" /><Square v-else /></span>
                <span v-else class="entry-mark"><Film /></span>
                <span class="min-w-0 flex-1">
                  <strong>{{ formatMobileEpisodeTitle(rn.title, rn.video_id) }}</strong>
                  <small>
                    {{ platformName(rn.platform) }} · {{ pcGroupName(rn.group_id) || '单条视频' }}
                    <VersionCount :count="rn.version_count" />
                    <template v-if="rn.duration"> · {{ duration(rn.duration) }}</template>
                    · {{ remoteStatusLabel(rn.status) }}
                    <template v-if="cachedByRemoteId.has(rn.id)"> · ✓ 已缓存</template>
                  </small>
                </span>
                <ChevronRight />
              </button>
              </div>
              <div v-if="!selecting && filteredPcNotes.length" class="quick mt-3">
                <button :disabled="cachingBatch || syncingNotes" @click="chooseCache(true)">
                  <CloudDownload />离线保存当前列表
                </button>
              </div>
            </template>

            <!-- 本机离线列表 -->
            <template v-else>
              <div v-if="!visibleLocal.length" class="paper empty">
                <h3>{{ query || topic ? '没有匹配的本机笔记' : '本机离线库暂无笔记' }}</h3>
                <p>打开电脑笔记，点「离线缓存」保存文字，也可以勾选配图。</p>
                <button v-if="query || topic" @click="query = ''; topic = ''">清除筛选</button>
                <button v-else @click="edit"><Plus />新建手记</button>
              </div>
              <div class="library-entries">
              <button v-for="n in pageOf(visibleLocal)" :key="n.id" class="entry"
                :aria-pressed="selecting ? selected.has(n.id) : undefined"
                @click="selecting ? toggleIds([n.id], !selected.has(n.id)) : show(n.id)">
                <span v-if="selecting" class="mark"><SquareCheck v-if="selected.has(n.id)" /><Square v-else /></span>
                <span v-else class="entry-mark"><Film v-if="['视频', '音频'].includes(n.source)" /><FileText v-else /></span>
                <span>
                  <strong>{{ formatMobileEpisodeTitle(n.title, n.video_id) }}</strong>
                  <small>{{ n.topic || n.source }} · {{ new Date(n.updated).toLocaleDateString('zh-CN') }}
                    <VersionCount :count="n.version_count" />
                  </small>
                  <small v-if="conflictIds.has(n.id)">两端内容有变化 · 已保留本机版本</small>
                  <small v-else-if="n.pending">本机有未同步的修改</small>
                </span>
                <ChevronRight />
              </button>
              </div>
              <div v-if="!selecting && visibleLocal.length" class="quick mt-3">
                <button @click="edit"><Plus />写笔记</button>
                <button @click="backup"><FileDown />导出当前 {{ visibleLocal.length }} 篇 ZIP</button>
              </div>
            </template>
            <div v-if="pageCount > 1" class="batch-bar">
              <button :disabled="libraryPage === 1" @click="turnPage(-1)">上一页</button>
              <span>{{ libraryPage }} / {{ pageCount }}</span>
              <button :disabled="libraryPage === pageCount" @click="turnPage(1)">下一页</button>
            </div>
          </template>

          <template v-else-if="tab === 2">
            <div class="paint">
              <small>{{ pcConnected ? `正在处理 ${pcActiveTasks.length} 项` : '暂时离线' }}</small>
              <h1>电脑任务</h1>
            </div>


            <template v-if="pcConnected">
              <div v-if="rewriteSnapshot && rewriteActiveCount > 0" class="active-queue-banner mb-3">
                <LoaderCircle class="spin" />
                <span>
                  正在批量转「{{ rewriteSnapshot.style_label || rewriteSnapshot.style }}」：{{ rewriteFinishedCount }} / {{ rewriteSnapshot.items.length }} 篇
                </span>
                <button
                  v-if="rewriteQueuedCount > 0"
                  type="button"
                  class="mini-paste"
                  :disabled="rewriteCancelling"
                  @click="cancelBatchRewrite"
                >
                  取消排队
                </button>
              </div>
              <h2>
                <ListChecks />电脑生成任务
                <button v-if="pcNotes.length && !secureLink" @click="librarySource = 'pc'; go(1); selecting = true">批量删除</button>
                <button @click="syncPcWorkspace(false)"><RefreshCw :class="{ spin: pcSyncing }" />刷新</button>
              </h2>
              <div v-if="!pcNotes.length" class="paper p-4 text-[13.5px] text-muted">电脑工作台暂无任务记录。</div>
              <button
                v-for="rn in orderedPcNotes.slice(0, 15)"
                :key="rn.id"
                class="entry"
                @click="openRemoteNote(rn)"
              >
                <span class="entry-mark"><Film /></span>
                <span class="min-w-0 flex-1">
                  <strong>{{ formatMobileEpisodeTitle(rn.title, rn.video_id) }}</strong>
                  <small>{{ platformName(rn.platform) }} · {{ pcGroupName(rn.group_id) || '单条视频' }} · {{ remoteStatusLabel(rn.status) }}
                    <VersionCount :count="rn.version_count" />
                  </small>
                </span>
                <ChevronRight />
              </button>
            </template>

            <div v-if="!pcConnected" class="paper empty">
              <h3>连接电脑后查看进度</h3>
              <p>电脑可以继续生成笔记，重新连接后即可查看结果。</p>
              <button @click="prompt = 'pair'"><Wifi />连接电脑</button>
            </div>
            <h2 v-if="visibleLocal.length"><Film />旧版影音笔记</h2>

            <button v-for="n in visibleLocal" :key="n.id" class="entry" @click="show(n.id)">
              <span class="entry-mark"><Film /></span>
              <span>
                <strong>{{ n.title }}</strong>
                <small>{{ n.topic || n.source }} · {{ new Date(n.updated).toLocaleDateString('zh-CN') }}</small>
              </span>
              <ChevronRight />
            </button>
          </template>
        </template>
      </div>
    </main>

    <!-- 底部四栏主导航 -->
    <nav v-if="!isReadingOrEditing()" class="phone-nav" aria-label="主导航">
      <button v-for="(item, i) in sections" :key="i" :class="{ active: tab === i }" @click="go(i)">
        <component :is="item.icon" />{{ item.title }}
      </button>
    </nav>

    <input ref="documentPicker" type="file" hidden accept=".md,.txt,.srt,.vtt,.zip" @change="importFiles" />

    <!-- 全屏图片放大预览 Lightbox -->
    <div v-if="lightboxSrc" class="lightbox-mask" @click="lightboxSrc = ''">
      <img :src="lightboxSrc" :alt="lightboxCap" />
      <p v-if="lightboxCap">{{ lightboxCap }}</p>
    </div>

    <!-- 操作确认与进度 -->
    <div v-if="progress || prompt || loadingRemoteNote" class="shade" @click.self="back">
      <section class="sheet" role="dialog" aria-modal="true">
        <template v-if="loadingRemoteNote">
          <h2><LoaderCircle class="spin" />正在从电脑加载图文笔记…</h2>
          <progress></progress>
        </template>
        <template v-else-if="progress">
          <h2>
            <LoaderCircle class="spin" />{{ progress[0] }}
            <span v-if="progress[1]">{{ progress[1] }}%</span>
          </h2>
          <progress max="100" :value="progress[1] || undefined"></progress>
          <p>处理期间请保持墨舟笔记在前台。</p>
        </template>
        <template v-else>
          <button class="close" aria-label="关闭" @click="back"><X /></button>

          <template v-if="prompt === 'scan'">
            <h2><ScanLine />扫码连接</h2>
            <PairScanner @scan="offerPairing" @cancel="cancelScan" />
          </template>
          <template v-else-if="prompt === 'pair'">
            <h2><Wifi />连接电脑工作台</h2>
            <p>
              在电脑「设置 → 多端互联」选择墨舟中继、Tailscale 或局域网。手机和平板各用一张远程配对码。{{ receiveNew ? '连接后自动接收新笔记文字，已有笔记按需保存。' : '自动接收已关闭，可在设置手动同步。' }}
            </p>
            <p class="!mt-0">
              还没装 Tailscale？
              <a href="https://tailscale.com/download" class="ai-key-link" @click.prevent="openExternalUrl('https://tailscale.com/download')">官网下载（Windows / 手机）↗</a>
              ·
              <a href="https://github.com/tailscale/tailscale-android/releases" class="ai-key-link" @click.prevent="openExternalUrl('https://github.com/tailscale/tailscale-android/releases')">安卓 APK ↗</a>
            </p>
            <p v-if="pairTarget" class="break-all">请确认这是你的电脑或中继地址<br /><strong>{{ pairTarget }}</strong></p>
            <p v-if="pairError" class="pair-error" role="alert">{{ pairError }}</p>
            <button v-if="native && (!pairCodeInput || pairError)" type="button" :class="pairError ? 'sub-btn' : 'primary'" :disabled="pairing" @click="prompt = 'scan'"><ScanLine />{{ pairError ? '重新扫码' : '扫码连接' }}</button>
            <input v-model.trim="pairCodeInput" :disabled="pairing" type="password" autocomplete="off" placeholder="粘贴电脑端配对码" />
            <button class="primary" :disabled="pairing" @click="pairCodeInput ? connectWithPairInput() : pasteAndPair()">
              <ClipboardPaste />{{ pairing ? '正在配对…' : pairCodeInput ? (pairError ? '重试连接' : '立即连接电脑') : '读取剪贴板一键配对' }}
            </button>
            <button v-if="pcConnected" class="danger" @click="disconnectPc(); prompt = ''">断开当前电脑连接</button>
          </template>

          <template v-else-if="prompt === 'model' || prompt === 'temporary'">
            <h2>清理{{ prompt === 'model' ? '旧版转写模型' : '旧版临时文件' }}？</h2>
            <p>新版由电脑处理音视频。这项操作会保留全部笔记、配图、原始文件与配对信息。</p>
            <button class="primary" @click="back">取消</button>
            <button class="danger" @click="native?.storageAction?.(prompt); prompt = ''">确认清理</button>
          </template>

          <template v-else-if="prompt === 'cache'">
            <h2>保存到本机</h2>
            <p>{{ cacheBatch ? '逐篇保存当前列表中已完成的笔记，跳过已有的副本。' : '保存这篇笔记的所有版本和转写。' }}不下载原始视频。</p>
            <label class="check-line"><input type="checkbox" v-model="includeImages" :disabled="!remainingImages" />同时保存配图，方便离线查看</label>
            <p v-if="!remainingImages">配图额度已用完或关闭，可在设置中调整。仍可保存文字。</p>
            <p v-else-if="includeImages">每篇最多 8 MB，全部笔记还可保存 {{ formatBytes(remainingImages) }} 配图。</p>
            <button class="primary" @click="cacheOffline">{{ includeImages ? '保存文字和配图' : '只保存文字' }}</button>
          </template>
          <template v-else-if="prompt === 'pictures'">
            <h2>清理 {{ formatBytes(pictureBytes) }} 离线配图？</h2>
            <p>只移除从电脑缓存的配图。正文、转写和本机导入的影音画面会保留。需要时可以重新下载。</p>
            <button class="primary" @click="back">取消</button>
            <button class="danger" @click="clearOfflinePictures">清理配图</button>
          </template>
          <template v-else-if="prompt === 'sync' && current">
            <h2>{{ syncCopy ? '在电脑上另存一份？' : '同步文字到电脑？' }}</h2>
            <p>发送「{{ current.title }}」的标题、专题和正文，保留本机原件。不上传音视频、配图或独立转写。</p>
            <p v-if="syncCopy">电脑上的旧笔记不会被覆盖，本机将关联到新副本。</p>
            <button class="primary" :disabled="syncingNotes" @click="syncCurrent">{{ syncCopy ? '另存到电脑' : '确认同步' }}</button>
          </template>
          <template v-else-if="prompt === 'delete' && deletion">
            <h2>{{ !deletion.rows.length ? '删除空专题？' : deletion.plan ? '删除电脑任务和笔记？' : '删除本机笔记？' }}</h2>
            <p v-if="deletion.folder">整个专题「{{ deletion.folder }}」</p>
            <ol class="delete-list">
              <li v-for="row in deletion.rows" :key="row.id">{{ row.title }}</li>
            </ol>
            <label v-if="!deletion.folder && deletion.plan?.folders.length" class="check-line">
              <input v-model="removeFolders" type="checkbox" :disabled="deleting" />
              同时删除已全选的专题「{{ deletion.plan.folders.map(g => g.name).join('、') }}」
            </label>
            <p v-if="!deletion.rows.length">电脑上的此专题当前为空。</p>
            <p v-else-if="deletion.plan">将永久删除电脑上的 {{ deletion.rows.length }} 条任务、对应笔记、转写及任务缓存。保留原始音视频和本机离线副本。</p>
            <p v-else>将永久删除本机上的 {{ deletion.rows.length }} 篇笔记及其离线配图。电脑笔记不受影响。</p>
            <strong>此操作无法撤销。</strong>
            <button class="primary" :disabled="deleting" @click="back">取消</button>
            <button class="danger" :disabled="deleting" @click="remove">{{ deleting ? '正在删除…' : '确认删除' }}</button>
          </template>
          <template v-else-if="prompt === 'outline'">
            <h2><BookOpen />章节目录（{{ articleHeadings.length }} 节）</h2>
            <p>点击任意章节直接定位到正文对应位置。</p>
            <div class="ep-sheet-list">
              <button
                v-for="(heading, hIdx) in articleHeadings"
                :key="heading.id"
                type="button"
                class="ep-sheet-item"
                :class="{ 'is-sub': heading.level >= 3 }"
                @click="jumpToHeading(heading.id)"
              >
                <span class="ep-num">{{ String(hIdx + 1).padStart(2, '0') }}</span>
                <span class="ep-title">{{ heading.text }}</span>
                <ChevronRight />
              </button>
            </div>
          </template>
          <template v-else-if="prompt === 'episodes'">
            <h2><LibraryBig />{{ episodeScopeLabel }}（共 {{ episodeContext.items.length }} 篇）</h2>
            <p>按课程顺序自动跳过未完成项，点击任意分集即可无缝切换阅读。</p>
            <input
              v-if="episodeContext.items.length >= 12"
              v-model.trim="episodeSearch"
              type="search"
              aria-label="搜索分集"
              placeholder="搜索分集名或集数（如 85 / STM32）…"
            />
            <div ref="epListEl" class="ep-sheet-list">
              <div v-if="!filteredEpisodeItems.length" class="p-3 text-center text-[13px] text-muted">
                没有匹配的分集
              </div>
              <button
                v-for="{ item, index } in filteredEpisodeItems"
                :key="item.id"
                type="button"
                class="ep-sheet-item"
                :aria-current="(remoteCurrent || current)?.id === item.id"
                :disabled="loadingRemoteNote"
                @click="jumpToEpisode(item)"
              >
                <span class="ep-num">{{ String(index).padStart(2, '0') }}</span>
                <span class="ep-title">{{ formatMobileEpisodeTitle(item.title, item.video_id) }}</span>
                <Check v-if="(remoteCurrent || current)?.id === item.id" />
              </button>
            </div>
          </template>
          <template v-else-if="prompt === 'rewrite'">
            <h2><Sparkles />批量转换笔记风格</h2>
            <p>按专题文件夹或勾选范围批量新增风格版本，保留原有笔记版本不丢失。</p>
            <div class="filters !pb-2">
              <button
                type="button"
                :class="{ active: rewriteScope === 'all' }"
                @click="selectRewriteScope('all')"
              >
                全部已完成 ({{ completedPcNotes.length }})
              </button>
              <button
                v-if="ungroupedCompletedCount > 0"
                type="button"
                :class="{ active: rewriteScope === 'ungrouped' }"
                @click="selectRewriteScope('ungrouped')"
              >
                最新单条 ({{ ungroupedCompletedCount }})
              </button>
              <button
                v-for="g in pcTopics"
                :key="g.id"
                type="button"
                :class="{ active: rewriteScope === g.id }"
                @click="selectRewriteScope(g.id)"
              >
                📁 {{ g.name }} ({{ pcGroupCompletedCount.get(g.id) || 0 }})
              </button>
            </div>

            <label class="rewrite-field-label">
              目标笔记风格
              <select v-model="rewriteStyle" aria-label="目标笔记风格">
                <option v-for="s in styles" :key="s.value" :value="s.value">{{ s.label }}</option>
              </select>
            </label>

            <label class="check-line">
              <input v-model="rewriteForce" type="checkbox" />
              已有同风格版本时重新生成（不勾选则直接复用切换）
            </label>

            <div class="rewrite-toolbar">
              <button
                type="button"
                class="rewrite-check-toggle"
                :disabled="!rewriteCandidates.length"
                @click="rewriteAllSelected ? rewriteClearSelection() : rewriteSelectAll()"
              >
                <SquareCheck v-if="rewriteAllSelected" />
                <Square v-else />
                <span>已选 {{ rewriteSelectedCount }} / {{ rewriteCandidates.length }} 篇</span>
              </button>
              <div class="rewrite-quick-btns">
                <button type="button" :disabled="!rewriteCandidates.length || rewriteAllSelected" @click="rewriteSelectAll">全选</button>
                <button type="button" :disabled="!rewriteCandidates.length" @click="rewriteInvertSelection">反选</button>
                <button type="button" :disabled="!rewriteSelectedCount" @click="rewriteClearSelection">清空</button>
              </div>
            </div>

            <div v-if="!rewriteCandidates.length" class="paper p-3 text-[13px] text-muted">
              当前文件夹暂无已生成完成的笔记。
            </div>
            <div v-else class="rewrite-sheet-list">
              <button
                v-for="(item, idx) in rewriteCandidates"
                :key="item.id"
                type="button"
                class="rewrite-sheet-item"
                :aria-pressed="rewriteSelectedIds.has(item.id)"
                @click="toggleRewriteNote(item.id)"
              >
                <SquareCheck v-if="rewriteSelectedIds.has(item.id)" />
                <Square v-else />
                <span class="ep-num">{{ String(idx + 1).padStart(2, '0') }}</span>
                <span class="ep-title">{{ formatMobileEpisodeTitle(item.title, item.video_id) }}</span>
              </button>
            </div>

            <button
              type="button"
              class="primary"
              :disabled="rewriteSubmitting || !rewriteSelectedCount"
              @click="submitBatchRewrite"
            >
              <LoaderCircle v-if="rewriteSubmitting" class="spin" />
              <Sparkles v-else />
              <span>{{ rewriteSubmitting ? '正在提交到电脑…' : `开始转换 ${rewriteSelectedCount} 篇笔记` }}</span>
            </button>
          </template>
          <template v-else-if="prompt === 'ai'">
            <h2><Sparkles />手机直连 AI 问答配置</h2>
            <p>手机直接流式请求大模型 API，首字秒回、不绕电脑，密钥仅保存在本机。</p>
            <div class="ai-config-fields">
              <label class="ai-field">
                <span>服务商预设</span>
                <select v-model="aiFormPreset" aria-label="AI 服务商预设" @change="onSelectAiPreset">
                  <option v-for="p in MOBILE_AI_PRESETS" :key="p.id" :value="p.id">{{ p.label }}</option>
                </select>
              </label>
              <label class="ai-field">
                <span>接口地址（Base URL）</span>
                <input
                  v-model.trim="aiFormBaseUrl"
                  type="url"
                  autocomplete="off"
                  aria-label="AI 接口地址"
                  placeholder="https://api.deepseek.com/v1"
                />
              </label>
              <label class="ai-field">
                <span>模型名称</span>
                <input
                  v-model.trim="aiFormModel"
                  type="text"
                  autocomplete="off"
                  aria-label="AI 模型名称"
                  placeholder="例如 deepseek-chat"
                />
              </label>
              <div v-if="activeAiPreset.models.length > 1" class="ai-model-chips">
                <button
                  v-for="m in activeAiPreset.models"
                  :key="m"
                  type="button"
                  :class="{ active: aiFormModel === m }"
                  @click="aiFormModel = m"
                >
                  {{ m }}
                </button>
              </div>
              <label class="ai-field">
                <span class="flex items-center justify-between">
                  <em>API Key {{ aiConfig.maskedKey ? `（已存 ${aiConfig.maskedKey}）` : '' }}</em>
                  <a v-if="activeAiPreset.keyUrl" href="" class="ai-key-link" @click.prevent="openAiKeyPage">获取 Key ↗</a>
                </span>
                <div class="ai-key-row">
                  <input
                    v-model.trim="aiFormKey"
                    type="password"
                    autocomplete="off"
                    aria-label="AI API Key"
                    :placeholder="aiConfig.configured ? '留空保持当前已保存的密钥，或粘贴新 Key' : (activeAiPreset.placeholder || 'sk-...')"
                  />
                  <button type="button" class="sub-btn" @click="pasteAiKey">
                    <ClipboardPaste />粘贴
                  </button>
                </div>
              </label>
              <p v-if="aiStatusMsg" class="ai-status-msg" :class="{ 'is-err': aiStatusError }" role="status">
                {{ aiStatusMsg }}
              </p>
              <div class="pair-btn-row mt-2">
                <button type="button" class="primary !mt-0 !w-auto flex-1" :disabled="aiTesting" @click="saveAiSettings(true)">
                  <LoaderCircle v-if="aiTesting" class="spin" />
                  <Check v-else />
                  <span>{{ aiTesting ? '正在测速…' : '保存并测速' }}</span>
                </button>
                <button type="button" class="sub-btn" :disabled="aiTesting" @click="saveAiSettings(false)">
                  保存并使用
                </button>
              </div>
              <button v-if="aiConfig.configured" type="button" class="danger" :disabled="aiTesting" @click="clearAiSettings">
                清除本机保存的 API Key
              </button>
            </div>
          </template>
          <template v-else>
            <h2>放弃未保存的修改？</h2>
            <p>此操作无法撤销。</p>
            <button class="primary" @click="back">取消</button>
            <button class="danger" @click="editing = undefined; prompt = ''">放弃修改</button>
          </template>
        </template>
      </section>
    </div>

    <div v-if="notice" role="status" class="toast">{{ notice }}</div>
  </div>
</template>
