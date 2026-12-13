import { api, type ApiModel, type ApiProvider } from '@/services/api'

export interface ResolvedModelConfig {
  provider: ApiProvider
  modelName: string
}

export interface ModelOptionItem {
  value: string
  providerId: string
  providerName: string
  connection?: 'CLI' | 'API'
  modelName: string
  label: string
}

export interface ModelOptionGroup {
  provider: ApiProvider
  models: ModelOptionItem[]
}

const SELECTED_MODEL_STORAGE_KEY = 'shizhi-selected-model'
const CLI_AGENT_PROVIDER_IDS = new Set(['agy', 'codex'])

function modelNameOf(item: ApiModel): string {
  return String(item.model_name ?? item.id ?? '').trim()
}

export function isCliAgentProvider(provider: ApiProvider): boolean {
  const id = (provider.id || '').trim().toLowerCase()
  const baseUrl = (provider.base_url || '').trim().toLowerCase()
  return provider.type === 'cli-agent' || baseUrl.startsWith('cli://') || CLI_AGENT_PROVIDER_IDS.has(id)
}

export function isKeylessProvider(provider: ApiProvider): boolean {
  const id = (provider.id || '').trim().toLowerCase()
  const name = (provider.name || '').trim().toLowerCase()
  return isCliAgentProvider(provider) || id === 'ollama' || name === 'ollama'
}

export function isProviderUsable(provider: ApiProvider): boolean {
  if (!provider.enabled) return false
  if (isCliAgentProvider(provider)) return provider.cli_available !== false
  return Boolean(provider.api_key) || isKeylessProvider(provider)
}

export function formatModelSelectionKey(providerId: string, modelName: string): string {
  return `${providerId}::${modelName}`
}

export function parseModelSelectionKey(key: string): { providerId: string; modelName: string } | null {
  const separatorIndex = key.indexOf('::')
  if (separatorIndex <= 0) return null
  const providerId = key.slice(0, separatorIndex).trim()
  const modelName = key.slice(separatorIndex + 2).trim()
  if (!providerId || !modelName) return null
  return { providerId, modelName }
}

export function formatModelDisplayLabel(_providerId: string, modelName: string): string {
  if (/^(agy|codex)-default$/i.test(modelName.trim())) return '默认模型'
  return modelName
}

function readableModelName(name: string) {
  const family: Record<string, string> = { deepseek: 'DeepSeek', gemini: 'Gemini', claude: 'Claude', gpt: 'GPT' }
  const [brand, ...parts] = name.split('-')
  if (!Object.hasOwn(family, brand) || !parts.length) return name
  const suffix = parts.join(' ').replace(/^(sonnet|opus|haiku) (\d+) (\d+)\b/, '$1 $2.$3')
    .replace(/\b[a-z]/g, c => c.toUpperCase())
  return family[brand] + (brand === 'gpt' ? '-' : ' ') + suffix
}

// 首页只显示具体模型，保留原始提供商和模型 ID 用于提交。
export function namedModelGroups(groups: ModelOptionGroup[]): ModelOptionGroup[] {
  return groups.map(({ provider, models }) => {
    const cli = isCliAgentProvider(provider)
    const providerName = cli ? provider.name.replace(/\s+(?:CLI|\(AGY\))$/i, '') : provider.name
    return {
      provider,
      models: models
        .filter(item => !cli || !/^(?:(?:agy|codex)-)?default$/i.test(item.modelName))
        .map((item): ModelOptionItem => ({
          ...item, providerName, connection: cli ? 'CLI' : 'API', label: readableModelName(item.modelName),
        })),
    }
  }).filter(group => group.models.length > 0)
}

export function getSavedModelChoice(): string {
  try {
    return localStorage.getItem(SELECTED_MODEL_STORAGE_KEY) || ''
  } catch {
    return ''
  }
}

export function saveModelChoice(key: string): void {
  try {
    const trimmed = key.trim()
    if (trimmed) {
      localStorage.setItem(SELECTED_MODEL_STORAGE_KEY, trimmed)
    } else {
      localStorage.removeItem(SELECTED_MODEL_STORAGE_KEY)
    }
  } catch {
    // 忽略存储空间受限或隐私模式错误
  }
}

function compareProviders(a: ApiProvider, b: ApiProvider): number {
  const aCli = isCliAgentProvider(a) ? 0 : 1
  const bCli = isCliAgentProvider(b) ? 0 : 1
  if (aCli !== bCli) return aCli - bCli
  if (aCli === 0) {
    const cliOrder = (p: ApiProvider) => {
      const id = (p.id || '').toLowerCase()
      if (id === 'agy') return 0
      if (id === 'codex') return 1
      return 2
    }
    const orderDiff = cliOrder(a) - cliOrder(b)
    if (orderDiff !== 0) return orderDiff
  }
  return a.name.localeCompare(b.name, 'zh-CN')
}

export async function loadUsableModelGroups(): Promise<ModelOptionGroup[]> {
  const providers = await api.listProviders()
  const usableProviders = providers.filter(isProviderUsable).sort(compareProviders)
  if (!usableProviders.length) return []

  const groups = await Promise.all(
    usableProviders.map(async provider => {
      let rawModels = await api.listEnabledModels(provider.id).catch(() => [] as ApiModel[])
      if (!rawModels.length) {
        const upstream = await api.listModels(provider.id).catch(() => ({ models: [] as ApiModel[] }))
        rawModels = upstream.models ?? []
      }
      const seen = new Set<string>()
      const models: ModelOptionItem[] = []
      for (const item of rawModels) {
        const modelName = modelNameOf(item)
        if (!modelName || seen.has(modelName)) continue
        seen.add(modelName)
        models.push({
          value: formatModelSelectionKey(provider.id, modelName),
          providerId: provider.id,
          providerName: provider.name,
          modelName,
          label: formatModelDisplayLabel(provider.id, modelName),
        })
      }
      return { provider, models }
    }),
  )

  return groups.filter(group => group.models.length > 0)
}

export function pickDefaultModelFromGroups(
  groups: ModelOptionGroup[],
  preferredKey = getSavedModelChoice(),
): ModelOptionItem | null {
  const allItems = groups.flatMap(group => group.models)
  if (!allItems.length) return null

  if (preferredKey) {
    const savedMatch = allItems.find(item => item.value === preferredKey)
    if (savedMatch) return savedMatch
    const oldChoice = parseModelSelectionKey(preferredKey)
    if (oldChoice && /^(agy|codex)-default$/i.test(oldChoice.modelName)) {
      const sameProvider = allItems.find(item => item.providerId === oldChoice.providerId)
      if (sameProvider) return sameProvider
    }
  }

  return (
    allItems.find(item => item.modelName.toLowerCase() === 'deepseek-v4.1-flash') ??
    allItems.find(item => item.modelName.toLowerCase() === 'cn:glm-5.3-flash') ??
    allItems[0]
  )
}

export async function resolveDefaultModel(
  preloadedGroups?: ModelOptionGroup[],
): Promise<ResolvedModelConfig | null> {
  const groups = preloadedGroups ?? (await loadUsableModelGroups())
  if (!groups.length) return null

  const picked = pickDefaultModelFromGroups(groups, getSavedModelChoice())
  if (!picked) return null

  const matchedGroup = groups.find(group => group.provider.id === picked.providerId)
  if (!matchedGroup) return null

  return {
    provider: matchedGroup.provider,
    modelName: picked.modelName,
  }
}
