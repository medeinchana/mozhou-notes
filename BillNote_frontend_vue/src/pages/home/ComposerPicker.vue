<script setup lang="ts">
import { computed, ref } from 'vue'
import { Box, Check, ChevronDown, Inbox, Layers, Orbit, Sparkle, Sun, Waves, X } from 'lucide-vue-next'
import type { NoteGroup } from '@/stores/library'
import type { ModelOptionItem } from '@/utils/modelPicker'
import { topicCoverStyle } from '@/utils/topicCover'

type Choice = Partial<ModelOptionItem> & { value: string; label: string; group?: NoteGroup; count?: number }
const props = defineProps<{
  kind: 'model' | 'group'
  items: Choice[]
  disabled: boolean
  loading: boolean
}>()
const value = defineModel<string>({ required: true })
const current = computed(() => props.items.find(item => item.value === value.value))
const isModel = computed(() => props.kind === 'model')
const label = computed(() => isModel.value ? '生成模型' : '新笔记分组')
const id = 'composer-' + props.kind
const trigger = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const open = ref(false)
const symbols = { deepseek: Waves, gemini: Sparkle, claude: Sun, gpt: Orbit }
function family(item: Choice) {
  const name = item.modelName?.split('-')[0] || ''
  return Object.hasOwn(symbols, name) ? name as keyof typeof symbols : undefined
}
function icon(item?: Choice) {
  const brand = item && family(item)
  return brand ? symbols[brand] : Box
}
function onToggle() {
  const menu = panel.value
  open.value = !!menu?.matches(':popover-open')
  if (!menu || !open.value) return
  const option = menu.querySelector<HTMLElement>('[aria-selected=true]') || menu.querySelector<HTMLElement>('[role=option]')
  option?.focus({ preventScroll: true })
  option?.scrollIntoView({ block: 'nearest' })
}
function close() {
  panel.value?.hidePopover()
  trigger.value?.focus({ preventScroll: true })
}
function navigate(event: KeyboardEvent) {
  if (event.key === 'Tab') return close()
  if (!['Home', 'End', 'ArrowDown', 'ArrowUp'].includes(event.key)) return
  event.preventDefault()
  const options = Array.from(panel.value!.querySelectorAll<HTMLElement>('[role=option]'))
  const index = options.indexOf(event.target as HTMLElement)
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : index + (event.key === 'ArrowDown' ? 1 : -1)
  options[next]?.focus()
}
</script>

<template>
  <button
    ref="trigger" class="zj-ctrl-chip zj-picker" :class="kind" type="button" role="combobox"
    :aria-label="label" :aria-description="current?.label" :aria-expanded="open" :aria-controls="id + '-list'"
    :title="isModel ? '工作台直接生成，无需连接 Agent' : '选择笔记保存位置'"
    :popovertarget="id" :disabled="disabled || loading"
    @keydown.down.prevent="panel?.showPopover()" @keydown.up.prevent="panel?.showPopover()"
  >
    <component :is="isModel ? icon(current) : Layers" :size="16" />
    <span>{{ loading ? '加载中…' : current?.label ?? (isModel ? '暂无可用模型' : '未分组') }}</span>
    <small v-if="current?.connection">{{ current.connection }}</small>
    <ChevronDown :size="14" />
  </button>
  <div :id="id" ref="panel" class="picker-panel" :class="kind" popover="auto" @toggle="onToggle" @keydown="navigate">
    <header>
      <h3>{{ isModel ? '工作台直接生成' : '保存到分组' }}</h3>
      <p v-if="isModel">无需连接 Agent，选用本机 CLI 或模型 API。</p>
      <button type="button" tabindex="-1" :aria-label="'关闭' + label" @click="close"><X :size="16" /></button>
    </header>
    <div :id="id + '-list'" class="choices" role="listbox" :aria-label="label">
      <button
        v-for="item in items" :key="item.value" type="button" role="option" tabindex="-1"
        :aria-selected="value === item.value" :title="item.modelName || item.label"
        @click="value = item.value; close()"
      >
        <span v-if="isModel" class="symbol" :class="family(item)"><component :is="icon(item)" :size="18" /></span>
        <span v-else-if="item.group" class="cover" :style="topicCoverStyle(item.group)" />
        <span v-else class="symbol inbox"><Inbox :size="18" /></span>
        <span class="name">{{ item.label }}<span v-if="isModel">{{ item.providerName }} · {{ item.connection }}</span></span>
        <span v-if="!isModel" class="count">{{ item.count }} 篇</span>
        <Check v-if="value === item.value" class="check" :size="17" :stroke-width="2.5" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.zj-picker { justify-content: flex-start; padding-inline: 11px; }
.zj-picker.model { anchor-name: --model-button; }
.zj-picker.group { anchor-name: --group-button; }
.zj-picker span { flex: 1; text-align: left; overflow: hidden; text-overflow: ellipsis; }
.zj-picker small { color: var(--color-accent); background: var(--color-accent-soft); padding: 1px 5px; border-radius: 5px; font: 600 10px/1.6 system-ui; letter-spacing: .04em; }
.zj-picker svg { flex: none; color: var(--color-accent); }
.zj-picker[aria-expanded=true] { border-color: var(--color-accent); background: var(--color-accent-soft); }
.zj-picker[aria-expanded=true] svg:last-child { transform: rotate(180deg); }
.picker-panel {
  position: fixed;
  position-anchor: --model-button;
  inset: auto auto 12px;
  top: clamp(12px, anchor(bottom, 12vh) + 8px, 100dvh - 396px);
  left: clamp(12px, anchor(left, 30vw), 100vw - 356px);
  width: min(344px, 100vw - 24px);
  max-height: max-content;
  margin: 0;
  padding: 0;
  overflow: hidden;
  border-radius: 16px;
  border: 1px solid color-mix(in srgb, #ae8c50 36%, var(--color-surface));
  background: var(--color-surface);
  box-shadow: 0 20px 50px -14px #102e274f, 0 3px 9px #5035100d;
  color: var(--color-ink);
}
.picker-panel.group { position-anchor: --group-button; left: clamp(12px, anchor(right, 70vw) - 344px, 100vw - 356px); }
.picker-panel:popover-open { display: flex; flex-direction: column; }
header { position: relative; isolation: isolate; padding: 14px 40px 12px 18px; border-bottom: 1px solid var(--color-line-soft); }
header::before { content: ''; z-index: -1; position: absolute; inset: 0; background: url('/brand/mozhou.webp') right center / auto 120% no-repeat; opacity: .56; mask-image: linear-gradient(to right, transparent max(50%, 100% - 168px), #000 96%); }
html[data-color-mode='dark'] .picker-panel header::before { opacity: .34; }
header h3 { font: 700 17px/1.4 var(--font-serif); letter-spacing: .05em; color: var(--color-accent); }
header p { margin-top: 3px; color: var(--color-ink-2); font-size: 12px; }
header button { position: absolute; right: 10px; top: 10px; padding: 6px; background: var(--color-surface); border-radius: 50%; }
.choices { overflow-y: auto; max-height: 364px; padding: 7px; overscroll-behavior: contain; scroll-padding: 7px; }
.choices button { padding: 8px 32px 8px 9px; position: relative; width: 100%; display: flex; align-items: center; gap: 11px; border-radius: 10px; text-align: left; }
.choices button:hover, header button:hover { background: var(--color-paper); }
.choices button:focus-visible { outline: 1px solid var(--color-accent); outline-offset: -1px; }
.choices button[aria-selected=true] { color: var(--color-accent); background: var(--color-accent-soft); }
.name { font-size: 13.5px; font-weight: 600; line-height: 1.45; overflow-wrap: anywhere; }
.name span, .count { font-size: 11.5px; font-weight: 400; color: var(--color-muted); display: block; }
.count { white-space: nowrap; margin-left: auto; }
.symbol, .cover { flex: none; height: 34px; width: 34px; border-radius: 10px; }
.symbol { display: grid; place-items: center; color: var(--tint, var(--color-accent)); background: color-mix(in srgb, currentColor 10%, var(--color-surface)); }
.deepseek { --tint: #4876ce; }
.gemini { --tint: #8466c2; }
.claude { --tint: #c36b44; }
html[data-color-mode='dark'] .picker-panel .symbol { color: color-mix(in srgb, var(--tint, var(--color-accent)) 68%, white); }
.inbox, .cover { width: 48px; border-radius: 4px 7px 7px 4px; }
.cover { background: var(--topic-art) var(--scene-x) var(--scene-y) / 201% 201% no-repeat; filter: hue-rotate(var(--scene-hue)); box-shadow: inset 3px 0 #162f2c30, inset 0 0 0 1px #65491a18; }
.check { position: absolute; right: 10px; }
@media (max-width: 640px) {
  .picker-panel, .picker-panel.group { inset: auto 10px max(10px, env(safe-area-inset-bottom)); width: auto; max-height: 78dvh; }
  .choices { max-height: none; }
}
</style>
