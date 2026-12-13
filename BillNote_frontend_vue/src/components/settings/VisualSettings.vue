<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { CheckCircle2, AlertCircle, Eye, KeyRound, Trash2 } from 'lucide-vue-next'
import { api, type ApiVisualConfig } from '@/services/api'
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
const longcatKeyInput = ref('')
const loading = ref(true)
const saving = ref(false)
const clearingKey = ref(false)
const message = ref('')
const error = ref('')

const keyframesReady = computed(() => Boolean(config.value?.mode_ready?.keyframes ?? config.value?.ready))
const agentClipsReady = computed(() => Boolean(config.value?.mode_ready?.['agent-clips']))
const keyframesMissing = computed(() => config.value?.mode_missing?.keyframes ?? config.value?.missing ?? [])
const agentClipsMissing = computed(() => config.value?.mode_missing?.['agent-clips'] ?? [])

const allOptions = computed(() => optionGroups.value.flatMap(group => group.models))
const selectedOption = computed(() => allOptions.value.find(item => item.value === selectedKey.value) ?? null)

const longcatSourceText = computed(() => {
  const source = config.value?.longcat_source ?? 'none'
  if (source === 'config') return '已通过本页设置配置'
  if (source === 'env') return '已通过环境变量 LONGCAT_API_KEY 配置'
  return '未配置（仅自动选段需要）'
})

function formatVisualModelLabel(providerId: string, modelName: string): string {
  const base = formatModelDisplayLabel(providerId, modelName)
  return modelName.toLowerCase() === 'deepseek-v4.1-flash' ? `${base} · 推荐` : base
}

async function loadProviderModels(): Promise<VisualOptionGroup[]> {
  const groups = await loadUsableModelGroups()
  return groups.map(group => {
    const models = [...group.models]
      .sort((a, b) => {
        const aPref = a.modelName.toLowerCase() === 'deepseek-v4.1-flash' ? 0 : 1
        const bPref = b.modelName.toLowerCase() === 'deepseek-v4.1-flash' ? 0 : 1
        return aPref - bPref
      })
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
    const nextGroups: VisualOptionGroup[] = groups.map(group => ({
      ...group,
      models: [...group.models],
    }))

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
      const preferred =
        flat.find(item => item.modelName.toLowerCase() === 'deepseek-v4.1-flash') ?? flat[0]
      selectedKey.value = preferred?.value ?? ''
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
    const payload: { provider_id?: string; model_name?: string; longcat_api_key?: string } = {}
    if (selectedOption.value) {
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
        为智能识别选择能看图的模型。需要分析连续动作时，可另行配置 LongCat 自动选段。
      </p>
    </div>

    <p v-if="loading" class="text-sm text-muted" role="status">正在读取画面识别配置…</p>

    <template v-else-if="config">
      <!-- 双模式就绪状态卡 -->
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div class="rounded-xl border border-line bg-surface p-4 space-y-2">
          <div class="flex items-center justify-between gap-2">
            <span class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <Eye :size="14" class="text-accent" /> 智能识别
            </span>
            <span
              class="inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium"
              :class="keyframesReady ? 'border-success/25 bg-success/10 text-success' : 'border-warning/25 bg-warning/10 text-warning'"
            >
              <CheckCircle2 v-if="keyframesReady" :size="12" />
              <AlertCircle v-else :size="12" />
              {{ keyframesReady ? '已就绪' : '未就绪' }}
            </span>
          </div>
          <p class="text-[11.5px] leading-5 text-muted">
            在本机定位画面变化，选取最多 {{ config.max_frames || 40 }} 帧。先看拼图，再对代码、板书和细小参数按需复核高清原帧。使用远程模型时会将图片发给服务商，复核可能增加费用。
          </p>
          <p class="text-[11px] text-faint">
            当前生效模型：<span class="font-mono text-ink-2">{{ config.model || config.model_name || '未配置' }}</span>
          </p>
          <p v-if="!keyframesReady && keyframesMissing.length" class="text-[11px] text-amber-700">
            缺少配置：{{ keyframesMissing.join('、') }}
          </p>
        </div>

        <div class="rounded-xl border border-line bg-surface p-4 space-y-2">
          <div class="flex items-center justify-between gap-2">
            <span class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <KeyRound :size="14" class="text-accent" /> 自动选段
            </span>
            <span
              class="inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium"
              :class="agentClipsReady ? 'border-success/25 bg-success/10 text-success' : 'border-line bg-surface-2 text-muted'"
            >
              <CheckCircle2 v-if="agentClipsReady" :size="12" />
              <AlertCircle v-else :size="12" />
              {{ agentClipsReady ? '已就绪' : '未就绪' }}
            </span>
          </div>
          <p class="text-[11.5px] leading-5 text-muted">
            LongCat 结合带时间戳的转写和画面变化，自动挑选最多 4 个重点片段。使用前需要同意将含音轨的片段上传至 Uguu 公网临时空间。
          </p>
          <p v-if="!agentClipsReady && agentClipsMissing.length" class="text-[11px] text-muted">
            缺少配置：{{ agentClipsMissing.join('、') }}
          </p>
        </div>
      </div>

      <!-- 默认视觉模型选择 -->
      <div class="rounded-xl border border-line bg-surface p-4 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <label for="visual-model-select" class="text-[13px] font-medium text-ink">
            智能识别使用的视觉模型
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
          从「模型服务」所有已启用供应商（含本机 CLI 与 API 服务）中汇总可选模型，优先推荐 <span class="font-mono text-ink-2">deepseek-v4.1-flash</span> 或支持多模态读图的视觉模型。
        </p>
      </div>

      <!-- 可选 LongCat API Key -->
      <div class="rounded-xl border border-line bg-surface p-4 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <label for="longcat-key-input" class="text-[13px] font-medium text-ink">
            LongCat API Key（可选 · 自动选段）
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
                  : '输入 LongCat API Key（不使用自动选段可留空）'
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

        <p class="text-[11px] text-faint">
          密钥保存在本机，接口不回显明文。只用智能识别时可留空。
        </p>
      </div>

      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="rounded-lg bg-accent px-4 py-2.5 text-[12px] text-white disabled:opacity-50"
          :disabled="saving || clearingKey || (!selectedOption && !longcatKeyInput.trim())"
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
