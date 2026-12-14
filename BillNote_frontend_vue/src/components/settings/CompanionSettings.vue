<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import DOMPurify from 'dompurify'
import {
  Check,
  Copy,
  FolderOpen,
  HardDrive,
  LoaderCircle,
  QrCode,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  Wifi,
} from 'lucide-vue-next'
import { api, type ApiCompanionConfig } from '@/services/api'
import { copyTextToClipboard } from '@/utils/markdown'
import RemoteSettings from './RemoteSettings.vue'

interface DesktopBridgeInfo {
  dataDir: string
  defaultAppDataDir: string
  workspaceDataDir: string | null
  closeToTray: boolean
  port: number
}

interface MozhouDesktopBridge {
  isDesktop: boolean
  getInfo(): Promise<DesktopBridgeInfo>
  pickDataDir(): Promise<DesktopBridgeInfo | null>
  useDataDir(targetPath: string): Promise<DesktopBridgeInfo>
  openDataDir(): Promise<boolean>
  setCloseToTray(enabled: boolean): Promise<DesktopBridgeInfo>
  pickDirectory?(defaultPath?: string): Promise<string | null>
  openPath?(targetPath: string): Promise<boolean>
  openExternal?(targetUrl: string): Promise<boolean>
}

declare global {
  interface Window {
    MozhouDesktop?: MozhouDesktopBridge
  }
}

const desktopBridge = typeof window !== 'undefined' ? window.MozhouDesktop : undefined

const remote = ref<InstanceType<typeof RemoteSettings>>()
const loading = ref(true)
const saving = ref(false)
const switchingDir = ref(false)
const error = ref('')
const message = ref('')
const config = ref<ApiCompanionConfig | null>(null)
const selectedIdx = ref(0)
const copiedField = ref<'' | 'pair' | 'url' | 'token'>('')
const desktopInfo = ref<DesktopBridgeInfo | null>(null)
let copyTimer: number | undefined

const lanEndpoints = computed(() => config.value?.endpoints.filter(ep => !ep.label.includes('Tailscale')) ?? [])
const activeEndpoint = computed(() => {
  const list = lanEndpoints.value
  return list[selectedIdx.value] ?? list[0] ?? null
})

const safeQrSvg = computed(() => {
  const raw = activeEndpoint.value?.qr_svg || ''
  if (!raw) return ''
  return DOMPurify.sanitize(raw, { USE_PROFILES: { svg: true, svgFilters: true } })
})

const canSwitchToWorkspace = computed(() => {
  const info = desktopInfo.value
  if (!info?.workspaceDataDir) return false
  return info.dataDir.toLowerCase() !== info.workspaceDataDir.toLowerCase()
})

async function loadAll() {
  void remote.value?.refresh()
  loading.value = true
  error.value = ''
  try {
    config.value = await api.getCompanionConfig()
    selectedIdx.value = 0
    if (desktopBridge) {
      desktopInfo.value = await desktopBridge.getInfo()
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
}

async function toggleLan() {
  if (!config.value || saving.value) return
  saving.value = true
  error.value = ''
  message.value = ''
  try {
    const next = !config.value.lan_enabled
    config.value = await api.updateCompanionConfig({ lan_enabled: next })
    message.value = next ? '已开启局域网连接，请在同一网络内配对。' : '已关闭局域网连接，远程连接不受影响。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    saving.value = false
  }
}

async function rotateToken() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  message.value = ''
  try {
    config.value = await api.updateCompanionConfig({ rotate_token: true })
    message.value = '局域网配对码已更新，使用旧码的设备需要重新连接。'
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    saving.value = false
  }
}

async function copyField(kind: 'pair' | 'url' | 'token', text: string) {
  if (!text) return
  const ok = await copyTextToClipboard(text)
  if (!ok) return
  copiedField.value = kind
  if (copyTimer) window.clearTimeout(copyTimer)
  copyTimer = window.setTimeout(() => {
    copiedField.value = ''
  }, 2200)
}

async function pickDesktopDir() {
  if (!desktopBridge || switchingDir.value) return
  switchingDir.value = true
  error.value = ''
  message.value = ''
  try {
    const updated = await desktopBridge.pickDataDir()
    if (updated) {
      desktopInfo.value = updated
      message.value = '已切换笔记资料库目录，正在刷新页面数据…'
      window.setTimeout(() => window.location.reload(), 600)
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    switchingDir.value = false
  }
}

async function useDesktopDir(targetPath: string) {
  if (!desktopBridge || !targetPath || switchingDir.value) return
  switchingDir.value = true
  error.value = ''
  message.value = ''
  try {
    const updated = await desktopBridge.useDataDir(targetPath)
    desktopInfo.value = updated
    message.value = '已切换至所选笔记资料库，正在刷新页面…'
    window.setTimeout(() => window.location.reload(), 600)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    switchingDir.value = false
  }
}

async function toggleCloseToTray() {
  if (!desktopBridge || !desktopInfo.value) return
  try {
    desktopInfo.value = await desktopBridge.setCloseToTray(!desktopInfo.value.closeToTray)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  }
}

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="font-serif !text-[24px] font-bold text-ink">多端互联与桌面资料库</h2>
        <p class="mt-1 text-[13.5px] text-muted">
          保持电脑上的墨舟运行，就能从手机或平板发链接、收笔记。保存到设备的内容可离线阅读。
        </p>
      </div>
      <button
        type="button"
        class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-surface px-3.5 text-[12.5px] font-medium text-ink-2 hover:border-accent/40 hover:text-accent"
        :disabled="loading"
        @click="loadAll"
      >
        <RefreshCw :size="13.5" :class="{ 'animate-spin': loading }" />
        刷新连接状态
      </button>
    </div>

    <p v-if="error" class="rounded-xl border border-red-200 bg-red-50/70 px-4 py-3 text-[12.5px] text-red-700" role="alert">
      {{ error }}
    </p>
    <p v-if="message" class="rounded-xl border border-accent/25 bg-accent-soft/60 px-4 py-3 text-[12.5px] text-accent" role="status">
      {{ message }}
    </p>

    <div v-if="loading && !config" class="flex h-44 items-center justify-center text-[13px] text-muted">
      <LoaderCircle :size="16" class="mr-2 animate-spin text-accent" />
      正在检测本机局域网与互联配置…
    </div>

    <template v-else-if="config">
      <RemoteSettings ref="remote" />
      <section class="rounded-2xl border border-line bg-paper/75 p-5 space-y-5">
        <div class="flex flex-wrap items-center justify-between gap-4">
          <div class="flex items-start gap-3">
            <span class="inline-grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-accent-soft text-accent">
              <Smartphone :size="20" />
            </span>
            <div>
              <div class="flex items-center gap-2.5">
                <h3 class="font-serif text-[17px] font-bold text-ink">局域网直连</h3>
                <span
                  class="rounded-full px-2.5 py-0.5 text-[11px] font-semibold"
                  :class="config.lan_enabled ? 'bg-accent-soft text-accent' : 'bg-surface-2 text-muted'"
                >
                  {{ config.lan_enabled ? '已开启' : '未开启' }}
                </span>
              </div>
              <p class="mt-1 text-[12.5px] text-muted">
                同一 Wi-Fi 下还可发送音视频文件。当前资料库共 <strong class="text-ink">{{ config.note_count }}</strong> 篇笔记。
              </p>
            </div>
          </div>

          <button
            type="button"
            role="switch"
            :aria-checked="config.lan_enabled"
            :disabled="saving"
            class="inline-flex h-9 items-center gap-2.5 rounded-xl border border-line bg-surface px-3.5 text-[13px] font-semibold text-ink transition-colors hover:border-accent/45 disabled:opacity-50"
            @click="toggleLan"
          >
            <span>{{ config.lan_enabled ? '局域网已开启' : '开启局域网' }}</span>
            <span class="zj-switch-track" :class="{ 'is-on': config.lan_enabled }" aria-hidden="true">
              <span class="zj-switch-thumb" />
            </span>
          </button>
        </div>

        <div v-if="config.lan_enabled && !lanEndpoints.length" class="rounded-xl border border-line bg-surface p-4 text-[12.5px] text-muted">
          暂未检测到局域网地址。请连接 Wi-Fi 或热点，再点击「刷新连接状态」。
        </div>

        <div v-else-if="config.lan_enabled" class="grid grid-cols-1 gap-5 lg:grid-cols-[200px_minmax(0,1fr)]">
          <!-- 左侧：原生零依赖 SVG 配对二维码 -->
          <div class="flex flex-col items-center justify-center rounded-xl border border-line bg-surface p-4">
            <div
              v-if="safeQrSvg"
              class="w-[156px] h-[156px] overflow-hidden rounded-lg border border-line-soft p-1.5 bg-[#FCFBF8]"
              v-html="safeQrSvg"
            />
            <div v-else class="grid h-[156px] w-[156px] place-items-center text-muted">
              <QrCode :size="36" />
            </div>
            <p class="mt-2.5 text-center text-[11.5px] text-muted">
              用手机扫码，或复制配对码
            </p>
          </div>

          <!-- 右侧：网卡切换 + 一键复制配对码 -->
          <div class="space-y-3.5 min-w-0">
            <div v-if="lanEndpoints.length > 1" class="flex flex-wrap items-center gap-2">
              <span class="text-[12px] text-muted">网络通道：</span>
              <button
                v-for="(ep, idx) in lanEndpoints"
                :key="ep.url"
                type="button"
                class="inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-[12px] font-medium transition-colors"
                :class="
                  selectedIdx === idx
                    ? 'border-accent bg-accent-soft text-accent'
                    : 'border-line bg-surface text-ink-2 hover:border-accent/40'
                "
                @click="selectedIdx = idx"
              >
                <Wifi :size="12" />
                {{ ep.label }} ({{ ep.ip }})
              </button>
            </div>

            <div v-if="activeEndpoint" class="space-y-2.5 rounded-xl border border-line bg-surface p-4">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span class="text-[11.5px] text-faint">电脑服务地址（{{ activeEndpoint.label }}）</span>
                  <p class="mt-0.5 font-mono text-[13.5px] font-semibold text-ink">{{ activeEndpoint.url }}</p>
                </div>
                <button
                  type="button"
                  class="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line bg-paper px-3 text-[12px] font-medium text-ink-2 hover:border-accent hover:text-accent"
                  @click="copyField('url', activeEndpoint.url)"
                >
                  <Check v-if="copiedField === 'url'" :size="13" class="text-accent" />
                  <Copy v-else :size="13" />
                  {{ copiedField === 'url' ? '已复制地址' : '复制地址' }}
                </button>
              </div>

              <div class="border-t border-line-soft pt-2.5">
                <span class="text-[11.5px] text-faint">配对码可在手机和平板的墨舟「设置」中分别粘贴。</span>
                <div class="mt-1.5 flex flex-wrap items-center gap-2">
                  <code class="min-w-0 flex-1 truncate rounded-lg border border-line bg-paper px-3 py-1.5 font-mono text-[12px] text-ink-2">
                    {{ activeEndpoint.pair_uri }}
                  </code>
                  <button
                    type="button"
                    class="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg bg-accent px-3.5 text-[12px] font-semibold text-white hover:bg-accent-hover"
                    @click="copyField('pair', activeEndpoint.pair_uri)"
                  >
                    <Check v-if="copiedField === 'pair'" :size="13" />
                    <Copy v-else :size="13" />
                    {{ copiedField === 'pair' ? '已复制配对码' : '复制配对码' }}
                  </button>
                </div>
              </div>
            </div>

            <div class="flex flex-wrap items-center justify-between gap-2 pt-1 text-[12px] text-muted">
              <span class="inline-flex items-center gap-1.5">
                <ShieldCheck :size="14" class="text-accent" />
                重置后，使用局域网配对码的设备需要重新连接。请勿公开分享配对码。
              </span>
              <button
                type="button"
                :disabled="saving"
                class="text-[12px] font-medium text-accent hover:underline disabled:opacity-50"
                @click="rotateToken"
              >
                重置配对令牌
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 卡片 2：Windows 桌面端资料库切换与托盘设置（仅在 Mozhou.exe 桌面端内显示） -->
      <section v-if="desktopInfo" class="rounded-2xl border border-line bg-paper/75 p-5 space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex items-center gap-3">
            <span class="inline-grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-accent-soft text-accent">
              <HardDrive :size="19" />
            </span>
            <div>
              <h3 class="font-serif text-[17px] font-bold text-ink">Windows 桌面资料库与托盘</h3>
              <p class="mt-0.5 text-[12.5px] text-muted">可随时切换现有工作区笔记库或独立应用数据目录，卸载桌面端不会删除笔记。</p>
            </div>
          </div>

          <button
            type="button"
            role="switch"
            :aria-checked="desktopInfo.closeToTray"
            class="inline-flex h-9 items-center gap-2.5 rounded-xl border border-line bg-surface px-3.5 text-[12.5px] font-medium text-ink"
            @click="toggleCloseToTray"
          >
            <span>点关闭按钮时最小化到托盘</span>
            <span class="zj-switch-track" :class="{ 'is-on': desktopInfo.closeToTray }" aria-hidden="true">
              <span class="zj-switch-thumb" />
            </span>
          </button>
        </div>

        <div class="rounded-xl border border-line bg-surface p-4 space-y-3">
          <div>
            <span class="text-[11.5px] text-faint">当前使用中的资料库目录</span>
            <p class="mt-0.5 break-all font-mono text-[12.5px] font-medium text-ink">{{ desktopInfo.dataDir }}</p>
          </div>

          <div class="flex flex-wrap items-center gap-2.5">
            <button
              v-if="canSwitchToWorkspace && desktopInfo.workspaceDataDir"
              type="button"
              :disabled="switchingDir"
              class="inline-flex h-8.5 items-center gap-1.5 rounded-lg bg-accent px-3.5 text-[12.5px] font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
              @click="useDesktopDir(desktopInfo.workspaceDataDir)"
            >
              {{ switchingDir ? '切换中…' : '一键切换到原工作区笔记库' }}
            </button>
            <button
              type="button"
              :disabled="switchingDir"
              class="inline-flex h-8.5 items-center gap-1.5 rounded-lg border border-line bg-paper px-3.5 text-[12.5px] font-medium text-ink-2 hover:border-accent hover:text-accent disabled:opacity-50"
              @click="pickDesktopDir"
            >
              <FolderOpen :size="13.5" />
              选择其他资料库目录…
            </button>
            <button
              type="button"
              class="inline-flex h-8.5 items-center gap-1.5 rounded-lg border border-line bg-paper px-3.5 text-[12.5px] font-medium text-ink-2 hover:border-accent hover:text-accent"
              @click="desktopBridge?.openDataDir()"
            >
              在资源管理器打开
            </button>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>
