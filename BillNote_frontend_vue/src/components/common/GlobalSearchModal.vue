<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Check, PlaySquare, Search, X } from 'lucide-vue-next'
import { useLibraryStore, type NoteSummary } from '@/stores/library'

const props = defineProps<{
  open: boolean
  initialQuery?: string
}>()

const emit = defineEmits<{
  close: []
}>()

const router = useRouter()
const library = useLibraryStore()
const query = ref('')
const activeIdx = ref(0)
const inputRef = ref<HTMLInputElement | null>(null)
const resultList = ref<HTMLUListElement>()

watch(
  () => props.open,
  async isOpen => {
    if (isOpen) {
      if (!library.loaded) void library.load()
      if (props.initialQuery !== undefined) {
        query.value = props.initialQuery
      }
      activeIdx.value = 0
      await nextTick()
      inputRef.value?.focus()
      inputRef.value?.select()
    }
  },
)

const results = computed<NoteSummary[]>(() => {
  const q = query.value.trim().toLowerCase()
  const base = library.sortedNotes
  if (!q) return base.slice(0, 8)
  return base
    .filter(note => {
      const grp = note.groupId ? library.groupName(note.groupId).toLowerCase() : ''
      return (
        note.title.toLowerCase().includes(q) ||
        note.sourceTitle?.toLowerCase().includes(q) ||
        note.author.toLowerCase().includes(q) ||
        note.platform.toLowerCase().includes(q) ||
        note.platformLabel?.toLowerCase().includes(q) ||
        grp.includes(q)
      )
    })
    .slice(0, 10)
})

watch(query, () => {
  activeIdx.value = 0
  resultList.value?.parentElement?.scrollTo({ top: 0 })
})

function splitHighlight(title: string): Array<{ text: string; hit: boolean }> {
  const q = query.value.trim()
  if (!q) return [{ text: title, hit: false }]
  const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const parts = title.split(new RegExp(`(${escaped})`, 'gi'))
  return parts.filter(Boolean).map(part => ({
    text: part,
    hit: part.toLowerCase() === q.toLowerCase(),
  }))
}

function targetRoute(note: NoteSummary): string {
  return note.status === 'done' || note.status === 'prepared'
    ? `/notes/${note.id}`
    : `/tasks/${note.id}`
}

function selectNote(note: NoteSummary, newTab = false) {
  const path = targetRoute(note)
  emit('close')
  if (newTab) {
    window.open(`#${path}`, '_blank', 'noopener')
  } else {
    router.push(path)
  }
}

function onInputKeydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'Escape') {
    event.preventDefault()
    emit('close')
    return
  }
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    if (results.value.length) {
      const delta = event.key === 'ArrowDown' ? 1 : -1
      activeIdx.value = (activeIdx.value + delta + results.value.length) % results.value.length
      resultList.value?.children[activeIdx.value]?.scrollIntoView({ block: 'nearest' })
    }
    return
  }
  if (event.key === 'Enter') {
    event.preventDefault()
    const item = results.value[activeIdx.value]
    if (item) {
      selectNote(item, event.shiftKey)
    } else if (query.value.trim()) {
      emit('close')
      router.push({ name: 'search', query: { q: query.value.trim() } })
    }
  }
}

function goFullSearch() {
  const q = query.value.trim()
  emit('close')
  router.push({ name: 'search', query: q ? { q } : {} })
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[100] flex items-start justify-center bg-black/35 px-3 pt-[4dvh] backdrop-blur-[2px] sm:pt-[10dvh]"
      role="dialog"
      aria-modal="true"
      aria-label="全局搜索笔记"
      @click.self="emit('close')"
    >
      <div class="flex max-h-[86dvh] w-full max-w-[650px] flex-col overflow-hidden rounded-2xl border border-line bg-surface shadow-[0_24px_70px_rgba(14,22,18,0.22)]">
        <!-- 顶部搜索输入栏 -->
        <div class="p-3 sm:p-4 sm:pb-2.5">
          <div class="search-bar flex h-[48px] items-center gap-2 rounded-xl border border-line bg-paper/65 px-3 transition-colors focus-within:bg-surface">
            <Search :size="18" class="shrink-0 text-ink-2" />
            <input
              ref="inputRef"
              v-model="query"
              type="text"
              class="min-w-0 flex-1 bg-transparent text-[16.5px] font-medium text-ink outline-none placeholder:font-normal placeholder:text-faint"
              placeholder="搜索标题、专题或平台"
              aria-label="搜索标题、专题或平台"
              @keydown="onInputKeydown"
            />
            <button
              type="button"
              class="shrink-0 border-l border-line pl-3 font-mono text-[12.5px] text-muted hover:text-ink"
              aria-label="关闭搜索"
              @click="emit('close')"
            >
              <span class="max-sm:hidden">Esc</span><X :size="17" class="sm:hidden" />
            </button>
          </div>
        </div>

        <!-- 结果列表 -->
        <div class="min-h-0 max-h-[380px] overflow-y-auto overscroll-contain px-2 py-1 sm:px-4">
          <ul v-if="results.length" ref="resultList" class="divide-y divide-line-soft">
            <li v-for="(note, idx) in results" :key="note.id">
              <button
                type="button"
                class="flex w-full items-center gap-2 rounded-xl px-2 py-3 text-left transition-colors sm:gap-3.5 sm:px-3.5"
                :class="idx === activeIdx ? 'bg-accent-soft/80' : 'hover:bg-surface-2/70'"
                @mouseenter="activeIdx = idx"
                @click="selectNote(note, $event.shiftKey)"
              >
                <PlaySquare :size="18" class="shrink-0 text-muted max-sm:hidden" />
                <div class="min-w-0 flex-1">
                  <p class="text-[14px] font-semibold text-ink max-sm:line-clamp-2 sm:truncate sm:text-[15.5px]">
                    <template v-for="(seg, sIdx) in splitHighlight(note.title)" :key="sIdx">
                      <mark
                        v-if="seg.hit"
                        class="rounded-[4px] bg-[#C5ECCB] px-0.5 text-[#103D2A] dark:bg-emerald-500/35 dark:text-emerald-100"
                      >{{ seg.text }}</mark>
                      <span v-else>{{ seg.text }}</span>
                    </template>
                  </p>
                  <p class="mt-0.5 truncate text-[12.5px] text-muted">
                    {{ note.groupId ? library.groupName(note.groupId) : '单条视频' }} · {{ note.platformLabel || note.author }}
                  </p>
                </div>

                <span
                  v-if="note.status === 'done'"
                  class="zj-status-pill is-done shrink-0"
                >
                  <Check :size="12" /> 已完成
                </span>
                <span
                  v-else-if="note.status === 'prepared'"
                  class="zj-status-pill is-warn shrink-0"
                >
                  待写入
                </span>
                <span
                  v-else
                  class="zj-status-pill is-neutral shrink-0"
                >
                  {{ note.status === 'failed' ? '需处理' : '进行中' }}
                </span>
              </button>
            </li>
          </ul>

          <div v-else class="py-10 text-center text-[13.5px] text-muted">
            没有匹配的笔记标题，可按
            <button type="button" class="font-medium text-accent underline" @click="goFullSearch">全文深度检索</button>
          </div>
        </div>

        <!-- 底部快捷键说明条 -->
        <div class="flex flex-wrap items-center justify-between gap-2 border-t border-line-soft bg-paper/55 px-5 py-3 text-[12px] text-muted">
          <div class="hidden flex-wrap items-center gap-4 sm:flex">
            <span class="inline-flex items-center gap-1.5">
              <kbd class="zj-kbd">↑</kbd>
              <kbd class="zj-kbd">↓</kbd>
              <span>选择结果</span>
            </span>
            <span class="inline-flex items-center gap-1.5">
              <kbd class="zj-kbd">Enter</kbd>
              <span>打开</span>
            </span>
            <span class="inline-flex items-center gap-1.5">
              <kbd class="zj-kbd">⇧ Enter</kbd>
              <span>在新标签打开</span>
            </span>
          </div>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 text-muted hover:text-accent max-sm:mx-auto max-sm:text-sm max-sm:text-accent"
            @click="goFullSearch"
          >
            <Search :size="14" /> 全文检索
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
