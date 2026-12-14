<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { CheckCircle2, AlertCircle, ScanText, Eye, Trash2 } from 'lucide-vue-next'
import ApiKeyLink from './ApiKeyLink.vue'
import { api, type ApiVisualConfig, type ApiVisualConfigUpdate, type KeyframeStrategy } from '@/services/api'
import {
  formatModelDisplayLabel,
  formatModelSelectionKey,
  loadUsableModelGroups,
  type ModelOptionItem,
} from '@/utils/modelPicker'

defineEmits<{ 'open-models': [] }>()

interface VisualOptionGroup {
  providerId: string
  providerName: string
  models: ModelOptionItem[]
}

const config = ref<ApiVisualConfig | null>(null)
const optionGroups = ref<VisualOptionGroup[]>([])
const selectedKey = ref('')
const strategy = ref<KeyframeStrategy>('full')
const longcatKeyInput = ref('')
const loading = ref(true)
const saving = ref(false)
const clearingKey = ref(false)
const message = ref('')
const error = ref('')

const longcatReady = computed(() => config.value?.longcat_configured || Boolean(longcatKeyInput.value.trim()))

const allOptions = computed(() => optionGroups.value.flatMap(group => group.models))
const selectedOption = computed(() => allOptions.value.find(item => item.value === selectedKey.value) ?? null)

const longcatSourceText = computed(() => {
  const source = config.value?.longcat_source ?? 'none'
  if (source === 'config') return '已通过本页设置配置'
  if (source === 'env') return '已通过环境变量 LONGCAT_API_KEY 配置'
  return '未配置'
})

function formatVisualModelLabel(providerId: string, modelName: string): string {
  return formatModelDisplayLabel(providerId, modelName)
}

async function loadProviderModels(): Promise<VisualOptionGroup[]> {
  const groups = await loadUsableModelGroups()
  return groups.map(group => {
    const models = group.models
      .map(item => ({
        ...item,
        label: formatVisualModelLabel(item.providerId, item.modelName),
      }))
    return {
      providerId: group.provider.id,
      providerName: group.provider.name,
      models,
    }
  })
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [visualCfg, groups] = await Promise.all([api.getVisualConfig(), loadProviderModels()])
    config.value = visualCfg
    strategy.value = visualCfg.keyframe_strategy ?? 'full'
    const nextGroups: VisualOptionGroup[] = groups.map(group => ({
      ...group,
      models: [...group.models],
    }))

    if (visualCfg.longcat_model && !nextGroups.some(g => g.providerId === 'longcat')) {
      nextGroups.push({
        providerId: 'longcat',
        providerName: 'LongCat',
        models: [{
          value: formatModelSelectionKey('longcat', visualCfg.longcat_model),
          providerId: 'longcat',
          providerName: 'LongCat',
          modelName: visualCfg.longcat_model,
          label: visualCfg.longcat_model,
        }],
      })
    }
    if (visualCfg.provider_id && visualCfg.model_name) {
      const savedValue = formatModelSelectionKey(visualCfg.provider_id, visualCfg.model_name)
      const exists = nextGroups.some(group => group.models.some(item => item.value === savedValue))
      if (!exists) {
        const existingGroup = nextGroups.find(group => group.providerId === visualCfg.provider_id)
        const fallbackItem: ModelOptionItem = {
          value: savedValue,
          providerId: visualCfg.provider_id,
          providerName: existingGroup?.providerName || visualCfg.provider_id,
          modelName: visualCfg.model_name,
          label: formatVisualModelLabel(visualCfg.provider_id, visualCfg.model_name),
        }
        if (existingGroup) {
          existingGroup.models.unshift(fallbackItem)
        } else {
          nextGroups.unshift({
            providerId: visualCfg.provider_id,
            providerName: visualCfg.provider_id,
            models: [fallbackItem],
          })
        }
      }
      optionGroups.value = nextGroups
      selectedKey.value = savedValue
    } else {
      optionGroups.value = nextGroups
      const flat = nextGroups.flatMap(group => group.models)
      selectedKey.value = flat[0]?.value ?? ''
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  message.value = ''
  error.value = ''
  try {
    const payload: ApiVisualConfigUpdate = { keyframe_strategy: strategy.value }
    if (selectedOption.value && (selectedOption.value.providerId !== config.value?.provider_id ||
        selectedOption.value.modelName !== config.value?.model_name)) {
      payload.provider_id = selectedOption.value.providerId
      payload.model_name = selectedOption.value.modelName
    }
    if (longcatKeyInput.value.trim()) {
      payload.longcat_api_key = longcatKeyInput.value.trim()
    }
    await api.saveVisualConfig(payload)
    longcatKeyInput.value = ''
    await load()
    message.value = '画面识别配置已保存。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    saving.value = false
  }
}

async function clearLongcatKey() {
  clearingKey.value = true
  message.value = ''
  error.value = ''
  try {
    await api.saveVisualConfig({ clear_longcat_key: true })
    longcatKeyInput.value = ''
    await load()
    message.value = '已清除本页保存的 LongCat API Key。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    clearingKey.value = false
  }
}

onMounted(load)
</script>

<template>
  <section class="space-y-4" aria-labelledby="visual-settings-heading">
    <div>
      <h2 id="visual-settings-heading" class="text-[16px] font-semibold">画面识别</h2>
      <p class="mt-1 text-[12px] leading-6 text-muted">
        电脑自动挑选关键画面。你可以只让模型看难图，也可以让它看全部关键画面。
      </p>
    </div>

    <p v-if="loading" class="text-sm text-muted" role="status">正在读取画面识别配置…</p>

    <template v-else-if="config">
      <fieldset v-if="config.keyframe_strategy" class="grid grid-cols-1 gap-3 sm:grid-cols-2" :disabled="saving">
        <legend class="sr-only">视频画面识别方式</legend>
        <label
          v-for="option in (['budget', 'full'] as const)" :key="option"
          class="flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors focus-within:ring-2 focus-within:ring-accent/30"
          :class="strategy === option ? 'border-accent bg-accent/5' : 'border-line bg-surface hover:border-accent/50'"
        >
          <component :is="option === 'budget' ? ScanText : Eye" :size="18" class="mt-0.5 shrink-0 text-accent" aria-hidden="true" />
          <span class="min-w-0 flex-1">
            <span class="block text-sm font-semibold text-ink">{{ option === 'budget' ? '本机优先' : '完整识别' }}</span>
            <span v-if="option === 'budget'" class="mt-1.5 block text-xs leading-5 text-muted">
              先在本机读中英文。看不清的公式、代码和图表交给 LongCat，每个视频最多 {{ config.review_request_limit }} 次，每次最多 2 张。
            </span>
            <span v-else class="mt-1.5 block text-xs leading-5 text-muted">
              所有关键画面都由下方模型识别，必要时再核对高清原图。适合图表和演示较多的视频。
            </span>
          </span>
          <input v-model="strategy" type="radio" name="video-recognition" :value="option" class="mt-1 accent-[var(--color-accent)]" />
        </label>
      </fieldset>

      <div v-if="strategy === 'budget'" class="rounded-xl border border-line bg-surface px-4 py-3 text-xs leading-5 text-muted" role="status">
        <p class="flex items-center gap-2 font-medium text-ink">
          <CheckCircle2 v-if="config.ocr_available" :size="15" class="text-success" />
          <AlertCircle v-else :size="15" class="text-warning" />
          {{ config.ocr_model }} · {{ config.ocr_available ? '本机已就绪' : '本机 OCR 未安装' }}
        </p>
        <p v-if="!config.ocr_available" class="mt-1">请先安装本机 OCR 组件，或手动选择完整识别。</p>
        <p v-else-if="longcatReady" class="mt-1">只将选中的疑难图片直接发给 LongCat，可能产生费用。复核失败时保留本机结果，标记待核对。</p>
        <p v-else class="mt-1">未配置 LongCat 时，视频只在本机读图。疑难内容会标记为待核对。</p>
      </div>

      <!-- 默认视觉模型选择 -->
      <div class="rounded-xl border border-line bg-surface p-4 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <label for="visual-model-select" class="text-[13px] font-medium text-ink">
            {{ strategy === 'budget' ? '图文帖使用的视觉模型' : '完整识别与图文帖使用的视觉模型' }}
          </label>
          <button type="button" class="text-[11.5px] text-accent hover:underline" @click="$emit('open-models')">
            管理模型服务 →
          </button>
        </div>

        <select
          id="visual-model-select"
          v-model="selectedKey"
          aria-label="默认视觉模型"
          :disabled="saving || !allOptions.length"
          class="h-10 w-full rounded-[9px] border border-line bg-paper px-3 text-[12.5px] text-ink outline-none focus:border-accent focus:bg-surface"
        >
          <option v-if="!allOptions.length" value="">尚未在「模型服务」中启用可用模型</option>
          <optgroup v-for="group in optionGroups" :key="group.providerId" :label="group.providerName">
            <option v-for="opt in group.models" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </optgroup>
        </select>

        <p class="text-[11.5px] leading-5 text-muted">
          请选择支持图片输入的模型。远程服务会收到图片，图文帖单独识别。生成笔记仍使用工作台所选的写作模型。
        </p>
      </div>

      <!-- 可选 LongCat API Key -->
      <div class="rounded-xl border border-line bg-surface p-4 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <label for="longcat-key-input" class="text-[13px] font-medium text-ink">
            LongCat API Key（图片识别）
          </label>
          <span
            class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium"
            :class="
              config.longcat_configured
                ? 'border-success/25 bg-success/10 text-success'
                : 'border-line bg-surface-2 text-muted'
            "
          >
            {{ longcatSourceText }}
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <input
            id="longcat-key-input"
            v-model="longcatKeyInput"
            type="password"
            autocomplete="off"
            spellcheck="false"
            aria-label="LongCat API Key"
            :disabled="saving || clearingKey"
            :placeholder="
              config.longcat_source === 'config'
                ? '已保存密钥（出于安全不回显；输入新 Key 可覆盖，留空保持不变）'
                : config.longcat_source === 'env'
                  ? '当前读取环境变量 LONGCAT_API_KEY（输入新 Key 可覆盖）'
                  : '粘贴在 LongCat 开放平台创建的 API Key'
            "
            class="h-10 min-w-0 flex-1 rounded-[9px] border border-line bg-paper px-3 font-mono text-[12px] text-ink outline-none focus:border-accent focus:bg-surface"
          />
          <button
            v-if="config.longcat_source === 'config'"
            type="button"
            class="inline-flex h-10 items-center gap-1.5 rounded-[9px] border border-line px-3 text-[12px] text-muted hover:border-red-300 hover:text-red-600 disabled:opacity-50"
            :disabled="saving || clearingKey"
            @click="clearLongcatKey"
          >
            <Trash2 :size="13" />
            {{ clearingKey ? '清除中…' : '清除已存 Key' }}
          </button>
        </div>

        <div class="space-y-1">
          <ApiKeyLink provider="LongCat" />
          <p class="text-[11px] text-faint">
            密钥保存在本机。疑难图复核和完整识别中的 LongCat 共用此密钥。
          </p>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="rounded-lg bg-accent px-4 py-2.5 text-[12px] text-white disabled:opacity-50"
          :disabled="saving || clearingKey || (strategy === 'budget' ? !config.ocr_available : !selectedOption && !longcatKeyInput.trim())"
          @click="save"
        >
          {{ saving ? '保存中…' : '保存画面识别配置' }}
        </button>
      </div>

      <p v-if="message" class="text-[12px] text-success" role="status">{{ message }}</p>
    </template>

    <p v-if="error" class="text-[12px] text-red-600" role="alert">
      {{ error }} <button type="button" class="underline" @click="load">重试读取</button>
    </p>
  </section>
</template>
