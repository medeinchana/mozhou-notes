<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft, ArrowRight, AudioLines, BookOpen, Braces, Check, CircleCheck, CircleX, ChevronDown,
  Clock3, Feather, FileText, Image, ListChecks, LoaderCircle, NotebookPen, ScanLine,
  ScrollText, Sparkles, Trash2, Type, Video,
} from 'lucide-vue-next'
import { canDeleteTask, useLibraryStore } from '@/stores/library'
import { api, type TaskStatus } from '@/services/api'
import { cleanNoteTitle } from '@/utils/note'
import RetryTaskForm from '@/components/note/RetryTaskForm.vue'
import DeleteTasksDialog from '@/components/note/DeleteTasksDialog.vue'

const route = useRoute()
const router = useRouter()
const deleteDialog = ref<InstanceType<typeof DeleteTasksDialog>>()
const library = useLibraryStore()
const taskId = computed(() => String(route.params.id))
const isDemo = computed(() => ['demo', 'prob-6', 'tcp', 'english-3'].includes(taskId.value))
const note = computed(() => library.notes.find(n => n.id === taskId.value))
const task = ref<TaskStatus>()
const loadError = ref('')
const rawLogs = ref(false)
const retryOpen = ref(false)
const logPanel = ref<HTMLElement>()
const logs = computed(() => task.value?.logs || [])
const contentKind = computed<'article' | 'gallery' | 'audio' | 'video' | 'unknown'>(() => {
  const explicit = task.value?.content_kind
  if (explicit === 'article' || explicit === 'gallery' || explicit === 'audio' || explicit === 'video') {
    return explicit
  }
  if (task.value?.is_image_post) return 'gallery'
  const rawInfo = task.value?.result?.audio_meta?.raw_info
  if (rawInfo?.is_image_post) {
    return rawInfo.media_kind === 'article' ? 'article' : 'gallery'
  }
  if (rawInfo?.is_audio_only) return 'audio'

  const src = (task.value?.source_url || '').toLowerCase()
  const plat = (task.value?.platform || note.value?.platform || '').toLowerCase()
  if (plat === 'wechat' || src.includes('mp.weixin.qq.com') || (plat === 'x' && src.includes('/article/'))) {
    return 'article'
  }
  if (
    (plat === 'douyin' && (src.includes('/note/') || src.includes('/slides/'))) ||
    /\.(?:jpe?g|png|webp|avif|heic|gif|gallery\.json)(?:[?#]|$)/.test(src)
  ) {
    return 'gallery'
  }
  if (/\.(?:mp3|m4a|wav|flac|aac|ogg)(?:[?#]|$)/.test(src)) return 'audio'
  if (
    ['bilibili', 'youtube', 'kuaishou', 'tiktok', 'hls'].includes(plat) ||
    (plat === 'douyin' && src.includes('/video/')) ||
    /\.(?:mp4|mkv|webm|mov|flv|m3u8)(?:[?#]|$)/.test(src)
  ) {
    return 'video'
  }
  return 'unknown'
})

const fallbackTitle = computed(() => {
  if (contentKind.value === 'article') return '图文长文笔记'
  if (contentKind.value === 'gallery') return '图文笔记'
  if (contentKind.value === 'audio') return '音频笔记'
  if (contentKind.value === 'unknown') return '内容笔记'
  return '视频笔记'
})

const sourceKindIcon = computed(() => {
  if (contentKind.value === 'article') return FileText
  if (contentKind.value === 'gallery') return Image
  if (contentKind.value === 'audio') return AudioLines
  return Video
})

const title = computed(() => note.value?.title || (task.value?.result?.audio_meta?.title ? cleanNoteTitle(task.value.result.audio_meta.title) : fallbackTitle.value))

const labels = computed<Record<string, string>>(() => {
  if (contentKind.value === 'article') {
    return {
      PENDING: '排队中', PARSING: '解析长文', DOWNLOADING: '提取正文与配图',
      TRANSCRIBING: '解析段落结构', VISUAL_ANALYZING: '多模态读图', SUMMARIZING: '生成图文笔记',
      FORMATTING: '整理排版', SAVING: '保存笔记', PREPARED: '素材已就绪',
      SUCCESS: '已完成', FAILED: '任务失败',
    }
  }
  if (contentKind.value === 'gallery') {
    return {
      PENDING: '排队中', PARSING: '解析图文', DOWNLOADING: '下载无损原图',
      TRANSCRIBING: '提取配文段落', VISUAL_ANALYZING: '多模态读图', SUMMARIZING: '生成图文笔记',
      FORMATTING: '整理排版', SAVING: '保存笔记', PREPARED: '素材已就绪',
      SUCCESS: '已完成', FAILED: '任务失败',
    }
  }
  if (contentKind.value === 'audio') {
    return {
      PENDING: '排队中', PARSING: '解析音频', DOWNLOADING: '准备音轨',
      TRANSCRIBING: '语音转写', VISUAL_ANALYZING: '画面识别', SUMMARIZING: '生成笔记',
      FORMATTING: '整理排版', SAVING: '保存笔记', PREPARED: '素材已就绪',
      SUCCESS: '已完成', FAILED: '任务失败',
    }
  }
  if (contentKind.value === 'unknown') {
    return {
      PENDING: '排队中', PARSING: '解析链接', DOWNLOADING: '获取内容资源',
      TRANSCRIBING: '语音转写', VISUAL_ANALYZING: '配图与画面识别', SUMMARIZING: '生成笔记',
      FORMATTING: '整理排版', SAVING: '保存笔记', PREPARED: '素材已就绪',
      SUCCESS: '已完成', FAILED: '任务失败',
    }
  }
  return {
    PENDING: '排队中', PARSING: '解析视频', DOWNLOADING: '下载音频',
    TRANSCRIBING: '语音转写', VISUAL_ANALYZING: '画面识别', SUMMARIZING: '生成笔记',
    FORMATTING: '整理排版', SAVING: '保存笔记', PREPARED: '素材已就绪',
    SUCCESS: '已完成', FAILED: '任务失败',
  }
})
const status = computed(() => {
  if (task.value?.status) return task.value.status
  const fallback = { done: 'SUCCESS', prepared: 'PREPARED', failed: 'FAILED', pending: 'PENDING', running: '' }
  return note.value ? fallback[note.value.status] : ''
})
const isDone = computed(() => status.value === 'SUCCESS')
const isPrepared = computed(() => status.value === 'PREPARED')
const isFailed = computed(() => status.value === 'FAILED')
const running = computed(() => !isDone.value && !isPrepared.value && !isFailed.value)

// 重试沿用任务编号，进度只使用最近一轮的记录，日志保留全部历史。
const attempt = computed(() => {
  const start = logs.value.map(entry => entry.status).lastIndexOf('PENDING')
  return logs.value.slice(Math.max(start, 0))
})
const latest = computed(() => attempt.value.at(-1))
const stages = computed(() => {
  const steps =
    contentKind.value === 'article'
      ? [
          { key: 'PARSING', icon: ScanLine, detail: '识别长文页面、标题与作者信息' },
          { key: 'DOWNLOADING', icon: FileText, detail: '提取完整正文排版、代码块与高清配图' },
          { key: 'VISUAL_ANALYZING', icon: Image, detail: '拼接 2×2 接触表并识别图表与截图细节', optional: true },
          { key: 'SUMMARIZING', icon: Feather, detail: '融合正文与配图信息，提炼结构化知识' },
          { key: 'FORMATTING', icon: Type, detail: '整理笔记结构与格式', optional: true },
          { key: 'SAVING', icon: NotebookPen, detail: '写入笔记库与检索索引' },
        ]
      : contentKind.value === 'gallery'
        ? [
            { key: 'PARSING', icon: ScanLine, detail: '识别图文帖信息、配文与图集列表' },
            { key: 'DOWNLOADING', icon: Image, detail: '并发抓取无损高清原图与实况素材' },
            { key: 'VISUAL_ANALYZING', icon: Sparkles, detail: '合成 2×2 原图接触表，深度识别图中文字与结构', optional: true },
            { key: 'SUMMARIZING', icon: Feather, detail: '结合配图干货与原文，生成结构化图文笔记' },
            { key: 'FORMATTING', icon: Type, detail: '整理笔记结构与格式', optional: true },
            { key: 'SAVING', icon: NotebookPen, detail: '写入笔记库与检索索引' },
          ]
        : contentKind.value === 'audio'
          ? [
              { key: 'PARSING', icon: ScanLine, detail: '读取音频文件元信息' },
              { key: 'DOWNLOADING', icon: AudioLines, detail: '准备待转写音频流' },
              { key: 'TRANSCRIBING', icon: FileText, detail: '将语音转为带时间戳的文字' },
              { key: 'SUMMARIZING', icon: Feather, detail: '梳理内容，提炼知识要点' },
              { key: 'FORMATTING', icon: Type, detail: '整理笔记结构与格式', optional: true },
              { key: 'SAVING', icon: NotebookPen, detail: '写入笔记库与检索索引' },
            ]
          : contentKind.value === 'unknown'
            ? [
                { key: 'PARSING', icon: ScanLine, detail: '识别内容类型（图文 / 长文 / 视频）与页面信息' },
                { key: 'DOWNLOADING', icon: FileText, detail: '抓取页面正文、配图或音视频资源' },
                { key: 'TRANSCRIBING', icon: AudioLines, detail: '将语音转为带时间戳的文字', optional: true },
                { key: 'VISUAL_ANALYZING', icon: Image, detail: '提取并识别关键画面或图文原图', optional: true },
                { key: 'SUMMARIZING', icon: Feather, detail: '梳理内容，提炼知识要点' },
                { key: 'FORMATTING', icon: Type, detail: '整理笔记结构与格式', optional: true },
                { key: 'SAVING', icon: NotebookPen, detail: '写入笔记库与检索索引' },
              ]
            : [
                { key: 'PARSING', icon: ScanLine, detail: '读取视频信息与字幕' },
                { key: 'DOWNLOADING', icon: AudioLines, detail: '获取视频音轨' },
                { key: 'TRANSCRIBING', icon: FileText, detail: '将语音转为带时间戳的文字' },
                { key: 'VISUAL_ANALYZING', icon: Image, detail: '提取并识别关键画面', optional: true },
                { key: 'SUMMARIZING', icon: Feather, detail: '梳理内容，提炼知识要点' },
                { key: 'FORMATTING', icon: Type, detail: '整理笔记结构与格式', optional: true },
                { key: 'SAVING', icon: NotebookPen, detail: '写入笔记库与检索索引' },
              ]
  const lastStage = attempt.value.filter(entry => steps.some(step => entry.status === step.key)).at(-1)
  const activeKey = isFailed.value ? lastStage?.status : status.value
  const index = steps.findIndex(step => step.key === activeKey)
  return steps.flatMap((step, i) => {
    const entry = attempt.value.find(item => item.status === step.key)
    const active = step.key === activeKey
    if (!entry && !active && (!running.value || step.optional || i < index)) return []
    const state = active ? (isFailed.value ? 'failed' : 'current') : entry ? 'done' : 'waiting'
    return [{ ...step, state, time: entry?.time }]
  })
})

let requested = 0
let applied = 0
async function refresh() {
  const id = taskId.value
  if (isDemo.value) return
  const request = ++requested
  try {
    const data = await api.taskStatus(id)
    if (taskId.value !== id || request < applied) return
    applied = request
    const changed = data.status !== task.value?.status || data.content_kind !== task.value?.content_kind
    task.value = data
    loadError.value = ''
    if (changed) await library.load()
  } catch (error) {
    if (taskId.value !== id || request < applied) return
    applied = request
    loadError.value = error instanceof Error ? error.message : String(error)
  }
}

watch(taskId, (_, __, onCleanup) => {
  task.value = undefined
  rawLogs.value = false
  retryOpen.value = false
  loadError.value = ''
  if (!library.loaded) library.load()
  refresh()
  const timer = window.setInterval(() => {
    if (task.value?.status !== 'SUCCESS') refresh()
  }, 2000)
  onCleanup(() => window.clearInterval(timer))
}, { immediate: true })

watch(() => logs.value.length, () => {
  if (running.value && logPanel.value) logPanel.value.scrollTop = logPanel.value.scrollHeight
}, { flush: 'post' })
</script>

<template>
  <div class="h-full overflow-y-auto">
    <div class="atelier-home-canvas task-flow">
      <nav class="mb-3 flex items-center justify-between text-[13px] text-muted" aria-label="任务导航">
        <RouterLink to="/tasks" class="inline-flex h-9 items-center gap-2 hover:text-accent">
          <ArrowLeft :size="16" /> 任务列表
        </RouterLink>
        <RouterLink to="/library" class="ml-auto inline-flex h-9 items-center gap-2 hover:text-accent">
          <BookOpen :size="15" /> 返回笔记库
        </RouterLink>
        <button
          v-if="note && !isDemo" type="button"
          class="ml-2 inline-flex h-9 items-center gap-1.5 rounded-lg px-2 enabled:hover:bg-red-500/10 enabled:hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-45"
          :disabled="running || !canDeleteTask(note)"
          :title="running ? '任务结束后可删除' : '删除任务和对应笔记'"
          @click="deleteDialog?.open([note])"
        >
          <Trash2 :size="15" /> 删除任务
        </button>
      </nav>
      <DeleteTasksDialog ref="deleteDialog" @deleted="router.replace('/tasks')" />

      <header class="task-banner">
        <div class="task-summary">
          <p class="task-state" :class="{ 'is-failed': isFailed || loadError }" role="status">
            <CircleCheck v-if="isDone" :size="16" />
            <Sparkles v-else-if="isPrepared" :size="16" />
            <CircleX v-else-if="isFailed || loadError" :size="16" />
            <LoaderCircle v-else :size="16" class="animate-spin" />
            {{ labels[status] || (loadError ? '状态暂不可用' : '正在读取进度') }}
          </p>
          <h1 :title="note?.sourceTitle || title">{{ title }}</h1>
          <div class="task-meta">
            <span v-if="note?.author"><component :is="sourceKindIcon" :size="15" /> {{ note.author }}</span>
            <span v-if="note?.duration && note.duration !== '--:--'"><Clock3 :size="14" /> {{ note.duration }}</span>
            <span v-if="latest?.time && latest.status === status && !running">{{ isFailed ? '中断' : '完成' }}于 {{ latest.time }}</span>
          </div>
        </div>
        <RouterLink v-if="isDone || isPrepared" :to="`/notes/${taskId}`" class="task-open">
          <BookOpen :size="17" /> {{ isPrepared ? '查看素材' : '阅读笔记' }} <ArrowRight :size="16" />
        </RouterLink>
      </header>

      <p v-if="loadError" class="task-alert" role="alert">
        暂时无法更新进度。{{ loadError }}
        <button type="button" class="ml-2 underline" @click="refresh">重新获取</button>
      </p>
      <p v-if="isPrepared" class="mt-4 text-sm text-muted">素材已就绪，正在等待笔记正文写入。对话中发起的任务会在原对话中继续。</p>
      <div v-else-if="isFailed" class="task-alert flex flex-wrap items-center justify-between gap-3">
        <div class="min-w-0 flex-1 basis-52">
          <strong role="alert">{{ stages.length ? `最后记录 · ${labels[stages[stages.length - 1].key]}` : '任务未完成' }}</strong>
          <details v-if="task?.message || latest?.message" class="text-ink-2">
            <summary class="cursor-pointer text-[13px]">查看错误详情</summary>
            {{ task?.message || latest?.message }}
          </details>
        </div>
        <button v-if="!isDemo" type="button" class="retry-options" :aria-expanded="retryOpen" @click="retryOpen = !retryOpen">
          {{ retryOpen ? '收起重试设置' : '重试设置' }} <ChevronDown :size="15" :class="{ 'rotate-180': retryOpen }" />
        </button>
      </div>
      <p v-else-if="running && task?.message" class="mt-4 wrap-anywhere text-sm text-muted" role="status">{{ task.message }}</p>
      <RetryTaskForm v-if="isFailed && !isDemo" v-show="retryOpen" :key="taskId" :task-id="taskId" class="task-retry" @queued="retryOpen = false; refresh(); library.load()" />

      <div class="task-panes">
        <section class="task-panel">
          <header class="task-panel-head">
            <h2><ListChecks :size="20" /> 执行进度</h2>
            <span v-if="stages.length && !running" class="text-[13px] text-muted">本轮 {{ stages.length }} 步</span>
            <span v-else-if="running && !loadError" class="text-[13px] text-accent">实时更新</span>
          </header>
          <ol v-if="stages.length" class="task-steps">
            <li v-for="stage in stages" :key="stage.key" :class="stage.state" :aria-current="stage.state === 'current' ? 'step' : undefined">
              <span class="step-icon">
                <component :is="stage.icon" :size="18" :stroke-width="1.75" />
                <span v-if="stage.state !== 'waiting'" class="step-badge">
                  <Check v-if="stage.state === 'done'" :size="11" :stroke-width="3" />
                  <CircleX v-else-if="stage.state === 'failed'" :size="13" />
                  <LoaderCircle v-else :size="11" class="animate-spin" />
                </span>
              </span>
              <div class="min-w-0 flex-1">
                <h3>{{ labels[stage.key] }}<span class="sr-only">{{ stage.state === 'done' ? '已完成' : stage.state === 'current' ? '进行中' : stage.state === 'failed' ? '中断前最后记录' : '待执行' }}</span></h3>
                <p>{{ stage.detail }}</p>
              </div>
              <time v-if="stage.time">{{ stage.time }}</time>
            </li>
          </ol>
          <p v-else class="p-6 text-sm text-muted">本轮暂无步骤记录</p>
        </section>

        <section class="task-panel">
          <header class="task-panel-head">
            <h2><ScrollText :size="19" /> {{ running ? '实时日志' : '执行日志' }}</h2>
            <button type="button" class="task-log-toggle" :aria-pressed="rawLogs" @click="rawLogs = !rawLogs">
              <Braces :size="15" /> {{ rawLogs ? '简明日志' : '原始日志' }}
            </button>
          </header>
          <div ref="logPanel" class="task-log" :class="{ raw: rawLogs }" role="log" aria-label="任务日志" tabindex="0">
            <p v-if="rawLogs" class="mb-3 select-all wrap-anywhere text-xs text-muted">task_id · {{ taskId }}</p>
            <ol v-if="logs.length">
              <li v-for="(entry, index) in logs" :key="index">
                <time>{{ entry.time }}</time>
                <div>
                  <span :class="{ 'text-accent': entry.status === 'SUCCESS', 'text-warning': entry.status === 'FAILED' }">
                    {{ rawLogs ? entry.status : labels[entry.status] || entry.status }}
                  </span>
                  <p v-if="entry.message">{{ entry.message }}</p>
                </div>
              </li>
            </ol>
            <p v-else class="py-3 text-sm text-muted">{{ task?.message || '暂无日志记录' }}</p>
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.task-flow { padding-top: 10px; }
.task-banner {
  position: relative;
  isolation: isolate;
  overflow: hidden;
  min-height: 124px;
  padding: 22px clamp(24px, 3vw, 38px);
  color: var(--color-ink);
  border: 1px solid var(--color-line);
  border-radius: 20px;
  background: var(--color-surface);
}
.task-banner::before {
  content: '';
  position: absolute;
  z-index: -1;
  pointer-events: none;
  inset: 0 0 0 auto;
  width: min(65%, 600px);
  background: url('/brand/qinglu.webp') right bottom / auto 100% no-repeat;
  mask-image: linear-gradient(90deg, transparent 40%, #000 78%);
  mix-blend-mode: multiply;
}
[data-color-mode='dark'] .task-banner::before {
  filter: brightness(.58) saturate(.65);
  mix-blend-mode: normal;
  opacity: .7;
}
.task-summary { width: 62%; overflow-wrap: anywhere; }
.task-state, .task-open, .task-meta, .task-meta span, .task-panel-head, h2, .task-log-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
}
.task-state {
  color: var(--color-accent);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: .06em;
}
.task-state.is-failed { color: var(--color-warning); }
h1 {
  margin-block: 8px 10px;
  font: 700 clamp(26px, 2.4vw, 32px)/1.36 var(--font-serif);
  letter-spacing: .035em;
}
.task-meta { flex-wrap: wrap; gap: 6px 18px; color: var(--color-muted); font-size: 13px; }
.task-meta span { gap: 6px; }
.task-open {
  width: fit-content;
  margin-top: 18px;
  padding-inline: 18px;
  min-height: 42px;
  border-radius: 10px;
  background: var(--color-accent);
  color: var(--color-surface);
  font-size: 14px;
  font-weight: 600;
  transition: background-color .18s;
}
.task-open:hover { background: var(--color-accent-hover); }
.task-alert {
  margin-top: 18px;
  padding: 14px 18px;
  border-radius: 12px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--color-warning);
  background: color-mix(in srgb, currentColor 9%, var(--color-surface));
  overflow-wrap: anywhere;
}
.task-alert strong { display: block; }
.retry-options {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  background: var(--color-accent);
  color: var(--color-surface);
  height: 42px;
  padding-inline: 14px;
  border-radius: 9px;
}
.task-retry :deep(button) { min-height: 40px; }
.task-panes {
  display: grid;
  grid-template-columns: minmax(0, .86fr) minmax(0, 1.14fr);
  align-items: start;
  gap: 22px;
  margin-top: 22px;
}
.task-panel {
  background: var(--color-surface);
  border: 1px solid var(--color-line);
  border-radius: 17px;
  box-shadow: var(--ui-shadow);
  padding-inline: 25px;
}
.task-panel-head {
  justify-content: space-between;
  min-height: 65px;
  border-bottom: 1px solid var(--color-line);
}
h2 { font: 700 19px/1.4 var(--font-serif); letter-spacing: .035em; }
h2 svg { color: var(--color-accent); }
.task-steps { padding-block: 20px; }
.task-steps li {
  display: flex;
  align-items: center;
  gap: 15px;
  position: relative;
}
.task-steps li:not(:last-child) { margin-bottom: 23px; }
.task-steps li:not(:last-child)::before {
  content: '';
  position: absolute;
  top: 50%;
  left: 19px;
  height: calc(100% + 23px);
  border-left: 1px dashed var(--color-line);
}
.task-steps li.done::before { border-left: 1px solid color-mix(in srgb, var(--color-accent) 35%, var(--color-line)); }
.step-icon, .step-badge {
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: var(--color-accent);
  background: var(--color-accent-soft);
}
.step-icon { flex: none; width: 39px; height: 39px; position: relative; }
.step-badge {
  position: absolute;
  bottom: -1px;
  right: -2px;
  width: 16px;
  height: 16px;
  box-shadow: 0 0 0 2px var(--color-surface);
  color: var(--color-surface);
  background: var(--color-accent);
}
.failed .step-icon, .waiting .step-icon { color: var(--color-muted); background: var(--color-surface-2); }
.failed .step-badge { background: var(--color-warning); }
.current .step-icon { color: var(--color-surface); background: var(--color-accent); }
.current h3 { color: var(--color-accent); }
.failed h3 { color: var(--color-warning); }
.waiting h3 { color: var(--color-muted); }
h3 { font-size: 15px; font-weight: 600; }
.task-steps p, .task-log li p { color: var(--color-muted); font-size: 13px; margin-top: 3px; line-height: 1.65; }
time { color: var(--color-muted); font-size: 12.5px; font-variant-numeric: tabular-nums; }
.task-log-toggle {
  min-height: 38px;
  font-size: 13px;
  font-weight: 500;
  color: var(--color-accent);
}
.task-log-toggle:hover { text-decoration: underline; }
.task-log {
  padding-block: 10px;
  max-height: 480px;
  overflow-y: auto;
  overflow-wrap: anywhere;
}
.task-log li {
  display: grid;
  grid-template-columns: 80px minmax(0, 1fr);
  gap: 8px;
  padding: 12px 0;
  font-size: 14px;
  line-height: 21px;
}
.task-log li + li { border-top: 1px solid var(--color-line-soft); }
.task-log li span { font-weight: 550; }
.task-log.raw { font-family: var(--font-mono); padding-block: 18px; }
.task-log.raw li { font-size: 12.5px; padding-block: 8px; }
.task-log.raw li p { white-space: pre-wrap; }

@media (max-width: 900px) {
  .task-panes { grid-template-columns: minmax(0, 1fr); gap: 16px; margin-top: 16px; }
  .task-retry :deep(select) { flex: 1 0 100%; min-height: 40px; }
}
@media (max-width: 640px) {
  .task-flow { padding-top: 4px; }
  .task-banner { padding: 18px; border-radius: 16px; }
  .task-banner::before {
    top: auto;
    height: min(80%, 145px);
    mask-image: linear-gradient(90deg, transparent 25%, #000 86%),
      linear-gradient(0deg, #000 20%, transparent 92%);
    mask-composite: intersect;
  }
  .task-banner:not(:has(.task-open))::before { opacity: .22; }
  .task-summary { width: 100%; }
  h1 { margin-block: 7px 10px; font-size: clamp(20px, 6vw, 23px); text-wrap: balance; }
  .task-meta { font-size: 12px; gap: 5px 12px; }
  .task-open { margin-top: 15px; padding-inline: 14px; }
  .task-panel { padding-inline: 16px; }
  .task-panel-head { min-height: 55px; }
  h2 { font-size: 18px; }
  .task-steps li { gap: 10px; }
  .task-steps p { font-size: 12px; }
  .task-log li { grid-template-columns: 62px minmax(0, 1fr); gap: 7px; }
  .task-log { max-height: 75dvh; }
  time { font-size: 11.5px; }
  .task-retry { padding: 14px; }
  .task-alert { padding-inline: 14px; }
  .task-alert > div { flex-basis: 142px; }
}
</style>
