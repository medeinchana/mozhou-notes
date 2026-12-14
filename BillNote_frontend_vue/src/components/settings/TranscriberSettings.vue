<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { AudioLines, Captions, Cloud, Cpu, Download, LoaderCircle, CheckCircle2, AlertCircle, Languages } from 'lucide-vue-next'
import { api, type ApiFunASRModelStatus, type ApiTranscriberConfig } from '@/services/api'

defineEmits<{ 'open-models': [id: string] }>()

const details: Record<string, { icon: typeof Cpu; hint: string }> = {
  bcut: { icon: AudioLines, hint: '无需密钥，适合日常听课' },
  aliyun: { icon: Cloud, hint: '中文长课 · Paraformer-v2' },
  groq: { icon: Languages, hint: '多语言课程 · Whisper' },
  funasr: { icon: Cpu, hint: '在电脑上识别，支持自定义热词' },
}
const backups = [
  { value: 'funasr', label: '本地 FunASR' },
  { value: 'aliyun', label: '阿里云百炼' },
  { value: 'groq', label: 'Groq' },
  { value: '', label: '不启用' },
]

const config = ref<ApiTranscriberConfig | null>(null)
const engine = ref('bcut')
const fallback = ref('')
const savedFallback = ref('')
const hotwords = ref('')
const savedEngine = ref('bcut')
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
const usesFunASR = computed(() => isFunASR.value || (engine.value === 'bcut' && fallback.value === 'funasr'))
const paidEngine = computed(() => usesFunASR.value ? '' : engine.value === 'bcut' ? fallback.value : engine.value)
const credentialError = computed(() => config.value?.credential_errors?.[paidEngine.value] || '')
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
  () => engine.value !== savedEngine.value || (engine.value === 'bcut' && fallback.value !== savedFallback.value) ||
    hotwords.value.trim() !== savedHotwords.value.trim(),
)

async function refreshStatus() {
  window.clearTimeout(timer)
  const result = await api.getTranscriberModelsStatus()
  if (disposed || !usesFunASR.value) return
  if (result?.funasr) {
    funasrStatus.value = result.funasr
    if (config.value) {
      config.value.funasr_ready = Boolean(result.funasr.downloaded)
    }
    if (result.funasr.downloading) timer = window.setTimeout(retry, 3000)
  }
}

async function retry() {
  if (!config.value || !usesFunASR.value) return load()
  error.value = ''
  try {
    await refreshStatus()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  }
}

function resetFallback(value?: string) {
  fallback.value = savedFallback.value = savedEngine.value === 'bcut' ? value ?? 'funasr' : 'funasr'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const result = await api.getTranscriberConfig()
    config.value = result
    engine.value = savedEngine.value = result.transcriber_type || 'bcut'
    resetFallback(result.fallback_type)
    hotwords.value = savedHotwords.value = result.hotwords ?? ''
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
      fallback_type: engine.value === 'bcut' ? fallback.value : '',
      hotwords: normalizedHotwords,
    })
    savedEngine.value = saved.transcriber_type || engine.value
    resetFallback(saved.fallback_type)
    savedHotwords.value = saved.hotwords ?? normalizedHotwords
    hotwords.value = savedHotwords.value
    message.value = '转写配置已保存，下次生成笔记时立即生效。'
    window.dispatchEvent(new Event('transcriber-changed'))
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

watch(usesFunASR, (enabled) => {
  window.clearTimeout(timer)
  if (enabled) void retry()
})
watch([engine, fallback, hotwords], () => {
  if (!saving.value) message.value = ''
})
onMounted(load)

onUnmounted(() => {
  disposed = true
  window.clearTimeout(timer)
})
</script>

<template>
  <section class="space-y-4" aria-labelledby="transcriber-heading">
    <div>
      <h2 id="transcriber-heading" class="font-serif !text-[24px] font-bold text-ink">转写引擎</h2>
      <p class="mt-2 flex items-center gap-2 text-[12.5px] leading-6 text-muted">
        <Captions :size="17" class="shrink-0 text-accent" />
        优先使用已有文字和平台字幕。缺少字幕时，才会转写音轨。
      </p>
    </div>

    <p v-if="loading" class="text-sm text-muted" role="status">正在读取转写配置…</p>

    <template v-else-if="config">
      <fieldset class="grid grid-cols-1 gap-2 sm:grid-cols-2" :disabled="saving || downloading">
        <legend class="sr-only">选择转写方式</legend>
        <label
          v-for="item in config.available_types"
          :key="item.value"
          class="flex cursor-pointer items-center gap-3 rounded-xl border p-4 text-[13px] transition-colors focus-within:ring-2 focus-within:ring-accent/40"
          :class="engine === item.value ? 'border-accent bg-accent-soft' : 'border-line bg-surface hover:border-accent/40'"
        >
          <span class="grid size-9 shrink-0 place-items-center rounded-xl bg-surface-2 text-accent">
            <component :is="details[item.value]?.icon || AudioLines" :size="18" />
          </span>
          <span class="min-w-0 flex-1">
            <span class="font-semibold text-ink">{{ item.label }}</span>
            <small v-if="item.value === savedEngine" class="ml-1.5 text-accent">当前</small>
            <small class="mt-0.5 block text-[11.5px] leading-5 text-muted">{{ details[item.value]?.hint }}</small>
          </span>
          <input
            v-model="engine"
            type="radio"
            name="transcriber-engine"
            :value="item.value"
            class="accent-[var(--color-accent)]"
          />
        </label>
      </fieldset>

      <div v-if="!isFunASR" class="space-y-2.5 rounded-xl border border-line bg-surface p-4 text-[12px] leading-6 text-muted">
        <fieldset v-if="engine === 'bcut'" :disabled="saving || downloading" class="flex flex-wrap gap-2">
          <legend class="mb-2 text-[13px] font-semibold text-ink">必剪失败后的备用服务</legend>
          <label v-for="item in backups" :key="item.value"
            class="cursor-pointer rounded-full border px-3 py-1 focus-within:ring-2 focus-within:ring-accent/40"
            :class="fallback === item.value ? 'border-accent bg-accent font-semibold text-surface' : 'border-line hover:border-accent/40'">
            <input v-model="fallback" type="radio" name="transcriber-backup" :value="item.value" class="sr-only" />
            {{ item.label }}
          </label>
        </fieldset>
        <p v-if="usesFunASR">先把音轨发给必剪。转写失败时，由这台电脑接手，不再发给其他平台。</p>
        <p v-else-if="!paidEngine">只使用必剪，失败后可手动重试。</p>
        <template v-else>
          <p>
            {{ engine === 'bcut' ? '必剪失败后，会自动把完整音轨发给备用服务。' : '转写时会把完整音轨发给所选服务。' }}
            {{ paidEngine === 'aliyun' ? '百炼使用北京地域的临时存储，文件链接有效期为 48 小时。' : '长视频会分段转写并合并为完整字幕。' }}
            使用该服务可能产生费用。
          </p>
          <p v-if="credentialError" role="alert" class="flex flex-wrap items-center gap-1.5 text-ink">
            <AlertCircle :size="15" class="text-warning" />{{ credentialError }}
            <button type="button" class="text-accent underline" @click="$emit('open-models', paidEngine === 'aliyun' ? 'qwen' : 'groq')">去配置</button>
          </p>
          <p v-else class="flex items-center gap-1.5 text-accent"><CheckCircle2 :size="15" />已检测到密钥，尚未验证额度和权限。</p>
        </template>
      </div>

      <details v-if="usesFunASR" :open="isFunASR || !funasrReady" class="space-y-4 rounded-xl border border-line bg-surface p-4">
        <summary class="cursor-pointer text-[13px] font-semibold text-ink">
          本地模型和热词
          <span class="ml-2 text-[12px] font-normal" :class="funasrReady ? 'text-success' : 'text-muted'">
            {{ funasrReady ? 'FunASR 已就绪' : isDownloading ? '模型下载中…' : funasrStatus ? '模型未就绪' : '正在检查…' }}
          </span>
        </summary>
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-[13.5px] font-semibold text-ink">FunASR 本地引擎（SeACo-Paraformer + VAD + 标点）</h3>
              <span
                v-if="funasrStatus"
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
                    : isFunASR ? '请先下载 FunASR 模型。' : '必剪仍可正常使用。下载模型后，电脑才能在必剪失败时接手。'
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
      </details>


      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="rounded-lg bg-accent px-4 py-2.5 text-[12px] text-white disabled:opacity-50"
          :disabled="saving || downloading || !hasChanges || Boolean(credentialError)"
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
