<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Moon, Palette, Search, Sun } from 'lucide-vue-next'
import { useLibraryStore } from '@/stores/library'
import { colorMode, toggleColorMode } from '@/design/themes'

const route = useRoute()
const router = useRouter()
const library = useLibraryStore()
const searchText = ref('')

const crumb = computed(() => {
  if (route.name === 'note') {
    const note = library.notes.find(n => n.id === route.params.id)
    return note?.title || '笔记详情'
  }
  if (route.path === '/') return '工作台'
  return (route.meta.crumb as string) || ''
})

function openSearch() {
  router.push({ name: 'search', query: searchText.value.trim() ? { q: searchText.value.trim() } : {} })
}

function onGlobalKey(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    openSearch()
  }
}

onMounted(() => window.addEventListener('keydown', onGlobalKey))
onUnmounted(() => window.removeEventListener('keydown', onGlobalKey))
</script>

<template>
  <header class="glass-topbar study-topbar relative flex h-[52px] shrink-0 items-center justify-between px-7">
    <div class="topbar-crumb text-[13px] font-medium text-muted" :title="crumb">
      {{ crumb }}
    </div>

    <div class="topbar-actions flex items-center gap-2">
      <div class="topbar-search flex h-[32px] w-[248px] items-center gap-2 px-3 text-[12.5px] text-muted">
        <Search :size="13.5" :stroke-width="1.85" class="shrink-0 text-faint" />
        <input
          v-model="searchText"
          class="min-w-0 flex-1 bg-transparent text-ink outline-none placeholder:text-faint"
          placeholder="搜索笔记或转写…"
          aria-label="搜索笔记"
          @keydown.enter="openSearch"
        />
        <button
          type="button"
          class="shrink-0 cursor-pointer rounded-md border border-line bg-paper px-1.5 py-0.5 font-mono text-[10px] leading-none text-faint hover:border-accent/40 hover:text-ink"
          aria-label="打开搜索，快捷键 Ctrl K"
          @click="openSearch"
        >
          ⌘K
        </button>
      </div>
      <button
        type="button"
        class="flex h-[32px] w-[32px] items-center justify-center rounded-lg border border-transparent text-muted hover:border-line hover:bg-surface hover:text-ink"
        :title="colorMode === 'dark' ? '切换浅色模式' : '切换深色模式'"
        :aria-label="colorMode === 'dark' ? '切换浅色模式' : '切换深色模式'"
        :aria-pressed="colorMode === 'dark'"
        @click="toggleColorMode"
      >
        <Sun v-if="colorMode === 'dark'" :size="15" :stroke-width="1.8" />
        <Moon v-else :size="15" :stroke-width="1.8" />
      </button>
      <button
        type="button"
        class="flex h-[32px] w-[32px] items-center justify-center rounded-lg border border-transparent text-muted hover:border-line hover:bg-surface hover:text-ink"
        title="外观与主题"
        aria-label="外观与主题"
        @click="router.push('/settings?tab=appearance')"
      >
        <Palette :size="15" :stroke-width="1.75" />
      </button>
    </div>
  </header>
</template>
