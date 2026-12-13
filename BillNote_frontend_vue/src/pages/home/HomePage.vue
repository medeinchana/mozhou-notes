<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowRight,
  ArrowUpRight,
  AudioLines,
  BookOpen,
  CalendarDays,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ClipboardPaste,
  Clock3,
  History,
  Download,
  FileAudio,
  FileDown,
  Folder,
  FolderOpen,
  ImagePlus,
  Images,
  LibraryBig,
  Link2,
  LoaderCircle,
  Pencil,
  Feather,
  PlaySquare,
  Plus,
  Scissors,
  Settings2,
  Sparkles,
  Upload,
  X,
} from 'lucide-vue-next'
import { useLibraryStore, type NoteSummary } from '@/stores/library'
import {
  api,
  type ApiCollection,
  type ApiCustomNoteStyle,
  type ApiMediaDownloadJob,
  type ApiNoteStyleOption,
  type ApiVisualConfig,
} from '@/services/api'
import '@/design/workspace.css'
import { getVideoSource } from '@/utils/videoSource'
import {
  DEFAULT_NOTE_FORMATS,
  FALLBACK_BUILTIN_NOTE_STYLES,
  formatStyleTooltip,
} from '@/utils/noteStyles'
import {
  formatModelDisplayLabel,
  getSavedModelChoice,
  namedModelGroups,
  loadUsableModelGroups,
  pickDefaultModelFromGroups,
  saveModelChoice,
  type ModelOptionItem,
} from '@/utils/modelPicker'
import { currentTheme } from '@/design/themes'
import NoteCard from '@/components/common/NoteCard.vue'
import NoteStylePicker from './NoteStylePicker.vue'
import VisualModePicker from '@/components/note/VisualModePicker.vue'
import ComposerPicker from './ComposerPicker.vue'
import { chooseTopicCover, coverCount, topicCoverIndex, topicCoverStyle } from '@/utils/topicCover'

const router = useRouter()
const library = useLibraryStore()
const completedCount = computed(() => library.notes.filter(note => note.status === 'done').length)
const preparedCount = computed(() => library.notes.filter(note => note.status === 'prepared').length)
const activeCount = computed(() => library.notes.filter(note => note.status === 'running' || note.status === 'pending').length)
const optionsOpen = ref(false)
const noteFilter = ref('all')
const showAllNotes = ref(false)
const recentLimit = 4
const expandedFolderId = ref<string | null>(null)
const folderDrawer = ref<HTMLElement>()
const coverPickerOpen = ref(false)
const topicSearch = ref('')
const topicPage = ref(1)
const matchingGroups = computed(() => {
  const query = topicSearch.value.trim().toLowerCase()
  return library.sortedGroups.filter(group => group.name.toLowerCase().includes(query))
})
const topicPages = computed(() => Math.max(1, Math.ceil(matchingGroups.value.length / 4)))
const visibleGroups = computed(() => matchingGroups.value.slice((topicPage.value - 1) * 4, topicPage.value * 4))
watch(topicSearch, () => { topicPage.value = 1 })
watch(topicPages, pages => { topicPage.value = Math.min(topicPage.value, pages) })
watch(visibleGroups, groups => {
  if (!groups.some(group => group.id === expandedFolderId.value)) expandedFolderId.value = null
})

const timeGreeting = computed(() => {
  const hour = new Date().getHours()
  if (hour < 6) return '夜深了'
  if (hour < 12) return '早上好'
  if (hour < 14) return '中午好'
  if (hour < 18) return '下午好'
  return '晚上好'
})

const noteFilters = computed(() => [
  { id: 'all', label: '全部', count: library.notes.length },
  ...(library.groups.length && library.ungrouped.length ? [{ id: 'single', label: '单条', count: library.ungrouped.length }] : []),
  ...(completedCount.value ? [{ id: 'done', label: '已完成', count: completedCount.value }] : []),
  ...(preparedCount.value > 0 ? [{ id: 'prepared', label: '待写入', count: preparedCount.value }] : []),
  ...(activeCount.value > 0 ? [{ id: 'active', label: '进行中', count: activeCount.value }] : []),
  ...(library.notes.some(note => note.status === 'failed')
    ? [{ id: 'failed', label: '需处理', count: library.notes.filter(note => note.status === 'failed').length }]
    : []),
])
watch(noteFilters, filters => {
  if (!filters.some(filter => filter.id === noteFilter.value)) noteFilter.value = 'all'
})
watch(noteFilter, () => { showAllNotes.value = false })
const filteredNotes = computed(() => {
  if (noteFilter.value === 'all') return library.sortedNotes
  if (noteFilter.value === 'single') return library.ungrouped
  return library.sortedNotes.filter(note => noteFilter.value === 'active'
    ? note.status === 'running' || note.status === 'pending'
    : note.status === noteFilter.value)
})
const recentNotes = computed(() =>
  showAllNotes.value ? filteredNotes.value : filteredNotes.value.slice(0, recentLimit),
)
const activeFolder = computed(() => library.groups.find(g => g.id === expandedFolderId.value))
const activeFolderNotes = computed(() => activeFolder.value ? library.notesOfGroup(activeFolder.value.id) : [])

async function toggleFolderCard(id: string) {
  coverPickerOpen.value = false
  expandedFolderId.value = expandedFolderId.value === id ? null : id
  await nextTick()
  folderDrawer.value?.focus({ preventScroll: true })
  folderDrawer.value?.scrollIntoView({ block: 'nearest' })
}
const today = new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric', weekday: 'long', timeZone: 'Asia/Shanghai' })
  .format(new Date())
  .replace(/(日)(星期)/, '$1 · $2')
const urlInput = ref<HTMLInputElement | null>(null)
const localFileInput = ref<HTMLInputElement | null>(null)
const submitting = ref(false)
const uploadingLocal = ref(false)
const uploadStatusText = ref('')
const isDraggingFile = ref(false)
let dragDepth = 0
const LOCAL_AUDIO_EXTS = ['.mp3', '.m4a', '.wav', '.flac', '.aac', '.ogg']
const LOCAL_IMAGE_EXTS = ['.jpg', '.jpeg', '.png', '.webp']
const LOCAL_MEDIA_EXTS = ['.mp4', '.mkv', '.mov', '.webm', '.flv', ...LOCAL_AUDIO_EXTS, ...LOCAL_IMAGE_EXTS]
const configLoading = ref(true)
const transcriberLabel = ref('正在读取')
const transcriberReady = ref<boolean | null>(null)
const transcriberGpuBadge = ref('')
const transcriberCuda = ref(false)

function shortGpuName(raw?: string | null): string {
  return (raw || '').replace(/^NVIDIA\s+GeForce\s+/i, '').trim()
}

async function loadTranscriberStatus() {
  try {
    const config = await api.getTranscriberConfig()
    const engine = config.available_types.find(item => item.value === config.transcriber_type)?.label ?? config.transcriber_type
    transcriberLabel.value = engine
    if (config.transcriber_type === 'funasr') {
      transcriberReady.value = Boolean(config.funasr_ready)
      transcriberCuda.value = Boolean(config.cuda_available)
      const gpu = shortGpuName(config.gpu_name)
      transcriberGpuBadge.value = config.cuda_available ? (gpu ? `${gpu} CUDA` : 'CUDA 加速') : 'CPU 模式'
    } else {
      transcriberReady.value = !config.credential_errors?.[config.transcriber_type]
      transcriberCuda.value = false
      transcriberGpuBadge.value = ''
    }
  } catch {
    transcriberReady.value = null
    transcriberCuda.value = false
    transcriberGpuBadge.value = ''
    transcriberLabel.value = '暂时无法读取，请检查设置'
  }
}

async function pasteLink() {
  try {
    url.value = (await navigator.clipboard.readText()).trim()
    urlInput.value?.focus()
  } catch {
    submitted.value = '无法读取剪贴板，请在输入框按 Ctrl + V 粘贴。'
    urlInput.value?.focus()
  }
}

const url = ref(new URLSearchParams(window.location.search).get('url') || '')
const section = ref('')
const submitted = ref('')
const submitSuccess = ref('')
const newGroupOpen = ref(false)
const newGroupName = ref('')
const newGroupError = ref('')
const editingGroupId = ref('')
const editingGroupName = ref('')
const models = ref<ModelOptionItem[]>([])
const selectedModelKey = ref('')
const selectedOption = computed(() => models.value.find(model => model.value === selectedModelKey.value))
const canSubmit = computed(() => Boolean(videoSource.value && selectedOption.value) && !submitting.value && !configLoading.value)
const primaryActionLabel = computed(() => submitting.value ? '提交中…' : '生成笔记')
const configError = ref('')
const collection = ref<ApiCollection | null>(null)
const collectionLoading = ref(false)
const collectionError = ref('')
const selectedCollectionIds = ref<string[]>([])
const rangeStart = ref(1)
const rangeEnd = ref(1)
const batchGroupId = ref('')
const selectedGroupId = ref('')
const groupChoices = computed(() => [
  { value: '', label: '未分组', count: library.ungrouped.length },
  ...library.sortedGroups.map(group => ({
    value: group.id, label: group.name, count: library.notesOfGroup(group.id).length, group,
  })),
])

// 画面识别：默认关闭（日常极速语音转笔记优先）
const imageRecognition = ref(false)
const visualMode = ref<'keyframes' | 'agent-clips'>('keyframes')
const visualConsent = ref(false)
watch([imageRecognition, url, section], () => { visualConsent.value = false })
const visualConfig = ref<ApiVisualConfig | null>(null)
const keyframesReady = computed(() => Boolean(visualConfig.value?.mode_ready?.keyframes ?? visualConfig.value?.ready))
const agentClipsReady = computed(() => Boolean(visualConfig.value?.mode_ready?.['agent-clips']))
const anyVisualReady = computed(() => keyframesReady.value || agentClipsReady.value)
const currentVisualModeReady = computed(() =>
  visualMode.value === 'keyframes' ? keyframesReady.value : agentClipsReady.value,
)
const currentVisualModeMissing = computed(
  () => visualConfig.value?.mode_missing?.[visualMode.value] ?? visualConfig.value?.missing ?? [],
)
const visualModelLabel = computed(() => formatModelDisplayLabel(
  visualConfig.value?.provider_id || '', visualConfig.value?.model || visualConfig.value?.model_name || '未配置',
))

// 独立仅下载视频 / 音频任务
const downloadingMedia = ref(false)
const downloadJobs = ref<ApiMediaDownloadJob[]>([])
const downloadError = ref('')
const downloadNotice = ref('')
const hasActiveDownload = computed(() =>
  downloadJobs.value.some(job => job.status === 'queued' || job.status === 'running'),
)
const recentDownloadJobs = computed(() => downloadJobs.value.slice(0, 5))

const batchConcurrency = ref(3)
const batchBusy = ref(false)
const batchProgress = ref('')
let collectionTimer: number | undefined
let downloadTimer: number | undefined

const videoSource = computed(() => getVideoSource(url.value))
const isBilibili = computed(() => videoSource.value?.platform === 'bilibili')
let refreshTimer: number | undefined

function normalizeSection(raw: string): string {
  return raw
    .trim()
    .replace(/：/g, ':')
    .replace(/[～~—–]/g, '-')
    .replace(/\s*-\s*/g, '-')
}

watch(selectedModelKey, value => {
  if (!configLoading.value && value) {
    saveModelChoice(value)
  }
})

async function loadDownloadJobs() {
  try {
    const jobs = await api.listMediaDownloads()
    downloadJobs.value = Array.isArray(jobs) ? jobs : []
  } catch {
    // 静默忽略未启动或短暂网络错误
  }
}

watch(() => library.groups.map(group => group.id), ids => {
  if (selectedGroupId.value && !ids.includes(selectedGroupId.value)) selectedGroupId.value = ''
})

watch(url, value => {
  submitted.value = ''
  downloadError.value = ''
  if (value.trim()) {
    submitSuccess.value = ''
    downloadNotice.value = ''
  }
  if (collectionTimer) window.clearTimeout(collectionTimer)
  collection.value = null
  batchGroupId.value = ''
  batchProgress.value = ''
  collectionLoading.value = false
  selectedCollectionIds.value = []
  collectionError.value = ''
  if (getVideoSource(value)?.platform !== 'bilibili') return
  collectionTimer = window.setTimeout(loadCollection, 700)
})

function refreshVisibleWorkspace() {
  if (document.hidden) return
  void library.load()
  if (hasActiveDownload.value) void loadDownloadJobs()
}

onMounted(() => {
  api
    .getVisualConfig()
    .then(value => {
      visualConfig.value = value
    })
    .catch(() => {
      visualConfig.value = {
        ready: false,
        missing: ['暂时无法读取识别配置'],
        mode_ready: { keyframes: false, 'agent-clips': false },
        mode_missing: { keyframes: ['暂时无法读取识别配置'], 'agent-clips': ['暂时无法读取识别配置'] },
        provider_id: '',
        model_name: '',
        model: '',
        longcat_configured: false,
        longcat_source: 'none',
        max_frames: 40,
        engine: 'builtin-scout',
      }
    })
  void library.load()
  void loadModelConfig()
  void loadNoteStyles()
  void loadTranscriberStatus()
  void loadDownloadJobs()
  if (isBilibili.value) void loadCollection()
  document.addEventListener('visibilitychange', refreshVisibleWorkspace)
  let idleTicks = 0
  refreshTimer = window.setInterval(() => {
    if (document.hidden) return
    if (!activeCount.value && !library.error && ++idleTicks < 6) return
    idleTicks = 0
    void library.load()
  }, 5000)
  downloadTimer = window.setInterval(() => {
    if (!document.hidden && hasActiveDownload.value) void loadDownloadJobs()
  }, 3000)
})

onUnmounted(() => {
  document.removeEventListener('visibilitychange', refreshVisibleWorkspace)
  if (refreshTimer) window.clearInterval(refreshTimer)
  if (downloadTimer) window.clearInterval(downloadTimer)
  if (collectionTimer) window.clearTimeout(collectionTimer)
})

async function loadModelConfig() {
  configLoading.value = true
  configError.value = ''
  const savedChoice = getSavedModelChoice()
  try {
    const groups = namedModelGroups(await loadUsableModelGroups())
    models.value = groups.flatMap(group => group.models)
    selectedModelKey.value = pickDefaultModelFromGroups(groups, savedChoice)?.value ?? ''
    if (!models.value.length) configError.value = '还没有可选的生成模型，请先在设置里启用一个具体模型。'
  } catch (error) {
    selectedModelKey.value = ''
    configError.value = error instanceof Error ? error.message : String(error)
  } finally {
    configLoading.value = false
  }
}

const showError = computed(() => url.value.trim().length > 0 && !videoSource.value)

const formats = [...DEFAULT_NOTE_FORMATS]
const builtinStyles = ref<ApiNoteStyleOption[]>([...FALLBACK_BUILTIN_NOTE_STYLES])
const customStyles = ref<ApiCustomNoteStyle[]>([])
const selectedStyle = ref('detailed')
const selectedStyleLabel = computed(() => {
  const custom = customStyles.value.find(item => (item.value || item.id) === selectedStyle.value)
  if (custom) return custom.label || custom.name
  const builtin = builtinStyles.value.find(item => item.value === selectedStyle.value)
  return builtin?.label || ''
})
const selectedStyleTooltip = computed(() =>
  formatStyleTooltip(selectedStyle.value, builtinStyles.value, customStyles.value),
)

async function loadNoteStyles() {
  try {
    const data = await api.getNoteStyles()
    if (Array.isArray(data.builtin) && data.builtin.length) {
      builtinStyles.value = data.builtin
    }
    customStyles.value = Array.isArray(data.custom) ? data.custom : []
    const validValues = new Set([
      ...builtinStyles.value.map(item => item.value),
      ...customStyles.value.map(item => item.value || item.id),
    ])
    if (data.default_style && validValues.has(data.default_style)) {
      selectedStyle.value = data.default_style
    } else if (!validValues.has(selectedStyle.value)) {
      selectedStyle.value = builtinStyles.value[0]?.value || 'detailed'
    }
  } catch {
    // 接口暂不可用时保留 13 套内置风格兜底
  }
}

const collectedItems = computed(() => collection.value?.items ?? [])
const selectedCollectionItems = computed(() =>
  collectedItems.value.filter(item => selectedCollectionIds.value.includes(item.video_id)),
)

const previewHint = computed(() => {
  const platform = videoSource.value?.platform
  if (platform === 'bilibili') return '解析后显示封面、标题、UP 主与时长；支持多 P / 合集识别与时间段截取。'
  if (platform === 'douyin') {
    return videoSource.value?.isImagePost
      ? '自动提取抖音无水印图集原图与文案，并结合视觉模型拆解图中干货。'
      : '支持抖音视频与无水印图集解析；若提示访问受限，请更新抖音 Cookie。'
  }
  if (platform === 'xiaohongshu') return '自动解包短链，支持视频笔记与多图无水印原图/实况图提取及多模态图文拆解。'
  if (platform === 'wechat') return '自动提取微信公众号正文与懒加载高清插图，结合视觉模型生成结构化笔记。'
  if (platform === 'x') return '支持 X / Twitter 视频、多图推文及长文章提取与结构化笔记生成。'
  if (platform === 'youtube') return '支持自动防风控回退与时间段截取，可直接生成笔记或仅下载音视频。'
  if (platform === 'hls') return '检测到 M3U8 流地址，支持直接转写生成笔记或下载保存到视频区。'
  if (platform === 'direct') {
    return videoSource.value?.kind === 'image'
      ? '检测到高清图片直链，将自动下载原图并进行多模态图文拆解。'
      : '检测到媒体直链，支持按需截取时间段、转写生成笔记或直接保存。'
  }
  return '全平台通用解析（视频 / 图文帖 / 网页专栏），可直接生成笔记或仅下载媒体原图。'
})

const previewCookieLink = computed<{ to: string; text: string } | null>(() => {
  const platform = videoSource.value?.platform
  if (platform === 'douyin') return { to: '/settings?tab=douyin', text: '抖音 Cookie 设置' }
  if (platform === 'xiaohongshu') return { to: '/settings?tab=xiaohongshu', text: '小红书 Cookie 设置' }
  if (platform === 'bilibili') return { to: '/settings?tab=bilibili', text: 'B 站 Cookie 设置' }
  return null
})

async function loadCollection() {
  if (!isBilibili.value) return
  const requestedUrl = url.value
  collectionLoading.value = true
  collectionError.value = ''
  try {
    const data = await api.getCollection(videoSource.value!.url)
    if (requestedUrl !== url.value) return
    collection.value = data
    rangeStart.value = 1
    rangeEnd.value = data.total
  } catch (error) {
    if (requestedUrl !== url.value) return
    collectionError.value = error instanceof Error ? error.message : String(error)
  } finally {
    if (requestedUrl === url.value) collectionLoading.value = false
  }
}

function toggleCollectionItem(id: string) {
  selectedCollectionIds.value = selectedCollectionIds.value.includes(id)
    ? selectedCollectionIds.value.filter(item => item !== id)
    : [...selectedCollectionIds.value, id]
}

function selectUngenerated() {
  if (!collection.value) return
  selectedCollectionIds.value = collection.value.items.filter(item => !item.generated).map(item => item.video_id)
}

function clearCollectionSelection() {
  selectedCollectionIds.value = []
}

function applyCollectionRange() {
  if (!collection.value) return
  const start = Math.max(1, Math.min(rangeStart.value, collection.value.total))
  const end = Math.max(start, Math.min(rangeEnd.value, collection.value.total))
  rangeStart.value = start
  rangeEnd.value = end
  selectedCollectionIds.value = collection.value.items
    .slice(start - 1, end)
    .filter(item => !item.generated)
    .map(item => item.video_id)
}

function submissionIssue(model: ModelOptionItem | undefined, withImages: boolean) {
  if (!model) return configError.value || '请先在设置中配置可用模型服务'
  if (!withImages) return ''
  if (!currentVisualModeReady.value) {
    return `当前图文笔记配图模式暂不可用（${currentVisualModeMissing.value.join('、') || '缺少配置'}），请先前往「设置 → 画面识别」配置。`
  }
  if (visualMode.value === 'agent-clips' && !visualConsent.value) {
    return '请先确认是否同意发送转写并临时托管自动选出的视频片段。'
  }
  return ''
}

async function generateCollection() {
  if (!collection.value || !selectedCollectionItems.value.length || batchBusy.value) return
  const model = selectedOption.value
  const issue = submissionIssue(model, imageRecognition.value)
  if (!model || issue) {
    batchProgress.value = issue
    return
  }
  batchBusy.value = true
  batchProgress.value = `0 / ${selectedCollectionItems.value.length}`
  try {
    let groupId = batchGroupId.value || null
    if (!groupId) {
      const name = collection.value.title.slice(0, 30) || '课程合集'
      const existing = library.groups.find(group => group.name === name)
      groupId = existing?.id ?? (await api.createGroup(name)).id
      batchGroupId.value = groupId
      await library.load()
    }
    let done = 0
    const result = await api.generateBatch({
      items: selectedCollectionItems.value.map(item => ({ video_url: item.url, title: item.title })),
      platform: 'bilibili',
      quality: 'medium',
      model_name: model.modelName,
      provider_id: model.providerId,
      style: selectedStyle.value,
      format: formats,
      group_id: groupId || undefined,
      batch_concurrency: batchConcurrency.value,
      image_recognition: imageRecognition.value,
      visual_mode: visualMode.value,
      visual_public_upload_consent: imageRecognition.value && visualMode.value === 'agent-clips' && visualConsent.value,
    })
    done = result.count
    batchProgress.value = `已加入任务队列：${done} 集 · 并发 ${result.concurrency}`
    await library.load()
    router.push('/tasks')
  } catch (error) {
    batchProgress.value = error instanceof Error ? error.message : String(error)
  } finally {
    batchBusy.value = false
  }
}

async function submit() {
  const source = videoSource.value
  if (!source || submitting.value) return
  const model = selectedOption.value
  const issue = submissionIssue(model, imageRecognition.value)
  if (!model || issue) {
    submitted.value = issue
    return
  }
  submitting.value = true
  submitted.value = ''
  submitSuccess.value = ''
  const groupId = selectedGroupId.value || null
  const normalizedSection = normalizeSection(section.value)
  try {
    const { task_id } = await api.generateNote({
      video_url: source.url,
      platform: source.platform,
      section: normalizedSection || undefined,
      image_recognition: imageRecognition.value,
      visual_mode: visualMode.value,
      visual_public_upload_consent: imageRecognition.value && visualMode.value === 'agent-clips' && visualConsent.value,
      quality: 'medium',
      model_name: model.modelName,
      provider_id: model.providerId,
      style: selectedStyle.value,
      format: formats,
      group_id: groupId || undefined,
    })
    library.addPendingNote({
      id: task_id,
      title: `正在解析${source.label}视频…`,
      author: source.label,
      platformLabel: source.label,
      duration: '--:--',
      style: selectedStyleLabel.value || `${source.label}笔记`,
      groupId,
    })
    url.value = ''
    submitSuccess.value = `已加入生成队列${normalizedSection ? `（时间段 ${normalizedSection}）` : ''}，将保存到「${library.groupName(groupId)}」，可以继续添加视频。`
  } catch (error) {
    submitted.value = error instanceof Error ? error.message : String(error)
  } finally {
    submitting.value = false
  }
}

function formatLocalSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

function isSupportedLocalMedia(filename: string): boolean {
  const lower = filename.toLowerCase()
  return LOCAL_MEDIA_EXTS.some(ext => lower.endsWith(ext))
}

function isLocalImageFile(filename: string): boolean {
  const lower = filename.toLowerCase()
  return LOCAL_IMAGE_EXTS.some(ext => lower.endsWith(ext))
}

function triggerLocalFilePicker() {
  if (uploadingLocal.value || submitting.value) return
  localFileInput.value?.click()
}

function onLocalFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  if (!files.length) return
  if (files.length > 1 || isLocalImageFile(files[0].name)) {
    void handleLocalGalleryFiles(files)
  } else {
    void handleLocalFile(files[0])
  }
}

function onDragEnter(event: DragEvent) {
  if (!event.dataTransfer?.types?.includes('Files')) return
  dragDepth += 1
  isDraggingFile.value = true
}

function onDragOver(event: DragEvent) {
  if (!event.dataTransfer?.types?.includes('Files')) return
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
  isDraggingFile.value = true
}

function onDragLeave(event: DragEvent) {
  if (!event.dataTransfer?.types?.includes('Files')) return
  dragDepth = Math.max(0, dragDepth - 1)
  if (dragDepth === 0) isDraggingFile.value = false
}

function onDropFile(event: DragEvent) {
  dragDepth = 0
  isDraggingFile.value = false
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (!files.length) return
  if (files.length > 1 || isLocalImageFile(files[0].name)) {
    void handleLocalGalleryFiles(files)
  } else {
    void handleLocalFile(files[0])
  }
}

async function handleLocalGalleryFiles(files: File[]) {
  if (uploadingLocal.value || submitting.value) return
  const allImages = files.every(f => isLocalImageFile(f.name))
  if (!allImages) {
    if (files.length === 1) {
      await handleLocalFile(files[0])
      return
    }
    submitted.value = `多文件批量导入仅支持 JPG / PNG / WebP 图片；音视频请单个导入。`
    if (localFileInput.value) localFileInput.value.value = ''
    return
  }
  const model = selectedOption.value
  if (!model) {
    submitted.value = configError.value || '请先在设置中配置可用模型服务'
    if (localFileInput.value) localFileInput.value.value = ''
    return
  }

  uploadingLocal.value = true
  submitted.value = ''
  submitSuccess.value = ''
  const totalBytes = files.reduce((acc, item) => acc + item.size, 0)
  uploadStatusText.value = `正在上传 ${files.length} 张图片（${formatLocalSize(totalBytes)}）…`
  const groupId = selectedGroupId.value || null

  try {
    const uploaded = await api.uploadLocalGallery(files)
    uploadStatusText.value = `上传完成，正在对「${uploaded.title}」执行多模态图文分析…`
    const { task_id } = await api.generateNote({
      video_url: uploaded.url,
      platform: 'local',
      image_recognition: false,
      visual_mode: 'keyframes',
      visual_public_upload_consent: false,
      quality: 'medium',
      model_name: model.modelName,
      provider_id: model.providerId,
      style: selectedStyle.value,
      format: formats,
      group_id: groupId || undefined,
    })
    library.addPendingNote({
      id: task_id,
      title: uploaded.title,
      author: '本地图文',
      platformLabel: '本地图文',
      duration: `${uploaded.count} 张原图`,
      style: selectedStyleLabel.value || '图文笔记',
      groupId,
    })
    submitSuccess.value = `已上传 ${uploaded.count} 张图片并加入图文分析队列，将保存到「${library.groupName(groupId)}」。`
  } catch (error) {
    submitted.value = error instanceof Error ? error.message : String(error)
  } finally {
    uploadingLocal.value = false
    uploadStatusText.value = ''
    if (localFileInput.value) localFileInput.value.value = ''
  }
}

async function handleLocalFile(file: File) {
  if (uploadingLocal.value || submitting.value) return
  if (!isSupportedLocalMedia(file.name)) {
    submitted.value = `暂不支持该文件格式，请选择 ${LOCAL_MEDIA_EXTS.join('、')} 文件。`
    if (localFileInput.value) localFileInput.value.value = ''
    return
  }
  const audioOnly = LOCAL_AUDIO_EXTS.some(ext => file.name.toLowerCase().endsWith(ext))
  const withImages = imageRecognition.value && !audioOnly
  const model = selectedOption.value
  const issue = submissionIssue(model, withImages)
  if (!model || issue) {
    submitted.value = issue
    if (localFileInput.value) localFileInput.value.value = ''
    return
  }

  uploadingLocal.value = true
  submitted.value = ''
  submitSuccess.value = ''
  uploadStatusText.value = `正在上传「${file.name}」（${formatLocalSize(file.size)}）…`
  const groupId = selectedGroupId.value || null
  const normalizedSection = normalizeSection(section.value)

  try {
    const uploaded = await api.uploadLocalMedia(file)
    const displayName = uploaded.original_name || file.name
    uploadStatusText.value = `上传完成，正在为「${displayName}」提交笔记生成任务…`
    const { task_id } = await api.generateNote({
      video_url: uploaded.url,
      platform: 'local',
      section: normalizedSection || undefined,
      image_recognition: withImages,
      visual_mode: visualMode.value,
      visual_public_upload_consent: withImages && visualMode.value === 'agent-clips' && visualConsent.value,
      quality: 'medium',
      model_name: model.modelName,
      provider_id: model.providerId,
      style: selectedStyle.value,
      format: formats,
      group_id: groupId || undefined,
    })
    library.addPendingNote({
      id: task_id,
      title: displayName.replace(/\.[^.]+$/, '') || displayName,
      author: '本地文件',
      platformLabel: '本地文件',
      duration: '--:--',
      style: selectedStyleLabel.value || '本地文件笔记',
      groupId,
    })
    visualConsent.value = false
    submitSuccess.value = `本地文件「${displayName}」已上传并加入生成队列${normalizedSection ? `（时间段 ${normalizedSection}）` : ''}，将保存到「${library.groupName(groupId)}」。`
    if (audioOnly) submitSuccess.value += '纯音频仅使用语音转写生成笔记。'
  } catch (error) {
    submitted.value = error instanceof Error ? error.message : String(error)
  } finally {
    uploadingLocal.value = false
    uploadStatusText.value = ''
    if (localFileInput.value) localFileInput.value.value = ''
  }
}

async function startQuickDownload(audioOnly: boolean) {
  const source = videoSource.value
  if (!source || downloadingMedia.value) return
  downloadingMedia.value = true
  downloadError.value = ''
  downloadNotice.value = ''
  const normalizedSection = normalizeSection(section.value)
  try {
    const started = await api.startMediaDownload({
      url: source.url,
      audio_only: audioOnly,
      quality: 'medium',
      section: normalizedSection || undefined,
    })
    const mediaNoun = audioOnly ? '音频' : (source.isImagePost ? '原图' : '媒体')
    downloadNotice.value = `已提交${started.label}${mediaNoun}下载${normalizedSection ? `（时间段 ${normalizedSection}）` : ''}，完成后可在「视频库」查看。`
    await loadDownloadJobs()
  } catch (error) {
    downloadError.value = error instanceof Error ? error.message : String(error)
  } finally {
    downloadingMedia.value = false
  }
}

function downloadStatusLabel(status: string): string {
  if (status === 'done') return '已完成'
  if (status === 'running') return '下载中'
  if (status === 'queued') return '排队中'
  if (status === 'failed') return '失败'
  return status
}

async function createGroup() {
  const group = await library.createGroup(newGroupName.value)
  if (!group) {
    newGroupError.value = newGroupName.value.trim() ? '分组创建失败（可能重名）' : '请输入分组名'
    return
  }
  newGroupName.value = ''
  newGroupError.value = ''
  newGroupOpen.value = false
  topicSearch.value = ''
  await nextTick()
  topicPage.value = Math.floor(library.sortedGroups.findIndex(item => item.id === group.id) / 4) + 1
  await toggleFolderCard(group.id)
}

function openNote(note: NoteSummary) {
  router.push(note.status === 'done' || note.status === 'prepared' ? `/notes/${note.id}` : `/tasks/${note.id}`)
}

function startRename(group: { id: string; name: string }) {
  editingGroupId.value = group.id
  editingGroupName.value = group.name
}

async function commitRename() {
  if (!editingGroupId.value) return
  const id = editingGroupId.value
  const name = editingGroupName.value
  editingGroupId.value = ''
  editingGroupName.value = ''
  await library.renameGroup(id, name)
}

function cancelRename() {
  editingGroupId.value = ''
  editingGroupName.value = ''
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
    submitted.value = error instanceof Error ? error.message : String(error)
  }
}

function statusBadgeClass(status: NoteSummary['status']) {
  if (status === 'done') return 'text-success'
  if (status === 'prepared') return 'rounded-full border border-accent/25 bg-accent-soft px-2 py-0.5 font-medium text-accent'
  if (status === 'running') return 'text-accent'
  if (status === 'failed') return 'text-red-500'
  return 'text-faint'
}

function statusDotClass(status: NoteSummary['status']) {
  if (status === 'done') return 'bg-success'
  if (status === 'prepared' || status === 'running') return 'bg-accent'
  if (status === 'failed') return 'bg-red-500'
  return 'bg-faint'
}
</script>

<template>
  <div class="study-home h-full overflow-y-auto">
    <div :class="currentTheme === 'shinchan' ? 'study-workspace workspace-v2' : 'atelier-home-canvas'">
      <template v-if="currentTheme === 'shinchan'">
        <div class="study-welcome">
          <div>
            <p class="study-eyebrow"><span /> 我的书房 · 学习工作台</p>
            <h1>今天，也要好好学习呀！</h1>
            <p class="study-intro">把视频里的灵感，整理成可以反复翻阅的静谧笔记。</p>
          </div>
          <img
            class="shinchan-hero"
            src="/illustrations/shinchan-study-v2.png"
            alt="小新与小白的主题学习插画"
            width="420"
            height="240"
          />
          <span class="workspace-date"><Clock3 :size="13" /> {{ today }}</span>
        </div>

        <div class="workspace-stats" aria-label="学习概览">
          <RouterLink to="/library" class="workspace-stat">
            <span class="stat-icon"><BookOpen :size="18" :stroke-width="1.8" /></span>
            <div><span>已积累笔记</span><strong>{{ completedCount }}<small>篇</small></strong></div>
            <ArrowUpRight :size="15" />
          </RouterLink>
          <RouterLink to="/tasks" class="workspace-stat">
            <span class="stat-icon stat-icon-warm"><Clock3 :size="18" :stroke-width="1.8" /></span>
            <div><span>进行中任务</span><strong>{{ activeCount }}<small>个</small></strong></div>
            <ArrowUpRight :size="15" />
          </RouterLink>
          <RouterLink to="/library" class="workspace-stat">
            <span class="stat-icon stat-icon-neutral"><Folder :size="18" :stroke-width="1.8" /></span>
            <div><span>课程分组</span><strong>{{ library.groups.length }}<small>组</small></strong></div>
            <ArrowUpRight :size="15" />
          </RouterLink>
        </div>
      </template>

      <div class="zj-desk">
        <header v-if="currentTheme !== 'shinchan'" class="zj-hero-banner">
          <div class="zj-hero-stat">
            <CalendarDays :size="15" /> {{ today }}
            <span v-if="completedCount">已整理 <strong>{{ completedCount }}</strong> 篇笔记</span>
            <span v-if="preparedCount"><strong>{{ preparedCount }}</strong> 篇待写入</span>
          </div>
          <h1>今天，记点什么？<span class="zj-seal" aria-hidden="true">墨舟</span></h1>
        </header>

        <section
          class="zj-composer relative"
          aria-label="新建学习笔记"
          @dragenter.prevent="onDragEnter"
          @dragover.prevent="onDragOver"
          @dragleave.prevent="onDragLeave"
          @drop.prevent="onDropFile"
        >
          <input
            ref="localFileInput"
            type="file"
            multiple
            :accept="LOCAL_MEDIA_EXTS.join(',')"
            class="sr-only"
            aria-label="选择本地音视频或图片文件"
            @change="onLocalFileChange"
          />
          <div v-if="isDraggingFile" class="workspace-drop-overlay !inset-0" aria-hidden="true">
            <div class="workspace-drop-overlay-inner">
              <Upload :size="22" :stroke-width="1.8" />
              <strong>松开上传本地音视频或多张图片生成笔记</strong>
              <span>支持 MP4、MKV、MP3、WAV 及 JPG / PNG / WebP 多图卡</span>
            </div>
          </div>

          <div class="zj-input-row">
            <div class="zj-url-box" :class="{ 'is-drag-over': isDraggingFile }">
              <Link2 :size="21" :stroke-width="1.85" class="shrink-0 text-muted" />
              <input
                v-model="url"
                ref="urlInput"
                class="min-w-0 flex-1 bg-transparent text-[15px] text-ink outline-none placeholder:text-faint"
                placeholder="粘贴视频 / 小红书·抖音图文 / 公众号长文链接，或分享文案"
                aria-label="视频或图文链接及分享文案"
                :aria-invalid="showError"
                aria-describedby="workspace-link-help"
                :disabled="submitting"
                @keydown.enter="submit"
              />
              <span
                v-if="videoSource"
                class="rounded-md bg-accent-soft px-2 py-0.5 text-[11.5px] font-semibold text-accent"
                data-testid="platform-badge"
              >
                {{ videoSource.label }}
              </span>
              <button
                v-if="url && !submitting"
                type="button"
                class="rounded-md p-1 text-faint hover:bg-surface-2 hover:text-ink"
                aria-label="清空课程链接"
                @click="url = ''; urlInput?.focus()"
              >
                <X :size="15" />
              </button>
              <button v-if="!url" type="button" class="zj-paste-btn" @click="pasteLink">
                <ClipboardPaste :size="14" class="text-muted" />
                <span>粘贴</span>
              </button>
            </div>
          </div>

          <div class="zj-controls-bar" :class="{ 'is-expanded': optionsOpen }">
            <button
              type="button"
              class="zj-tool zj-import"
              :disabled="uploadingLocal || submitting"
              title="上传本地音视频或多张图文截图"
              @click="triggerLocalFilePicker"
            >
              <LoaderCircle v-if="uploadingLocal" :size="13.5" class="workspace-spinner" />
              <FolderOpen v-else :size="16" />
              <span>{{ uploadingLocal ? '上传中' : '本地导入' }}</span>
            </button>
            <NoteStylePicker
              v-model="selectedStyle"
              :builtin="builtinStyles"
              :custom="customStyles"
              :label="selectedStyleLabel"
              :tooltip="selectedStyleTooltip"
              :disabled="submitting"
            />
            <button
              type="button"
              class="zj-tool zj-options"
              :aria-expanded="optionsOpen"
              title="设置图文笔记、处理范围或下载音视频"
              aria-controls="zj-options-panel"
              @click="optionsOpen = !optionsOpen"
            >
              <Settings2 :size="16" />
              <span v-if="!optionsOpen && (section || imageRecognition)" class="zj-current-opts">{{ section || '图文' }}</span>
              <span>设置与下载</span>
              <ChevronDown :size="14" />
            </button>

            <ComposerPicker
              v-if="optionsOpen" v-model="selectedModelKey" kind="model" :items="models"
              :loading="configLoading" :disabled="submitting || uploadingLocal || batchBusy || !models.length"
            />
            <ComposerPicker
              v-if="optionsOpen" v-model="selectedGroupId" kind="group" :items="groupChoices"
              :loading="!library.loaded" :disabled="submitting || uploadingLocal || batchBusy"
            />
            <button
              type="button"
              class="zj-primary-cta"
              :title="primaryActionLabel"
              :aria-label="primaryActionLabel"
              :disabled="!canSubmit"
              @click="submit"
            >
              <LoaderCircle v-if="submitting" :size="16" class="workspace-spinner" />
              <Feather v-else :size="18" />
              <span>{{ primaryActionLabel }}</span>
            </button>
          </div>

          <div v-show="optionsOpen" id="zj-options-panel" class="zj-extra-tools">
            <button
              type="button"
              role="switch"
              :aria-checked="imageRecognition"
              aria-label="生成图文笔记（自动配关键画面）"
              class="inline-flex h-9 items-center gap-2 rounded-lg px-2 text-[13.5px] font-medium text-ink-2 transition-opacity disabled:opacity-50"
              :disabled="submitting || uploadingLocal || batchBusy || (!imageRecognition && !anyVisualReady)"
              title="结合语音和画面生成图文笔记"
              @click="imageRecognition = !imageRecognition"
            >
              <span>图文笔记</span>
              <span class="zj-switch-track" :class="{ 'is-on': imageRecognition }" aria-hidden="true">
                <span class="zj-switch-thumb" />
              </span>
            </button>

            <label class="zj-ctrl-chip" title="留空处理完整视频。只学其中一部分时可填 10:00-25:00，工作台在范围内自动选取重点。">
              <Scissors :size="13.5" class="shrink-0 text-muted" />
              <input
                v-model="section"
                type="text"
                aria-label="限定处理范围（可选）"
                placeholder="处理范围（可选）"
                class="w-0 bg-transparent text-[13px] text-ink outline-none placeholder:text-ink-2"
                :disabled="submitting || downloadingMedia"
              />
              <button
                v-if="section"
                type="button"
                class="shrink-0 text-faint hover:text-ink"
                aria-label="清空时间段"
                @click="section = ''"
              >
                <X :size="12" />
              </button>
            </label>

            <div class="zj-media-actions" role="group" aria-label="媒体操作">
              <button
                type="button"
                class="zj-ctrl-chip disabled:opacity-50"
                :disabled="!videoSource || downloadingMedia"
                :title="videoSource?.isImagePost ? '仅下载无水印原图到媒体库' : '仅下载视频/原图到视频库'"
                @click="startQuickDownload(false)"
              >
                <LoaderCircle v-if="downloadingMedia" :size="13.5" class="workspace-spinner" />
                <Images v-else-if="videoSource?.isImagePost" :size="14" class="text-muted" />
                <PlaySquare v-else :size="14" class="text-muted" />
                <span>{{ videoSource?.isImagePost ? '下载原图' : '下载视频' }}</span>
              </button>

              <button
                v-if="!videoSource?.isImagePost"
                type="button"
                class="zj-ctrl-chip disabled:opacity-50"
                :disabled="!videoSource || downloadingMedia"
                title="仅下载音频到视频库"
                @click="startQuickDownload(true)"
              >
                <AudioLines :size="14" class="text-muted" />
                <span>下载音频</span>
              </button>
            </div>
          </div>

          <p v-if="selectedStyle === 'skill' && !imageRecognition && anyVisualReady" class="mt-2.5 text-[13px] leading-5 text-muted">
            当前仅使用语音转写。开启「图文笔记」可同时识别画面。
            <button v-if="!optionsOpen" type="button" class="font-medium text-accent underline" aria-controls="zj-options-panel" @click="optionsOpen = true">展开设置</button>
          </p>
          <div v-if="imageRecognition || (visualConfig && !anyVisualReady)" class="mt-3 border-t border-line-soft pt-3">
            <VisualModePicker
              v-if="imageRecognition"
              v-model="visualMode"
              v-model:consent="visualConsent"
              label="图文笔记识别方式"
              :disabled="submitting || uploadingLocal || batchBusy"
              :config="visualConfig"
              :model-name="visualModelLabel"
            />
            <p v-if="visualConfig && !currentVisualModeReady" class="mt-1.5 text-[12px] leading-5 text-muted" role="status">
              {{ currentVisualModeMissing.join('、') || '请先配置画面识别模型' }}
              <RouterLink to="/settings?tab=visual" class="ml-1.5 font-medium text-accent underline">前往画面识别设置</RouterLink>
            </p>
          </div>

          <div v-if="uploadingLocal && uploadStatusText" class="studio-status-strip" role="status">
            <LoaderCircle :size="14" class="workspace-spinner shrink-0" />
            <span class="min-w-0 truncate">{{ uploadStatusText }}</span>
          </div>

          <div v-if="configError" class="studio-alert-strip" role="alert">
            <Settings2 :size="15" />
            <span>{{ configError }}</span>
            <RouterLink to="/settings" class="ml-auto inline-flex items-center gap-1 font-medium text-accent underline">配置模型 <ArrowRight :size="12" /></RouterLink>
          </div>

          <span id="workspace-link-help" class="sr-only">支持 B 站合集、抖音、小红书、YouTube、M3U8、分享文案，或直接拖拽本地音视频文件。</span>
        </section>

        <!-- 状态反馈与链接预览 -->
        <p v-if="showError" class="studio-feedback is-error" role="alert">未能识别有效视频链接，请粘贴含 http(s):// 的视频地址、媒体直链或 App 完整分享文案。</p>
        <p v-else-if="submitted" class="studio-feedback is-error" role="alert">{{ submitted }}</p>
        <p v-else-if="submitSuccess" class="studio-feedback is-ok" role="status">{{ submitSuccess }}</p>
        <p v-if="downloadError" class="studio-feedback is-error" role="alert">{{ downloadError }}</p>
        <p v-else-if="downloadNotice" class="studio-feedback is-ok" role="status">{{ downloadNotice }}</p>

        <div v-if="videoSource" class="studio-inline-card mt-3.5 flex items-center gap-3.5">
          <span class="studio-inline-icon"><Link2 :size="18" /></span>
          <div class="min-w-0 flex-1">
            <p class="flex items-center gap-2 truncate text-[13.5px] font-medium text-ink">
              <span class="rounded-md bg-accent-soft px-2 py-0.5 text-[11px] font-semibold text-accent">{{ videoSource.label }}</span>
              <span class="truncate">{{ videoSource.id }}</span>
            </p>
            <p class="mt-0.5 text-[12px] text-muted">{{ previewHint }}</p>
            <RouterLink v-if="previewCookieLink" :to="previewCookieLink.to" class="mt-0.5 inline-block text-[12px] text-accent underline">
              {{ previewCookieLink.text }}
            </RouterLink>
          </div>
          <button type="button" class="shrink-0 rounded-lg px-2.5 py-1 text-[12px] text-muted hover:bg-surface-2 hover:text-ink" @click="url = ''">移除</button>
        </div>

        <section v-if="recentDownloadJobs.length" class="studio-inline-card mt-3.5" aria-label="媒体下载任务">
          <div class="flex items-center justify-between gap-2">
            <h3 class="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <Download :size="14" class="text-accent" />
              最近下载任务
            </h3>
            <RouterLink to="/media" class="text-[12px] text-accent hover:underline">前往视频库 →</RouterLink>
          </div>
          <ul class="mt-2.5 space-y-2">
            <li
              v-for="job in recentDownloadJobs"
              :key="job.job_id"
              class="rounded-xl bg-paper px-3.5 py-2.5 text-[12px]"
            >
              <div class="flex flex-wrap items-center gap-2">
                <span class="rounded-md bg-accent-soft px-1.5 py-0.5 text-[10.5px] font-medium text-accent">{{ job.label || job.platform }}</span>
                <span class="rounded-md bg-surface px-1.5 py-0.5 text-[10.5px] text-muted">{{ job.audio_only ? '仅音频' : '视频' }}</span>
                <span v-if="job.section" class="rounded-md bg-surface px-1.5 py-0.5 font-mono text-[10.5px] text-muted">{{ job.section }}</span>
                <span class="min-w-0 flex-1 truncate font-medium text-ink">{{ job.title || job.url }}</span>
                <span
                  class="shrink-0 text-[11px] font-medium"
                  :class="job.status === 'done' ? 'text-success' : job.status === 'failed' ? 'text-red-600' : 'text-accent'"
                >
                  {{ downloadStatusLabel(job.status) }}<template v-if="job.status === 'running' && job.progress > 0"> {{ Math.round(job.progress) }}%</template>
                </span>
              </div>
              <div v-if="job.status === 'running' || job.status === 'queued'" class="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface">
                <div
                  class="h-full rounded-full bg-accent transition-all"
                  :style="{ width: `${Math.max(8, Math.min(100, job.progress || 10))}%` }"
                />
              </div>
              <div class="mt-1 flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
                <span class="min-w-0 flex-1 break-words">{{ job.message }}<template v-if="job.hint"> · {{ job.hint }}</template></span>
                <div v-if="job.status === 'done'" class="flex shrink-0 items-center gap-3">
                  <a v-if="job.media_url" :href="job.media_url" target="_blank" rel="noopener" class="text-accent hover:underline">打开文件</a>
                  <RouterLink to="/media" class="text-accent hover:underline">去视频库</RouterLink>
                </div>
              </div>
            </li>
          </ul>
        </section>

        <!-- 合集 / 多 P 识别 -->
        <div v-if="collectionLoading" class="studio-inline-card mt-3.5 text-[12.5px] text-muted">
          正在识别分 P / 合集…
        </div>
        <div v-else-if="collectionError" class="studio-inline-card mt-3.5 text-[12.5px] text-accent">
          {{ collectionError }}
        </div>
        <div v-else-if="collection && collection.total > 1" class="studio-inline-card mt-3.5">
          <div class="flex items-start justify-between gap-4">
            <div class="min-w-0">
              <p class="text-[11px] font-semibold tracking-[.08em] text-accent">
                {{ collection.kind === 'pages' ? '多 P 视频' : collection.kind === 'season' ? '视频合集' : 'UP 主系列' }}
              </p>
              <h3 class="mt-1 text-[15px] font-semibold text-ink">识别到 {{ collection.total }} P · {{ collection.title }}</h3>
              <p class="mt-0.5 text-[12px] text-muted">已生成 {{ collection.items.filter(item => item.generated).length }} P，可只选未生成。</p>
            </div>
            <span class="rounded-full bg-accent-soft px-2.5 py-1 text-[11.5px] font-medium text-accent">{{ selectedCollectionIds.length }} 已选</span>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-2">
            <button type="button" class="rounded-lg border border-line px-2.5 py-1 text-[11.5px] text-muted hover:bg-surface-2 hover:text-ink" @click="selectUngenerated">全选未生成</button>
            <button type="button" class="rounded-lg border border-line px-2.5 py-1 text-[11.5px] text-muted hover:bg-surface-2 hover:text-ink" @click="clearCollectionSelection">清空</button>
            <span class="ml-1 text-[11.5px] text-faint">范围</span>
            <input v-model.number="rangeStart" type="number" min="1" :max="collection.total" class="h-7 w-14 rounded-lg border border-line bg-surface px-1.5 text-[11.5px]" />
            <span class="text-[11px] text-faint">–</span>
            <input v-model.number="rangeEnd" type="number" min="1" :max="collection.total" class="h-7 w-14 rounded-lg border border-line bg-surface px-1.5 text-[11.5px]" />
            <button type="button" class="rounded-lg border border-line px-2.5 py-1 text-[11.5px] text-muted hover:bg-surface-2 hover:text-ink" @click="applyCollectionRange">选范围</button>
          </div>

          <div class="mt-3 max-h-[210px] overflow-y-auto rounded-xl border border-line bg-paper/60">
            <label
              v-for="item in collection.items"
              :key="item.video_id"
              class="flex cursor-pointer items-center gap-2.5 border-b border-line-soft px-3 py-2 last:border-0"
              :class="item.generated ? 'opacity-55' : 'hover:bg-surface'"
            >
              <input
                type="checkbox"
                :checked="selectedCollectionIds.includes(item.video_id)"
                :disabled="item.generated"
                class="accent-[var(--color-accent)]"
                @change="toggleCollectionItem(item.video_id)"
              />
              <span class="w-5 font-mono text-[11px] text-faint">{{ item.page || '·' }}</span>
              <span class="min-w-0 flex-1 truncate text-[12.5px]">{{ item.title }}</span>
              <span class="shrink-0 font-mono text-[11px] text-faint">{{ Math.floor(item.duration / 60) }}:{{ String(item.duration % 60).padStart(2, '0') }}</span>
              <span v-if="item.generated" class="shrink-0 text-[11px] text-success">已生成</span>
            </label>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-2">
            <select v-model.number="batchConcurrency" aria-label="合集并发上限" class="h-10 w-[94px] shrink-0 rounded-lg border border-line bg-surface px-2 text-[13px] text-ink">
              <option :value="1">并发 1</option>
              <option :value="2">并发 2</option>
              <option :value="3">并发 3</option>
            </select>
            <select v-model="batchGroupId" aria-label="合集专题" class="h-10 min-w-0 flex-1 rounded-lg border border-line bg-surface px-2 text-[13px] text-ink">
              <option value="">自动创建文件夹「{{ collection.title.slice(0, 20) }}」</option>
              <option v-for="group in library.sortedGroups" :key="group.id" :value="group.id">{{ group.name }}</option>
            </select>
            <button
              type="button"
              class="h-10 rounded-lg bg-accent px-3.5 text-[13px] font-medium text-surface disabled:opacity-40 max-sm:w-full"
              :disabled="batchBusy || !selectedCollectionIds.length"
              @click="generateCollection"
            >
              {{ batchBusy ? batchProgress || '提交中…' : `批量生成 ${selectedCollectionIds.length} P` }}
            </button>
          </div>
          <p v-if="batchProgress" class="mt-2 text-[11.5px] text-accent">{{ batchProgress }}</p>
        </div>
      </div>

      <div v-if="library.loaded" class="zj-home-split">
        <section class="min-w-0" aria-label="笔记列表">
          <div v-if="activeFolder" ref="folderDrawer" tabindex="-1" class="atelier-folder-drawer">
            <div class="atelier-folder-drawer-head">
              <div class="flex min-w-0 items-center gap-2">
                <Folder :size="15" class="shrink-0 text-accent" />
                <span class="truncate font-serif text-[15px] font-bold text-ink">{{ activeFolder.name }}</span>
                <span class="atelier-section-pill">{{ activeFolderNotes.length }} 篇</span>
              </div>
              <div class="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  class="inline-flex h-7 items-center gap-1 rounded-lg border border-line bg-surface px-2 text-xs text-muted hover:text-accent"
                  :aria-expanded="coverPickerOpen"
                  @click="coverPickerOpen = !coverPickerOpen"
                >
                  <Images :size="13" /> 换封面
                </button>
                <button
                  type="button"
                  class="inline-flex h-7 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[11.5px] text-muted hover:border-accent hover:text-accent"
                  title="重命名专题"
                  @click="startRename(activeFolder)"
                >
                  <Pencil :size="12" /> 重命名
                </button>
                <button
                  type="button"
                  class="inline-flex h-7 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[11.5px] text-muted hover:border-accent hover:text-accent"
                  title="导出 ZIP"
                  @click="downloadGroup(activeFolder.id, activeFolder.name)"
                >
                  <FileDown :size="12" /> ZIP
                </button>
                <button
                  type="button"
                  class="inline-flex h-7 items-center gap-1 rounded-lg px-2 text-[12px] text-muted hover:bg-surface hover:text-ink"
                  @click="expandedFolderId = null"
                >
                  收起 <X :size="13" />
                </button>
              </div>
            </div>

            <div v-if="coverPickerOpen" class="border-t border-line-soft p-3" @keydown.esc="coverPickerOpen = false">
              <div class="mb-2 flex items-center justify-between text-xs text-muted">
                <span>选择封面 · 保存在本机</span>
                <button type="button" class="px-1 py-2 text-accent" @click="chooseTopicCover(activeFolder.id); coverPickerOpen = false">恢复默认</button>
              </div>
              <div class="grid grid-cols-4 gap-2 md:grid-cols-8">
                <button
                  v-for="index in coverCount"
                  :key="index"
                  type="button"
                  class="topic-swatch aspect-[1.75] rounded-md hover:ring-2 hover:ring-accent"
                  :style="topicCoverStyle(activeFolder, index - 1)"
                  :aria-pressed="topicCoverIndex(activeFolder) === index - 1"
                  :aria-label="`封面 ${index}`"
                  @click="chooseTopicCover(activeFolder.id, index - 1); coverPickerOpen = false"
                />
              </div>
            </div>
            <div v-if="editingGroupId === activeFolder.id" class="flex items-center gap-2 border-b border-line-soft bg-paper px-4 py-2.5">
              <input
                v-model="editingGroupName"
                autofocus
                class="h-8 min-w-0 flex-1 rounded-lg border border-accent bg-surface px-2.5 text-[13px] font-medium outline-none"
                aria-label="专题名称"
                @keydown.enter="commitRename"
                @keydown.esc="cancelRename"
              />
              <button type="button" class="h-8 rounded-lg bg-accent px-3 text-[12px] font-medium text-white" @click="commitRename">保存</button>
              <button type="button" class="h-8 px-2 text-[12px] text-muted" @click="cancelRename">取消</button>
            </div>
          </div>
          <div v-else class="zj-shelf-head">
            <h2><History :size="20" /> 最近笔记</h2>
            <div v-if="library.notes.length" class="zj-filters" role="group" aria-label="笔记状态筛选">
              <button
                v-for="filter in noteFilters"
                :key="filter.id"
                type="button"
                :aria-pressed="noteFilter === filter.id"
                @click="noteFilter = filter.id"
              >
                {{ filter.label }} <span>{{ filter.count }}</span>
              </button>
            </div>
          </div>

          <div v-if="!library.notes.length && !activeFolder" class="studio-empty-card">
            <span class="studio-empty-icon"><BookOpen :size="26" :stroke-width="1.5" /></span>
            <h3>从第一篇视频笔记开始</h3>
            <p>粘贴 B 站、抖音或 YouTube 链接，也可以直接拖入本地音视频。</p>
            <button type="button" class="studio-empty-cta" @click="urlInput?.focus(); urlInput?.scrollIntoView({ behavior: 'smooth', block: 'center' })">
              开始第一篇 <ArrowRight :size="14" />
            </button>
          </div>
          <p v-else-if="activeFolder && !activeFolderNotes.length" class="studio-empty-state">这个专题暂无笔记</p>
          <div v-else class="zj-note-list">
            <NoteCard
              v-for="note in activeFolder ? activeFolderNotes : recentNotes"
              :key="note.id"
              :note="note"
              :show-topic="!activeFolder"
              @open="openNote(note)"
            />
          </div>

          <button
            v-if="!activeFolder && filteredNotes.length > recentLimit"
            type="button"
            class="zj-show-all"
            :aria-expanded="showAllNotes"
            @click="showAllNotes = !showAllNotes"
          >
            {{ showAllNotes ? '收起笔记' : `查看全部 ${filteredNotes.length} 条` }}
            <ChevronDown :size="14" :class="{ 'rotate-180': showAllNotes }" />
          </button>
        </section>

        <aside aria-label="专题文件夹">
          <div class="zj-shelf-head">
            <h2><LibraryBig :size="20" /> 专题书架</h2>
            <div v-if="library.groups.length > 4 || topicSearch" class="topic-pages">
              <input v-model="topicSearch" type="search" placeholder="搜索专题" aria-label="搜索全部专题" @keydown.esc="topicSearch = ''" />
              <button type="button" aria-label="上一页专题" :disabled="topicPage === 1" @click="topicPage--"><ChevronLeft :size="16" /></button>
              <span aria-live="polite">{{ topicPage }} / {{ topicPages }}</span>
              <button type="button" aria-label="下一页专题" :disabled="topicPage === topicPages" @click="topicPage++"><ChevronRight :size="16" /></button>
            </div>
            <button type="button" class="zj-tool" :aria-expanded="newGroupOpen" @click="newGroupOpen = !newGroupOpen">
              <Plus :size="16" /> 新建专题
            </button>
          </div>

          <div v-if="newGroupOpen" class="mb-3 rounded-xl border border-line bg-surface p-3 space-y-2">
            <input
              v-model="newGroupName"
              autofocus
              aria-label="新专题名称"
              class="h-8 w-full rounded-lg border border-line bg-paper px-2.5 text-[12.5px] outline-none focus:border-accent"
              placeholder="输入专题名称，如：考研数学"
              @keydown.enter="createGroup"
              @keydown.esc="newGroupOpen = false"
            />
            <div class="flex justify-end gap-2">
              <button type="button" class="px-2 text-[12px] text-muted hover:text-ink" @click="newGroupOpen = false">取消</button>
              <button type="button" class="rounded-lg bg-accent px-3 py-1 text-[12px] font-medium text-white" @click="createGroup">创建</button>
            </div>
            <p v-if="newGroupError" class="text-[11.5px] text-red-600">{{ newGroupError }}</p>
          </div>

          <p v-if="library.groups.length && !matchingGroups.length" class="py-6 text-center text-sm text-muted">没有匹配的专题</p>
          <div v-else-if="library.groups.length" :key="topicPage" class="zj-topic-list">
            <button
              v-for="group in visibleGroups"
              :key="group.id"
              type="button"
              class="zj-topic-row"
              :style="topicCoverStyle(group)"
              :title="group.name"
              :class="{ 'is-open': expandedFolderId === group.id }"
              :aria-expanded="expandedFolderId === group.id"
              @click="toggleFolderCard(group.id)"
            >
              <span class="zj-volume" aria-hidden="true">卷 {{ String(group.order).padStart(2, '0') }}</span>
              <span class="zj-topic-name" :title="group.name">{{ group.name }}</span>
              <span class="zj-topic-meta">{{ library.notesOfGroup(group.id).length }} 篇笔记</span>
            </button>
          </div>

          <p v-else class="rounded-xl border border-dashed border-line bg-surface/50 px-4 py-6 text-center text-[12.5px] text-faint">
            点击上方「+ 新建专题」归类系列课程
          </p>
        </aside>
      </div>

      <!-- 首次加载 -->
      <div v-else class="mt-8">
        <p v-if="library.error" class="studio-feedback is-error" role="alert">
          笔记暂时无法加载。{{ library.error }}
          <button type="button" class="ml-1 underline" @click="library.load()">重试</button>
        </p>
        <div v-else class="studio-empty-state" role="status">
          <LoaderCircle :size="18" class="workspace-spinner text-accent" />
          <span>正在加载笔记…</span>
        </div>
      </div>
    </div>
  </div>
</template>
