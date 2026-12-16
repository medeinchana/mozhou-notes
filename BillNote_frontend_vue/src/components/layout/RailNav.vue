<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, type Component } from 'vue'
import { useRoute } from 'vue-router'
import {
  ArrowUpRight,
  BookOpen,
  Clapperboard,
  Home,
  ListChecks,
  Pencil,
  Settings,
} from 'lucide-vue-next'
import { currentTheme } from '@/design/themes'
import { api } from '@/services/api'
import { useLibraryStore } from '@/stores/library'

interface RailMenuEntry {
  to: string
  label: string
  icon: Component
  badge: number
  isActive: (currentPath: string) => boolean
}

const route = useRoute()
const library = useLibraryStore()

const transcriberSummary = ref('转写引擎')
const transcriberHealthy = ref(true)

const badgeCounters = computed(() => {
  let active = 0
  let prepared = 0
  for (const item of library.notes) {
    if (item.status === 'running' || item.status === 'pending') active += 1
    else if (item.status === 'prepared') prepared += 1
  }
  return { active, prepared }
})

const navEntries = computed<RailMenuEntry[]>(() => [
  {
    to: '/',
    label: '工作台',
    icon: Home,
    badge: 0,
    isActive: path => path === '/',
  },
  {
    to: '/library',
    label: '笔记库',
    icon: BookOpen,
    badge: badgeCounters.value.prepared,
    isActive: path => path.startsWith('/library') || path.startsWith('/notes'),
  },
  {
    to: '/media',
    label: '视频库',
    icon: Clapperboard,
    badge: 0,
    isActive: path => path.startsWith('/media'),
  },
  {
    to: '/tasks',
    label: '任务进度',
    icon: ListChecks,
    badge: badgeCounters.value.active,
    isActive: path => path.startsWith('/tasks'),
  },
])

function formatShortGpu(gpuName: string | null): string {
  return (gpuName || '')
    .replace(/^NVIDIA\s+GeForce\s+/i, '')
    .replace(/\s+Laptop\s+GPU$/i, '')
    .trim()
}

async function syncTranscriberBadge(): Promise<void> {
  try {
    const cfg = await api.getTranscriberConfig()
    if (cfg.transcriber_type === 'funasr') {
      transcriberHealthy.value = Boolean(cfg.funasr_ready)
      const shortGpu = formatShortGpu(cfg.gpu_name)
      transcriberSummary.value =
        cfg.cuda_available && shortGpu ? `${shortGpu} · FunASR` : 'FunASR 本地引擎'
      return
    }
    transcriberHealthy.value = !cfg.credential_errors?.[cfg.transcriber_type]
    transcriberSummary.value =
      cfg.available_types.find(opt => opt.value === cfg.transcriber_type)?.label ||
      cfg.transcriber_type
  } catch {
    transcriberHealthy.value = false
    transcriberSummary.value = '状态未知'
  }
}

onMounted(() => {
  void syncTranscriberBadge()
  window.addEventListener('transcriber-changed', syncTranscriberBadge)
})

onBeforeUnmount(() => {
  window.removeEventListener('transcriber-changed', syncTranscriberBadge)
})
</script>

<template>
  <aside class="study-sidebar" aria-label="侧边导航栏">
    <RouterLink to="/" class="study-brand" aria-label="墨舟笔记首页">
      <span class="study-brand-icon" aria-hidden="true">
        <Pencil v-if="currentTheme === 'shinchan'" :size="26" :stroke-width="1.75" />
        <img v-else src="/brand/mozhou.svg" alt="" width="22" height="22" />
      </span>
      <span class="sidebar-copy">
        <strong>墨舟笔记</strong>
        <small>{{ currentTheme === 'shinchan' ? '把灵感记下来' : 'Mozhou Knowledge Desk' }}</small>
      </span>
    </RouterLink>

    <nav class="study-nav" aria-label="主功能区">
      <RouterLink
        v-for="entry in navEntries"
        :key="entry.to"
        :to="entry.to"
        :title="entry.label"
        class="study-nav-link"
        :class="{ active: entry.isActive(route.path) }"
        :aria-current="entry.isActive(route.path) ? 'page' : undefined"
      >
        <component :is="entry.icon" :size="16" :stroke-width="1.85" />
        <span class="sidebar-copy">{{ entry.label }}</span>
        <span v-if="entry.badge > 0" class="nav-count-pill sidebar-copy">
          {{ entry.badge }}
        </span>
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
        <RouterLink to="/library">
          翻翻我的笔记 <ArrowUpRight :size="13" />
        </RouterLink>
      </div>

      <RouterLink
        v-else
        to="/settings?tab=transcriber"
        class="sidebar-engine-pill sidebar-copy"
        title="查看本地转写引擎与硬件状态"
      >
        <span
          class="sidebar-engine-dot"
          :class="{ 'is-warn': !transcriberHealthy }"
          aria-hidden="true"
        />
        <span class="min-w-0 flex-1 truncate font-medium">{{ transcriberSummary }}</span>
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
