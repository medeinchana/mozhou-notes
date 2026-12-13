import MarkdownIt, { type Token } from 'markdown-it'
import { mathPlugin } from './math'
import 'katex/dist/katex.min.css'

export function slugifyHeading(raw: string): string {
  return String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/[`*_~[\]()（）【】「」『』《》<>""''"'、，,。.：:；;！!？?·•/\\|—–\-+\s]+/g, '')
}

function stripHeadingNumberPrefix(slug: string): string {
  return slug.replace(/^(?:第?[一二三四五六七八九十百千万\d]+[章节部分篇讲集点条步]?|\d+)/, '')
}

function isTocHeadingText(text: string): boolean {
  const cleaned = text.replace(/[`*_~\s]+/g, '').toLowerCase()
  return cleaned === '目录' || cleaned === '章节目录' || cleaned === '内容目录' || cleaned === 'tableofcontents' || cleaned === 'toc'
}

function headingPlugin(md: MarkdownIt) {
  md.core.ruler.after('inline', 'heading_ids_and_toc', state => {
    const tokens = state.tokens
    const scope = state.env as { headingIndex?: number }
    if (scope.headingIndex == null) scope.headingIndex = 0

    for (let i = 0; i < tokens.length; i += 1) {
      if (tokens[i].type !== 'heading_open') continue
      const inline = tokens[i + 1]
      const rawText = inline?.type === 'inline' ? inline.content.trim() : ''
      const id = `heading-${scope.headingIndex++}`
      const slug = slugifyHeading(rawText)
      tokens[i].attrSet('id', id)
      if (slug) {
        tokens[i].attrSet('data-heading-slug', slug)
      }

      // 将正文中 LLM 生成的「## 目录 + 纯锚点列表」包裹为精致的双列章节速览卡 .md-inline-toc
      if (isTocHeadingText(rawText) && tokens[i + 2]?.type === 'heading_close') {
        const listStart = i + 3
        if (tokens[listStart]?.type === 'bullet_list_open' || tokens[listStart]?.type === 'ordered_list_open') {
          let depth = 0
          let listEnd = -1
          for (let j = listStart; j < tokens.length; j += 1) {
            if (tokens[j].type === 'bullet_list_open' || tokens[j].type === 'ordered_list_open') depth += 1
            else if (tokens[j].type === 'bullet_list_close' || tokens[j].type === 'ordered_list_close') {
              depth -= 1
              if (depth === 0) {
                listEnd = j
                break
              }
            }
          }
          if (listEnd > listStart) {
            tokens[i].attrJoin('class', 'md-inline-toc-heading')
            tokens[listStart].attrJoin('class', 'md-inline-toc-list')
            const wrapOpen = new state.Token('inline_toc_open', 'nav', 1)
            wrapOpen.attrSet('class', 'md-inline-toc')
            wrapOpen.attrSet('aria-label', '章节目录速览')
            const wrapClose = new state.Token('inline_toc_close', 'nav', -1)
            tokens.splice(listEnd + 1, 0, wrapClose)
            tokens.splice(i, 0, wrapOpen)
            i = listEnd + 2
          }
        }
      }
    }
  })
}

function safeLinkPlugin(md: MarkdownIt) {
  const defaultLinkOpen =
    md.renderer.rules.link_open ??
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

  md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
    const token = tokens[idx]
    const rawHref = (token.attrGet('href') || '').trim()
    if (rawHref.startsWith('#')) {
      // 严禁直接触发浏览器 location.hash 变更（会冲掉 Vue Hash Router 的 #/notes/:id 路由导致空白页）
      const anchorTarget = rawHref.slice(1)
      token.attrSet('href', 'javascript:void(0)')
      token.attrSet('data-anchor-target', anchorTarget)
    } else if (/^https?:\/\//i.test(rawHref) || rawHref.startsWith('/uploads/') || rawHref.startsWith('/media/')) {
      token.attrSet('target', '_blank')
      token.attrSet('rel', 'noopener noreferrer')
    }
    return defaultLinkOpen(tokens, idx, options, env, self)
  }
}

function detectSourcePlatformLabel(url: string): string {
  const lower = url.toLowerCase()
  if (lower.includes('bilibili.com') || lower.includes('b23.tv')) return 'Bilibili'
  if (lower.includes('douyin.com')) return '抖音'
  if (lower.includes('xiaohongshu.com') || lower.includes('xhslink.com')) return '小红书'
  if (lower.includes('youtube.com') || lower.includes('youtu.be')) return 'YouTube'
  if (lower.includes('kuaishou.com')) return '快手'
  if (lower.startsWith('/uploads/') || lower.startsWith('/media/')) return '本地媒体'
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return '原视频'
  }
}

function summarizeSourceUrl(url: string): string {
  const bvMatch = url.match(/\/(BV[0-9A-Za-z]+)/)
  if (bvMatch) return `bilibili.com/video/${bvMatch[1]}`
  if (url.startsWith('/uploads/') || url.startsWith('/media/')) {
    const seg = decodeURIComponent(url.split('/').pop() || url)
    return seg.length > 48 ? `${seg.slice(0, 45)}…` : seg
  }
  try {
    const parsed = new URL(url)
    const host = parsed.hostname.replace(/^www\./, '')
    const cleanPath = parsed.pathname.replace(/\/+$/, '')
    const shortPath = cleanPath.length > 36 ? `${cleanPath.slice(0, 34)}…` : cleanPath
    return `${host}${shortPath}`
  } catch {
    return url.length > 52 ? `${url.slice(0, 49)}…` : url
  }
}

function sourceLinkBarPlugin(md: MarkdownIt) {
  md.core.ruler.after('inline', 'source_link_bar', state => {
    const tokens = state.tokens
    for (let i = 0; i < Math.min(tokens.length - 4, 12); i += 1) {
      if (
        tokens[i].type !== 'blockquote_open' ||
        tokens[i + 1]?.type !== 'paragraph_open' ||
        tokens[i + 2]?.type !== 'inline' ||
        tokens[i + 3]?.type !== 'paragraph_close' ||
        tokens[i + 4]?.type !== 'blockquote_close'
      ) {
        continue
      }
      const rawText = tokens[i + 2].content.trim()
      const m = rawText.match(/^来源链接\s*[:：]\s*(\S+)\s*$/)
      if (!m) continue
      const rawUrl = m[1].trim()
      if (!/^https?:\/\//i.test(rawUrl) && !rawUrl.startsWith('/uploads/') && !rawUrl.startsWith('/media/')) {
        continue
      }
      const tok = new state.Token('source_link_bar', '', 0)
      tok.meta = { url: rawUrl }
      tokens.splice(i, 5, tok)
      break
    }
  })

  md.renderer.rules.source_link_bar = (tokens, idx) => {
    const url = String((tokens[idx].meta as { url?: string } | undefined)?.url || '')
    const escapedUrl = md.utils.escapeHtml(url)
    const platform = md.utils.escapeHtml(detectSourcePlatformLabel(url))
    const summary = md.utils.escapeHtml(summarizeSourceUrl(url))
    return (
      `<div class="md-source-bar" role="region" aria-label="原视频来源">` +
      `<div class="md-source-meta">` +
      `<span class="md-source-tag">${platform}</span>` +
      `<span class="md-source-label">来源</span>` +
      `<a href="${escapedUrl}" target="_blank" rel="noopener noreferrer" class="md-source-url" title="${escapedUrl}">${summary}</a>` +
      `</div>` +
      `<div class="md-source-actions">` +
      `<button type="button" class="md-source-btn" data-source-copy="${escapedUrl}">复制链接</button>` +
      `<a href="${escapedUrl}" target="_blank" rel="noopener noreferrer" class="md-source-btn is-primary">打开原视频 ↗</a>` +
      `</div>` +
      `</div>\n`
    )
  }
}

function codeBlockPlugin(md: MarkdownIt) {
  const defaultFence =
    md.renderer.rules.fence ??
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

  md.renderer.rules.fence = (tokens, idx, options, env, self) => {
    const token = tokens[idx]
    const info = token.info ? md.utils.unescapeAll(token.info).trim() : ''
    const langRaw = info ? info.split(/\s+/g)[0] : ''
    const langLabel = langRaw ? md.utils.escapeHtml(langRaw) : 'code'
    const rendered = defaultFence(tokens, idx, options, env, self)
    return (
      `<div class="md-code-block">` +
      `<div class="md-code-header">` +
      `<span class="md-code-lang">${langLabel}</span>` +
      `<button type="button" class="md-code-copy" data-code-copy aria-label="复制代码">复制</button>` +
      `</div>` +
      `${rendered}` +
      `</div>`
    )
  }
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fallback to execCommand below
  }
  try {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    const ok = document.execCommand('copy')
    textarea.remove()
    return ok
  } catch {
    return false
  }
}

export async function handleArticleCodeCopy(event: MouseEvent): Promise<boolean> {
  const target = event.target as HTMLElement | null
  const sourceBtn = target?.closest<HTMLButtonElement>('button[data-source-copy]')
  if (sourceBtn) {
    const url = sourceBtn.getAttribute('data-source-copy') || ''
    if (!url) return false
    const ok = await copyTextToClipboard(url)
    if (!ok) return false
    const label = sourceBtn.querySelector('span') ?? sourceBtn
    label.textContent = '已复制'
    sourceBtn.dataset.copied = 'true'
    window.setTimeout(() => {
      label.textContent = '复制链接'
      delete sourceBtn.dataset.copied
    }, 2000)
    return true
  }

  const anchor = target?.closest<HTMLAnchorElement>('a[data-anchor-target], a[href^="#"]')
  if (anchor) {
    event.preventDefault()
    const rawAttr = anchor.getAttribute('data-anchor-target')
    const rawHref = anchor.getAttribute('href') || ''
    const rawTarget = rawAttr != null ? rawAttr : rawHref.replace(/^#/, '')
    scrollToArticleAnchor(rawTarget, anchor.closest('.article-body') as HTMLElement | null)
    return true
  }

  const button = target?.closest<HTMLButtonElement>('button[data-code-copy]')
  if (!button) return false
  const block = button.closest('.md-code-block')
  const codeText = block?.querySelector('pre code')?.textContent ?? ''
  if (!codeText) return false
  const ok = await copyTextToClipboard(codeText)
  if (!ok) return false
  button.textContent = '已复制'
  button.dataset.copied = 'true'
  window.setTimeout(() => {
    button.textContent = '复制'
    delete button.dataset.copied
  }, 2000)
  return true
}

export function scrollHeadingElementIntoView(el: HTMLElement): void {
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  // 由标题上的 scroll-margin-top 为吸顶栏留出空间，不在用户继续滚动后重新定位。
  el.scrollIntoView({ behavior: reduceMotion ? 'instant' : 'smooth', block: 'start' })
  el.classList.add('md-heading-flash')
  window.setTimeout(() => el.classList.remove('md-heading-flash'), 1800)
}

function decodeArticleAnchor(rawTarget: string): string {
  try {
    return decodeURIComponent(rawTarget).trim()
  } catch {
    return rawTarget.trim()
  }
}

export function scrollToArticleAnchor(rawTarget: string, container?: HTMLElement | null): string | null {
  const decoded = decodeArticleAnchor(rawTarget)
  if (!decoded) return null

  const root: ParentNode = container ?? document
  const headings = Array.from(root.querySelectorAll<HTMLElement>('h1[id], h2[id], h3[id], h4[id], h5[id], h6[id]'))
  if (!headings.length) return null

  const targetSlug = slugifyHeading(decoded)
  const targetStripped = stripHeadingNumberPrefix(targetSlug)

  const matched: HTMLElement | undefined =
    headings.find(el => el.id === decoded) ||
    (targetSlug ? headings.find(el => el.dataset.headingSlug === targetSlug) : undefined) ||
    (targetStripped
      ? headings.find(el => stripHeadingNumberPrefix(el.dataset.headingSlug || '') === targetStripped)
      : undefined) ||
    (targetSlug
      ? headings.find(el => {
          const s = el.dataset.headingSlug || slugifyHeading(el.textContent || '')
          return Boolean(s && (s.includes(targetSlug) || targetSlug.includes(s)))
        })
      : undefined)

  if (!matched) return null
  scrollHeadingElementIntoView(matched)
  return matched.id || null
}

export interface ReadingHeading {
  id: string
  level: number
  text: string
}

function headingText(inline: Token): string {
  return (inline.children ?? []).map(child => {
    if (child.type === 'image') return headingText(child)
    if (child.type === 'softbreak' || child.type === 'hardbreak') return ' '
    return child.content
  }).join('').trim()
}

// 只折叠文首可由侧栏完整替代的目录。混合列表、外链、失效锚点或正文中的目录原样保留。
function removeRedundantToc(tokens: Token[], ids: Set<string>, slugs: Set<string>) {
  let start = 0
  if (tokens[start]?.type === 'source_link_bar') start++
  if (tokens[start]?.type === 'heading_open' && tokens[start].tag === 'h1') start += 3
  if (tokens[start]?.type === 'source_link_bar') start++
  if (tokens[start]?.type !== 'inline_toc_open') return
  const end = tokens.findIndex(token => token.type === 'inline_toc_close')
  if (end < 0) return

  // 跳过 nav 和包在其中的 heading_open、inline、heading_close。
  let links = 0
  for (const token of tokens.slice(start + 4, end)) {
    if (['ul', 'ol', 'li', 'p'].includes(token.tag)) continue
    if (token.type !== 'inline') return
    const parts = token.children ?? []
    if (parts[0]?.type !== 'link_open' || parts.at(-1)?.type !== 'link_close') return
    if (parts.slice(1, -1).some(part => part.type === 'link_close' || part.type === 'image')) return
    const href = parts[0].attrGet('href')
    if (!href?.startsWith('#')) return
    const target = decodeArticleAnchor(href.slice(1))
    if (!ids.has(target) && !slugs.has(slugifyHeading(target))) return
    links++
  }
  if (links) tokens.splice(start, end - start + 1)
}

export function renderReadingArticle(md: MarkdownIt, source: string) {
  const env = {}
  const tokens = md.parse(source, env)
  const headings: ReadingHeading[] = []
  const slugs = new Set<string>()
  // 目录与正文共用解析器分配的 ID，跳过深层标题时不重新编号。
  for (const [index, token] of tokens.entries()) {
    if (token.type !== 'heading_open') continue
    const id = token.attrGet('id')
    const level = Number(token.tag.slice(1))
    if (!id || level > 3) continue
    const text = headingText(tokens[index + 1])
    if (!text || isTocHeadingText(text)) continue
    headings.push({ id, level, text })
    const slug = token.attrGet('data-heading-slug')
    if (slug) slugs.add(slug)
  }
  removeRedundantToc(tokens, new Set(headings.map(h => h.id)), slugs)
  // 阅读页把文首来源合并到作者信息中，保留正文中间的引用。
  const sourceUrl: string | undefined = tokens[0]?.type === 'source_link_bar' ? tokens.shift()?.meta.url : undefined
  return { html: md.renderer.render(tokens, md.options, env), headings, sourceUrl }
}

function figureImagePlugin(md: MarkdownIt) {
  const defaultImage =
    md.renderer.rules.image ??
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

  md.renderer.rules.image = (tokens, idx, options, env, self) => {
    const token = tokens[idx]
    if (!token.attrGet('loading')) {
      token.attrSet('loading', 'lazy')
    }
    token.attrSet('data-lightbox-img', '')
    return defaultImage(tokens, idx, options, env, self)
  }

  md.core.ruler.after('inline', 'figure_image', state => {
    const tokens = state.tokens
    for (let i = 0; i < tokens.length - 2; i += 1) {
      const open = tokens[i]
      const inline = tokens[i + 1]
      const close = tokens[i + 2]
      if (
        open.type !== 'paragraph_open' ||
        open.hidden ||
        inline.type !== 'inline' ||
        close.type !== 'paragraph_close'
      ) {
        continue
      }
      const children = (inline.children ?? []).filter(
        child => !(child.type === 'text' && !child.content.trim()),
      )
      if (children.length !== 1 || children[0].type !== 'image') continue

      const imageToken = children[0]
      open.type = 'figure_open'
      open.tag = 'figure'
      open.attrJoin('class', 'md-figure')
      inline.children = [imageToken]

      close.type = 'figure_close'
      close.tag = 'figure'
      close.meta = { ...(close.meta || {}), imageToken }
    }
  })

  md.renderer.rules.figure_close = (tokens, idx, options, env, self) => {
    const imageToken = (tokens[idx].meta as { imageToken?: Token } | undefined)?.imageToken
    const rawCaption = imageToken?.children?.length
      ? self.renderInlineAsText(imageToken.children, options, env).trim()
      : (imageToken?.content || '').trim()
    const src = imageToken?.attrGet('src') || ''

    // 提取图注末尾（mm:ss）或原帧文件名 kf-xxxx-000132158.jpg 中的精确时间戳角标
    let tsBadge = ''
    let cleanCaption = rawCaption
    const capTsMatch = rawCaption.match(/[（(]\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*[)）]\s*$/)
    if (capTsMatch) {
      tsBadge = capTsMatch[1]
      cleanCaption = rawCaption.slice(0, capTsMatch.index).trim() || rawCaption
    } else {
      const fileMsMatch = src.match(/kf-\d+-(\d{6,9})\.(?:jpg|jpeg|png|webp)/i)
      if (fileMsMatch) {
        const totalSec = Math.round(Number(fileMsMatch[1]) / 1000)
        const mm = String(Math.floor(totalSec / 60)).padStart(2, '0')
        const ss = String(totalSec % 60).padStart(2, '0')
        tsBadge = `${mm}:${ss}`
      }
    }

    const badgeHtml = tsBadge ? `<span class="md-figure-ts">${md.utils.escapeHtml(tsBadge)}</span>` : ''
    if (cleanCaption) {
      return `${badgeHtml}<figcaption>${md.utils.escapeHtml(cleanCaption)}</figcaption></figure>\n`
    }
    return `${badgeHtml}</figure>\n`
  }
}

const CALLOUT_LABELS: Record<string, { kind: 'warning' | 'tip' | 'note'; label: string }> = {
  WARNING: { kind: 'warning', label: '避坑提醒' },
  CAUTION: { kind: 'warning', label: '重要警示' },
  TIP: { kind: 'tip', label: '实操建议' },
  NOTE: { kind: 'note', label: '补充说明' },
  IMPORTANT: { kind: 'note', label: '核心要点' },
}

function calloutPlugin(md: MarkdownIt) {
  md.core.ruler.after('inline', 'github_callout', state => {
    const tokens = state.tokens
    for (let i = 0; i < tokens.length - 2; i += 1) {
      if (tokens[i].type !== 'blockquote_open') continue
      if (tokens[i + 1].type !== 'paragraph_open' || tokens[i + 2].type !== 'inline') continue
      const inline = tokens[i + 2]
      const children = inline.children
      if (!children || !children.length || children[0].type !== 'text') continue
      const match = children[0].content.match(/^\[!(WARNING|CAUTION|TIP|NOTE|IMPORTANT)\]\s*/i)
      if (!match) continue
      const meta = CALLOUT_LABELS[match[1].toUpperCase()]
      if (!meta) continue

      tokens[i].attrJoin('class', `md-callout md-callout-${meta.kind}`)
      const rest = children[0].content.slice(match[0].length)
      if (rest) {
        children[0].content = rest
      } else {
        children.shift()
        const nextType: string | undefined = children[0]?.type
        if (nextType === 'softbreak' || nextType === 'hardbreak') {
          children.shift()
        }
      }

      const labelOpen = new state.Token('callout_label_open', 'div', 1)
      labelOpen.attrSet('class', 'md-callout-label')
      const labelText = new state.Token('text', '', 0)
      labelText.content = meta.label
      const labelClose = new state.Token('callout_label_close', 'div', -1)
      tokens.splice(i + 1, 0, labelOpen, labelText, labelClose)
    }
  })
}

function tableWrapPlugin(md: MarkdownIt) {
  const defaultOpen =
    md.renderer.rules.table_open ??
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))
  const defaultClose =
    md.renderer.rules.table_close ??
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

  md.renderer.rules.table_open = (tokens, idx, options, env, self) =>
    `<div class="md-table-wrap">${defaultOpen(tokens, idx, options, env, self)}`
  md.renderer.rules.table_close = (tokens, idx, options, env, self) =>
    `${defaultClose(tokens, idx, options, env, self)}</div>`
}

export function createMarkdownRenderer(): MarkdownIt {
  const md = new MarkdownIt({ html: false, linkify: true })
  // 汉字与引号相邻时也允许 ** 开闭，仍由 markdown-it 配对，避开代码和转义文本。
  md.inline.ruler.before('emphasis', 'cjk_strong', (state, silent) => {
    const { src, pos } = state
    if (silent || !src.startsWith('**', pos)) return false
    const open = /\p{Script=Han}/u.test(src[pos - 1]) && /[“‘「『《【（]/.test(src[pos + 2])
    const close = /[”’」』》】）]/.test(src[pos - 1]) && /\p{Script=Han}/u.test(src[pos + 2])
    if (!open && !close) return false
    for (let i = 0; i < 2; i++) {
      state.push('text', '', 0).content = '*'
      // “词**（注）” 中的星号仍可能关闭前面的强调。
      state.delimiters.push({ marker: 42, length: 2, token: state.tokens.length - 1, end: -1, open: true, close: true })
    }
    state.pos += 2
    return true
  })
  md.use(mathPlugin)
  md.use(headingPlugin)
  md.use(safeLinkPlugin)
  md.use(sourceLinkBarPlugin)
  md.use(codeBlockPlugin)
  md.use(figureImagePlugin)
  md.use(calloutPlugin)
  md.use(tableWrapPlugin)
  return md
}
