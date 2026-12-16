const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) || '/api'

export type VisualMode = 'keyframes' | 'agent-clips'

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

interface ApiResponse<T> {
  code: number
  msg: string
  data: T
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  })
  const json = (await res.json()) as ApiResponse<T>
  if (!res.ok || json.code !== 0) {
    throw new Error(json.msg || `请求失败 (${res.status})`)
  }
  return json.data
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

export type KeyframeStrategy = 'budget' | 'full'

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

export type RemoteRoute = 'relay' | 'tailscale'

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

export interface ChatStreamHandlers {
  onSources?: (sources: ApiChatSource[]) => void
  onToken?: (delta: string) => void
  onDone?: (answer: string) => void
  onError?: (message: string) => void
}

export async function chatAskStream(
  payload: {
    task_id: string
    question: string
    history: Array<{ role: string; content: string }>
    provider_id: string
    model_name: string
  },
  handlers: ChatStreamHandlers,
  signal?: AbortSignal,
) {
  const res = await fetch(`${BASE}/chat/ask/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
  })
  if (!res.ok || !res.body) {
    const text = await res.text().catch(() => '')
    throw new Error(text || `请求失败 (${res.status})`)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  const dispatch = (block: string) => {
    let event = 'message'
    const dataLines: string[] = []
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim()
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
    }
    if (!dataLines.length) return
    let data: any
    try {
      data = JSON.parse(dataLines.join('\n'))
    } catch {
      return
    }
    if (event === 'sources') handlers.onSources?.(data.sources || [])
    else if (event === 'token') handlers.onToken?.(data.delta || '')
    else if (event === 'done') handlers.onDone?.(data.answer || '')
    else if (event === 'error') handlers.onError?.(data.message || '问答失败')
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let split = buffer.indexOf('\n\n')
    while (split !== -1) {
      dispatch(buffer.slice(0, split))
      buffer = buffer.slice(split + 2)
      split = buffer.indexOf('\n\n')
    }
  }
  if (buffer.trim()) dispatch(buffer)
}

export const api = {
  getVisualConfig: () => request<ApiVisualConfig>('/visual_config'),
  saveVisualConfig: (payload: ApiVisualConfigUpdate) =>
    request<ApiVisualConfig>('/visual_config', { method: 'POST', body: JSON.stringify(payload) }),
  getNoteStyles: () => request<ApiNoteStylesData>('/note_styles'),
  setDefaultNoteStyle: (style: string) =>
    request<{ default_style: string }>('/note_styles/default', {
      method: 'POST',
      body: JSON.stringify({ style }),
    }),
  createCustomNoteStyle: (payload: { name: string; description?: string; prompt: string }) =>
    request<ApiNoteStylesData>('/note_styles/custom', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateCustomNoteStyle: (
    styleId: string,
    payload: { name?: string; description?: string; prompt?: string },
  ) =>
    request<ApiNoteStylesData>(`/note_styles/custom/${encodeURIComponent(styleId)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  deleteCustomNoteStyle: (styleId: string) =>
    request<ApiNoteStylesData>(`/note_styles/custom/${encodeURIComponent(styleId)}`, {
      method: 'DELETE',
    }),
  getVisualBatch: () => request<VisualBatchItem[]>('/visual_batch'),
  startVisualBatch: (ids: string[], mode: VisualMode, consent: boolean) => request<VisualBatchItem[]>('/visual_batch', { method: 'POST', body: JSON.stringify({ note_ids: ids, mode, public_upload_consent: consent }) }),
  getNoteVisual: (id: string, mode: 'keyframes' | 'agent-clips' = 'keyframes') => request<{ status: string; mode?: string; message?: string; model?: string; frame_count?: number; scout_stats?: { detail_requested?: number; detail_reviewed?: number; ocr_frames?: number; review_requests?: number }; markdown?: string; clip_count?: number; selected_duration_seconds?: number; selection_coverage?: number; warnings?: string[]; clips?: Array<{ id: string; start_ms: number; end_ms: number; reasons: string[]; url: string }> }>(`/note_visual/${id}?mode=${mode}`),
  analyzeNoteVideo: (id: string, mode: 'keyframes' | 'agent-clips' = 'keyframes', consent = false) => request<{ status: string }>(`/note_visual/${id}`, { method: 'POST', body: JSON.stringify({ mode, public_upload_consent: consent }) }),
  mergeNoteVisual: (id: string, mode: VisualMode = 'keyframes', options?: { provider_id?: string; model_name?: string }) =>
    request<{ markdown: string }>(`/note_visual/${id}/merge`, { method: 'POST', body: JSON.stringify({ mode, ...options }) }),
  getDownloaderCookie: (platform: string) => request<{ cookie: string } | null>(`/get_downloader_cookie/${platform}`),
  saveDownloaderCookie: (platform: string, cookie: string) => request<null>('/update_downloader_cookie', { method: 'POST', body: JSON.stringify({ platform, cookie }) }),
  getTranscriberConfig: () => request<ApiTranscriberConfig>('/transcriber_config'),
  saveTranscriberConfig: (payload: { transcriber_type: string; fallback_type: string; hotwords?: string }) =>
    request<{ transcriber_type: string; fallback_type: string; hotwords?: string }>('/transcriber_config', { method: 'POST', body: JSON.stringify(payload) }),
  getTranscriberModelsStatus: () => request<ApiTranscriberModelsStatus>('/transcriber_models_status'),
  downloadTranscriberModel: (payload: { transcriber_type?: string; model_size?: string } = { transcriber_type: 'funasr', model_size: 'seaco-paraformer-zh' }) =>
    request<unknown>('/transcriber_download', { method: 'POST', body: JSON.stringify(payload) }),
  listGroups: () => request<ApiGroup[]>('/groups'),
  createGroup: (name: string) =>
    request<ApiGroup>('/groups', { method: 'POST', body: JSON.stringify({ name }) }),
  updateGroup: (id: string, payload: { name?: string; order?: number }) =>
    request<ApiGroup>(`/groups/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteGroup: (id: string) => request<null>(`/groups/${id}`, { method: 'DELETE' }),

  listNotes: (params?: { q?: string; group_id?: string; status?: string; page?: number; page_size?: number }) => {
    const search = new URLSearchParams()
    if (params?.q) search.set('q', params.q)
    if (params?.group_id) search.set('group_id', params.group_id)
    if (params?.status) search.set('status', params.status)
    if (params?.page) search.set('page', String(params.page))
    if (params?.page_size) search.set('page_size', String(params.page_size))
    const suffix = search.toString() ? `?${search.toString()}` : ''
    return request<{ items: ApiNote[]; total: number; page: number; page_size: number; task_limits?: TaskLimits }>(`/notes${suffix}`)
  },
  getNote: (id: string) => request<ApiNote>(`/notes/${id}`),
  activateNoteVersion: (id: string, version: string, revision: string) =>
    request<ApiRewriteNoteResponse>(`/notes/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}/activate?revision=${revision}`, { method: 'POST' }),
  saveNoteVersion: (id: string, version: string, revision: string, markdown: string) =>
    request<ApiRewriteNoteResponse>(`/notes/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}`, {
      method: 'PATCH',
      body: JSON.stringify({ revision, markdown }),
    }),
  deleteNoteVersion: (id: string, version: string, revision: string) =>
    request<ApiRewriteNoteResponse>(`/notes/${encodeURIComponent(id)}/versions/${encodeURIComponent(version)}?revision=${revision}`, { method: 'DELETE' }),
  rewriteNoteStyle: (id: string, payload: ApiRewriteNoteRequest) =>
    request<ApiRewriteNoteResponse>(`/notes/${encodeURIComponent(id)}/rewrite`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getRewriteBatch: () => request<ApiRewriteBatchStatus>('/notes/batch-rewrite'),
  startRewriteBatch: (payload: ApiStartRewriteBatchRequest) =>
    request<ApiRewriteBatchStatus>('/notes/batch-rewrite', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  cancelRewriteBatch: () =>
    request<ApiRewriteBatchStatus & { cancelled: number }>('/notes/batch-rewrite', {
      method: 'DELETE',
    }),
  prepareNote: (payload: ApiPrepareNoteRequest) =>
    request<ApiPrepareNoteResponse>('/notes/prepare', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listPreparedNotes: () => request<ApiPreparedManifest[]>('/notes/prepared'),
  getPreparedManifest: (taskId: string) =>
    request<ApiPreparedManifest>(`/notes/${encodeURIComponent(taskId)}/prepared`),
  illustrateNote: (taskId: string, payload: ApiIllustrateNoteRequest = {}) =>
    request<ApiIllustrateNoteResponse>(`/notes/${encodeURIComponent(taskId)}/illustrate`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  exportGroup: async (groupId: string) => {
    const res = await fetch(`${BASE}/notes/export?group_id=${encodeURIComponent(groupId)}`)
    if (!res.ok) {
      const text = await res.text().catch(() => '')
      throw new Error(text || `导出失败 (${res.status})`)
    }
    return await res.blob()
  },
  moveNote: (id: string, groupId: string | null) =>
    request<ApiNote>(`/notes/${id}`, { method: 'PATCH', body: JSON.stringify({ group_id: groupId }) }),
  deleteNote: (id: string) => request<null>(`/notes/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  deleteNotes: (taskIds: string[], deleteGroups: Record<string, string[]>) =>
    request<{ deleted: number }>('/notes/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ task_ids: taskIds, delete_groups: deleteGroups }),
    }),

  listProviders: async () => (await request<ApiProvider[]>('/get_all_providers')).map(provider =>
    provider.id === 'agy' && provider.name === 'Antigravity (AGY)' ? { ...provider, name: 'Antigravity CLI' } : provider,
  ),
  addProvider: (payload: { name: string; api_key: string; base_url: string; logo?: string; type?: string }) =>
    request<unknown>('/add_provider', { method: 'POST', body: JSON.stringify(payload) }),
  listModels: (providerId: string) =>
    request<{ models: ApiModel[]; error?: string }>(`/model_list/${providerId}`),
  listEnabledModels: (providerId: string) => request<ApiModel[]>(`/model_enable/${providerId}`),
  addModel: (providerId: string, modelName: string) =>
    request<unknown>('/models', { method: 'POST', body: JSON.stringify({ provider_id: providerId, model_name: modelName }) }),
  deleteModel: (modelId: number | string) => request<unknown>(`/models/delete/${modelId}`),
  updateProvider: (payload: { id: string; api_key?: string; base_url?: string; name?: string; enabled?: number }) =>
    request<unknown>('/update_provider', { method: 'POST', body: JSON.stringify(payload) }),
  connectTest: (id: string, model?: string) =>
    request<boolean>('/connect_test', { method: 'POST', body: JSON.stringify({ id, model }) }),

  getTaskRetryRequest: (taskId: string) => request<ApiGenerateNoteRequest | null>(`/task_retry_request/${taskId}`),
  generateNote: (payload: ApiGenerateNoteRequest) => request<{ task_id: string }>('/generate_note', { method: 'POST', body: JSON.stringify(payload) }),
  getCollection: (url: string) =>
    request<ApiCollection>(`/bilibili/collection?url=${encodeURIComponent(url)}`),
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
  }) => request<{ task_ids: string[]; count: number; concurrency: number }>('/generate_batch', {
    method: 'POST',
    body: JSON.stringify(payload),
  }),
  taskStatus: (taskId: string) => request<TaskStatus>(`/task_status/${taskId}`),

  chatStatus: (taskId: string) =>
    request<{ status: string; indexed: boolean }>(`/chat/status?task_id=${encodeURIComponent(taskId)}`),
  chatIndex: (taskId: string) =>
    request<null>('/chat/index', { method: 'POST', body: JSON.stringify({ task_id: taskId }) }),
  chatAsk: (payload: {
    task_id: string
    question: string
    history: Array<{ role: string; content: string }>
    provider_id: string
    model_name: string
  }) => request<{ answer: string; sources: ApiChatSource[] }>('/chat/ask', {
    method: 'POST',
    body: JSON.stringify(payload),
  }),

  listMedia: () => request<{ items: ApiMedia[]; folders: ApiMediaFolder[]; count: number; total_size: number }>('/media'),
  uploadLocalMedia: async (file: File): Promise<ApiUploadResult> => {
    const form = new FormData()
    form.append('file', file)
    const res = await fetch(`${BASE}/upload`, {
      method: 'POST',
      body: form,
    })
    const json = (await res.json()) as ApiResponse<ApiUploadResult>
    if (!res.ok || json.code !== 0) {
      throw new Error(json.msg || `上传失败 (${res.status})`)
    }
    return json.data
  },
  uploadLocalGallery: async (files: File[], title?: string): Promise<ApiUploadGalleryResult> => {
    const form = new FormData()
    for (const file of files) {
      form.append('files', file)
    }
    if (title) {
      form.append('title', title)
    }
    const res = await fetch(`${BASE}/upload_gallery`, {
      method: 'POST',
      body: form,
    })
    const json = (await res.json()) as ApiResponse<ApiUploadGalleryResult>
    if (!res.ok || json.code !== 0) {
      throw new Error(json.msg || `多图上传失败 (${res.status})`)
    }
    return json.data
  },
  startMediaDownload: (payload: ApiMediaDownloadRequest) =>
    request<ApiMediaDownloadStart>('/media/download', { method: 'POST', body: JSON.stringify(payload) }),
  listMediaDownloads: () => request<ApiMediaDownloadJob[]>('/media/downloads'),
  getMediaDownload: (jobId: string) => request<ApiMediaDownloadJob>(`/media/download/${encodeURIComponent(jobId)}`),
  deleteMediaFiles: (tokens: string[]) =>
    request<{ deleted: number; freed: number; skipped: number }>('/media/batch-delete', {
      method: 'POST', body: JSON.stringify({ tokens }),
    }),

  getAgentStatus: () => request<ApiAgentStatus>('/agent/status'),
  listAgentAudit: (limit = 50) =>
    request<ApiAgentAuditEntry[]>(`/agent/audit?limit=${encodeURIComponent(String(limit))}`),
  syncAgentSkills: () => request<ApiAgentStatus>('/agent/sync-skills', { method: 'POST' }),
  getCompanionConfig: () => request<ApiCompanionConfig>('/companion/config'),
  getRemoteStatus: (quick = false) => request<ApiRemoteStatus>(`/companion/remote?quick=${quick}`),
  updateRemote: (route: RemoteRoute, enabled: boolean) =>
    request<ApiRemoteStatus>('/companion/remote', { method: 'POST', body: JSON.stringify({ [route]: enabled }) }),
  createRemoteInvite: (route: RemoteRoute) =>
    request<ApiRemoteInvite>(`/companion/remote/invite/${route}`, { method: 'POST' }),
  cancelRemoteInvite: (id: string) => request<void>(`/companion/remote/invite/${id}`, { method: 'DELETE' }),
  revokeRemoteDevice: (id: string) => request<void>(`/companion/remote/devices/${id}`, { method: 'DELETE' }),
  updateCompanionConfig: (payload: { lan_enabled?: boolean; rotate_token?: boolean }) =>
    request<ApiCompanionConfig>('/companion/config', { method: 'POST', body: JSON.stringify(payload) }),

  getObsidianStatus: () => request<ApiObsidianStatus>('/obsidian/status'),
  getObsidianConfig: () => request<ApiObsidianConfig>('/obsidian/config'),
  updateObsidianConfig: (payload: Partial<{
    vault_path: string
    subfolder: string
    group_as_folder: boolean
    assets_dir: string
    link_style: 'markdown' | 'wikilink'
    include_frontmatter: boolean
    include_transcript: boolean
    overwrite_mode: 'overwrite' | 'rename'
    auto_open: boolean
  }>) =>
    request<ApiObsidianConfig>('/obsidian/config', { method: 'POST', body: JSON.stringify(payload) }),
  exportToObsidian: (payload: ApiObsidianExportRequest) =>
    request<ApiObsidianExportResult>('/obsidian/export', { method: 'POST', body: JSON.stringify(payload) }),
  downloadObsidianBundle: async (payload: ApiObsidianExportRequest): Promise<{ blob: Blob; filename: string }> => {
    const res = await fetch(`${BASE}/obsidian/bundle`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!res.ok) {
      let msg = `导出 Obsidian 包失败 (${res.status})`
      try {
        const errJson = (await res.json()) as { msg?: string }
        if (errJson?.msg) msg = errJson.msg
      } catch {
        const text = await res.text().catch(() => '')
        if (text) msg = text
      }
      throw new Error(msg)
    }
    let filename = '墨舟笔记-Obsidian包.zip'
    const disposition = res.headers.get('Content-Disposition') || ''
    const utf8Match = /filename\*=UTF-8''([^;\s]+)/i.exec(disposition)
    if (utf8Match?.[1]) {
      try {
        filename = decodeURIComponent(utf8Match[1])
      } catch {
        // keep fallback filename
      }
    }
    return { blob: await res.blob(), filename }
  },
}
