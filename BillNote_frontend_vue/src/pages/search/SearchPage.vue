<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ChevronRight, Folder, Search, X } from 'lucide-vue-next'
import PlatformBadge from '@/components/common/PlatformBadge.vue'
import { useLibraryStore, type NoteSummary } from '@/stores/library'

type SearchFilterKey = 'all' | 'done' | 'prepared' | 'active'

const route = useRoute()
const router = useRouter()
const library = useLibraryStore()

const keyword = ref(String(route.query.q || ''))
const statusScope = ref<SearchFilterKey>('all')
const cursorIndex = ref(0)
const searchInputEl = ref<HTMLInputElement | null>(null)

watch(
  () => route.query.q,
  nextQ => {
    keyword.value = String(nextQ || '')
  },
)

const matchedNotes = computed<NoteSummary[]>(() => {
  const needle = keyword.value.trim().toLowerCase()
  return library.sortedNotes.filter(item => {
    if (statusScope.value === 'done' && item.status !== 'done') return false
    if (statusScope.value === 'prepared' && item.status !== 'prepared') return false
    if (statusScope.value === 'active' && item.status !== 'running' && item.status !== 'pending') {
      return false
    }
    if (!needle) return true
    const folderLabel = item.groupId ? library.groupName(item.groupId).toLowerCase() : ''
    return (
      item.title.toLowerCase().includes(needle) ||
      (item.sourceTitle || '').toLowerCase().includes(needle) ||
      item.author.toLowerCase().includes(needle) ||
      (item.platformLabel || '').toLowerCase().includes(needle) ||
      folderLabel.includes(needle)
    )
  })
})

watch([keyword, statusScope], () => {
  cursorIndex.value = 0
})

const scopeOptions = computed(() => [
  { key: 'all' as const, label: '全部' },
  { key: 'done' as const, label: '已完成' },
  { key: 'prepared' as const, label: '待写入' },
  { key: 'active' as const, label: '进行中' },
])

function highlightParts(text: string): Array<{ segment: string; matched: boolean }> {
  const needle = keyword.value.trim()
  if (!needle) return [{ segment: text, matched: false }]
  const safe = needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return text
    .split(new RegExp(`(${safe})`, 'gi'))
    .filter(Boolean)
    .map(segment => ({
      segment,
      matched: segment.toLowerCase() === needle.toLowerCase(),
    }))
}

function syncRouteQuery(): void {
  const clean = keyword.value.trim()
  void router.replace({ name: 'search', query: clean ? { q: clean } : {} })
}

function clearKeyword(): void {
  keyword.value = ''
  syncRouteQuery()
  searchInputEl.value?.focus()
}

function navigateToNote(item: NoteSummary): void {
  const dest =
    item.status === 'done' || item.status === 'prepared' ? `/notes/${item.id}` : `/tasks/${item.id}`
  void router.push(dest)
}

function formatStatusBadge(item: NoteSummary): { label: string; toneClass: string } {
  switch (item.status) {
    case 'done':
      return { label: '已完成', toneClass: 'text-success' }
    case 'prepared':
      return { label: '待写入', toneClass: 'text-accent' }
    case 'running':
      return { label: '进行中', toneClass: 'text-accent' }
    case 'pending':
      return { label: '排队中', toneClass: 'text-faint' }
    default:
      return { label: '需处理', toneClass: 'text-red-500' }
  }
}

function handleSearchKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return
  if (event.key === 'Escape') {
    event.preventDefault()
    if (keyword.value) clearKeyword()
    else void router.push('/library')
    return
  }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    if (!matchedNotes.value.length) return
    event.preventDefault()
    const step = event.key === 'ArrowDown' ? 1 : -1
    cursorIndex.value =
      (cursorIndex.value + step + matchedNotes.value.length) % matchedNotes.value.length
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    syncRouteQuery()
    const activeItem = matchedNotes.value[cursorIndex.value]
    if (activeItem && keyword.value.trim()) {
      navigateToNote(activeItem)
    }
  }
}

function handlePageShortcut(event: KeyboardEvent): void {
  if (event.key === '/' && document.activeElement !== searchInputEl.value) {
    const tag = (event.target as HTMLElement | null)?.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
    event.preventDefault()
    searchInputEl.value?.focus()
    searchInputEl.value?.select()
  }
}

onMounted(() => {
  void library.load()
  searchInputEl.value?.focus()
  window.addEventListener('keydown', handlePageShortcut)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handlePageShortcut)
})
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="page-frame search-page">
      <div class="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p class="font-mono text-[11.5px] font-semibold uppercase tracking-[0.16em] text-accent">
            Knowledge Search
          </p>
          <h1 class="mt-1.5 font-serif text-[28px] font-bold tracking-[-0.02em] text-ink sm:text-[32px]">
            检索知识书房
          </h1>
          <p class="mt-1.5 text-[13px] text-muted">
            按课程标题、专题卷宗、来源平台快速定位笔记（按 <kbd class="zj-kbd">/</kbd> 聚焦，<kbd class="zj-kbd">Esc</kbd> 清空）。
          </p>
        </div>
        <RouterLink
          to="/library"
          class="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-3 py-1.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent"
        >
          <ArrowLeft :size="14" /> 返回笔记库
        </RouterLink>
      </div>

      <!-- 搜索输入栏 -->
      <div class="glass-card search-bar mt-6 flex h-12 items-center gap-2.5 rounded-xl px-3.5">
        <Search :size="17" class="shrink-0 text-accent" />
        <input
          ref="searchInputEl"
          v-model="keyword"
          type="search"
          class="min-w-0 flex-1 bg-transparent text-[14.5px] text-ink outline-none placeholder:text-faint"
          placeholder="输入笔记标题、专题名称或平台关键词…"
          aria-label="检索笔记关键词"
          @input="syncRouteQuery"
          @keydown="handleSearchKeydown"
        />
        <button
          v-if="keyword"
          type="button"
          class="rounded-md p-1 text-faint transition-colors hover:bg-surface-2 hover:text-ink"
          aria-label="清空搜索词"
          @click="clearKeyword"
        >
          <X :size="15" />
        </button>
        <kbd class="rounded border border-line bg-paper px-1.5 py-0.5 font-mono text-[11px] text-faint max-sm:hidden">
          Enter
        </kbd>
      </div>

      <!-- 状态筛选与计数 -->
      <div class="mt-4 flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-muted">
        <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="检索状态筛选">
          <button
            v-for="opt in scopeOptions"
            :key="opt.key"
            type="button"
            class="rounded-full border px-3 py-1 text-[12px] transition-colors"
            :class="
              statusScope === opt.key
                ? 'border-accent bg-accent-soft font-semibold text-accent'
                : 'border-line bg-surface text-muted hover:border-accent/40 hover:text-ink'
            "
            :aria-pressed="statusScope === opt.key"
            @click="statusScope = opt.key"
          >
            {{ opt.label }}
          </button>
        </div>
        <span>共匹配 <strong class="font-semibold text-ink">{{ matchedNotes.length }}</strong> 篇笔记</span>
      </div>

      <!-- 检索结果列表 -->
      <div class="glass-card mt-3.5 overflow-hidden rounded-2xl">
        <div v-if="!matchedNotes.length" class="px-5 py-16 text-center text-[13.5px] text-muted">
          未找到与「{{ keyword.trim() || '当前筛选条件' }}」匹配的笔记
        </div>

        <button
          v-for="(item, idx) in matchedNotes"
          :key="item.id"
          type="button"
          class="flex w-full items-center gap-3.5 border-b border-line-soft px-5 py-3.5 text-left transition-colors last:border-0"
          :class="idx === cursorIndex ? 'bg-accent-soft/55' : 'hover:bg-surface-2/75'"
          @mouseenter="cursorIndex = idx"
          @click="navigateToNote(item)"
        >
          <Folder :size="16" class="shrink-0 text-accent" />
          <div class="min-w-0 flex-1">
            <p class="truncate text-[14.5px] font-medium text-ink">
              <template v-for="(chunk, cIdx) in highlightParts(item.title)" :key="cIdx">
                <mark
                  v-if="chunk.matched"
                  class="rounded-[4px] bg-accent-soft px-0.5 font-semibold text-accent"
                >{{ chunk.segment }}</mark>
                <span v-else>{{ chunk.segment }}</span>
              </template>
            </p>
            <div class="mt-1 flex flex-wrap items-center gap-2 text-[11.5px] text-muted">
              <span>{{ library.groupName(item.groupId) }}</span>
              <span>·</span>
              <PlatformBadge :platform="item.platform" :label="item.platformLabel || item.author" />
              <span v-if="item.duration && item.duration !== '--:--'">· {{ item.duration }}</span>
              <span v-if="item.createdAt">· {{ item.createdAt }}</span>
            </div>
          </div>

          <span
            class="status-pill ml-auto shrink-0 text-[11.5px]"
            :class="formatStatusBadge(item).toneClass"
          >
            {{ formatStatusBadge(item).label }}
          </span>
          <ChevronRight :size="15" class="shrink-0 text-faint" />
        </button>
      </div>
    </div>
  </div>
</template>
