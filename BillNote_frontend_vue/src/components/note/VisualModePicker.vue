<script setup lang="ts">
import { useId, watch } from 'vue'
import { Check, Clapperboard, ScanText, Settings2 } from 'lucide-vue-next'
import type { ApiVisualConfig, VisualMode } from '@/services/api'

defineProps<{
  label: string
  disabled?: boolean
  config?: ApiVisualConfig | null
  modelName?: string
  cachedResult?: string
}>()
const mode = defineModel<VisualMode>({ required: true })
const consent = defineModel<boolean>('consent', { required: true })
const group = useId()
const options = [
  { value: 'keyframes', label: '智能识别', hint: '自动提取关键画面，核对细节', icon: ScanText },
  { value: 'agent-clips', label: '自动选段', hint: '截取重点片段，分析连续操作', icon: Clapperboard },
] as const

watch(mode, () => { consent.value = false })
</script>

<template>
  <div class="visual-picker">
    <fieldset :disabled="disabled" class="visual-choices">
      <legend class="sr-only">{{ label }}</legend>
      <label
        v-for="item in options"
        :key="item.value"
        class="visual-choice"
        :class="{ selected: mode === item.value }"
      >
        <input v-model="mode" class="sr-only" type="radio" :name="group" :value="item.value" />
        <component :is="item.icon" :size="21" :stroke-width="1.7" aria-hidden="true" class="visual-icon" />
        <span class="visual-title">
          {{ item.label }}
          <span v-if="config?.mode_ready?.[item.value] === false" class="text-[11px] font-normal text-muted">待配置</span>
        </span>
        <span class="visual-hint">{{ item.hint }}</span>
        <span class="visual-check" aria-hidden="true">
          <Check v-if="mode === item.value" :size="11" :stroke-width="3.25" />
        </span>
      </label>
    </fieldset>
    <div class="visual-footer" aria-live="polite">
      <RouterLink v-if="config" class="visual-model" to="/settings?tab=visual" title="打开画面识别设置">
        <Settings2 :size="13" class="shrink-0" />
        <span class="truncate">{{ mode === 'keyframes' ? modelName || '配置视觉模型' : 'LongCat' }}</span>
      </RouterLink>
      <span v-if="cachedResult">{{ cachedResult }}。复用已有结果，无需重新上传。</span>
      <span v-else-if="mode === 'keyframes'">本机选帧。使用远程模型会发送图片，高清复核可能额外计费。</span>
      <span v-else>根据转写和画面变化自动选段，最多 4 段，合计不超过 3 分钟。</span>
    </div>
    <label v-if="mode === 'agent-clips' && !cachedResult && config?.mode_ready?.['agent-clips'] !== false" class="visual-consent">
      <input v-model="consent" type="checkbox" :disabled="disabled" class="mt-1 shrink-0 accent-[var(--color-accent)]" />
      <span>同意将转写发给 LongCat，并将自动选出的含音轨片段上传至 Uguu 公网临时空间供其分析。预计保留约 3 小时，无法提前删除，可能产生费用。</span>
    </label>
  </div>
</template>

<style scoped>
.visual-picker {
  container-type: inline-size;
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-muted);
}
.visual-choices {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  min-width: 0;
}
.visual-choice {
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: center;
  gap: 2px 10px;
  padding: 11px 13px;
  border: 1px solid var(--color-line);
  border-radius: 12px;
  background: var(--color-surface);
  cursor: pointer;
  transition: border-color .15s, background .15s;
}
.visual-choice:hover { border-color: color-mix(in srgb, var(--color-accent) 52%, var(--color-line)); }
.visual-choice.selected {
  border-color: var(--color-accent);
  background: color-mix(in srgb, var(--color-accent-soft) 60%, var(--color-surface));
}
.visual-choice:has(:focus-visible) { outline: 2px solid var(--color-accent); outline-offset: 3px; }
:disabled .visual-choice { opacity: .65; cursor: default; }
.visual-icon { grid-row: 1 / 3; }
.visual-title { display: flex; align-items: center; gap: 7px; font-weight: 600; font-size: 14px; color: var(--color-ink); }
.selected .visual-icon, .selected .visual-title { color: var(--color-accent); }
.visual-hint { grid-column: 2 / -1; }
.visual-check {
  grid-area: 1 / 3;
  display: grid;
  place-items: center;
  width: 16px;
  height: 16px;
  border: 1px solid var(--color-line);
  border-radius: 50%;
}
.selected .visual-check { color: var(--color-surface); background: var(--color-accent); border-color: var(--color-accent); }
.visual-footer, .visual-model, .visual-consent { display: flex; align-items: center; gap: 7px; }
.visual-footer { margin: 8px 2px 0; flex-wrap: wrap; gap: 3px 14px; }
.visual-model { min-width: 0; max-width: 100%; font-weight: 500; color: var(--color-accent); }
.visual-model:hover { text-decoration: underline; }
.visual-consent { align-items: flex-start; margin-top: 8px; padding: 9px 12px; background: var(--color-surface-2); border-radius: 9px; cursor: pointer; }
@container (max-width: 615px) {
  .visual-choice { padding: 10px; gap: 4px 7px; }
  .visual-icon { grid-row: 1; }
  .visual-hint { grid-column: 1 / -1; }
}
@container (max-width: 425px) {
  .visual-choices { grid-template-columns: 1fr; gap: 7px; }
  .visual-icon { grid-row: 1 / 3; }
  .visual-hint { grid-column: 2 / -1; }
}
</style>
