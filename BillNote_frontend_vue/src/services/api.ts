const API_BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) || '/api'

export type VisualMode = 'keyframes' | 'agent-clips'
export type KeyframeStrategy = 'budget' | 'full'
export type RemoteRoute = 'relay' | 'tailscale'

export interface ApiEnvelope<T> {
  code: number
  msg: string
  data: T
}

export class MozhouHttpError extends Error {
  readonly status: number
  readonly code: number
  readonly endpoint: string

  constructor(message: string, options: { status: number; code?: number; endpoint: string }) {
    super(message)
    this.name = 'MozhouHttpError'
    this.status = options.status
    this.code = options.code ?? -1
    this.endpoint = options.endpoint
  }
}

type QueryPrimitive = string | number | boolean | null | undefined
type QueryParams = Record<string, QueryPrimitive>

function buildUrl(path: string, query?: QueryParams): string {
  if (!query) return `${API_BASE}${path}`
  const search = new URLSearchParams()
  for (const [key, val] of Object.entries(query)) {
    if (val !== undefined && val !== null && val !== '') {
      search.set(key, String(val))
    }
  }
  const serialized = search.toString()
  if (!serialized) return `${API_BASE}${path}`
  return `${API_BASE}${path}${path.includes('?') ? '&' : '?'}${serialized}`
}

/**
 * 墨舟桌面工作台统一 HTTP 客户端：
 * - 自动合并同一时刻并发的相同 GET 请求（inflightGetMap），消除首屏多组件重复拉取配置与笔记列表
 * - 统一解包 { code: 0, msg, data } 协议并抛出结构化 MozhouHttpError
 */
export class MozhouHttp {
  private readonly inflightGetMap = new Map<string, Promise<unknown>>()

  async request<T>(path: string, init?: RequestInit, query?: QueryParams): Promise<T> {
    const method = (init?.method || 'GET').toUpperCase()
    const fullUrl = buildUrl(path, query)
    const canDedupe = method === 'GET' && !init?.signal && !init?.body

    if (canDedupe) {
      const existing = this.inflightGetMap.get(fullUrl)
      if (existing) return existing as Promise<T>
    }

    const execution = this.executeJson<T>(fullUrl, method, init)
    if (!canDedupe) return execution

    this.inflightGetMap.set(fullUrl, execution)
    try {
      return await execution
    } finally {
      if (this.inflightGetMap.get(fullUrl) === execution) {
        this.inflightGetMap.delete(fullUrl)
      }
    }
  }

  private async executeJson<T>(url: string, method: string, init?: RequestInit): Promise<T> {
    const isForm = typeof FormData !== 'undefined' && init?.body instanceof FormData
    const headers: HeadersInit = isForm
      ? { ...(init?.headers || {}) }
      : { 'Content-Type': 'application/json', ...(init?.headers || {}) }

    const response = await fetch(url, {
      ...init,
      method,
      headers,
    })

    let payload: ApiEnvelope<T> | null = null
    try {
      payload = (await response.json()) as ApiEnvelope<T>
    } catch {
      throw new MozhouHttpError(`请求失败 (${response.status})`, {
        status: response.status,
        endpoint: url,
      })
    }

    if (!response.ok || payload.code !== 0) {
      throw new MozhouHttpError(payload.msg || `请求失败 (${response.status})`, {
        status: response.status,
        code: payload.code,
        endpoint: url,
      })
    }
    return payload.data
  }

  get<T>(path: string, query?: QueryParams): Promise<T> {
    return this.request<T>(path, { method: 'GET' }, query)
  }

  post<T>(path: string, body?: unknown, query?: QueryParams): Promise<T> {
    return this.request<T>(
      path,
      {
        method: 'POST',
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      },
      query,
    )
  }

  put<T>(path: string, body?: unknown): Promise<T> {
    return this.request<T>(path, {
      method: 'PUT',
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    })
  }

  patch<T>(path: string, body?: unknown): Promise<T> {
    return this.request<T>(path, {
      method: 'PATCH',
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    })
  }

  delete<T>(path: string, query?: QueryParams): Promise<T> {
    return this.request<T>(path, { method: 'DELETE' }, query)
  }

  postForm<T>(path: string, form: FormData): Promise<T> {
    return this.request<T>(path, { method: 'POST', body: form })
  }

  async fetchRaw(path: string, init?: RequestInit, fallbackError = '请求失败'): Promise<Response> {
    const url = buildUrl(path)
    const response = await fetch(url, init)
    if (!response.ok) {
      let detail = `${fallbackError} (${response.status})`
      const rawText = await response.text().catch(() => '')
      if (rawText) {
        try {
          const parsed = JSON.parse(rawText) as { msg?: string; message?: string }
          detail = parsed.msg || parsed.message || rawText
        } catch {
          detail = rawText
        }
      }
      throw new MozhouHttpError(detail, { status: response.status, endpoint: url })
    }
    return response
  }
}

export const http = new MozhouHttp()

// ==================== 领域接口类型定义 ====================

export interface VisualBatchItem {
  id: string
  title: string
  status: 'queued' | 'running' | 'done' | 'failed' | 'skipped'
  message?: string
  mode?: VisualMode
}

export interface RewriteBatchItem {
  id: string
  title: string
  status: 'queued' | 'running' | 'done' | 'failed' | 'skipped'
  style?: string
  reused?: boolean
  message?: string
}

export interface ApiRewriteBatchStatus {
  style: string
  style_label: string
  group_id: string | null
  group_name: string
  items: RewriteBatchItem[]
}

export interface ApiStartRewriteBatchRequest {
  style: string
  group_id?: string | null
  note_ids?: string[]
  provider_id?: string
  model_name?: string
  include_visual?: boolean
  force_regenerate?: boolean
  concurrency?: number
}

export interface TaskLimits {
  concurrency: number
  default_concurrency: number
  visual_batch: number
  rewrite_batch?: number
  group_name: number
}

export interface ApiGroup {
  id: string
  name: string
  order: number
  count: number
}

export interface ApiGenerateNoteRequest {
  video_url: string
  platform: string
  quality: string
  model_name: string
  provider_id: string
  task_id?: string
  style?: string
  format?: string[]
  screenshot?: boolean
  link?: boolean
  group_id?: string
  extras?: string
  section?: string
  video_understanding?: boolean
  image_recognition?: boolean
  visual_mode?: 'keyframes' | 'agent-clips'
  visual_public_upload_consent?: boolean
  video_interval?: number
  grid_size?: number[]
}

export interface ApiTranscriberConfig {
  transcriber_type: string
  fallback_type?: string
  credential_errors?: Record<string, string>
  hotwords: string
  available_types: { value: string; label: string }[]
  cuda_available: boolean
  gpu_name: string | null
  funasr_ready: boolean
}

export interface ApiFunASRModelStatus {
  model_size: string
  downloaded: boolean
  downloading: boolean
  failed: boolean
  error?: string | null
  device: 'cuda' | 'cpu' | string
  gpu_name?: string | null
}

export interface ApiTranscriberModelsStatus {
  funasr: ApiFunASRModelStatus
}

export interface ApiVisualConfig {
  keyframe_strategy?: KeyframeStrategy
  ocr_available?: boolean
  ocr_model?: string
  longcat_model?: string
  review_request_limit?: number
  ready: boolean
  missing: string[]
  mode_ready: {
    keyframes: boolean
    'agent-clips': boolean
  }
  mode_missing: {
    keyframes: string[]
    'agent-clips': string[]
  }
  provider_id: string
  model_name: string
  model: string
  longcat_configured: boolean
  longcat_source: 'config' | 'env' | 'none'
  max_frames: number
  engine: string
}

export interface ApiVisualConfigUpdate {
  keyframe_strategy?: KeyframeStrategy
  provider_id?: string
  model_name?: string
  longcat_api_key?: string
  clear_longcat_key?: boolean
}

export interface ApiNoteStyleOption {
  value: string
  label: string
  description: string
  category?: string
  prompt?: string
  builtin: boolean
}

export interface ApiBuiltinNoteStyle {
  value: string
  label: string
  description: string
  category: string
  prompt: string
  builtin: true
}

export interface ApiCustomNoteStyle {
  id: string
  value: string
  name: string
  label: string
  description: string
  prompt: string
  builtin: false
  updated_at?: string
}

export interface ApiNoteStylesData {
  default_style: string
  builtin: ApiBuiltinNoteStyle[]
  custom: ApiCustomNoteStyle[]
  all: ApiNoteStyleOption[]
  item?: ApiCustomNoteStyle
}

export interface ApiMediaDownloadRequest {
  url: string
  audio_only?: boolean
  quality?: 'fast' | 'medium' | 'slow'
  section?: string
}

export interface ApiMediaDownloadStart {
  job_id: string
  status: string
  platform: string
  label: string
  url: string
}

export interface ApiMediaDownloadJob {
  job_id: string
  url: string
  platform: string
  label: string
  title: string
  status: 'queued' | 'running' | 'done' | 'failed' | string
  progress: number
  message: string
  hint?: string
  file_path?: string
  media_url?: string
  media_kind?: 'video' | 'audio' | 'gallery' | 'article'
  file_count?: number
  audio_only: boolean
  section?: string | null
  created_at: string
}

export interface ApiTranscriptSegment {
  start: number
  end: number
  text: string
}

export interface ApiTranscript {
  language?: string
  full_text?: string
  segments?: ApiTranscriptSegment[]
}

export interface ApiNoteVersion {
  id: string
  style: string
}

export interface ApiNote {
  id: string
  video_id: string
  platform: string
  title: string
  duration: number
  cover_url: string | null
  group_id: string | null
  status: string
  created_at: string | null
  updated_at: string | null
  markdown?: string
  style?: string
  version_count?: number
  active_version_id?: string
  versions?: ApiNoteVersion[]
  revision?: string
  transcript?: ApiTranscript
  audio_meta?: {
    title?: string
    duration?: number
    cover_url?: string
    video_id?: string
    raw_info?: {
      uploader?: string
      is_image_post?: boolean
      media_kind?: string
      gallery_images?: string[]
      published_at?: string
      source_url?: string
    }
  }
}

export interface ApiProvider {
  id: string
  name: string
  type: string
  enabled: number
  base_url: string
  api_key: string
  cli_available?: boolean
  cli_path?: string
  cli_command?: string
  cli_hint?: string
}

export interface ApiModel {
  id: string | number
  model_name?: string
  name?: string
}

export interface TaskStatus {
  status: string
  message?: string
  content_kind?: 'article' | 'gallery' | 'video' | 'audio' | null
  is_image_post?: boolean
  platform?: string | null
  source_url?: string | null
  logs?: Array<{ time: string; status: string; message: string; content_kind?: string }>
  result?: {
    markdown?: string
    transcript?: unknown
    audio_meta?: {
      title?: string
      duration?: number
      cover_url?: string
      video_id?: string
      raw_info?: {
        is_image_post?: boolean
        media_kind?: 'article' | 'gallery' | string
        is_audio_only?: boolean
      }
    }
  }
}

export interface ApiChatSource {
  text: string
  source_type: string
  section_title?: string
  start_time?: number
  end_time?: number
}

export interface ApiCollectionItem {
  video_id: string
  bvid: string
  page?: number
  title: string
  duration: number
  url: string
  generated: boolean
}

export interface ApiCollection {
  kind: 'pages' | 'season' | 'series' | 'single'
  title: string
  total: number
  items: ApiCollectionItem[]
}

export interface ApiMedia {
  path: string
  name: string
  kind: 'video' | 'audio' | 'image'
  size: number
  modified: number
  url: string
  folder_id: string
  token: string
  busy: boolean
}

export interface ApiMediaFolder {
  id: string
  name: string
  kind: 'topic' | 'note' | 'other'
}

export interface ApiUploadResult {
  url: string
  filename: string
  original_name: string
  size: number
}

export interface ApiUploadGalleryResult {
  url: string
  title: string
  count: number
  images: string[]
  size: number
}

export interface ApiRewriteNoteRequest {
  style: string
  revision?: string
  replace_version_id?: string
  provider_id?: string
  model_name?: string
  include_visual?: boolean
}

export interface ApiRewriteNoteResponse {
  markdown: string
  style: string
  revision: string
  active_version_id: string
  versions: ApiNoteVersion[]
  version_count: number
}

export interface ApiPreparedSheet {
  index: number
  path: string
  url: string
  frames?: string[]
  timestamps?: string[]
}

export interface ApiPreparedFrame {
  id: string
  index: number
  timestamp_ms: number
  timestamp_label: string
  path: string
  url: string
}

export interface ApiPreparedManifest {
  task_id: string
  status: string
  title?: string
  source_url?: string
  duration?: number
  style?: string
  illustrated?: boolean
  transcript_file?: string | null
  transcript_segments_count?: number
  vision_dir?: string | null
  contact_sheets: ApiPreparedSheet[]
  frames: ApiPreparedFrame[]
  message?: string
}

export interface ApiPrepareNoteRequest {
  video_url?: string
  task_id?: string
  platform?: string
  quality?: string
  style?: string
  section?: string
  group_id?: string
  illustrated?: boolean
  async_mode?: boolean
}

export interface ApiPrepareNoteResponse {
  task_id: string
  status: string
  title?: string
  source_url?: string
  duration?: number
  style?: string
  illustrated?: boolean
  transcript_file?: string | null
  transcript_segments_count?: number
  vision_dir?: string | null
  contact_sheets?: ApiPreparedSheet[]
  frames?: ApiPreparedFrame[]
  message?: string
}

export interface ApiIllustrateNoteRequest {
  provider_id?: string
  model_name?: string
  style?: string
  mode?: VisualMode
  public_upload_consent?: boolean
}

export interface ApiIllustrateNoteResponse {
  markdown: string
  style: string
}

export interface ApiRemoteStatus {
  relay: boolean
  dual_relay?: boolean
  tailscale: boolean
  configured: boolean
  state: 'connecting' | 'online' | 'offline' | 'off' | 'denied' | 'invalid'
  network: { state: 'missing' | 'login' | 'offline' | 'ready'; ip?: string }
  devices: { id: string; name: string; paired: number; last_seen: number | null }[]
  invite_id: string | null
}

export interface ApiRemoteInvite {
  id: string
  uri: string
  qr_svg: string
  expires_in: number
}

export interface ApiCompanionEndpoint {
  label: string
  ip: string
  url: string
  pair_uri: string
  qr_svg: string
}

export interface ApiCompanionConfig {
  lan_enabled: boolean
  token: string
  port: number
  endpoints: ApiCompanionEndpoint[]
  data_dir: string
  note_count: number
}

export interface ApiObsidianDetectedVault {
  id: string
  name: string
  path: string
  open: boolean
  ts: number
  exists: boolean
  is_obsidian_vault: boolean
}

export interface ApiObsidianStatus {
  vault_ready: boolean
  vault_name: string
  subfolder: string
  is_obsidian_vault: boolean
  auto_open: boolean
}

export interface ApiObsidianConfig {
  vault_path: string
  configured_vault_path: string
  auto_detected: boolean
  vault_ready: boolean
  is_obsidian_vault: boolean
  vault_name: string
  vault_error: string
  subfolder: string
  group_as_folder: boolean
  assets_dir: string
  link_style: 'markdown' | 'wikilink'
  include_frontmatter: boolean
  include_transcript: boolean
  overwrite_mode: 'overwrite' | 'rename'
  auto_open: boolean
  detected_vaults: ApiObsidianDetectedVault[]
}

export interface ApiObsidianExportItem {
  note_id: string
  title: string
  relative_path: string
  full_path?: string
  image_count: number
  obsidian_uri: string
}

export interface ApiObsidianExportResult {
  exported_count: number
  skipped_count: number
  image_count: number
  vault_name: string
  vault_path: string
  auto_open: boolean
  first_relative_path: string
  obsidian_uri: string
  items: ApiObsidianExportItem[]
}

export interface ApiObsidianExportRequest {
  note_id?: string
  revision?: string
  note_ids?: string[]
  group_id?: string
  mindmap_svg?: string
  plain_only?: boolean
}

export interface ApiAgentStatus {
  cli_command: string
  cli_installed: boolean
  cli_path: string
  agy_skill_installed: boolean
  agy_skill_path: string
  codex_skill_installed: boolean
  codex_skill_path: string
  mcp_command: string
  backend_url: string
  frontend_url: string
  delete_disabled: boolean
  secrets_protected: boolean
  capabilities: string[]
  audit_count: number
}

export interface ApiAgentAuditEntry {
  id: string
  time: string
  source: 'cli' | 'mcp' | 'ui' | string
  action: string
  target: string
  status: 'ok' | 'error' | 'running' | string
  summary: string
  duration_ms: number
}

export interface ApiNoteVisualStatus {
  status: string
  mode?: string
  message?: string
  model?: string
  frame_count?: number
  scout_stats?: {
    detail_requested?: number
    detail_reviewed?: number
    ocr_frames?: number
    review_requests?: number
  }
  markdown?: string
  clip_count?: number
  selected_duration_seconds?: number
  selection_coverage?: number
  warnings?: string[]
  clips?: Array<{ id: string; start_ms: number; end_ms: number; reasons: string[]; url: string }>
}

// ==================== 流式问答 SSE 读取器 ====================

export interface ChatStreamPayload {
  task_id: string
  question: string
  history: Array<{ role: string; content: string }>
  provider_id: string
  model_name: string
}

export interface ChatStreamHandlers {
  onSources?: (sources: ApiChatSource[]) => void
  onToken?: (delta: string) => void
  onChunk?: (delta: string) => void
  onReasoning?: (delta: string) => void
  onDone?: (answer: string) => void
  onError?: (message: string) => void
}

function parseSseFrame(rawBlock: string): { event: string; payload: Record<string, unknown> } | null {
  let eventName = 'message'
  const payloadLines: string[] = []

  for (const rawLine of rawBlock.split(/\r?\n/)) {
    if (!rawLine || rawLine.startsWith(':')) continue
    if (rawLine.startsWith('event:')) {
      eventName = rawLine.slice(6).trim() || 'message'
    } else if (rawLine.startsWith('data:')) {
      payloadLines.push(rawLine.slice(5).trim())
    }
  }

  if (!payloadLines.length) return null
  const joined = payloadLines.join('\n')
  if (joined === '[DONE]') return { event: 'done', payload: { answer: '' } }

  try {
    const parsed = JSON.parse(joined) as Record<string, unknown>
    return { event: eventName, payload: parsed }
  } catch {
    return null
  }
}

export async function chatAskStream(
  payload: ChatStreamPayload,
  handlers: ChatStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const response = await http.fetchRaw(
    '/chat/ask/stream',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    },
    '问答流请求失败',
  )

  if (!response.body) {
    throw new MozhouHttpError('问答响应流为空', { status: response.status, endpoint: '/chat/ask/stream' })
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = ''

  const handleFrame = (rawFrame: string) => {
    const frame = parseSseFrame(rawFrame)
    if (!frame) return
    const { event, payload: data } = frame

    if (event === 'sources') {
      const list = Array.isArray(data.sources) ? (data.sources as ApiChatSource[]) : []
      handlers.onSources?.(list)
      return
    }
    if (event === 'reasoning') {
      const thought = String(data.delta ?? data.reasoning ?? data.reasoning_content ?? data.content ?? '')
      if (thought) handlers.onReasoning?.(thought)
      return
    }
    if (event === 'token' || event === 'chunk' || event === 'message') {
      const thought = String(data.reasoning ?? data.reasoning_content ?? '')
      if (thought) handlers.onReasoning?.(thought)
      const delta = String(data.delta ?? data.content ?? data.text ?? '')
      if (delta) (handlers.onToken ?? handlers.onChunk)?.(delta)
      return
    }
    if (event === 'done') {
      handlers.onDone?.(String(data.answer ?? data.content ?? ''))
      return
    }
    if (event === 'error') {
      handlers.onError?.(String(data.message ?? data.msg ?? '问答失败'))
    }
  }

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      pending += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
      let boundary = pending.indexOf('\n\n')
      while (boundary !== -1) {
        handleFrame(pending.slice(0, boundary))
        pending = pending.slice(boundary + 2)
        boundary = pending.indexOf('\n\n')
      }
    }
    pending += decoder.decode().replace(/\r\n/g, '\n')
    if (pending.trim()) handleFrame(pending)
  } finally {
    reader.releaseLock()
  }
}

// ==================== API 门面 ====================

export const api = {
  // 画面识别与笔记风格
  getVisualConfig: () => http.get<ApiVisualConfig>('/visual_config'),
  saveVisualConfig: (payload: ApiVisualConfigUpdate) => http.post<ApiVisualConfig>('/visual_config', payload),

  getNoteStyles: () => http.get<ApiNoteStylesData>('/note_styles'),
  setDefaultNoteStyle: (style: string) =>
    http.post<{ default_style: string }>('/note_styles/default', { style }),
  createCustomNoteStyle: (payload: { name: string; description?: string; prompt: string }) =>
    http.post<ApiNoteStylesData>('/note_styles/custom', payload),
  updateCustomNoteStyle: (
    styleId: string,
    payload: { name?: string; description?: string; prompt?: string },
  ) => http.put<ApiNoteStylesData>(`/note_styles/custom/${encodeURIComponent(styleId)}`, payload),
  deleteCustomNoteStyle: (styleId: string) =>
    http.delete<ApiNoteStylesData>(`/note_styles/custom/${encodeURIComponent(styleId)}`),

  getVisualBatch: () => http.get<VisualBatchItem[]>('/visual_batch'),
  startVisualBatch: (ids: string[], mode: VisualMode, consent: boolean) =>
    http.post<VisualBatchItem[]>('/visual_batch', {
      note_ids: ids,
      mode,
      public_upload_consent: consent,
    }),
  getNoteVisual: (id: string, mode: VisualMode = 'keyframes') =>
    http.get<ApiNoteVisualStatus>(`/note_visual/${encodeURIComponent(id)}`, { mode }),
  analyzeNoteVideo: (id: string, mode: VisualMode = 'keyframes', consent = false) =>
    http.post<{ status: string }>(`/note_visual/${encodeURIComponent(id)}`, {
      mode,
      public_upload_consent: consent,
    }),
  mergeNoteVisual: (
    id: string,
    mode: VisualMode = 'keyframes',
    options?: { provider_id?: string; model_name?: string },
  ) => http.post<{ markdown: string }>(`/note_visual/${encodeURIComponent(id)}/merge`, { mode, ...options }),

  // 平台 Cookie 与转写配置
  getDownloaderCookie: (platform: string) =>
    http.get<{ cookie: string } | null>(`/get_downloader_cookie/${encodeURIComponent(platform)}`),
  saveDownloaderCookie: (platform: string, cookie: string) =>
    http.post<null>('/update_downloader_cookie', { platform, cookie }),

  getTranscriberConfig: () => http.get<ApiTranscriberConfig>('/transcriber_config'),
  saveTranscriberConfig: (payload: { transcriber_type: string; fallback_type: string; hotwords?: string }) =>
    http.post<{ transcriber_type: string; fallback_type: string; hotwords?: string }>(
      '/transcriber_config',
      payload,
    ),
  getTranscriberModelsStatus: () => http.get<ApiTranscriberModelsStatus>('/transcriber_models_status'),
  downloadTranscriberModel: (
    payload: { transcriber_type?: string; model_size?: string } = {
      transcriber_type: 'funasr',
      model_size: 'seaco-paraformer-zh',
    },
  ) => http.post<unknown>('/transcriber_download', payload),

  // 专题分组与笔记库
  listGroups: () => http.get<ApiGroup[]>('/groups'),
  createGroup: (name: string) => http.post<ApiGroup>('/groups', { name }),
  updateGroup: (id: string, payload: { name?: string; order?: number }) =>
    http.patch<ApiGroup>(`/groups/${encodeURIComponent(id)}`, payload),
  deleteGroup: (id: string) => http.delete<null>(`/groups/${encodeURIComponent(id)}`),

  listNotes: (params?: {
    q?: string
    group_id?: string
    status?: string
    page?: number
    page_size?: number
  }) =>
    http.get<{
      items: ApiNote[]
      total: number
      page: number
      page_size: number
      task_limits?: TaskLimits
    }>('/notes', params),

  getNote: (id: string) => http.get<ApiNote>(`/notes/${encodeURIComponent(id)}`),
  activateNoteVersion: (id: string, version: string, revision: string) =>
    http.post<ApiRewriteNoteResponse>(
      `/notes/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}/activate`,
      undefined,
      { revision },
    ),
  saveNoteVersion: (id: string, version: string, revision: string, markdown: string) =>
    http.patch<ApiRewriteNoteResponse>(
      `/notes/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}`,
      { revision, markdown },
    ),
  deleteNoteVersion: (id: string, version: string, revision: string) =>
    http.delete<ApiRewriteNoteResponse>(
      `/notes/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}`,
      { revision },
    ),
  rewriteNoteStyle: (id: string, payload: ApiRewriteNoteRequest) =>
    http.post<ApiRewriteNoteResponse>(`/notes/${encodeURIComponent(id)}/rewrite`, payload),

  getRewriteBatch: () => http.get<ApiRewriteBatchStatus>('/notes/batch-rewrite'),
  startRewriteBatch: (payload: ApiStartRewriteBatchRequest) =>
    http.post<ApiRewriteBatchStatus>('/notes/batch-rewrite', payload),
  cancelRewriteBatch: () =>
    http.delete<ApiRewriteBatchStatus & { cancelled: number }>('/notes/batch-rewrite'),

  prepareNote: (payload: ApiPrepareNoteRequest) =>
    http.post<ApiPrepareNoteResponse>('/notes/prepare', payload),
  listPreparedNotes: () => http.get<ApiPreparedManifest[]>('/notes/prepared'),
  getPreparedManifest: (taskId: string) =>
    http.get<ApiPreparedManifest>(`/notes/${encodeURIComponent(taskId)}/prepared`),
  illustrateNote: (taskId: string, payload: ApiIllustrateNoteRequest = {}) =>
    http.post<ApiIllustrateNoteResponse>(`/notes/${encodeURIComponent(taskId)}/illustrate`, payload),

  exportGroup: async (groupId: string): Promise<Blob> => {
    const res = await http.fetchRaw(
      `/notes/export?group_id=${encodeURIComponent(groupId)}`,
      undefined,
      '导出失败',
    )
    return res.blob()
  },

  moveNote: (id: string, groupId: string | null) =>
    http.patch<ApiNote>(`/notes/${encodeURIComponent(id)}`, { group_id: groupId }),
  deleteNote: (id: string) => http.delete<null>(`/notes/${encodeURIComponent(id)}`),
  deleteNotes: (taskIds: string[], deleteGroups: Record<string, string[]>) =>
    http.post<{ deleted: number }>('/notes/batch-delete', {
      task_ids: taskIds,
      delete_groups: deleteGroups,
    }),

  // 模型供应商与列表
  listProviders: async (): Promise<ApiProvider[]> => {
    const providers = await http.get<ApiProvider[]>('/get_all_providers')
    return providers.map(item =>
      item.id === 'agy' && item.name === 'Antigravity (AGY)'
        ? { ...item, name: 'Antigravity CLI' }
        : item,
    )
  },
  addProvider: (payload: {
    name: string
    api_key: string
    base_url: string
    logo?: string
    type?: string
  }) => http.post<unknown>('/add_provider', payload),
  listModels: (providerId: string) =>
    http.get<{ models: ApiModel[]; error?: string }>(`/model_list/${encodeURIComponent(providerId)}`),
  listEnabledModels: (providerId: string) =>
    http.get<ApiModel[]>(`/model_enable/${encodeURIComponent(providerId)}`),
  addModel: (providerId: string, modelName: string) =>
    http.post<unknown>('/models', { provider_id: providerId, model_name: modelName }),
  deleteModel: (modelId: number | string) =>
    http.get<unknown>(`/models/delete/${encodeURIComponent(String(modelId))}`),
  updateProvider: (payload: {
    id: string
    api_key?: string
    base_url?: string
    name?: string
    enabled?: number
  }) => http.post<unknown>('/update_provider', payload),
  connectTest: (id: string, model?: string) =>
    http.post<boolean>('/connect_test', { id, model }),

  // 笔记生成与合集任务
  getTaskRetryRequest: (taskId: string) =>
    http.get<ApiGenerateNoteRequest | null>(`/task_retry_request/${encodeURIComponent(taskId)}`),
  generateNote: (payload: ApiGenerateNoteRequest) =>
    http.post<{ task_id: string }>('/generate_note', payload),
  getCollection: (url: string) => http.get<ApiCollection>('/bilibili/collection', { url }),
  generateBatch: (payload: {
    items: Array<{ video_url: string; title?: string }>
    platform: string
    quality: string
    model_name: string
    provider_id: string
    style?: string
    format?: string[]
    group_id?: string
    batch_concurrency: number
    image_recognition?: boolean
    visual_mode?: VisualMode
    visual_public_upload_consent?: boolean
  }) => http.post<{ task_ids: string[]; count: number; concurrency: number }>('/generate_batch', payload),
  taskStatus: (taskId: string) => http.get<TaskStatus>(`/task_status/${encodeURIComponent(taskId)}`),

  // AI 问答
  chatStatus: (taskId: string) =>
    http.get<{ status: string; indexed: boolean }>('/chat/status', { task_id: taskId }),
  chatIndex: (taskId: string) => http.post<null>('/chat/index', { task_id: taskId }),
  chatAsk: (payload: ChatStreamPayload) =>
    http.post<{ answer: string; sources: ApiChatSource[] }>('/chat/ask', payload),

  // 本地媒体与下载任务
  listMedia: () =>
    http.get<{ items: ApiMedia[]; folders: ApiMediaFolder[]; count: number; total_size: number }>('/media'),
  uploadLocalMedia: (file: File): Promise<ApiUploadResult> => {
    const form = new FormData()
    form.append('file', file)
    return http.postForm<ApiUploadResult>('/upload', form)
  },
  uploadLocalGallery: (files: File[], title?: string): Promise<ApiUploadGalleryResult> => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    if (title) form.append('title', title)
    return http.postForm<ApiUploadGalleryResult>('/upload_gallery', form)
  },
  startMediaDownload: (payload: ApiMediaDownloadRequest) =>
    http.post<ApiMediaDownloadStart>('/media/download', payload),
  listMediaDownloads: () => http.get<ApiMediaDownloadJob[]>('/media/downloads'),
  getMediaDownload: (jobId: string) =>
    http.get<ApiMediaDownloadJob>(`/media/download/${encodeURIComponent(jobId)}`),
  deleteMediaFiles: (tokens: string[]) =>
    http.post<{ deleted: number; freed: number; skipped: number }>('/media/batch-delete', { tokens }),

  // AI 助手、多端互联与 Obsidian
  getAgentStatus: () => http.get<ApiAgentStatus>('/agent/status'),
  listAgentAudit: (limit = 50) => http.get<ApiAgentAuditEntry[]>('/agent/audit', { limit }),
  syncAgentSkills: () => http.post<ApiAgentStatus>('/agent/sync-skills'),

  getCompanionConfig: () => http.get<ApiCompanionConfig>('/companion/config'),
  getRemoteStatus: (quick = false) => http.get<ApiRemoteStatus>('/companion/remote', { quick }),
  updateRemote: (route: RemoteRoute, enabled: boolean) =>
    http.post<ApiRemoteStatus>('/companion/remote', { [route]: enabled }),
  createRemoteInvite: (route: RemoteRoute) =>
    http.post<ApiRemoteInvite>(`/companion/remote/invite/${encodeURIComponent(route)}`),
  cancelRemoteInvite: (id: string) =>
    http.delete<void>(`/companion/remote/invite/${encodeURIComponent(id)}`),
  revokeRemoteDevice: (id: string) =>
    http.delete<void>(`/companion/remote/devices/${encodeURIComponent(id)}`),
  updateCompanionConfig: (payload: { lan_enabled?: boolean; rotate_token?: boolean }) =>
    http.post<ApiCompanionConfig>('/companion/config', payload),

  getObsidianStatus: () => http.get<ApiObsidianStatus>('/obsidian/status'),
  getObsidianConfig: () => http.get<ApiObsidianConfig>('/obsidian/config'),
  updateObsidianConfig: (
    payload: Partial<{
      vault_path: string
      subfolder: string
      group_as_folder: boolean
      assets_dir: string
      link_style: 'markdown' | 'wikilink'
      include_frontmatter: boolean
      include_transcript: boolean
      overwrite_mode: 'overwrite' | 'rename'
      auto_open: boolean
    }>,
  ) => http.post<ApiObsidianConfig>('/obsidian/config', payload),
  exportToObsidian: (payload: ApiObsidianExportRequest) =>
    http.post<ApiObsidianExportResult>('/obsidian/export', payload),
  downloadObsidianBundle: async (
    payload: ApiObsidianExportRequest,
  ): Promise<{ blob: Blob; filename: string }> => {
    const response = await http.fetchRaw(
      '/obsidian/bundle',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      },
      '导出 Obsidian 包失败',
    )
    let filename = '墨舟笔记-Obsidian包.zip'
    const disposition = response.headers.get('Content-Disposition') || ''
    const utf8Match = /filename\*=UTF-8''([^;\s]+)/i.exec(disposition)
    if (utf8Match?.[1]) {
      try {
        filename = decodeURIComponent(utf8Match[1])
      } catch {
        // 保留默认中文文件名
      }
    }
    return { blob: await response.blob(), filename }
  },
}
