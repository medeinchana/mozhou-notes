import { strFromU8, strToU8, unzipSync, zipSync } from 'fflate'

export interface Media {
  title: string
  seconds: number
  text: string
  frames: { seconds: number; src: string }[]
  warning?: string
}
export interface TranscriptSegmentItem {
  start: number
  end: number
  text: string
}

export interface NoteVersions {
  active_version_id?: string
  versions?: { id: string; style: string; label?: string; markdown?: string }[]
}

export interface Entry extends NoteVersions {
  id: string
  video_id?: string
  createdAt?: number
  title: string
  topic: string
  updated: number
  source: string
  body: string
  media?: Media
  remoteId?: string
  workspace?: string
  revision?: string
  stamp?: string
  pending?: boolean
  pictures?: Record<string, string>
  cachedBytes?: number
  segments?: TranscriptSegmentItem[]
}
export type Summary = Omit<Entry, 'body' | 'media' | 'segments' | 'pictures' | 'versions'> & {
  excerpt: string
  contentBytes?: number
  frameBytes?: number
  version_count?: number
}

// 切换仅改变阅读内容，当前版本始终使用顶层正文，保留尚未同步的本机修改。
export function readVersion(note?: NoteVersions & { body?: string; markdown?: string; version_count?: number }, selectedId = '') {
  const active = note?.active_version_id
  const rows = note?.versions || []
  const versions = active && rows.some(v => v.id === active)
    ? rows.filter(v => v.id === active || (typeof v.markdown === 'string' && v.markdown.trim()))
    : []
  const preview = versions.find(v => v.id === selectedId && v.id !== active)
  const incomplete = Math.max(rows.length, note?.version_count || 0) > Math.max(versions.length, 1)
  return { active, versions, preview, selected: preview?.id ?? active, incomplete,
    body: preview?.markdown ?? note?.body ?? note?.markdown ?? '' }
}

export function draft(topic = ''): Entry {
  return { id: crypto.randomUUID(), title: '', topic, updated: Date.now(), source: '手记', body: '' }
}

let opened: Promise<IDBDatabase> | undefined
function database() {
  return opened ??= new Promise<IDBDatabase>((resolve, reject) => {
    const req = indexedDB.open('mozhou-phone', 1)
    req.onupgradeneeded = () => {
      req.result.createObjectStore('notes', { keyPath: 'id' })
      req.result.createObjectStore('catalog', { keyPath: 'id' })
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

export async function list(): Promise<Summary[]> {
  const db = await database()
  return new Promise((resolve, reject) => {
    const req = db.transaction('catalog').objectStore('catalog').getAll()
    req.onsuccess = () => resolve(req.result.sort((a, b) => b.updated - a.updated))
    req.onerror = () => reject(req.error)
  })
}

function imageBlob(src: string) {
  const marker = src.indexOf(';base64,')
  if (!src.startsWith('data:image/') || marker < 0) return src
  const binary = atob(src.slice(marker + 8))
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < bytes.length; i++) bytes[i] = binary.charCodeAt(i)
  return new Blob([bytes], { type: src.slice(5, marker) })
}

function imageUrl(value: string | Blob): Promise<string> {
  if (typeof value === 'string') return Promise.resolve(value)
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(new Error('无法读取本机图片'))
    reader.readAsDataURL(value)
  })
}

// 目录只含摘要。图片在 IndexedDB 内用二进制保存，仅打开单篇时还原。
export function storedEntry(entry: Entry) {
  const { body, media, segments, pictures, versions: rows, ...index } = entry
  const versions = rows?.map(v => v.id === index.active_version_id ? { ...v, markdown: '' } : v)
  const blobs = Object.fromEntries(Object.entries(pictures || {}).map(([path, src]) => [path, imageBlob(src)]))
  index.cachedBytes = Object.values(blobs).reduce((sum, b) => sum + (b instanceof Blob ? b.size : 0), 0)
  const frames = media?.frames.map(f => ({ ...f, src: imageBlob(f.src) }))
  const excerpt = body.slice(0, 360).replace(/!\[[^\]]*\]\(data:image\/[^)]*(?:\)|$)/gi, '')
    .replace(/[#*>\n]+/g, ' ').trim().slice(0, 78)
  const contentBytes = strToU8(body).length + strToU8(media?.text || '').length + strToU8(JSON.stringify(segments || [])).length
    + (versions ? strToU8(JSON.stringify(versions)).length : 0)
  const frameBytes = frames?.reduce((sum, f) => sum + (f.src instanceof Blob ? f.src.size : f.src.length), 0) || 0
  return {
    note: { ...index, body, versions, segments, pictures: blobs, media: media && { ...media, frames } },
    summary: { ...index, excerpt, contentBytes, frameBytes, version_count: versions?.length },
  }
}

export async function read(id: string): Promise<Entry> {
  const db = await database()
  const note = await new Promise<Entry>((resolve, reject) => {
    const req = db.transaction('notes').objectStore('notes').get(id)
    req.onsuccess = () => req.result ? resolve(req.result) : reject(new Error('没有找到这篇笔记'))
    req.onerror = () => reject(req.error)
  })
  for (const frame of note.media?.frames || []) frame.src = await imageUrl(frame.src)
  if (note.pictures) {
    for (const key of Object.keys(note.pictures)) note.pictures[key] = await imageUrl(note.pictures[key])
  }
  return note
}

export async function save(entries: Entry[], removeIds: string[] = [], expected?: Summary) {
  const db = await database()
  const records = entries.map(storedEntry)
  return new Promise<void>((resolve, reject) => {
    const tx = db.transaction(['notes', 'catalog'], 'readwrite')
    tx.oncomplete = () => resolve()
    tx.onabort = () => reject(tx.error || new Error('写入失败，请检查手机存储空间'))
    const notes = tx.objectStore('notes')
    const catalog = tx.objectStore('catalog')
    for (const removeId of removeIds) {
      notes.delete(removeId)
      catalog.delete(removeId)
    }
    function put() {
      for (const { note, summary } of records) {
        notes.put(note)
        catalog.put(summary)
      }
    }
    if (!expected) return put()
    const req = catalog.get(expected.id)
    req.onsuccess = () => {
      const row = req.result as Summary | undefined
      if (!row || row.updated !== expected.updated || row.revision !== expected.revision || row.pending !== expected.pending) {
        reject(new Error('本机笔记已变化，将在下次同步时重试'))
        tx.abort()
      } else put()
    }
  })
}

export async function clearPictures(ids: string[]) {
  const db = await database()
  return new Promise<void>((resolve, reject) => {
    const tx = db.transaction(['notes', 'catalog'], 'readwrite')
    tx.oncomplete = () => resolve()
    tx.onabort = () => reject(tx.error || new Error('清理失败，原笔记已保留'))
    const notes = tx.objectStore('notes')
    const catalog = tx.objectStore('catalog')
    for (const id of ids) {
      const req = catalog.get(id)
      req.onsuccess = () => {
        const row = req.result as Summary | undefined
        if (!row?.remoteId || !row.cachedBytes) return
        const item = notes.get(id)
        item.onsuccess = () => {
          if (!item.result) return
          notes.put({ ...item.result, pictures: {}, cachedBytes: 0 })
          catalog.put({ ...row, cachedBytes: 0 })
        }
      }
    }
  })
}

export function withPictures(entry: Entry, offline = false) {
  return entry.body.replace(/(!\[[^\]]*\]\(\s*)(\/(?:media|static|uploads)\/[^)\s?]+)(?:\?[^)]*)?(\s*\))/gi,
    (full, prefix, path, end) => entry.pictures?.[path] ? prefix + entry.pictures[path] + end : offline ? '*配图未离线保存*' : full)
}

export function duration(sec: number) {
  return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0')
}

// 在端侧提取分布在不同段落、包含较多重复词组的原句，保留原有顺序。
export function highlights(text: string): string[] {
  const sentences = text.split(/[\n。！？]+/).map(s => s.trim()).filter(s => s.length >= 5)
  const frequency = new Map<string, number>()
  const terms = sentences.map(line =>
    [...new Set(Array.from(line.matchAll(/(?=([\u4e00-\u9fff]{2}))/g), match => match[1]))])
  for (const words of terms) {
    for (const word of words) frequency.set(word, (frequency.get(word) || 0) + 1)
  }
  const scores = terms.map(words =>
    words.reduce((sum, w) => sum + Math.log(frequency.get(w) || 1), 0) / Math.sqrt(words.length || 1))
  const stride = Math.max(1, Math.ceil(sentences.length / 5))
  const result: string[] = []
  for (let i = 0; i < sentences.length; i += stride) {
    let best = i
    for (let j = i + 1; j < Math.min(i + stride, sentences.length); j++) {
      if (scores[j] > scores[best]) best = j
    }
    const line = sentences[best]
    result.push(line.length > 160 ? line.slice(0, 160) + '…' : line)
  }
  return Array.from(new Set(result))
}

export function mediaEntry(media: Media, topic: string): Entry {
  const lines = highlights(media.text)
  const body = lines.length ? '## 重点摘录\n\n' + lines.map(line => '- ' + line).join('\n\n') :
    media.text.trim() || '## 画面笔记\n\n已从视频提取 ' + media.frames.length + ' 张画面。'
  return { ...draft(topic), title: media.title, source: media.frames.length ? '视频' : '音频', body, media }
}

export async function importDocument(file: File, topic: string): Promise<Entry[]> {
  const limit = 24 * 1024 * 1024
  if (file.size > limit) throw new Error('单次导入最多 24 MB，请拆分文件')
  const bytes = new Uint8Array(await file.arrayBuffer())
  const zip = /\.zip$/i.test(file.name)
  const group = topic || (zip ? file.name.replace(/(-笔记)?\.zip$/i, '') : '')
  let total = 0
  const noteFile = /\.(md|txt|srt|vtt)$/i
  const files = zip ? unzipSync(bytes, { filter(info) {
    if (!noteFile.test(info.name)) return false
    total += info.originalSize
    if (total > limit) throw new Error('解压后笔记过大，请分批导入')
    return true
  } }) : { [file.name]: bytes }
  const result: Entry[] = []
  for (const [filename, data] of Object.entries(files)) {
    if (!noteFile.test(filename)) continue
    const title = filename.split('/').pop()!.replace(/\.\w+$/, '')
    const body = strFromU8(data).trim()
    const folder = filename.split('/').slice(-2, -1)[0]
    const target = folder === '未分组' ? '' : folder || group
    if (body) result.push({ ...draft(topic || target), title, body, source: '导入' })
  }
  if (!result.length) throw new Error('请选择 MD、TXT、字幕文件或含笔记的 ZIP')
  return result
}

export function markdown(entry: Entry) {
  let md = withPictures(entry)
  const media = entry.media
  if (media?.frames.length) {
    md += '\n\n## 视频画面\n\n' + media.frames.map(f => '![' + duration(f.seconds) + '](' + f.src + ')').join('\n\n')
  }
  if (media?.text) md += '\n\n## 语音转写\n\n' + media.text
  return strToU8(md)
}

export function fileName(name: string) {
  return name.replace(/[\\/:*?"<>|]/g, ' ').trim().slice(0, 64).replace(/^\.+$/, '') || '墨舟笔记'
}

export async function archive(entries: Summary[]) {
  const files: Record<string, Uint8Array> = {}
  let size = 0
  for (const entry of entries) {
    const name = fileName(entry.topic || '未分组') + '/' + fileName(entry.title)
    const key = files[name + '.md'] ? name + '-' + entry.id + '.md' : name + '.md'
    const content = markdown(await read(entry.id))
    size += content.length
    if (size > 23 * 1024 * 1024) throw new Error('笔记超过 23 MB，请在笔记库中按专题分批导出')
    files[key] = content
  }
  return zipSync(files, { level: 2 })
}
