export interface MobileAiPreset {
  id: string
  label: string
  baseUrl: string
  defaultModel: string
  models: string[]
  keyUrl?: string
  placeholder?: string
}

export interface MobileAiConfig {
  preset: string
  baseUrl: string
  model: string
  configured: boolean
  maskedKey?: string
}

export interface MobileChatTurn {
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
}

export const MOBILE_AI_PRESETS: MobileAiPreset[] = [
  {
    id: 'deepseek',
    label: 'DeepSeek 官方（推荐 · 秒回且便宜）',
    baseUrl: 'https://api.deepseek.com/v1',
    defaultModel: 'deepseek-chat',
    models: ['deepseek-chat', 'deepseek-reasoner'],
    keyUrl: 'https://platform.deepseek.com/api_keys',
    placeholder: 'sk-...',
  },
  {
    id: 'longcat',
    label: '美团 LongCat（龙猫高速对话）',
    baseUrl: 'https://api.longcat.chat/openai/v1',
    defaultModel: 'LongCat-Flash-Chat',
    models: ['LongCat-Flash-Chat', 'LongCat-Flash-Thinking'],
    keyUrl: 'https://longcat.chat/platform/api_keys',
    placeholder: 'ak_... 或 Bearer Key',
  },
  {
    id: 'siliconflow',
    label: '硅基流动 SiliconFlow',
    baseUrl: 'https://api.siliconflow.cn/v1',
    defaultModel: 'deepseek-ai/DeepSeek-V3',
    models: ['deepseek-ai/DeepSeek-V3', 'Qwen/Qwen2.5-72B-Instruct', 'deepseek-ai/DeepSeek-R1'],
    keyUrl: 'https://cloud.siliconflow.cn/account/ak',
    placeholder: 'sk-...',
  },
  {
    id: 'dashscope',
    label: '阿里云百炼（通义千问）',
    baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    defaultModel: 'qwen-plus',
    models: ['qwen-turbo', 'qwen-plus', 'qwen-max'],
    keyUrl: 'https://bailian.console.aliyun.com/?apiKey=1',
    placeholder: 'sk-...',
  },
  {
    id: 'gemini',
    label: 'Google Gemini 官方（OpenAI 兼容）',
    baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai',
    defaultModel: 'gemini-2.5-flash',
    models: ['gemini-2.5-flash', 'gemini-2.5-pro'],
    keyUrl: 'https://aistudio.google.com/apikey',
    placeholder: 'AIza...',
  },
  {
    id: 'custom',
    label: '自定义 OpenAI 兼容接口',
    baseUrl: '',
    defaultModel: '',
    models: [],
    placeholder: '填写 API Key（局域网本地模型可留空）',
  },
]

export function maskApiKey(raw: string): string {
  const key = (raw || '').trim()
  if (!key) return ''
  if (key.length <= 8) return '••••' + key.slice(-2)
  return `${key.slice(0, 3)}••••${key.slice(-4)}`
}

export function resolveChatCompletionsUrl(rawBaseUrl: string): string {
  const trimmed = String(rawBaseUrl || '').trim().replace(/\/+$/, '')
  if (!trimmed) throw new Error('请先填写 AI 接口地址（Base URL）')
  let parsed: URL
  try {
    parsed = new URL(trimmed)
  } catch {
    throw new Error('接口地址格式无效，请以 https:// 开头')
  }
  const proto = parsed.protocol.toLowerCase()
  const host = parsed.hostname.toLowerCase()
  const isLocal =
    host === 'localhost' ||
    host === '127.0.0.1' ||
    /^10\.\d+\.\d+\.\d+$/.test(host) ||
    /^192\.168\.\d+\.\d+$/.test(host) ||
    /^172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+$/.test(host) ||
    /^100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+$/.test(host)
  if (proto !== 'https:' && !(proto === 'http:' && isLocal)) {
    throw new Error('公网 AI 接口必须使用 HTTPS 加密地址')
  }
  if (parsed.search || parsed.hash) {
    throw new Error('接口地址请勿包含查询参数或 # 片段')
  }
  const path = parsed.pathname.replace(/\/+$/, '')
  if (/\/chat\/completions$/i.test(path)) {
    return `${parsed.origin}${path}`
  }
  if (!path) {
    return `${parsed.origin}/v1/chat/completions`
  }
  return `${parsed.origin}${path}/chat/completions`
}

function sanitizeNoteForPrompt(markdown: string): string {
  return String(markdown || '')
    .replace(/!\[([^\]]*)\]\(\s*data:image\/[^)]+\)/gi, (_m, alt: string) =>
      alt ? `[配图：${alt}]` : '[配图]',
    )
    .replace(/!\[([^\]]*)\]\(\s*(?:\/remote-media)?\/(?:media|static|uploads)\/[^)]+\)/gi, (_m, alt: string) =>
      alt ? `[画面配图：${alt}]` : '',
    )
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

function extractQueryTerms(query: string): string[] {
  const clean = String(query || '').toLowerCase()
  const terms = new Set<string>()
  for (const word of clean.match(/[a-z0-9_.-]{2,}/g) || []) {
    terms.add(word)
  }
  for (const m of clean.matchAll(/(?=([\u4e00-\u9fff]{2}))/g)) {
    terms.add(m[1])
  }
  return [...terms]
}

function scoreChunk(text: string, terms: string[]): number {
  if (!terms.length) return 0
  const lower = text.toLowerCase()
  let hits = 0
  for (const term of terms) {
    if (lower.includes(term)) hits += term.length >= 3 ? 2 : 1
  }
  return hits
}

function formatSec(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0))
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}

export function selectRelevantTranscriptExcerpts(
  segments: Array<{ start: number; end: number; text: string }> | undefined,
  question: string,
  maxChars = 2800,
): Array<{ label: string; snippet: string }> {
  if (!Array.isArray(segments) || !segments.length) return []
  const windows: Array<{ start: number; end: number; text: string; idx: number }> = []
  let buf: string[] = []
  let wStart = 0
  let wEnd = 0
  let chars = 0

  const flush = () => {
    if (!buf.length) return
    windows.push({ start: wStart, end: wEnd, text: buf.join(''), idx: windows.length })
    buf = []
    chars = 0
  }

  for (const seg of segments) {
    const t = String(seg.text || '').trim()
    if (!t) continue
    const segStart = Number(seg.start || 0)
    if (buf.length && (segStart - wEnd > 15 || segStart - wStart >= 45 || chars >= 200)) {
      flush()
    }
    if (!buf.length) wStart = segStart
    wEnd = Number(seg.end || seg.start || wStart)
    const needSpace = /\w$/.test(buf.at(-1) || '') && /^\w/.test(t)
    buf.push(needSpace ? ` ${t}` : t)
    chars += t.length
  }
  flush()
  if (!windows.length) return []

  const terms = extractQueryTerms(question)
  const scored = windows
    .map(w => ({ ...w, score: scoreChunk(w.text, terms) }))
    .filter(w => w.score > 0)
    .sort((a, b) => b.score - a.score || a.idx - b.idx)

  const picked: typeof windows = []
  let used = 0
  const candidates = scored.length ? scored : windows.slice(0, 4)
  for (const item of candidates) {
    if (picked.length >= 8 || used + item.text.length > maxChars) break
    picked.push(item)
    used += item.text.length
  }
  picked.sort((a, b) => a.idx - b.idx)
  return picked.map(p => ({
    label: `转写 ${formatSec(p.start)}`,
    snippet: p.text,
  }))
}

function compactLongMarkdown(cleanMd: string, question: string, limit = 18000): string {
  if (cleanMd.length <= limit) return cleanMd
  const sections = cleanMd.split(/(?=^##\s+)/m)
  if (sections.length <= 2) {
    const half = Math.floor(limit / 2) - 40
    return `${cleanMd.slice(0, half)}\n\n…（中间长文省略）…\n\n${cleanMd.slice(-half)}`
  }
  const head = sections[0]
  const tail = sections.at(-1) || ''
  const middle = sections.slice(1, -1)
  const terms = extractQueryTerms(question)
  const ranked = middle
    .map((sec, idx) => ({ sec, idx, score: scoreChunk(sec, terms) }))
    .sort((a, b) => b.score - a.score || a.idx - b.idx)

  const chosen: Array<{ sec: string; idx: number }> = []
  let budget = limit - head.length - tail.length - 120
  for (const item of ranked) {
    if (budget <= 0) break
    if (item.sec.length <= budget) {
      chosen.push(item)
      budget -= item.sec.length
    } else if (!chosen.length) {
      chosen.push({ sec: item.sec.slice(0, Math.max(800, budget)), idx: item.idx })
      break
    }
  }
  chosen.sort((a, b) => a.idx - b.idx)
  return [head, ...chosen.map(c => c.sec), tail].filter(Boolean).join('\n\n')
}

export function buildMobileNoteMessages(options: {
  title: string
  topic?: string
  markdown: string
  segments?: Array<{ start: number; end: number; text: string }>
   plainMediaText?: string
  history: MobileChatTurn[]
  question: string
}): {
  messages: Array<{ role: 'system' | 'user' | 'assistant'; content: string }>
  sources: Array<{ label: string; snippet: string }>
} {
  const cleanMd = compactLongMarkdown(sanitizeNoteForPrompt(options.markdown), options.question)
  const excerpts = selectRelevantTranscriptExcerpts(
    options.segments,
    `${options.history.slice(-2).map(h => h.content).join(' ')} ${options.question}`,
  )

  const contextParts: string[] = []
  if (options.title) {
    contextParts.push(`[课程/笔记标题] ${options.topic ? `${options.topic} · ` : ''}${options.title}`)
  }
  if (cleanMd) {
    contextParts.push(`[当前阅读笔记正文]\n${cleanMd}`)
  }
  if (excerpts.length) {
    contextParts.push(
      `[相关语音转写原句]\n` + excerpts.map(e => `- [${e.label}] ${e.snippet}`).join('\n'),
    )
  } else if (options.plainMediaText?.trim()) {
    contextParts.push(`[语音转写节选]\n${options.plainMediaText.trim().slice(0, 2800)}`)
  }

  const systemContent = [
    '你是墨舟笔记的随身学习助教。请严格优先基于下方提供的「当前阅读笔记正文」与「语音转写原句」回答用户问题：',
    '1. 先用 1~2 句话直接给出核心结论，再列出清晰要点或步骤，避免空洞寒暄。',
    '2. 涉及视频时间点、参数、引脚或操作细节时，引用对应时间（如 `04:15`）或章节要点。',
    '3. 若当前笔记和转写中未提及某细节，请明确说明「本节笔记未直接提及」，再按需补充可靠的专业背景并标明为拓展。',
    '4. 使用简洁易读的中文 Markdown，数学/物理公式使用 `$...$` 或 `$$...$$`。',
    '',
    '--- 本篇学习资料 ---',
    contextParts.join('\n\n'),
    '---',
  ].join('\n')

  const recentHistory = options.history
    .filter(h => h.content.trim())
    .slice(-8)
    .map(h => ({ role: h.role, content: h.content }))

  return {
    messages: [
      { role: 'system', content: systemContent },
      ...recentHistory,
      { role: 'user', content: options.question.trim() },
    ],
    sources: excerpts.slice(0, 3),
  }
}

export function parseSseDeltaLine(rawLine: string): {
  done?: boolean
  content?: string
  reasoning?: string
} | null {
  const line = rawLine.trim()
  if (!line || line.startsWith(':')) return null
  if (!line.startsWith('data:')) return null
  const data = line.slice(5).trim()
  if (!data) return null
  if (data === '[DONE]') return { done: true }
  try {
    const parsed = JSON.parse(data)
    const choice = parsed?.choices?.[0]
    if (!choice) return null
    const delta = choice.delta || choice.message || {}
    const content = typeof delta.content === 'string' ? delta.content : ''
    const reasoning = typeof delta.reasoning_content === 'string' ? delta.reasoning_content : ''
    if (!content && !reasoning) return null
    return { content, reasoning }
  } catch {
    return null
  }
}

export async function streamBrowserChatCompletion(options: {
  baseUrl: string
  apiKey: string
  model: string
  messages: Array<{ role: 'system' | 'user' | 'assistant'; content: string }>
  maxTokens?: number
  signal?: AbortSignal
  onDelta: (delta: { content?: string; reasoning?: string }) => void
}): Promise<void> {
  const endpoint = resolveChatCompletionsUrl(options.baseUrl)
  const model = options.model.trim()
  if (!model) throw new Error('请先填写模型名称（如 deepseek-chat）')
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream, application/json',
  }
  if (options.apiKey.trim()) {
    headers.Authorization = `Bearer ${options.apiKey.trim()}`
  }

  const res = await fetch(endpoint, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      model,
      messages: options.messages,
      stream: true,
      temperature: 0.3,
      ...(options.maxTokens ? { max_tokens: options.maxTokens } : {}),
    }),
    signal: options.signal,
  })

  if (!res.ok) {
    const errText = await res.text().catch(() => '')
    let detail = ''
    try {
      const obj = JSON.parse(errText)
      detail = obj?.error?.message || obj?.message || obj?.msg || ''
    } catch {
      detail = errText.slice(0, 160).trim()
    }
    if (res.status === 401 || res.status === 403) {
      throw new Error(`API Key 无效或无权限（HTTP ${res.status}）${detail ? `：${detail}` : ''}`)
    }
    if (res.status === 402) {
      throw new Error(`AI 账号余额不足（HTTP 402）${detail ? `：${detail}` : ''}`)
    }
    if (res.status === 404) {
      throw new Error(`接口路径或模型「${model}」不存在（HTTP 404）${detail ? `：${detail}` : ''}`)
    }
    if (res.status === 429) {
      throw new Error(`请求过于频繁或额度受限（HTTP 429）${detail ? `：${detail}` : ''}`)
    }
    throw new Error(`AI 接口请求失败（HTTP ${res.status}）${detail ? `：${detail}` : ''}`)
  }

  const ctype = (res.headers.get('content-type') || '').toLowerCase()
  if (!ctype.includes('event-stream') && !res.body) {
    const json = await res.json()
    const msg = json?.choices?.[0]?.message
    if (msg?.reasoning_content) options.onDelta({ reasoning: String(msg.reasoning_content) })
    if (msg?.content) options.onDelta({ content: String(msg.content) })
    return
  }

  if (!res.body) {
    const text = await res.text()
    try {
      const json = JSON.parse(text)
      const msg = json?.choices?.[0]?.message
      if (msg?.reasoning_content) options.onDelta({ reasoning: String(msg.reasoning_content) })
      if (msg?.content) options.onDelta({ content: String(msg.content) })
      return
    } catch {
      for (const line of text.split(/\r?\n/)) {
        const parsed = parseSseDeltaLine(line)
        if (parsed?.done) return
        if (parsed) options.onDelta(parsed)
      }
      return
    }
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let gotSse = false

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let nl = buffer.indexOf('\n')
    while (nl >= 0) {
      const line = buffer.slice(0, nl)
      buffer = buffer.slice(nl + 1)
      const parsed = parseSseDeltaLine(line)
      if (parsed) {
        gotSse = true
        if (parsed.done) return
        options.onDelta(parsed)
      }
      nl = buffer.indexOf('\n')
    }
  }
  buffer += decoder.decode()
  if (buffer.trim()) {
    if (!gotSse && buffer.trim().startsWith('{')) {
      try {
        const json = JSON.parse(buffer)
        const msg = json?.choices?.[0]?.message
        if (msg?.reasoning_content) options.onDelta({ reasoning: String(msg.reasoning_content) })
        if (msg?.content) options.onDelta({ content: String(msg.content) })
        return
      } catch {
        // fall through
      }
    }
    for (const line of buffer.split(/\r?\n/)) {
      const parsed = parseSseDeltaLine(line)
      if (parsed?.done) return
      if (parsed) options.onDelta(parsed)
    }
  }
}
