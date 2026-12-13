import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import type { ReadingHeading } from '@/utils/markdown'
import { scrollHeadingElementIntoView } from '@/utils/markdown'

export function useReadingPosition(headings: Ref<ReadingHeading[]>) {
  const viewport = ref<HTMLElement>()
  const article = ref<HTMLElement>()
  const activeHeadingId = ref('')
  const readingProgress = ref(0)
  const currentHeading = computed(() => activeHeadingId.value || headings.value[0]?.id || '')
  let targets: HTMLElement[] = []
  let frame = 0

  function measure() {
    frame = 0
    const root = viewport.value
    if (!root || !article.value) return
    const distance = root.scrollHeight - root.clientHeight
    const atEnd = distance > 0 && root.scrollTop >= distance - 2
    readingProgress.value = distance > 0 ? Math.min(100, Math.max(0, Math.round(100 * root.scrollTop / distance))) : 100
    if (!targets.length) return
    // 标题已按文档顺序排列，动态测量可适应图片加载、字体改变与窗口缩放。
    const threshold = root.getBoundingClientRect().top + parseFloat(getComputedStyle(targets[0]).scrollMarginTop) + 4
    let lo = 0
    let hi = targets.length
    while (lo < hi) {
      const mid = (lo + hi) >> 1
      if (targets[mid].getBoundingClientRect().top <= threshold) lo = mid + 1
      else hi = mid
    }
    activeHeadingId.value = targets[atEnd ? targets.length - 1 : Math.max(0, lo - 1)].id
  }

  function scheduleMeasure() {
    if (!frame) frame = requestAnimationFrame(measure)
  }

  watch([viewport, article, headings], ([root, body, outline], _, cleanup) => {
    if (!root || !body) return
    const ids = new Set(outline.map(h => h.id))
    targets = Array.from(body.querySelectorAll<HTMLElement>('h1[id], h2[id], h3[id]')).filter(el => ids.has(el.id))
    const observer = new ResizeObserver(scheduleMeasure)
    observer.observe(root)
    observer.observe(body)
    root.addEventListener('scroll', scheduleMeasure, { passive: true })
    scheduleMeasure()
    cleanup(() => {
      observer.disconnect()
      root.removeEventListener('scroll', scheduleMeasure)
      targets = []
    })
  }, { flush: 'post' })

  function scrollToHeading(id: string) {
    const target = targets.find(el => el.id === id)
    if (target) scrollHeadingElementIntoView(target)
  }

  function scrollToTop(instant = false) {
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    viewport.value?.scrollTo({ top: 0, behavior: instant || reduced ? 'instant' : 'smooth' })
    if (instant) {
      activeHeadingId.value = ''
      readingProgress.value = 0
    }
  }
  onUnmounted(() => cancelAnimationFrame(frame))
  return { viewport, article, activeHeadingId, currentHeading, readingProgress, scrollToHeading, scrollToTop }
}
