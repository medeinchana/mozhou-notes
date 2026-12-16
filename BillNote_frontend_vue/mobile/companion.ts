import MarkdownIt, { type Token } from 'markdown-it'
import { mathPlugin } from '../src/utils/math.ts'
import type { NoteVersions } from './notebook'

export interface CompanionCredentials {
  url: string
  token: string
}

export interface CompanionPingInfo {
  app: string
  workspace?: string
  catalog_version?: string
  version: string
  note_count: number
  group_count: number
  groups: Array<{ id: string; name: string; order: number; count?: number }>
  default_provider_id: string
  default_model_name: string
  chat_provider_id?: string
  chat_model_name?: string
  visual_ready: boolean
  default_style: string
}

export interface RemoteNoteSummary {
  id: string
  video_id: string
  platform?: string | null
  title: string
  duration: number
  cover_url?: string | null
  group_id: string | null
  status: string
  created_at: string | null
  updated_at: string | null
  stamp?: string
  version_count?: number
}

export interface RemoteNoteDetail extends RemoteNoteSummary, NoteVersions {
  markdown: string
  revision?: string
  topic?: string
  transcript?: {
    segments?: Array<{ start: number; end: number; text: string }>
  }
}

export interface MobileMindmapBranch {
  id: string
  title: string
  level: number
  color: string
  code?: boolean
  parts?: string[] // 奇数位是公式，其余片段按纯文本显示。
  children: MobileMindmapBranch[]
}

const BRANCH_COLORS = ['#125646', '#2B5B84', '#8B5A2B', '#6A4C93', '#2E6F5E', '#9C4A3B']

export function pairingUri(text: string): string {
  return text.match(/mozhou:\/\/pair\?[^\s"'<>]+/i)?.[0] || ''
}

export function parsePairingInput(raw: string): CompanionCredentials | null {
  const text = String(raw || '').trim()
  if (!text) return null

  const uri = pairingUri(text)
  if (uri) {
    const params = new URL(uri).searchParams
    if (params.has('r')) return null
    const url = (params.get('url') || '').trim().replace(/\/+$/, '')
    const token = (params.get('token') || '').trim()
    if (url && token) return { url, token }
  }

  try {
    if (text.startsWith('{') && text.endsWith('}')) {
      const obj = JSON.parse(text) as { url?: string; token?: string }
      const url = String(obj.url || '').trim().replace(/\/+$/, '')
      const token = String(obj.token || '').trim()
      if (url && token) return { url, token }
    }
  } catch {
    // ignore invalid JSON
  }

  const httpMatch = text.match(/(https?:\/\/[^\s"'#?]+)(?:[?#][^\s"']*token=([A-Za-z0-9_-]{16,}))/i)
  if (httpMatch) {
    return {
      url: httpMatch[1].replace(/\/+$/, ''),
      token: httpMatch[2].trim(),
    }
  }

  return null
}

export function extractRemoteMediaPaths(markdown: string): string[] {
  const found = new Set<string>()
  const text = String(markdown || '')
  const regex = /!\[[^\]]*\]\(\s*(\/(?:media|static|uploads)\/[^)\s?]+)(?:\?[^)]*)?\s*\)/gi
  let match: RegExpExecArray | null
  while ((match = regex.exec(text)) !== null) {
    const p = match[1].trim()
    if (p && !p.includes('..')) {
      found.add(p)
    }
  }
  return Array.from(found)
}

export function rewriteRemoteMediaMarkdown(
  markdown: string,
  baseUrl: string,
  token: string,
  useNativeProxy: boolean,
): string {
  const text = String(markdown || '')
  if (!text) return ''
  const cleanBase = String(baseUrl || '').trim().replace(/\/+$/, '')
  return text.replace(
    /(!\[[^\]]*\]\(\s*)(\/(?:media|static|uploads)\/[^)\s?]+)(?:\?[^)]*)?(\s*\))/gi,
    (_full, prefix: string, mediaPath: string, suffix: string) => {
      if (useNativeProxy) {
        return `${prefix}/remote-media${mediaPath}${suffix}`
      }
      if (!cleanBase) return `${prefix}${mediaPath}${suffix}`
      const sep = mediaPath.includes('?') ? '&' : '?'
      const authQuery = token ? `${sep}token=${encodeURIComponent(token)}` : ''
      return `${prefix}${cleanBase}${mediaPath}${authQuery}${suffix}`
    },
  )
}

// 让列表后的独立公式保留在同一项里，避免把等号识别成标题下划线。
const mindmapParser = new MarkdownIt().use(mathPlugin).disable(['lheading', 'math_block'])

function mindmapText(block: Token, formulas: string[]) {
  return (block.children ?? []).map((part, index, tokens) => {
    // a*b*c 和 x**2 + y**2 会被 Markdown 当成斜体和粗体。
    if ((part.tag === 'em' || part.tag === 'strong') && part.markup.startsWith('*')) {
      const start = part.nesting === 1 ? index : index - 2
      if (tokens[start]?.nesting === 1 && tokens[start + 2]?.nesting === -1 &&
          tokens[start]?.markup === tokens[start + 2]?.markup &&
          /[\w)]$/.test(tokens[start - 1]?.content || '') && /^[\w(]/.test(tokens[start + 3]?.content || '')) {
        return part.markup
      }
    }
    if (part.type === 'image') return ''
    if (part.tag === 'math') {
      const raw: string = part.meta.raw
      if (part.markup === '$' && (/^\$\s|\s\$$/.test(raw) || /^\d/.test(tokens[index + 1]?.content || ''))) return raw
      // MarkdownIt 已将原文中的空字符替换为 U+FFFD。把公式当作整体，防止换行和截短拆开公式。
      return `\0${formulas.push(raw) - 1}\0`
    }
    if (part.type === 'softbreak' || part.type === 'hardbreak') return '\n'
    if (part.type === 'text') return part.content.replace(/<br\s*\/?>/gi, ' ')
    return part.content
  }).join('').trim()
}

export function buildMobileMindmapTree(
  markdown: string,
  title: string,
  mode: 'concise' | 'detailed' = 'concise',
): { branches: MobileMindmapBranch[]; totalNodes: number } {
  const branches: MobileMindmapBranch[] = []
  let currentH2: MobileMindmapBranch | undefined
  let currentH3: MobileMindmapBranch | undefined
  let skipTocList = false
  let bulletCount = 0
  let seq = 0
  const brief = mode === 'concise'
  const formulas: string[] = []
  const clip = (s: string) => {
    if (!brief || s.length <= 54) return s
    const prefix = s.match(/^(?:\0\d+\0|[^\0]){0,53}/u)![0]
    return prefix.length + 1 < s.length ? prefix + '…' : s
  }

  function add(title: string, parent?: MobileMindmapBranch) {
    seq++
    const node: MobileMindmapBranch = {
      id: parent ? `mm-${seq}` : `chapter-${branches.length}`,
      title,
      level: parent ? parent.level + 1 : 2,
      color: parent?.color ?? BRANCH_COLORS[branches.length % BRANCH_COLORS.length],
      children: [],
    }
    if (title.includes('\0')) {
      node.parts = title.split(/\0(\d+)\0/).map((s, i) => i % 2 ? formulas[Number(s)] : s)
      node.title = node.parts.join('')
    }
    const siblings = parent?.children ?? branches
    siblings.push(node)
    return node
  }

  const paragraphs = new Map<MobileMindmapBranch, string[]>()
  let headers: string[] = []
  let row: string[] = []
  const source = (markdown || '').replace(/^---\r?\n(?=[\w-]+:)[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/, '')
  const blocks = mindmapParser.parse(source, {})
  const hasChapters = blocks.some(t => t.type === 'heading_open' && t.tag === 'h2')
  for (const [i, block] of blocks.entries()) {
    if (!skipTocList && (block.type === 'fence' || block.type === 'code_block')) {
      const code = block.content.trimEnd()
      if (!code) continue
      currentH2 ??= add('核心要点')
      const parent = currentH3 ?? currentH2
      if (brief && (parent.children.length || paragraphs.has(parent))) continue
      add(clip(code), parent).code = true
      continue
    }
    if (block.type === 'table_open') headers = []
    if (block.type === 'tr_open') row = []
    if (block.type === 'tr_close' && row.length) {
      const first = row.findIndex(cell => cell && cell !== '—' && cell !== '-')
      if (first < 0) continue
      currentH2 ??= add('核心要点')
      const topic = add(clip(row[first]), currentH3 ?? currentH2)
      for (let j = first + 1; j < row.length; j++) {
        const value = row[j]
        if (!value || value === '—' || value === '-') continue
        if (brief) {
          add(clip(value), topic)
          break
        }
        add(headers[j] ? `${headers[j]}：${value}` : value, topic)
      }
    }
    if (block.type !== 'inline') continue
    const tag = blocks[i - 1].tag
    const text = mindmapText(block, formulas)
    if (/^h[1-6]$/.test(tag)) {
      skipTocList = /^(目录|章节目录|内容目录|toc|tableofcontents)$/i.test(text.replace(/\s+/g, ''))
      if (tag === 'h1' || tag === 'h2') currentH2 = undefined
      if (tag === 'h1' || tag === 'h2' || tag === 'h3') currentH3 = undefined
    }
    if (skipTocList || (!text && /^h[1-6]$/.test(tag))) continue
    if (tag === 'h2' || (tag === 'h1' && !hasChapters)) {
      bulletCount = 0
      currentH2 = add(clip(text))
      continue
    }

    if (tag === 'th' || tag === 'td') {
      const cells = tag === 'th' ? headers : row
      cells.push(text)
      continue
    }
    if (!text) continue
    if (tag === 'h3') {
      bulletCount = 0
      currentH2 ??= add('核心脉络')
      currentH3 = add(clip(text), currentH2)
      continue
    }

    const listItem = tag === 'p' && blocks[i - 2]?.type === 'list_item_open'
    if (!listItem && !/^h[456]$/.test(tag)) {
      if (tag !== 'p' || /^来源链接[：:]/.test(text)) continue
      currentH2 ??= add(hasChapters ? '导言' : clip(title || '核心要点'))
      const parent = currentH3 ?? currentH2
      if (!brief) {
        add(text, parent)
      } else if (parent.children.every(child => child.code)) {
        const lines = paragraphs.get(parent) ?? []
        if (lines.length < 4) lines.push(clip(text))
        paragraphs.set(parent, lines)
      }
      continue
    }

    currentH2 ??= add('核心要点')
    if (brief && bulletCount >= 4) continue
    bulletCount++
    const lineBreak = text.indexOf('\n')
    let cleaned = lineBreak < 0 ? text : text.slice(0, lineBreak).trim()
    if (brief) {
      const colonIdx = cleaned.search(/[：:]/)
      if (colonIdx >= 3 && colonIdx <= 26 && cleaned.length > 42) {
        const head = cleaned.slice(0, colonIdx).trim()
        const tail = cleaned.slice(colonIdx + 1).split(/[。；;]/)[0].trim()
        cleaned = tail ? `${head}：${tail}` : head
      }
    }
    const item = add(clip(cleaned), currentH3 ?? currentH2)
    if (!brief && lineBreak >= 0) add(text.slice(lineBreak + 1).trim(), item)
  }

  // 精简模式下，有结构化要点时不重复插入导语。
  for (const [parent, lines] of paragraphs) {
    if (parent.children.some(child => !child.code)) continue
    for (const line of lines) add(line, parent)
  }
  return { branches, totalNodes: seq }
}

const FILLER_RE = /^(?:嗯+|啊+|呃+|额+|哎+|哎呀)[，,。.!！?？…\s]*$/

export function organizeTranscriptSegments(
  segments: Array<{ start: number; end: number; text: string }> | undefined,
): Array<{ start: number; time: string; text: string }> {
  if (!Array.isArray(segments) || !segments.length) return []
  const groups: Array<{ start: number; time: string; text: string }> = []
  let buffer: string[] = []
  let startSec = 0
  let chars = 0
  let prev: { start: number; end: number; text: string } | undefined

  const fmt = (sec: number) => {
    const s = Math.max(0, Math.floor(sec))
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
  }

  const flush = () => {
    if (!buffer.length) return
    groups.push({ start: startSec, time: fmt(startSec), text: buffer.join('') })
    buffer = []
    chars = 0
  }

  for (const seg of segments) {
    const cleaned = String(seg.text || '').trim()
    if (!cleaned || FILLER_RE.test(cleaned)) continue
    if (prev && prev.text === seg.text && prev.start === seg.start && prev.end === seg.end) continue
    prev = seg
    if (!buffer.length) startSec = Number(seg.start || 0)
    const space = /\w$/.test(buffer.at(-1) || '') && /^\w/.test(cleaned)
    buffer.push(space ? ' ' + cleaned : cleaned)

    chars += cleaned.length
    if (chars >= 160 || buffer.length >= 5) flush()
  }
  flush()
  return groups
}

export function buildMobileObsidianPayload(options: {
  title: string
  topic?: string
  platform?: string
  body: string
}): { safeName: string; fullMarkdown: string; obsidianUri: string; strippedImages: boolean } {
  const cleanTitle = String(options.title || '学习笔记')
    .replace(/[\\/:*?"<>|\x00-\x1f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 96) || '学习笔记'
  const cleanTopic = String(options.topic || '')
    .replace(/[\\/:*?"<>|\x00-\x1f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 48)
  const dateStr = new Date().toISOString().slice(0, 10)
  const tags = ['墨舟笔记']
  if (options.platform) {
    tags.push(String(options.platform).replace(/\s+/g, ''))
  }
  if (cleanTopic && cleanTopic !== '未分组' && cleanTopic !== '单条视频') {
    tags.push(cleanTopic.replace(/[\s#]+/g, '_'))
  }

  const esc = (v: string) => `"${v.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`
  const fmLines = ['---', `title: ${esc(cleanTitle)}`]
  if (cleanTopic) fmLines.push(`category: ${esc(cleanTopic)}`)
  if (options.platform) fmLines.push(`platform: ${esc(options.platform)}`)
  fmLines.push(`created: ${dateStr}`, 'tags:', ...tags.map(t => `  - ${esc(t)}`), '---')

  const strippedFrontmatter = String(options.body || '').replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n*/, '').trim()
  const fullMarkdown = `${fmLines.join('\n')}\n\n${strippedFrontmatter}\n`

  let strippedImages = false
  const uriSafeBody = strippedFrontmatter.replace(
    /!\[([^\]]*)\]\(\s*(?:data:image\/[^)]+|\/media\/[^)]+|\/remote-media\/[^)]+)\s*\)/gi,
    (_m, alt: string) => {
      strippedImages = true
      return alt ? `> [配图：${alt}]` : ''
    },
  )
  const uriMarkdown = `${fmLines.join('\n')}\n\n${uriSafeBody.slice(0, 42000)}\n`
  const vaultPath = cleanTopic ? `墨舟笔记/${cleanTopic}/${cleanTitle}` : `墨舟笔记/${cleanTitle}`
  const obsidianUri = `obsidian://new?name=${encodeURIComponent(vaultPath)}&content=${encodeURIComponent(uriMarkdown)}`

  return {
    safeName: cleanTitle,
    fullMarkdown,
    obsidianUri,
    strippedImages,
  }
}
