<script setup lang="ts">
import { computed, nextTick, ref, shallowRef } from 'vue'
import { LoaderCircle, Trash2 } from 'lucide-vue-next'
import { canDeleteTask, useLibraryStore, type NoteGroup, type NoteSummary } from '@/stores/library'

const library = useLibraryStore()
const emit = defineEmits<{ deleted: [] }>()
const dialog = ref<HTMLDialogElement>()
const tasks = shallowRef<NoteSummary[]>([])
type Folder = Pick<NoteGroup, 'id' | 'name'>
const folder = ref<Folder>()
const fullFolders = shallowRef<Folder[]>([])
const removeFolders = ref(false)
const busy = ref(false)
const error = ref('')
const heading = computed(() => folder.value ? '删除整个文件夹？'
  : tasks.value.length === 1 ? '删除任务和笔记？' : `删除选中的 ${tasks.value.length} 条任务和笔记？`)

async function open(notes: NoteSummary[], group?: Folder, batch = false) {
  if (busy.value || (!notes.length && !group)) return
  tasks.value = [...notes]
  folder.value = group
  removeFolders.value = !!group
  const ids = new Set(notes.map(note => note.id))
  fullFolders.value = group ? [group] : batch ? library.groups.filter(item => {
    const members = library.notesOfGroup(item.id)
    return members.length && members.every(note => ids.has(note.id))
  }) : []
  error.value = notes.every(canDeleteTask) ? '' : '请等正在处理的任务结束后再删除。'
  await nextTick()
  dialog.value?.showModal()
}

async function confirmDelete() {
  if (busy.value || error.value) return
  busy.value = true
  try {
    const groups = new Map<string, string[]>()
    if (removeFolders.value) {
      for (const item of fullFolders.value) groups.set(item.id, [])
    }
    const individual: string[] = []
    for (const task of tasks.value) {
      const bucket = task.groupId && groups.get(task.groupId)
      if (bucket) bucket.push(task.id)
      else individual.push(task.id)
    }
    await library.deleteTasks(individual, Object.fromEntries(groups))
    dialog.value?.close()
    emit('deleted')
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '删除失败，请刷新后再试。'
    await library.load()
  } finally {
    busy.value = false
  }
}

defineExpose({ open, openSelection: (notes: NoteSummary[]) => open(notes, undefined, true) })
</script>

<template>
  <dialog
    ref="dialog"
    class="m-auto w-[calc(100%-32px)] max-w-[460px] rounded-2xl border border-line bg-surface p-0 text-ink shadow-xl backdrop:bg-black/40 backdrop:backdrop-blur-[2px]"
    aria-labelledby="delete-tasks-heading"
    aria-describedby="delete-tasks-warning"
    @cancel="busy && $event.preventDefault()"
    @click.self="!busy && dialog?.close()"
    @close="tasks = []; folder = undefined; fullFolders = []"
  >
    <div class="p-5 sm:p-6">
      <h2 id="delete-tasks-heading" class="flex items-center gap-2.5 font-serif text-lg font-bold">
        <span class="grid size-9 shrink-0 place-items-center rounded-xl bg-red-500/10 text-red-600 dark:text-red-300">
          <Trash2 :size="18" />
        </span>
        {{ heading }}
      </h2>
      <p v-if="folder" class="mt-4 text-sm wrap-anywhere">
        将删除文件夹「<strong>{{ folder.name }}</strong>」<template v-if="tasks.length">及其中全部 <strong>{{ tasks.length }}</strong> 条任务和对应笔记</template>。
      </p>
      <ul v-if="tasks.length" class="mt-4 max-h-[min(28dvh,220px)] divide-y divide-line-soft overflow-y-auto rounded-xl border border-line-soft bg-paper/75 px-3">
        <li v-for="task in tasks" :key="task.id" class="py-2.5">
          <p class="text-[13.5px] font-semibold wrap-anywhere">{{ task.title }}</p>
          <p class="mt-0.5 text-xs wrap-anywhere text-muted">
            <template v-if="!folder && task.groupId">{{ library.groupName(task.groupId) }} · </template>
            {{ task.platformLabel || task.author }} · {{ task.relativeDate }}
          </p>
        </li>
      </ul>
      <label v-if="!folder && fullFolders.length" class="mt-4 flex cursor-pointer items-start gap-2 text-[13px]">
        <input v-model="removeFolders" type="checkbox" :disabled="busy || !!error" class="mt-0.5 size-4 shrink-0 accent-accent" />
        <span class="min-w-0 font-medium">
          同时删除已全选的 {{ fullFolders.length }} 个文件夹
          <span class="mt-1 block max-h-20 overflow-y-auto text-xs font-normal wrap-anywhere text-muted">{{ fullFolders.map(item => item.name).join('、') }}</span>
        </span>
      </label>
      <p id="delete-tasks-warning" class="mt-3 text-[13px] leading-relaxed text-ink-2">
        <template v-if="tasks.length">笔记正文、转写和任务缓存会一并删除，保留原始音视频。</template>
        <strong class="whitespace-nowrap">此操作无法撤销。</strong>
      </p>
      <p v-if="error" role="alert" class="mt-3 text-sm text-red-600 dark:text-red-300">{{ error }}</p>
      <div class="mt-5 flex justify-end gap-2.5">
        <button type="button" autofocus :disabled="busy" class="h-10 rounded-lg border border-line px-4 text-sm hover:bg-surface-2" @click="dialog?.close()">
          {{ error ? '关闭' : '取消' }}
        </button>
        <button
          type="button"
          :disabled="busy || !!error"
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
