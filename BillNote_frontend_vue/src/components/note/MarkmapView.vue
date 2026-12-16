<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Markmap } from 'markmap-view'
import {
  ChevronDown,
  ChevronUp,
  Download,
  FileCode2,
  Focus,
  LoaderCircle,
  Maximize2,
  Minimize2,
  Minus,
  Plus,
  Search,
  X,
} from 'lucide-vue-next'
import {
  createMindmapViewOptions,
  transformMindmap,
  type MindmapDensityMode,
} from '@/utils/mindmap'
import { colorMode } from '@/design/themes'
import 'katex/dist/katex.min.css'

const props = defineProps<{
  markdown: string
  title?: string
}>()

interface RuntimeMarkmapNode {
  content?: string
  children?: RuntimeMarkmapNode[]
  payload?: { fold?: number; [key: string]: unknown }
  state?: { id?: number; depth?: number; path?: string; [key: string]: unknown }
}

const svg = ref<SVGSVGElement | null>(null)
const mode = ref<MindmapDensityMode>('concise')
const activeDepth = ref<number>(3)
const maxTreeDepth = ref<number>(4)
const totalNodes = ref<number>(0)
const isFullscreen = ref(false)

const searchQuery = ref('')
const matchIndex = ref(0)
const matchCount = ref(0)

const exportingFormat = ref<'png' | 'svg' | null>(null)
const exportError = ref('')
const zoomPercent = ref(100)

const isDark = computed(() => colorMode.value === 'dark')

let mm: Markmap | null = null
let matchedEntries: Array<{ node: RuntimeMarkmapNode; ancestors: RuntimeMarkmapNode[] }> = []
let pointerStart: { x: number; y: number; time: number } | null = null

function onSvgPointerDown(event: PointerEvent) {
  if (event.button !== 0) return
  pointerStart = { x: event.clientX, y: event.clientY, time: Date.now() }
}

function onSvgPointerUp(event: PointerEvent) {
  if (!pointerStart || !mm || !svg.value || event.button !== 0) return
  const moved = Math.hypot(event.clientX - pointerStart.x, event.clientY - pointerStart.y)
  const elapsed = Date.now() - pointerStart.time
  pointerStart = null

  // 拖拽平移不触发点击折叠
  if (moved > 6 || elapsed > 600) return

  const targetEl = event.target as Element | null
  // 若已精准点中原生 <circle> 或超链接，交给原生事件处理，避免重复翻转
  if (targetEl?.closest('circle') || targetEl?.closest('a')) return

  const mmAny = mm as unknown as {
    toggleNode?: (node: RuntimeMarkmapNode, recursive?: boolean) => Promise<void>
  }
  if (typeof mmAny.toggleNode !== 'function') return

  const recursive = event.ctrlKey || event.metaKey

  // 1) 48×48px 屏幕热区：点在任意折叠圆点周围 24px 内立即响应！
  const circles = Array.from(svg.value.querySelectorAll<SVGCircleElement>('g.markmap-node > circle'))
  let nearestNode: RuntimeMarkmapNode | null = null
  let nearestDist = 24
  for (const circle of circles) {
    const rect = circle.getBoundingClientRect()
    const cx = rect.left + rect.width / 2
    const cy = rect.top + rect.height / 2
    const dist = Math.hypot(event.clientX - cx, event.clientY - cy)
    const datum = (circle as unknown as { __data__?: RuntimeMarkmapNode }).__data__
    if (datum && dist <= nearestDist) {
      nearestDist = dist
      nearestNode = datum
    }
  }
  if (nearestNode) {
    event.preventDefault()
    void mmAny.toggleNode(nearestNode, recursive)
    return
  }

  // 2) 直接点击任意「已折叠」节点卡片本身也可一键展开
  const foldedNodes = Array.from(
    svg.value.querySelectorAll<SVGGElement>('g.markmap-node.markmap-fold'),
  )
  for (const g of foldedNodes) {
    const boxEl = g.querySelector('.markmap-foreign > div > div') || g
    const rect = boxEl.getBoundingClientRect()
    if (
      event.clientX >= rect.left - 4 &&
      event.clientX <= rect.right + 12 &&
      event.clientY >= rect.top - 4 &&
      event.clientY <= rect.bottom + 6
    ) {
      const datum = (g as unknown as { __data__?: RuntimeMarkmapNode }).__data__
      if (datum) {
        event.preventDefault()
        void mmAny.toggleNode(datum, recursive)
        return
      }
    }
  }
}

function stripHtml(html = ''): string {
  return html.replace(/<[^>]+>/g, '').replace(/&nbsp;/g, ' ').trim()
}

function getRuntimeRoot(): RuntimeMarkmapNode | null {
  if (!mm) return null
  return ((mm as unknown as { state?: { data?: RuntimeMarkmapNode } }).state?.data) ?? null
}

async function render(preserveAutoDepth = false) {
  if (!svg.value) return
  const transformed = transformMindmap(props.markdown, {
    title: props.title,
    mode: mode.value,
  })
  totalNodes.value = transformed.nodeCount
  maxTreeDepth.value = transformed.maxDepth

  if (!preserveAutoDepth) {
    if (mode.value === 'full') {
      activeDepth.value = transformed.nodeCount <= 110 ? -1 : 4
    } else {
      activeDepth.value = transformed.nodeCount <= 36 ? -1 : 3
    }
  }

  mm?.destroy()
  const instance = new Markmap(
    svg.value,
    createMindmapViewOptions({
      isDark: isDark.value,
      mode: mode.value,
      initialExpandLevel: activeDepth.value,
      autoFit: false,
      duration: 240,
    }),
  )
  mm = instance
  await instance.setData(transformed.root)
  await document.fonts.ready
  if (mm !== instance) return
  await instance.renderData()
  await instance.fit()
  syncZoomPercent()

  if (searchQuery.value.trim()) {
    await runSearch(0)
  }
}

async function setExpandDepth(level: number) {
  activeDepth.value = level
  const root = getRuntimeRoot()
  if (!mm || !root) return

  const walk = (node: RuntimeMarkmapNode) => {
    const depth = node.state?.depth ?? 1
    const hasChildren = Boolean(node.children && node.children.length > 0)
    const shouldFold = level > 0 && depth >= level && hasChildren
    node.payload = {
      ...(node.payload || {}),
      fold: shouldFold ? 1 : 0,
    }
    for (const child of node.children || []) {
      walk(child)
    }
  }
  walk(root)
  await mm.renderData()
  await mm.fit()
}

function syncZoomPercent() {
  if (!svg.value) return
  const g = svg.value.querySelector('g')
  const tf = g?.getAttribute('transform') || ''
  const m = tf.match(/scale\(([\d.]+)\)/)
  if (m) {
    zoomPercent.value = Math.max(20, Math.min(300, Math.round(Number(m[1]) * 100)))
  }
}

async function zoomIn() {
  await mm?.rescale(1.25)
  syncZoomPercent()
}

async function zoomOut() {
  await mm?.rescale(0.8)
  syncZoomPercent()
}

async function fitView() {
  await mm?.fit()
  syncZoomPercent()
}

async function toggleFullscreen() {
  isFullscreen.value = !isFullscreen.value
  await nextTick()
  window.setTimeout(() => {
    void mm?.fit()
  }, 60)
}

function collectMatches(query: string) {
  const root = getRuntimeRoot()
  const q = query.trim().toLowerCase()
  const results: Array<{ node: RuntimeMarkmapNode; ancestors: RuntimeMarkmapNode[] }> = []
  if (!root || !q) return results

  const walk = (node: RuntimeMarkmapNode, ancestors: RuntimeMarkmapNode[]) => {
    const text = stripHtml(node.content || '').toLowerCase()
    if (text.includes(q)) {
      results.push({ node, ancestors })
    }
    const nextAncestors = [...ancestors, node]
    for (const child of node.children || []) {
      walk(child, nextAncestors)
    }
  }
  walk(root, [])
  return results
}

async function focusMatch(idx: number) {
  if (!mm || !matchedEntries.length) return
  const normalized = ((idx % matchedEntries.length) + matchedEntries.length) % matchedEntries.length
  matchIndex.value = normalized
  const target = matchedEntries[normalized]

  let unfoldedAny = false
  for (const ancestor of target.ancestors) {
    if (ancestor.payload?.fold) {
      ancestor.payload = { ...ancestor.payload, fold: 0 }
      unfoldedAny = true
    }
  }

  const mmAny = mm as unknown as {
    setHighlight: (node?: RuntimeMarkmapNode) => Promise<void>
    centerNode: (node: RuntimeMarkmapNode) => Promise<void>
  }
  await mmAny.setHighlight(target.node)
  if (unfoldedAny) {
    await mm.renderData()
  }
  await mmAny.centerNode(target.node)
}

async function runSearch(targetIndex = 0) {
  const q = searchQuery.value.trim()
  if (!mm) return
  const mmAny = mm as unknown as {
    setHighlight: (node?: RuntimeMarkmapNode) => Promise<void>
  }
  if (!q) {
    matchedEntries = []
    matchCount.value = 0
    matchIndex.value = 0
    await mmAny.setHighlight(undefined)
    return
  }
  matchedEntries = collectMatches(q)
  matchCount.value = matchedEntries.length
  if (!matchedEntries.length) {
    matchIndex.value = 0
    await mmAny.setHighlight(undefined)
    return
  }
  await focusMatch(targetIndex)
}

function clearSearch() {
  searchQuery.value = ''
}

function triggerDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1200)
}

async function handleExport(format: 'png' | 'svg') {
  if (exportingFormat.value) return
  exportingFormat.value = format
  exportError.value = ''
  const safeName = (props.title || '知识导图').replace(/[\\/:*?"<>|]/g, '_').slice(0, 100) || '知识导图'
  const suffix = mode.value === 'concise' ? '精简导图' : '完整导图'
  try {
    const { exportMindmapPng, exportMindmapSvg } = await import('@/utils/mindmapExport')
    if (format === 'png') {
      const blob = await exportMindmapPng(props.markdown, {
        title: props.title,
        mode: mode.value,
        isDark: isDark.value,
      })
      triggerDownload(blob, `${safeName}-${suffix}.png`)
    } else {
      const svgText = await exportMindmapSvg(props.markdown, {
        title: props.title,
        mode: mode.value,
        isDark: isDark.value,
      })
      triggerDownload(new Blob([svgText], { type: 'image/svg+xml;charset=utf-8' }), `${safeName}-${suffix}.svg`)
    }
  } catch (cause) {
    exportError.value = cause instanceof Error ? cause.message : '导图导出失败，请稍后重试。'
  } finally {
    exportingFormat.value = null
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && isFullscreen.value) {
    void toggleFullscreen()
  }
}

onMounted(() => {
  void render(false)
  window.addEventListener('keydown', onKeydown)
})

watch(() => [props.markdown, props.title], () => {
  void render(false)
})

watch(mode, () => {
  void render(false)
})

watch(isDark, () => {
  void render(true)
})

watch(searchQuery, () => {
  void runSearch(0)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  mm?.destroy()
  mm = null
})
</script>

<template>
  <Teleport to="body" :disabled="!isFullscreen">
    <div
      v-if="isFullscreen"
      class="fixed inset-0 z-[80] bg-black/45 backdrop-blur-xs"
      aria-hidden="true"
      @click="toggleFullscreen"
    />

    <div
      class="mindmap-studio relative flex h-full w-full flex-col overflow-hidden rounded-2xl border border-line"
      :class="isFullscreen ? 'is-fullscreen' : ''"
      role="region"
      aria-label="知识思维导图工作台"
    >
      <!-- 顶部独立控制栏：零遮挡导图节点 -->
      <div class="mindmap-toolbar z-20 flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-line-soft bg-surface/90 px-3.5 py-2.5 backdrop-blur-md">
        <!-- 左侧：精简/完整切换 + 节点搜索 -->
        <div class="flex flex-wrap items-center gap-2">
        <div class="mm-glass-group" role="group" aria-label="导图详略模式">
          <button
            type="button"
            class="mm-pill-btn"
            :class="{ 'is-active': mode === 'concise' }"
            title="自动提炼核心概念、表格与结论，一目了然"
            @click="mode = 'concise'"
          >
            知识精简
          </button>
          <button
            type="button"
            class="mm-pill-btn"
            :class="{ 'is-active': mode === 'full' }"
            title="保留完整要点与细节描述"
            @click="mode = 'full'"
          >
            完整细节
          </button>
        </div>

        <div class="mm-search-box">
          <Search :size="13" class="shrink-0 text-faint" />
          <input
            v-model="searchQuery"
            type="text"
            aria-label="搜索导图节点"
            placeholder="定位节点…"
            class="w-[116px] bg-transparent text-[12px] text-ink outline-none transition-[width] duration-150 focus:w-[156px] placeholder:text-faint"
            @keydown.enter.prevent="matchCount > 0 && focusMatch(matchIndex + 1)"
          />
          <template v-if="searchQuery">
            <span class="font-mono text-[10.5px] text-muted tabular-nums">
              {{ matchCount ? `${matchIndex + 1}/${matchCount}` : '0' }}
            </span>
            <button
              v-if="matchCount > 1"
              type="button"
              class="mm-mini-icon"
              aria-label="上一个匹配节点"
              @click="focusMatch(matchIndex - 1)"
            >
              <ChevronUp :size="12" />
            </button>
            <button
              v-if="matchCount > 1"
              type="button"
              class="mm-mini-icon"
              aria-label="下一个匹配节点"
              @click="focusMatch(matchIndex + 1)"
            >
              <ChevronDown :size="12" />
            </button>
            <button
              type="button"
              class="mm-mini-icon"
              aria-label="清空节点搜索"
              @click="clearSearch"
            >
              <X :size="12" />
            </button>
          </template>
        </div>
      </div>

      <!-- 右侧：展开层级 + PNG/SVG 导出 + 全屏 -->
      <div class="flex flex-wrap items-center gap-2">
        <div class="mm-glass-group" role="group" aria-label="展开层级">
          <button
            type="button"
            class="mm-pill-btn"
            :class="{ 'is-active': activeDepth === 2 }"
            title="仅展示一级核心章节"
            @click="setExpandDepth(2)"
          >
            2 级
          </button>
          <button
            type="button"
            class="mm-pill-btn"
            :class="{ 'is-active': activeDepth === 3 }"
            title="展示章节与子主题脉络"
            @click="setExpandDepth(3)"
          >
            3 级
          </button>
          <button
            v-if="maxTreeDepth >= 5"
            type="button"
            class="mm-pill-btn"
            :class="{ 'is-active': activeDepth === 4 }"
            title="展开到四级知识点"
            @click="setExpandDepth(4)"
          >
            4 级
          </button>
          <button
            type="button"
            class="mm-pill-btn"
            :class="{ 'is-active': activeDepth === -1 }"
            title="展开全部叶子细节"
            @click="setExpandDepth(-1)"
          >
            全展开
          </button>
        </div>

        <div class="mm-glass-group" role="group" aria-label="导出导图">
          <button
            type="button"
            class="mm-action-btn"
            :disabled="Boolean(exportingFormat)"
            title="导出 2x 高清 PNG 图片（适合粘贴飞书、微信、PPT）"
            @click="handleExport('png')"
          >
            <LoaderCircle v-if="exportingFormat === 'png'" :size="12.5" class="animate-spin" />
            <Download v-else :size="12.5" />
            <span>PNG</span>
          </button>
          <button
            type="button"
            class="mm-action-btn"
            :disabled="Boolean(exportingFormat)"
            title="导出无损矢量 SVG"
            @click="handleExport('svg')"
          >
            <LoaderCircle v-if="exportingFormat === 'svg'" :size="12.5" class="animate-spin" />
            <FileCode2 v-else :size="12.5" />
            <span>SVG</span>
          </button>
        </div>

        <button
          type="button"
          class="inline-flex h-8 items-center gap-1.5 rounded-[10px] border border-line bg-surface px-3 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent"
          :title="isFullscreen ? '退出全屏 (ESC)' : '全屏沉浸查看'"
          :aria-label="isFullscreen ? '退出全屏' : '全屏查看导图'"
          @click="toggleFullscreen"
        >
          <Minimize2 v-if="isFullscreen" :size="13.5" />
          <Maximize2 v-else :size="13.5" />
          <span>{{ isFullscreen ? '退出' : '全屏' }}</span>
        </button>
      </div>
    </div>

    <!-- 导出错误提示 -->
    <p
      v-if="exportError"
      role="alert"
      class="absolute left-3.5 top-14 z-20 rounded-lg border border-red-300 bg-surface px-3 py-1.5 text-xs text-red-600 shadow-sm"
    >
      {{ exportError }}
    </p>

    <!-- 主 SVG 无限画布 -->
    <svg
      ref="svg"
      class="mindmap-svg min-h-0 w-full flex-1 cursor-grab active:cursor-grabbing"
      @pointerdown="onSvgPointerDown"
      @pointerup="onSvgPointerUp"
    />

    <!-- 底部帧笺缩放与状态悬浮栏（对齐《帧笺·短视频拆解思维导图-9.png》） -->
    <div class="pointer-events-none absolute bottom-3.5 left-3.5 right-3.5 z-10 flex flex-wrap items-center justify-between gap-2 text-[11.5px]">
      <div class="pointer-events-auto flex items-center gap-2">
        <div class="mm-glass-group !h-8 !px-1.5" role="group" aria-label="画布缩放">
          <button type="button" class="mm-icon-btn" title="缩小" aria-label="缩小导图" @click="zoomOut">
            <Minus :size="13.5" />
          </button>
          <span class="min-w-[44px] text-center font-mono text-[11.5px] font-medium text-ink-2 tabular-nums">
            {{ zoomPercent }}%
          </span>
          <button type="button" class="mm-icon-btn" title="放大" aria-label="放大导图" @click="zoomIn">
            <Plus :size="13.5" />
          </button>
        </div>

        <button
          type="button"
          class="mm-glass-group !h-8 !px-3 text-[12px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent"
          title="自适应居中"
          aria-label="自适应居中"
          @click="fitView"
        >
          <Focus :size="13" />
          <span>居中</span>
        </button>
      </div>

      <span class="rounded-full border border-line/75 bg-surface/88 px-3 py-1 text-[11px] text-muted backdrop-blur-md tabular-nums max-sm:hidden">
        {{ totalNodes }} 个知识节点 · 点击圆点或折叠卡片展开<template v-if="isFullscreen"> · 按 ESC 退出全屏</template>
      </span>
    </div>
    </div>
  </Teleport>
</template>

<style scoped>
.mindmap-studio {
  background-color: var(--color-paper);
  background-image: radial-gradient(
    circle at 1px 1px,
    color-mix(in srgb, var(--color-ink) 10%, transparent) 1px,
    transparent 0
  );
  background-size: 20px 20px;
  box-shadow: inset 0 1px 0 color-mix(in srgb, var(--color-surface) 80%, transparent);
}

.mindmap-studio.is-fullscreen {
  position: fixed;
  inset: 16px;
  z-index: 90;
  width: calc(100vw - 32px);
  height: calc(100dvh - 32px);
  border-radius: 20px;
  box-shadow: 0 28px 90px rgba(0, 0, 0, 0.42);
}

.mm-glass-group {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 10px;
  border: 1px solid var(--color-line);
  background: color-mix(in srgb, var(--color-surface) 88%, transparent);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  box-shadow: 0 2px 8px rgba(16, 22, 19, 0.05);
}

.mm-glass-single {
  display: inline-grid;
  place-items: center;
  width: 32px;
  height: 32px;
  border-radius: 10px;
  border: 1px solid var(--color-line);
  background: color-mix(in srgb, var(--color-surface) 88%, transparent);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  color: var(--color-ink-2);
  box-shadow: 0 2px 8px rgba(16, 22, 19, 0.05);
  transition: border-color 140ms ease, color 140ms ease, background-color 140ms ease;
}

.mm-glass-single:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
  background: var(--color-surface);
}

.mm-pill-btn {
  height: 24px;
  padding: 0 9px;
  border-radius: 7px;
  font-size: 11.5px;
  font-weight: 500;
  color: var(--color-muted);
  white-space: nowrap;
  transition: background-color 140ms ease, color 140ms ease;
}

.mm-pill-btn:hover {
  color: var(--color-ink);
}

.mm-pill-btn.is-active {
  background: var(--color-accent);
  color: #ffffff;
  font-weight: 600;
}

.mm-icon-btn {
  display: inline-grid;
  place-items: center;
  width: 25px;
  height: 24px;
  border-radius: 7px;
  color: var(--color-ink-2);
  transition: background-color 140ms ease, color 140ms ease;
}

.mm-icon-btn:hover {
  background: var(--color-surface-2);
  color: var(--color-accent);
}

.mm-action-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 24px;
  padding: 0 8.5px;
  border-radius: 7px;
  font-size: 11.5px;
  font-weight: 550;
  color: var(--color-ink-2);
  transition: background-color 140ms ease, color 140ms ease;
}

.mm-action-btn:hover:not(:disabled) {
  background: var(--color-accent-soft);
  color: var(--color-accent);
}

.mm-action-btn:disabled {
  opacity: 0.55;
}

.mm-search-box {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 9px 0 10px;
  border-radius: 10px;
  border: 1px solid var(--color-line);
  background: color-mix(in srgb, var(--color-surface) 88%, transparent);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  box-shadow: 0 2px 8px rgba(16, 22, 19, 0.05);
  transition: border-color 140ms ease, box-shadow 140ms ease;
}

.mm-search-box:focus-within {
  border-color: var(--color-accent);
  background: var(--color-surface);
  box-shadow: 0 0 0 3px var(--color-accent-soft);
}

.mm-mini-icon {
  display: inline-grid;
  place-items: center;
  width: 18px;
  height: 18px;
  border-radius: 4px;
  color: var(--color-muted);
}

.mm-mini-icon:hover {
  background: var(--color-surface-2);
  color: var(--color-ink);
}

@media (max-width: 639px) {
  .mindmap-toolbar {
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 7px;
    padding: 9px;
  }
  .mindmap-toolbar > div { display: contents; }
  .mindmap-toolbar > div > button { grid-area: 1 / 2; justify-self: end; }
  .mm-glass-group { justify-content: space-between; }
  .mm-pill-btn, .mm-action-btn { padding-inline: 5px; height: 27px; }
  .mm-search-box { grid-column: span 2; min-width: 0; }
  .mm-search-box input { width: 0; min-width: 0; flex: 1; outline: none; }
  .mm-action-btn svg { display: none; }
}

.mindmap-studio :deep(.markmap-foreign p) {
  margin: 0;
}
.mindmap-studio :deep(.katex-display) {
  margin: 0.45em 0;
  overflow-x: auto;
  overflow-y: hidden;
  padding: 0.2em 0;
}
.mindmap-studio :deep(.katex) {
  font-size: 1.06em;
}
</style>
