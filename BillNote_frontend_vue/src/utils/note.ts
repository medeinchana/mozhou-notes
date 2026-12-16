/** 把 B 站原始标题整理成适合笔记列表/文件名的短标题。 */
export function cleanNoteTitle(raw: string, videoId?: string | null): string {
  if (!raw) return '未命名笔记'
  // 合集标题的分集号和课名常在长课程名之后，需在截断前提取。
  const episode = raw.trim().match(/(?:^|\s)(p\d+)\s+(.+)$/i)
  if (episode) return `${episode[1].toUpperCase()} · ${episode[2].trim()}`
  const vidEp = /(?:^|_)p0*(\d+)$/i.exec((videoId || '').trim())
  const hasExplicitEp =
    /(?:^|[\s_([【])p0*\d+(?=$|[\s_)\]】.-])/i.test(raw) ||
    /第\s*0*\d+\s*[集课讲节期篇章]/.test(raw) ||
    /(?:^|[^a-z])ep0*\d+(?=$|\D)/i.test(raw)
  const text = raw
    // 《高等数学》 -> 高等数学
    .replace(/《([^》]+)》/g, '$1')
    // 【电子】/【宋浩老师】这类标签去掉
    .replace(/[【\[][^】\]]*[】\]]\s*/g, '')
    // 课程营销词
    .replace(/全程教学视频|教学视频|完整版|高清|1080P|4K/gi, '')
    // 去掉 p04 / P12 这类分 P 标记
    .replace(/p\d+\s*/gi, '')
    .replace(/等主讲/g, '')
    .replace(/[\\/:*?"<>|]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()

  const base = text.length > 40 ? `${text.slice(0, 40)}…` : text || '未命名笔记'
  if (vidEp && !hasExplicitEp && Number(vidEp[1]) >= 2) {
    return `P${String(Number(vidEp[1])).padStart(2, '0')} · ${base}`
  }
  return base
}
