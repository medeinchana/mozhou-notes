<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  BookOpen, ChartNoAxesCombined, Check, ChevronDown, Feather, FileSearch, GraduationCap,
  Lightbulb, ListChecks, MessagesSquare, NotebookPen, PanelsTopLeft, PencilLine, ScrollText,
  Sparkles, SquarePlay, Target, X, type LucideIcon,
} from 'lucide-vue-next'
import type { ApiCustomNoteStyle, ApiNoteStyleOption } from '@/services/api'

const props = defineProps<{
  builtin: ApiNoteStyleOption[]
  custom: ApiCustomNoteStyle[]
  label: string
  tooltip: string
  disabled: boolean
}>()
const selected = defineModel<string>({ required: true })
const shortLabel = computed(() => props.builtin.some(item => item.value === selected.value)
  ? props.label.split(' · ')[0].replace(/（(?:推荐|Skill)）$/, '')
  : props.label)
const optionLabel = (item: ApiNoteStyleOption) => item.builtin ? item.label.replace('（推荐）', '') : item.label
const icons: Record<string, LucideIcon> = {
  detailed: BookOpen, skill: GraduationCap, academic: FileSearch, feynman: Lightbulb,
  exam_sprint: Target, minimal: PanelsTopLeft, tutorial: ScrollText, task_oriented: ListChecks,
  business: ChartNoAxesCombined, meeting_minutes: MessagesSquare, viral_breakdown: SquarePlay,
  xiaohongshu: Sparkles, life_journal: NotebookPen,
}
const groups = computed(() => {
  const sections = new Map<string, ApiNoteStyleOption[]>()
  for (const item of props.builtin) {
    const key = item.category || '内置风格'
    if (!sections.has(key)) sections.set(key, [])
    sections.get(key)!.push(item)
  }
  if (props.custom.length) sections.set('自定义风格', props.custom.map(item => ({
    ...item, value: item.value || item.id, label: item.label || item.name,
  })))
  return Array.from(sections, ([name, items]) => ({ name, items }))
})

const trigger = ref<HTMLButtonElement>()
const panel = ref<HTMLElement>()
const open = ref(false)
const preview = ref<ApiNoteStyleOption>()
function onToggle(event: Event) {
  const menu = event.currentTarget as HTMLElement
  open.value = menu.matches(':popover-open')
  if (open.value) {
    const current = menu.querySelector<HTMLElement>('[aria-selected="true"]') || menu.querySelector<HTMLElement>('[role="option"]')
    current?.focus({ preventScroll: true })
    current?.scrollIntoView({ block: 'nearest' })
  }
}

function close() {
  panel.value?.hidePopover()
  trigger.value?.focus({ preventScroll: true })
}

function navigate(event: KeyboardEvent) {
  if (!['Home', 'End', 'ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft'].includes(event.key)) return
  const options = Array.from(panel.value!.querySelectorAll<HTMLElement>('[role="option"]'))
  const current = options.indexOf(event.target as HTMLElement)
  if (current < 0) return
  event.preventDefault()
  const step = ['ArrowDown', 'ArrowRight'].includes(event.key) ? 1 : -1
  if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
    const column = options[current].parentElement!
    const adjacent = step > 0 ? column.nextElementSibling : column.previousElementSibling
    if (adjacent && adjacent.getBoundingClientRect().top === column.getBoundingClientRect().top) {
      const row = Array.from(column.children).indexOf(options[current])
      const destination = adjacent.children[row] || adjacent.lastElementChild
      if (destination instanceof HTMLElement) destination.focus()
      return
    }
  }
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : current + step
  options[next]?.focus()
}
</script>

<template>
  <button
    ref="trigger" type="button" class="zj-ctrl-chip zj-style-trigger"
    role="combobox" aria-label="笔记风格" :aria-description="tooltip" :aria-expanded="open"
    aria-controls="note-style-list" popovertarget="note-style-panel" :disabled="disabled"
    :title="open ? undefined : tooltip"
    @keydown.down.prevent="panel?.showPopover()" @keydown.up.prevent="panel?.showPopover()"
  >
    <component :is="icons[selected] || PencilLine" :size="15" class="shrink-0" />
    <span class="truncate">{{ shortLabel || '笔记风格' }}</span>
    <ChevronDown :size="14" class="shrink-0" />
  </button>
  <div
    id="note-style-panel" ref="panel" popover="auto" class="style-panel"
    @toggle="onToggle" @keydown="navigate" @keydown.tab="close" @keydown.esc.prevent.stop="close"
    @keydown.ctrl.k="close" @keydown.meta.k="close"
  >
    <header class="flex items-center justify-between">
      <strong class="font-serif text-lg text-accent">笔记风格</strong>
      <button type="button" aria-label="关闭风格选择" class="p-2 text-muted" @click="close"><X :size="18" /></button>
    </header>
    <div id="note-style-list" role="listbox" aria-label="笔记风格" class="style-list">
      <div v-for="group in groups" :key="group.name" role="group" :aria-label="group.name" class="style-group">
        <h3>{{ group.name }}</h3>
        <button
          v-for="item in group.items" :key="item.value" type="button" role="option" tabindex="-1"
          :aria-selected="selected === item.value" :aria-label="optionLabel(item)"
          :aria-description="item.description" :disabled="disabled"
          @focus="preview = item" @pointermove="preview = item"
          @click="selected = item.value; close()"
        >
          <component :is="icons[item.value] || PencilLine" :size="16" :stroke-width="1.7" />
          <span>{{ optionLabel(item) }}<small v-if="item.description">{{ item.description }}</small></span>
          <Check v-if="selected === item.value" :size="16" :stroke-width="2.5" />
        </button>
      </div>
    </div>
    <footer>
      <strong><Feather :size="15" />{{ preview?.label }}</strong>
      <p>{{ preview?.description }}</p>
    </footer>
  </div>
</template>

<style scoped>
.zj-style-trigger { anchor-name: --note-style; }
.zj-style-trigger[aria-expanded=true] {
  background: var(--color-accent-soft);
  color: var(--color-accent);
}
.zj-style-trigger[aria-expanded=true] svg:last-child { transform: rotate(180deg); }
.style-panel {
  position: fixed;
  position-anchor: --note-style;
  inset: auto auto 12px;
  top: clamp(12px, anchor(bottom, 12vh) + 9px, 100dvh - 342px);
  left: clamp(12px, anchor(left, 50vw) - 116px, 100vw - 706px);
  width: min(694px, 100vw - 24px);
  height: auto;
  max-height: max-content;
  margin: 0;
  padding: 0;
  overflow: hidden;
  border-radius: 16px;
  border: 1px solid color-mix(in srgb, #af8c4a 35%, var(--color-surface));
  color: var(--color-ink);
  background: var(--color-surface);
  box-shadow: 0 22px 56px -12px #102e2740, 0 3px 8px #50351012;
}
.style-panel:popover-open { display: flex; flex-direction: column; }
.style-list {
  display: grid;
  max-height: 380px;
  scroll-padding-block: 10px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  padding: 18px 14px 14px;
  gap: 14px;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.style-group h3 {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 11px 10px;
  color: var(--color-accent);
  font: 700 16px var(--font-serif);
  letter-spacing: .08em;
}
.style-group h3::after {
  content: '';
  flex: 1;
  height: 1px;
  background: linear-gradient(90deg, #b59960a8, #b5996015);
}
.style-group button {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  min-height: 42px;
  padding: 6px 10px;
  border-radius: 8px;
  font-size: 13.5px;
  text-align: left;
  color: var(--color-ink-2);
  outline-offset: -2px;
  overflow-wrap: anywhere;
}
.style-group button svg { flex: none; color: var(--color-accent); }
.style-group button svg:last-child { margin-left: auto; }
.style-group button:hover { background: var(--color-surface-2); }
.style-group button[aria-selected=true] {
  background: var(--color-accent-soft);
  color: var(--color-accent);
  font-weight: 600;
}
.style-group small { display: none; }
.style-panel footer {
  position: relative;
  isolation: isolate;
  flex: none;
  height: 102px;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 14px 30% 14px 24px;
  border-top: 1px solid var(--color-line-soft);
  background: var(--color-paper);
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.style-panel footer::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: -1;
  background: url('/brand/mozhou.webp') right center / auto 103% no-repeat;
  mask-image: linear-gradient(90deg, transparent 65%, black 88%);
  mix-blend-mode: multiply;
}
html[data-color-mode='dark'] .style-panel footer::before { mix-blend-mode: normal; opacity: .65; }
.style-panel footer strong {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14px;
  color: var(--color-accent);
  margin-bottom: 4px;
}
.style-panel footer svg { color: var(--color-warning); flex: none; }
.style-panel footer p { color: var(--color-ink-2); }
@media (min-width: 700px) {
  .style-panel header { display: none; }
  .style-group:nth-child(n+4) {
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: subgrid;
  }
  .style-group:nth-child(n+4) h3 { grid-column: 1 / -1; }
}
@media (min-width: 700px) and (max-height: 740px) {
  .style-list { padding-block: 12px 10px; }
  .style-group button { min-height: 36px; }
  .style-panel footer { height: 90px; padding-block: 9px; }
}
@media (max-width: 699px) {
  .style-panel {
    inset: auto 0 0;
    width: 100%;
    max-height: 80dvh;
    border-radius: 20px 20px 0 0;
  }
  .style-panel::backdrop { background: #071e1b66; backdrop-filter: blur(3px); }
  .style-panel header {
    display: flex;
    flex: none;
    padding: 10px 12px 10px 22px;
    border-bottom: 1px solid var(--color-line);
  }
  .style-panel footer { display: none; }
  .style-list {
    max-height: none;
    grid-template-columns: minmax(0, 1fr);
    padding: 14px 10px calc(16px + env(safe-area-inset-bottom));
  }
  .style-group h3 { font-size: 14px; padding-bottom: 6px; }
  .style-group button { padding-block: 10px; font-size: 15px; align-items: flex-start; }
  .style-group button svg { margin-top: 3px; }
  .style-group small {
    display: block;
    margin-top: 3px;
    color: var(--color-muted);
    font-size: 12.5px;
    font-weight: 400;
    line-height: 1.55;
  }
}
</style>
