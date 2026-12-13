<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { BookOpen, Clapperboard, ListChecks, Home, Pencil, Settings, ArrowUpRight } from 'lucide-vue-next'
import { currentTheme } from '@/design/themes'
import { useLibraryStore } from '@/stores/library'
import { api } from '@/services/api'

const route = useRoute()
const library = useLibraryStore()

const engineText = ref('转写引擎')
const engineReady = ref(true)

const activeTaskCount = computed(() =>
  library.notes.filter(n => n.status === 'running' || n.status === 'pending').length,
)
const preparedCount = computed(() =>
  library.notes.filter(n => n.status === 'prepared').length,
)

const items = computed(() => [
  { to: '/', label: '工作台', icon: Home, badge: 0, match: (path: string) => path === '/' },
  {
    to: '/library',
    label: '笔记库',
    icon: BookOpen,
    badge: preparedCount.value,
    match: (path: string) => path.startsWith('/library') || path.startsWith('/notes'),
  },
  { to: '/media', label: '视频库', icon: Clapperboard, badge: 0, match: (path: string) => path.startsWith('/media') },
  {
    to: '/tasks',
    label: '任务进度',
    icon: ListChecks,
    badge: activeTaskCount.value,
    match: (path: string) => path.startsWith('/tasks'),
  },
])

async function refreshEngine() {
  try {
    const cfg = await api.getTranscriberConfig()
    if (cfg.transcriber_type === 'funasr') {
      engineReady.value = Boolean(cfg.funasr_ready)
      const gpu = (cfg.gpu_name || '').replace(/^NVIDIA\s+GeForce\s+/i, '').replace(/\s+Laptop\s+GPU$/i, '').trim()
      engineText.value = cfg.cuda_available && gpu ? `${gpu} · FunASR` : 'FunASR 本地引擎'
    } else {
      engineReady.value = !cfg.credential_errors?.[cfg.transcriber_type]
      engineText.value = cfg.available_types.find(i => i.value === cfg.transcriber_type)?.label || cfg.transcriber_type
    }
  } catch {
    engineReady.value = false
    engineText.value = '状态未知'
  }
}
onMounted(() => {
  void refreshEngine()
  window.addEventListener('transcriber-changed', refreshEngine)
})
onUnmounted(() => window.removeEventListener('transcriber-changed', refreshEngine))
</script>

<template>
  <aside class="study-sidebar">
    <RouterLink to="/" class="study-brand" aria-label="墨舟笔记首页">
      <span class="study-brand-icon" aria-hidden="true">
        <Pencil v-if="currentTheme === 'shinchan'" :size="28" :stroke-width="1.7" />
        <svg v-else width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H12v18H6.5A2.5 2.5 0 0 1 4 18.5v-13Z" />
          <path d="M20 5.5A2.5 2.5 0 0 0 17.5 3H12v18h5.5a2.5 2.5 0 0 0 2.5-2.5v-13Z" />
          <path d="M15.5 8h1.5" />
          <path d="M15.5 11.5h1.5" />
        </svg>
      </span>
      <span class="sidebar-copy">
        <strong>墨舟笔记</strong>
        <small v-if="currentTheme === 'shinchan'">把灵感记下来</small>
        <small v-else>Video Knowledge Studio</small>
      </span>
    </RouterLink>

    <nav class="study-nav" aria-label="主导航">
      <RouterLink
        v-for="item in items"
        :key="item.to"
        :to="item.to"
        :title="item.label"
        class="study-nav-link"
        :class="{ active: item.match(route.path) }"
        :aria-current="item.match(route.path) ? 'page' : undefined"
      >
        <component :is="item.icon" :size="16" :stroke-width="1.85" />
        <span class="sidebar-copy">{{ item.label }}</span>
        <span v-if="item.badge > 0" class="nav-count-pill sidebar-copy">{{ item.badge }}</span>
      </RouterLink>
    </nav>

    <div class="sidebar-bottom">
      <div v-if="currentTheme === 'shinchan'" class="sidebar-note sidebar-copy">
        <img
          class="shinchan-shiro"
          src="/illustrations/shiro-book-v2.png"
          alt="小白趴在书本上休息"
          width="240"
          height="165"
        />
        <p>
          学一点，记一点。
          <span>每一次积累，都算数。</span>
        </p>
        <RouterLink to="/library">翻翻我的笔记 <ArrowUpRight :size="13" /></RouterLink>
      </div>

      <RouterLink
        v-else
        to="/settings?tab=transcriber"
        class="sidebar-engine-pill sidebar-copy"
        title="查看本地转写引擎与硬件状态"
      >
        <span class="sidebar-engine-dot" :class="{ 'is-warn': !engineReady }" aria-hidden="true" />
        <span class="min-w-0 flex-1 truncate font-medium">{{ engineText }}</span>
      </RouterLink>

      <RouterLink
        to="/settings"
        class="study-nav-link"
        :class="{ active: route.path === '/settings' }"
        :aria-current="route.path === '/settings' ? 'page' : undefined"
        title="设置"
      >
        <Settings :size="16" :stroke-width="1.85" />
        <span class="sidebar-copy">设置</span>
      </RouterLink>
    </div>
  </aside>
</template>
