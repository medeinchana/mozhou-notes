<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  BookOpen,
  ChevronDown,
  ChevronUp,
  LoaderCircle,
  MessageSquare,
  PenLine,
  RefreshCw,
  Send,
  Sparkles,
  Square,
  Trash2,
} from 'lucide-vue-next'
import { api, chatAskStream } from '@/services/api'
import type { ApiChatSource } from '@/services/api'
import {
  getSavedModelChoice,
  loadUsableModelGroups,
  parseModelSelectionKey,
  pickDefaultModelFromGroups,
  type ModelOptionGroup,
} from '@/utils/modelPicker'
import StreamingMarkdown from '@/components/note/StreamingMarkdown.vue'

const props = defineProps<{ taskId: string }>()
const emit = defineEmits<{ cite: [source: ApiChatSource] }>()

interface Message {
  role: 'user' | 'assistant'
  content: string
  sources?: ApiChatSource[]
}

const messages = ref<Message[]>([])
const input = ref('')
const sending = ref(false)
const indexState = ref<'idle' | 'indexing' | 'indexed' | 'failed'>('idle')
const modelGroups = ref<ModelOptionGroup[]>([])
const selectedModelKey = ref('')
const selectedTarget = computed(() => parseModelSelectionKey(selectedModelKey.value))
const error = ref('')
const listEl = ref<HTMLElement | null>(null)
const expandedSources = ref<Record<number, boolean>>({})
let indexTimer: number | undefined
let abortController: AbortController | null = null

const storageKey = `shike-chat:${props.taskId}`
const HISTORY_LIMIT = 12

function formatTime(seconds = 0): string {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`
}

function sourceLabel(source: ApiChatSource): string {
  if (source.source_type === 'markdown') return `笔记 · ${source.section_title || '正文'}`
  if (source.source_type === 'vision') return `图文笔记 · ${source.section_title || '关键画面'}`
  if (source.source_type === 'meta') return '视频信息'
  return `转写 ${formatTime(source.start_time)}–${formatTime(source.end_time)}`
}

function canCite(source: ApiChatSource): boolean {
  return source.source_type === 'transcript' || source.source_type === 'markdown' || source.source_type === 'vision'
}

function loadHistory() {
  try {
    const raw = localStorage.getItem(storageKey)
    if (raw) messages.value = JSON.parse(raw)
  } catch {
    messages.value = []
  }
}

function persistHistory() {
  try {
    localStorage.setItem(storageKey, JSON.stringify(messages.value.slice(-40)))
  } catch {
    // storage 满时静默失败
  }
}

watch(messages, persistHistory, { deep: true })

async function scrollBottom() {
  await nextTick()
  if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
}

async function init() {
  loadHistory()
  try {
    const groups = await loadUsableModelGroups()
    modelGroups.value = groups
    if (!groups.length) {
      error.value = '请先在设置中配置可用模型服务（API Key 或本机 CLI）'
      return
    }
    const preferred = pickDefaultModelFromGroups(groups, getSavedModelChoice())
    selectedModelKey.value = preferred?.value ?? ''
    await ensureIndex()
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

async function ensureIndex() {
  try {
    const status = await api.chatStatus(props.taskId)
    indexState.value = status.status as typeof indexState.value
    if (status.status === 'idle') {
      await api.chatIndex(props.taskId)
      indexState.value = 'indexing'
    }
    if (indexState.value === 'indexing') {
      if (indexTimer) window.clearTimeout(indexTimer)
      indexTimer = window.setTimeout(ensureIndex, 2000)
    }
  } catch {
    indexState.value = 'failed'
  }
}

function retryIndex() {
  indexState.value = 'idle'
  error.value = ''
  ensureIndex()
}

async function send() {
  const question = input.value.trim()
  if (!question || sending.value) return
  const target = selectedTarget.value
  if (!target) {
    error.value = '请先选择模型'
    return
  }

  const history = messages.value
    .slice(-HISTORY_LIMIT)
    .map(m => ({ role: m.role, content: m.content }))

  messages.value.push({ role: 'user', content: question })
  const assistantIndex = messages.value.length
  messages.value.push({ role: 'assistant', content: '', sources: [] })
  input.value = ''
  sending.value = true
  error.value = ''
  await scrollBottom()

  abortController = new AbortController()
  try {
    await chatAskStream(
      {
        task_id: props.taskId,
        question,
        history,
        provider_id: target.providerId,
        model_name: target.modelName,
      },
      {
        onSources: sources => {
          if (messages.value[assistantIndex]) messages.value[assistantIndex].sources = sources
        },
        onToken: delta => {
          if (messages.value[assistantIndex]) messages.value[assistantIndex].content += delta
          scrollBottom()
        },
        onDone: answer => {
          if (messages.value[assistantIndex] && answer) messages.value[assistantIndex].content = answer
        },
        onError: message => {
          error.value = message
        },
      },
      abortController.signal,
    )
  } catch (e) {
    if ((e as Error).name !== 'AbortError') {
      error.value = e instanceof Error ? e.message : String(e)
    }
  } finally {
    if (!messages.value[assistantIndex]?.content) {
      messages.value.splice(assistantIndex, 1)
    }
    sending.value = false
    abortController = null
    await scrollBottom()
  }
}

function stop() {
  abortController?.abort()
  sending.value = false
  error.value = '已停止生成'
}

async function retryFrom(index: number) {
  if (sending.value) return
  const before = messages.value.slice(0, index)
  const userIndex = before.map(m => m.role).lastIndexOf('user')
  if (userIndex < 0) return
  const question = before[userIndex].content
  messages.value = before.slice(0, userIndex)
  input.value = question
  await send()
}

function onKeydown(event: KeyboardEvent) {
  if (event.isComposing) return
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    send()
  }
}

function clearChat() {
  if (!messages.value.length || !window.confirm('清空这篇笔记的对话记录？')) return
  messages.value = []
  expandedSources.value = {}
  localStorage.removeItem(storageKey)
}

onMounted(init)
onBeforeUnmount(() => {
  if (indexTimer) window.clearTimeout(indexTimer)
  abortController?.abort()
})
</script>

<template>
  <div class="flex h-[clamp(350px,calc(100dvh-345px),650px)] flex-col rounded-2xl border border-line bg-surface/70">
    <!-- 顶部栏（对齐《帧笺 AI 问答笔记界面-8.png》：大号衬线标题 + 绿点索引状态 + 模型下拉 + 清空对话） -->
    <div class="flex flex-wrap items-center justify-between gap-2 border-b border-line-soft p-3 text-[12.5px] sm:gap-3 sm:px-6 sm:py-4">
      <h3 class="font-serif text-lg font-bold tracking-[-0.015em] text-ink sm:text-[21px]">问这篇笔记</h3>

      <div class="contents sm:flex sm:flex-wrap sm:items-center sm:gap-3">
        <span class="inline-flex items-center gap-1.5 font-medium text-ink-2">
          <span
            class="h-2 w-2 rounded-full"
            :class="indexState === 'indexed' ? 'bg-[#2F9E5B]' : indexState === 'indexing' ? 'bg-amber-500 animate-pulse' : 'bg-faint'"
          />
          {{
            indexState === 'indexed'
              ? '已建立索引'
              : indexState === 'indexing'
                ? '正在建立索引…'
                : indexState === 'failed'
                  ? '直接全文问答'
                  : '准备索引'
          }}
        </span>

        <button v-if="indexState === 'failed'" type="button" class="text-xs text-accent hover:underline" @click="retryIndex">
          重试索引
        </button>

        <template v-if="modelGroups.length">
          <span class="h-0 w-full sm:h-3.5 sm:w-px sm:bg-line" aria-hidden="true" />
          <select
            v-model="selectedModelKey"
            aria-label="问答模型"
            class="h-9 min-w-0 rounded-lg border border-line bg-surface px-2 font-medium text-ink outline-none focus:border-accent max-sm:flex-1 sm:max-w-[220px]"
          >
            <optgroup v-for="group in modelGroups" :key="group.provider.id" :label="group.provider.name">
              <option v-for="item in group.models" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </optgroup>
          </select>
        </template>

        <span class="h-3.5 w-px bg-line max-sm:hidden" aria-hidden="true" />
        <button
          type="button"
          class="inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-[12.5px] text-muted transition-colors hover:bg-surface-2 hover:text-ink"
          title="清空对话"
          @click="clearChat"
        >
          <Trash2 :size="13.5" /> 清空对话
        </button>
      </div>
    </div>

    <!-- 对话消息流 -->
    <div ref="listEl" class="min-h-0 flex-1 space-y-5 overflow-y-auto p-3 sm:px-6 sm:py-5">
      <div v-if="!messages.length" class="flex h-full flex-col items-center justify-center gap-2 text-center text-[13.5px] text-muted">
        <Sparkles :size="20" class="text-accent/70" />
        <p>基于笔记正文、图文画面与转写原话提问，例如：「这支视频最核心的三个要点是什么？」</p>
      </div>

      <div
        v-for="(message, idx) in messages"
        :key="idx"
        class="flex items-start gap-3"
      >
        <span
          class="mt-0.5 inline-grid h-8 w-8 shrink-0 place-items-center rounded-lg border"
          :class="
            message.role === 'user'
              ? 'border-line bg-paper text-ink-2'
              : 'border-accent/20 bg-accent-soft text-accent'
          "
        >
          <MessageSquare v-if="message.role === 'user'" :size="14" />
          <Sparkles v-else :size="14" />
        </span>

        <div
          class="min-w-0 max-w-[88%] rounded-xl px-3 py-3 text-[14px] leading-7 wrap-anywhere sm:px-4"
          :class="
            message.role === 'user'
              ? 'bg-accent-soft/75 font-medium text-ink'
              : 'zj-chat-answer flex-1 border border-line bg-surface text-ink-2 shadow-2xs'
          "
        >
          <StreamingMarkdown
            v-if="message.role === 'assistant'"
            :content="message.content"
            :streaming="sending && idx === messages.length - 1"
          />
          <span v-else class="whitespace-pre-wrap">{{ message.content }}</span>

          <div v-if="message.role === 'assistant' && !sending" class="mt-2 flex items-center gap-3">
            <button type="button" class="flex items-center gap-1 text-[11.5px] text-faint hover:text-accent" @click="retryFrom(idx)">
              <RefreshCw :size="11.5" /> 重新回答
            </button>
          </div>

          <div v-if="message.sources?.length" class="mt-2.5 border-t border-line-soft pt-2">
            <button
              type="button"
              class="flex items-center gap-1 text-[11.5px] text-muted hover:text-accent"
              @click="expandedSources[idx] = !expandedSources[idx]"
            >
              <BookOpen :size="11.5" /> 引用来源 ({{ message.sources.length }})
              <ChevronUp v-if="expandedSources[idx]" :size="11.5" />
              <ChevronDown v-else :size="11.5" />
            </button>
            <div v-if="expandedSources[idx]" class="mt-2 space-y-1.5">
              <button
                v-for="(source, sIdx) in message.sources"
                :key="sIdx"
                type="button"
                class="block w-full rounded-lg border border-line bg-paper/75 px-3 py-2 text-left transition-colors"
                :class="canCite(source) ? 'cursor-pointer hover:border-accent' : ''"
                @click="canCite(source) && emit('cite', source)"
              >
                <span class="text-[11px] font-semibold" :class="canCite(source) ? 'text-accent' : 'text-muted'">
                  {{ sourceLabel(source) }}
                </span>
                <span
                  class="mt-0.5 block overflow-hidden text-[11px] leading-4 text-muted"
                  style="display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical"
                >
                  {{ source.text }}
                </span>
              </button>
            </div>
          </div>
        </div>
      </div>

      <div v-if="sending" class="flex items-center gap-2 pl-11 text-[12.5px] text-muted">
        <LoaderCircle :size="14" class="animate-spin text-accent" /> 正在思考…
      </div>
    </div>

    <p v-if="error" class="px-6 pb-2 text-[12px] text-red-600">{{ error }}</p>

    <!-- 底部提问框（对齐《帧笺 AI 问答笔记界面-8.png》：左侧笔图标 + 右侧 Enter 发送 + 墨绿发送钮） -->
    <div class="p-3 pt-2 sm:p-4">
      <div class="flex items-center gap-2.5 rounded-xl border border-line bg-surface px-2 py-2 transition-colors focus-within:border-accent sm:px-3.5">
        <PenLine :size="16" class="shrink-0 text-muted max-sm:hidden" />
        <textarea
          v-model="input"
          rows="1"
          class="h-7 min-w-0 flex-1 resize-none bg-transparent py-1 text-base leading-5 text-ink placeholder:text-faint focus-visible:outline-none sm:text-[14px]"
          :placeholder="messages.length ? '继续问这篇笔记…' : '输入你的问题…'"
          aria-label="输入问题"
          @keydown="onKeydown"
        />
        <span class="text-[12px] text-faint max-sm:hidden">Enter 发送</span>
        <button
          v-if="sending"
          type="button"
          class="flex h-9 w-10 items-center justify-center rounded-lg border border-line text-muted hover:bg-surface-2"
          title="停止生成"
          @click="stop"
        >
          <Square :size="14" />
        </button>
        <button
          v-else
          type="button"
          class="flex h-9 w-10 items-center justify-center rounded-lg bg-accent text-white transition-colors hover:bg-accent-hover disabled:opacity-45"
          :disabled="sending"
          aria-label="发送提问"
          @click="send"
        >
          <Send :size="15" />
        </button>
      </div>
    </div>
  </div>
</template>
