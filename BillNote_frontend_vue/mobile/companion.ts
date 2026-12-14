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
}

export interface RemoteNoteDetail extends RemoteNoteSummary {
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

function stripInlineMd(text: string): string {
  return text
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .trim()
}

export function buildMobileMindmapTree(
  markdown: string,
  _title: string,
  mode: 'concise' | 'detailed' = 'concise',
): { branches: MobileMindmapBranch[]; totalNodes: number } {
  const branches: MobileMindmapBranch[] = []
  let currentH2: MobileMindmapBranch | null = null
  let currentH3: MobileMindmapBranch | null = null
  let inFence = false
  let skipTocList = false
  let seq = 0
  const maxBulletsPerSection = mode === 'concise' ? 4 : 12
  const maxTextLen = mode === 'concise' ? 54 : 140

  const clip = (s: string) => (s.length > maxTextLen ? `${s.slice(0, maxTextLen - 1)}…` : s)

  for (const rawLine of String(markdown || '').split('\n')) {
    const line = rawLine.trim()
    if (line.startsWith('```')) {
      inFence = !inFence
      continue
    }
    if (inFence || !line || line.startsWith('# ') || line.startsWith('![') || line.startsWith('> 来源链接')) {
      continue
    }

    const h2 = line.match(/^##\s+(.+)$/)
    if (h2) {
      const heading = stripInlineMd(h2[1])
      if (heading === '目录' || heading.toLowerCase() === 'toc') {
        skipTocList = true
        currentH2 = null
        currentH3 = null
        continue
      }
      skipTocList = false
      const color = BRANCH_COLORS[branches.length % BRANCH_COLORS.length]
      currentH2 = {
        id: `mm-${++seq}`,
        title: clip(heading),
        level: 2,
        color,
        children: [],
      }
      branches.push(currentH2)
      currentH3 = null
      continue
    }

    if (skipTocList) continue

    const h3 = line.match(/^###\s+(.+)$/)
    if (h3) {
      if (!currentH2) {
        currentH2 = {
          id: `mm-${++seq}`,
          title: '核心脉络',
          level: 2,
          color: BRANCH_COLORS[0],
          children: [],
        }
        branches.push(currentH2)
      }
      currentH3 = {
        id: `mm-${++seq}`,
        title: clip(stripInlineMd(h3[1])),
        level: 3,
        color: currentH2.color,
        children: [],
      }
      currentH2.children.push(currentH3)
      continue
    }

    const h4 = line.match(/^####\s+(.+)$/)
    const bullet = line.match(/^(?:[-*+]|\d+\.)\s+(.+)$/)
    const leafRaw = h4 ? h4[1] : bullet ? bullet[1] : ''
    if (leafRaw) {
      let cleaned = stripInlineMd(leafRaw)
      if (!cleaned) continue
      if (mode === 'concise') {
        // 精简模式优先提炼冒号前的核心概念短语或首句主干
        const colonIdx = cleaned.search(/[：:]/)
        if (colonIdx >= 3 && colonIdx <= 26 && cleaned.length > 42) {
          const head = cleaned.slice(0, colonIdx).trim()
          const tail = cleaned.slice(colonIdx + 1).split(/[。；;]/)[0].trim()
          cleaned = tail ? `${head}：${tail}` : head
        }
      }
      if (!currentH2) {
        currentH2 = {
          id: `mm-${++seq}`,
          title: '核心要点',
          level: 2,
          color: BRANCH_COLORS[0],
          children: [],
        }
        branches.push(currentH2)
      }
      const parent = currentH3 ?? currentH2
      if (parent.children.length >= maxBulletsPerSection) continue
      parent.children.push({
        id: `mm-${++seq}`,
        title: clip(cleaned),
        level: parent.level + 1,
        color: currentH2.color,
        children: [],
      })
    }
  }

  return { branches, totalNodes: seq }
}

const FILLER_RE = /(嗯+|啊+|呃+|额+|哎+|哎呀|那个|那么|这个|就是说|然后呢|对吧|是吧|其实|反正|怎么说呢)/g

export function organizeTranscriptSegments(
  segments: Array<{ start: number; end: number; text: string }> | undefined,
): Array<{ start: number; time: string; text: string }> {
  if (!Array.isArray(segments) || !segments.length) return []
  const groups: Array<{ start: number; time: string; text: string }> = []
  let buffer: string[] = []
  let startSec = 0
  let chars = 0
  let prev = ''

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
    const cleaned = String(seg.text || '')
      .replace(FILLER_RE, '')
      .replace(/[，,]\s*[，,]+/g, '，')
      .trim()
    if (!cleaned || cleaned === prev) continue
    prev = cleaned
    if (!buffer.length) startSec = Number(seg.start || 0)
    buffer.push(cleaned)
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
