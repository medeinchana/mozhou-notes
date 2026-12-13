const { app, BrowserWindow, Menu, Tray, dialog, ipcMain, shell } = require('electron')
const { spawn } = require('node:child_process')
const {
  createWriteStream,
  existsSync,
  mkdirSync,
  readFileSync,
  statSync,
  writeFileSync,
} = require('node:fs')
const path = require('node:path')
const readline = require('node:readline')
const { setTimeout: delay } = require('node:timers/promises')

app.setAppUserModelId('Mozhou.Notes')

const isSmokeTest = process.argv.includes('--smoke-test')
const dataArg = process.argv.find(arg => arg.startsWith('--data-dir='))
const defaultAppDataDir = path.join(app.getPath('appData'), 'ShizhiHouse')
const settingsDir = path.join(app.getPath('appData'), 'MozhouNotes')
const settingsFile = path.join(settingsDir, 'desktop-config.json')

function readSettings() {
  try {
    if (existsSync(settingsFile)) {
      const parsed = JSON.parse(readFileSync(settingsFile, 'utf8'))
      if (parsed && typeof parsed === 'object') return parsed
    }
  } catch {
    // ignore malformed config
  }
  return {}
}

function writeSettings(next) {
  mkdirSync(settingsDir, { recursive: true })
  writeFileSync(settingsFile, JSON.stringify(next, null, 2), 'utf8')
}

function detectWorkspaceBackendDir() {
  // 便携版位于 <repo>/output/Mozhou-win-x64/Mozhou.exe 时，向上两级即可定位 <repo>/backend
  const candidates = [
    path.resolve(path.dirname(process.execPath), '..', '..', 'backend'),
  ]
  for (const dir of candidates) {
    try {
      const dbFile = path.join(dir, 'bili_note.db')
      if (existsSync(dbFile) && statSync(dbFile).size > 8192) {
        return dir
      }
    } catch {
      // ignore inaccessible candidate
    }
  }
  return null
}

const savedSettings = readSettings()
const workspaceDataDir = detectWorkspaceBackendDir()
let activeDataDir = dataArg
  ? path.resolve(dataArg.slice(11))
  : savedSettings.dataDir && existsSync(savedSettings.dataDir)
    ? path.resolve(savedSettings.dataDir)
    : defaultAppDataDir
let closeToTray = typeof savedSettings.closeToTray === 'boolean' ? savedSettings.closeToTray : !isSmokeTest
let quitting = false
let backend = null
let window = null
let tray = null
let origin = null
let activePort = 38484

app.setPath('userData', path.join(isSmokeTest ? activeDataDir : settingsDir, 'desktop-profile'))

function getDesktopInfo() {
  return {
    dataDir: activeDataDir,
    defaultAppDataDir,
    workspaceDataDir,
    closeToTray,
    port: activePort,
  }
}

function openExternalSafe(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || ''))
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:' || parsed.protocol === 'obsidian:') {
      void shell.openExternal(parsed.toString())
      return true
    }
  } catch {
    // ignore invalid URL
  }
  return false
}

async function stopBackend() {
  if (!backend) return
  const proc = backend
  backend = null
  if (proc.exitCode === null) {
    try {
      proc.kill()
    } catch {
      // ignore kill error
    }
    for (let i = 0; i < 20 && proc.exitCode === null; i += 1) {
      await delay(100)
    }
  }
}

async function startBackend(targetDataDir) {
  await stopBackend()
  mkdirSync(targetDataDir, { recursive: true })
  const resources = process.resourcesPath
  const ffmpeg = path.join(resources, 'ffmpeg')
  origin = null
  let spawnError = null

  backend = spawn(
    path.join(resources, 'python', 'python.exe'),
    ['-B', '-X', 'utf8', path.join(resources, 'backend', 'server.py')],
    {
      cwd: targetDataDir,
      windowsHide: true,
      env: {
        ...process.env,
        PYTHONUTF8: '1',
        PYTHONNOUSERSITE: '1',
        SHIZHI_DATA_ROOT: targetDataDir,
        FFMPEG_BIN_PATH: ffmpeg,
        PATH: ffmpeg + path.delimiter + (process.env.PATH || ''),
      },
    },
  )

  const log = createWriteStream(path.join(targetDataDir, 'desktop-backend.log'), { flags: 'a' })
  backend.stderr.pipe(log, { end: false })
  backend.on('error', err => {
    spawnError = err
  })
  const lines = readline.createInterface({ input: backend.stdout })
  lines.on('line', line => {
    const match = /^DESKTOP_PORT=(\d+)$/.exec(line)
    if (match) {
      activePort = Number(match[1])
      origin = 'http://127.0.0.1:' + match[1]
    } else {
      log.write(line + '\n')
    }
  })
  backend.once('close', () => log.end())

  let ready = false
  for (let attempt = 0; attempt < 240; attempt += 1) {
    if (spawnError) throw spawnError
    if (!backend || backend.exitCode !== null) {
      throw new Error('本地服务启动失败（可能该资料库正被另一个后端占用），请查看 desktop-backend.log')
    }
    if (origin) {
      const response = await fetch(origin + '/api/companion/ping', { signal: AbortSignal.timeout(1000) }).catch(
        () => null,
      )
      if (response?.ok) {
        ready = true
        break
      }
    }
    await delay(250)
  }
  if (!ready) throw new Error('本地服务启动超时，请查看 desktop-backend.log')
}

async function switchDataDirectory(nextDir) {
  const resolved = path.resolve(nextDir)
  if (resolved.toLowerCase() === activeDataDir.toLowerCase() && origin) {
    return getDesktopInfo()
  }
  const previousDir = activeDataDir
  activeDataDir = resolved
  try {
    await startBackend(activeDataDir)
    if (!dataArg) {
      writeSettings({ ...readSettings(), dataDir: activeDataDir, closeToTray })
    }
    rebuildTrayMenu()
    if (window && !window.isDestroyed()) {
      await window.loadURL(origin + '/')
    }
    return getDesktopInfo()
  } catch (err) {
    activeDataDir = previousDir
    await startBackend(activeDataDir).catch(() => {})
    throw err
  }
}

function showMainWindow(hashPath = '') {
  if (!window || window.isDestroyed()) return
  if (window.isMinimized()) window.restore()
  window.show()
  window.focus()
  if (hashPath && origin) {
    void window.loadURL(origin + '/' + hashPath)
  }
}

function rebuildTrayMenu() {
  if (!tray) return
  const template = [
    { label: '打开墨舟笔记', click: () => showMainWindow() },
    { label: '手机扫码互联设置', click: () => showMainWindow('#/settings?tab=companion') },
    { type: 'separator' },
    ...(workspaceDataDir && workspaceDataDir.toLowerCase() !== activeDataDir.toLowerCase()
      ? [
          {
            label: '切换到原工作区笔记库',
            click: () => {
              void switchDataDirectory(workspaceDataDir).catch(err =>
                dialog.showErrorBox('切换资料库失败', err.message),
              )
            },
          },
        ]
      : []),
    {
      label: '选择其他笔记资料库目录…',
      click: async () => {
        const picked = await dialog.showOpenDialog({
          title: '选择墨舟笔记资料库目录',
          defaultPath: activeDataDir,
          properties: ['openDirectory', 'createDirectory'],
        })
        if (!picked.canceled && picked.filePaths[0]) {
          await switchDataDirectory(picked.filePaths[0]).catch(err =>
            dialog.showErrorBox('切换资料库失败', err.message),
          )
        }
      },
    },
    { label: '打开当前资料库文件夹', click: () => void shell.openPath(activeDataDir) },
    {
      label: '点关闭按钮时最小化到托盘',
      type: 'checkbox',
      checked: closeToTray,
      click: item => {
        closeToTray = Boolean(item.checked)
        writeSettings({ ...readSettings(), dataDir: activeDataDir, closeToTray })
      },
    },
    { type: 'separator' },
    {
      label: '彻底退出墨舟笔记',
      click: () => {
        quitting = true
        app.quit()
      },
    },
  ]
  tray.setToolTip(`墨舟笔记 · ${activeDataDir}`)
  tray.setContextMenu(Menu.buildFromTemplate(template))
}

function setupIpcHandlers() {
  ipcMain.handle('mozhou:get-info', () => getDesktopInfo())
  ipcMain.handle('mozhou:open-data-dir', async () => {
    await shell.openPath(activeDataDir)
    return true
  })
  ipcMain.handle('mozhou:set-close-to-tray', (_evt, enabled) => {
    closeToTray = Boolean(enabled)
    writeSettings({ ...readSettings(), dataDir: activeDataDir, closeToTray })
    rebuildTrayMenu()
    return getDesktopInfo()
  })
  ipcMain.handle('mozhou:use-data-dir', async (_evt, targetPath) => {
    if (!targetPath) return getDesktopInfo()
    return await switchDataDirectory(targetPath)
  })
  ipcMain.handle('mozhou:pick-data-dir', async () => {
    const picked = await dialog.showOpenDialog(window, {
      title: '选择墨舟笔记资料库目录',
      defaultPath: activeDataDir,
      properties: ['openDirectory', 'createDirectory'],
    })
    if (picked.canceled || !picked.filePaths[0]) return null
    return await switchDataDirectory(picked.filePaths[0])
  })
  ipcMain.handle('mozhou:pick-directory', async (_evt, defaultPath) => {
    const startPath =
      typeof defaultPath === 'string' && defaultPath.trim() && existsSync(defaultPath.trim())
        ? defaultPath.trim()
        : activeDataDir
    const picked = await dialog.showOpenDialog(window, {
      title: '选择 Obsidian 仓库目录',
      defaultPath: startPath,
      properties: ['openDirectory', 'createDirectory'],
    })
    if (picked.canceled || !picked.filePaths[0]) return null
    return picked.filePaths[0]
  })
  ipcMain.handle('mozhou:open-path', async (_evt, targetPath) => {
    const raw = String(targetPath || '').trim()
    if (!raw) return false
    const resolved = path.resolve(raw)
    if (!existsSync(resolved) || !statSync(resolved).isDirectory()) return false
    await shell.openPath(resolved)
    return true
  })
  ipcMain.handle('mozhou:open-external', (_evt, targetUrl) => {
    return openExternalSafe(targetUrl)
  })
}

async function openWorkspace() {
  setupIpcHandlers()
  await startBackend(activeDataDir)

  window = new BrowserWindow({
    width: 1440,
    height: 960,
    minWidth: 420,
    minHeight: 600,
    title: '墨舟笔记',
    autoHideMenuBar: true,
    icon: path.join(__dirname, 'mozhou.ico'),
    backgroundColor: '#f9f7f0',
    show: !isSmokeTest,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })

  // 外链（如原视频 B 站 / 抖音链接）统一交由系统默认浏览器安全打开，不在应用窗口内跳转
  window.webContents.setWindowOpenHandler(({ url }) => {
    openExternalSafe(url)
    return { action: 'deny' }
  })
  window.webContents.on('will-navigate', (event, url) => {
    try {
      if (new URL(url).origin !== origin) {
        event.preventDefault()
        openExternalSafe(url)
      }
    } catch {
      event.preventDefault()
    }
  })

  window.on('close', event => {
    if (!isSmokeTest && !quitting && closeToTray) {
      event.preventDefault()
      window.hide()
    }
  })

  if (!isSmokeTest) {
    try {
      tray = new Tray(path.join(__dirname, 'mozhou.ico'))
      tray.on('click', () => showMainWindow())
      tray.on('double-click', () => showMainWindow())
      rebuildTrayMenu()
    } catch {
      // ignore tray creation failure in headless sessions
    }
  }

  await window.loadURL(origin + (isSmokeTest ? '/#/library' : '/'))

  if (isSmokeTest) {
    const result = await window.webContents.executeJavaScript(`
      (async () => {
        for (let attempt = 0; attempt < 100 && !document.querySelector('h1'); attempt++) {
          await new Promise(resolve => setTimeout(resolve, 100))
        }
        const notes = await fetch('/api/notes?page=1&page_size=200').then(r => r.json())
        const batch = await fetch('/api/visual_batch').then(r => r.json())
        const companion = await fetch('/api/companion/config').then(r => r.json())
        const obsidian = await fetch('/api/obsidian/config').then(r => r.json())
        if (!document.querySelector('h1') || notes.code !== 0) {
          throw new Error('Workspace failed to load: heading=' + !!document.querySelector('h1') + ', API code=' + notes.code)
        }
        if (document.title !== '墨舟笔记' || document.querySelector('h1').innerText !== '笔记库') {
          throw new Error('Unexpected workspace: title=' + document.title)
        }
        if (batch.code !== 0 || !document.body.innerText.includes('批量配图')) {
          throw new Error('Batch entry failed to load')
        }
        if (companion.code !== 0 || !window.MozhouDesktop?.isDesktop) {
          throw new Error('Companion or Desktop preload bridge missing')
        }
        if (obsidian.code !== 0 || typeof window.MozhouDesktop?.openExternal !== 'function') {
          throw new Error('Obsidian API or Desktop openExternal bridge missing')
        }
        return {
          title: document.title,
          heading: document.querySelector('h1').innerText,
          notes: Array.isArray(notes.data) ? notes.data.length : notes.data.total,
          batch: true,
          companionReady: true,
          obsidianReady: true,
          desktopBridge: true,
        }
      })()
    `)
    writeFileSync(path.join(activeDataDir, 'desktop-smoke.json'), JSON.stringify(result))
    quitting = true
    app.quit()
  }
}

if (!isSmokeTest && !app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => showMainWindow())
  app.on('window-all-closed', () => {
    if (isSmokeTest || !closeToTray || quitting) app.quit()
  })
  app.on('before-quit', () => {
    quitting = true
    if (backend?.exitCode === null) backend.kill()
  })
  app
    .whenReady()
    .then(openWorkspace)
    .catch(error => {
      if (!isSmokeTest) dialog.showErrorBox('墨舟笔记', error.message + '\n' + activeDataDir)
      else writeFileSync(path.join(activeDataDir, 'desktop-smoke-error.txt'), String(error))
      if (backend?.exitCode === null) backend.kill()
      app.exit(1)
    })
}
