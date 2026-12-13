import { builtInPlugins, Transformer } from 'markmap-lib'
import { mathPlugin } from './math'

export interface MindmapPureNode {
  content?: string
  children?: MindmapPureNode[]
}

export type MindmapDensityMode = 'concise' | 'full'

export interface MindmapTransformOptions {
  title?: string
  mode?: MindmapDensityMode
}

const transformer = new Transformer(builtInPlugins.filter(plugin => plugin.name !== 'katex'))
transformer.md.set({ html: false })
transformer.md.use(mathPlugin)

const LIGHT_BRANCH_PALETTE = [
  '#186A52', // 翡翠墨绿
  '#B46928', // 琥珀暖棕
  '#2E5A88', // 岩蓝钴青
  '#9E473B', // 陶土朱砂
  '#1E6F6D', // 松石深青
  '#6A4B7A', // 暮紫檀灰
]

const DARK_BRANCH_PALETTE = [
  '#4EC499', // 翡翠亮绿
  '#E3A15C', // 暖金琥珀
  '#6FA8DC', // 晴空岩蓝
  '#E08272', // 珊瑚陶红
  '#52C2BD', // 薄荷松石
  '#B394CC', // 雾紫丁香
]

const CALLOUT_LABELS: Record<string, string> = {
  NOTE: '📌 要点',
  TIP: '💡 技巧',
  IMPORTANT: '🔑 关键',
  WARNING: '⚠️ 避坑',
  CAUTION: '🚨 警示',
}

/**
 * 为整棵导图生成和谐的章节主题色函数：
 * 根节点使用主品牌色，一级章节（depth=2）依次分配 6 色调色板，其下所有子节点自动继承所属章节颜色。
 */
export function createMindmapColorFn(isDark = false) {
  const palette = isDark ? DARK_BRANCH_PALETTE : LIGHT_BRANCH_PALETTE
  const rootColor = isDark ? '#4EC499' : '#186A52'
  const chapterIndexMap = new Map<string, number>()

  return (node: { state?: { path?: string; depth?: number } }): string => {
    const path = node?.state?.path || ''
    const parts = path.split('.').filter(Boolean)
    if (parts.length <= 1) return rootColor
    const chapterKey = parts[1]
    if (!chapterIndexMap.has(chapterKey)) {
      chapterIndexMap.set(chapterKey, chapterIndexMap.size)
    }
    const idx = chapterIndexMap.get(chapterKey) ?? 0
    return palette[idx % palette.length]
  }
}

export function getMindmapCustomCss(isDark = false): string {
  const text = isDark ? '#E9ECEA' : '#1A211E'
  const mutedText = isDark ? '#C5CCC8' : '#2E3834'
  const rootBg = isDark ? '#1D6B52' : '#186A52'
  const rootBorder = isDark ? 'rgba(110, 224, 180, 0.38)' : '#12533F'
  const cardBg = isDark ? '#19201E' : '#FFFFFF'
  const cardBorder = isDark ? 'rgba(255, 255, 255, 0.13)' : 'rgba(24, 34, 29, 0.12)'
  const cardShadow = isDark
    ? '0 4px 14px rgba(0, 0, 0, 0.38)'
    : '0 2px 10px rgba(18, 28, 23, 0.06)'
  const subBg = isDark ? 'rgba(255, 255, 255, 0.055)' : 'rgba(24, 106, 82, 0.055)'
  const codeBg = isDark ? 'rgba(255, 255, 255, 0.09)' : 'rgba(24, 36, 30, 0.065)'
  const codeColor = isDark ? '#8CE0C0' : '#165944'
  const circleOpenBg = isDark ? '#121615' : '#FAF9F6'
  const highlightBg = isDark ? 'rgba(78, 196, 153, 0.24)' : 'rgba(24, 106, 82, 0.14)'

  return `
.markmap {
  --markmap-text-color: ${text};
  --markmap-circle-open-bg: ${circleOpenBg};
  --markmap-code-bg: ${codeBg};
  --markmap-code-color: ${codeColor};
  --markmap-a-color: ${isDark ? '#6ED3AE' : '#186A52'};
  --markmap-a-hover-color: ${isDark ? '#95E6C8' : '#114F3D'};
  --markmap-highlight-node-bg: ${highlightBg};
  --markmap-font: 400 13.5px/1.55 "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", system-ui, sans-serif;
  font: var(--markmap-font);
  color: var(--markmap-text-color);
}
.markmap-foreign {
  overflow: visible;
  pointer-events: none;
}
.markmap-foreign a {
  pointer-events: auto;
}
.markmap-foreign > div > div {
  box-sizing: border-box;
  padding: 2px 6px 4px 4px;
}
.markmap-foreign p {
  margin: 0;
}
.markmap-foreign strong {
  font-weight: 650;
  color: ${text};
}
.markmap-foreign code {
  padding: 1.5px 5px;
  border-radius: 5px;
  font-family: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
  font-size: 0.88em;
}
.markmap-link {
  fill: none;
  stroke-linecap: round;
  opacity: ${isDark ? '0.82' : '0.78'};
}
.markmap-node > line {
  stroke-linecap: round;
  opacity: ${isDark ? '0.82' : '0.76'};
}
.markmap-node > circle {
  cursor: pointer;
  stroke-width: 2px;
  transition: stroke-width 120ms ease, filter 120ms ease;
}
.markmap-node > circle:hover {
  stroke-width: 3.5px;
  filter: drop-shadow(0 0 4px currentColor);
}
.markmap-node.markmap-fold .markmap-foreign > div > div {
  cursor: pointer;
}
.markmap-highlight rect {
  rx: 8px;
  ry: 8px;
}
/* 根节点：品牌墨绿印章卡片 */
.markmap-node[data-depth="1"] .markmap-foreign > div > div {
  padding: 9px 16px 10px;
  border-radius: 11px;
  background: ${rootBg};
  border: 1px solid ${rootBorder};
  color: #FFFFFF;
  font-family: "Noto Serif SC", "Source Han Serif SC", Georgia, serif;
  font-size: 16px;
  font-weight: 700;
  letter-spacing: -0.01em;
  line-height: 1.4;
  box-shadow: ${cardShadow};
}
.markmap-node[data-depth="1"] .markmap-foreign strong,
.markmap-node[data-depth="1"] .markmap-foreign code {
  color: #FFFFFF;
}
/* 一级章节：浮起白瓷/黑曜石卡片 */
.markmap-node[data-depth="2"] .markmap-foreign > div > div {
  padding: 6px 13px 7px;
  border-radius: 9px;
  background: ${cardBg};
  border: 1px solid ${cardBorder};
  color: ${text};
  font-size: 14.5px;
  font-weight: 650;
  line-height: 1.42;
  box-shadow: ${cardShadow};
}
/* 二级子主题：柔和胶囊 */
.markmap-node[data-depth="3"] .markmap-foreign > div > div {
  padding: 3.5px 9px 4.5px;
  border-radius: 7px;
  background: ${subBg};
  color: ${text};
  font-size: 13.5px;
  font-weight: 560;
}
/* 叶子明细节点 */
.markmap-node[data-depth="4"] .markmap-foreign > div > div,
.markmap-node[data-depth="5"] .markmap-foreign > div > div,
.markmap-node[data-depth="6"] .markmap-foreign > div > div {
  color: ${mutedText};
  font-size: 13px;
  line-height: 1.52;
}
`
}

export function createMindmapViewOptions(options?: {
  isDark?: boolean
  mode?: MindmapDensityMode
  initialExpandLevel?: number
  autoFit?: boolean
  duration?: number
}) {
  const isDark = Boolean(options?.isDark)
  const mode = options?.mode ?? 'concise'
  return {
    autoFit: options?.autoFit ?? true,
    duration: options?.duration ?? 240,
    maxWidth: mode === 'concise' ? 350 : 480,
    spacingVertical: mode === 'concise' ? 11 : 13,
    spacingHorizontal: 54,
    paddingX: 10,
    fitRatio: 0.92,
    maxInitialScale: 1.15,
    initialExpandLevel: options?.initialExpandLevel ?? -1,
    color: createMindmapColorFn(isDark),
    lineWidth: (node: { state?: { depth?: number } }) => {
      const depth = node?.state?.depth ?? 3
      if (depth <= 1) return 3
      if (depth === 2) return 2.2
      if (depth === 3) return 1.65
      return 1.3
    },
    style: () => getMindmapCustomCss(isDark),
  }
}

export const mindmapOptions = createMindmapViewOptions({ isDark: false, mode: 'concise', duration: 0 })

/**
 * 保护行内公式 $...$ 与行内代码 `...`，防止精简截断时切碎公式或代码标识符。
 */
function withProtectedSpans(text: string, fn: (safe: string) => string): string {
  const spans: string[] = []
  const masked = text.replace(/(\$\$[\s\S]+?\$\$|\$[^$\n]+\$|`[^`\n]+`)/g, match => {
    const token = `\uE000${spans.length}\uE001`
    spans.push(match)
    return token
  })
  const processed = fn(masked)
  return processed.replace(/\uE000(\d+)\uE001/g, (_, idx) => spans[Number(idx)] ?? '')
}

function stripMarkdownLinksAndImages(line: string): string {
  return line
    .replace(/!\[[^\]]*\]\([^)]+\)/g, '')
    .replace(/\[([^\]]+)\]\(#[^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g, '$1')
}

function closeUnbalancedBold(text: string): string {
  const boldMatches = text.match(/\*\*/g)
  if (!boldMatches || boldMatches.length % 2 === 0) return text
  // 若末尾刚好多出孤立的 "**"，直接去掉；否则在省略号前补齐闭合 "**"
  if (/\*\*…$/.test(text)) return text.replace(/\*\*…$/, '…')
  if (/\*\*$/.test(text)) return text.slice(0, -2)
  if (text.endsWith('…')) return `${text.slice(0, -1)}**…`
  return `${text}**`
}

function smartTruncateClause(raw: string, maxChars: number): string {
  return withProtectedSpans(raw.trim(), safe => {
    let cleaned = safe
      .replace(/（(?:例如|如|比如|详见|注：)[^）]{6,}）/g, '')
      .replace(/\((?:e\.g\.|for example)[^)]{6,}\)/gi, '')
      .trim()

    if (cleaned.length <= maxChars) return closeUnbalancedBold(cleaned)

    // 优先在自然分句标点处截断
    const breakMarks = ['；', '。', '——', '，', '、']
    for (const mark of breakMarks) {
      const pos = cleaned.indexOf(mark)
      if (pos >= 12 && pos <= maxChars) {
        return closeUnbalancedBold(cleaned.slice(0, pos).trim())
      }
    }
    return closeUnbalancedBold(`${cleaned.slice(0, maxChars).trim()}…`)
  })
}

function condenseBulletContent(content: string, mode: MindmapDensityMode): string {
  const base = stripMarkdownLinksAndImages(content).trim()
  if (!base) return ''
  if (mode === 'full') return smartTruncateClause(base, 140)

  // 匹配 "**核心概念**：解释说明" 或 "**核心概念** — 解释说明"
  const boldLead = base.match(/^(\*\*[^*]+\*\*(?:\s*[（(][^）)]{1,14}[)）])?)\s*([：:—–-]\s*)(.+)$/)
  if (boldLead) {
    const label = boldLead[1].trim()
    const rest = boldLead[3].trim()
    const plainLabelLen = label.replace(/\*/g, '').length
    const budget = plainLabelLen >= 16 ? 26 : 38
    const shortRest = smartTruncateClause(rest, budget)
    return shortRest ? `${label}：${shortRest}` : label
  }

  return smartTruncateClause(base, 48)
}

function parseTableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map(cell => stripMarkdownLinksAndImages(cell).trim())
}

function isTableSeparator(line: string): boolean {
  const cells = parseTableCells(line)
  return cells.length > 0 && cells.every(cell => /^:?-{2,}:?$/.test(cell))
}

/**
 * 将长文/图文笔记智能蒸馏为结构清晰、无冗余噪音的思维导图专用 Markdown。
 */
export function prepareMindmapMarkdown(rawMarkdown: string, options?: MindmapTransformOptions): string {
  const mode: MindmapDensityMode = options?.mode ?? 'concise'
  const fallbackTitle = (options?.title || '').trim()
  const normalized = (rawMarkdown || '').replace(/\r\n/g, '\n').trim()
  if (!normalized) {
    return `# ${fallbackTitle || '暂无内容'}`
  }

  const lines = normalized.split('\n')
  const out: string[] = []
  let hasH1 = false
  let skippingToc = false
  let inCodeFence = false
  let codeLang = ''
  let codeLines: string[] = []
  let inCallout = false
  let index = 0

  while (index < lines.length) {
    const rawLine = lines[index]
    const trimmed = rawLine.trim()

    // 1. 代码块处理
    const fenceMatch = trimmed.match(/^(`{3,}|~{3,})(.*)$/)
    if (fenceMatch) {
      if (!inCodeFence) {
        inCodeFence = true
        codeLang = (fenceMatch[2] || '').trim().split(/\s+/)[0] || ''
        codeLines = []
      } else {
        if (!skippingToc) {
          if (mode === 'full' && codeLines.length <= 8) {
            out.push(`\`\`\`${codeLang}`)
            out.push(...codeLines)
            out.push('```')
          } else {
            // 提取无语言围栏中的简短结构行（如流程图关键行），或浓缩为代码标签
            const meaningful = codeLines
              .map(l => l.replace(/^[│├└─\s|+>-]+/, '').trim())
              .filter(Boolean)
            if (!codeLang && meaningful.length > 0 && meaningful.length <= 5) {
              for (const item of meaningful) {
                out.push(`- ${condenseBulletContent(item, mode)}`)
              }
            } else if (codeLines.length > 0) {
              out.push(`- \`代码片段${codeLang ? ` · ${codeLang}` : ''}\``)
            }
          }
        }
        inCodeFence = false
        codeLang = ''
        codeLines = []
      }
      index += 1
      continue
    }
    if (inCodeFence) {
      codeLines.push(rawLine)
      index += 1
      continue
    }

    // 2. 过滤来源链接与独立配图行
    if (
      /^>?\s*来源链接[：:]/.test(trimmed) ||
      /^!\[[^\]]*\]\([^)]+\)$/.test(trimmed) ||
      /^---+/.test(trimmed)
    ) {
      index += 1
      continue
    }

    // 3. 标题识别 + 自动跳过「## 目录」冗余章节 + 过滤空横幅标题
    const headingMatch = trimmed.match(/^(#{1,5})\s+(.+?)\s*#*\s*$/)
    if (headingMatch) {
      inCallout = false
      const hashes = headingMatch[1]
      const headingText = stripMarkdownLinksAndImages(headingMatch[2]).trim()
      if (/^目录$|^table of contents$/i.test(headingText)) {
        skippingToc = true
        index += 1
        continue
      }
      skippingToc = false
      // 若当前二级/三级标题紧接着下一个同级或更高标题、中间无任何正文（常见于老笔记顶部的“## 课程介绍笔记：xxx”空横幅），直接跳过避免产生空分支
      const nextContentLine = lines.slice(index + 1).find(l => l.trim().length > 0)?.trim() || ''
      const nextHeading = nextContentLine.match(/^(#{1,5})\s+/)
      if (hashes.length >= 2 && nextHeading && nextHeading[1].length <= hashes.length) {
        index += 1
        continue
      }
      if (hashes.length === 1) hasH1 = true
      out.push(`${hashes} ${headingText}`)
      index += 1
      continue
    }

    if (skippingToc) {
      index += 1
      continue
    }

    if (!trimmed) {
      inCallout = false
      if (out.length && out[out.length - 1] !== '') out.push('')
      index += 1
      continue
    }

    // 4. Markdown 表格转结构化导图分支（告别一整块巨大 HTML 表格塞死节点）
    if (
      trimmed.startsWith('|') &&
      index + 1 < lines.length &&
      isTableSeparator(lines[index + 1])
    ) {
      const headers = parseTableCells(trimmed)
      index += 2
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        const rowLine = lines[index].trim()
        if (!isTableSeparator(rowLine)) {
          const cells = parseTableCells(rowLine)
          const headCell = (cells[0] || '').replace(/^\*\*|\*\*$/g, '').trim()
          const details = cells
            .slice(1)
            .map((val, colIdx) => {
              if (!val || val === '-' || val === '—') return ''
              const colName = (headers[colIdx + 1] || '').replace(/^\*\*|\*\*$/g, '').trim()
              return colName && cells.length > 2 ? `${colName}：${val}` : val
            })
            .filter(Boolean)
          if (headCell && details.length) {
            const joined = details.join('；')
            out.push(`- ${condenseBulletContent(`**${headCell}**：${joined}`, mode)}`)
          } else if (headCell) {
            out.push(`- **${headCell}**`)
          }
        }
        index += 1
      }
      continue
    }

    // 5. GitHub Callout 与引用块清理
    if (trimmed.startsWith('>')) {
      const quoteBody = trimmed.replace(/^>\s?/, '').trim()
      if (!quoteBody) {
        index += 1
        continue
      }
      const calloutMatch = quoteBody.match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i)
      if (calloutMatch) {
        inCallout = true
        const tag = CALLOUT_LABELS[calloutMatch[1].toUpperCase()] || '📌 提示'
        const customTitle = stripMarkdownLinksAndImages(calloutMatch[2] || '').trim()
        out.push(`- **${tag}${customTitle ? ` · ${customTitle}` : ''}**`)
        index += 1
        continue
      }
      const cleanQuote = quoteBody.replace(/^[-*+]\s+/, '').replace(/^\d+\.\s+/, '')
      const condensed = condenseBulletContent(cleanQuote, mode)
      if (condensed) {
        out.push(`${inCallout ? '  - ' : '- '}${condensed}`)
      }
      index += 1
      continue
    }

    // 6. 无序 / 有序列表项蒸馏（精简模式下自动合并老笔记的细碎嵌套短句）
    const listMatch = rawLine.match(/^(\s*)([-*+]|\d+\.)\s+(.+)$/)
    if (listMatch) {
      const rawIndentLen = listMatch[1].replace(/\t/g, '  ').length
      const indentCount = Math.min(6, Math.floor(rawIndentLen / 2) * 2)

      if (mode === 'concise' && indentCount === 0) {
        const parentRaw = stripMarkdownLinksAndImages(listMatch[3]).trim().replace(/[：:]$/, '')
        const subItems: string[] = []
        let lookahead = index + 1
        while (lookahead < lines.length) {
          const nextRaw = lines[lookahead]
          if (!nextRaw.trim()) {
            lookahead += 1
            continue
          }
          const subMatch = nextRaw.match(/^(\s+)([-*+]|\d+\.)\s+(.+)$/)
          if (!subMatch || subMatch[1].replace(/\t/g, '  ').length < 2) break
          const cleanSub = stripMarkdownLinksAndImages(subMatch[3]).trim().replace(/[。；;]+$/, '')
          if (cleanSub) subItems.push(cleanSub)
          lookahead += 1
        }

        // 若父项只是短标签（<= 22 字且不含冒号展开），把下属零散短子句浓缩合并为同一张精简卡片
        const parentPlainLen = parentRaw.replace(/\*/g, '').length
        if (subItems.length > 0 && parentPlainLen <= 22 && !/[：:]/.test(parentRaw)) {
          const boldWrapped = /^\*\*.*\*\*$/.test(parentRaw) ? parentRaw : `**${parentRaw.replace(/\*\*/g, '')}**`
          const mergedSummary = smartTruncateClause(subItems.slice(0, 2).join('；'), 38)
          out.push(`- ${boldWrapped}：${mergedSummary}`)
          index = lookahead
          continue
        }
      }

      const indent = ' '.repeat(indentCount)
      const condensed = condenseBulletContent(listMatch[3], mode)
      if (condensed) {
        out.push(`${indent}- ${condensed}`)
      }
      index += 1
      continue
    }

    // 7. 普通过渡段落：精简模式下跳过以冒号结尾的列表引导废话（如“整体分四层递进：”），保留独立核心段落
    if (mode === 'concise') {
      const nextNonEmpty = lines.slice(index + 1).find(l => l.trim().length > 0)?.trim() || ''
      const nextIsStructure = /^(#{1,5}\s|[-*+]\s|\d+\.\s|\||>)/.test(nextNonEmpty)
      if (/[：:]$/.test(trimmed) || nextIsStructure) {
        index += 1
        continue
      }
    }
    const condensedPara = condenseBulletContent(trimmed, mode)
    if (condensedPara) {
      out.push(`- ${condensedPara}`)
    }
    index += 1
  }

  const body = out.join('\n').replace(/\n{3,}/g, '\n\n').trim()
  if (!hasH1) {
    return `# ${fallbackTitle || '核心知识脉络'}\n\n${body}`
  }
  return body
}

export function countMindmapNodes(node: MindmapPureNode | null | undefined): {
  total: number
  maxDepth: number
} {
  if (!node) return { total: 0, maxDepth: 0 }
  let total = 0
  let maxDepth = 0
  const walk = (current: MindmapPureNode, depth: number) => {
    total += 1
    if (depth > maxDepth) maxDepth = depth
    for (const child of current.children || []) {
      walk(child, depth + 1)
    }
  }
  walk(node, 1)
  return { total, maxDepth }
}

export function transformMindmap(markdown: string, options?: MindmapTransformOptions) {
  const prepared = prepareMindmapMarkdown(markdown, options)
  const result = transformer.transform(prepared)
  const stats = countMindmapNodes(result.root)
  return {
    ...result,
    preparedMarkdown: prepared,
    nodeCount: stats.total,
    maxDepth: stats.maxDepth,
  }
}
