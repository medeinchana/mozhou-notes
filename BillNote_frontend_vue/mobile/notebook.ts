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

export interface Entry {
  id: string
  title: string
  topic: string
  updated: number
  source: string
  body: string
  media?: Media
  remoteId?: string
  segments?: TranscriptSegmentItem[]
}
export type Summary = Omit<Entry, 'body' | 'media' | 'segments'> & { excerpt: string }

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

export async function read(id: string): Promise<Entry> {
  const db = await database()
  return new Promise((resolve, reject) => {
    const req = db.transaction('notes').objectStore('notes').get(id)
    req.onsuccess = () => req.result ? resolve(req.result) : reject(new Error('没有找到这篇笔记'))
    req.onerror = () => reject(req.error)
  })
}

export async function save(entries: Entry[], removeId?: string) {
  const db = await database()
  return new Promise<void>((resolve, reject) => {
    const tx = db.transaction(['notes', 'catalog'], 'readwrite')
    tx.oncomplete = () => resolve()
    tx.onabort = () => reject(tx.error || new Error('写入失败，请检查手机存储空间'))
    const notes = tx.objectStore('notes')
    const catalog = tx.objectStore('catalog')
    if (removeId) {
      notes.delete(removeId)
      catalog.delete(removeId)
    }
    for (const entry of entries) {
      const { body, media, segments, ...index } = entry
      notes.put(entry)
      const excerpt = body
        .replace(/!\[[^\]]*\]\(data:image\/[^)]+\)/gi, '')
        .slice(0, 220)
        .replace(/[#*>\n]+/g, ' ')
        .trim()
        .slice(0, 78)
      catalog.put({ ...index, excerpt })
    }
  })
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
  const files = zip ? unzipSync(bytes, { filter(info) {
    if (!/\.(md|txt)$/i.test(info.name)) return false
    total += info.originalSize
    if (total > limit) throw new Error('解压后笔记过大，请分批导入')
    return true
  } }) : { [file.name]: bytes }
  const result: Entry[] = []
  for (const [filename, data] of Object.entries(files)) {
    if (!/\.(md|txt|srt|vtt)$/i.test(filename)) continue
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
  let md = entry.body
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
