import type { CompanionPingInfo, RemoteNoteSummary } from './companion'
import type { Summary } from './notebook'

type Page = { items: RemoteNoteSummary[]; total: number }
type Folder = CompanionPingInfo['groups'][number]

export async function fetchLibrary(page: (n: number) => Promise<Page>) {
  const rows: RemoteNoteSummary[] = []
  const seen = new Set<string>()
  let total: number | undefined
  for (let n = 1; ; n++) {
    const result = await page(n)
    total ??= result.total
    for (const row of result.items) seen.add(row.id)
    rows.push(...result.items)
    if (total !== result.total || rows.length !== seen.size || rows.length > total ||
        (!result.items.length && rows.length < total)) throw new Error('笔记库发生变化，请刷新后重试')
    if (rows.length === total) return rows
  }
}

export function deletable(note: Pick<RemoteNoteSummary, 'status'>) {
  return ['SUCCESS', 'FAILED', 'PREPARED'].includes(note.status)
}

// 每台设备独立记下已处理的任务。首次只取历史目录，未完成和未保存成功的留待重试。
export function incomingNotes(rows: RemoteNoteSummary[], saved: string | null) {
  const ready = rows.filter(n => n.status === 'SUCCESS')
  let ids: string[] | undefined
  try {
    const parsed = saved && JSON.parse(saved)
    if (Array.isArray(parsed) && parsed.every(v => typeof v === 'string')) ids = parsed
  } catch { /* 目录损坏时按首次配对处理，避免下载整库 */ }
  const seen = new Set(ids ?? ready.map(n => n.id))
  return { seen, fresh: ready.filter(n => !seen.has(n.id)) }
}

export function syncAction(local: Summary, remote: RemoteNoteSummary | undefined, topic: string, workspace: string) {
  if (!workspace || local.workspace !== workspace) return 'skip'
  if (!local.remoteId) return local.pending ? 'push' : 'skip'
  if (!local.revision || !remote || remote.status !== 'SUCCESS') return 'skip'
  if (local.pending) return 'push'
  if (remote.version_count && (local.version_count || 1) !== remote.version_count) return 'pull'
  if (local.stamp !== remote.stamp || local.title !== remote.title || local.topic !== topic) return 'pull'
  return 'skip'
}

export function formatBytes(bytes: number) {
  if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(2) + ' GB'
  if (bytes < 1024) return bytes + ' B'
  if (bytes < 1024 * 1024) return Math.ceil(bytes / 1024) + ' KB'
  return (bytes / 1048576).toFixed(1) + ' MB'
}

export const imageLimits = [0, 32, 64, 128, 256]

export function pictureSize(src: string) {
  const start = src.indexOf(';base64,')
  if (start < 0 || !src.startsWith('data:image/')) return Infinity
  return Math.floor((src.length - start - 8) * 3 / 4) - (src.endsWith('==') ? 2 : src.endsWith('=') ? 1 : 0)
}

export function imageBudget(limitMB: number, occupied: number) {
  const limit = imageLimits.includes(limitMB) ? limitMB : 64
  return Math.max(0, limit * 1048576 - occupied)
}

// 锁定预览时的成员。确认后只提交这些 ID，电脑端再检查专题是否变化。
export function deletionPlan(notes: RemoteNoteSummary[], groups: Folder[], selected: Set<string>, topic = '') {
  const rows = notes.filter(n => selected.has(n.id))
  const empty = topic && !rows.length && groups.find(g => g.name === topic && g.count === 0)
  if ((!rows.length && !empty) || rows.length !== selected.size || !rows.every(deletable)) {
    throw new Error('所选任务正在处理或已变化，请刷新后重试')
  }
  const members = new Map<string, string[]>()
  const counts = new Map<string, number>()
  if (empty) members.set(empty.id, [])
  for (const note of notes) {
    const id = note.group_id
    if (!id) continue
    counts.set(id, (counts.get(id) || 0) + 1)
    if (!selected.has(note.id)) continue
    if (!members.has(id)) members.set(id, [])
    members.get(id)!.push(note.id)
  }
  const folders = groups.filter(g => members.has(g.id) && members.get(g.id)!.length === (counts.get(g.id) ?? 0)
    && (g.count == null || (counts.get(g.id) ?? 0) === g.count))
  if (topic && !folders.some(g => g.name === topic)) throw new Error('专题内容已变化，请刷新后重试')
  return {
    rows,
    folders,
    payload(removeFolders: boolean) {
      const delete_groups = Object.fromEntries(removeFolders ? folders.map(g => [g.id, members.get(g.id)!]) : [])
      const task_ids = rows.filter(n => !n.group_id || !Object.hasOwn(delete_groups, n.group_id)).map(n => n.id)
      return { task_ids, delete_groups }
    },
  }
}

const mobileTitleCollator = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })

export function formatMobileEpisodeTitle(raw?: string | null, videoId?: string | null): string {
  const trimmed = (raw || '').trim()
  if (!trimmed) return '未命名笔记'
  const episode = trimmed.match(/(?:^|\s)(p\d+)\s+(.+)$/i)
  if (episode) {
    const rest = episode[2].replace(/^[·•\-:：|\s]+/, '').trim()
    return rest ? `${episode[1].toUpperCase()} · ${rest}` : episode[1].toUpperCase()
  }
  const vidEp = /(?:^|_)p0*(\d+)$/i.exec((videoId || '').trim())
  if (vidEp && Number(vidEp[1]) >= 2) {
    const hasExplicit =
      /(?:^|[\s_([【])p0*\d+(?=$|[\s_)\]】.-])/i.test(trimmed) ||
      /第\s*0*\d+\s*[集课讲节期篇章]/.test(trimmed) ||
      /(?:^|[^a-z])ep0*\d+(?=$|\D)/i.test(trimmed)
    if (!hasExplicit) {
      return `P${String(Number(vidEp[1])).padStart(2, '0')} · ${trimmed}`
    }
  }
  return trimmed
}

export function extractMobileEpisodeNumber(note: { video_id?: string | null; title?: string | null }): number | null {
  const vidMatch = /(?:^|_)p0*(\d+)$/i.exec((note.video_id || '').trim())
  if (vidMatch) return Number(vidMatch[1])
  const title = note.title || ''
  const pMatch = /(?:^|[\s_([【])p0*(\d+)(?=$|[\s_)\]】.-])/i.exec(title)
  if (pMatch) return Number(pMatch[1])
  const cnMatch = /第\s*0*(\d+)\s*[集课讲节期篇章]/.exec(title)
  if (cnMatch) return Number(cnMatch[1])
  const epMatch = /(?:^|[^a-z])ep0*(\d+)(?=$|\D)/i.exec(title)
  if (epMatch) return Number(epMatch[1])
  const noMatch = /(?:^|[^a-z])no\.?\s*0*(\d+)(?=$|\D)/i.exec(title)
  if (noMatch) return Number(noMatch[1])
  const leadMatch = /^\s*(?:[【\[][^】\]]+[】\]]\s*)*0*(\d+)(?:\s*[.、\-:：]|\s+)/.exec(title)
  if (leadMatch) return Number(leadMatch[1])
  return null
}

function parseMobileTime(raw?: string | number | null): number {
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : 0
  if (!raw) return 0
  const ts = Date.parse(raw)
  return Number.isNaN(ts) ? 0 : ts
}

function remoteStatusRank(status?: string | null): number {
  const s = (status || '').toUpperCase()
  if (!deletable({ status: s })) return 0 // 进行中 / 排队中置顶提醒
  if (s === 'SUCCESS' || s === 'PREPARED') return 1
  return 2 // FAILED 排在已完成分集之后
}

function compareMobileCourseItems(
  a: { id: string; title?: string | null; video_id?: string | null; ts: number },
  b: { id: string; title?: string | null; video_id?: string | null; ts: number },
  grouped: boolean,
): number {
  if (grouped) {
    const epA = extractMobileEpisodeNumber(a)
    const epB = extractMobileEpisodeNumber(b)
    if (epA !== null && epB !== null && epA !== epB) return epA - epB
    if (epA !== null && epB === null) return -1
    if (epA === null && epB !== null) return 1
    const byTitle = mobileTitleCollator.compare(
      formatMobileEpisodeTitle(a.title, a.video_id),
      formatMobileEpisodeTitle(b.title, b.video_id),
    )
    if (byTitle !== 0) return byTitle
    if (a.ts !== b.ts) return a.ts - b.ts
    return a.id.localeCompare(b.id)
  }
  if (a.ts !== b.ts) return a.ts - b.ts
  const byTitle = mobileTitleCollator.compare(a.title || '', b.title || '')
  if (byTitle !== 0) return byTitle
  return a.id.localeCompare(b.id)
}

export function sortMobilePcGroups(notes: RemoteNoteSummary[], groups: Folder[]): Folder[] {
  const latestByGroup = new Map<string, number>()
  for (const n of notes) {
    if (!n.group_id) continue
    const ts = parseMobileTime(n.updated_at || n.created_at)
    if (ts > (latestByGroup.get(n.group_id) || 0)) latestByGroup.set(n.group_id, ts)
  }
  return [...groups].sort((a, b) => {
    const diff = (latestByGroup.get(b.id) || 0) - (latestByGroup.get(a.id) || 0)
    if (diff !== 0) return diff
    return (a.order ?? 0) - (b.order ?? 0)
  })
}

export function sortMobilePcLibrary(notes: RemoteNoteSummary[], groups: Folder[]): RemoteNoteSummary[] {
  const orderedGroups = sortMobilePcGroups(notes, groups)
  const groupOrder = new Map<string, number>(orderedGroups.map((g, idx) => [g.id, idx]))

  const standalone = notes
    .filter(n => !n.group_id)
    .slice()
    .sort((a, b) => {
      const aLive = deletable(a) ? 1 : 0
      const bLive = deletable(b) ? 1 : 0
      if (aLive !== bLive) return aLive - bLive
      const tsDiff = parseMobileTime(b.updated_at || b.created_at) - parseMobileTime(a.updated_at || a.created_at)
      if (tsDiff !== 0) return tsDiff
      return a.id.localeCompare(b.id)
    })

  const grouped = notes
    .filter(n => Boolean(n.group_id))
    .slice()
    .sort((a, b) => {
      const ga = groupOrder.get(a.group_id!) ?? Number.MAX_SAFE_INTEGER
      const gb = groupOrder.get(b.group_id!) ?? Number.MAX_SAFE_INTEGER
      if (ga !== gb) return ga - gb
      if (a.group_id !== b.group_id) return (a.group_id || '').localeCompare(b.group_id || '')
      const rankDiff = remoteStatusRank(a.status) - remoteStatusRank(b.status)
      if (rankDiff !== 0) return rankDiff
      return compareMobileCourseItems(
        { id: a.id, title: a.title, video_id: a.video_id, ts: parseMobileTime(a.created_at || a.updated_at) },
        { id: b.id, title: b.title, video_id: b.video_id, ts: parseMobileTime(b.created_at || b.updated_at) },
        true,
      )
    })

  return [...standalone, ...grouped]
}

export function sortMobileLocalLibrary(notes: Summary[]): Summary[] {
  const latestByTopic = new Map<string, number>()
  for (const n of notes) {
    const t = (n.topic || '').trim()
    if (!t) continue
    if (n.updated > (latestByTopic.get(t) || 0)) latestByTopic.set(t, n.updated)
  }

  const standalone = notes
    .filter(n => !(n.topic || '').trim())
    .slice()
    .sort((a, b) => b.updated - a.updated || a.id.localeCompare(b.id))

  const grouped = notes
    .filter(n => Boolean((n.topic || '').trim()))
    .slice()
    .sort((a, b) => {
      const ta = (a.topic || '').trim()
      const tb = (b.topic || '').trim()
      if (ta !== tb) {
        const diff = (latestByTopic.get(tb) || 0) - (latestByTopic.get(ta) || 0)
        if (diff !== 0) return diff
        return mobileTitleCollator.compare(ta, tb)
      }
      return compareMobileCourseItems(
        { id: a.id, title: a.title, video_id: a.video_id, ts: parseMobileTime(a.createdAt ?? a.updated) },
        { id: b.id, title: b.title, video_id: b.video_id, ts: parseMobileTime(b.createdAt ?? b.updated) },
        true,
      )
    })

  return [...standalone, ...grouped]
}

export interface EpisodeNeighbors<T> {
  items: T[]
  index: number
  prev?: T
  next?: T
}

export function remoteEpisodeContext(
  notes: RemoteNoteSummary[],
  current?: Pick<RemoteNoteSummary, 'id' | 'group_id'> | null,
): EpisodeNeighbors<RemoteNoteSummary> {
  if (!current) return { items: [], index: -1 }
  const grouped = Boolean(current.group_id)
  const items = notes
    .filter(n => n.status === 'SUCCESS' && (grouped ? n.group_id === current.group_id : !n.group_id))
    .slice()
    .sort((a, b) =>
      compareMobileCourseItems(
        { id: a.id, title: a.title, video_id: a.video_id, ts: parseMobileTime(a.created_at || a.updated_at) },
        { id: b.id, title: b.title, video_id: b.video_id, ts: parseMobileTime(b.created_at || b.updated_at) },
        grouped,
      ),
    )
  const index = items.findIndex(n => n.id === current.id)
  if (index < 0 || items.length <= 1) return { items, index }
  return {
    items,
    index,
    prev: index > 0 ? items[index - 1] : undefined,
    next: index + 1 < items.length ? items[index + 1] : undefined,
  }
}

export function localEpisodeContext(
  notes: Summary[],
  current?: Pick<Summary, 'id' | 'topic'> | null,
): EpisodeNeighbors<Summary> {
  if (!current) return { items: [], index: -1 }
  const topic = (current.topic || '').trim()
  const grouped = Boolean(topic)
  const items = notes
    .filter(n => (grouped ? (n.topic || '').trim() === topic : !(n.topic || '').trim()))
    .slice()
    .sort((a, b) =>
      compareMobileCourseItems(
        { id: a.id, title: a.title, video_id: a.video_id, ts: parseMobileTime(a.createdAt ?? a.updated) },
        { id: b.id, title: b.title, video_id: b.video_id, ts: parseMobileTime(b.createdAt ?? b.updated) },
        grouped,
      ),
    )
  const index = items.findIndex(n => n.id === current.id)
  if (index < 0 || items.length <= 1) return { items, index }
  return {
    items,
    index,
    prev: index > 0 ? items[index - 1] : undefined,
    next: index + 1 < items.length ? items[index + 1] : undefined,
  }
}

export function rewriteCandidatesForScope(
  notes: RemoteNoteSummary[],
  scopeGroupId: string,
): RemoteNoteSummary[] {
  const ready = notes.filter(n => n.status === 'SUCCESS')
  if (!scopeGroupId || scopeGroupId === 'all') {
    return ready
  }
  if (scopeGroupId === 'ungrouped') {
    return remoteEpisodeContext(ready, { id: '', group_id: null }).items
  }
  return remoteEpisodeContext(ready, { id: '', group_id: scopeGroupId }).items
}
