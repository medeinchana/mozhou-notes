import { defineStore } from 'pinia'
import { api, type ApiNote, type TaskLimits } from '@/services/api'
import { cleanNoteTitle, formatMediaDuration } from '@/utils/note'
import { platformDisplayLabel } from '@/utils/videoSource'

export type NoteTaskStatus = 'done' | 'prepared' | 'running' | 'pending' | 'failed'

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
  status: NoteTaskStatus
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

export interface LibraryFilterState {
  query: string
  status: 'all' | NoteTaskStatus | 'active'
  groupId: string | null
  page: number
  pageSize: number
}

interface LibraryState {
  taskLimits: TaskLimits
  groups: NoteGroup[]
  notes: NoteSummary[]
  collapsed: Record<string, boolean>
  filter: LibraryFilterState
  loaded: boolean
  loading: boolean
  error: string | null
}

const DEFAULT_TASK_LIMITS: TaskLimits = {
  concurrency: 3,
  default_concurrency: 3,
  visual_batch: 50,
  rewrite_batch: 500,
  group_name: 20,
}

const FETCH_PAGE_SIZE = 200
const STATUS_RANK: Record<NoteTaskStatus, number> = {
  running: 0,
  pending: 1,
  prepared: 2,
  done: 3,
  failed: 4,
}
const ZH_NUMERIC_COLLATOR = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })

const EPISODE_EXTRACTION_CHAIN: ReadonlyArray<(vid: string, raw: string, title: string) => RegExpExecArray | null> = [
  vid => /(?:^|_)p0*(\d+)$/i.exec(vid),
  (_vid, raw) => /(?:^|[\s_([【])p0*(\d+)(?=$|[\s_)\]】.-])/i.exec(raw),
  (_vid, raw) => /第\s*0*(\d+)\s*[集课讲节期篇章]/.exec(raw),
  (_vid, raw) => /(?:^|[^a-z])ep0*(\d+)(?=$|\D)/i.exec(raw),
  (_vid, raw) => /(?:^|[^a-z])no\.?\s*0*(\d+)(?=$|\D)/i.exec(raw),
  (_vid, _raw, title) => /^\s*(?:[【\[][^】\]]+[】\]]\s*)*0*(\d+)(?:\s*[.、\-:：]|\s+)/.exec(title),
]

export function canDeleteTask(note: NoteSummary): boolean {
  return note.status === 'done' || note.status === 'failed' || note.status === 'prepared'
}

function toEpochMs(iso: string | null | undefined): number {
  if (!iso) return 0
  const ms = Date.parse(iso)
  return Number.isNaN(ms) ? 0 : ms
}

function padTwo(value: number): string {
  return String(value).padStart(2, '0')
}

function formatCreatedLabel(iso: string | null): string {
  if (!iso) return ''
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return `${dt.getMonth() + 1} 月 ${dt.getDate()} 日 ${padTwo(dt.getHours())}:${padTwo(dt.getMinutes())}`
}

function formatRelativeTimestamp(iso: string | null): string {
  if (!iso) return '刚刚'
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso

  const now = new Date()
  const clock = `${padTwo(dt.getHours())}:${padTwo(dt.getMinutes())}`
  const isSameCalendarDay = (lhs: Date, rhs: Date) =>
    lhs.getFullYear() === rhs.getFullYear() &&
    lhs.getMonth() === rhs.getMonth() &&
    lhs.getDate() === rhs.getDate()

  if (isSameCalendarDay(dt, now)) return `今天 ${clock}`

  const prevDay = new Date(now)
  prevDay.setDate(now.getDate() - 1)
  if (isSameCalendarDay(dt, prevDay)) return `昨天 ${clock}`

  if (dt.getFullYear() === now.getFullYear()) {
    return `${dt.getMonth() + 1}月${dt.getDate()}日 ${clock}`
  }
  return `${dt.getFullYear()}/${dt.getMonth() + 1}/${dt.getDate()}`
}

function normalizeTaskStatus(rawStatus?: string | null): NoteTaskStatus {
  switch ((rawStatus || 'PENDING').toUpperCase()) {
    case 'SUCCESS':
      return 'done'
    case 'PREPARED':
      return 'prepared'
    case 'FAILED':
      return 'failed'
    case 'PENDING':
      return 'pending'
    default:
      return 'running'
  }
}

function mapApiNoteToSummary(item: ApiNote): NoteSummary {
  const status = normalizeTaskStatus(item.status)
  const platformName = platformDisplayLabel(item.platform)
  const createdAtTs = toEpochMs(item.created_at)
  const updatedAtTs = toEpochMs(item.updated_at) || createdAtTs
  const durationSeconds = Number(item.duration || 0)

  return {
    id: item.id,
    videoId: item.video_id || '',
    title: cleanNoteTitle(item.title, item.video_id),
    sourceTitle: item.title,
    author: platformName,
    platform: (item.platform || '').toLowerCase(),
    platformLabel: platformName,
    coverUrl: item.cover_url || null,
    duration: formatMediaDuration(durationSeconds),
    durationSeconds,
    style: `${platformName}笔记`,
    versionCount: item.version_count ?? 1,
    status,
    createdAt: formatCreatedLabel(item.created_at),
    relativeDate: formatRelativeTimestamp(item.updated_at || item.created_at),
    createdAtTs,
    updatedAtTs,
    groupId: item.group_id,
  }
}

function isLiveTask(status: NoteTaskStatus): number {
  return status === 'running' || status === 'pending' ? 0 : 1
}

export function sortNotes(notes: ReadonlyArray<NoteSummary>): NoteSummary[] {
  return [...notes].sort((lhs, rhs) => {
    const liveDiff = isLiveTask(lhs.status) - isLiveTask(rhs.status)
    if (liveDiff !== 0) return liveDiff

    const timeDiff = (rhs.updatedAtTs || rhs.createdAtTs) - (lhs.updatedAtTs || lhs.createdAtTs)
    if (timeDiff !== 0) return timeDiff

    const rankDiff = STATUS_RANK[lhs.status] - STATUS_RANK[rhs.status]
    if (rankDiff !== 0) return rankDiff

    return ZH_NUMERIC_COLLATOR.compare(lhs.title, rhs.title)
  })
}

export function extractEpisodeNumber(
  note: Pick<NoteSummary, 'videoId' | 'sourceTitle' | 'title'>,
): number | null {
  const vid = (note.videoId || '').trim()
  const combined = `${note.sourceTitle || ''} ${note.title || ''}`
  const title = note.title || ''

  for (const matcher of EPISODE_EXTRACTION_CHAIN) {
    const hit = matcher(vid, combined, title)
    if (hit?.[1]) return Number(hit[1])
  }
  return null
}

export function compareCourseSequence(lhs: NoteSummary, rhs: NoteSummary): number {
  const epL = extractEpisodeNumber(lhs)
  const epR = extractEpisodeNumber(rhs)
  if (epL !== null && epR !== null && epL !== epR) return epL - epR

  const titleCmp = ZH_NUMERIC_COLLATOR.compare(lhs.title, rhs.title)
  if (titleCmp !== 0) return titleCmp

  return (lhs.createdAtTs || 0) - (rhs.createdAtTs || 0)
}

export function sortFolderNotes(notes: ReadonlyArray<NoteSummary>): NoteSummary[] {
  return [...notes].sort((lhs, rhs) => {
    const liveDiff = isLiveTask(lhs.status) - isLiveTask(rhs.status)
    if (liveDiff !== 0) return liveDiff

    const statusDiff = STATUS_RANK[lhs.status] - STATUS_RANK[rhs.status]
    if (statusDiff !== 0) return statusDiff

    return compareCourseSequence(lhs, rhs)
  })
}

let inflightLoadTask: Promise<void> | null = null

export const useLibraryStore = defineStore('library', {
  state: (): LibraryState => ({
    taskLimits: { ...DEFAULT_TASK_LIMITS },
    groups: [],
    notes: [],
    collapsed: {},
    filter: {
      query: '',
      status: 'all',
      groupId: null,
      page: 1,
      pageSize: 20,
    },
    loaded: false,
    loading: false,
    error: null,
  }),

  getters: {
    /** O(1) 专题字典索引 */
    groupByIdMap: state => {
      const index = new Map<string, NoteGroup>()
      for (const grp of state.groups) {
        index.set(grp.id, grp)
      }
      return index
    },

    /** O(1) 笔记字典索引 */
    noteByIdMap: state => {
      const index = new Map<string, NoteSummary>()
      for (const item of state.notes) {
        index.set(item.id, item)
      }
      return index
    },

    /** 单遍分桶并完成组内自然集数排序，供各页面 O(1) 读取专题笔记 */
    groupedNoteBuckets: state => {
      const buckets = new Map<string, NoteSummary[]>()
      for (const item of state.notes) {
        if (!item.groupId) continue
        const existing = buckets.get(item.groupId)
        if (existing) existing.push(item)
        else buckets.set(item.groupId, [item])
      }
      for (const [gid, list] of buckets.entries()) {
        buckets.set(gid, sortFolderNotes(list))
      }
      return buckets
    },

    sortedGroups: state => {
      const freshestTsByGroup = new Map<string, number>()
      for (const item of state.notes) {
        if (!item.groupId) continue
        const stamp = item.updatedAtTs || item.createdAtTs
        if (stamp > (freshestTsByGroup.get(item.groupId) ?? 0)) {
          freshestTsByGroup.set(item.groupId, stamp)
        }
      }
      return [...state.groups].sort((lhs, rhs) => {
        const tsDiff = (freshestTsByGroup.get(rhs.id) ?? 0) - (freshestTsByGroup.get(lhs.id) ?? 0)
        return tsDiff !== 0 ? tsDiff : lhs.order - rhs.order
      })
    },

    sortedNotes: state => sortNotes(state.notes),

    ungrouped: state => sortNotes(state.notes.filter(item => item.groupId === null)),

    notesOfGroup(): (groupId: string) => NoteSummary[] {
      const buckets = this.groupedNoteBuckets
      return (groupId: string) => buckets.get(groupId) ?? []
    },

    groupName(): (groupId: string | null) => string {
      const index = this.groupByIdMap
      return (groupId: string | null) => (groupId ? index.get(groupId)?.name : undefined) ?? '未分组'
    },

    getNoteById(): (noteId: string) => NoteSummary | null {
      const index = this.noteByIdMap
      return (noteId: string) => index.get(noteId) ?? null
    },
  },

  actions: {
    async load(): Promise<void> {
      if (inflightLoadTask) return inflightLoadTask

      const snapshotBeforeLoad = this.notes
      this.loading = true
      this.error = null

      inflightLoadTask = (async () => {
        try {
          const [rawGroups, pageOne] = await Promise.all([
            api.listGroups(),
            api.listNotes({ page: 1, page_size: FETCH_PAGE_SIZE }),
          ])

          const allRawNotes: ApiNote[] = [...pageOne.items]
          const totalPages = Math.ceil(pageOne.total / FETCH_PAGE_SIZE)

          if (totalPages > 1) {
            const extraPageIndices = Array.from({ length: totalPages - 1 }, (_, idx) => idx + 2)
            const extraPages = await Promise.all(
              extraPageIndices.map(page => api.listNotes({ page, page_size: FETCH_PAGE_SIZE })),
            )
            for (const batch of extraPages) {
              if (batch.items.length) allRawNotes.push(...batch.items)
            }
          }

          // 若加载途中发生了本地乐观删除/移动，避免过期快照回写覆盖
          if (this.notes !== snapshotBeforeLoad) return

          if (pageOne.task_limits) {
            this.taskLimits = pageOne.task_limits
          }
          this.groups = rawGroups.map(grp => ({ id: grp.id, name: grp.name, order: grp.order }))
          this.notes = allRawNotes.map(mapApiNoteToSummary)
          this.loaded = true
        } catch (err) {
          this.error = err instanceof Error ? err.message : String(err)
        } finally {
          this.loading = false
          inflightLoadTask = null
        }
      })()

      return inflightLoadTask
    },

    async refreshBatch(): Promise<void> {
      await this.load()
    },

    setFilter(patch: Partial<LibraryFilterState>): void {
      this.filter = { ...this.filter, ...patch }
    },

    async deleteTasks(ids: string[], folders: Record<string, string[]> = {}): Promise<void> {
      const deletedGroupIds = new Set(Object.keys(folders))
      const deletedNoteIds = new Set([...ids, ...Object.values(folders).flat()])

      if (ids.length === 1 && deletedGroupIds.size === 0) {
        await api.deleteNote(ids[0])
      } else {
        const res = await api.deleteNotes(ids, folders)
        if (res.deleted !== deletedNoteIds.size) {
          throw new Error('删除数量与选择不一致，请重新核对列表。')
        }
      }

      this.notes = this.notes.filter(item => !deletedNoteIds.has(item.id))
      if (deletedGroupIds.size > 0) {
        this.groups = this.groups.filter(grp => !deletedGroupIds.has(grp.id))
      }
    },

    async createGroup(name: string) {
      const cleanName = name.trim()
      if (!cleanName) return null
      try {
        const created = await api.createGroup(cleanName)
        this.groups.push({ id: created.id, name: created.name, order: created.order })
        return created
      } catch (err) {
        this.error = err instanceof Error ? err.message : String(err)
        return null
      }
    },

    async renameGroup(id: string, name: string): Promise<boolean> {
      const cleanName = name.trim()
      if (!cleanName) return false
      try {
        const updated = await api.updateGroup(id, { name: cleanName })
        const target = this.groupByIdMap.get(id)
        if (target) target.name = updated.name
        return true
      } catch (err) {
        this.error = err instanceof Error ? err.message : String(err)
        return false
      }
    },

    async deleteGroup(id: string): Promise<boolean> {
      try {
        await api.deleteGroup(id)
        this.groups = this.groups.filter(grp => grp.id !== id)
        for (const item of this.notes) {
          if (item.groupId === id) item.groupId = null
        }
        return true
      } catch (err) {
        this.error = err instanceof Error ? err.message : String(err)
        return false
      }
    },

    toggleGroup(id: string): void {
      this.collapsed[id] = !this.collapsed[id]
    },

    async moveNote(noteId: string, groupId: string | null): Promise<void> {
      const target = this.noteByIdMap.get(noteId)
      if (!target) return
      const previousGroupId = target.groupId
      target.groupId = groupId
      try {
        await api.moveNote(noteId, groupId)
      } catch (err) {
        target.groupId = previousGroupId
        this.error = err instanceof Error ? err.message : String(err)
      }
    },

    addPendingNote(
      draft: Omit<
        NoteSummary,
        | 'status'
        | 'createdAt'
        | 'relativeDate'
        | 'createdAtTs'
        | 'updatedAtTs'
        | 'coverUrl'
        | 'durationSeconds'
        | 'platform'
        | 'versionCount'
      > & {
        coverUrl?: string | null
        durationSeconds?: number
        platform?: string
      },
    ): void {
      const stamp = Date.now()
      this.notes.unshift({
        ...draft,
        platform: draft.platform || '',
        coverUrl: draft.coverUrl ?? null,
        durationSeconds: draft.durationSeconds ?? 0,
        versionCount: 1,
        status: 'pending',
        createdAt: '刚刚',
        relativeDate: '刚刚',
        createdAtTs: stamp,
        updatedAtTs: stamp,
      })
    },
  },
})
