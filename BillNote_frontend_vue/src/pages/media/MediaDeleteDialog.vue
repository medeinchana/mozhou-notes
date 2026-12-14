<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { LoaderCircle, Trash2 } from 'lucide-vue-next'
import { api, type ApiMedia } from '@/services/api'
import { formatSize, mediaKinds, totalBytes } from './mediaFiles'

const emit = defineEmits<{ refresh: [message: string] }>()
const dialog = ref<HTMLDialogElement>()
const heading = ref('')
const name = ref('')
const files = shallowRef<ApiMedia[]>([])
const excluded = ref(0)
const selected = ref<ApiMedia['kind'][]>([])
const busy = ref(false)
const error = ref('')
const types = computed(() => mediaKinds.map(type => ({
  ...type,
  files: files.value.filter(file => file.kind === type.key),
})).filter(type => type.files.length))
const targets = computed(() => files.value.filter(file => selected.value.includes(file.kind)))
const includesImages = computed(() => targets.value.some(file => file.kind === 'image'))

function open(label: string, items: ApiMedia[], mode: 'folder' | 'library' | 'file', includeImages = false) {
  heading.value = { folder: '清理文件夹', library: '清理视频库', file: '删除文件' }[mode]
  name.value = label
  files.value = items.filter(file => !file.busy)
  excluded.value = items.length - files.value.length
  selected.value = types.value.map(type => type.key).filter(key => key !== 'image' || includeImages || mode === 'file')
  error.value = ''
  dialog.value?.showModal()
}

async function confirmDelete() {
  if (busy.value || !targets.value.length || error.value) return
  busy.value = true
  try {
    const result = await api.deleteMediaFiles(targets.value.map(file => file.token))
    const skipped = result.skipped + excluded.value
    dialog.value?.close()
    emit('refresh', `已删除 ${result.deleted} 个文件，释放 ${formatSize(result.freed)}。` +
      (skipped ? `另有 ${skipped} 个文件正在使用或无法删除，已保留。` : ''))
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    busy.value = false
  }
}

function onClose() {
  files.value = []
  if (error.value) emit('refresh', '')
}

defineExpose({ open })
</script>

<template>
  <dialog
    ref="dialog"
    class="m-auto max-h-[90dvh] w-[calc(100%-2rem)] max-w-[460px] overflow-y-auto rounded-2xl border border-line bg-surface text-ink shadow-2xl backdrop:bg-black/45"
    aria-labelledby="media-delete-heading"
    aria-describedby="media-delete-warning"
    @cancel="busy && $event.preventDefault()"
    @click.self="!busy && dialog?.close()"
    @close="onClose"
  >
    <div class="p-5 sm:p-6">
      <h2 id="media-delete-heading" class="flex items-center gap-2.5 font-serif text-lg font-bold">
        <Trash2 :size="19" class="text-red-600 dark:text-red-300" /> {{ heading }}
      </h2>
      <p class="mt-3 text-sm font-semibold wrap-anywhere">{{ name }}</p>
      <p v-if="files.length > 1" class="mt-1 text-xs text-muted">按类型选择要删除的文件，包含所有分页。</p>
      <div v-if="types.length" class="mt-4 divide-y divide-line-soft rounded-xl border border-line bg-paper/70">
        <label v-for="type in types" :key="type.key" class="flex cursor-pointer items-center gap-2.5 px-3 py-3 text-sm">
          <input v-model="selected" :value="type.key" type="checkbox" class="size-4 accent-accent" :disabled="busy || !!error" />
          <span>{{ type.label }}</span>
          <span class="text-xs text-muted">{{ type.files.length }} 个</span>
          <span class="ml-auto text-xs tabular-nums">{{ formatSize(totalBytes(type.files)) }}</span>
        </label>
      </div>
      <p v-if="excluded" class="mt-3 text-xs text-muted">{{ excluded }} 个文件仍在使用，已排除。</p>
      <p class="mt-4 text-sm font-semibold text-accent" aria-live="polite">
        已选 {{ targets.length }} 个文件 · {{ formatSize(totalBytes(targets)) }}
      </p>
      <p id="media-delete-warning" class="mt-2 text-[13px] leading-relaxed text-ink-2">
        保留专题和笔记正文。<strong v-if="includesImages" class="text-red-600 dark:text-red-300">删除图片会导致引用它们的笔记无法显示配图。</strong>文件删除后无法恢复。
      </p>
      <p v-if="error" role="alert" class="mt-3 text-sm text-red-600 dark:text-red-300">{{ error }}</p>
      <div class="mt-5 flex justify-end gap-2.5">
        <button type="button" autofocus :disabled="busy" class="h-10 rounded-lg border border-line px-4 text-sm hover:bg-surface-2" @click="dialog?.close()">
          {{ error ? '关闭' : '取消' }}
        </button>
        <button
          type="button"
          :disabled="busy || !targets.length || !!error"
          class="inline-flex h-10 items-center gap-2 rounded-lg bg-[#b4372f] px-4 text-sm font-semibold text-white hover:bg-[#982f28] disabled:opacity-50"
          @click="confirmDelete"
        >
          <LoaderCircle v-if="busy" :size="15" class="animate-spin" />
          {{ busy ? '正在删除…' : '确认删除' }}
        </button>
      </div>
    </div>
  </dialog>
</template>
