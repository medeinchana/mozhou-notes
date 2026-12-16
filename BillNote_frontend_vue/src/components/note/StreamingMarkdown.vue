<script setup lang="ts">
import DOMPurify from 'dompurify'
import { onBeforeUnmount, ref, watch } from 'vue'
import { createMarkdownRenderer, handleArticleCodeCopy } from '@/utils/markdown'

const props = defineProps<{
  content: string
  streaming?: boolean
}>()

const markdownEngine = createMarkdownRenderer()
const sanitizedHtml = ref('')
let flushHandle: number | undefined

const PURIFY_CONFIG = {
  FORBID_TAGS: ['iframe', 'object', 'form', 'input', 'style'],
  ADD_ATTR: [
    'data-anchor-target',
    'data-source-copy',
    'data-code-copy',
    'data-lightbox-img',
    'data-heading-slug',
    'target',
    'rel',
  ],
}

/**
 * 流式输出阶段自动闭合尚未收尾的围栏代码块与块级公式，避免半截语法闪烁。
 */
function healStreamingSyntax(raw: string): string {
  if (!raw) return ''
  let output = raw
  const fenceMatches = output.match(/```/g)
  if (fenceMatches && fenceMatches.length % 2 === 1) {
    output += '\n```'
  } else {
    const blockMathMatches = output.match(/\$\$/g)
    if (blockMathMatches && blockMathMatches.length % 2 === 1) {
      output += '\n$$'
    }
  }
  return output
}

function commitRender(): void {
  const source = props.streaming ? healStreamingSyntax(props.content) : props.content || ''
  if (!source.trim()) {
    sanitizedHtml.value = ''
    return
  }
  sanitizedHtml.value = DOMPurify.sanitize(markdownEngine.render(source), PURIFY_CONFIG)
}

function clearPendingFlush(): void {
  if (flushHandle !== undefined) {
    window.clearTimeout(flushHandle)
    flushHandle = undefined
  }
}

watch(
  () => [props.content, props.streaming] as const,
  ([, isStreaming]) => {
    if (!isStreaming) {
      clearPendingFlush()
      commitRender()
      return
    }
    if (flushHandle !== undefined) return
    flushHandle = window.setTimeout(() => {
      flushHandle = undefined
      commitRender()
    }, 42)
  },
  { immediate: true },
)

onBeforeUnmount(clearPendingFlush)
</script>

<template>
  <div
    class="mozhou-stream-md article-body text-[13.5px] leading-6"
    @click="handleArticleCodeCopy"
  >
    <div v-if="sanitizedHtml" class="mozhou-stream-body" v-html="sanitizedHtml" />
    <span v-if="streaming" class="mozhou-stream-cursor" aria-hidden="true" />
  </div>
</template>

<style scoped>
.mozhou-stream-md {
  max-width: none;
}

.mozhou-stream-body :deep(> :last-child) {
  margin-bottom: 0;
}

.mozhou-stream-body :deep(pre) {
  margin: 12px 0;
}

.mozhou-stream-body :deep(.md-table-wrap) {
  margin: 14px 0;
}

.mozhou-stream-cursor {
  display: inline-block;
  width: 2px;
  height: 1.05em;
  margin-left: 3px;
  vertical-align: -2px;
  border-radius: 1px;
  background: var(--color-accent);
  animation: mozhou-cursor-pulse 0.85s steps(2, start) infinite;
}

@keyframes mozhou-cursor-pulse {
  to {
    opacity: 0;
  }
}
</style>
