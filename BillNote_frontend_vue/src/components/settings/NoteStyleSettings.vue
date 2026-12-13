<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import {
  BookOpenText,
  Check,
  ChevronDown,
  Copy,
  Pencil,
  PenTool,
  Plus,
  Sparkles,
  Trash2,
  X,
} from 'lucide-vue-next'
import {
  api,
  type ApiBuiltinNoteStyle,
  type ApiCustomNoteStyle,
  type ApiNoteStylesData,
} from '@/services/api'
import {
  CUSTOM_STYLE_PROMPT_TEMPLATE,
  FALLBACK_BUILTIN_NOTE_STYLES,
} from '@/utils/noteStyles'

const MAX_CUSTOM_STYLES = 30
const MAX_NAME_LEN = 32
const MAX_PROMPT_LEN = 6000
const CORE_CATEGORIES = ['学习', '效率', '创作']

const loading = ref(true)
const error = ref('')
const statusMessage = ref('')

const defaultStyle = ref('detailed')
const builtinStyles = ref<ApiBuiltinNoteStyle[]>([...FALLBACK_BUILTIN_NOTE_STYLES])
const customStyles = ref<ApiCustomNoteStyle[]>([])

const activeCategory = ref<string>('全部')
const savingDefaultId = ref('')
const copiedKey = ref('')
let copiedTimer: number | undefined

// 自定义风格内联表单状态
const editorCardRef = ref<HTMLElement | null>(null)
const nameInputRef = ref<HTMLInputElement | null>(null)
const editorOpen = ref(false)
const editingId = ref<string | null>(null)
const formName = ref('')
const formDescription = ref('')
const formPrompt = ref('')
const formError = ref('')
const savingCustom = ref(false)
const confirmDeleteId = ref<string | null>(null)
const deletingId = ref('')

const defaultStyleLabel = computed(() => {
  const custom = customStyles.value.find(item => (item.value || item.id) === defaultStyle.value)
  if (custom) return custom.label || custom.name
  const builtin = builtinStyles.value.find(item => item.value === defaultStyle.value)
  return builtin?.label || defaultStyle.value
})

const categoryTabs = computed(() => {
  const extraCategories = Array.from(
    new Set(
      builtinStyles.value
        .map(item => item.category)
        .filter((cat): cat is string => Boolean(cat) && !CORE_CATEGORIES.includes(cat)),
    ),
  )
  const ordered = ['全部', ...CORE_CATEGORIES, ...extraCategories]
  return ordered.map(category => ({
    key: category,
    label: category,
    count:
      category === '全部'
        ? builtinStyles.value.length
        : builtinStyles.value.filter(item => item.category === category).length,
  }))
})

const filteredBuiltinStyles = computed(() => {
  if (activeCategory.value === '全部') return builtinStyles.value
  return builtinStyles.value.filter(item => item.category === activeCategory.value)
})

const canCreateMore = computed(() => customStyles.value.length < MAX_CUSTOM_STYLES)

function applyPayload(data?: Partial<ApiNoteStylesData> | null): boolean {
  if (!data) return false
  let touched = false
  if (Array.isArray(data.builtin) && data.builtin.length) {
    builtinStyles.value = data.builtin
    touched = true
  }
  if (Array.isArray(data.custom)) {
    customStyles.value = data.custom
    touched = true
  }
  if (typeof data.default_style === 'string' && data.default_style) {
    defaultStyle.value = data.default_style
    touched = true
  }
  return touched
}

async function load(silent = false) {
  if (!silent) loading.value = true
  error.value = ''
  try {
    const data = await api.getNoteStyles()
    applyPayload(data)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    if (!silent) loading.value = false
  }
}

function resetEditor() {
  editingId.value = null
  formName.value = ''
  formDescription.value = ''
  formPrompt.value = ''
  formError.value = ''
}

async function openCreateEditor(seed?: { name?: string; description?: string; prompt?: string }) {
  statusMessage.value = ''
  confirmDeleteId.value = null
  if (!canCreateMore.value && !editingId.value) {
    formError.value = `最多支持保存 ${MAX_CUSTOM_STYLES} 套自定义风格，请先删除不需要的风格。`
    return
  }
  editingId.value = null
  formName.value = (seed?.name ?? '').slice(0, MAX_NAME_LEN)
  formDescription.value = seed?.description ?? ''
  formPrompt.value = seed?.prompt ?? ''
  formError.value = ''
  editorOpen.value = true
  await nextTick()
  editorCardRef.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  nameInputRef.value?.focus()
}

async function openEditEditor(item: ApiCustomNoteStyle) {
  statusMessage.value = ''
  confirmDeleteId.value = null
  editingId.value = item.id || item.value
  formName.value = item.name || item.label
  formDescription.value = item.description || ''
  formPrompt.value = item.prompt || ''
  formError.value = ''
  editorOpen.value = true
  await nextTick()
  editorCardRef.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
  nameInputRef.value?.focus()
}

function closeEditor() {
  editorOpen.value = false
  resetEditor()
}

function fillRecommendedTemplate() {
  formError.value = ''
  formPrompt.value = CUSTOM_STYLE_PROMPT_TEMPLATE
}

function forkBuiltinStyle(item: ApiBuiltinNoteStyle) {
  const cleanLabel = item.label.replace(/（推荐）|\(推荐\)/g, '').trim()
  const suffix = ' · 自定义'
  const baseName =
    cleanLabel.length + suffix.length <= MAX_NAME_LEN
      ? `${cleanLabel}${suffix}`
      : cleanLabel.slice(0, MAX_NAME_LEN)
  void openCreateEditor({
    name: baseName,
    description: item.description,
    prompt: item.prompt,
  })
}

async function saveCustomStyle() {
  if (savingCustom.value) return
  const name = formName.value.trim()
  const description = formDescription.value.trim()
  const prompt = formPrompt.value.trim()

  if (!name) {
    formError.value = '请填写风格名称。'
    return
  }
  if (name.length > MAX_NAME_LEN) {
    formError.value = `风格名称不能超过 ${MAX_NAME_LEN} 个字。`
    return
  }
  if (!prompt) {
    formError.value = '请填写提示词指令，或点击「填入推荐结构模板」快速开始。'
    return
  }
  if (prompt.length > MAX_PROMPT_LEN) {
    formError.value = `提示词指令不能超过 ${MAX_PROMPT_LEN} 字。`
    return
  }

  savingCustom.value = true
  formError.value = ''
  statusMessage.value = ''
  error.value = ''

  try {
    const isEditing = Boolean(editingId.value)
    const response = isEditing
      ? await api.updateCustomNoteStyle(editingId.value!, { name, description, prompt })
      : await api.createCustomNoteStyle({ name, description, prompt })
    if (!applyPayload(response) || !Array.isArray(response?.custom)) {
      await load(true)
    }
    closeEditor()
    statusMessage.value = isEditing ? `已更新自定义风格「${name}」。` : `已创建自定义风格「${name}」。`
  } catch (cause) {
    formError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    savingCustom.value = false
  }
}

async function setAsDefault(styleValue: string, styleLabel: string) {
  if (savingDefaultId.value || defaultStyle.value === styleValue) return
  savingDefaultId.value = styleValue
  statusMessage.value = ''
  error.value = ''
  try {
    const result = await api.setDefaultNoteStyle(styleValue)
    defaultStyle.value = result?.default_style || styleValue
    statusMessage.value = `已将「${styleLabel}」设为默认笔记风格。`
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    savingDefaultId.value = ''
  }
}

async function deleteCustomStyle(item: ApiCustomNoteStyle) {
  const id = item.id || item.value
  if (!id || deletingId.value) return
  deletingId.value = id
  statusMessage.value = ''
  error.value = ''
  try {
    const response = await api.deleteCustomNoteStyle(id)
    if (!applyPayload(response) || !Array.isArray(response?.custom)) {
      await load(true)
    }
    if (editingId.value === id) closeEditor()
    confirmDeleteId.value = null
    statusMessage.value = `已删除自定义风格「${item.label || item.name}」。`
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    deletingId.value = ''
  }
}

async function copyPrompt(key: string, text: string) {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    document.execCommand('copy')
    textarea.remove()
  }
  copiedKey.value = key
  if (copiedTimer) window.clearTimeout(copiedTimer)
  copiedTimer = window.setTimeout(() => {
    copiedKey.value = ''
  }, 1800)
}

function formatUpdatedAt(raw?: string): string {
  if (!raw) return ''
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return ''
  return new Intl.DateTimeFormat('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="note-style-settings space-y-6" aria-labelledby="note-style-heading">
    <!-- 顶部标题与当前默认风格提示 -->
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0">
        <h2 id="note-style-heading" class="text-[18px] font-semibold text-ink">笔记风格</h2>
        <p class="mt-1 text-[12px] leading-6 text-muted">
          管理默认写作风格与个人专属提示词。设为默认后，首页单集与合集批量生成都会自动选用。
        </p>
      </div>
      <span
        class="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-accent/25 bg-accent-soft px-3 py-1 text-[11.5px] font-medium text-accent"
      >
        <BookOpenText :size="13" />
        当前默认：{{ defaultStyleLabel }}
      </span>
    </div>

    <p v-if="loading" class="text-[12.5px] text-muted" role="status">正在读取笔记风格配置…</p>

    <template v-else>
      <p
        v-if="statusMessage"
        class="flex items-center gap-2 rounded-[10px] border border-accent/20 bg-accent-soft/75 px-3.5 py-2.5 text-[12px] text-accent"
        role="status"
      >
        <Check :size="14" class="shrink-0" />
        <span>{{ statusMessage }}</span>
      </p>

      <p
        v-if="error"
        class="rounded-[10px] border border-red-200 bg-red-50/70 px-3.5 py-2.5 text-[12px] text-red-700"
        role="alert"
      >
        {{ error }}
        <button type="button" class="ml-1.5 font-medium underline" @click="load()">重试读取</button>
      </p>

      <!-- Section 1: 自定义风格（个人专属提示词） -->
      <div class="space-y-3.5">
        <div class="flex flex-wrap items-end justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <h3 class="text-[15px] font-semibold text-ink">自定义风格</h3>
              <span class="rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-muted">
                {{ customStyles.length }} / {{ MAX_CUSTOM_STYLES }}
              </span>
            </div>
            <p class="mt-1 text-[12px] leading-5 text-muted">
              为特定学科、复习卡片或工作复盘沉淀专属提示词，自动同步至首页风格下拉菜单。
            </p>
          </div>

          <button
            type="button"
            class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[9px] bg-accent px-3.5 text-[12.5px] font-medium text-white disabled:opacity-50"
            :disabled="savingCustom || (!editorOpen && !canCreateMore)"
            @click="editorOpen && !editingId ? closeEditor() : openCreateEditor()"
          >
            <Plus :size="14" />
            新建风格
          </button>
        </div>

        <!-- 新建 / 编辑内联卡片 -->
        <form
          v-if="editorOpen"
          ref="editorCardRef"
          class="space-y-3.5 rounded-xl border border-accent/35 bg-paper p-4 sm:p-5"
          @submit.prevent="saveCustomStyle"
        >
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <PenTool :size="14" class="text-accent" />
              <h4 class="text-[13.5px] font-semibold text-ink">
                {{ editingId ? '编辑自定义风格' : '新建自定义风格' }}
              </h4>
            </div>
            <button
              type="button"
              class="inline-flex h-7 w-7 items-center justify-center rounded-md text-faint hover:bg-surface-2 hover:text-ink"
              aria-label="关闭风格编辑器"
              @click="closeEditor"
            >
              <X :size="14" />
            </button>
          </div>

          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label class="block space-y-1 text-[12px]">
              <span class="flex items-center justify-between text-muted">
                <span class="font-medium text-ink">风格名称 <span class="text-accent">*</span></span>
                <span class="text-[11px] text-faint">{{ formName.trim().length }} / {{ MAX_NAME_LEN }}</span>
              </span>
              <input
                ref="nameInputRef"
                v-model="formName"
                type="text"
                :maxlength="MAX_NAME_LEN"
                aria-label="风格名称"
                :disabled="savingCustom"
                placeholder="例如：嵌入式复习卡片"
                class="h-9 w-full rounded-[8px] border border-line bg-surface px-3 text-[12.5px] text-ink outline-none focus:border-accent"
              />
            </label>

            <label class="block space-y-1 text-[12px]">
              <span class="flex items-center justify-between text-muted">
                <span class="font-medium text-ink">一句话简介</span>
                <span class="text-[11px] text-faint">选填</span>
              </span>
              <input
                v-model="formDescription"
                type="text"
                maxlength="80"
                aria-label="风格简介"
                :disabled="savingCustom"
                placeholder="例如：按概念、寄存器要点与常见坑点整理卡片"
                class="h-9 w-full rounded-[8px] border border-line bg-surface px-3 text-[12.5px] text-ink outline-none focus:border-accent"
              />
            </label>
          </div>

          <div class="space-y-1.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <label for="custom-style-prompt" class="text-[12px] font-medium text-ink">
                提示词指令 <span class="text-accent">*</span>
              </label>
              <div class="flex items-center gap-2.5">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded-md border border-accent/30 bg-accent-soft px-2.5 py-1 text-[11.5px] font-medium text-accent hover:border-accent"
                  :disabled="savingCustom"
                  @click="fillRecommendedTemplate"
                >
                  <Sparkles :size="12" />
                  填入推荐结构模板
                </button>
                <span class="text-[11px] text-faint">{{ formPrompt.trim().length }} / {{ MAX_PROMPT_LEN }}</span>
              </div>
            </div>
            <textarea
              id="custom-style-prompt"
              v-model="formPrompt"
              rows="8"
              :maxlength="MAX_PROMPT_LEN"
              aria-label="提示词指令"
              :disabled="savingCustom"
              placeholder="写明你希望模型遵循的章节结构、语气风格、表格/公式规范与输出重点…"
              class="w-full rounded-[9px] border border-line bg-surface p-3 text-[12.5px] leading-6 text-ink outline-none focus:border-accent"
            />
          </div>

          <p v-if="formError" class="text-[12px] text-red-600" role="alert">{{ formError }}</p>

          <div class="flex flex-wrap items-center gap-2.5 pt-0.5">
            <button
              type="submit"
              class="h-9 rounded-[8px] bg-accent px-4 text-[12.5px] font-medium text-white disabled:opacity-50"
              :disabled="savingCustom"
            >
              {{ savingCustom ? '保存中…' : editingId ? '保存修改' : '保存风格' }}
            </button>
            <button
              type="button"
              class="h-9 rounded-[8px] border border-line bg-surface px-3.5 text-[12.5px] text-muted hover:bg-surface-2 hover:text-ink"
              :disabled="savingCustom"
              @click="closeEditor"
            >
              取消
            </button>
          </div>
        </form>

        <!-- 已保存的自定义风格列表 -->
        <div
          v-if="!customStyles.length && !editorOpen"
          class="rounded-xl border border-dashed border-line bg-paper/70 px-5 py-6 text-center"
        >
          <p class="text-[12.5px] font-medium text-ink-2">还没有自定义风格</p>
          <p class="mt-1 text-[12px] leading-5 text-muted">
            点击右上角「新建风格」编写专属提示词，或展开下方任意内置风格一键复制为模板。
          </p>
        </div>

        <div v-else-if="customStyles.length" class="space-y-2.5">
          <article
            v-for="item in customStyles"
            :key="item.id || item.value"
            class="min-w-0 rounded-xl border p-4 transition-colors"
            :class="
              defaultStyle === (item.value || item.id)
                ? 'border-accent/45 bg-accent-soft/25'
                : 'border-line bg-surface hover:border-accent/30'
            "
          >
            <div class="flex flex-wrap items-start justify-between gap-2.5">
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <h4 class="text-[14px] font-semibold text-ink">{{ item.label || item.name }}</h4>
                  <span class="rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[10.5px] text-muted">
                    自定义
                  </span>
                  <span
                    v-if="defaultStyle === (item.value || item.id)"
                    class="inline-flex items-center gap-1 rounded-full border border-accent/30 bg-accent-soft px-2 py-0.5 text-[10.5px] font-medium text-accent"
                  >
                    <Check :size="11" />
                    当前默认
                  </span>
                </div>
                <p class="mt-1.5 text-[12px] leading-5 text-muted">
                  {{ item.description || '已保存自定义提示词，可在首页风格下拉菜单直接选用。' }}
                </p>
                <p v-if="formatUpdatedAt(item.updated_at)" class="mt-1 text-[11px] text-faint">
                  更新于 {{ formatUpdatedAt(item.updated_at) }}
                </p>
              </div>

              <div class="flex shrink-0 flex-wrap items-center gap-1.5">
                <button
                  v-if="defaultStyle !== (item.value || item.id)"
                  type="button"
                  class="rounded-[7px] border border-line bg-paper px-2.5 py-1.5 text-[11.5px] font-medium text-muted hover:border-accent hover:bg-accent-soft hover:text-accent disabled:opacity-50"
                  :disabled="savingDefaultId === (item.value || item.id) || deletingId === item.id"
                  @click="setAsDefault(item.value || item.id, item.label || item.name)"
                >
                  {{ savingDefaultId === (item.value || item.id) ? '设置中…' : '设为默认' }}
                </button>
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded-[7px] border border-line bg-surface px-2.5 py-1.5 text-[11.5px] text-muted hover:border-accent/40 hover:text-ink disabled:opacity-50"
                  :disabled="deletingId === item.id"
                  @click="openEditEditor(item)"
                >
                  <Pencil :size="12" />
                  编辑
                </button>

                <template v-if="confirmDeleteId === item.id">
                  <button
                    type="button"
                    class="rounded-[7px] border border-red-300 bg-red-600 px-2.5 py-1.5 text-[11.5px] font-medium text-white hover:bg-red-700 disabled:opacity-50"
                    :disabled="deletingId === item.id"
                    @click="deleteCustomStyle(item)"
                  >
                    {{ deletingId === item.id ? '删除中…' : '确认删除' }}
                  </button>
                  <button
                    type="button"
                    class="rounded-[7px] border border-line bg-surface px-2 py-1.5 text-[11.5px] text-muted hover:text-ink"
                    :disabled="deletingId === item.id"
                    @click="confirmDeleteId = null"
                  >
                    取消
                  </button>
                </template>
                <button
                  v-else
                  type="button"
                  class="inline-flex items-center gap-1 rounded-[7px] border border-line bg-surface px-2.5 py-1.5 text-[11.5px] text-muted hover:border-red-300 hover:text-red-600 disabled:opacity-50"
                  :disabled="deletingId === item.id"
                  @click="confirmDeleteId = item.id"
                >
                  <Trash2 :size="12" />
                  删除
                </button>
              </div>
            </div>

            <details class="style-prompt-details mt-3 rounded-lg border border-line-soft bg-paper/85">
              <summary class="flex cursor-pointer items-center justify-between gap-2 px-3 py-2 text-[11.5px] font-medium text-muted hover:text-ink">
                <span>查看提示词</span>
                <ChevronDown :size="14" class="style-prompt-chevron shrink-0 text-faint" />
              </summary>
              <div class="space-y-2.5 border-t border-line-soft px-3 py-2.5">
                <pre class="max-h-56 overflow-y-auto whitespace-pre-wrap break-words font-sans text-[11.5px] leading-6 text-ink-2">{{ item.prompt }}</pre>
                <div class="flex flex-wrap items-center gap-2 pt-0.5">
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[11px] text-muted hover:border-accent/40 hover:text-ink"
                    @click="copyPrompt(`custom:${item.id}`, item.prompt)"
                  >
                    <Check v-if="copiedKey === `custom:${item.id}`" :size="12" class="text-success" />
                    <Copy v-else :size="12" />
                    {{ copiedKey === `custom:${item.id}` ? '已复制' : '复制提示词' }}
                  </button>
                </div>
              </div>
            </details>
          </article>
        </div>
      </div>

      <!-- Section 2: 内置风格库（13 套，支持分类筛选） -->
      <div class="space-y-4 border-t border-line-soft pt-6">
        <div class="flex flex-wrap items-end justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <h3 class="text-[15px] font-semibold text-ink">内置风格库</h3>
              <span class="rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-muted">
                {{ builtinStyles.length }} 套
              </span>
            </div>
            <p class="mt-1 text-[12px] leading-5 text-muted">
              按场景精选的写作模板。可展开查看完整提示词，或一键以此为模板新建个人定制版。
            </p>
          </div>

          <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="内置风格分类筛选">
            <button
              v-for="tab in categoryTabs"
              :key="tab.key"
              type="button"
              :aria-pressed="activeCategory === tab.key"
              class="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12px] transition-colors"
              :class="
                activeCategory === tab.key
                  ? 'border-accent/35 bg-accent-soft font-medium text-accent'
                  : 'border-line bg-surface text-muted hover:border-accent/30 hover:text-ink'
              "
              @click="activeCategory = tab.key"
            >
              <span>{{ tab.label }}</span>
              <span class="text-[10.5px] opacity-75">{{ tab.count }}</span>
            </button>
          </div>
        </div>

        <div class="grid grid-cols-1 items-start gap-3.5 md:grid-cols-2">
          <article
            v-for="item in filteredBuiltinStyles"
            :key="item.value"
            class="flex min-w-0 flex-col justify-between gap-3 rounded-xl border p-4 transition-colors"
            :class="
              defaultStyle === item.value
                ? 'border-accent/45 bg-accent-soft/25'
                : 'border-line bg-surface hover:border-accent/35'
            "
          >
            <div class="space-y-2">
              <div class="flex items-start justify-between gap-2.5">
                <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                  <h4 class="text-[13.5px] font-semibold leading-snug text-ink">{{ item.label }}</h4>
                  <span
                    class="rounded-full border border-line bg-surface-2 px-2 py-0.5 text-[10.5px] font-medium text-muted"
                  >
                    {{ item.category || '通用' }}
                  </span>
                </div>

                <span
                  v-if="defaultStyle === item.value"
                  class="inline-flex shrink-0 items-center gap-1 rounded-full border border-accent/30 bg-accent-soft px-2.5 py-0.5 text-[11px] font-medium text-accent"
                >
                  <Check :size="11" />
                  当前默认
                </span>
                <button
                  v-else
                  type="button"
                  class="shrink-0 rounded-[7px] border border-line bg-paper px-2.5 py-1 text-[11.5px] font-medium text-muted hover:border-accent hover:bg-accent-soft hover:text-accent disabled:opacity-50"
                  :disabled="savingDefaultId === item.value"
                  @click="setAsDefault(item.value, item.label)"
                >
                  {{ savingDefaultId === item.value ? '设置中…' : '设为默认' }}
                </button>
              </div>

              <p class="text-[12px] leading-[1.65] text-muted">
                {{ item.description }}
              </p>
            </div>

            <details class="style-prompt-details rounded-lg border border-line-soft bg-paper/85">
              <summary class="flex cursor-pointer items-center justify-between gap-2 px-3 py-2 text-[11.5px] font-medium text-muted hover:text-ink">
                <span>查看提示词</span>
                <ChevronDown :size="14" class="style-prompt-chevron shrink-0 text-faint" />
              </summary>
              <div class="space-y-2.5 border-t border-line-soft px-3 py-2.5">
                <pre class="max-h-56 overflow-y-auto whitespace-pre-wrap break-words font-sans text-[11.5px] leading-6 text-ink-2">{{ item.prompt }}</pre>
                <div class="flex flex-wrap items-center gap-2 pt-0.5">
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[11px] text-muted hover:border-accent/40 hover:text-ink"
                    @click="copyPrompt(`builtin:${item.value}`, item.prompt)"
                  >
                    <Check v-if="copiedKey === `builtin:${item.value}`" :size="12" class="text-success" />
                    <Copy v-else :size="12" />
                    {{ copiedKey === `builtin:${item.value}` ? '已复制' : '复制提示词' }}
                  </button>
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded-md border border-accent/25 bg-accent-soft/70 px-2.5 py-1 text-[11px] font-medium text-accent hover:border-accent"
                    :disabled="!canCreateMore"
                    @click="forkBuiltinStyle(item)"
                  >
                    <PenTool :size="11" />
                    以此为模板新建
                  </button>
                </div>
              </div>
            </details>
          </article>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.note-style-settings h3,
.note-style-settings h4 {
  font-family: var(--font-sans);
}

.style-prompt-details > summary {
  list-style: none;
}

.style-prompt-details > summary::-webkit-details-marker {
  display: none;
}

.style-prompt-chevron {
  transition: transform 150ms ease;
}

.style-prompt-details[open] .style-prompt-chevron {
  transform: rotate(180deg);
}
</style>
