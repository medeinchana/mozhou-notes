<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowRight, CheckCircle2, LoaderCircle, Sparkles } from 'lucide-vue-next'
import { api, type ApiVisualConfig, type VisualMode } from '@/services/api'
import { createMarkdownRenderer, handleArticleCodeCopy } from '@/utils/markdown'
import VisualModePicker from './VisualModePicker.vue'

const props = defineProps<{ noteId: string }>()
const emit = defineEmits<{
  merged: [markdown: string]
  'open-note': []
}>()

const result = ref<Awaited<ReturnType<typeof api.getNoteVisual>>>({ status: 'idle' })
const config = ref<ApiVisualConfig | null>(null)
const loading = ref(true)
const busy = ref(false)
const active = computed(() => ['queued', 'running'].includes(result.value.status))
const merging = ref(false)
const mergedSuccess = ref('')
const mergeError = ref('')
const error = ref('')
const mode = ref<VisualMode>(useRoute().query.mode === 'agent-clips' ? 'agent-clips' : 'keyframes')
const uploadConsent = ref(false)
const md = createMarkdownRenderer()
const html = computed(() => md.render(result.value.markdown || ''))
let timer: number | undefined

const activeModelLabel = computed(() => {
  if (mode.value === 'agent-clips') return 'LongCat-2.5'
  return config.value?.model || config.value?.model_name || '未配置视觉模型'
})

const modeReady = computed(() => {
  if (!config.value) return false
  if (mode.value === 'keyframes') return Boolean(config.value.mode_ready?.keyframes ?? config.value.ready)
  return Boolean(config.value.mode_ready?.['agent-clips'])
})

const modeMissing = computed(() => {
  if (!config.value) return []
  return config.value.mode_missing?.[mode.value] ?? config.value.missing ?? []
})

async function refresh() {
  const requestedId = props.noteId
  const requestedMode = mode.value
  try {
    const value = await api.getNoteVisual(requestedId, requestedMode)
    if (props.noteId !== requestedId || mode.value !== requestedMode) return
    result.value = value
    error.value = ''
  } catch (cause) {
    if (props.noteId === requestedId && mode.value === requestedMode) {
      error.value = cause instanceof Error ? cause.message : String(cause)
    }
  }
}

async function load() {
  loading.value = true
  result.value = { status: 'idle' }
  mergedSuccess.value = ''
  mergeError.value = ''
  try {
    const [configuration] = await Promise.all([api.getVisualConfig(), refresh()])
    config.value = configuration
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
}

async function analyze() {
  if (busy.value || active.value) return
  const requestedId = props.noteId
  const requestedMode = mode.value
  if (requestedMode === 'agent-clips' && !uploadConsent.value) return
  busy.value = true
  error.value = ''
  mergedSuccess.value = ''
  mergeError.value = ''
  try {
    const job = await api.analyzeNoteVideo(requestedId, requestedMode, uploadConsent.value)
    if (props.noteId !== requestedId || mode.value !== requestedMode) return
    uploadConsent.value = false
    result.value = { status: job.status, mode: requestedMode }
    await refresh()
  } catch (cause) {
    if (props.noteId === requestedId && mode.value === requestedMode) {
      error.value = cause instanceof Error ? cause.message : String(cause)
    }
  } finally {
    busy.value = false
  }
}

async function mergeIntoNote() {
  if (merging.value || result.value.status !== 'done') return
  merging.value = true
  mergeError.value = ''
  mergedSuccess.value = ''
  try {
    const response = await api.mergeNoteVisual(props.noteId, mode.value)
    emit('merged', response.markdown || '')
    mergedSuccess.value = '已融合画面识别要点与关键帧截图，主笔记和 AI 问答向量索引已同步更新。'
  } catch (cause) {
    mergeError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    merging.value = false
  }
}

onMounted(() => {
  void load()
  timer = window.setInterval(() => {
    if (active.value) void refresh()
  }, 3000)
})
watch(() => props.noteId, () => {
  uploadConsent.value = false
  void load()
})
watch(mode, () => {
  error.value = ''
  mergedSuccess.value = ''
  mergeError.value = ''
  void load()
})
onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<template>
  <section class="space-y-5 py-6" aria-label="视频画面识别">
    <div class="rounded-xl border border-line bg-paper/75 p-5 space-y-3.5">
      <h2 class="text-[17px] font-semibold text-ink">画面识别</h2>
      <VisualModePicker
        v-model="mode"
        v-model:consent="uploadConsent"
        label="已有视频识别方式"
        :config="config"
        :model-name="activeModelLabel"
        :disabled="busy || active || merging"
      />

      <p v-if="config && !modeReady" class="text-xs text-warning">
        缺少配置：{{ modeMissing.join('、') || '请先完成视觉模型配置' }}
        <RouterLink to="/settings?tab=visual" class="ml-2 font-medium text-accent underline">前往画面识别设置</RouterLink>
      </p>

      <p v-if="loading" class="text-xs text-muted" role="status">正在读取识别结果…</p>

      <div v-else class="flex flex-wrap items-center gap-2.5 pt-1">
        <button
          type="button"
          :disabled="busy || !modeReady || active || (mode === 'agent-clips' && !uploadConsent)"
          class="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-4 text-xs font-medium text-white disabled:opacity-50"
          @click="analyze"
        >
          <LoaderCircle v-if="busy || active" :size="13" class="animate-spin" />
          {{ result.status === 'queued' ? '排队中…' : active ? '画面识别中…' : busy ? '提交中…' : result.status === 'done' ? '重新读取 / 刷新分析' : '分析已有视频' }}
        </button>

        <button
          v-if="result.status === 'done'"
          type="button"
          :disabled="merging || busy"
          class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-accent/40 bg-accent-soft px-4 text-xs font-medium text-accent hover:border-accent disabled:opacity-50"
          @click="mergeIntoNote"
        >
          <LoaderCircle v-if="merging" :size="13" class="animate-spin" />
          <Sparkles v-else :size="13" />
          {{ merging ? '正在融合更新主笔记…' : '一键融合更新主笔记' }}
        </button>
      </div>
    </div>

    <template v-if="!loading">
      <p v-if="active" class="text-xs text-muted" role="status">
        {{ result.message || '正在抽帧和识别，可能需要数分钟；可以离开此页，稍后查看。' }}
      </p>
      <p v-if="result.status === 'failed'" class="text-xs text-red-600" role="alert">{{ result.message }}</p>

      <div v-if="result.status === 'done'" class="space-y-2 rounded-xl border border-line bg-surface-2/60 p-4 text-xs">
        <p class="font-medium text-accent" role="status">
          {{
            mode === 'agent-clips'
              ? `已自动分析 ${result.clip_count ?? 0} 段 · 共 ${result.selected_duration_seconds ?? 0} 秒`
              : `已识别 ${result.frame_count ?? 0} 帧${result.scout_stats?.detail_requested ? ` · 高清复核 ${result.scout_stats.detail_reviewed ?? 0}/${result.scout_stats.detail_requested} 帧` : ''}`
          }}
          · {{ result.model || activeModelLabel }}
        </p>
        <p class="flex items-center gap-1.5 text-success">
          <CheckCircle2 :size="14" class="shrink-0" />
          <span>AI 问答向量库已自动同步，可在「AI 问答」页签直接就 PPT、公式、板书和画面细节提问。</span>
        </p>
        <p v-if="mode === 'agent-clips'" class="text-muted">
          分析范围约占原视频时长的 {{ Math.round((result.selection_coverage ?? 0) * 100) }}%，片段内动作时间点为模型估计，请结合本地视频预览核对。
        </p>
      </div>

      <div
        v-if="mergedSuccess"
        class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-success/25 bg-success/10 px-4 py-2.5 text-xs text-success"
        role="status"
      >
        <span class="flex items-center gap-1.5">
          <CheckCircle2 :size="14" class="shrink-0" />
          {{ mergedSuccess }}
        </span>
        <button
          type="button"
          class="inline-flex items-center gap-1 font-medium text-accent underline"
          @click="emit('open-note')"
        >
          立即查看主笔记 <ArrowRight :size="12" />
        </button>
      </div>
      <p v-if="mergeError" class="text-xs text-red-600" role="alert">{{ mergeError }}</p>

      <p v-for="(warning, index) in result.warnings" :key="index" class="text-xs text-muted">{{ warning }}</p>

      <div v-if="result.clips?.length" class="space-y-4">
        <section v-for="clip in result.clips" :key="clip.id" class="rounded-lg border border-line p-3 text-xs text-muted">
          <p>{{ (clip.start_ms / 1000).toFixed(1) }}–{{ (clip.end_ms / 1000).toFixed(1) }} 秒 · {{ clip.reasons.join('；') }}</p>
          <video :src="clip.url" controls preload="none" class="mt-2 max-h-[400px] w-full rounded" />
        </section>
      </div>

      <article v-if="result.markdown" class="article-body vision-result" v-html="html" @click="handleArticleCodeCopy" />
    </template>

    <p v-if="error" class="text-xs text-red-600" role="alert">
      {{ error }} <button type="button" class="underline" @click="load">重新读取</button>
    </p>
  </section>
</template>

<style scoped>
.vision-result :deep(img) { max-height: 480px; width: auto; max-width: 100%; }
</style>
