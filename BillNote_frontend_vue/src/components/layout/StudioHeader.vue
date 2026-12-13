<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { BookOpen, Cpu, Film, FolderClosed, LayoutDashboard, ListChecks, Moon, Search, Settings, Sun } from 'lucide-vue-next'
import { useLibraryStore } from '@/stores/library'
import { colorMode, toggleColorMode } from '@/design/themes'
import { api } from '@/services/api'
import GlobalSearchModal from '@/components/common/GlobalSearchModal.vue'

const route = useRoute()
const library = useLibraryStore()

const searchModalOpen = ref(false)
const engineLabel = ref('转写引擎')
const engineReady = ref<boolean | null>(null)
const engineTitle = computed(() => {
  const status = engineReady.value === null ? '' : engineReady.value ? '已就绪' : '未就绪'
  return ['转写设置', engineLabel.value, status].filter(Boolean).join(' · ')
})

const activeTaskCount = computed(() =>
  library.notes.filter(n => n.status === 'running' || n.status === 'pending').length,
)

const navItems = computed(() => [
  { to: '/', label: '工作台', icon: LayoutDashboard, badge: 0, match: (p: string) => p === '/' },
  {
    to: '/library',
    label: '笔记库',
    icon: BookOpen,
    badge: 0,
    match: (p: string) => p.startsWith('/library') || p.startsWith('/notes'),
  },
  { to: '/media', label: '视频库', icon: Film, badge: 0, match: (p: string) => p.startsWith('/media') },
  {
    to: '/tasks',
    label: '任务',
    icon: ListChecks,
    badge: activeTaskCount.value,
    match: (p: string) => p.startsWith('/tasks'),
  },
])

function onGlobalKey(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    if (!event.repeat) searchModalOpen.value = !searchModalOpen.value
  }
}

async function refreshEngine() {
  try {
    const cfg = await api.getTranscriberConfig()
    if (cfg.transcriber_type === 'funasr') {
      engineReady.value = Boolean(cfg.funasr_ready)
      const gpu = (cfg.gpu_name || '')
        .replace(/^NVIDIA\s+GeForce\s+/i, '')
        .replace(/\s+Laptop\s+GPU$/i, '')
        .trim()
      engineLabel.value = cfg.cuda_available && gpu ? gpu : 'FunASR'
    } else {
      engineLabel.value = cfg.available_types.find(item => item.value === cfg.transcriber_type)?.label ?? cfg.transcriber_type
      engineReady.value = cfg.credential_errors?.[cfg.transcriber_type] ? false : null
    }
  } catch {
    engineLabel.value = '状态未知'
  }
}

onMounted(() => {
  if (!library.loaded) void library.load()
  window.addEventListener('keydown', onGlobalKey)
  window.addEventListener('transcriber-changed', refreshEngine)
  void refreshEngine()
})
onUnmounted(() => {
  window.removeEventListener('keydown', onGlobalKey)
  window.removeEventListener('transcriber-changed', refreshEngine)
})
</script>

<template>
  <header class="atelier-header" :class="{ 'is-compact': route.name === 'note' || route.name === 'settings' }">
    <div class="atelier-header-inner">
      <RouterLink to="/" class="atelier-brand" aria-label="墨舟笔记首页" title="墨舟笔记">
        <img src="/brand/mozhou.svg" alt="" width="40" height="40" />
        <span>墨舟笔记</span>
      </RouterLink>

      <button
        type="button"
        class="atelier-search-trigger"
        aria-label="打开搜索，快捷键 Ctrl K"
        aria-keyshortcuts="Control+k Meta+k"
        aria-haspopup="dialog"
        :aria-expanded="searchModalOpen"
        title="搜索笔记 (Ctrl K)"
        @click="searchModalOpen = true"
      >
        <Search :size="17" />
        <span>搜索笔记</span>
        <kbd>Ctrl K</kbd>
      </button>

      <nav class="atelier-nav" aria-label="主导航">
        <RouterLink
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="atelier-nav-link"
          :class="{ 'is-active': item.match(route.path) }"
          :aria-current="item.match(route.path) ? 'page' : undefined"
          :title="item.label"
          :aria-label="item.label"
        >
          <component :is="item.icon" :size="19" :stroke-width="1.8" aria-hidden="true" />
          <span>{{ item.label }}</span>
          <small v-if="item.badge" class="atelier-nav-badge">{{ item.badge > 99 ? '99+' : item.badge }}</small>
        </RouterLink>
      </nav>

      <nav v-if="library.groups.length" class="atelier-topics" aria-label="专题目录">
        <h2>我的专题</h2>
        <RouterLink
          v-for="group in library.sortedGroups"
          :key="group.id"
          :to="{ name: 'library', query: { group: group.id } }"
          :class="{ 'is-active': route.name === 'library' && route.query.group === group.id }"
          :title="group.name"
          :aria-current="route.name === 'library' && route.query.group === group.id ? 'page' : undefined"
        >
          <FolderClosed :size="17" :stroke-width="1.7" aria-hidden="true" />
          <span class="truncate">{{ group.name }}</span>
        </RouterLink>
      </nav>

      <div class="atelier-tools">
        <RouterLink to="/settings?tab=transcriber" class="atelier-hw-status" :title="engineTitle" :aria-label="engineTitle">
          <Cpu :size="18" :stroke-width="1.8" />
          <span class="truncate">{{ engineLabel }}</span>
          <i :class="{ ready: engineReady === true, warn: engineReady === false }" aria-hidden="true" />
        </RouterLink>
        <RouterLink
          to="/settings"
          class="atelier-settings"
          :class="{ 'is-active': route.name === 'settings' }"
          title="设置"
          aria-label="设置"
        >
          <Settings :size="19" :stroke-width="1.8" />
          <span>设置</span>
        </RouterLink>
        <button
          type="button"
          :title="colorMode === 'dark' ? '切换浅色模式' : '切换深色模式'"
          :aria-label="colorMode === 'dark' ? '切换浅色模式' : '切换深色模式'"
          :aria-pressed="colorMode === 'dark'"
          @click="toggleColorMode"
        >
          <Sun v-if="colorMode === 'dark'" :size="18" />
          <Moon v-else :size="18" />
        </button>
      </div>
    </div>

    <GlobalSearchModal :open="searchModalOpen" @close="searchModalOpen = false" />
  </header>
</template>
