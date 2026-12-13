<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import DOMPurify from 'dompurify'
import {
  ArrowLeft,
  ArrowRight,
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
  LayoutDashboard,
  LibraryBig,
  Link2,
  ListChecks,
  LoaderCircle,
  MessageSquareText,
  Moon,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Send,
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
import { createMarkdownRenderer, handleArticleCodeCopy, scrollToArticleAnchor } from '@/utils/markdown'
import { FALLBACK_BUILTIN_NOTE_STYLES as styles } from '@/utils/noteStyles'
import { topicCoverStyle } from '@/utils/topicCover'
import NoteStylePicker from '@/pages/home/NoteStylePicker.vue'
import {
  archive,
  draft,
  duration,
  fileName,
  importDocument,
  list,
  markdown,
  mediaEntry,
  read,
  save,
  type Entry,
  type Media,
  type Summary,
} from './notebook'
import {
  buildMobileMindmapTree,
  buildMobileObsidianPayload,
  extractRemoteMediaPaths,
  organizeTranscriptSegments,
  parsePairingInput,
  rewriteRemoteMediaMarkdown,
  type CompanionPingInfo,
  type RemoteNoteDetail,
  type RemoteNoteSummary,
} from './companion'

interface NativeApiEnvelope {
  id: string
  ok: boolean
  raw?: string
  error?: string
}

interface IncomingIntentPayload {
  kind: 'share' | 'pair'
  text?: string
  uri?: string
}

declare global {
  interface Window {
    Mozhou?: {
      pickMedia(): void
      download(url: string): void
      save(filename: string, base64: string): void
      refine(endpoint: string, model: string, key: string, style: string, body: string): void
      getCompanion?(): string
      setCompanion?(baseUrl: string, token: string): string
      apiCall?(reqId: string, method: string, path: string, body: string): void
      cacheMedia?(reqId: string, mediaPath: string): void
      consumePendingIntent?(): string
      readClipboard?(): string
      openExternal?(uri: string): boolean
    }
    mozhouBack(): boolean
    mozhouEvent(type: string, data: unknown): void
  }
}

const native = typeof window !== 'undefined' ? window.Mozhou : undefined
const sections = [
  { title: '工作台', icon: LayoutDashboard },
  { title: '笔记库', icon: BookOpen },
  { title: '队列·影音', icon: ListChecks },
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
const pairCodeInput = ref('')
const pcConnected = ref(false)
const pcSyncing = ref(false)
const pcInfo = ref<CompanionPingInfo | null>(null)
const pcNotes = shallowRef<RemoteNoteSummary[]>([])
const remoteCurrent = shallowRef<RemoteNoteDetail>()
const loadingRemoteNote = ref(false)
const cachingOffline = ref(false)
const cachingBatch = ref(false)

// 手机端投递视频链接到电脑状态
const shareUrl = ref('')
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

// 远程 AI 问答状态
const chatQuestion = ref('')
const chatAsking = ref(false)
const chatHistory = ref<Array<{ role: 'user' | 'assistant'; content: string; sources?: Array<{ label?: string; snippet?: string }> }>>([])

const query = ref('')
const topic = ref('')
const url = ref('')
const documentPicker = ref<HTMLInputElement>()
const scroll = ref<HTMLElement>()
const prompt = ref<'delete' | 'discard' | 'refine' | 'download' | 'pair' | ''>('')
const progress = ref<[string, number]>()
const notice = ref('')

const endpoint = ref(localStorage.getItem('writer-url') || '')
const model = ref(localStorage.getItem('writer-model') || '')
const secret = ref('')
const style = ref('detailed')
const chosenStyle = computed(() => styles.find(item => item.value === style.value) || styles[0])
const chosenShareStyle = computed(() => styles.find(item => item.value === shareStyle.value) || styles[0])
const canPopover = typeof HTMLElement !== 'undefined' && 'showPopover' in HTMLElement.prototype
const date = new Date().toLocaleDateString('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' })

// 原生异步请求池
let reqSeq = 0
const pendingCalls = new Map<
  string,
  { resolve: (val: any) => void; reject: (err: Error) => void; timer: number }
>()

function pcApi<T = any>(method: 'GET' | 'POST' | 'PATCH' | 'DELETE', path: string, bodyObj?: unknown): Promise<T> {
  const cleanUrl = pcUrl.value.trim().replace(/\/+$/, '')
  const cleanToken = pcToken.value.trim()
  if (!cleanUrl || !cleanToken) {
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
      throw new Error(json?.msg || `请求失败 (${res.status})`)
    }
    return json.data as T
  })
}

function fetchMediaDataUrl(mediaPath: string): Promise<string> {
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
      native.cacheMedia!(id, mediaPath)
    })
  }
  const sep = mediaPath.includes('?') ? '&' : '?'
  return fetch(`${cleanUrl}${mediaPath}${sep}token=${encodeURIComponent(cleanToken)}`)
    .then(r => {
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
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

const activeMarkdown = computed(() => {
  if (remoteCurrent.value) {
    return rewriteRemoteMediaMarkdown(
      remoteCurrent.value.markdown || '',
      pcUrl.value,
      pcToken.value,
      Boolean(native?.apiCall),
    )
  }
  return current.value?.body || ''
})

const activeTitle = computed(() => remoteCurrent.value?.title || current.value?.title || '')

const html = computed(() => DOMPurify.sanitize(renderer.render(activeMarkdown.value), SANITIZE_OPTS))

const mindmapTree = computed(() =>
  buildMobileMindmapTree(
    remoteCurrent.value?.markdown || current.value?.body || '',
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
    if (item.remoteId) map.set(item.remoteId, item)
  }
  return map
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

// 电脑端列表严格遵守「最新单条视频置顶在前，专题合集在后」
const orderedPcNotes = computed(() => {
  const listAll = [...pcNotes.value]
  const standalone = listAll.filter(n => !n.group_id)
  const grouped = listAll.filter(n => Boolean(n.group_id))
  return [...standalone, ...grouped]
})

const pcActiveTasks = computed(() =>
  pcNotes.value.filter(n => !['SUCCESS', 'PREPARED'].includes((n.status || '').toUpperCase())),
)

const localTopics = computed(() => {
  const counts = new Map<string, number>()
  for (const note of catalog.value) {
    if (note.topic) counts.set(note.topic, (counts.get(note.topic) || 0) + 1)
  }
  return Array.from(counts, ([name, count]) => {
    let hash = 0
    for (const char of name) hash = ((hash * 31 + char.charCodeAt(0)) >>> 0)
    return { id: name, name, count, order: (hash % 128) + 1 }
  })
})

const pcTopics = computed(() => {
  const counts = new Map<string, number>()
  for (const n of pcNotes.value) {
    const gname = pcGroupName(n.group_id)
    if (gname) counts.set(gname, (counts.get(gname) || 0) + 1)
  }
  return Array.from(counts, ([name, count], idx) => ({
    id: name,
    name,
    count,
    order: idx + 1,
  }))
})

const activeTopics = computed(() =>
  librarySource.value === 'pc' && pcConnected.value ? pcTopics.value : localTopics.value,
)

const filteredPcNotes = computed(() => {
  const q = query.value.trim().toLowerCase()
  return orderedPcNotes.value.filter(n => {
    const gname = pcGroupName(n.group_id)
    if (topic.value === '__standalone__' && n.group_id) return false
    if (topic.value && topic.value !== '__standalone__' && gname !== topic.value) return false
    if (!q) return true
    return (
      (n.title || '').toLowerCase().includes(q) ||
      gname.toLowerCase().includes(q) ||
      (n.platform || '').toLowerCase().includes(q)
    )
  })
})

const visibleLocal = computed(() => {
  if (tab.value === 0) return catalog.value.slice(0, 5)
  const q = query.value.trim().toLowerCase()
  return catalog.value.filter(
    n =>
      (!topic.value || n.topic === topic.value) &&
      (tab.value !== 2 || ['视频', '音频'].includes(n.source)) &&
      [n.title, n.topic, n.excerpt].some(s => s.toLowerCase().includes(q)),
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
  if (lightboxSrc.value) {
    lightboxSrc.value = ''
    return true
  }
  const picker = document.querySelector<HTMLElement>('#note-style-panel')
  if (canPopover && picker?.matches(':popover-open')) {
    picker.hidePopover()
    return true
  }
  if (progress.value) {
    notify('请保持墨舟在前台，等待当前处理完成')
    return true
  }
  if (prompt.value) {
    prompt.value = ''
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

function persistCompanionConfig(nextUrl: string, nextToken: string) {
  const cleanU = nextUrl.trim().replace(/\/+$/, '')
  const cleanT = nextToken.trim()
  pcUrl.value = cleanU
  pcToken.value = cleanT
  if (cleanU && cleanT) {
    localStorage.setItem('mozhou-pc-url', cleanU)
    localStorage.setItem('mozhou-pc-token', cleanT)
  } else {
    localStorage.removeItem('mozhou-pc-url')
    localStorage.removeItem('mozhou-pc-token')
  }
  if (native?.setCompanion) {
    const raw = native.setCompanion(cleanU, cleanT)
    try {
      const parsed = JSON.parse(raw)
      if (!parsed.ok && cleanU) throw new Error(parsed.error || '地址格式无效')
    } catch (e) {
      if (e instanceof Error && cleanU) throw e
    }
  }
}

async function syncPcWorkspace(silent = false) {
  if (!pcUrl.value.trim() || !pcToken.value.trim()) {
    pcConnected.value = false
    return
  }
  if (!silent) pcSyncing.value = true
  try {
    const [ping, notesPage] = await Promise.all([
      pcApi<CompanionPingInfo>('GET', '/api/companion/ping'),
      pcApi<{ items: RemoteNoteSummary[]; total: number }>('GET', '/api/notes?page=1&page_size=200'),
    ])
    pcInfo.value = ping
    pcNotes.value = notesPage.items || []
    if (!pcConnected.value) {
      librarySource.value = 'pc'
    }
    pcConnected.value = true
    if (ping.default_style && !shareStyle.value) {
      shareStyle.value = ping.default_style
    }
  } catch (cause) {
    pcConnected.value = false
    if (!silent) error(cause)
  } finally {
    if (!silent) pcSyncing.value = false
  }
}

async function connectWithPairInput() {
  const raw = pairCodeInput.value.trim()
  if (raw) {
    const parsed = parsePairingInput(raw)
    if (parsed) {
      pcUrl.value = parsed.url
      pcToken.value = parsed.token
      pairCodeInput.value = ''
    } else if (/^https?:\/\//i.test(raw) && pcToken.value.trim()) {
      pcUrl.value = raw.replace(/\/+$/, '')
      pairCodeInput.value = ''
    } else {
      notify('未识别到有效配对码，请从电脑端「设置 → 多端互联」复制完整配对码')
      return
    }
  }
  try {
    persistCompanionConfig(pcUrl.value, pcToken.value)
  } catch (cause) {
    error(cause)
    return
  }
  await syncPcWorkspace(false)
  if (pcConnected.value) {
    prompt.value = ''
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
  const maybePair = parsePairingInput(clip)
  if (maybePair) {
    pairCodeInput.value = clip
    await connectWithPairInput()
    return
  }
  shareUrl.value = clip
}

async function submitShareToPc() {
  const raw = shareUrl.value.trim()
  if (!raw) {
    notify('请先粘贴抖音 / B 站 / 小红书分享文案或视频链接')
    return
  }
  if (!pcConnected.value) {
    prompt.value = 'pair'
    notify('请先配对电脑工作台后再投递链接')
    return
  }
  submittingShare.value = true
  try {
    await pcApi('POST', '/api/companion/submit', {
      video_url: raw,
      style: shareStyle.value,
      group_id: shareGroupId.value || null,
      illustrated: shareIllustrated.value,
    })
    shareUrl.value = ''
    notify('已投递到电脑工作台开始生成图文笔记！')
    await syncPcWorkspace(true)
  } catch (cause) {
    error(cause)
  } finally {
    submittingShare.value = false
  }
}

async function openRemoteNote(summary: RemoteNoteSummary) {
  const upStatus = (summary.status || '').toUpperCase()
  if (upStatus !== 'SUCCESS' && upStatus !== 'PREPARED') {
    go(2)
    notify(`该任务当前状态：${remoteStatusLabel(summary.status)}`)
    return
  }
  loadingRemoteNote.value = true
  try {
    const detail = await pcApi<RemoteNoteDetail>('GET', `/api/notes/${encodeURIComponent(summary.id)}`)
    current.value = undefined
    remoteCurrent.value = detail
    readerTab.value = 'body'
    collapsedBranches.value = {}
    chatHistory.value = []
    chatQuestion.value = ''
    top()
  } catch (cause) {
    const cached = cachedByRemoteId.value.get(summary.id)
    if (cached) {
      await show(cached.id)
      notify('电脑暂不可达，已自动打开手机离线缓存版')
    } else {
      error(cause)
    }
  } finally {
    loadingRemoteNote.value = false
  }
}

async function cacheNoteDetailToPhone(detail: RemoteNoteDetail, showFeedback = true): Promise<Entry> {
  let offlineBody = detail.markdown || ''
  const mediaPaths = extractRemoteMediaPaths(offlineBody)
  for (let i = 0; i < mediaPaths.length; i += 1) {
    const mp = mediaPaths[i]
    if (showFeedback) {
      progress.value = [`正在离线保存配图 (${i + 1}/${mediaPaths.length})`, Math.round(((i + 1) / mediaPaths.length) * 100)]
    }
    try {
      const dataUrl = await fetchMediaDataUrl(mp)
      offlineBody = offlineBody.split(mp).join(dataUrl)
    } catch {
      // 单张配图失败不阻断正文离线缓存
    }
  }
  const existingCached = cachedByRemoteId.value.get(detail.id)
  const gname = pcGroupName(detail.group_id)
  const entry: Entry = {
    id: existingCached?.id || crypto.randomUUID(),
    remoteId: detail.id,
    title: detail.title || '未命名笔记',
    topic: gname,
    updated: Date.now(),
    source: platformName(detail.platform),
    body: offlineBody,
    segments: detail.transcript?.segments ?? [],
  }
  await save([entry])
  catalog.value = await list()
  return entry
}

async function cacheCurrentRemoteOffline() {
  if (!remoteCurrent.value || cachingOffline.value) return
  cachingOffline.value = true
  try {
    await cacheNoteDetailToPhone(remoteCurrent.value, true)
    notify('已离线缓存到手机（含内联关键帧配图与转写），断网也可随时阅读')
  } catch (cause) {
    error(cause)
  } finally {
    cachingOffline.value = false
    progress.value = undefined
  }
}

async function batchCacheVisiblePcNotes() {
  if (cachingBatch.value || !pcConnected.value) return
  const candidates = filteredPcNotes.value
    .filter(n => (n.status || '').toUpperCase() === 'SUCCESS' && !cachedByRemoteId.value.has(n.id))
    .slice(0, 8)
  if (!candidates.length) {
    notify('当前列表中的已完成笔记均已离线缓存到手机')
    return
  }
  cachingBatch.value = true
  try {
    for (let i = 0; i < candidates.length; i += 1) {
      progress.value = [`正在离线缓存 (${i + 1}/${candidates.length})`, Math.round(((i + 1) / candidates.length) * 100)]
      const detail = await pcApi<RemoteNoteDetail>('GET', `/api/notes/${encodeURIComponent(candidates[i].id)}`)
      await cacheNoteDetailToPhone(detail, false)
    }
    notify(`已离线缓存 ${candidates.length} 篇图文笔记到手机本机`)
  } catch (cause) {
    error(cause)
  } finally {
    cachingBatch.value = false
    progress.value = undefined
  }
}

async function askRemoteQuestion() {
  const q = chatQuestion.value.trim()
  const detail = remoteCurrent.value
  if (!q || !detail || chatAsking.value) return
  const pid = pcInfo.value?.default_provider_id || 'agy'
  const mname = pcInfo.value?.default_model_name || 'agy-default'
  const historyPayload = chatHistory.value.map(m => ({ role: m.role, content: m.content }))
  chatHistory.value.push({ role: 'user', content: q })
  chatQuestion.value = ''
  chatAsking.value = true
  try {
    const res = await pcApi<{ answer: string; sources?: Array<{ label?: string; snippet?: string }> }>('POST', '/api/chat/ask', {
      task_id: detail.id,
      question: q,
      history: historyPayload,
      provider_id: pid,
      model_name: mname,
    })
    chatHistory.value.push({
      role: 'assistant',
      content: res.answer || '未获取到回答',
      sources: res.sources || [],
    })
  } catch (cause) {
    chatHistory.value.push({
      role: 'assistant',
      content: `问答请求未完成：${cause instanceof Error ? cause.message : String(cause)}`,
    })
  } finally {
    chatAsking.value = false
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

async function show(id: string) {
  try {
    remoteCurrent.value = undefined
    current.value = await read(id)
    readerTab.value = 'body'
    collapsedBranches.value = {}
    top()
  } catch (e) {
    error(e)
  }
}

function edit() {
  editing.value = current.value ? structuredClone(current.value) : draft(topic.value === '__standalone__' ? '' : topic.value)
  remoteCurrent.value = undefined
  top()
}

async function write(entries: Entry[]) {
  await save(entries)
  catalog.value = await list()
  editing.value = undefined
  current.value = entries.length === 1 ? entries[0] : undefined
  if (entries.length > 1) {
    librarySource.value = 'local'
    go(1, entries[0].topic)
    notify('已导入 ' + entries.length + ' 篇笔记')
  }
  top()
}

async function commit() {
  if (!editing.value) return
  const { title, body, topic: name, media } = editing.value
  if (!body.trim()) return notify('请先写下笔记内容')
  const entry: Entry = {
    ...editing.value,
    title: title.trim() || body.replace(/^#+\s*/, '').slice(0, 30),
    topic: name.trim(),
    body: body.trim(),
    updated: Date.now(),
    media: media ? JSON.parse(JSON.stringify(media)) : undefined,
  }
  try {
    await write([entry])
    notify('已保存到手机本机')
  } catch (e) {
    error(e)
  }
}

async function remove() {
  if (!current.value) return
  try {
    await save([], current.value.id)
    catalog.value = await list()
    current.value = undefined
    prompt.value = ''
    notify('已删除本机笔记')
  } catch (e) {
    error(e)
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
  const titleText = activeTitle.value || '学习笔记'
  const topicText = remoteCurrent.value
    ? pcGroupName(remoteCurrent.value.group_id)
    : current.value?.topic || ''
  const platformText = remoteCurrent.value
    ? platformName(remoteCurrent.value.platform)
    : current.value?.source || ''
  const rawBody = remoteCurrent.value
    ? remoteCurrent.value.markdown || ''
    : current.value?.body || ''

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
        payload.strippedImages
          ? '已唤起手机 Obsidian（如需完整原图附件可点「同步电脑 Obsidian」）'
          : '已唤起手机 Obsidian 导入笔记',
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
  notify('未检测到手机版 Obsidian，已导出含 YAML 属性的 Obsidian Markdown 文件')
}

function exportActiveMarkdown() {
  if (remoteCurrent.value) {
    const encoder = new TextEncoder()
    void sendFile(fileName(remoteCurrent.value.title) + '.md', encoder.encode(remoteCurrent.value.markdown || ''))
    return
  }
  if (current.value) {
    void sendFile(fileName(current.value.title) + '.md', markdown(current.value))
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

function direct() {
  if (!native) return notify('本机离线音视频处理需要在安卓应用中运行')
  if (!/^https:\/\/\S+$/i.test(url.value.trim())) return notify('请输入 HTTPS 音视频直链')
  native.download(url.value.trim())
  prompt.value = ''
}

function refine() {
  if (!native || !current.value) return
  if (!/^https:\/\/\S+$/i.test(endpoint.value) || !model.value || !secret.value) {
    return notify('请填写 HTTPS 接口地址、模型与密钥')
  }
  localStorage.setItem('writer-url', endpoint.value)
  localStorage.setItem('writer-model', model.value)
  prompt.value = ''
  progress.value = ['正在生成精读笔记', 0]
  const input = current.value.media?.text || current.value.body.replace(/!\[[^\]]*\]\(data:image\/[^)]+\)/gi, '')
  native.refine(endpoint.value, model.value, secret.value, chosenStyle.value.prompt, input)
}

async function handleIncomingIntent(payload: IncomingIntentPayload) {
  if (payload.kind === 'pair' && payload.uri) {
    pairCodeInput.value = payload.uri
    await connectWithPairInput()
    return
  }
  if (payload.kind === 'share' && payload.text) {
    current.value = undefined
    remoteCurrent.value = undefined
    editing.value = undefined
    tab.value = 0
    shareUrl.value = payload.text
    if (!pcConnected.value) {
      prompt.value = 'pair'
      notify('已接收分享链接，请先配对电脑工作台即可一键投递')
    } else {
      notify('已填入分享链接，点击「投递电脑生成图文笔记」即可开始')
    }
  }
}

window.mozhouEvent = async (type, data) => {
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
          slot.reject(new Error(parsed.msg || '操作未成功'))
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

  if (type === 'intent') {
    if (data && typeof data === 'object') {
      await handleIncomingIntent(data as IncomingIntentPayload)
    }
    return
  }

  if (type === 'progress') {
    progress.value = data as [string, number]
    return
  }

  try {
    if (type === 'note') {
      const media = data as Media
      librarySource.value = 'local'
      await write([mediaEntry(media, topic.value === '__standalone__' ? '' : topic.value)])
      url.value = ''
      notify(media.warning || '本机离线音视频笔记已保存')
    } else if (type === 'written' && current.value) {
      const original = current.value
      await write([
        {
          ...original,
          title: original.title + ' · ' + chosenStyle.value.label.split('（')[0],
          id: crypto.randomUUID(),
          body: String(data),
          updated: Date.now(),
        },
      ])
      notify('已另存精读版，原笔记保留')
    } else {
      notify(String(data))
    }
  } catch (e) {
    error(e)
  } finally {
    progress.value = undefined
  }
}

onMounted(async () => {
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
      }
    } catch {
      // ignore
    }
  }

  if (pcUrl.value && pcToken.value) {
    await syncPcWorkspace(true)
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

  pollTimer = window.setInterval(() => {
    if (pcConnected.value && (pcActiveTasks.value.length > 0 || tab.value === 2)) {
      void syncPcWorkspace(true)
    }
  }, 4000)
})

onBeforeUnmount(() => {
  window.clearInterval(pollTimer)
  window.clearTimeout(toastTimer)
})
</script>

<template>
  <div class="phone-app">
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
            :disabled="cachingOffline"
            aria-label="离线缓存到手机"
            @click="cacheCurrentRemoteOffline"
          >
            <LoaderCircle v-if="cachingOffline" class="spin" />
            <Check v-else-if="cachedByRemoteId.has(remoteCurrent.id)" />
            <CloudDownload v-else />
            <span>{{ cachedByRemoteId.has(remoteCurrent.id) ? '已缓存' : '离线缓存' }}</span>
          </button>
          <button aria-label="导出 Markdown" @click="exportActiveMarkdown"><Download /></button>
        </template>
        <template v-else-if="current">
          <button aria-label="导出 Markdown" @click="exportActiveMarkdown"><Download /></button>
          <button aria-label="编辑" @click="edit"><Pencil /></button>
          <button aria-label="删除" @click="prompt = 'delete'"><Trash2 /></button>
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

    <main ref="scroll" class="phone-main">
      <div class="page">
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

        <!-- 2. 全功能阅读页（兼容电脑图文笔记 & 手机离线缓存笔记：正文 / 导图 / 整理 / AI问答） -->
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
            <h1>{{ activeTitle }}</h1>
            <small v-if="remoteCurrent">
              {{ remoteCurrent.duration ? duration(remoteCurrent.duration) : '' }}
              <template v-if="remoteCurrent.updated_at"> · {{ remoteCurrent.updated_at.slice(0, 16).replace('T', ' ') }}</template>
            </small>
            <small v-else-if="current">
              {{ new Date(current.updated).toLocaleString('zh-CN') }}
              <template v-if="current.media"> · {{ duration(current.media.seconds) }}</template>
            </small>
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
              v-if="remoteCurrent && pcConnected"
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
                v-if="pcConnected && (remoteCurrent?.id || current?.remoteId)"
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
                <span>唤起手机 Obsidian</span>
              </button>
            </div>
            <button
              v-if="current && native && (!current.media || current.media.text)"
              class="refine"
              @click="prompt = 'refine'"
            >
              <Sparkles />AI 精读重写<ChevronRight />
            </button>
            <article class="article-body" v-html="html" @click="onReaderArticleClick"></article>
            <template v-if="current?.media?.frames?.length">
              <h2>视频画面</h2>
              <figure v-for="frame in current.media.frames" :key="frame.seconds">
                <img :src="frame.src" alt="视频画面" @click="lightboxSrc = frame.src; lightboxCap = duration(frame.seconds)" />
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
                <button type="button" class="mm-branch-head" @click="toggleBranch(branch.id)">
                  <span class="mm-badge" :style="{ background: branch.color }">{{ String(bIdx + 1).padStart(2, '0') }}</span>
                  <strong>{{ branch.title }}</strong>
                  <ChevronDown v-if="!collapsedBranches[branch.id]" />
                  <ChevronRight v-else />
                </button>
                <div v-if="!collapsedBranches[branch.id] && branch.children.length" class="mm-branch-body">
                  <div v-for="child in branch.children" :key="child.id" class="mm-subnode">
                    <div class="mm-subtitle">
                      <i :style="{ background: branch.color }" />
                      <span>{{ child.title }}</span>
                    </div>
                    <ul v-if="child.children.length" class="mm-leaf-list">
                      <li v-for="leaf in child.children" :key="leaf.id">{{ leaf.title }}</li>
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

          <!-- 子页签 D：直连电脑 ChromaDB 向量问答 -->
          <div v-else-if="readerTab === 'chat'" class="chat-mobile-box">
            <div v-if="!chatHistory.length" class="paper p-4 text-[13.5px] text-muted">
              直接向电脑端这篇笔记的知识索引提问（例如：「核心步骤有哪些？」「有哪些易错点？」）。
            </div>
            <div v-for="(msg, mIdx) in chatHistory" :key="mIdx" class="chat-bubble" :class="msg.role">
              <p class="whitespace-pre-wrap leading-7">{{ msg.content }}</p>
              <div v-if="msg.sources?.length" class="chat-sources">
                <span v-for="(src, sIdx) in msg.sources.slice(0, 3)" :key="sIdx">
                  {{ src.label || `参考 #${sIdx + 1}` }}
                </span>
              </div>
            </div>
            <div class="chat-input-bar paper">
              <input
                v-model="chatQuestion"
                placeholder="继续问这篇笔记…"
                :disabled="chatAsking"
                @keydown.enter="askRemoteQuestion"
              />
              <button type="button" class="send-btn" :disabled="chatAsking || !chatQuestion.trim()" @click="askRemoteQuestion">
                <LoaderCircle v-if="chatAsking" class="spin" />
                <Send v-else />
              </button>
            </div>
          </div>
        </section>

        <!-- 3. 设置页（电脑扫码/一键配对 + 本机离线备份） -->
        <section v-else-if="tab === 3">
          <div class="paint">
            <small>墨舟笔记 · 1.1 双模版</small>
            <h1>多端互联与设置</h1>
          </div>

          <div class="paper settings space-y-3">
            <div class="flex items-center justify-between">
              <h2 class="!m-0"><Smartphone />电脑工作台互联</h2>
              <span class="status-tag" :class="pcConnected ? 'is-ok' : ''">
                {{ pcConnected ? '已连接' : '未连接' }}
              </span>
            </div>
            <p v-if="pcConnected && pcInfo">
              已连上电脑「{{ pcInfo.app }}」· 共 <strong>{{ pcInfo.note_count }}</strong> 篇笔记 · 默认模型
              <code>{{ pcInfo.default_model_name || '已就绪' }}</code>
            </p>
            <p v-else>
              在电脑端打开「设置 → 多端互联」开启互联开关，用系统相机扫码或复制一键配对码粘贴到下方，即可在手机投递抖音 / B 站链接并同步全量图文笔记。
            </p>

            <div class="pair-fields">
              <input
                v-model.trim="pairCodeInput"
                placeholder="粘贴电脑端配对码 mozhou://pair?..."
                aria-label="一键配对码"
              />
              <div class="pair-btn-row">
                <button type="button" class="primary !w-auto flex-1" @click="pasteAndPair">
                  <ClipboardPaste />读取剪贴板一键配对
                </button>
                <button v-if="pairCodeInput" type="button" class="sub-btn" @click="connectWithPairInput">
                  连接
                </button>
              </div>
            </div>

            <details class="manual-pair">
              <summary>手动填写电脑局域网 IP 与令牌</summary>
              <div class="mt-2.5 space-y-2">
                <input v-model.trim="pcUrl" type="url" placeholder="http://192.168.1.5:38484" />
                <input v-model.trim="pcToken" type="password" autocomplete="off" placeholder="32 位配对令牌" />
                <div class="pair-btn-row">
                  <button type="button" class="sub-btn flex-1" @click="connectWithPairInput">保存并测试连接</button>
                  <button v-if="pcUrl || pcConnected" type="button" class="sub-btn is-danger" @click="disconnectPc">
                    <Unlink />断开
                  </button>
                </div>
              </div>
            </details>
          </div>

          <div class="paper settings">
            <h2>本机离线笔记与备份</h2>
            <p>手机本机现存 {{ catalog.length }} 篇（含离线缓存的电脑图文笔记）。卸载或换机前可导出 ZIP 备份。</p>
            <button @click="documentPicker?.click()"><FolderInput />导入笔记或桌面版专题 ZIP<ChevronRight /></button>
            <button :disabled="!catalog.length" @click="backup"><FileDown />全部本机笔记导出为 ZIP<ChevronRight /></button>
            <button @click="toggleColorMode"><Moon />{{ colorMode === 'dark' ? '切换浅色纸感' : '切换深色护眼' }}<ChevronRight /></button>
          </div>

          <div class="paper settings">
            <h2>离线中文转写引擎</h2>
            <p>内置离线 Vosk 普通话模型（首次转写自动展开约 65 MB），断网也能对手机本地视频抽帧与转写。</p>
          </div>
        </section>

        <!-- 4. 工作台 / 笔记库 / 队列·影音 -->
        <template v-else>
          <!-- Tab 0：双模工作台 -->
          <template v-if="tab === 0">
            <div class="paint hero">
              <small>
                {{ date }} ·
                <template v-if="pcConnected">电脑 {{ pcNotes.length }} 篇 · 手机离线 {{ catalog.length }} 篇</template>
                <template v-else>手机本机 {{ catalog.length }} 篇</template>
              </small>
              <h1>今天，记点什么？<span class="zj-seal">墨舟</span></h1>
            </div>

            <!-- 卡片 A：抖音 / B 站 / 小红书分享链接一键投递电脑生成图文笔记 -->
            <section class="paper launch remote-launch">
              <div class="remote-head">
                <strong><Sparkles />粘贴或从抖音 / B站分享链接转图文笔记</strong>
                <button type="button" class="mini-paste" @click="pasteShareClipboard">
                  <ClipboardPaste />粘贴
                </button>
              </div>
              <textarea
                v-model="shareUrl"
                rows="2"
                class="share-textarea"
                placeholder="粘贴抖音、B站、小红书、YouTube 分享文案或链接（也可直接从视频 App 点「分享 → 投递到墨舟笔记」）…"
              />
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
                <select v-if="pcInfo?.groups?.length" v-model="shareGroupId" aria-label="保存专题">
                  <option value="">置顶单条</option>
                  <option v-for="g in pcInfo.groups" :key="g.id" :value="g.id">{{ g.name }}</option>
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
                <span>
                  {{
                    submittingShare
                      ? '正在投递到电脑…'
                      : pcConnected
                        ? '投递到电脑生成图文笔记'
                        : '连接电脑工作台并投递链接'
                  }}
                </span>
              </button>

              <!-- 电脑进行中队列实时提醒 -->
              <div v-if="pcActiveTasks.length" class="active-queue-banner" @click="go(2)">
                <LoaderCircle class="spin" />
                <span>电脑正在处理 {{ pcActiveTasks.length }} 个视频任务（{{ remoteStatusLabel(pcActiveTasks[0].status) }}）</span>
                <ChevronRight />
              </div>
            </section>

            <!-- 卡片 B：手机本机离线采集与手记 -->
            <section class="paper offline-box mt-3.5">
              <div class="quick !mt-0">
                <button @click="native ? native.pickMedia() : notify('本机音视频转写请在安卓应用中运行')">
                  <Film />本机离线转写
                </button>
                <button @click="edit"><Feather />写手记</button>
                <button @click="documentPicker?.click()"><FolderInput />导入</button>
                <button @click="prompt = 'download'"><Link2 />直链</button>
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

            <!-- 最新笔记：已连电脑时优先展示电脑最新单条视频 -->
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
                  <strong>{{ rn.title }}</strong>
                  <small>
                    {{ platformName(rn.platform) }} · {{ pcGroupName(rn.group_id) || '最新单条' }} ·
                    <em class="not-italic text-accent">{{ remoteStatusLabel(rn.status) }}</em>
                    <template v-if="cachedByRemoteId.has(rn.id)"> · ✓ 已缓存手机</template>
                  </small>
                </span>
                <ChevronRight />
              </button>
            </template>

            <template v-else>
              <div v-if="!visibleLocal.length" class="paper empty">
                <h3>从第一篇笔记开始</h3>
                <p>既可连接电脑同步全部图文笔记，也可离线导入手机视频或直接写手记。</p>
                <div class="flex flex-wrap gap-2">
                  <button @click="prompt = 'pair'"><Wifi />连接电脑工作台</button>
                  <button @click="edit"><Plus />新建离线手记</button>
                </div>
              </div>
              <button v-for="n in visibleLocal" :key="n.id" class="entry" @click="show(n.id)">
                <span class="entry-mark"><Film v-if="['视频', '音频'].includes(n.source)" /><FileText v-else /></span>
                <span>
                  <strong>{{ n.title }}</strong>
                  <small>{{ n.topic || n.source }} · {{ new Date(n.updated).toLocaleDateString('zh-CN') }}</small>
                </span>
                <ChevronRight />
              </button>
            </template>
          </template>

          <!-- Tab 1：双源笔记库（电脑工作台 / 手机离线本机） -->
          <template v-else-if="tab === 1">
            <div class="paint">
              <small>
                {{ librarySource === 'pc' && pcConnected ? `电脑实时同步 · ${filteredPcNotes.length} 篇` : `手机离线存储 · ${visibleLocal.length} 篇` }}
              </small>
              <h1>笔记库</h1>
            </div>

            <!-- 数据源切换条 -->
            <div class="source-switch paper">
              <button
                type="button"
                :class="{ active: librarySource === 'pc' }"
                @click="pcConnected ? (librarySource = 'pc') : (prompt = 'pair')"
              >
                <Wifi />电脑工作台 ({{ pcNotes.length }})
              </button>
              <button
                type="button"
                :class="{ active: librarySource === 'local' }"
                @click="librarySource = 'local'"
              >
                <Smartphone />手机离线 ({{ catalog.length }})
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

            <!-- 电脑工作台列表 -->
            <template v-if="librarySource === 'pc' && pcConnected">
              <div v-if="!filteredPcNotes.length" class="paper empty">
                <h3>没有匹配的电脑笔记</h3>
                <p>试试其他关键词，或在工作台投递一条新视频链接。</p>
                <button v-if="query || topic" @click="query = ''; topic = ''">清除筛选</button>
              </div>
              <button
                v-for="rn in filteredPcNotes"
                :key="rn.id"
                class="entry"
                @click="openRemoteNote(rn)"
              >
                <span class="entry-mark"><Film /></span>
                <span class="min-w-0 flex-1">
                  <strong>{{ rn.title }}</strong>
                  <small>
                    {{ platformName(rn.platform) }} · {{ pcGroupName(rn.group_id) || '单条视频' }}
                    <template v-if="rn.duration"> · {{ duration(rn.duration) }}</template>
                    · {{ remoteStatusLabel(rn.status) }}
                    <template v-if="cachedByRemoteId.has(rn.id)"> · ✓ 已缓存</template>
                  </small>
                </span>
                <ChevronRight />
              </button>
              <div v-if="filteredPcNotes.length" class="quick mt-3">
                <button :disabled="cachingBatch" @click="batchCacheVisiblePcNotes">
                  <CloudDownload />一键离线缓存当前列表（含配图）
                </button>
              </div>
            </template>

            <!-- 手机离线本机列表 -->
            <template v-else>
              <div v-if="!visibleLocal.length" class="paper empty">
                <h3>{{ query || topic ? '没有匹配的本机笔记' : '手机离线库暂无笔记' }}</h3>
                <p>在「电脑工作台」阅读任意笔记点右上角「离线缓存」，即可连同高清配图保存到此处断网阅读。</p>
                <button v-if="query || topic" @click="query = ''; topic = ''">清除筛选</button>
                <button v-else @click="edit"><Plus />新建手记</button>
              </div>
              <button v-for="n in visibleLocal" :key="n.id" class="entry" @click="show(n.id)">
                <span class="entry-mark"><Film v-if="['视频', '音频'].includes(n.source)" /><FileText v-else /></span>
                <span>
                  <strong>{{ n.title }}</strong>
                  <small>{{ n.topic || n.source }} · {{ new Date(n.updated).toLocaleDateString('zh-CN') }}</small>
                </span>
                <ChevronRight />
              </button>
              <div v-if="visibleLocal.length" class="quick mt-3">
                <button @click="edit"><Plus />写笔记</button>
                <button @click="backup"><FileDown />导出当前 {{ visibleLocal.length }} 篇 ZIP</button>
              </div>
            </template>
          </template>

          <!-- Tab 2：电脑生成队列 & 手机本机影音笔记 -->
          <template v-else-if="tab === 2">
            <div class="paint">
              <small>{{ pcConnected ? `电脑任务队列 · 本机影音 ${visibleLocal.length} 篇` : `本机影音笔记 · ${visibleLocal.length} 篇` }}</small>
              <h1>队列与影音</h1>
            </div>

            <template v-if="pcConnected">
              <h2>
                <ListChecks />电脑生成任务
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
                  <strong>{{ rn.title }}</strong>
                  <small>{{ platformName(rn.platform) }} · {{ remoteStatusLabel(rn.status) }}</small>
                </span>
                <ChevronRight />
              </button>
            </template>

            <h2><Film />手机本机离线影音</h2>
            <div v-if="!visibleLocal.length" class="paper empty">
              <h3>还没有本机离线转写记录</h3>
              <p>无网环境下也可直接导入手机里的普通话视频，离线抽帧与语音识别。</p>
              <button @click="go(0)">去工作台导入</button>
            </div>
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

    <!-- 底部弹窗面板（进度 / 配对电脑 / AI精读 / 直链 / 删除确认） -->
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

          <template v-if="prompt === 'pair'">
            <h2><Wifi />连接电脑工作台</h2>
            <p>
              在电脑端墨舟笔记打开「设置 → 多端互联」开启允许连接，复制一键配对码发送到手机后点击下方按钮即可秒连（支持同一 Wi-Fi、手机热点或 Tailscale 异地组网）。
            </p>
            <input v-model.trim="pairCodeInput" placeholder="粘贴配对码 mozhou://pair?..." />
            <button class="primary" @click="pairCodeInput ? connectWithPairInput() : pasteAndPair()">
              <ClipboardPaste />{{ pairCodeInput ? '立即连接电脑' : '读取剪贴板一键配对' }}
            </button>
            <button v-if="pcConnected" class="danger" @click="disconnectPc(); prompt = ''">断开当前电脑连接</button>
          </template>

          <template v-else-if="prompt === 'refine'">
            <h2>AI 精读重写</h2>
            <NoteStylePicker
              v-if="canPopover"
              v-model="style"
              :label="chosenStyle.label"
              :tooltip="chosenStyle.description"
              :builtin="styles"
              :custom="[]"
              :disabled="false"
            />
            <select v-else v-model="style">
              <option v-for="s in styles" :key="s.value" :value="s.value">{{ s.label }}</option>
            </select>
            <p>{{ chosenStyle.description }}</p>
            <input v-model.trim="endpoint" type="url" placeholder="接口地址，如 https://api.openai.com/v1" />
            <input v-model.trim="model" placeholder="模型名称" />
            <input v-model.trim="secret" type="password" autocomplete="off" placeholder="API 密钥，仅本次打开期间使用" />
            <p>仅向所填服务发送当前转写或笔记文字，结果另存为新笔记。</p>
            <button class="primary" @click="refine">发送文字并生成</button>
          </template>

          <template v-else-if="prompt === 'download'">
            <h2>HTTPS 音视频直链</h2>
            <p>支持可直接下载的 HTTPS 媒体文件（最大 1 GB）。抖音 / B 站分享链接请直接在工作台投递给电脑处理。</p>
            <input v-model="url" type="url" placeholder="https://…/video.mp4" />
            <button class="primary" @click="direct">本机下载并离线转写</button>
          </template>

          <template v-else>
            <h2>{{ prompt === 'delete' ? '删除这篇本机笔记？' : '放弃未保存的修改？' }}</h2>
            <p>此操作无法撤销。</p>
            <button class="primary" @click="back">取消</button>
            <button
              class="danger"
              @click="prompt === 'delete' ? remove() : ((editing = undefined), (prompt = ''))"
            >
              {{ prompt === 'delete' ? '确认删除' : '放弃修改' }}
            </button>
          </template>
        </template>
      </section>
    </div>

    <div v-if="notice" role="status" class="toast">{{ notice }}</div>
  </div>
</template>
