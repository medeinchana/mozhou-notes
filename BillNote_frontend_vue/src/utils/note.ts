export interface TranscriptSegmentLike {
  start: number
  end: number
  text: string
}

export interface TranscriptParagraph {
  start: number
  end: number
  text: string
}

const LEADING_PART_RE = /(?:^|\s)(p\d+)\s+(.+)$/i
const VIDEO_ID_PART_RE = /(?:^|_)p0*(\d+)$/i
const EXPLICIT_EPISODE_PATTERNS = [
  /(?:^|[\s_([【])p0*\d+(?=$|[\s_)\]】.-])/i,
  /第\s*0*\d+\s*[集课讲节期篇章]/,
  /(?:^|[^a-z])ep0*\d+(?=$|\D)/i,
]
const MARKETING_NOISE_RE = /全程教学视频|教学视频|完整版|高清|1080P|4K/gi
const SPOKEN_FILLER_RE =
  /(嗯+|啊+|呃+|额+|哎+|哎呀|那个|那么|这个|就是说|然后呢|对吧|是吧|这个这个|就是就是|其实|反正|怎么说呢|你知道吧)/g
const UNSAFE_FILENAME_RE = /[\\/:*?"<>|]/g

function hasExplicitEpisodeMarker(title: string): boolean {
  return EXPLICIT_EPISODE_PATTERNS.some(pattern => pattern.test(title))
}

/**
 * 规整视频/课程原始标题，剔除营销词、方括号前缀与非法文件名字符，并保留分 P 序号。
 */
export function cleanNoteTitle(raw: string, videoId?: string | null): string {
  const source = (raw || '').trim()
  if (!source) return '未命名笔记'

  const directPart = source.match(LEADING_PART_RE)
  if (directPart) {
    return `${directPart[1].toUpperCase()} · ${directPart[2].trim()}`
  }

  const normalized = source
    .replace(/《([^》]+)》/g, '$1')
    .replace(/[【\[][^】\]]*[】\]]\s*/g, '')
    .replace(MARKETING_NOISE_RE, '')
    .replace(/p\d+\s*/gi, '')
    .replace(/等主讲/g, '')
    .replace(UNSAFE_FILENAME_RE, ' ')
    .replace(/\s+/g, ' ')
    .trim()

  const truncated =
    normalized.length > 40 ? `${normalized.slice(0, 40)}…` : normalized || '未命名笔记'

  const idMatch = VIDEO_ID_PART_RE.exec((videoId || '').trim())
  if (idMatch && !hasExplicitEpisodeMarker(source)) {
    const partNo = Number(idMatch[1])
    if (partNo >= 2) {
      return `P${String(partNo).padStart(2, '0')} · ${truncated}`
    }
  }
  return truncated
}

export function formatMediaDuration(seconds: number): string {
  const total = Math.max(0, Math.floor(Number(seconds) || 0))
  if (!total) return '--:--'
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  const mm = String(minutes).padStart(2, '0')
  const ss = String(secs).padStart(2, '0')
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`
}

export function formatClockOffset(seconds = 0): string {
  const total = Math.max(0, Math.floor(Number(seconds) || 0))
  const minutes = Math.floor(total / 60)
  const secs = total % 60
  return `${minutes}:${String(secs).padStart(2, '0')}`
}

export function formatIsoDate(value: string | null | undefined): string {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  const yyyy = parsed.getFullYear()
  const mm = String(parsed.getMonth() + 1).padStart(2, '0')
  const dd = String(parsed.getDate()).padStart(2, '0')
  return `${yyyy}-${mm}-${dd}`
}

export function stripSpokenFillers(raw: string): string {
  return (raw || '')
    .replace(SPOKEN_FILLER_RE, '')
    .replace(/[，,]\s*[，,]+/g, '，')
    .replace(/^[，。！？、；：\s]+/, '')
    .replace(/[ \t]{2,}/g, ' ')
    .trim()
}

export function groupTranscriptParagraphs(
  segments: ReadonlyArray<TranscriptSegmentLike>,
  preserveRawItems = false,
): TranscriptParagraph[] {
  if (preserveRawItems) {
    const items: TranscriptParagraph[] = []
    for (const seg of segments) {
      const text = (seg.text || '').trim()
      if (text) items.push({ start: seg.start, end: seg.end, text })
    }
    return items
  }

  const paragraphs: TranscriptParagraph[] = []
  let chunk: string[] = []
  let chunkStart = 0
  let chunkEnd = 0
  let charTotal = 0
  let prevSentence = ''

  const commitChunk = () => {
    if (!chunk.length) return
    paragraphs.push({ start: chunkStart, end: chunkEnd, text: chunk.join('') })
    chunk = []
    charTotal = 0
  }

  for (const seg of segments) {
    const cleaned = stripSpokenFillers(seg.text)
    if (!cleaned || cleaned === prevSentence) continue
    prevSentence = cleaned
    if (!chunk.length) chunkStart = seg.start
    chunk.push(cleaned)
    chunkEnd = seg.end
    charTotal += cleaned.length
    if (charTotal >= 180 || chunk.length >= 5) {
      commitChunk()
    }
  }
  commitChunk()
  return paragraphs
}

export function sanitizeExportFilename(raw: string, fallback = '学习笔记'): string {
  return (raw || '').replace(UNSAFE_FILENAME_RE, '_').trim() || fallback
}

export function triggerBlobDownload(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = objectUrl
  anchor.download = filename
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
}

export function resolveOriginalSourceUrl(params: {
  rawSourceUrl?: string | null
  videoId?: string | null
  platform?: string | null
  isImagePost?: boolean
}): string | 'local-media' | null {
  const direct = params.rawSourceUrl?.trim() || ''
  if (direct && /^https?:\/\//i.test(direct)) return direct

  const rawId = params.videoId?.trim() || ''
  const platform = (params.platform || '').toLowerCase()
  if (rawId.startsWith('/uploads/') || rawId.startsWith('/media/')) return rawId
  if (platform === 'local') return 'local-media'
  if (!rawId) return null
  if (/^https?:\/\//i.test(rawId)) return rawId

  const primaryId = rawId.split('_')[0]
  switch (platform) {
    case 'douyin':
      return `https://www.douyin.com/${params.isImagePost ? 'note' : 'video'}/${primaryId}`
    case 'xiaohongshu':
      return `https://www.xiaohongshu.com/explore/${primaryId}`
    case 'youtube':
      return `https://www.youtube.com/watch?v=${primaryId}`
    case 'kuaishou':
      return `https://www.kuaishou.com/short-video/${primaryId}`
    case 'bilibili':
      return `https://www.bilibili.com/video/${primaryId}`
    default:
      return null
  }
}
