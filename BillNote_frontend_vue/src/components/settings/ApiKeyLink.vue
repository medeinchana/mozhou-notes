<script setup lang="ts">
import { ExternalLink } from 'lucide-vue-next'

const keyUrls = {
  DeepSeek: 'https://platform.deepseek.com/api_keys',
  LongCat: 'https://longcat.chat/platform/api_keys',
}
defineProps<{ provider: keyof typeof keyUrls }>()
</script>

<template>
  <a
    :href="keyUrls[provider]"
    target="_blank"
    rel="noopener noreferrer"
    class="inline-flex max-w-full flex-wrap items-center gap-x-2 rounded text-xs leading-5 text-accent hover:underline focus-visible:ring-2 focus-visible:ring-accent/50"
  >
    <span class="inline-flex items-center gap-1 font-medium">
      获取 {{ provider }} API Key
      <ExternalLink :size="13" aria-hidden="true" />
    </span>
    <span class="break-all">{{ keyUrls[provider].replace('https://', '') }}</span>
  </a>
</template>
