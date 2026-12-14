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
  ListChecks,
  LoaderCircle,
  RotateCcw,
  Trash2,
  X,
} from 'lucide-vue-next'
import { canDeleteTask, useLibraryStore, type NoteSummary } from '@/stores/library'
import { currentTheme } from '@/design/themes'
import DeleteTasksDialog from '@/components/note/DeleteTasksDialog.vue'
import PaginationBar from '@/components/common/PaginationBar.vue'
import PlatformBadge from '@/components/common/PlatformBadge.vue'

const router = useRouter()
const library = useLibraryStore()
const page = ref(1)
const scrollRoot = ref<HTMLElement>()
const pageSize = 50
const collapsed = ref<Record<string, boolean>>({})
const brokenThumbs = ref<Record<string, boolean>>({})
const deleteDialog = ref<InstanceType<typeof DeleteTasksDialog>>()
const selecting = ref(false)
const selected = ref(new Set<string>())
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

const groups = computed(() => [
  { key: 'ungrouped', name: '单条笔记（未分组）', all: library.ungrouped },
  ...library.sortedGroups.map(group => ({ key: group.id, name: group.name, all: library.notesOfGroup(group.id) })),
].map(group => ({
  ...group,
  notes: group.all.filter(note => pagedIds.value.has(note.id)),
  eligible: group.all.filter(canDeleteTask),
})).filter(group => group.notes.length || (group.key !== 'ungrouped' && !group.all.length && page.value === 1)))

const pageEligible = computed(() => pagedTasks.value.filter(canDeleteTask))
const selectedTasks = computed(() => orderedAllTasks.value.filter(note => selected.value.has(note.id) && canDeleteTask(note)))

const allCollapsed = computed(() => groups.value.length > 0 && groups.value.every(group => collapsed.value[group.key]))

watch(totalPages, total => { if (page.value > total) page.value = total })
watch(page, () => scrollRoot.value?.scrollTo(0, 0))
watch(orderedAllTasks, () => {
  if (selected.value.size) selected.value = new Set(selectedTasks.value.map(note => note.id))
})

function exitSelection() {
  selecting.value = false
  selected.value.clear()
}

function allSelected(notes: NoteSummary[]) {
  return notes.length > 0 && notes.every(note => selected.value.has(note.id))
}

function someSelected(notes: NoteSummary[]) {
  return !allSelected(notes) && notes.some(note => selected.value.has(note.id))
}

function toggleSelection(notes: NoteSummary[]) {
  const clear = allSelected(notes)
  for (const note of notes) {
    if (clear) selected.value.delete(note.id)
    else selected.value.add(note.id)
  }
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
  if (selecting.value) {
    if (canDeleteTask(note)) toggleSelection([note])
    return
  }
  router.push(note.status === 'prepared' ? `/notes/${note.id}` : `/tasks/${note.id}`)
}
</script>

<template>
  <div ref="scrollRoot" class="h-full overflow-y-auto">
    <div :class="currentTheme === 'shinchan' ? 'page-frame task-list-page' : 'atelier-home-canvas task-list-page'">
      <header class="library-heading flex flex-col justify-center gap-1.5">
        <div class="flex flex-wrap items-center gap-2 sm:gap-4">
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
          <button
            v-if="orderedAllTasks.length || selecting"
            type="button"
            class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-surface px-3 text-[13px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent"
            :aria-pressed="selecting"
            @click="selecting ? exitSelection() : selecting = true"
          >
            <component :is="selecting ? X : ListChecks" :size="15" />
            {{ selecting ? '退出多选' : '批量删除' }}
          </button>
        </div>
        <p role="status" class="text-xs text-muted tabular-nums sm:text-sm">
          进行中 <strong class="text-accent">{{ runningCount }}</strong> · 排队 <strong class="text-ink-2">{{ queuedCount }}</strong> · 最多 {{ library.taskLimits.concurrency }} 并发
        </p>
      </header>

      <div v-if="selecting" class="sticky top-0 z-10 mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-line bg-surface px-3 py-2 text-[13px] shadow-sm sm:px-5">
        <label class="flex h-9 cursor-pointer items-center gap-2">
          <input
            type="checkbox" class="size-4 accent-accent"
            :checked="allSelected(pageEligible)" :indeterminate="someSelected(pageEligible)"
            :disabled="!pageEligible.length" @change="toggleSelection(pageEligible)"
          />
          全选本页
        </label>
        <span class="text-muted" role="status">已选 <strong class="text-accent">{{ selectedTasks.length }}</strong> 项</span>
        <span class="text-xs text-muted max-md:hidden">勾选文件夹可跨页选择，自动跳过排队和进行中的任务</span>
        <button
          type="button"
          class="ml-auto inline-flex h-9 items-center gap-1.5 rounded-lg bg-[#b4372f] px-3 font-semibold text-white hover:bg-[#982f28] disabled:opacity-45"
          :disabled="!selectedTasks.length"
          @click="deleteDialog?.openSelection(selectedTasks)"
        >
          <Trash2 :size="14" /> 删除所选
        </button>
      </div>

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
          <div
            class="flex items-center gap-2 px-3 sm:gap-3 sm:px-5"
            :class="collapsed[group.key] || !group.all.length ? 'bg-paper/75' : 'border-b border-line-soft bg-accent-soft/50'"
          >
            <input
              v-if="selecting" type="checkbox" class="size-4 shrink-0 cursor-pointer accent-accent"
              :aria-label="`跨页全选${group.name}中可删除的任务`"
              :checked="allSelected(group.eligible)" :indeterminate="someSelected(group.eligible)"
              :disabled="!group.eligible.length" @change="toggleSelection(group.eligible)"
            />
            <button
              type="button"
              class="flex min-w-0 flex-1 items-center gap-2 py-3 text-left transition-colors focus-visible:-outline-offset-2 sm:gap-2.5"
              :aria-expanded="!collapsed[group.key]"
              :disabled="!group.all.length"
              @click="toggleGroup(group.key)"
            >
              <component :is="collapsed[group.key] ? ChevronRight : ChevronDown" :size="16" class="shrink-0 text-ink-2" />
              <Folder :size="16" class="shrink-0 text-accent" />
              <span class="min-w-0 truncate font-serif text-[16px] font-bold text-ink" :title="group.name">{{ group.name }}</span>
              <span class="shrink-0 rounded-md bg-surface/85 px-2 py-0.5 text-[12px] font-medium text-muted tabular-nums">
                <template v-if="selecting">{{ group.eligible.filter(n => selected.has(n.id)).length }} / </template>
                {{ group.all.length }} 项
              </span>
              <span v-if="group.eligible.length < group.all.length" class="zj-status-pill is-done shrink-0 max-sm:hidden!">
                {{ group.all.length - group.eligible.length }} 处理中
              </span>
            </button>
            <span v-if="selecting && group.notes.length < group.all.length" class="shrink-0 text-xs text-muted">跨页选择</span>
            <button
              v-if="!selecting && group.key !== 'ungrouped'"
              type="button" class="task-delete"
              :aria-label="`删除文件夹「${group.name}」`"
              :disabled="group.eligible.length !== group.all.length"
              :title="group.eligible.length !== group.all.length ? '文件夹内还有任务正在处理，可用批量删除清理其他任务' : '删除整个文件夹和其中所有任务、笔记'"
              @click="deleteDialog?.open(group.all, { id: group.key, name: group.name })"
            >
              <Trash2 :size="14" /> 删除文件夹
            </button>
          </div>

          <div v-if="!collapsed[group.key]" class="divide-y divide-line-soft">
            <div
              v-for="note in group.notes" :key="note.id"
              class="grid items-center gap-x-2 px-3 py-3.5 transition-colors hover:bg-surface-2/40 sm:gap-x-3 sm:px-5"
              :class="[selecting ? 'grid-cols-[auto_minmax(0,1fr)]' : 'grid-cols-[minmax(0,1fr)_auto]', { 'bg-accent-soft/40': selected.has(note.id) }]"
            >
              <input
                v-if="selecting" v-model="selected" type="checkbox"
                class="size-4 cursor-pointer accent-accent disabled:cursor-not-allowed"
                :value="note.id" :disabled="!canDeleteTask(note)" :aria-label="`选择任务「${note.title}」`"
              />
              <button
                type="button"
                class="grid min-w-0 grid-cols-[minmax(0,auto)_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-2 text-left disabled:opacity-60 sm:gap-x-3 md:grid-cols-[minmax(0,1fr)_96px_110px_80px]"
                :disabled="selecting && !canDeleteTask(note)"
                :aria-pressed="selecting ? selected.has(note.id) : undefined"
                @click="openTask(note)"
              >
                <!-- 16:9 缩略图 + 任务标题 -->
                <span class="flex min-w-0 items-center gap-2.5 max-md:col-span-3 sm:gap-3.5">
                  <span class="relative h-[40px] w-[70px] shrink-0 overflow-hidden rounded-lg border border-line bg-[#182923] sm:h-[50px] sm:w-[90px]">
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
                <PlatformBadge
                  class="max-w-[84px] text-[13px] text-ink-2 max-[380px]:[&>span:last-child]:hidden"
                  :platform="note.platform" :label="note.platformLabel || note.author" :aria-label="note.platformLabel || note.author"
                />

                <!-- 时间 -->
                <span class="truncate text-[12px] text-muted tabular-nums md:text-[12.5px]">{{ note.relativeDate }}</span>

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

              <button
                v-if="!selecting" type="button" class="task-delete"
                :disabled="!canDeleteTask(note)" :aria-label="`删除任务「${note.title}」`"
                :title="canDeleteTask(note) ? '删除任务和对应笔记' : '任务结束后可删除'"
                @click="deleteDialog?.open([note])"
              >
                <Trash2 :size="15" /> 删除
              </button>

              <div
                v-if="note.status === 'failed' && !selecting"
                class="col-span-2 mt-3 flex items-center justify-between gap-2 rounded-xl bg-warning/10 px-3 py-2.5 text-[13px] md:ml-[104px]"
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
      <DeleteTasksDialog ref="deleteDialog" @deleted="exitSelection" />
    </div>
  </div>
</template>

<style scoped>
.task-delete {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  gap: 5px;
  min-height: 36px;
  padding: 0 8px;
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 500;
  white-space: nowrap;
  color: var(--color-muted);
  transition: color .15s, background .15s;
}
.task-delete:disabled { opacity: .45; cursor: not-allowed; }
.task-delete:enabled:is(:hover, :focus-visible) { color: #b4372f; background: #dc262611; }
[data-color-mode='dark'] .task-delete:enabled:is(:hover, :focus-visible) { color: #f59790; }
</style>
