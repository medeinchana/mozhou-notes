<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Folder,
  LoaderCircle,
  RotateCcw,
  X,
} from 'lucide-vue-next'
import { useLibraryStore, type NoteSummary } from '@/stores/library'
import { currentTheme } from '@/design/themes'
import PaginationBar from '@/components/common/PaginationBar.vue'
import PlatformBadge from '@/components/common/PlatformBadge.vue'

const router = useRouter()
const library = useLibraryStore()
const page = ref(1)
const pageSize = 50
const collapsed = ref<Record<string, boolean>>({})
const brokenThumbs = ref<Record<string, boolean>>({})
const runningCount = computed(() => library.notes.filter(note => note.status === 'running').length)
const queuedCount = computed(() => library.notes.filter(note => note.status === 'pending').length)

onMounted(() => library.load())
watch(
  () => runningCount.value + queuedCount.value > 0,
  (active, _, onCleanup) => {
    if (!active) return
    const timer = window.setInterval(() => library.load(), 3000)
    onCleanup(() => window.clearInterval(timer))
  },
  { immediate: true },
)

/**
 * 任务页排序：单条视频置顶在前（最新在前），专题文件夹在后；确保新提交的单条任务一眼可见。
 */
const orderedAllTasks = computed<NoteSummary[]>(() => {
  const ungrouped = library.ungrouped
  const grouped = library.sortedGroups.flatMap(g => library.notesOfGroup(g.id))
  return [...ungrouped, ...grouped]
})

const totalPages = computed(() => Math.max(1, Math.ceil(orderedAllTasks.value.length / pageSize)))
const pagedTasks = computed(() =>
  orderedAllTasks.value.slice((page.value - 1) * pageSize, page.value * pageSize),
)
const pagedIds = computed(() => new Set(pagedTasks.value.map(n => n.id)))

const groups = computed(() => {
  const result: Array<{ key: string; name: string; notes: NoteSummary[] }> = []
  const ungrouped = library.ungrouped.filter(note => pagedIds.value.has(note.id))
  if (ungrouped.length) {
    result.push({ key: 'ungrouped', name: '单条视频（未分组）', notes: ungrouped })
  }
  for (const group of library.sortedGroups) {
    const notes = library.notesOfGroup(group.id).filter(note => pagedIds.value.has(note.id))
    if (notes.length) {
      result.push({ key: group.id, name: group.name, notes })
    }
  }
  return result
})

const allCollapsed = computed(() => groups.value.length > 0 && groups.value.every(group => collapsed.value[group.key]))

watch(totalPages, total => { if (page.value > total) page.value = total })

function groupTotal(groupKey: string): number {
  const gid = groupKey === 'ungrouped' ? null : groupKey
  return library.notes.filter(note => note.groupId === gid).length
}

function groupRunning(groupKey: string): number {
  const gid = groupKey === 'ungrouped' ? null : groupKey
  return library.notes.filter(note => note.groupId === gid && note.status === 'running').length
}

function toggleGroup(key: string) {
  collapsed.value[key] = !collapsed.value[key]
}

function toggleAll() {
  const target = !allCollapsed.value
  for (const group of groups.value) collapsed.value[group.key] = target
}

function taskStatusLabel(status: NoteSummary['status']): string {
  if (status === 'done') return '已完成'
  if (status === 'prepared') return '待写入'
  if (status === 'running') return '进行中'
  if (status === 'pending') return '排队中'
  return '失败'
}

function openTask(note: NoteSummary) {
  router.push(note.status === 'prepared' ? `/notes/${note.id}` : `/tasks/${note.id}`)
}
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div :class="currentTheme === 'shinchan' ? 'page-frame task-list-page' : 'atelier-home-canvas task-list-page'">
      <header class="library-heading flex flex-col justify-center gap-1.5">
        <div class="flex items-center gap-4">
          <h1 class="font-serif text-[26px] leading-tight font-bold text-ink sm:text-[32px]">任务</h1>
          <button
            v-if="groups.length"
            type="button"
            class="inline-flex h-9 items-center gap-1 rounded-lg px-2 text-xs font-medium text-muted transition-colors hover:bg-accent-soft hover:text-accent sm:text-[13px]"
            @click="toggleAll"
          >
            <span>{{ allCollapsed ? '全部展开' : '全部收起' }}</span>
            <ChevronDown v-if="allCollapsed" :size="14" />
            <ChevronUp v-else :size="14" />
          </button>
        </div>
        <p role="status" class="text-xs text-muted tabular-nums sm:text-sm">
          进行中 <strong class="text-accent">{{ runningCount }}</strong> · 排队 <strong class="text-ink-2">{{ queuedCount }}</strong> · 最多 3 并发
        </p>
      </header>

      <div v-if="!groups.length && !library.loading" class="mt-8 rounded-2xl border border-dashed border-line bg-surface/60 p-14 text-center text-[13.5px] text-muted">
        暂无任务记录
      </div>

      <!-- 分组任务卡片列表 -->
      <div class="mt-4 space-y-4">
        <section
          v-for="group in groups"
          :key="group.key"
          class="overflow-hidden rounded-2xl border border-line bg-surface shadow-2xs"
        >
          <!-- 鼠尾草绿分组头 -->
          <button
            type="button"
            class="flex w-full items-center gap-2 px-3 py-3 text-left transition-colors focus-visible:-outline-offset-2 sm:gap-2.5 sm:px-5"
            :aria-expanded="!collapsed[group.key]"
            :class="collapsed[group.key] ? 'bg-paper/75 hover:bg-surface-2/60' : 'border-b border-line-soft bg-accent-soft/50 hover:bg-accent-soft/70'"
            @click="toggleGroup(group.key)"
          >
            <component :is="collapsed[group.key] ? ChevronRight : ChevronDown" :size="16" class="shrink-0 text-ink-2" />
            <Folder :size="16" class="shrink-0 text-accent" />
            <span class="min-w-0 truncate font-serif text-[16px] font-bold text-ink" :title="group.name">{{ group.name }}</span>
            <span class="shrink-0 rounded-md bg-surface/85 px-2 py-0.5 text-[12px] font-medium text-muted tabular-nums">
              {{ groupTotal(group.key) }} 项
            </span>
            <span
              v-if="groupRunning(group.key)"
              class="zj-status-pill is-done"
            >
              {{ groupRunning(group.key) }} 运行中
            </span>
          </button>

          <div v-if="!collapsed[group.key]" class="divide-y divide-line-soft">
            <div v-for="note in group.notes" :key="note.id" class="px-3 py-3.5 transition-colors hover:bg-surface-2/40 sm:px-5">
              <button
                type="button"
                class="grid w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 text-left md:grid-cols-[minmax(0,1fr)_100px_130px_90px]"
                @click="openTask(note)"
              >
                <!-- 16:9 缩略图 + 任务标题 -->
                <span class="flex min-w-0 items-center gap-3.5 max-md:col-span-3">
                  <span class="relative h-[50px] w-[90px] shrink-0 overflow-hidden rounded-lg border border-line bg-[#182923]">
                    <img
                      v-if="note.coverUrl && !brokenThumbs[note.coverUrl]"
                      :src="note.coverUrl"
                      referrerpolicy="no-referrer"
                      alt=""
                      class="h-full w-full object-cover"
                      @error="brokenThumbs[note.coverUrl!] = true"
                    />
                    <span
                      v-else
                      aria-hidden="true"
                      class="flex h-full w-full items-center justify-center px-1.5 text-center font-serif text-[9.5px] text-white/80"
                    >
                      {{ note.title.slice(0, 10) }}
                    </span>
                    <span
                      v-if="note.duration && note.duration !== '--:--'"
                      class="absolute bottom-1 right-1 rounded bg-black/70 px-1 py-px font-mono text-[9.5px] text-white tabular-nums"
                    >
                      {{ note.duration }}
                    </span>
                  </span>
                  <span class="line-clamp-2 min-w-0 text-[14.5px] font-semibold wrap-anywhere text-ink" :title="note.title">{{ note.title }}</span>
                </span>

                <!-- 平台 -->
                <PlatformBadge class="max-w-[84px] text-[13px] text-ink-2" :platform="note.platform" :label="note.platformLabel || note.author" />

                <!-- 时间 -->
                <span class="text-[12px] text-muted tabular-nums md:text-[12.5px]">{{ note.relativeDate }}</span>

                <!-- 状态胶囊 -->
                <span class="flex justify-end">
                  <span v-if="note.status === 'done'" class="zj-status-pill is-done">
                    <Check :size="11.5" /> 已完成
                  </span>
                  <span v-else-if="note.status === 'running'" class="zj-status-pill is-done">
                    <LoaderCircle :size="11.5" class="animate-spin" /> 进行中
                  </span>
                  <span v-else-if="note.status === 'failed'" class="zj-status-pill is-fail">
                    <X :size="11.5" /> 失败
                  </span>
                  <span v-else class="zj-status-pill is-warn">
                    {{ taskStatusLabel(note.status) }}
                  </span>
                </span>
              </button>

              <div
                v-if="note.status === 'failed'"
                class="mt-3 flex items-center justify-between gap-2 rounded-xl bg-warning/10 px-3 py-2.5 text-[13px] md:ml-[104px]"
              >
                <div class="flex items-center gap-2 text-ink-2">
                  <AlertCircle :size="15" class="shrink-0 text-warning" />
                  <span>查看中断记录，调整设置后重试。</span>
                </div>
                <button
                  type="button"
                  class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg bg-accent px-3 text-[12.5px] font-semibold text-surface hover:bg-accent-hover"
                  @click.stop="openTask(note)"
                >
                  <RotateCcw :size="13" /> 重试设置
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>

      <PaginationBar
        v-if="totalPages > 1"
        v-model:page="page"
        :total-pages="totalPages"
        :total="orderedAllTasks.length"
        :page-size="pageSize"
      />
    </div>
  </div>
</template>
