<script setup lang="ts">
import { CircleCheck, Clock3, Folder } from 'lucide-vue-next'
import { useLibraryStore, type NoteSummary } from '@/stores/library'
import NoteCover from './NoteCover.vue'
import PlatformBadge from './PlatformBadge.vue'

const props = defineProps<{ note: NoteSummary; showTopic?: boolean; showVersions?: boolean }>()
const emit = defineEmits<{ open: [] }>()
const library = useLibraryStore()
const statusLabels = { done: '已完成', prepared: '待写入', running: '进行中', pending: '排队中', failed: '需处理' }

function moveNote(event: Event) {
  const value = (event.target as HTMLSelectElement).value
  void library.moveNote(props.note.id, value || null)
}
</script>

<template>
  <article class="zj-note-row group">
    <NoteCover
      :cover-url="note.coverUrl"
      :title="note.title"
      :platform="note.platform"
      :platform-label="note.platformLabel || note.author"
      :duration="note.duration"
      :show-play-icon="false"
    />
    <div class="zj-note-info">
      <h3 class="atelier-video-card-title">
        <button type="button" :title="note.sourceTitle || note.title" @click="emit('open')">{{ note.title }}</button>
      </h3>
      <div class="zj-note-meta">
        <PlatformBadge :platform="note.platform" :label="note.platformLabel || note.author" :show-label="false" />
        <span v-if="note.author" class="truncate">{{ note.author }}</span>
        <span class="shrink-0">{{ note.relativeDate }}</span>
        <small v-if="showVersions && note.versionCount > 1" class="note-version-count">{{ note.versionCount }} 个版本</small>
        <span v-if="showTopic && note.groupId" class="zj-note-topic truncate">{{ library.groupName(note.groupId) }}</span>
      </div>
    </div>
    <span class="zj-note-state" :class="note.status">
      <CircleCheck v-if="note.status === 'done'" :size="14" />
      <Clock3 v-else :size="14" />
      {{ statusLabels[note.status] }}
    </span>
    <label v-if="library.groups.length" class="zj-move-note" title="归入专题文件夹">
      <Folder :size="17" />
      <select :value="note.groupId ?? ''" aria-label="归入专题文件夹" @change="moveNote">
        <option value="">未分组</option>
        <option v-for="g in library.sortedGroups" :key="g.id" :value="g.id">{{ g.name }}</option>
      </select>
    </label>
  </article>
</template>
