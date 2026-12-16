<script setup lang="ts">
import { computed } from 'vue'
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'

const props = defineProps<{
  page: number
  totalPages: number
  total: number
  pageSize: number
}>()

const emit = defineEmits<{
  'update:page': [page: number]
}>()

type PageToken = { kind: 'page'; value: number } | { kind: 'ellipsis'; key: string }

const pageTokens = computed<PageToken[]>(() => {
  const count = Math.max(1, props.totalPages)
  const current = Math.min(Math.max(1, props.page), count)

  if (count <= 7) {
    return Array.from({ length: count }, (_, idx) => ({ kind: 'page', value: idx + 1 }))
  }

  const tokens: PageToken[] = [{ kind: 'page', value: 1 }]
  const windowStart = Math.max(2, current - 1)
  const windowEnd = Math.min(count - 1, current + 1)

  if (windowStart > 2) {
    tokens.push({ kind: 'ellipsis', key: 'left-gap' })
  }
  for (let p = windowStart; p <= windowEnd; p += 1) {
    tokens.push({ kind: 'page', value: p })
  }
  if (windowEnd < count - 1) {
    tokens.push({ kind: 'ellipsis', key: 'right-gap' })
  }
  tokens.push({ kind: 'page', value: count })
  return tokens
})

function selectPage(target: number): void {
  if (target < 1 || target > props.totalPages || target === props.page) return
  emit('update:page', target)
}
</script>

<template>
  <nav
    v-if="total > pageSize && totalPages > 1"
    class="mt-4 flex flex-wrap items-center justify-between gap-3 text-[12px] text-muted"
    aria-label="分页导航"
  >
    <span class="tabular-nums">
      共 <strong class="font-semibold text-ink">{{ total }}</strong> 条 · 第 {{ page }} / {{ totalPages }} 页
    </span>

    <div class="flex items-center gap-1.5">
      <button
        type="button"
        class="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[12px] text-ink-2 transition-colors hover:border-accent/45 hover:text-ink disabled:pointer-events-none disabled:opacity-35"
        :disabled="page <= 1"
        aria-label="上一页"
        @click="selectPage(page - 1)"
      >
        <ChevronLeft :size="14" />
        <span>上一页</span>
      </button>

      <div class="hidden items-center gap-1 sm:flex">
        <template v-for="token in pageTokens" :key="token.kind === 'page' ? token.value : token.key">
          <span
            v-if="token.kind === 'ellipsis'"
            class="inline-flex h-8 w-6 items-center justify-center text-faint select-none"
            aria-hidden="true"
          >
            …
          </span>
          <button
            v-else
            type="button"
            class="inline-flex h-8 min-w-8 items-center justify-center rounded-lg border px-2 text-[12px] tabular-nums transition-colors"
            :class="
              token.value === page
                ? 'border-accent bg-accent-soft font-semibold text-accent'
                : 'border-line bg-surface text-ink-2 hover:border-accent/45 hover:text-ink'
            "
            :aria-current="token.value === page ? 'page' : undefined"
            :aria-label="`第 ${token.value} 页`"
            @click="selectPage(token.value)"
          >
            {{ token.value }}
          </button>
        </template>
      </div>

      <button
        type="button"
        class="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface px-2.5 text-[12px] text-ink-2 transition-colors hover:border-accent/45 hover:text-ink disabled:pointer-events-none disabled:opacity-35"
        :disabled="page >= totalPages"
        aria-label="下一页"
        @click="selectPage(page + 1)"
      >
        <span>下一页</span>
        <ChevronRight :size="14" />
      </button>
    </div>
  </nav>
</template>
