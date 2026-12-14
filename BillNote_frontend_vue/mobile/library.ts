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
