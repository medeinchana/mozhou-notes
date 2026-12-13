const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('MozhouDesktop', {
  isDesktop: true,
  getInfo: () => ipcRenderer.invoke('mozhou:get-info'),
  pickDataDir: () => ipcRenderer.invoke('mozhou:pick-data-dir'),
  useDataDir: targetPath => ipcRenderer.invoke('mozhou:use-data-dir', String(targetPath || '')),
  openDataDir: () => ipcRenderer.invoke('mozhou:open-data-dir'),
  setCloseToTray: enabled => ipcRenderer.invoke('mozhou:set-close-to-tray', Boolean(enabled)),
  pickDirectory: defaultPath => ipcRenderer.invoke('mozhou:pick-directory', defaultPath ? String(defaultPath) : ''),
  openPath: targetPath => ipcRenderer.invoke('mozhou:open-path', String(targetPath || '')),
  openExternal: targetUrl => ipcRenderer.invoke('mozhou:open-external', String(targetUrl || '')),
})
