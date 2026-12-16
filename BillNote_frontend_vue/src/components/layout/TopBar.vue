<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Moon, Palette, Search, Sun, X } from 'lucide-vue-next'
import { colorMode, toggleColorMode } from '@/design/themes'
import { useLibraryStore } from '@/stores/library'

const route = useRoute()
const router = useRouter()
const library = useLibraryStore()

const quickQuery = ref('')
const quickInputEl = ref<HTMLInputElement | null>(null)

const breadcrumbLabel = computed(() => {
  if (route.name === 'note') {
    const targetId = String(route.params.id || '')
    return library.getNoteById(targetId)?.title || '笔记详情'
  }
  if (route.path === '/') return '工作台'
  return typeof route.meta.crumb === 'string' ? route.meta.crumb : '墨舟笔记'
})

function submitQuickSearch(): void {
  const q = quickQuery.value.trim()
  void router.push({ name: 'search', query: q ? { q } : {} })
}

function clearOrBlurSearch(): void {
  if (quickQuery.value) {
    quickQuery.value = ''
  } else {
    quickInputEl.value?.blur()
  }
}

function handleWindowShortcut(event: KeyboardEvent): void {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    if (document.activeElement === quickInputEl.value) {
      submitQuickSearch()
    } else {
      quickInputEl.value?.focus()
      quickInputEl.value?.select()
    }
    return
  }
  if (event.key === '/' && document.activeElement !== quickInputEl.value) {
    const tag = (event.target as HTMLElement | null)?.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
    event.preventDefault()
    quickInputEl.value?.focus()
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleWindowShortcut)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleWindowShortcut)
})
</script>

<template>
  <header class="glass-topbar study-topbar relative flex h-[52px] shrink-0 items-center justify-between px-7">
    <div class="topbar-crumb truncate text-[13px] font-medium text-muted" :title="breadcrumbLabel">
      {{ breadcrumbLabel }}
    </div>

    <div class="topbar-actions flex items-center gap-2">
      <div class="topbar-search flex h-[32px] w-[252px] items-center gap-2 px-3 text-[12.5px] text-muted">
        <Search :size="13.5" :stroke-width="1.85" class="shrink-0 text-faint" />
        <input
          ref="quickInputEl"
          v-model="quickQuery"
          type="search"
          class="min-w-0 flex-1 bg-transparent text-ink outline-none placeholder:text-faint"
          placeholder="检索笔记或专题…"
          aria-label="检索笔记"
          @keydown.enter="submitQuickSearch"
          @keydown.esc.prevent="clearOrBlurSearch"
        />
        <button
          v-if="quickQuery"
          type="button"
          class="shrink-0 text-faint hover:text-ink"
          aria-label="清空输入"
          @click="quickQuery = ''; quickInputEl?.focus()"
        >
          <X :size="12.5" />
        </button>
        <button
          v-else
          type="button"
          class="shrink-0 cursor-pointer rounded-md border border-line bg-paper px-1.5 py-0.5 font-mono text-[10px] leading-none text-faint hover:border-accent/40 hover:text-ink"
          aria-label="打开搜索 (Ctrl K)"
          @click="submitQuickSearch"
        >
          Ctrl K
        </button>
      </div>

      <button
        type="button"
        class="flex h-[32px] w-[32px] items-center justify-center rounded-lg border border-transparent text-muted transition-colors hover:border-line hover:bg-surface hover:text-ink"
        :title="colorMode === 'dark' ? '切换浅色纸感' : '切换深色护眼'"
        :aria-label="colorMode === 'dark' ? '切换浅色纸感' : '切换深色护眼'"
        :aria-pressed="colorMode === 'dark'"
        @click="toggleColorMode"
      >
        <Sun v-if="colorMode === 'dark'" :size="15" :stroke-width="1.8" />
        <Moon v-else :size="15" :stroke-width="1.8" />
      </button>

      <button
        type="button"
        class="flex h-[32px] w-[32px] items-center justify-center rounded-lg border border-transparent text-muted transition-colors hover:border-line hover:bg-surface hover:text-ink"
        title="外观与主题"
        aria-label="外观与主题"
        @click="router.push('/settings?tab=appearance')"
      >
        <Palette :size="15" :stroke-width="1.75" />
      </button>
    </div>
  </header>
</template>
