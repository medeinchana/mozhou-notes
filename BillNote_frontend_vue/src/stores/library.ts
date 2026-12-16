import { defineStore } from 'pinia'
import { api, type ApiNote, type TaskLimits } from '@/services/api'
import { cleanNoteTitle } from '@/utils/note'
import { platformDisplayLabel } from '@/utils/videoSource'

export interface NoteSummary {
  id: string
  videoId?: string
  title: string
  sourceTitle?: string
  author: string
  platform: string
  platformLabel?: string
  coverUrl: string | null
  duration: string
  durationSeconds: number
  style: string
  versionCount: number
  status: 'done' | 'prepared' | 'running' | 'pending' | 'failed'
  createdAt: string
  relativeDate: string
  createdAtTs: number
  updatedAtTs: number
  groupId: string | null
}

export interface NoteGroup {
  id: string
  name: string
  order: number
}

export function canDeleteTask(note: NoteSummary) {
  return note.status === 'done' || note.status === 'failed' || note.status === 'prepared'
}

interface LibraryState {
  taskLimits: TaskLimits
  groups: NoteGroup[]
  notes: NoteSummary[]
  collapsed: Record<string, boolean>
  loaded: boolean
  loading: boolean
  error: string | null
}

function formatDuration(seconds: number): string {
  if (!seconds) return '--:--'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  return h > 0
    ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
    : `${m}:${String(s).padStart(2, '0')}`
}

function parseTimestamp(value: string | null | undefined): number {
  if (!value) return 0
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? 0 : parsed
}

function formatDate(value: string | null): string {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return `${date.getMonth() + 1} 月 ${date.getDate()} 日 ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

function formatRelativeDate(value: string | null): string {
  if (!value) return '刚刚'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const now = new Date()
  const sameYear = date.getFullYear() === now.getFullYear()
  const sameDay = sameYear && date.getMonth() === now.getMonth() && date.getDate() === now.getDate()
  const hhmm = `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
  if (sameDay) return `今天 ${hhmm}`
  const yesterday = new Date(now)
  yesterday.setDate(now.getDate() - 1)
  if (
    date.getFullYear() === yesterday.getFullYear() &&
    date.getMonth() === yesterday.getMonth() &&
    date.getDate() === yesterday.getDate()
  ) {
    return `昨天 ${hhmm}`
  }
  return sameYear
    ? `${date.getMonth() + 1}月${date.getDate()}日 ${hhmm}`
    : `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()}`
}

function toSummary(note: ApiNote): NoteSummary {
  const raw = (note.status || 'PENDING').toUpperCase()
  const status: NoteSummary['status'] =
    raw === 'SUCCESS'
      ? 'done'
      : raw === 'PREPARED'
        ? 'prepared'
        : raw === 'FAILED'
          ? 'failed'
          : raw === 'PENDING'
            ? 'pending'
            : 'running'
  const label = platformDisplayLabel(note.platform)
  const createdTs = parseTimestamp(note.created_at)
  const updatedTs = parseTimestamp(note.updated_at) || createdTs
  return {
    id: note.id,
    videoId: note.video_id || '',
    title: cleanNoteTitle(note.title, note.video_id),
    sourceTitle: note.title,
    author: label,
    platform: (note.platform || '').toLowerCase(),
    platformLabel: label,
    coverUrl: note.cover_url || null,
    duration: formatDuration(note.duration),
    durationSeconds: Number(note.duration || 0),
    style: `${label}笔记`,
    versionCount: note.version_count ?? 1,
    status,
    createdAt: formatDate(note.created_at),
    relativeDate: formatRelativeDate(note.updated_at || note.created_at),
    createdAtTs: createdTs,
    updatedAtTs: updatedTs,
    groupId: note.group_id,
  }
}

/**
 * 全局与单条默认排序：最新创建的视频永远排在最前面！
 * （进行中/排队中置顶提醒，其余严格按最新时间倒序，避免新视频被旧视频淹没）
 */
export function sortNotes(notes: NoteSummary[]): NoteSummary[] {
  const priority = (s: NoteSummary['status']) =>
    s === 'running' ? 0 : s === 'pending' ? 1 : s === 'prepared' ? 2 : s === 'done' ? 3 : 4
  return [...notes].sort((a, b) => {
    const aLive = a.status === 'running' || a.status === 'pending' ? 0 : 1
    const bLive = b.status === 'running' || b.status === 'pending' ? 0 : 1
    if (aLive !== bLive) return aLive - bLive
    const aTime = a.updatedAtTs || a.createdAtTs
    const bTime = b.updatedAtTs || b.createdAtTs
    if (bTime !== aTime) return bTime - aTime
    const byStatus = priority(a.status) - priority(b.status)
    if (byStatus !== 0) return byStatus
    return titleOrder.compare(a.title, b.title)
  })
}

const titleOrder = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })

/** 提取课程分集序号（优先 video_id 的 _pN -> 原始标题中的 pN / EPn / 第n集 -> 标题起始数字序号），确保跨篇章如【入门篇】9 与【强化篇】13 仍严格按集数升序。 */
export function extractEpisodeNumber(note: Pick<NoteSummary, 'videoId' | 'sourceTitle' | 'title'>): number | null {
  const vidMatch = /(?:^|_)p0*(\d+)$/i.exec((note.videoId || '').trim())
  if (vidMatch) return Number(vidMatch[1])
  const raw = `${note.sourceTitle || ''} ${note.title || ''}`
  const pMatch = /(?:^|[\s_([【])p0*(\d+)(?=$|[\s_)\]】.-])/i.exec(raw)
  if (pMatch) return Number(pMatch[1])
  const cnMatch = /第\s*0*(\d+)\s*[集课讲节期篇章]/.exec(raw)
  if (cnMatch) return Number(cnMatch[1])
  const epMatch = /(?:^|[^a-z])ep0*(\d+)(?=$|\D)/i.exec(raw)
  if (epMatch) return Number(epMatch[1])
  const noMatch = /(?:^|[^a-z])no\.?\s*0*(\d+)(?=$|\D)/i.exec(raw)
  if (noMatch) return Number(noMatch[1])
  const leadMatch = /^\s*(?:[【\[][^】\]]+[】\]]\s*)*0*(\d+)(?:\s*[.、\-:：]|\s+)/.exec(note.title || '')
  if (leadMatch) return Number(leadMatch[1])
  return null
}

export function compareCourseSequence(a: NoteSummary, b: NoteSummary): number {
  const epA = extractEpisodeNumber(a)
  const epB = extractEpisodeNumber(b)
  if (epA !== null && epB !== null && epA !== epB) return epA - epB
  const byTitle = titleOrder.compare(a.title, b.title)
  if (byTitle !== 0) return byTitle
  return (a.createdAtTs || 0) - (b.createdAtTs || 0)
}

/** 专题文件夹内排序：合集分 P 按自然序号升序，否则最新在前。 */
export function sortFolderNotes(notes: NoteSummary[]): NoteSummary[] {
  const rank: Record<NoteSummary['status'], number> = { running: 0, pending: 1, prepared: 2, done: 3, failed: 4 }
  return [...notes].sort((a, b) => {
    const aLive = a.status === 'running' || a.status === 'pending' ? 0 : 1
    const bLive = b.status === 'running' || b.status === 'pending' ? 0 : 1
    if (aLive !== bLive) return aLive - bLive
    const byStatus = rank[a.status] - rank[b.status]
    if (byStatus !== 0) return byStatus
    return compareCourseSequence(a, b)
  })
}

export const useLibraryStore = defineStore('library', {
  state: (): LibraryState => ({
    // 连接尚未更新的后端时，沿用其支持的范围。
    taskLimits: { concurrency: 3, default_concurrency: 3, visual_batch: 50, rewrite_batch: 500, group_name: 20 },
    groups: [],
    notes: [],
    collapsed: {},
    loaded: false,
    loading: false,
    error: null,
  }),

  getters: {
    /** 文件夹按内部最新笔记时间倒序（有新更新的文件夹靠前），其次按自定义 order。 */
    sortedGroups: state => {
      const latestByGroup = new Map<string, number>()
      for (const n of state.notes) {
        if (!n.groupId) continue
        const ts = n.updatedAtTs || n.createdAtTs
        if (ts > (latestByGroup.get(n.groupId) || 0)) {
          latestByGroup.set(n.groupId, ts)
        }
      }
      return [...state.groups].sort((a, b) => {
        const diff = (latestByGroup.get(b.id) || 0) - (latestByGroup.get(a.id) || 0)
        if (diff !== 0) return diff
        return a.order - b.order
      })
    },
    sortedNotes: state => sortNotes(state.notes),
    /** 单条未归入文件夹的视频：严格最新在前 */
    ungrouped: state => sortNotes(state.notes.filter(n => n.groupId === null)),
    notesOfGroup: state => {
      const grouped = new Map<string, NoteSummary[]>()
      for (const note of state.notes) {
        if (!note.groupId) continue
        const bucket = grouped.get(note.groupId)
        if (bucket) bucket.push(note)
        else grouped.set(note.groupId, [note])
      }
      for (const [id, notes] of grouped) grouped.set(id, sortFolderNotes(notes))
      return (groupId: string) => grouped.get(groupId) ?? []
    },
    groupName: state => {
      const names = new Map(state.groups.map(group => [group.id, group.name]))
      return (groupId: string | null) => names.get(groupId ?? '') ?? '未分组'
    },
  },

  actions: {
    async load() {
      if (this.loading) return
      const previousNotes = this.notes
      this.loading = true
      this.error = null
      try {
        const pageSize = 200
        const [groups, firstPage] = await Promise.all([
          api.listGroups(),
          api.listNotes({ page: 1, page_size: pageSize }),
        ])
        const items: ApiNote[] = [...firstPage.items]
        const pages = Math.ceil(firstPage.total / pageSize)
        for (let page = 2; page <= pages; page++) {
          const next = await api.listNotes({ page, page_size: pageSize })
          if (!next.items.length) break
          items.push(...next.items)
        }
        // 删除期间返回的旧轮询结果不能把任务或文件夹加回来。
        if (this.notes !== previousNotes) return
        if (firstPage.task_limits) this.taskLimits = firstPage.task_limits
        this.groups = groups.map(g => ({ id: g.id, name: g.name, order: g.order }))
        this.notes = items.map(toSummary)
        this.loaded = true
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error)
      } finally {
        this.loading = false
      }
    },

    async deleteTasks(ids: string[], folders: Record<string, string[]> = {}) {
      const groupIds = new Set(Object.keys(folders))
      const removed = new Set([...ids, ...Object.values(folders).flat()])
      if (ids.length === 1 && !groupIds.size) {
        await api.deleteNote(ids[0])
      } else {
        const result = await api.deleteNotes(ids, folders)
        if (result.deleted !== removed.size) throw new Error('删除数量与选择不一致，请重新核对列表。')
      }
      this.notes = this.notes.filter(note => !removed.has(note.id))
      if (groupIds.size) this.groups = this.groups.filter(group => !groupIds.has(group.id))
    },

    async createGroup(name: string) {
      const trimmed = name.trim()
      if (!trimmed) return null
      try {
        const group = await api.createGroup(trimmed)
        this.groups.push({ id: group.id, name: group.name, order: group.order })
        return group
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error)
        return null
      }
    },

    async renameGroup(id: string, name: string) {
      const trimmed = name.trim()
      if (!trimmed) return false
      try {
        const updated = await api.updateGroup(id, { name: trimmed })
        const group = this.groups.find(g => g.id === id)
        if (group) group.name = updated.name
        return true
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error)
        return false
      }
    },

    async deleteGroup(id: string) {
      try {
        await api.deleteGroup(id)
        this.groups = this.groups.filter(g => g.id !== id)
        this.notes.forEach(note => {
          if (note.groupId === id) note.groupId = null
        })
        return true
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error)
        return false
      }
    },

    toggleGroup(id: string) {
      this.collapsed[id] = !this.collapsed[id]
    },

    async moveNote(noteId: string, groupId: string | null) {
      const note = this.notes.find(n => n.id === noteId)
      if (!note) return
      const previous = note.groupId
      note.groupId = groupId
      try {
        await api.moveNote(noteId, groupId)
      } catch (error) {
        note.groupId = previous
        this.error = error instanceof Error ? error.message : String(error)
      }
    },

    addPendingNote(
      note: Omit<
        NoteSummary,
        'status' | 'createdAt' | 'relativeDate' | 'createdAtTs' | 'updatedAtTs' | 'coverUrl' | 'durationSeconds' | 'platform' | 'versionCount'
      > & {
        coverUrl?: string | null
        durationSeconds?: number
        platform?: string
      },
    ) {
      const now = Date.now()
      this.notes.unshift({
        ...note,
        platform: note.platform || '',
        coverUrl: note.coverUrl ?? null,
        durationSeconds: note.durationSeconds ?? 0,
        versionCount: 1,
        status: 'pending',
        createdAt: '刚刚',
        relativeDate: '刚刚',
        createdAtTs: now,
        updatedAtTs: now,
      })
    },
  },
})
