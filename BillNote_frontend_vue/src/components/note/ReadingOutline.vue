<script setup lang="ts">
import { computed, ref, watch, nextTick } from 'vue'
import { ArrowUp, ArrowUpRight, ChevronDown, ListTree, Play, X } from 'lucide-vue-next'
import type { ReadingHeading } from '@/utils/markdown'

const props = defineProps<{
  headings: ReadingHeading[]
  current: string
  progress: number
  cover?: string | null
  duration: string
  hasSource: boolean
  mobile?: boolean
}>()
defineEmits<{ jump: [id: string]; top: []; openSource: []; close: [] }>()

const coverFailed = ref(false)
const list = ref<HTMLElement>()
const expanded = ref(new Set<string>())
const chapters = computed(() => {
  const result: (ReadingHeading & { children: ReadingHeading[] })[] = []
  for (const item of props.headings) {
    const last = result[result.length - 1]
    if (item.level === 3 && last && last.level < 3) last.children.push(item)
    else result.push({ ...item, children: [] })
  }
  return result
})
const currentChapter = computed(() => chapters.value.find(chapter =>
  chapter.id === props.current || chapter.children.some(child => child.id === props.current),
))
function toggle(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}

watch(() => props.cover, () => { coverFailed.value = false })
watch(chapters, items => {
  // 首次展开一组子章节，让层级清晰，同时保留总览。
  const branch = items.find(item => item.children.length)
  expanded.value = new Set(branch ? [branch.id] : [])
}, { immediate: true })

watch([currentChapter, () => props.current], async ([chapter]) => {
  if (!chapter) return
  if (chapter.children.length) expanded.value.add(chapter.id)
  await nextTick()
  const viewport = list.value
  const selected = viewport?.querySelector<HTMLElement>('[aria-current="location"]')
  if (!viewport || !selected || viewport.contains(document.activeElement)) return
  // 仅滚动目录自身，避免目录更新反过来改变文章滚动位置。
  const box = viewport.getBoundingClientRect()
  const row = selected.getBoundingClientRect()
  if (row.top < box.top || row.bottom > box.bottom) {
    viewport.scrollTop += row.top - box.top - (box.height - row.height) / 2
  }
}, { immediate: true })
</script>

<template>
  <div class="reading-outline">
    <button v-if="hasSource" class="source-preview" type="button" @click="$emit('openSource')" aria-label="打开原视频">
      <img v-if="cover && !coverFailed" :src="cover" referrerpolicy="no-referrer" alt="" @error="coverFailed = true" />
      <img v-else src="/brand/agent-filmreel.jpg" alt="" />
      <span class="source-play"><Play :size="16" fill="currentColor" /></span>
      <span class="source-label">原视频 <ArrowUpRight :size="14" /></span>
      <span class="source-time">{{ duration }}</span>
    </button>
    <div class="outline-header">
      <ListTree :size="17" />
      <h2>笔记目录</h2>
      <button v-if="mobile" class="reader-icon" aria-label="关闭目录" type="button" @click="$emit('close')"><X :size="17" /></button>
    </div>
    <nav ref="list" class="outline-list" aria-label="笔记章节">
      <p v-if="!chapters.length" class="px-3 py-2 text-sm text-muted">暂无章节标题</p>
      <div v-for="(chapter, index) in chapters" :key="chapter.id" class="outline-group">
        <div class="outline-row" :class="{ 'is-current': currentChapter === chapter }">
          <button
            type="button" class="outline-link" :title="chapter.text"
            :aria-current="current === chapter.id ? 'location' : undefined"
            @click="$emit('jump', chapter.id)"
          >
            <span class="outline-number" aria-hidden="true">{{ String(index + 1).padStart(2, '0') }}</span>
            <span class="truncate">{{ chapter.text }}</span>
          </button>
          <button
            v-if="chapter.children.length" class="outline-toggle" type="button"
            :aria-expanded="expanded.has(chapter.id)"
            :aria-label="(expanded.has(chapter.id) ? '收起' : '展开') + chapter.text"
            @click="toggle(chapter.id)"
          >
            <ChevronDown :size="14" />
          </button>
        </div>
        <div v-if="expanded.has(chapter.id)" class="outline-children">
          <button
            v-for="child in chapter.children" :key="child.id"
            type="button" :title="child.text"
            :aria-current="current === child.id ? 'location' : undefined"
            @click="$emit('jump', child.id)"
          >
            {{ child.text }}
          </button>
        </div>
      </div>
    </nav>
    <div class="outline-footer">
      <div class="outline-meter">
        <div>阅读进度 <span>{{ progress }}%</span></div>
        <progress :value="progress" max="100" aria-label="阅读进度" />
      </div>
      <button type="button" class="reader-icon" title="回到顶部" aria-label="回到顶部" @click="$emit('top')">
        <ArrowUp :size="16" />
      </button>
    </div>
  </div>
</template>
