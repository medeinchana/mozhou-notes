<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

const emit = defineEmits<{ scan: [uri: string]; cancel: [reason?: string] }>()
const video = ref<HTMLVideoElement>()
let stream: MediaStream | undefined
let timer: number
let stopped = false

function stop() {
  stopped = true
  window.clearTimeout(timer)
  stream?.getTracks().forEach(track => track.stop())
  if (video.value) video.value.srcObject = null
}

function hide() {
  if (document.hidden) {
    stop()
    emit('cancel')
  }
}

onMounted(async () => {
  document.addEventListener('visibilitychange', hide)
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 } }, audio: false,
    })
    const preview = video.value
    if (stopped || !preview || document.hidden) return stop()
    preview.srcObject = stream
    await preview.play()
    const { default: decode } = await import('jsqr')
    const canvas = document.createElement('canvas')
    const ctx = canvas.getContext('2d', { willReadFrequently: true })
    if (!ctx) throw new Error()
    const size = canvas.width = canvas.height = 512
    function read() {
      if (stopped || !preview || !ctx) return
      const w = preview.videoWidth, h = preview.videoHeight
      const side = Math.min(w, h)
      if (side && preview.readyState >= 2) {
        ctx.drawImage(preview, (w - side) / 2, (h - side) / 2, side, side, 0, 0, size, size)
        const code = decode(ctx.getImageData(0, 0, size, size).data, size, size, { inversionAttempts: 'dontInvert' })
        if (code) {
          stop()
          if (/^mozhou:\/\/pair\?/i.test(code.data)) emit('scan', code.data)
          else emit('cancel', '请扫描电脑「多端互联」里的墨舟配对码')
          return
        }
      }
      timer = window.setTimeout(read, 230)
    }
    read()
  } catch {
    if (!stopped) emit('cancel', '相机不可用，可在系统设置中授权或粘贴配对码')
    stop()
  }
})
onUnmounted(() => {
  document.removeEventListener('visibilitychange', hide)
  stop()
})
</script>

<template>
  <p>将电脑上的配对码放在画面中央。扫码在本机完成。</p>
  <video ref="video" muted playsinline autoplay class="mx-auto my-3 aspect-square w-full max-w-[min(50vh,340px)] rounded-2xl bg-black object-cover" />
  <button type="button" class="sub-btn w-full" @click="emit('cancel')">取消扫码</button>
</template>
