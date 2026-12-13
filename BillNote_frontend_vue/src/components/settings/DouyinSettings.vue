<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '@/services/api'

const cookie = ref('')
const loading = ref(true)
const busy = ref(false)
const message = ref('')
const error = ref('')

onMounted(async () => {
  try {
    cookie.value = (await api.getDownloaderCookie('douyin'))?.cookie ?? ''
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
})

async function save() {
  busy.value = true
  error.value = ''
  message.value = ''
  try {
    await api.saveDownloaderCookie('douyin', cookie.value.trim())
    message.value = '已保存，可回到失败任务点击「重新尝试」。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="space-y-4" aria-label="抖音设置">
    <h2 class="text-[16px] font-semibold">抖音视频转笔记</h2>
    <p class="text-[12px] leading-6 text-muted">工作台支持单条视频链接、分享短链和完整分享文案。遇到访问校验时，需要保存有效的抖音网页 Cookie。</p>
    <ol class="list-inside list-decimal space-y-2 text-[12px] leading-6 text-muted">
      <li>在浏览器打开抖音，确认目标视频可以正常播放。</li>
      <li>按 F12 打开开发者工具的 Network（网络），刷新页面并选择 douyin.com 的请求。</li>
      <li>复制 Request Headers（请求标头）中的 Cookie 值，粘贴到下方保存。</li>
    </ol>
    <label class="block text-[12px] text-muted">抖音 Cookie
      <textarea v-model="cookie" :disabled="loading || busy" rows="6" autocomplete="off" spellcheck="false" placeholder="粘贴 Cookie 值（不含 Cookie: 前缀）" class="mt-2 w-full rounded-[10px] border border-line bg-surface p-3 font-mono text-[12px] outline-none focus:border-accent" />
    </label>
    <p class="text-[12px] text-faint">Cookie 保存在本机后端，下载时仅向抖音发送。请勿发到聊天或提交到代码仓库。</p>
    <button :disabled="loading || busy" class="rounded-lg bg-accent px-4 py-2 text-xs text-white disabled:opacity-50" @click="save">{{ loading ? '读取中…' : busy ? '保存中…' : '保存 Cookie' }}</button>
    <p v-if="message" class="text-xs text-accent" role="status">{{ message }}</p>
    <p v-if="error" class="text-xs text-red-600" role="alert">{{ error }}</p>
  </section>
</template>
