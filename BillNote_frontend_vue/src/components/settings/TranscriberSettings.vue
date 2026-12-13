<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Cpu, Download, LoaderCircle, CheckCircle2, AlertCircle } from 'lucide-vue-next'
import { api, type ApiFunASRModelStatus, type ApiTranscriberConfig } from '@/services/api'

defineEmits<{ 'open-models': [] }>()

const config = ref<ApiTranscriberConfig | null>(null)
const engine = ref('funasr')
const hotwords = ref('')
const savedEngine = ref('funasr')
const savedHotwords = ref('')
const funasrStatus = ref<ApiFunASRModelStatus | null>(null)
const loading = ref(true)
const saving = ref(false)
const downloading = ref(false)
const message = ref('')
const error = ref('')
let timer: number | undefined
let disposed = false

const isFunASR = computed(() => engine.value === 'funasr')
const funasrReady = computed(() => Boolean(funasrStatus.value?.downloaded ?? config.value?.funasr_ready))
const isDownloading = computed(() => Boolean(downloading.value || funasrStatus.value?.downloading))
const cudaAvailable = computed(() => Boolean(config.value?.cuda_available || funasrStatus.value?.device === 'cuda'))
const gpuDisplayName = computed(() => {
  const raw = (funasrStatus.value?.gpu_name || config.value?.gpu_name || '').trim()
  return raw.replace(/^NVIDIA\s+GeForce\s+/i, '')
})
const hardwareBadge = computed(() => {
  if (cudaAvailable.value) {
    return gpuDisplayName.value ? `${gpuDisplayName.value} · CUDA 加速` : 'CUDA GPU 加速'
  }
  return 'CPU 模式'
})
const hasChanges = computed(
  () => engine.value !== savedEngine.value || hotwords.value.trim() !== savedHotwords.value.trim(),
)

async function refreshStatus() {
  const result = await api.getTranscriberModelsStatus()
  if (result?.funasr) {
    funasrStatus.value = result.funasr
    if (config.value) {
      config.value.funasr_ready = Boolean(result.funasr.downloaded)
    }
  }
}

async function retry() {
  if (!config.value) return load()
  error.value = ''
  try {
    await refreshStatus()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  }
}

async function pollStatus() {
  try {
    await refreshStatus()
  } catch (cause) {
    if (!config.value) error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    if (!disposed) timer = window.setTimeout(pollStatus, 3000)
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const result = await api.getTranscriberConfig()
    config.value = result
    engine.value = savedEngine.value = result.transcriber_type || 'funasr'
    hotwords.value = savedHotwords.value = result.hotwords ?? ''
    await refreshStatus()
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
    const normalizedHotwords = hotwords.value.trim()
    const saved = await api.saveTranscriberConfig({
      transcriber_type: engine.value,
      hotwords: normalizedHotwords,
    })
    savedEngine.value = saved.transcriber_type || engine.value
    savedHotwords.value = saved.hotwords ?? normalizedHotwords
    hotwords.value = savedHotwords.value
    message.value = '转写配置已保存，下次生成笔记时立即生效。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    saving.value = false
  }
}

async function downloadFunASR() {
  downloading.value = true
  message.value = ''
  error.value = ''
  try {
    await api.downloadTranscriberModel({
      transcriber_type: 'funasr',
      model_size: 'seaco-paraformer-zh',
    })
    message.value = '已提交 FunASR 模型下载，状态每 3 秒更新，下载期间可离开此页。'
    await refreshStatus()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    downloading.value = false
  }
}

onMounted(async () => {
  await load()
  if (!disposed) timer = window.setTimeout(pollStatus, 3000)
})

onUnmounted(() => {
  disposed = true
  window.clearTimeout(timer)
})
</script>

<template>
  <section class="space-y-4" aria-labelledby="transcriber-heading">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div>
        <h2 id="transcriber-heading" class="text-[16px] font-semibold">转写引擎</h2>
        <p class="mt-1 text-[12px] leading-6 text-muted">
          默认使用本地 FunASR 中文极速语音转写（支持 GPU 加速与专业热词增强），也可切换在线转写引擎。
        </p>
      </div>
      <span
        v-if="config"
        class="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11.5px] font-medium"
        :class="cudaAvailable ? 'border-success/25 bg-success/10 text-success' : 'border-line bg-surface-2 text-muted'"
      >
        <Cpu :size="13" />
        {{ hardwareBadge }}
      </span>
    </div>

    <p v-if="loading" class="text-sm text-muted" role="status">正在读取转写配置…</p>

    <template v-else-if="config">
      <fieldset class="grid grid-cols-1 gap-2 sm:grid-cols-2" :disabled="saving || downloading">
        <legend class="mb-2 text-[12px] text-muted">选择转写方式</legend>
        <label
          v-for="item in config.available_types"
          :key="item.value"
          class="flex cursor-pointer items-center gap-3 rounded-xl border p-4 text-[12px] transition-colors"
          :class="engine === item.value ? 'border-accent bg-accent-soft' : 'border-line bg-surface hover:border-accent/40'"
        >
          <input
            v-model="engine"
            type="radio"
            name="transcriber-engine"
            :value="item.value"
            class="accent-[var(--color-accent)]"
          />
          <span class="min-w-0 flex-1">
            <span class="font-medium text-ink">{{ item.label }}</span>
            <small v-if="item.value === savedEngine" class="ml-2 text-accent">当前已保存</small>
          </span>
        </label>
      </fieldset>

      <!-- FunASR 本地模型与热词卡 -->
      <div v-if="isFunASR" class="space-y-4 rounded-xl border border-line bg-surface p-4">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-[13.5px] font-semibold text-ink">FunASR 本地引擎（SeACo-Paraformer + VAD + 标点）</h3>
              <span
                class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium"
                :class="cudaAvailable ? 'border-success/25 bg-success/10 text-success' : 'border-line bg-surface-2 text-muted'"
              >
                {{ hardwareBadge }}
              </span>
            </div>
            <p class="text-[11.5px] leading-5 text-muted">
              内置中文识别、语音端点检测与智能标点恢复，自动复用本地音频缓存，重试无需重复推理。
            </p>
          </div>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 rounded-lg border border-accent px-3 py-2 text-[12px] text-accent hover:bg-accent-soft disabled:opacity-50"
            :disabled="isDownloading || funasrReady"
            @click="downloadFunASR"
          >
            <LoaderCircle v-if="isDownloading" :size="14" class="animate-spin" />
            <CheckCircle2 v-else-if="funasrReady" :size="14" />
            <Download v-else :size="14" />
            {{
              downloading
                ? '提交中…'
                : funasrStatus?.downloading
                  ? '模型下载中…'
                  : funasrReady
                    ? '模型已就绪'
                    : funasrStatus?.failed
                      ? '重试下载 FunASR 模型'
                      : '下载 FunASR 模型'
            }}
          </button>
        </div>

        <div class="flex items-center gap-2 rounded-lg bg-surface-2 px-3 py-2 text-[12px]" role="status">
          <CheckCircle2 v-if="funasrReady" :size="14" class="shrink-0 text-success" />
          <LoaderCircle v-else-if="funasrStatus?.downloading" :size="14" class="shrink-0 animate-spin text-accent" />
          <AlertCircle v-else-if="funasrStatus?.failed" :size="14" class="shrink-0 text-red-600" />
          <span :class="funasrStatus?.failed ? 'text-red-600' : funasrReady ? 'text-success' : 'text-muted'">
            {{
              funasrReady
                ? 'SeACo-Paraformer + FSMN-VAD + CT-Punc 模型已下载就绪，可直接使用。'
                : funasrStatus?.downloading
                  ? '正在从 ModelScope 下载 FunASR 模型，状态每 3 秒自动刷新…'
                  : funasrStatus?.failed
                    ? 'FunASR 模型下载失败，请检查网络后重试。'
                    : 'FunASR 本地模型尚未下载，点击右侧按钮一键下载。'
            }}
          </span>
        </div>

        <p v-if="funasrStatus?.error" class="whitespace-pre-wrap break-words text-[11px] leading-6 text-red-600" role="alert">
          {{ funasrStatus.error }}
        </p>

        <div class="border-t border-line-soft pt-3">
          <label class="block space-y-1.5 text-[12px]">
            <div class="flex items-center justify-between gap-2">
              <span class="font-medium text-ink">全局专业热词</span>
              <span class="text-[11px] text-faint">空格或换行分隔 · 实时注入 SeACo-Paraformer</span>
            </div>
            <p class="text-[11.5px] leading-5 text-muted">
              将高频专业术语、人名、课程名词填在这里，可显著降低同音错别字。
            </p>
            <textarea
              v-model="hotwords"
              rows="3"
              aria-label="全局专业热词"
              :disabled="saving"
              placeholder="STM32 FPGA PID 拉普拉斯变换 PyTorch 秦磊"
              class="mt-1 w-full rounded-[10px] border border-line bg-paper p-3 text-[12.5px] leading-6 text-ink outline-none focus:border-accent focus:bg-surface"
            />
          </label>
        </div>
      </div>

      <!-- 在线转写说明 -->
      <div v-else class="rounded-xl border border-line bg-surface p-4 text-[12px] leading-6 text-muted">
        <template v-if="engine === 'groq'">
          Groq 需要先在<button type="button" class="mx-1 text-accent underline" @click="$emit('open-models')">模型服务</button>中配置 Groq 供应商的 API Key。
        </template>
        <template v-else>
          此引擎通过在线服务转写，无需下载本地模型。转写时会上传视频音频，请确保网络可用；若遇到在线服务限流，系统会自动回退到本地 FunASR。
        </template>
      </div>

      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="rounded-lg bg-accent px-4 py-2.5 text-[12px] text-white disabled:opacity-50"
          :disabled="saving || downloading || !hasChanges"
          @click="save"
        >
          {{ saving ? '保存中…' : '保存转写配置' }}
        </button>
        <span v-if="hasChanges" class="text-[11px] text-muted">有尚未保存的修改</span>
      </div>

      <p v-if="message" class="text-[12px] text-success" role="status">{{ message }}</p>
    </template>

    <p v-if="error" class="text-[12px] text-red-600" role="alert">
      {{ error }} <button type="button" class="underline" @click="retry">重试读取</button>
    </p>
  </section>
</template>
