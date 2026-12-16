<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import DOMPurify from 'dompurify'
import { Cloud, Copy, ExternalLink, Network, QrCode, ShieldCheck, Smartphone, X } from 'lucide-vue-next'
import { api, type ApiRemoteInvite, type ApiRemoteStatus, type RemoteRoute } from '@/services/api'
import { copyTextToClipboard } from '@/utils/markdown'

const status = ref<ApiRemoteStatus>()
const invite = ref<ApiRemoteInvite>()
const primary = ref<RemoteRoute>('relay')
const titles = { relay: '墨舟中继', tailscale: 'Tailscale 直连' }
const remaining = ref(0)
const saving = ref(false)
const copied = ref(false)
const removing = ref('')
const error = ref('')
const message = ref('')
let expires = 0
let timer: number
let generation = 0
let refreshing = false
let disposed = false

const routes = computed(() => {
  const data = status.value
  if (!data) return []
  const ts = data.network
  const states = { off: '已关闭', connecting: '连接中', online: '电脑端已在线', offline: '正在重连', denied: '授权失效', invalid: '配置异常' }
  return [
    {
      key: 'relay', icon: Cloud, ready: data.relay && data.state === 'online',
      label: data.configured ? states[data.state] : '未配置',
      hint: !data.configured ? '先按照 relay/README.md 部署自己的 Cloudflare 中继。' :
        data.dual_relay ? '一个码包含两个中继入口。手机只需安装墨舟，连接失败时会自动切换入口。' :
          '手机需能访问中继。扫码后超时，可以切换 Wi-Fi 或流量重试。',
      disabled: !data.configured,
    },
    {
      key: 'tailscale', icon: Network, ready: data.tailscale && ts.state === 'ready',
      label: ts.state === 'ready' ? (data.tailscale ? ts.ip : '已检测到') :
        ({ missing: '未安装', login: '待登录', offline: '未连接' })[ts.state],
      hint: ts.state === 'ready' ? '手机和平板需加入这台电脑所在的 Tailscale 网络。' : '请在电脑上安装并登录 Tailscale，然后刷新连接状态。',
      disabled: !data.tailscale && ts.state !== 'ready',
    },
  ] as const
})
const dual = computed(() => routes.value.every(item => item.ready))
const svg = computed(() => DOMPurify.sanitize(invite.value?.qr_svg ?? '', { USE_PROFILES: { svg: true } }))
const clock = computed(() => Math.floor(remaining.value / 60) + ':' + String(remaining.value % 60).padStart(2, '0'))

async function refresh(quick = false) {
  if (saving.value || refreshing) return
  const seq = generation
  refreshing = true
  try {
    const next = await api.getRemoteStatus(quick)
    if (seq !== generation || disposed) return
    if (invite.value && next.invite_id !== invite.value.id) {
      const connected = next.devices.find(device => !status.value?.devices.some(d => d.id === device.id))
      message.value = connected ? connected.name + ' 已配对，可继续添加其他设备。' : '配对码已失效，请重新生成。'
      invite.value = undefined
    }
    status.value = next
    if (!quick) error.value = ''
  } catch (cause) {
    if (!quick || !status.value) error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    refreshing = false
  }
}

async function change(action: () => Promise<void>) {
  if (saving.value) return
  generation++
  saving.value = true
  error.value = message.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    saving.value = false
    void refresh(true)
  }
}

function toggle(route: RemoteRoute) {
  void change(async () => {
    status.value = await api.updateRemote(route, !status.value?.[route])
    invite.value = undefined
  })
}

function pair(route: RemoteRoute) {
  void change(async () => {
    const code = await api.createRemoteInvite(route)
    if (disposed) return api.cancelRemoteInvite(code.id)
    primary.value = route
    expires = Date.now() + code.expires_in * 1000
    remaining.value = code.expires_in
    invite.value = code
    copied.value = false
  })
}

function cancel() {
  void change(async () => {
    if (invite.value) await api.cancelRemoteInvite(invite.value.id)
    invite.value = undefined
  })
}

async function copy() {
  if (!invite.value) return
  copied.value = await copyTextToClipboard(invite.value.uri)
  if (!copied.value) error.value = '无法访问剪贴板，请扫码连接。'
}

function revoke(id: string) {
  void change(async () => {
    await api.revokeRemoteDevice(id)
    removing.value = ''
    message.value = '已撤销这台设备的远程访问权限，设备上保存的笔记仍可离线阅读。'
  })
}

onMounted(() => {
  void refresh()
  let ticks = 0
  timer = window.setInterval(() => {
    if (invite.value) {
      remaining.value = Math.max(0, Math.ceil((expires - Date.now()) / 1000))
      if (!remaining.value) {
        invite.value = undefined
        message.value = '配对码已过期，请重新生成。'
      }
    }
    if (document.hidden) return
    ticks++
    if (ticks % (invite.value || status.value?.state === 'connecting' ? 2 : 10) === 0) {
      void refresh(ticks % 60 !== 0)
    }
  }, 1000)
})
onUnmounted(() => {
  disposed = true
  window.clearInterval(timer)
  if (invite.value) void api.cancelRemoteInvite(invite.value.id).catch(() => {})
})
defineExpose({ refresh })
</script>

<template>
  <section class="space-y-4 rounded-2xl border border-line bg-paper/75 p-5" aria-label="远程连接">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <h3 class="font-serif text-[17px] font-bold text-ink">远程连接</h3>
      <span class="inline-flex items-center gap-1.5 text-[12px] text-accent"><ShieldCheck :size="15" />端到端加密</span>
    </div>
    <p v-if="error || status?.state === 'invalid'" class="text-[13px] text-red-600" role="alert">
      {{ error || '无法读取远程配置，已保留原文件。请检查电脑资料库的 config/remote_link.json。' }}
    </p>
    <p v-if="!status && !error" class="text-[13px] text-muted">正在检查连接…</p>
    <template v-if="status">
      <div class="grid gap-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr))]">
        <article v-for="item in routes" :key="item.key" class="flex min-w-0 flex-col gap-3 rounded-xl border bg-surface p-4"
          :class="item.ready ? 'border-accent/30' : 'border-line'">
          <div class="flex items-center gap-2.5">
            <span class="grid size-9 place-items-center rounded-xl bg-accent-soft text-accent"><component :is="item.icon" :size="19" /></span>
            <div class="flex-1">
              <h4 class="text-[14px] font-semibold text-ink">{{ titles[item.key] }}</h4>
              <p class="text-[12px] tabular-nums" :class="item.ready ? 'text-accent' : 'text-muted'">{{ item.label }}</p>
            </div>
            <button type="button" role="switch" :aria-label="titles[item.key]" :aria-checked="status[item.key]"
              :disabled="saving || item.disabled || status.state === 'invalid'" class="inline-flex py-2 disabled:opacity-50" @click="toggle(item.key)">
              <span class="zj-switch-track" :class="{ 'is-on': status[item.key] }" aria-hidden="true"><span class="zj-switch-thumb" /></span>
            </button>
          </div>
          <p class="flex-1 text-[12.5px] leading-relaxed text-muted">{{ item.hint }}</p>
          <div v-if="item.key === 'tailscale'" class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px]">
            <a
              href="https://tailscale.com/download"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 font-medium text-accent hover:underline"
            >
              官网下载 Tailscale
              <ExternalLink :size="12" aria-hidden="true" />
            </a>
            <a
              href="https://github.com/tailscale/tailscale-android/releases"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 text-muted hover:text-accent hover:underline"
            >
              安卓直装 APK
              <ExternalLink :size="12" aria-hidden="true" />
            </a>
          </div>
          <button type="button" :disabled="saving || !item.ready" @click="pair(item.key)"
            class="inline-flex h-9 items-center justify-center gap-2 rounded-lg border text-[13px] font-semibold disabled:opacity-45"
            :class="item.key === 'relay' && item.ready ? 'border-accent bg-accent text-white hover:bg-accent-hover' : 'border-line text-ink-2 enabled:hover:border-accent enabled:hover:text-accent'">
            <QrCode :size="15" />{{ item.key === 'relay' ? '用中继配对' : '用 Tailscale 配对' }}
          </button>
        </article>
      </div>
      <div v-if="invite" class="flex flex-wrap items-center gap-5 rounded-xl border border-accent/25 bg-accent-soft/45 p-4">
        <div class="w-[228px] max-w-full overflow-hidden rounded-lg bg-white" v-html="svg" />
        <div class="min-w-0 flex-1 basis-52 space-y-2.5">
          <div class="flex items-start justify-between gap-2">
            <h4 class="font-semibold text-ink">{{ titles[primary] }} · 配对新设备</h4>
            <button type="button" aria-label="作废并关闭配对码" :disabled="saving" class="text-muted hover:text-ink" @click="cancel"><X :size="17" /></button>
          </div>
          <p class="text-[13px] leading-relaxed text-ink-2">用安卓手机或平板扫码，在墨舟里确认连接。也可以在手机「设置」里粘贴配对码。</p>
          <p class="text-[12.5px] text-muted">仅限一台设备，请勿分享。<strong class="tabular-nums text-accent">{{ clock }}</strong> 后失效</p>
          <button type="button" class="inline-flex h-8 items-center gap-2 rounded-lg border border-line bg-surface px-3 text-[12.5px] text-accent" @click="copy">
            <Copy :size="13" />{{ copied ? '已复制' : '复制配对码' }}
          </button>
        </div>
      </div>
      <p v-if="message" class="rounded-lg bg-accent-soft/70 px-3 py-2 text-[13px] text-accent" role="status">{{ message }}</p>
      <p class="text-[12.5px] leading-relaxed text-muted">
        <template v-if="status.dual_relay && status.relay">外出时选「用中继配对」。<template v-if="dual">选 Tailscale 时会同时保存一个备用中继。</template></template>
        <template v-else>{{ dual ? '扫码时选择首选线路，连接不通时自动尝试另一路。' : '两条线路都可用时，配对码会包含备用线路。' }}</template>
        手机和平板请分别配对。
      </p>
      <div v-if="status.devices.length" class="space-y-2 border-t border-line-soft pt-3">
        <h4 class="text-[13px] font-semibold text-ink">已配对设备 · {{ status.devices.length }}</h4>
        <div v-for="device in status.devices" :key="device.id" class="flex flex-wrap items-center gap-2.5 text-[12.5px] text-muted">
          <Smartphone :size="16" />
          <div class="min-w-0 flex-1 basis-40">
            <span class="break-all font-medium text-ink">{{ device.name }}</span>
            <p>{{ device.last_seen ? '上次连接' : '配对时间' }} {{ new Date((device.last_seen || device.paired) * 1000).toLocaleString() }}</p>
          </div>
          <template v-if="removing === device.id">
            <button type="button" @click="removing = ''">取消</button>
            <button type="button" :disabled="saving" class="text-red-600" @click="revoke(device.id)">确认撤销访问</button>
          </template>
          <button v-else type="button" class="hover:text-red-600" @click="removing = device.id">移除</button>
        </div>
      </div>
    </template>
  </section>
</template>
