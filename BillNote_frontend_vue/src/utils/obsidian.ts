/**
 * 安全唤起本机 Obsidian 客户端打开指定笔记（`obsidian://open?...` 或 `obsidian://new?...`）。
 * 在 Windows 桌面端优先通过预加载桥接调用系统外部协议，在浏览器端使用隐藏锚点触发协议跳转，
 * 避免修改 `window.location` 干扰当前 Vue Hash Router 阅读状态。
 */
export async function openObsidianUri(uri: string): Promise<void> {
  const cleaned = String(uri || '').trim()
  if (!cleaned.startsWith('obsidian://')) return

  const desktop = (window as Window & {
    MozhouDesktop?: { openExternal?: (targetUrl: string) => Promise<boolean> }
  }).MozhouDesktop

  if (desktop?.openExternal) {
    await desktop.openExternal(cleaned)
    return
  }

  // 当嵌入在 DeepSeek Harness 工作台 iframe 内时，优先委托宿主插件通过系统协议安全唤起本机 Obsidian
  if (typeof window !== 'undefined' && window.parent && window.parent !== window) {
    try {
      window.parent.postMessage({ type: 'mozhou:open-uri', uri: cleaned }, '*')
      return
    } catch {
      // ignore and fall back to hidden anchor
    }
  }

  const link = document.createElement('a')
  link.href = cleaned
  link.rel = 'noopener noreferrer'
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
}
