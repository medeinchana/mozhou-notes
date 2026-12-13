<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import {
  AlertCircle,
  BookOpen,
  Check,
  CheckCircle2,
  ExternalLink,
  FolderOpen,
  HardDrive,
  Image as ImageIcon,
  LoaderCircle,
  RefreshCw,
  Sparkles,
} from 'lucide-vue-next'
import { api, type ApiObsidianConfig, type ApiObsidianDetectedVault } from '@/services/api'

interface ExtendedDesktopBridge {
  isDesktop?: boolean
  pickDirectory?: (defaultPath?: string) => Promise<string | null>
  openPath?: (targetPath: string) => Promise<boolean>
  openExternal?: (targetUrl: string) => Promise<boolean>
}

const desktopBridge =
  typeof window !== 'undefined'
    ? ((window as unknown as { MozhouDesktop?: ExtendedDesktopBridge }).MozhouDesktop ?? undefined)
    : undefined

const loading = ref(true)
const saving = ref(false)
const error = ref('')
const message = ref('')
const config = ref<ApiObsidianConfig | null>(null)

const form = reactive({
  vault_path: '',
  subfolder: '墨舟笔记',
  group_as_folder: true,
  assets_dir: 'assets',
  link_style: 'markdown' as 'markdown' | 'wikilink',
  include_frontmatter: true,
  include_transcript: false,
  overwrite_mode: 'overwrite' as 'overwrite' | 'rename',
  auto_open: true,
})

function syncFormFromConfig(data: ApiObsidianConfig) {
  form.vault_path = data.vault_path || ''
  form.subfolder = data.subfolder ?? '墨舟笔记'
  form.group_as_folder = data.group_as_folder ?? true
  form.assets_dir = data.assets_dir || 'assets'
  form.link_style = data.link_style || 'markdown'
  form.include_frontmatter = data.include_frontmatter ?? true
  form.include_transcript = data.include_transcript ?? false
  form.overwrite_mode = data.overwrite_mode || 'overwrite'
  form.auto_open = data.auto_open ?? true
}

const detectedVaults = computed<ApiObsidianDetectedVault[]>(() => config.value?.detected_vaults ?? [])

const pathPreview = computed(() => {
  const sep = form.vault_path.includes('\\') ? '\\' : '/'
  const root = (form.vault_path || 'F:\\obsidian\\学习仓库').replace(/[\\/]+$/, '')
  const parts = [root]
  const cleanSub = form.subfolder.trim().replace(/^[\\/]+|[\\/]+$/g, '')
  if (cleanSub) parts.push(cleanSub.replace(/[\\/]+/g, sep))
  if (form.group_as_folder) parts.push('专题文件夹')
  parts.push('视频学习笔记.md')
  return parts.join(sep)
})

const assetPreview = computed(() => {
  const cleanAssets = (form.assets_dir.trim() || 'assets').replace(/^[\\/]+|[\\/]+$/g, '')
  if (form.link_style === 'wikilink') {
    const prefix = [
      form.subfolder.trim().replace(/^[\\/]+|[\\/]+$/g, ''),
      form.group_as_folder ? '专题文件夹' : '',
      cleanAssets,
      '493205a4',
      'frame_01.jpg',
    ]
      .filter(Boolean)
      .join('/')
    return `![[${prefix}|02:14 关键画面图注]]`
  }
  return `![02:14 关键画面图注](${cleanAssets}/493205a4/frame_01.jpg)`
})

async function loadConfig() {
  loading.value = true
  error.value = ''
  try {
    const data = await api.getObsidianConfig()
    config.value = data
    syncFormFromConfig(data)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    loading.value = false
  }
}

async function saveConfig(customMsg?: string) {
  if (saving.value) return
  saving.value = true
  error.value = ''
  message.value = ''
  try {
    const updated = await api.updateObsidianConfig({
      vault_path: form.vault_path.trim(),
      subfolder: form.subfolder.trim(),
      group_as_folder: form.group_as_folder,
      assets_dir: form.assets_dir.trim() || 'assets',
      link_style: form.link_style,
      include_frontmatter: form.include_frontmatter,
      include_transcript: form.include_transcript,
      overwrite_mode: form.overwrite_mode,
      auto_open: form.auto_open,
    })
    config.value = updated
    syncFormFromConfig(updated)
    message.value = customMsg || `已保存 Obsidian 仓库配置（当前仓库：${updated.vault_name || '未选择'}）。`
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause)
  } finally {
    saving.value = false
  }
}

async function selectDetectedVault(vault: ApiObsidianDetectedVault) {
  if (!vault.exists) {
    error.value = `该仓库路径不存在：${vault.path}`
    return
  }
  form.vault_path = vault.path
  await saveConfig(`已绑定 Obsidian 仓库「${vault.name}」，现在可在任意笔记页一键导入。`)
}

async function browseVaultFolder() {
  if (!desktopBridge?.pickDirectory) return
  const picked = await desktopBridge.pickDirectory(form.vault_path || undefined)
  if (!picked) return
  form.vault_path = picked
  await saveConfig('已选择并保存新的 Obsidian 仓库目录。')
}

async function openVaultInExplorer() {
  if (!desktopBridge?.openPath || !form.vault_path) return
  await desktopBridge.openPath(form.vault_path)
}

onMounted(() => {
  void loadConfig()
})
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <div class="flex items-center gap-2.5">
          <h2 class="font-serif !text-[24px] font-bold text-ink">Obsidian 直连导入</h2>
          <span
            v-if="config?.vault_ready"
            class="inline-flex items-center gap-1 rounded-full bg-[#14533C]/10 px-2.5 py-0.5 text-[11.5px] font-semibold text-[#14533C] dark:bg-emerald-500/15 dark:text-emerald-300"
          >
            <CheckCircle2 :size="12" /> 已就绪 · {{ config.vault_name }}
          </span>
        </div>
        <p class="mt-1 max-w-[650px] text-[13px] leading-relaxed text-muted">
          将视频图文笔记、高清关键帧配图与 YAML 文档属性一键直接写入本机 Obsidian 仓库，无需手动复制粘贴或搬运图片。
        </p>
      </div>

      <button
        type="button"
        class="inline-flex h-9 items-center gap-1.5 rounded-lg border border-line bg-surface px-3 text-[12.5px] font-medium text-ink-2 transition-colors hover:border-accent hover:text-accent"
        :disabled="loading || saving"
        @click="loadConfig"
      >
        <RefreshCw :size="13.5" :class="{ 'animate-spin': loading }" />
        <span>重新扫描本机仓库</span>
      </button>
    </div>

    <div v-if="loading && !config" class="flex items-center gap-2 rounded-xl border border-line bg-paper/70 p-6 text-sm text-muted">
      <LoaderCircle :size="16" class="animate-spin text-accent" />
      <span>正在扫描本机已安装的 Obsidian 仓库…</span>
    </div>

    <template v-else>
      <div
        v-if="error"
        role="alert"
        class="flex items-start gap-2 rounded-xl border border-red-300/70 bg-red-50/80 px-4 py-3 text-xs text-red-700 dark:border-red-900/60 dark:bg-red-950/35 dark:text-red-300"
      >
        <AlertCircle :size="15" class="mt-0.5 shrink-0" />
        <span>{{ error }}</span>
      </div>

      <div
        v-if="message"
        role="status"
        class="flex items-center gap-2 rounded-xl border border-[#14533C]/25 bg-[#14533C]/8 px-4 py-2.5 text-xs font-medium text-[#14533C] dark:border-emerald-500/30 dark:bg-emerald-950/30 dark:text-emerald-300"
      >
        <Check :size="14" class="shrink-0" />
        <span>{{ message }}</span>
      </div>

      <!-- 1. 目标仓库选择与自动识别 -->
      <section class="space-y-4 rounded-2xl border border-line bg-paper/75 p-5">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <HardDrive :size="17" class="text-accent" />
            <h3 class="font-serif text-[16px] font-bold text-ink">目标 Obsidian 仓库（Vault）</h3>
          </div>
          <span v-if="config?.auto_detected" class="text-[11.5px] font-medium text-accent">
            已自动识别本机当前打开的 Obsidian 仓库
          </span>
        </div>

        <!-- 自动发现的本机仓库列表 -->
        <div v-if="detectedVaults.length" class="space-y-2">
          <p class="text-[12px] font-medium text-muted">检测到的本机 Obsidian 仓库（点击即可绑定）：</p>
          <div class="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            <button
              v-for="vault in detectedVaults"
              :key="vault.id"
              type="button"
              :disabled="!vault.exists || saving"
              class="flex items-start justify-between gap-3 rounded-xl border p-3.5 text-left transition-all disabled:opacity-50"
              :class="
                form.vault_path.toLowerCase() === vault.path.toLowerCase()
                  ? 'border-accent bg-accent-soft/45 shadow-2xs'
                  : 'border-line bg-surface hover:border-accent/55'
              "
              @click="selectDetectedVault(vault)"
            >
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="font-serif text-[14px] font-bold text-ink">{{ vault.name }}</span>
                  <span
                    v-if="vault.open"
                    class="rounded-md bg-[#14533C]/12 px-1.5 py-0.5 text-[10.5px] font-semibold text-[#14533C] dark:bg-emerald-500/20 dark:text-emerald-300"
                  >
                    当前打开
                  </span>
                  <span
                    v-if="!vault.exists"
                    class="rounded-md bg-red-100 px-1.5 py-0.5 text-[10.5px] text-red-700"
                  >
                    路径失效
                  </span>
                </div>
                <p class="mt-1 truncate font-mono text-[11.5px] text-muted" :title="vault.path">
                  {{ vault.path }}
                </p>
              </div>
              <span
                v-if="form.vault_path.toLowerCase() === vault.path.toLowerCase()"
                class="mt-0.5 grid size-5 shrink-0 place-items-center rounded-full bg-accent text-white"
              >
                <Check :size="12" />
              </span>
            </button>
          </div>
        </div>

        <!-- 手动填写或桌面端浏览文件夹 -->
        <div class="space-y-2 pt-1">
          <label class="block text-[12.5px] font-medium text-ink-2" for="obsidian-vault-path">
            仓库本地文件夹绝对路径
          </label>
          <div class="flex flex-wrap items-center gap-2">
            <input
              id="obsidian-vault-path"
              v-model="form.vault_path"
              type="text"
              spellcheck="false"
              placeholder="例如：F:\obsidian\学习仓库"
              class="h-10 min-w-[240px] flex-1 rounded-xl border border-line bg-surface px-3.5 font-mono text-[12.5px] text-ink outline-none focus:border-accent"
            />
            <button
              v-if="desktopBridge?.pickDirectory"
              type="button"
              class="inline-flex h-10 items-center gap-1.5 rounded-xl border border-line bg-surface px-3.5 text-[12.5px] font-medium text-ink-2 hover:border-accent hover:text-accent"
              @click="browseVaultFolder"
            >
              <FolderOpen :size="14.5" />
              <span>浏览选择…</span>
            </button>
            <button
              v-if="desktopBridge?.openPath && form.vault_path"
              type="button"
              class="inline-flex h-10 items-center gap-1.5 rounded-xl border border-line bg-surface px-3.5 text-[12.5px] font-medium text-ink-2 hover:border-accent hover:text-accent"
              @click="openVaultInExplorer"
            >
              <ExternalLink :size="14" />
              <span>打开目录</span>
            </button>
          </div>
          <p v-if="config?.vault_error" class="text-xs text-red-600">
            {{ config.vault_error }}
          </p>
        </div>
      </section>

      <!-- 2. 目录层级与图文格式偏好 -->
      <section class="space-y-5 rounded-2xl border border-line bg-paper/75 p-5">
        <div class="flex items-center gap-2">
          <BookOpen :size="17" class="text-accent" />
          <h3 class="font-serif text-[16px] font-bold text-ink">目录结构与图文附件规则</h3>
        </div>

        <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <div class="space-y-1.5">
            <label class="block text-[12.5px] font-medium text-ink-2" for="obsidian-subfolder">
              仓库内归档子目录（留空则直接放入仓库根目录）
            </label>
            <input
              id="obsidian-subfolder"
              v-model="form.subfolder"
              type="text"
              placeholder="例如：墨舟笔记 或 视频课程/2026"
              class="h-9 w-full rounded-lg border border-line bg-surface px-3 text-[13px] text-ink outline-none focus:border-accent"
            />
          </div>

          <div class="space-y-1.5">
            <label class="block text-[12.5px] font-medium text-ink-2" for="obsidian-assets-dir">
              关键帧配图附件夹名称
            </label>
            <input
              id="obsidian-assets-dir"
              v-model="form.assets_dir"
              type="text"
              placeholder="默认：assets"
              class="h-9 w-full rounded-lg border border-line bg-surface px-3 font-mono text-[13px] text-ink outline-none focus:border-accent"
            />
          </div>
        </div>

        <!-- 实时落盘路径与配图语法预览 -->
        <div class="rounded-xl border border-line-soft bg-surface/90 p-3.5 text-xs space-y-1.5">
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-medium text-muted">落盘路径预览：</span>
            <code class="rounded bg-paper px-2 py-0.5 font-mono text-[11.5px] text-ink">{{ pathPreview }}</code>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-medium text-muted">配图语法预览：</span>
            <code class="rounded bg-paper px-2 py-0.5 font-mono text-[11.5px] text-accent">{{ assetPreview }}</code>
          </div>
        </div>

        <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <!-- 图片链接语法 -->
          <div class="rounded-xl border border-line bg-surface p-3.5 space-y-2">
            <div class="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <ImageIcon :size="14" class="text-accent" />
              <span>关键帧配图引用格式</span>
            </div>
            <div class="flex gap-2">
              <button
                type="button"
                class="flex-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors"
                :class="
                  form.link_style === 'markdown'
                    ? 'border-accent bg-accent-soft text-accent'
                    : 'border-line text-ink-2 hover:bg-surface-2'
                "
                @click="form.link_style = 'markdown'"
              >
                标准 Markdown（推荐）
              </button>
              <button
                type="button"
                class="flex-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors"
                :class="
                  form.link_style === 'wikilink'
                    ? 'border-accent bg-accent-soft text-accent'
                    : 'border-line text-ink-2 hover:bg-surface-2'
                "
                @click="form.link_style = 'wikilink'"
              >
                Obsidian 双链 ![[...]]
              </button>
            </div>
          </div>

          <!-- 同名笔记策略 -->
          <div class="rounded-xl border border-line bg-surface p-3.5 space-y-2">
            <div class="flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <Sparkles :size="14" class="text-accent" />
              <span>重复导入同名笔记时</span>
            </div>
            <div class="flex gap-2">
              <button
                type="button"
                class="flex-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors"
                :class="
                  form.overwrite_mode === 'overwrite'
                    ? 'border-accent bg-accent-soft text-accent'
                    : 'border-line text-ink-2 hover:bg-surface-2'
                "
                @click="form.overwrite_mode = 'overwrite'"
              >
                覆盖更新同源笔记
              </button>
              <button
                type="button"
                class="flex-1 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors"
                :class="
                  form.overwrite_mode === 'rename'
                    ? 'border-accent bg-accent-soft text-accent'
                    : 'border-line text-ink-2 hover:bg-surface-2'
                "
                @click="form.overwrite_mode = 'rename'"
              >
                保留旧版新建副本
              </button>
            </div>
          </div>
        </div>

        <!-- 勾选项 -->
        <div class="grid grid-cols-1 gap-2.5 pt-1 sm:grid-cols-2">
          <label class="flex cursor-pointer items-start gap-2.5 rounded-xl border border-line bg-surface px-3.5 py-3">
            <input v-model="form.group_as_folder" type="checkbox" class="mt-0.5 accent-[var(--color-accent)]" />
            <span class="text-xs leading-relaxed">
              <strong class="block text-[13px] text-ink">按墨舟专题自动建立子文件夹</strong>
              <span class="text-muted">将「专题书架」中的文件夹结构同步映射进 Obsidian。</span>
            </span>
          </label>

          <label class="flex cursor-pointer items-start gap-2.5 rounded-xl border border-line bg-surface px-3.5 py-3">
            <input v-model="form.include_frontmatter" type="checkbox" class="mt-0.5 accent-[var(--color-accent)]" />
            <span class="text-xs leading-relaxed">
              <strong class="block text-[13px] text-ink">写入 Obsidian 文档属性（YAML Properties）</strong>
              <span class="text-muted">顶部自动附带原视频链接、UP 主、平台、时长与标签。</span>
            </span>
          </label>

          <label class="flex cursor-pointer items-start gap-2.5 rounded-xl border border-line bg-surface px-3.5 py-3">
            <input v-model="form.auto_open" type="checkbox" class="mt-0.5 accent-[var(--color-accent)]" />
            <span class="text-xs leading-relaxed">
              <strong class="block text-[13px] text-ink">单篇导入后自动唤起 Obsidian 打开笔记</strong>
              <span class="text-muted">导入完成即通过 <code class="font-mono">obsidian://open</code> 定位到该篇笔记。</span>
            </span>
          </label>

          <label class="flex cursor-pointer items-start gap-2.5 rounded-xl border border-line bg-surface px-3.5 py-3">
            <input v-model="form.include_transcript" type="checkbox" class="mt-0.5 accent-[var(--color-accent)]" />
            <span class="text-xs leading-relaxed">
              <strong class="block text-[13px] text-ink">文末附带折叠版原始时间戳逐字稿</strong>
              <span class="text-muted">以 Obsidian <code class="font-mono">[!quote]-</code> 折叠块收纳原话时间轴。</span>
            </span>
          </label>
        </div>

        <div class="flex items-center justify-end pt-2">
          <button
            type="button"
            :disabled="saving"
            class="inline-flex h-10 items-center gap-2 rounded-xl bg-accent px-5 text-[13.5px] font-semibold text-white shadow-xs transition-colors hover:bg-accent-hover disabled:opacity-50"
            @click="saveConfig()"
          >
            <LoaderCircle v-if="saving" :size="15" class="animate-spin" />
            <Check v-else :size="15" />
            <span>{{ saving ? '正在保存…' : '保存 Obsidian 设置' }}</span>
          </button>
        </div>
      </section>
    </template>
  </div>
</template>
