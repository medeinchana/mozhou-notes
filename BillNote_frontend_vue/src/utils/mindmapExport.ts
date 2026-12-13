import { Markmap } from 'markmap-view'
import katexStyles from 'katex/dist/katex.min.css?inline'
import {
  createMindmapViewOptions,
  getMindmapCustomCss,
  transformMindmap,
  type MindmapTransformOptions,
} from './mindmap'

export interface MindmapExportOptions extends MindmapTransformOptions {
  isDark?: boolean
}

const extraMathStyles = `
.markmap-foreign p { margin: 0; }
.katex { font-size: 1.06em; }
.katex-display { margin: .45em 0; padding: .2em 0; overflow: visible; }
`

async function embeddedMathStyles(): Promise<string> {
  // 每种字形仅嵌入 WOFF2，避免导出依赖站点地址或重复嵌入三套字体。
  let css = katexStyles.replace(/src:\s*((?:url\([^)]*\)\s*format\([^)]*\)\s*,?\s*)+);?/g, (source, formats: string) => {
    const woff2 = formats.match(/url\([^)]*\)\s*format\(['"]?woff2['"]?\)/)
    return woff2 ? `src:${woff2[0]};` : source
  })
  const urls = [...new Set([...css.matchAll(/url\(([^)]+)\)/g)].map(match => match[1]))]
  const fonts = await Promise.all(
    urls.map(async source => {
      const url = source.replace(/^['"]|['"]$/g, '')
      if (url.startsWith('data:')) return [source, url] as const
      const response = await fetch(new URL(url, document.baseURI))
      if (!response.ok) throw new Error('公式字体读取失败，请稍后重试导出。')
      const blob = await response.blob()
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result))
        reader.onerror = () => reject(new Error('公式字体打包失败。'))
        reader.readAsDataURL(blob)
      })
      return [source, dataUrl] as const
    }),
  )
  for (const [source, dataUrl] of fonts) {
    css = css.split(`url(${source})`).join(`url("${dataUrl}")`)
  }
  return css
}

export async function exportMindmapSvg(
  markdown: string,
  options?: MindmapExportOptions,
): Promise<string> {
  const isDark = Boolean(options?.isDark)
  const mode = options?.mode ?? 'concise'
  const bgFill = isDark ? '#101413' : '#FAF9F6'
  const customStyles = `${getMindmapCustomCss(isDark)}\n${extraMathStyles}`

  const host = document.createElement('div')
  host.style.cssText = 'position:fixed;left:-100000px;top:0;width:1800px;height:1200px;pointer-events:none;'
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
  svg.setAttribute('width', '1800')
  svg.setAttribute('height', '1200')
  const style = document.createElementNS(svg.namespaceURI, 'style')
  style.textContent = customStyles
  svg.appendChild(style)
  host.appendChild(svg)
  document.body.appendChild(host)

  const viewOptions = createMindmapViewOptions({
    isDark,
    mode,
    autoFit: false,
    duration: 0,
    initialExpandLevel: -1,
  })
  const map = new Markmap(svg, {
    ...viewOptions,
    embedGlobalCSS: true,
    zoom: false,
    pan: false,
  })

  try {
    const { root } = transformMindmap(markdown, { title: options?.title, mode })
    await map.setData(root)
    await document.fonts.ready
    await map.renderData()
    await new Promise(requestAnimationFrame)
    const bounds = map.g.node()!.getBBox()
    const copy = svg.cloneNode(true) as SVGSVGElement
    copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
    copy.querySelector('g')?.removeAttribute('transform')
    const pad = 48
    const width = Math.max(320, Math.ceil(bounds.width + pad * 2))
    const height = Math.max(200, Math.ceil(bounds.height + pad * 2))
    copy.setAttribute('viewBox', `${bounds.x - pad} ${bounds.y - pad} ${width} ${height}`)
    copy.setAttribute('width', String(width))
    copy.setAttribute('height', String(height))

    const background = document.createElementNS(svg.namespaceURI, 'rect')
    background.setAttribute('x', String(bounds.x - pad))
    background.setAttribute('y', String(bounds.y - pad))
    background.setAttribute('width', String(width))
    background.setAttribute('height', String(height))
    background.setAttribute('fill', bgFill)
    copy.insertBefore(background, copy.firstChild)

    const mathCss = copy.querySelector('.katex') ? await embeddedMathStyles() : ''
    const styleEl = copy.querySelector('style')
    if (styleEl) {
      styleEl.textContent = `${mathCss}\n${styleEl.textContent || ''}\n${customStyles}`
    }
    return new XMLSerializer().serializeToString(copy)
  } finally {
    map.destroy()
    host.remove()
  }
}

export async function exportMindmapPng(
  markdown: string,
  options?: MindmapExportOptions,
): Promise<Blob> {
  const isDark = Boolean(options?.isDark)
  const bgFill = isDark ? '#101413' : '#FAF9F6'
  const svgText = await exportMindmapSvg(markdown, options)

  const widthMatch = svgText.match(/\bwidth="(\d+)"/)
  const heightMatch = svgText.match(/\bheight="(\d+)"/)
  const baseW = Math.max(320, Number(widthMatch?.[1] || 1400))
  const baseH = Math.max(200, Number(heightMatch?.[1] || 900))

  // 默认 2x 高清视网膜倍率，超长导图自动限制单边不超过 7680px 防止显存溢出
  const maxSide = 7680
  const scale = Math.min(2, maxSide / baseW, maxSide / baseH)
  const canvasW = Math.max(1, Math.round(baseW * scale))
  const canvasH = Math.max(1, Math.round(baseH * scale))

  const dataUrl = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgText)}`
  const img = await new Promise<HTMLImageElement>((resolve, reject) => {
    const el = new Image()
    el.decoding = 'async'
    el.onload = () => resolve(el)
    el.onerror = () => reject(new Error('生成高清导图图片失败，请尝试导出 SVG 格式。'))
    el.src = dataUrl
  })

  const canvas = document.createElement('canvas')
  canvas.width = canvasW
  canvas.height = canvasH
  const ctx = canvas.getContext('2d')
  if (!ctx) {
    throw new Error('当前浏览器不支持 Canvas 绘图。')
  }
  ctx.fillStyle = bgFill
  ctx.fillRect(0, 0, canvasW, canvasH)
  ctx.drawImage(img, 0, 0, canvasW, canvasH)

  return new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(
      blob => {
        if (blob) resolve(blob)
        else reject(new Error('PNG 图像编码失败，请尝试导出 SVG 格式。'))
      },
      'image/png',
      0.96,
    )
  })
}
