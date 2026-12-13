<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    platform?: string
    label?: string
    showLabel?: boolean
    size?: 'sm' | 'md'
  }>(),
  {
    platform: '',
    label: '',
    showLabel: true,
    size: 'sm',
  },
)

const kind = computed(() => {
  const key = `${props.platform} ${props.label}`.toLowerCase()
  if (key.includes('douyin') || key.includes('抖音')) return 'douyin'
  if (key.includes('bilibili') || key.includes('b 站') || key.includes('b站') || key.includes('哔哩')) return 'bilibili'
  if (key.includes('xiaohongshu') || key.includes('小红书')) return 'xiaohongshu'
  if (key.includes('wechat') || key.includes('公众号') || key.includes('微信')) return 'wechat'
  if (key.includes('youtube')) return 'youtube'
  if (key.includes('kuaishou') || key.includes('快手')) return 'kuaishou'
  if (key === 'x ' || key.startsWith('x ') || key.includes('twitter')) return 'x'
  return 'local'
})

const displayLabel = computed(() => {
  if (props.label) return props.label
  if (kind.value === 'douyin') return '抖音'
  if (kind.value === 'bilibili') return 'B 站'
  if (kind.value === 'xiaohongshu') return '小红书'
  if (kind.value === 'wechat') return '公众号'
  if (kind.value === 'youtube') return 'YouTube'
  if (kind.value === 'kuaishou') return '快手'
  if (kind.value === 'x') return 'X'
  return '本地'
})

const boxCls = computed(() => (props.size === 'md' ? 'h-5 w-5 rounded-[5px]' : 'h-4 w-4 rounded-[4px]'))
</script>

<template>
  <span class="inline-flex items-center gap-1.5 align-middle">
    <!-- 抖音标志 -->
    <span
      v-if="kind === 'douyin'"
      class="inline-grid shrink-0 place-items-center bg-[#171923] text-white"
      :class="boxCls"
      aria-hidden="true"
    >
      <svg class="h-[11px] w-[11px]" viewBox="0 0 24 24" fill="currentColor">
        <path d="M16.6 5.82A4.28 4.28 0 0 1 15.54 3h-3.09v12.4a2.59 2.59 0 0 1-2.59 2.5c-1.42 0-2.6-1.16-2.6-2.6 0-1.72 1.66-3.01 3.37-2.48V9.66c-3.45-.46-6.47 2.22-6.47 5.64 0 3.33 2.76 5.7 5.69 5.7 3.14 0 5.69-2.55 5.69-5.7V9.01a7.35 7.35 0 0 0 4.3 1.38V7.3s-1.88.09-3.24-1.48Z" />
      </svg>
    </span>

    <!-- B 站小电视标志 -->
    <span
      v-else-if="kind === 'bilibili'"
      class="inline-grid shrink-0 place-items-center text-[#00A1D6]"
      :class="boxCls"
      aria-hidden="true"
    >
      <svg class="h-[15px] w-[15px]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M7.5 3.5 10 6" />
        <path d="M16.5 3.5 14 6" />
        <rect x="3" y="6" width="18" height="13" rx="3.5" />
        <path d="M9 11.5v2" />
        <path d="M15 11.5v2" />
      </svg>
    </span>

    <!-- 小红书标志 -->
    <span
      v-else-if="kind === 'xiaohongshu'"
      class="inline-grid shrink-0 place-items-center bg-[#FF2E4D] font-sans text-[8px] font-bold leading-none text-white"
      :class="boxCls"
      aria-hidden="true"
    >
      红
    </span>

    <!-- 微信公众号标志 -->
    <span
      v-else-if="kind === 'wechat'"
      class="inline-grid shrink-0 place-items-center bg-[#07C160] font-sans text-[8px] font-bold leading-none text-white"
      :class="boxCls"
      aria-hidden="true"
    >
      微
    </span>

    <!-- X / Twitter 标志 -->
    <span
      v-else-if="kind === 'x'"
      class="inline-grid shrink-0 place-items-center bg-[#14171A] font-sans text-[9px] font-bold leading-none text-white"
      :class="boxCls"
      aria-hidden="true"
    >
      X
    </span>

    <!-- YouTube 标志 -->
    <span
      v-else-if="kind === 'youtube'"
      class="inline-grid shrink-0 place-items-center bg-[#E12B28] text-white"
      :class="boxCls"
      aria-hidden="true"
    >
      <svg class="h-[9px] w-[9px]" viewBox="0 0 24 24" fill="currentColor">
        <path d="M8 5.5v13l11-6.5-11-6.5Z" />
      </svg>
    </span>

    <!-- 本地 / 其他媒体 -->
    <span
      v-else
      class="inline-grid shrink-0 place-items-center bg-accent-soft text-accent"
      :class="boxCls"
      aria-hidden="true"
    >
      <svg class="h-[11px] w-[11px]" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">
        <rect x="3" y="5" width="18" height="14" rx="2.5" />
        <path d="m10 9.5 5 2.5-5 2.5v-5Z" fill="currentColor" stroke="none" />
      </svg>
    </span>

    <span v-if="showLabel" class="truncate">{{ displayLabel }}</span>
  </span>
</template>
