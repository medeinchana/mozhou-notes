<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import {
  AlertCircle,
  Check,
  CheckCircle2,
  Copy,
  FileCode2,
  LoaderCircle,
  PlugZap,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Terminal,
} from 'lucide-vue-next'
import { api, type ApiAgentAuditEntry, type ApiAgentStatus } from '@/services/api'

type GuideTab = 'cli' | 'mcp'

const loading = ref(true)
const syncing = ref(false)
const auditLoading = ref(false)
const status = ref<ApiAgentStatus | null>(null)
const auditEntries = ref<ApiAgentAuditEntry[]>([])
const activeTab = ref<GuideTab>('cli')
const notice = ref('')
const error = ref('')
const auditError = ref('')
const copiedKey = ref('')
let copiedTimer: number | undefined

const cliSnippet = [
  'mozhou open',
  'mozhou status --json',
  'mozhou note <链接> --style skill --vision --wait',
  'mozhou download <链接> --section 10:00-25:00',
  'mozhou transcribe <视频.mp4> --json',
  'mozhou rewrite <id> --style exam_sprint',
  'mozhou ask <id> "核心公式是什么"',
].join('\n')

const codexCliCommand = 'codex mcp add mozhou -- mozhou mcp --stdio'

const codexTomlSnippet = [
  '[mcp_servers.mozhou]',
  'command = "mozhou"',
  'args = ["mcp", "--stdio"]',
].join('\n')

const antigravityMcpJson = JSON.stringify(
  {
    mcpServers: {
      mozhou: {
        command: 'mozhou',
        args: ['mcp', '--stdio'],
      },
    },
  },
  null,
  2,
)

const statusItems = computed(() => {
  const s = status.value
  return [
    {
      key: 'cli',
      label: 'mozhou 全局命令',
      installed: Boolean(s?.cli_installed),
      path: s?.cli_path || '',
      fallback: '未检测到全局命令，点击右上角一键安装',
      icon: Terminal,
    },
    {
      key: 'agy',
      label: 'Antigravity 全局 Skill',
      installed: Boolean(s?.agy_skill_installed),
      path: s?.agy_skill_path || '',
      fallback: '尚未写入 ~/.agents/skills/mozhou-notes',
      icon: Sparkles,
    },
    {
      key: 'codex',
      label: 'Codex 全局 Skill',
      installed: Boolean(s?.codex_skill_installed),
      path: s?.codex_skill_path || '',
      fallback: '尚未写入 ~/.codex/skills/mozhou-notes',
      icon: FileCode2,
    },
  ]
})

const auditCountLabel = computed(() => {
  const shown = auditEntries.value.length
  const total = status.value?.audit_count ?? shown
  if (total > shown && shown > 0) return `最近 ${shown} / 共 ${total} 条`
  return `${Math.max(shown, total)} 条`
})

async function loadAll() {
  loading.value = true
  error.value = ''
  auditError.value = ''
  try {
    const [statusResult, auditResult] = await Promise.allSettled([
      api.getAgentStatus(),
      api.listAgentAudit(50),
    ])

    if (statusResult.status === 'fulfilled') {
      status.value = statusResult.value
    } else {
      error.value =
        statusResult.reason instanceof Error ? statusResult.reason.message : String(statusResult.reason)
    }

    if (auditResult.status === 'fulfilled') {
      auditEntries.value = Array.isArray(auditResult.value) ? auditResult.value : []
    } else {
      auditError.value =
        auditResult.reason instanceof Error ? auditResult.reason.message : String(auditResult.reason)
    }
  } finally {
    loading.value = false
  }
}

async function refreshAudit(silent = false) {
  if (!silent) auditLoading.value = true
  auditError.value = ''
  try {
    const [entries, nextStatus] = await Promise.all([
      api.listAgentAudit(50),
      api.getAgentStatus().catch(() => null),
    ])
    auditEntries.value = Array.isArray(entries) ? entries : []
    if (nextStatus) status.value = nextStatus
  } catch (cause) {
    auditError.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    if (!silent) auditLoading.value = false
  }
}

async function syncSkills() {
  if (syncing.value) return
  syncing.value = true
  notice.value = ''
  error.value = ''
  try {
    const updated = await api.syncAgentSkills()
    status.value = updated
    notice.value =
      updated.cli_installed && updated.agy_skill_installed && updated.codex_skill_installed
        ? '已完成同步安装与状态检测：mozhou 命令与 Antigravity / Codex 全局 Skill 均已就绪。'
        : '已执行同步检测，请检查下方各项安装路径与状态。'
    await refreshAudit(true)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    syncing.value = false
  }
}

async function copyText(key: string, text: string) {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.select()
    document.execCommand('copy')
    textarea.remove()
  }
  copiedKey.value = key
  if (copiedTimer) window.clearTimeout(copiedTimer)
  copiedTimer = window.setTimeout(() => {
    copiedKey.value = ''
  }, 1800)
}

function formatSourceLabel(source: string): string {
  const normalized = (source || '').trim().toUpperCase()
  if (normalized === 'CLI' || normalized === 'MCP' || normalized === 'UI') return normalized
  return normalized || 'AGENT'
}

function sourceBadgeClass(source: string): string {
  const normalized = (source || '').trim().toLowerCase()
  if (normalized === 'cli') return 'border-accent/30 bg-accent-soft text-accent'
  if (normalized === 'mcp') return 'border-warning/30 bg-warning/10 text-warning'
  return 'border-line bg-surface-2 text-muted'
}

function statusDotClass(entryStatus: string): string {
  const normalized = (entryStatus || '').trim().toLowerCase()
  if (normalized === 'ok' || normalized === 'done' || normalized === 'success') return 'bg-success'
  if (normalized === 'error' || normalized === 'failed') return 'bg-red-500'
  if (normalized === 'running') return 'bg-warning animate-pulse'
  return 'bg-faint'
}

function statusLabel(entryStatus: string): string {
  const normalized = (entryStatus || '').trim().toLowerCase()
  if (normalized === 'ok' || normalized === 'done' || normalized === 'success') return '成功'
  if (normalized === 'error' || normalized === 'failed') return '失败'
  if (normalized === 'running') return '进行中'
  return entryStatus || '未知'
}

function formatDuration(ms?: number): string {
  if (typeof ms !== 'number' || Number.isNaN(ms) || ms < 0) return '—'
  if (ms < 1000) return `${Math.round(ms)}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

function formatTime(raw?: string): string {
  if (!raw) return '—'
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return raw
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(date)
}

onMounted(() => {
  void loadAll()
})

onUnmounted(() => {
  if (copiedTimer) window.clearTimeout(copiedTimer)
})
</script>

<template>
  <section class="agent-settings space-y-6" aria-labelledby="agent-settings-heading">
    <!-- 顶部标题与同步按钮（对齐《帧笺 AI 助手设置界面-14.png》） -->
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div class="min-w-0 flex-1">
        <h2 id="agent-settings-heading" class="font-serif !text-[24px] font-bold text-ink">
          AI 助手
        </h2>
        <p class="mt-1 text-[13.5px] text-muted">
          接入墨舟笔记 Skill 后，在对话里发送视频链接。助手会先请你选风格，再下载、分析讲解和画面，写好后保存到笔记库。
        </p>
      </div>

      <div class="flex items-center gap-2">
        <button
          type="button"
          class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg bg-accent px-4 text-[13px] font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
          :disabled="syncing || loading"
          @click="syncSkills"
        >
          <LoaderCircle v-if="syncing" :size="14" class="animate-spin" />
          <RefreshCw v-else :size="14" />
          <span>{{ syncing ? '同步中…' : '同步安装' }}</span>
        </button>
        <button
          type="button"
          class="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-line bg-surface px-3.5 text-[13px] font-medium text-ink-2 hover:border-accent hover:text-accent disabled:opacity-50"
          :disabled="loading"
          @click="loadAll"
        >
          <span>重新检测</span>
        </button>
      </div>
    </div>

    <p
      v-if="notice"
      class="flex items-center gap-2 rounded-[10px] border border-accent/25 bg-accent-soft/75 px-3.5 py-2.5 text-[12px] text-accent"
      role="status"
    >
      <Check :size="14" class="shrink-0" />
      <span>{{ notice }}</span>
    </p>

    <p
      v-if="error"
      class="rounded-[10px] border border-red-200 bg-red-50/70 px-3.5 py-2.5 text-[12px] text-red-700"
      role="alert"
    >
      {{ error }}
      <button type="button" class="ml-1.5 font-medium underline" @click="loadAll">重试读取</button>
    </p>

    <!-- Card 1: 安装与连接状态 -->
    <div class="space-y-4 rounded-xl border border-line bg-surface p-4 sm:p-5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 class="text-[14.5px] font-semibold text-ink">安装与连接状态</h3>
          <p class="mt-0.5 text-[11.5px] text-muted">
            检测本机全局命令与 Antigravity / Codex 全局 Skill 是否处于可用状态。
          </p>
        </div>
        <span
          v-if="status?.backend_url"
          class="inline-flex max-w-full items-center gap-1.5 rounded-full border border-line bg-surface-2 px-2.5 py-1 font-mono text-[11px] text-muted"
        >
          <PlugZap :size="12" class="shrink-0 text-accent" />
          <span class="truncate">{{ status.backend_url }}</span>
        </span>
      </div>

      <p v-if="loading && !status" class="py-2 text-[12.5px] text-muted" role="status">
        正在检测本机 AI 助手组件状态…
      </p>

      <div v-else class="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-[minmax(0,1fr)_270px]">
        <div class="divide-y divide-line-soft overflow-hidden rounded-xl border border-line bg-paper">
          <div
            v-for="item in statusItems"
            :key="item.key"
            class="flex items-center justify-between gap-3 px-4 py-3.5"
            :title="item.path || item.fallback"
          >
            <div class="flex min-w-0 items-center gap-2.5">
              <component :is="item.icon" :size="16" class="shrink-0 text-ink-2" />
              <span class="truncate text-[14px] font-semibold text-ink">{{ item.label }}</span>
            </div>
            <span
              class="inline-flex shrink-0 items-center gap-1 text-[13px] font-semibold"
              :class="item.installed ? 'text-success' : 'text-warning'"
            >
              <CheckCircle2 v-if="item.installed" :size="15" />
              <AlertCircle v-else :size="15" />
              {{ item.installed ? '已就绪' : '未安装' }}
            </span>
          </div>
        </div>

        <div class="overflow-hidden rounded-xl border border-line bg-[#1D1B18] max-lg:hidden">
          <img
            src="/brand/agent-filmreel.jpg"
            alt=""
            aria-hidden="true"
            class="h-full w-full object-cover"
          />
        </div>
      </div>

      <!-- 紧凑安全边界说明 -->
      <div
        class="flex items-start gap-2.5 rounded-[10px] border border-accent/20 bg-accent-soft/50 px-3.5 py-2.5 text-[12px] leading-6 text-ink-2"
      >
        <ShieldCheck :size="16" class="mt-0.5 shrink-0 text-accent" />
        <p class="min-w-0 flex-1">
          随链接写明风格和分组即可直接处理，例如“用墨舟课程笔记整理这节课，放进机器学习”。助手会返回笔记链接。
          笔记工具不提供删除笔记或清空缓存的操作，也不会回显 API Key 和 Cookie。
        </p>
      </div>
    </div>

    <!-- Card 2: 接入与常用指令 -->
    <div class="space-y-4 rounded-xl border border-line bg-surface p-4 sm:p-5">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="min-w-0">
          <h3 class="zj-section-bar-title !text-[18px]">接入与常用指令</h3>
          <p class="mt-1 text-[12px] text-muted">
            下方是命令行和 MCP 的接入示例。使用已接入的对话助手时，无需手动执行命令。
          </p>
        </div>

        <div
          class="inline-flex shrink-0 items-center rounded-[10px] border border-line bg-surface-2 p-1"
          role="tablist"
          aria-label="接入方式切换"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'cli'"
            class="rounded-[7px] border px-3 py-1.5 text-[12px] font-medium transition-colors"
            :class="
              activeTab === 'cli'
                ? 'border-accent/35 bg-accent-soft text-accent'
                : 'border-transparent text-muted hover:text-ink'
            "
            @click="activeTab = 'cli'"
          >
            CLI 常用命令
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'mcp'"
            class="rounded-[7px] border px-3 py-1.5 text-[12px] font-medium transition-colors"
            :class="
              activeTab === 'mcp'
                ? 'border-accent/35 bg-accent-soft text-accent'
                : 'border-transparent text-muted hover:text-ink'
            "
            @click="activeTab = 'mcp'"
          >
            MCP 配置
          </button>
        </div>
      </div>

      <!-- Tab 1: CLI 常用命令 -->
      <div v-if="activeTab === 'cli'" role="tabpanel" class="space-y-2.5">
        <div class="agent-code-card overflow-hidden rounded-[10px] border border-line bg-paper">
          <div
            class="flex items-center justify-between gap-2 border-b border-line-soft bg-surface-2/75 px-3.5 py-2"
          >
            <span class="font-mono text-[11px] font-medium text-muted">mozhou · CLI 常用指令</span>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[11px] font-medium text-muted hover:border-accent/45 hover:text-ink"
              @click="copyText('cli-commands', cliSnippet)"
            >
              <Check v-if="copiedKey === 'cli-commands'" :size="12" class="text-success" />
              <Copy v-else :size="12" />
              {{ copiedKey === 'cli-commands' ? '已复制' : '复制' }}
            </button>
          </div>
          <pre
            class="m-0 overflow-x-auto bg-[#0D1E18] px-4 py-3.5 font-mono text-[12.5px] leading-[1.8] text-[#E6F4EE]"
          ><code>{{ cliSnippet }}</code></pre>
        </div>
      </div>

      <!-- Tab 2: MCP 配置 -->
      <div v-else role="tabpanel" class="space-y-3.5">
        <!-- Codex 接入 -->
        <div class="space-y-2.5">
          <div class="flex items-center justify-between gap-2">
            <h4 class="text-[12.5px] font-semibold text-ink">Codex（CLI 快捷添加 / config.toml）</h4>
          </div>

          <div class="agent-code-card overflow-hidden rounded-[10px] border border-line bg-paper">
            <div
              class="flex items-center justify-between gap-2 border-b border-line-soft bg-surface-2/75 px-3.5 py-2"
            >
              <span class="font-mono text-[11px] font-medium text-muted">Codex CLI 注册命令</span>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[11px] font-medium text-muted hover:border-accent/45 hover:text-ink"
                @click="copyText('codex-cli', codexCliCommand)"
              >
                <Check v-if="copiedKey === 'codex-cli'" :size="12" class="text-success" />
                <Copy v-else :size="12" />
                {{ copiedKey === 'codex-cli' ? '已复制' : '复制' }}
              </button>
            </div>
            <pre
              class="m-0 overflow-x-auto px-3.5 py-2.5 font-mono text-[12px] leading-[1.7] text-ink"
            ><code>{{ codexCliCommand }}</code></pre>
          </div>

          <div class="agent-code-card overflow-hidden rounded-[10px] border border-line bg-paper">
            <div
              class="flex items-center justify-between gap-2 border-b border-line-soft bg-surface-2/75 px-3.5 py-2"
            >
              <span class="font-mono text-[11px] font-medium text-muted">~/.codex/config.toml</span>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[11px] font-medium text-muted hover:border-accent/45 hover:text-ink"
                @click="copyText('codex-toml', codexTomlSnippet)"
              >
                <Check v-if="copiedKey === 'codex-toml'" :size="12" class="text-success" />
                <Copy v-else :size="12" />
                {{ copiedKey === 'codex-toml' ? '已复制' : '复制' }}
              </button>
            </div>
            <pre
              class="m-0 overflow-x-auto px-3.5 py-2.5 font-mono text-[12px] leading-[1.7] text-ink"
            ><code>{{ codexTomlSnippet }}</code></pre>
          </div>
        </div>

        <!-- Antigravity / MCP JSON -->
        <div class="space-y-2">
          <h4 class="text-[12.5px] font-semibold text-ink">Antigravity / 通用 MCP JSON</h4>
          <div class="agent-code-card overflow-hidden rounded-[10px] border border-line bg-paper">
            <div
              class="flex items-center justify-between gap-2 border-b border-line-soft bg-surface-2/75 px-3.5 py-2"
            >
              <span class="font-mono text-[11px] font-medium text-muted">mcp_config.json</span>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-md border border-line bg-surface px-2.5 py-1 text-[11px] font-medium text-muted hover:border-accent/45 hover:text-ink"
                @click="copyText('agy-json', antigravityMcpJson)"
              >
                <Check v-if="copiedKey === 'agy-json'" :size="12" class="text-success" />
                <Copy v-else :size="12" />
                {{ copiedKey === 'agy-json' ? '已复制' : '复制' }}
              </button>
            </div>
            <pre
              class="m-0 overflow-x-auto px-3.5 py-2.5 font-mono text-[12px] leading-[1.7] text-ink"
            ><code>{{ antigravityMcpJson }}</code></pre>
          </div>
        </div>
      </div>
    </div>

    <!-- Card 3: 最近由 AI 助手执行的操作记录 -->
    <div class="space-y-3.5 rounded-xl border border-line bg-surface p-4 sm:p-5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <h3 class="text-[14.5px] font-semibold text-ink">最近由 AI 助手执行的操作记录</h3>
          <span
            class="rounded-full border border-line bg-surface-2 px-2.5 py-0.5 text-[11px] font-medium text-muted"
          >
            {{ auditCountLabel }}
          </span>
        </div>

        <button
          type="button"
          class="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-[8px] border border-line bg-paper px-3 text-[12px] font-medium text-muted hover:border-accent/40 hover:text-ink disabled:opacity-50"
          :disabled="auditLoading || loading"
          @click="refreshAudit()"
        >
          <RefreshCw :size="12" :class="auditLoading ? 'animate-spin' : ''" />
          {{ auditLoading ? '刷新中…' : '刷新' }}
        </button>
      </div>

      <p
        v-if="auditError"
        class="rounded-[10px] border border-red-200 bg-red-50/70 px-3 py-2 text-[12px] text-red-700"
        role="alert"
      >
        {{ auditError }}
        <button type="button" class="ml-1.5 font-medium underline" @click="refreshAudit()">重试</button>
      </p>

      <p v-if="loading && !auditEntries.length" class="py-3 text-[12px] text-muted" role="status">
        正在加载操作记录…
      </p>

      <div
        v-else-if="!auditEntries.length"
        class="rounded-xl border border-dashed border-line bg-paper/75 px-5 py-7 text-center"
      >
        <p class="text-[12.5px] leading-6 text-muted">
          还没有 AI 助手操作记录。在 Antigravity 或 Codex 中调用 mozhou 后，这里会实时记录每一步操作。
        </p>
      </div>

      <ul
        v-else
        class="divide-y divide-line-soft overflow-hidden rounded-xl border border-line bg-paper"
      >
        <li
          v-for="entry in auditEntries"
          :key="entry.id || `${entry.time}-${entry.action}-${entry.target}`"
          class="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3.5 py-2.5 text-[12px] transition-colors hover:bg-surface-2/60"
        >
          <span
            class="h-2 w-2 shrink-0 rounded-full"
            :class="statusDotClass(entry.status)"
            :title="statusLabel(entry.status)"
            :aria-label="`状态：${statusLabel(entry.status)}`"
          />

          <span
            class="inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 font-mono text-[10.5px] font-semibold tracking-wide"
            :class="sourceBadgeClass(entry.source)"
          >
            {{ formatSourceLabel(entry.source) }}
          </span>

          <span class="shrink-0 font-mono text-[12px] font-medium text-ink">
            {{ entry.action }}
          </span>

          <div class="min-w-0 flex-1 basis-[180px] text-[12px] leading-5 text-muted">
            <span v-if="entry.target" class="mr-1.5 break-all font-mono text-[11.5px] text-ink-2">
              {{ entry.target }}
            </span>
            <span v-if="entry.summary" class="break-words text-muted">
              {{ entry.summary }}
            </span>
            <span v-if="!entry.target && !entry.summary" class="text-faint">—</span>
          </div>

          <div class="ml-auto flex shrink-0 items-center gap-3 font-mono text-[11px] tabular-nums text-muted">
            <span class="rounded bg-surface-2 px-1.5 py-0.5 text-ink-2">
              {{ formatDuration(entry.duration_ms) }}
            </span>
            <span class="text-faint">{{ formatTime(entry.time) }}</span>
          </div>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.agent-settings h3,
.agent-settings h4 {
  font-family: var(--font-sans);
}

.agent-inline-code {
  font-family: 'JetBrains Mono', 'SF Mono', Consolas, monospace;
  font-size: 0.9em;
  border-radius: 5px;
  border: 1px solid var(--color-line);
  background: var(--color-surface-2);
  padding: 1px 5px;
  color: var(--color-ink);
}
</style>
