export type VideoPlatform =
  | 'bilibili'
  | 'douyin'
  | 'xiaohongshu'
  | 'wechat'
  | 'youtube'
  | 'kuaishou'
  | 'x'
  | 'tiktok'
  | 'hls'
  | 'direct'
  | 'generic'

export interface VideoSource {
  platform: VideoPlatform
  label: string
  url: string
  id: string
  kind: 'page' | 'hls' | 'file' | 'image'
  isImagePost?: boolean
}

const PLATFORM_LABELS: Record<string, string> = {
  bilibili: 'B 站',
  douyin: '抖音',
  xiaohongshu: '小红书',
  wechat: '公众号',
  youtube: 'YouTube',
  kuaishou: '快手',
  x: 'X / Twitter',
  tiktok: 'TikTok',
  hls: 'HLS 流',
  direct: '媒体直链',
  generic: '网页图文/视频',
  local: '本地文件',
}

export function platformDisplayLabel(platform?: string | null): string {
  if (!platform) return '视频'
  return PLATFORM_LABELS[platform.toLowerCase()] ?? platform
}

function countChar(text: string, target: string): number {
  let count = 0
  for (const ch of text) {
    if (ch === target) count += 1
  }
  return count
}

function trimTrailingPunctuation(raw: string): string {
  let out = raw.trim()
  while (out.length) {
    const last = out[out.length - 1]
    if ('.,;!?，。；！？、”」】》'.includes(last)) {
      out = out.slice(0, -1)
      continue
    }
    if (last === ')' && countChar(out, ')') > countChar(out, '(')) {
      out = out.slice(0, -1)
      continue
    }
    if (last === ']' && countChar(out, ']') > countChar(out, '[')) {
      out = out.slice(0, -1)
      continue
    }
    if (last === '）' && countChar(out, '）') > countChar(out, '（')) {
      out = out.slice(0, -1)
      continue
    }
    break
  }
  return out
}

export function extractFirstUrl(text: string): string | null {
  const match = text.match(/https?:\/\/[^\s<>"'\u3000，。；！？、”」】》]+/i)
  if (!match) return null
  const cleaned = trimTrailingPunctuation(match[0])
  return cleaned || null
}

function unwrapRedirect(url: URL): URL {
  const host = url.hostname.toLowerCase()
  let candidate: string | null = null
  if ((host === 'www.youtube.com' || host === 'youtube.com') && url.pathname === '/redirect') {
    candidate = url.searchParams.get('q')
  } else if (/^(?:www\.)?google\.[^/]+$/.test(host) && url.pathname === '/url') {
    candidate = url.searchParams.get('q') ?? url.searchParams.get('url')
  } else if (host === 'l.facebook.com' && url.pathname === '/l.php') {
    candidate = url.searchParams.get('u')
  } else if (host === 'l.instagram.com') {
    candidate = url.searchParams.get('u')
  } else if (host === 'out.reddit.com') {
    candidate = url.searchParams.get('url')
  }
  if (candidate) {
    try {
      const inner = new URL(candidate)
      if (inner.protocol === 'http:' || inner.protocol === 'https:') return inner
    } catch {
      // 保留原始链接
    }
  }
  return url
}

function stripHostPrefix(hostname: string): string {
  return hostname.toLowerCase().replace(/^(?:www\.|m\.)/, '')
}

function isHostMatch(hostname: string, domain: string): boolean {
  const host = hostname.toLowerCase()
  return host === domain || host.endsWith(`.${domain}`)
}

function safeBasename(pathname: string): string {
  const raw = pathname.split('/').filter(Boolean).pop() ?? ''
  if (!raw) return ''
  try {
    return decodeURIComponent(raw)
  } catch {
    return raw
  }
}

export function getVideoSource(text: string): VideoSource | null {
  const extracted = extractFirstUrl(text)
  if (!extracted) return null

  let url: URL
  try {
    url = new URL(extracted)
  } catch {
    return null
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
  if (!url.hostname || !url.hostname.includes('.')) return null

  url = unwrapRedirect(url)
  const hostname = url.hostname.toLowerCase()
  const host = stripHostPrefix(hostname)
  const pathname = url.pathname
  const lowerPath = pathname.toLowerCase()
  const link = url.toString()

  // HLS (.m3u8)
  if (lowerPath.endsWith('.m3u8') || /\.m3u8(?:$|[?&#])/i.test(pathname + url.search)) {
    return {
      platform: 'hls',
      label: 'HLS 流',
      url: link,
      id: safeBasename(pathname) || 'M3U8 流',
      kind: 'hls',
    }
  }

  // 媒体直链 (.mp4 / .m4a / .mp3 / .mov / .webm / .mkv / .wav / .flac / .ogg)
  if (/\.(?:mp4|m4a|mp3|mov|webm|mkv|wav|flac|ogg)$/i.test(lowerPath)) {
    return {
      platform: 'direct',
      label: '媒体直链',
      url: link,
      id: safeBasename(pathname) || '媒体文件',
      kind: 'file',
    }
  }

  // 图片直链 (.jpg / .jpeg / .png / .webp / .avif / .gif / .heic)
  if (/\.(?:jpg|jpeg|png|webp|avif|gif|heic)$/i.test(lowerPath)) {
    return {
      platform: 'direct',
      label: '图片直链',
      url: link,
      id: safeBasename(pathname) || '图片文件',
      kind: 'image',
      isImagePost: true,
    }
  }

  // B 站视频页与 App 分享短链
  if (hostname === 'b23.tv' || hostname === 'bili2233.cn') {
    return {
      platform: 'bilibili',
      label: 'B 站',
      url: link,
      id: `${hostname} 短链接`,
      kind: 'page',
    }
  }
  if (isHostMatch(hostname, 'bilibili.com')) {
    const cleanUrl = new URL(link)
    cleanUrl.pathname = cleanUrl.pathname.replace(/^\/(?:zh-Hans|zh-Hant|en|ja|th|vi)\/video\//i, '/video/')
    const id =
      cleanUrl.pathname.match(/BV[\da-z]+/i)?.[0] ??
      cleanUrl.pathname.match(/av\d+/i)?.[0] ??
      cleanUrl.pathname.match(/\/(?:ep|ss)\d+/i)?.[0]?.slice(1) ??
      'B 站视频'
    return {
      platform: 'bilibili',
      label: 'B 站',
      url: cleanUrl.toString(),
      id,
      kind: 'page',
    }
  }

  // 抖音 (douyin.com / v.douyin.com / iesdouyin.com)
  if (hostname === 'v.douyin.com' || hostname.endsWith('.v.douyin.com')) {
    return {
      platform: 'douyin',
      label: '抖音',
      url: `https://v.douyin.com${pathname}`,
      id: '分享短链接',
      kind: 'page',
    }
  }
  if (isHostMatch(hostname, 'douyin.com') || isHostMatch(hostname, 'iesdouyin.com')) {
    const noteId = pathname.match(/\/(?:share\/)?(?:note|slides)\/(\d+)/)?.[1] ?? ''
    if (/^\d+$/.test(noteId)) {
      return {
        platform: 'douyin',
        label: '抖音图文',
        url: `https://www.douyin.com/note/${noteId}`,
        id: noteId,
        kind: 'page',
        isImagePost: true,
      }
    }
    const id =
      pathname.match(/\/(?:share\/)?video\/(\d+)/)?.[1] ??
      url.searchParams.get('modal_id') ??
      ''
    return {
      platform: 'douyin',
      label: '抖音',
      url: /^\d+$/.test(id) ? `https://www.douyin.com/video/${id}` : link,
      id: id || '抖音视频',
      kind: 'page',
    }
  }

  // 微信公众号图文 (mp.weixin.qq.com)
  if (isHostMatch(hostname, 'mp.weixin.qq.com')) {
    const sn = url.searchParams.get('sn')
    const seg = pathname.split('/').filter(Boolean)[1] ?? ''
    return {
      platform: 'wechat',
      label: '公众号图文',
      url: link,
      id: sn ? `wx_${sn.slice(0, 12)}` : (seg || '微信公众号文章'),
      kind: 'page',
      isImagePost: true,
    }
  }

  // 小红书 (xiaohongshu.com / xhslink.com / rednote.com)
  if (isHostMatch(hostname, 'xhslink.com')) {
    return {
      platform: 'xiaohongshu',
      label: '小红书',
      url: link,
      id: '小红书短链',
      kind: 'page',
    }
  }
  if (isHostMatch(hostname, 'xiaohongshu.com') || isHostMatch(hostname, 'rednote.com')) {
    const noteId =
      pathname.match(/\/(?:explore|discovery\/item)\/([a-z0-9]+)/i)?.[1] ??
      pathname.match(/\/user\/profile\/[^/]+\/([a-z0-9]+)/i)?.[1] ??
      ''
    const canonical = isHostMatch(hostname, 'rednote.com')
      ? link.replace(/^https?:\/\/[^/]*rednote\.com/i, 'https://www.xiaohongshu.com')
      : link
    return {
      platform: 'xiaohongshu',
      label: '小红书',
      url: canonical,
      id: noteId || '小红书笔记',
      kind: 'page',
    }
  }

  // YouTube (youtube.com / youtu.be)
  if (isHostMatch(hostname, 'youtu.be')) {
    const id = pathname.replace(/^\/+/, '').split('/')[0] || 'YouTube 视频'
    return {
      platform: 'youtube',
      label: 'YouTube',
      url: link,
      id,
      kind: 'page',
    }
  }
  if (isHostMatch(hostname, 'youtube.com')) {
    const id =
      url.searchParams.get('v') ??
      pathname.match(/\/(?:shorts|live|embed)\/([^/?]+)/)?.[1] ??
      'YouTube 视频'
    return {
      platform: 'youtube',
      label: 'YouTube',
      url: link,
      id,
      kind: 'page',
    }
  }

  // 快手 (kuaishou.com / v.kuaishou.com / chenzhongtech.com)
  if (hostname === 'v.kuaishou.com') {
    return {
      platform: 'kuaishou',
      label: '快手',
      url: link,
      id: '快手短链',
      kind: 'page',
    }
  }
  if (isHostMatch(hostname, 'kuaishou.com') || isHostMatch(hostname, 'chenzhongtech.com')) {
    const id =
      pathname.match(/\/(?:short-video|fw\/photo)\/([^/?]+)/)?.[1] ??
      url.searchParams.get('photoId') ??
      '快手视频'
    return {
      platform: 'kuaishou',
      label: '快手',
      url: link,
      id,
      kind: 'page',
    }
  }

  // X / Twitter (x.com / twitter.com)
  if (
    isHostMatch(hostname, 'x.com') ||
    isHostMatch(hostname, 'twitter.com') ||
    isHostMatch(hostname, 'vxtwitter.com') ||
    isHostMatch(hostname, 'fxtwitter.com')
  ) {
    const articleId = pathname.match(/\/article\/(\d+)/)?.[1]
    if (articleId) {
      return {
        platform: 'x',
        label: 'X 长文',
        url: link,
        id: articleId,
        kind: 'page',
        isImagePost: true,
      }
    }
    const id = pathname.match(/\/status\/(\d+)/)?.[1] ?? '推文内容'
    return {
      platform: 'x',
      label: 'X / Twitter',
      url: link,
      id,
      kind: 'page',
    }
  }

  // TikTok
  if (isHostMatch(hostname, 'tiktok.com')) {
    const id = pathname.match(/\/video\/(\d+)/)?.[1] ?? 'TikTok 视频'
    return {
      platform: 'tiktok',
      label: 'TikTok',
      url: link,
      id,
      kind: 'page',
    }
  }

  // 兜底：任意合法 HTTP(S) 网页链接（视频或图文专栏）
  return {
    platform: 'generic',
    label: '网页链接',
    url: link,
    id: host,
    kind: 'page',
  }
}
