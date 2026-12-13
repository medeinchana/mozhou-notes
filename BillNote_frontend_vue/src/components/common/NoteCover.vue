<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Play } from 'lucide-vue-next'

const props = withDefaults(
  defineProps<{
    coverUrl?: string | null
    title: string
    platform?: string
    platformLabel?: string
    duration?: string
    status?: 'done' | 'prepared' | 'running' | 'pending' | 'failed'
    showPlayIcon?: boolean
  }>(),
  {
    coverUrl: null,
    platform: '',
    platformLabel: '',
    duration: '',
    status: 'done',
    showPlayIcon: true,
  },
)

const imgRef = ref<HTMLImageElement | null>(null)
const imgLoaded = ref(false)
const imgFailed = ref(false)

watch(
  () => props.coverUrl,
  () => {
    imgLoaded.value = false
    imgFailed.value = false
  },
)

onMounted(() => {
  const el = imgRef.value
  if (el && el.complete && el.naturalWidth > 0) {
    imgLoaded.value = true
  }
})

function onImgLoad(event: Event) {
  const el = event.target as HTMLImageElement | null
  if (el && el.naturalWidth > 0) {
    imgLoaded.value = true
  } else {
    imgFailed.value = true
  }
}

const palette = computed(() => {
  const key = `${props.platform} ${props.platformLabel}`.toLowerCase()
  if (key.includes('douyin') || key.includes('抖音')) {
    return 'from-[#162724] via-[#1E3F38] to-[#275A4A]'
  }
  if (key.includes('bilibili') || key.includes('b 站') || key.includes('b站')) {
    return 'from-[#172534] via-[#213D55] to-[#285D6F]'
  }
  if (key.includes('xiaohongshu') || key.includes('小红书')) {
    return 'from-[#351D21] via-[#53292E] to-[#7D3E3A]'
  }
  if (key.includes('youtube')) {
    return 'from-[#2A1B1D] via-[#452425] to-[#70322E]'
  }
  return 'from-[#152821] via-[#1D4235] to-[#29614D]'
})

const shortTitle = computed(() => (props.title || '墨舟笔记').slice(0, 32))
</script>

<template>
  <div class="note-cover-box relative aspect-[16/9] w-full overflow-hidden bg-[#172722]">
    <!-- 底层 35mm 胶片质感海报：外链加载中或防盗链过期时无缝承接 -->
    <div
      class="relative flex h-full w-full flex-col justify-center bg-gradient-to-br px-5 py-4 text-white/95"
      :class="palette"
    >
      <!-- 右侧暗纹胶片齿孔装饰 -->
      <div
        class="pointer-events-none absolute bottom-0 right-0 top-0 w-4 bg-black/25 opacity-60"
        style="background-image: repeating-linear-gradient(180deg, transparent 0 6px, rgba(245,244,239,0.5) 6px 11px, transparent 11px 17px); background-size: 6px 17px; background-repeat: repeat-y; background-position: center;"
      />
      <div class="pointer-events-none absolute -left-8 -top-8 h-28 w-28 rounded-full bg-white/[0.06] blur-2xl" />
      <p class="relative z-10 line-clamp-2 pr-3 font-serif text-[14.5px] font-semibold leading-[1.45] tracking-[-0.01em] text-white/92">
        {{ shortTitle }}
      </p>
    </div>

    <!-- 真实封面图层 -->
    <img
      v-if="coverUrl && !imgFailed"
      ref="imgRef"
      :src="coverUrl"
      :alt="title"
      loading="lazy"
      referrerpolicy="no-referrer"
      class="note-cover-img absolute inset-0 z-10 h-full w-full object-cover transition-all duration-500 ease-out group-hover:scale-[1.035]"
      :class="imgLoaded ? 'opacity-100' : 'opacity-0'"
      @load="onImgLoad"
      @error="imgFailed = true"
    />

    <!-- 底部柔和暗角保护层 -->
    <div class="pointer-events-none absolute inset-x-0 bottom-0 z-20 h-12 bg-gradient-to-t from-black/55 via-black/15 to-transparent" />

    <!-- 进行中动态脉冲角标 -->
    <span
      v-if="status === 'running'"
      class="absolute left-2.5 top-2.5 z-20 rounded-md bg-[#14533C]/90 px-2 py-0.5 text-[10.5px] font-semibold text-white backdrop-blur-md animate-pulse"
    >
      生成中…
    </span>

    <!-- 左下角播放微标（帧笺工作台-4.png 同款） -->
    <span
      v-if="showPlayIcon"
      class="pointer-events-none absolute bottom-2.5 left-2.5 z-20 inline-flex h-6 w-7 items-center justify-center rounded-[6px] bg-black/55 text-white/95 backdrop-blur-xs transition-colors group-hover:bg-[#14533C]/90"
    >
      <Play :size="11" class="ml-0.5 fill-current" />
    </span>

    <!-- 右下角时长 -->
    <span
      v-if="duration && duration !== '--:--'"
      class="absolute bottom-2.5 right-2.5 z-20 rounded-[5px] bg-black/65 px-1.5 py-0.5 font-mono text-[11px] font-medium text-white/95 backdrop-blur-xs tabular-nums"
    >
      {{ duration }}
    </span>
  </div>
</template>
