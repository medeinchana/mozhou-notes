<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  BookOpen,
  BrainCircuit,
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
import StreamingMarkdown from '@/components/note/StreamingMarkdown.vue'
import { api, chatAskStream, type ApiChatSource } from '@/services/api'
import {
  getSavedModelChoice,
  loadUsableModelGroups,
  parseModelSelectionKey,
  pickDefaultModelFromGroups,
  saveModelChoice,
  type ModelOptionGroup,
} from '@/utils/modelPicker'
import { formatClockOffset } from '@/utils/note'

const props = defineProps<{ taskId: string }>()
const emit = defineEmits<{ cite: [source: ApiChatSource] }>()

interface ChatTurn {
  id: string
  role: 'user' | 'assistant'
  content: string
  reasoning?: string
  sources?: ApiChatSource[]
}

type IndexBadgeState = 'idle' | 'indexing' | 'indexed' | 'direct'

const STARTER_QUESTIONS = [
  '总结本节核心结论与脉络',
  '梳理关键参数、公式与步骤',
  '提炼易错点并出 2 道自测题',
] as const

const MAX_CONTEXT_TURNS = 12
const MAX_STORED_TURNS = 40

const turns = ref<ChatTurn[]>([])
const draftQuestion = ref('')
const isGenerating = ref(false)
const indexBadge = ref<IndexBadgeState>('idle')
const modelGroups = ref<ModelOptionGroup[]>([])
const activeModelKey = ref('')
const resolvedModel = computed(() => parseModelSelectionKey(activeModelKey.value))
const noticeError = ref('')
const scrollerRef = ref<HTMLElement | null>(null)
const openSourceMap = ref<Record<string, boolean>>({})

let pollIndexTimer: number | undefined
let streamAbort: AbortController | null = null
let turnCounter = 0

function nextTurnId(): string {
  turnCounter += 1
  return `turn-${Date.now()}-${turnCounter}`
}

function primaryStorageKey(taskId: string): string {
  return `mozhou-chat:${taskId}`
}

function legacyStorageKey(taskId: string): string {
  return `shike-chat:${taskId}`
}

function normalizeLoadedTurns(rawList: unknown): ChatTurn[] {
  if (!Array.isArray(rawList)) return []
  const valid: ChatTurn[] = []
  for (const item of rawList) {
    if (!item || typeof item !== 'object') continue
    const rec = item as Partial<ChatTurn>
    if (rec.role !== 'user' && rec.role !== 'assistant') continue
    if (typeof rec.content !== 'string') continue
    valid.push({
      id: typeof rec.id === 'string' && rec.id ? rec.id : nextTurnId(),
      role: rec.role,
      content: rec.content,
      ...(typeof rec.reasoning === 'string' && rec.reasoning ? { reasoning: rec.reasoning } : {}),
      ...(Array.isArray(rec.sources) ? { sources: rec.sources } : {}),
    })
  }
  return valid
}

function restoreConversation(taskId: string): void {
  if (!taskId) {
    turns.value = []
    return
  }
  try {
    const primaryKey = primaryStorageKey(taskId)
    const directRaw = window.localStorage.getItem(primaryKey)
    if (directRaw) {
      turns.value = normalizeLoadedTurns(JSON.parse(directRaw))
      return
    }
    const legacyRaw = window.localStorage.getItem(legacyStorageKey(taskId))
    if (legacyRaw) {
      const migrated = normalizeLoadedTurns(JSON.parse(legacyRaw))
      turns.value = migrated
      window.localStorage.setItem(primaryKey, JSON.stringify(migrated.slice(-MAX_STORED_TURNS)))
      return
    }
    turns.value = []
  } catch {
    turns.value = []
  }
}

function saveConversation(): void {
  if (!props.taskId) return
  try {
    const payload = JSON.stringify(turns.value.slice(-MAX_STORED_TURNS))
    window.localStorage.setItem(primaryStorageKey(props.taskId), payload)
  } catch {
    // 本地存储空间不足时静默降级为会话态
  }
}

watch(turns, saveConversation, { deep: true })

watch(activeModelKey, key => {
  if (key) saveModelChoice(key)
})

function formatCitationBadge(source: ApiChatSource): string {
  switch (source.source_type) {
    case 'markdown':
      return `笔记 · ${source.section_title || '正文'}`
    case 'vision':
      return `图文笔记 · ${source.section_title || '关键画面'}`
    case 'meta':
      return '视频信息'
    default:
      return `转写 ${formatClockOffset(source.start_time)}–${formatClockOffset(source.end_time)}`
  }
}

function isJumpableCitation(source: ApiChatSource): boolean {
  return (
    source.source_type === 'transcript' ||
    source.source_type === 'markdown' ||
    source.source_type === 'vision'
  )
}

const indexStatusLabel = computed(() => {
  switch (indexBadge.value) {
    case 'indexed':
      return '语义索引就绪'
    case 'indexing':
      return '后台索引中 · 可直接提问'
    case 'direct':
      return '全文直连问答'
    default:
      return '准备全文上下文'
  }
})

async function scrollToLatest(): Promise<void> {
  await nextTick()
  const el = scrollerRef.value
  if (el) el.scrollTop = el.scrollHeight
}

function clearIndexPoll(): void {
  if (pollIndexTimer !== undefined) {
    window.clearTimeout(pollIndexTimer)
    pollIndexTimer = undefined
  }
}

/**
 * 非阻塞后台预热检索索引：无论索引处于排队、构建中还是回退全文，绝不阻塞用户即时提问。
 */
async function warmIndexNonBlocking(targetTaskId: string): Promise<void> {
  if (!targetTaskId) return
  clearIndexPoll()
  try {
    const res = await api.chatStatus(targetTaskId)
    if (props.taskId !== targetTaskId) return

    if (res.status === 'indexed' || res.indexed) {
      indexBadge.value = 'indexed'
      return
    }
    if (res.status === 'failed') {
      indexBadge.value = 'direct'
      return
    }
    if (res.status === 'idle') {
      indexBadge.value = 'indexing'
      void api.chatIndex(targetTaskId).catch(() => {
        if (props.taskId === targetTaskId) indexBadge.value = 'direct'
      })
    } else {
      indexBadge.value = 'indexing'
    }

    pollIndexTimer = window.setTimeout(() => {
      void warmIndexNonBlocking(targetTaskId)
    }, 2200)
  } catch {
    if (props.taskId === targetTaskId) {
      indexBadge.value = 'direct'
    }
  }
}

function triggerReindex(): void {
  noticeError.value = ''
  indexBadge.value = 'idle'
  void warmIndexNonBlocking(props.taskId)
}

async function bootstrapModels(): Promise<void> {
  try {
    const groups = await loadUsableModelGroups()
    modelGroups.value = groups
    if (!groups.length) {
      noticeError.value = '请先在设置中启用至少一个模型服务（API Key 或本机 CLI）'
      return
    }
    const chosen = pickDefaultModelFromGroups(groups, getSavedModelChoice())
    activeModelKey.value = chosen?.value ?? ''
  } catch (err) {
    noticeError.value = err instanceof Error ? err.message : String(err)
  }
}

async function submitQuestion(prefilled?: string): Promise<void> {
  const promptText = (prefilled ?? draftQuestion.value).trim()
  if (!promptText || isGenerating.value) return

  const modelTarget = resolvedModel.value
  if (!modelTarget) {
    noticeError.value = '请先在右上角选择问答模型'
    return
  }

  const contextHistory = turns.value
    .slice(-MAX_CONTEXT_TURNS)
    .filter(item => Boolean(item.content.trim()))
    .map(item => ({ role: item.role, content: item.content }))

  const userTurn: ChatTurn = { id: nextTurnId(), role: 'user', content: promptText }
  const assistantTurn: ChatTurn = {
    id: nextTurnId(),
    role: 'assistant',
    content: '',
    reasoning: '',
    sources: [],
  }

  turns.value.push(userTurn, assistantTurn)
  const replyIdx = turns.value.length - 1
  if (prefilled === undefined) draftQuestion.value = ''
  isGenerating.value = true
  noticeError.value = ''
  await scrollToLatest()

  const controller = new AbortController()
  streamAbort = controller

  try {
    await chatAskStream(
      {
        task_id: props.taskId,
        question: promptText,
        history: contextHistory,
        provider_id: modelTarget.providerId,
        model_name: modelTarget.modelName,
      },
      {
        onSources: refs => {
          const slot = turns.value[replyIdx]
          if (slot) slot.sources = refs
        },
        onReasoning: thoughtDelta => {
          const slot = turns.value[replyIdx]
          if (slot) {
            slot.reasoning = (slot.reasoning || '') + thoughtDelta
            void scrollToLatest()
          }
        },
        onToken: textDelta => {
          const slot = turns.value[replyIdx]
          if (slot) {
            slot.content += textDelta
            void scrollToLatest()
          }
        },
        onDone: fullAnswer => {
          const slot = turns.value[replyIdx]
          if (slot && fullAnswer) slot.content = fullAnswer
        },
        onError: errMsg => {
          noticeError.value = errMsg
        },
      },
      controller.signal,
    )
  } catch (err) {
    if ((err as Error)?.name !== 'AbortError') {
      noticeError.value = err instanceof Error ? err.message : String(err)
    }
  } finally {
    const slot = turns.value[replyIdx]
    if (slot && !slot.content.trim() && !slot.reasoning?.trim()) {
      turns.value.splice(replyIdx, 1)
    }
    if (streamAbort === controller) {
      streamAbort = null
    }
    isGenerating.value = false
    await scrollToLatest()
  }
}

function abortGeneration(): void {
  if (!streamAbort) return
  streamAbort.abort()
  streamAbort = null
  isGenerating.value = false
}

async function regenerateAt(turnIdx: number): Promise<void> {
  if (isGenerating.value) return
  const preceding = turns.value.slice(0, turnIdx)
  let lastUserPos = -1
  for (let i = preceding.length - 1; i >= 0; i -= 1) {
    if (preceding[i].role === 'user') {
      lastUserPos = i
      break
    }
  }
  if (lastUserPos < 0) return
  const originalQuestion = preceding[lastUserPos].content
  turns.value = preceding.slice(0, lastUserPos)
  await submitQuestion(originalQuestion)
}

function toggleSources(turnId: string): void {
  openSourceMap.value[turnId] = !openSourceMap.value[turnId]
}

function handleInputKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    void submitQuestion()
  }
}

function resetConversation(): void {
  if (!turns.value.length || !window.confirm('确定清空这篇笔记的问答记录吗？')) return
  if (isGenerating.value) abortGeneration()
  turns.value = []
  openSourceMap.value = {}
  noticeError.value = ''
  try {
    window.localStorage.removeItem(primaryStorageKey(props.taskId))
    window.localStorage.removeItem(legacyStorageKey(props.taskId))
  } catch {
    // ignore storage errors
  }
}

watch(
  () => props.taskId,
  newTaskId => {
    if (isGenerating.value) abortGeneration()
    openSourceMap.value = {}
    noticeError.value = ''
    restoreConversation(newTaskId)
    void warmIndexNonBlocking(newTaskId)
  },
)

onMounted(() => {
  restoreConversation(props.taskId)
  void bootstrapModels()
  void warmIndexNonBlocking(props.taskId)
})

onBeforeUnmount(() => {
  clearIndexPoll()
  streamAbort?.abort()
})
</script>

<template>
  <section
    class="flex h-[clamp(380px,calc(100dvh-330px),680px)] flex-col rounded-2xl border border-line bg-surface/75"
    aria-label="笔记智能问答"
  >
    <!-- 顶栏：标题 + 非阻塞索引状态 + 模型切换 + 清空 -->
    <header class="flex flex-wrap items-center justify-between gap-2 border-b border-line-soft p-3 text-[12.5px] sm:gap-3 sm:px-6 sm:py-4">
      <h3 class="font-serif text-lg font-bold tracking-[-0.015em] text-ink sm:text-[21px]">
        问这篇笔记
      </h3>

      <div class="contents sm:flex sm:flex-wrap sm:items-center sm:gap-3">
        <span class="inline-flex items-center gap-1.5 font-medium text-ink-2">
          <span
            class="h-2 w-2 rounded-full"
            :class="
              indexBadge === 'indexed'
                ? 'bg-[#2F9E5B]'
                : indexBadge === 'indexing'
                  ? 'animate-pulse bg-amber-500'
                  : 'bg-accent/70'
            "
          />
          {{ indexStatusLabel }}
        </span>

        <button
          v-if="indexBadge === 'direct'"
          type="button"
          class="text-xs text-accent hover:underline"
          @click="triggerReindex"
        >
          重建索引
        </button>

        <template v-if="modelGroups.length">
          <span class="h-0 w-full sm:h-3.5 sm:w-px sm:bg-line" aria-hidden="true" />
          <select
            v-model="activeModelKey"
            aria-label="问答模型"
            class="h-9 min-w-0 rounded-lg border border-line bg-surface px-2 font-medium text-ink outline-none focus:border-accent max-sm:flex-1 sm:max-w-[220px]"
          >
            <optgroup v-for="group in modelGroups" :key="group.provider.id" :label="group.provider.name">
              <option v-for="option in group.models" :key="option.value" :value="option.value">
                {{ option.label }}
              </option>
            </optgroup>
          </select>
        </template>

        <span class="h-3.5 w-px bg-line max-sm:hidden" aria-hidden="true" />
        <button
          type="button"
          class="inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-[12.5px] text-muted transition-colors hover:bg-surface-2 hover:text-ink disabled:opacity-40"
          :disabled="!turns.length"
          title="清空对话"
          @click="resetConversation"
        >
          <Trash2 :size="13.5" /> 清空对话
        </button>
      </div>
    </header>

    <!-- 消息列表与快捷起步提问 -->
    <div ref="scrollerRef" class="min-h-0 flex-1 space-y-5 overflow-y-auto p-3 sm:px-6 sm:py-5">
      <div
        v-if="!turns.length"
        class="flex h-full flex-col items-center justify-center gap-3.5 px-2 text-center text-[13.5px] text-muted"
      >
        <span class="inline-grid h-10 w-10 place-items-center rounded-xl border border-accent/20 bg-accent-soft/75 text-accent">
          <Sparkles :size="19" />
        </span>
        <div class="max-w-[460px] space-y-1">
          <p class="font-medium text-ink">基于笔记正文、关键画面与转写原话即时提问</p>
          <p class="text-[12.5px] text-muted">支持 LaTeX 数学公式、代码块一键复制与原片时间轴溯源</p>
        </div>

        <div class="mt-1 flex max-w-[560px] flex-wrap items-center justify-center gap-2">
          <button
            v-for="preset in STARTER_QUESTIONS"
            :key="preset"
            type="button"
            class="rounded-full border border-line bg-surface px-3.5 py-1.5 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent hover:bg-accent-soft/55 hover:text-accent"
            :disabled="isGenerating"
            @click="submitQuestion(preset)"
          >
            {{ preset }}
          </button>
        </div>
      </div>

      <article
        v-for="(turn, idx) in turns"
        :key="turn.id"
        class="flex items-start gap-3"
      >
        <span
          class="mt-0.5 inline-grid h-8 w-8 shrink-0 place-items-center rounded-lg border"
          :class="
            turn.role === 'user'
              ? 'border-line bg-paper text-ink-2'
              : 'border-accent/20 bg-accent-soft text-accent'
          "
        >
          <MessageSquare v-if="turn.role === 'user'" :size="14" />
          <Sparkles v-else :size="14" />
        </span>

        <div
          class="min-w-0 max-w-[88%] rounded-xl px-3 py-3 text-[14px] leading-7 wrap-anywhere sm:px-4"
          :class="
            turn.role === 'user'
              ? 'bg-accent-soft/75 font-medium text-ink'
              : 'zj-chat-answer flex-1 border border-line bg-surface text-ink-2 shadow-2xs'
          "
        >
          <template v-if="turn.role === 'assistant'">
            <!-- 可折叠思考过程（兼容推理模型 reasoning 流） -->
            <details
              v-if="turn.reasoning"
              class="mb-2.5 rounded-lg border border-line-soft bg-paper/70 px-3 py-2 text-[12px] leading-5 text-muted"
              :open="isGenerating && idx === turns.length - 1 && !turn.content"
            >
              <summary class="flex cursor-pointer items-center gap-1.5 font-medium text-ink-2 select-none">
                <BrainCircuit :size="13" class="text-accent" />
                <span>{{ isGenerating && idx === turns.length - 1 && !turn.content ? '正在深度推理…' : '思考过程' }}</span>
              </summary>
              <div class="mt-1.5 border-t border-line-soft pt-1.5 whitespace-pre-wrap text-muted">
                {{ turn.reasoning }}
              </div>
            </details>

            <StreamingMarkdown
              :content="turn.content"
              :streaming="isGenerating && idx === turns.length - 1"
            />
          </template>
          <span v-else class="whitespace-pre-wrap">{{ turn.content }}</span>

          <div v-if="turn.role === 'assistant' && !isGenerating" class="mt-2.5 flex items-center gap-3">
            <button
              type="button"
              class="inline-flex items-center gap-1 text-[11.5px] text-faint transition-colors hover:text-accent"
              @click="regenerateAt(idx)"
            >
              <RefreshCw :size="11.5" /> 重新回答
            </button>
          </div>

          <!-- 引用溯源卡片 -->
          <div v-if="turn.sources?.length" class="mt-2.5 border-t border-line-soft pt-2">
            <button
              type="button"
              class="inline-flex items-center gap-1 text-[11.5px] text-muted transition-colors hover:text-accent"
              :aria-expanded="Boolean(openSourceMap[turn.id])"
              @click="toggleSources(turn.id)"
            >
              <BookOpen :size="11.5" /> 引用来源 ({{ turn.sources.length }})
              <ChevronUp v-if="openSourceMap[turn.id]" :size="11.5" />
              <ChevronDown v-else :size="11.5" />
            </button>

            <div v-if="openSourceMap[turn.id]" class="mt-2 space-y-1.5">
              <button
                v-for="(citeItem, sIdx) in turn.sources"
                :key="sIdx"
                type="button"
                class="block w-full rounded-lg border border-line bg-paper/75 px-3 py-2 text-left transition-colors"
                :class="isJumpableCitation(citeItem) ? 'cursor-pointer hover:border-accent' : ''"
                @click="isJumpableCitation(citeItem) && emit('cite', citeItem)"
              >
                <span
                  class="text-[11px] font-semibold"
                  :class="isJumpableCitation(citeItem) ? 'text-accent' : 'text-muted'"
                >
                  {{ formatCitationBadge(citeItem) }}
                </span>
                <span class="mt-0.5 line-clamp-2 block text-[11px] leading-4 text-muted">
                  {{ citeItem.text }}
                </span>
              </button>
            </div>
          </div>
        </div>
      </article>

      <div
        v-if="isGenerating && !turns[turns.length - 1]?.content && !turns[turns.length - 1]?.reasoning"
        class="flex items-center gap-2 pl-11 text-[12.5px] text-muted"
      >
        <LoaderCircle :size="14" class="animate-spin text-accent" /> 正在检索笔记上下文并生成回答…
      </div>
    </div>

    <p v-if="noticeError" class="px-6 pb-2 text-[12px] text-red-600" role="alert">
      {{ noticeError }}
    </p>

    <!-- 底部提问栏：随时可问（不受索引构建阻塞）+ 清晰停止按钮 -->
    <footer class="p-3 pt-2 sm:p-4">
      <div class="flex items-center gap-2.5 rounded-xl border border-line bg-surface px-2 py-2 transition-colors focus-within:border-accent sm:px-3.5">
        <PenLine :size="16" class="shrink-0 text-muted max-sm:hidden" />
        <textarea
          v-model="draftQuestion"
          rows="1"
          class="h-7 min-w-0 flex-1 resize-none bg-transparent py-1 text-base leading-5 text-ink placeholder:text-faint focus-visible:outline-none sm:text-[14px]"
          :placeholder="turns.length ? '继续追问细节、公式或代码…' : '输入你的问题（无需等待索引完成）…'"
          aria-label="输入问题"
          @keydown="handleInputKeydown"
        />
        <span v-if="!isGenerating" class="text-[12px] text-faint max-sm:hidden">Enter 发送</span>
        <button
          v-if="isGenerating"
          type="button"
          class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-red-200 bg-red-50/70 px-3 text-[12.5px] font-medium text-red-600 transition-colors hover:border-red-300 hover:bg-red-50"
          title="停止生成"
          aria-label="停止生成"
          @click="abortGeneration"
        >
          <Square :size="12.5" class="fill-current" />
          <span>停止</span>
        </button>
        <button
          v-else
          type="button"
          class="flex h-9 w-10 shrink-0 items-center justify-center rounded-lg bg-accent text-white transition-colors hover:bg-accent-hover disabled:opacity-45"
          :disabled="!draftQuestion.trim()"
          aria-label="发送提问"
          @click="submitQuestion()"
        >
          <Send :size="15" />
        </button>
      </div>
    </footer>
  </section>
</template>
