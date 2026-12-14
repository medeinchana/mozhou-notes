<script setup lang="ts">
import { ScanText, Settings2 } from 'lucide-vue-next'
import type { ApiVisualConfig } from '@/services/api'

defineProps<{
  label: string
  disabled?: boolean
  config?: ApiVisualConfig | null
  modelName?: string
  cachedResult?: string
}>()
</script>

<template>
  <div class="rounded-xl border border-line bg-surface-2/50 px-3.5 py-3" :aria-label="label" role="group">
    <div class="flex flex-wrap items-center justify-between gap-2 text-[13px]">
      <span class="inline-flex items-center gap-2 font-semibold text-ink">
        <ScanText :size="17" class="text-accent" aria-hidden="true" />
        {{ cachedResult ? '复用已有画面' : config?.keyframe_strategy === 'budget' ? '本机优先' : '智能识别' }}
      </span>
      <RouterLink
        v-if="config && !disabled" class="inline-flex items-center gap-1 text-xs text-accent hover:underline"
        to="/settings?tab=visual" aria-label="打开画面识别设置"
      >
        <Settings2 :size="13" aria-hidden="true" /> 画面设置
      </RouterLink>
    </div>
    <div class="mt-1.5 text-xs leading-5 text-muted" aria-live="polite">
      <span v-if="cachedResult">{{ cachedResult }}，无需重新发图。</span>
      <span v-else-if="!config">正在读取识别设置…</span>
      <span v-else-if="config.keyframe_strategy === 'budget' && config.longcat_configured">
        电脑先读画面，疑难原图才发给 LongCat。每个视频最多 {{ config.review_request_limit }} 次，每次最多 2 张。
      </span>
      <span v-else-if="config.keyframe_strategy === 'budget'">电脑先读画面。LongCat 尚未配置，疑难内容会标为待核对。</span>
      <span v-else>电脑自动选图，由 {{ modelName || '视觉模型' }} 识别。远程模型会收到图片，可能产生费用。</span>
    </div>
  </div>
</template>
