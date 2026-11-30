'use strict'

const { app, BrowserWindow, Menu, dialog, session, shell } = require('electron')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const readline = require('node:readline')

const PRODUCT = '知南·Echo'
const WEB_ORIGIN = 'https://122.51.170.64'
const APP_ID = 'cn.zhianxingluo.zhinan-echo'
const PORT_FILE = 'desktop-port.txt'
const STORE = path.join(process.env.LOCALAPPDATA || app.getPath('appData'), 'ZhinanEcho')
const DATA = path.join(STORE, 'data')
const LOGS = path.join(DATA, 'logs')
const BUNDLED = path.join(process.resourcesPath, 'echo-backend')
const SECURE_WEB = { sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true }

let mainWindow
let backend
let origin
let localOrigin
let browserAgent
let switching = false
let exiting = false
let stopped = false

app.setName(PRODUCT)
fs.mkdirSync(STORE, { recursive: true })
app.setPath('userData', STORE)
app.setAppUserModelId(APP_ID)

function inApp(url) {
  try { return Boolean(origin && new URL(url).origin === origin) } catch { return false }
}

function safelyOpenLink(raw) {
  try {
    const url = new URL(raw)
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return
    if (['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) return
    void shell.openExternal(url.href).catch(() => {})
  } catch { /* Unrecognised URL. */ }
}

function protectWindow(win) {
  for (const event of ['will-navigate', 'will-redirect']) {
    win.webContents.on(event, (e, url) => {
      if (!inApp(url)) e.preventDefault()
    })
  }
  win.webContents.on('will-attach-webview', e => e.preventDefault())
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (inApp(url) && new URL(url).pathname === '/api/export/review-print') {
      return {
        action: 'allow',
        overrideBrowserWindowOptions: { width: 900, height: 760, autoHideMenuBar: true, webPreferences: SECURE_WEB },
      }
    }
    if (!inApp(url)) safelyOpenLink(url)
    return { action: 'deny' }
  })
  win.webContents.on('did-create-window', protectWindow)
}

function localPermissions() {
  const appSession = session.defaultSession
  appSession.setPermissionCheckHandler((_contents, permission, requestingOrigin) =>
    permission === 'notifications' && inApp(requestingOrigin))
  appSession.setPermissionRequestHandler((contents, permission, callback, details) => {
    callback(permission === 'notifications' && inApp(details.requestingUrl || contents.getURL()))
  })
  appSession.on('will-download', (event, item, contents) => {
    if (!contents || !inApp(contents.getURL())) {
      event.preventDefault()
      return
    }
    const name = path.win32.basename(item.getFilename()).replace(/[\u0000-\u001f\\/:*?"<>|]/g, '_') || 'Echo-download'
    item.setSaveDialogOptions({ title: '保存文件', defaultPath: path.join(app.getPath('downloads'), name) })
    item.once('done', (_event, state) => {
      if (state === 'interrupted' && mainWindow && !mainWindow.isDestroyed() && !exiting) {
        void dialog.showMessageBox(mainWindow, { type: 'warning', message: '下载中断，请重试。' })
      }
    })
  })
}

function backendCommand() {
  const dev = !app.isPackaged && process.env.ECHO_DESKTOP_DEV_PYTHON
  if (dev) return [dev, path.resolve(__dirname, '../backend/desktop_server.py')]
  return [path.join(BUNDLED, 'python', 'python.exe'), path.join(BUNDLED, 'backend', 'desktop_server.py')]
}

function startBackend() {
  fs.mkdirSync(LOGS, { recursive: true })
  const portPath = path.join(STORE, PORT_FILE)
  let port = 18700
  try {
    const last = Number(fs.readFileSync(portPath, 'utf8').trim())
    if (Number.isInteger(last) && last > 0 && last <= 65535) port = last
  } catch { /* First launch. */ }
  const [python, script] = backendCommand()
  if (!fs.existsSync(python) || !fs.existsSync(script)) throw new Error('应用文件缺失，请重新解压或安装知南·Echo。')

  const log = fs.openSync(path.join(LOGS, 'desktop-startup.log'), 'w')
  try {
    backend = spawn(python, ['-B', '-u', script, '--data-dir', DATA, '--preferred-port', String(port)], {
      cwd: DATA, stdio: ['pipe', 'pipe', log], windowsHide: true, shell: false,
    })
  } finally {
    fs.closeSync(log)
  }
  backend.stdin.on('error', () => {})

  return new Promise((resolve, reject) => {
    const lines = readline.createInterface({ input: backend.stdout })
    const timeout = setTimeout(() => reject(new Error('本地服务在 90 秒内没有启动。')), 90000)
    backend.once('error', () => {
      clearTimeout(timeout)
      reject(new Error('无法启动本地服务。'))
    })
    backend.once('exit', code => {
      clearTimeout(timeout)
      lines.close()
      reject(new Error(`本地服务已退出（${code ?? '已停止'}）。`))
      const usingLocal = localOrigin && origin === localOrigin
      localOrigin = undefined
      if (usingLocal && !exiting && mainWindow && !mainWindow.isDestroyed()) {
        origin = undefined
        dialog.showErrorBox(PRODUCT, '本地服务已退出。可从工作区菜单重新打开。')
        void mainWindow.loadFile(path.join(__dirname, 'startup.html')).catch(() => {})
      }
    })
    lines.on('line', line => {
      const match = /^ECHO_READY ([1-9][0-9]{0,4})$/.exec(line)
      if (!match || Number(match[1]) > 65535) return
      clearTimeout(timeout)
      try { fs.writeFileSync(portPath, match[1], 'utf8') } catch { /* Service can still run. */ }
      resolve(`http://127.0.0.1:${match[1]}`)
    })
  })
}

function stopBackend() {
  if (!backend || backend.exitCode !== null || backend.signalCode !== null || !backend.pid) return Promise.resolve()
  const child = backend
  return new Promise(resolve => {
    const timeout = setTimeout(() => {
      child.kill()
      resolve()
    }, 9000)
    child.once('exit', () => {
      clearTimeout(timeout)
      resolve()
    })
    child.stdin.end('stop\n')
  })
}

async function openWorkspace(local = false) {
  if (switching || exiting || !mainWindow || mainWindow.isDestroyed()) return
  if (origin && origin === (local ? localOrigin : WEB_ORIGIN)) return
  switching = true
  const previousOrigin = origin
  try {
    if (local && !localOrigin) localOrigin = await startBackend()
    const nextOrigin = local ? localOrigin : WEB_ORIGIN
    const healthPath = local ? '/api/health' : '/api/status'
    const health = await fetch(nextOrigin + healthPath, { signal: AbortSignal.timeout(8000), redirect: 'error' })
    if (!health.ok) throw new Error('Workspace unavailable.')
    const status = await health.json()
    if (local ? !status.ok : status.status !== 'running') throw new Error('Workspace unavailable.')
    if (exiting || !mainWindow || mainWindow.isDestroyed()) return

    origin = nextOrigin
    const agent = local ? `${browserAgent} ZhinanEchoDesktop/${app.getVersion()}` : browserAgent
    mainWindow.webContents.setUserAgent(agent)
    await mainWindow.loadURL(`${origin}/`, { userAgent: agent })
  } catch {
    origin = previousOrigin
    if (exiting || !mainWindow || mainWindow.isDestroyed()) return
    if (previousOrigin && !inApp(mainWindow.webContents.getURL())) {
      const agent = previousOrigin === localOrigin ? `${browserAgent} ZhinanEchoDesktop/${app.getVersion()}` : browserAgent
      mainWindow.webContents.setUserAgent(agent)
      await mainWindow.loadURL(previousOrigin + '/', { userAgent: agent }).catch(() => {})
    }
    if (local) {
      dialog.showErrorBox(PRODUCT, `本机离线工作区打开失败。启动日志位于 ${LOGS}。`)
    } else {
      const answer = await dialog.showMessageBox(mainWindow, {
        type: 'warning',
        title: PRODUCT,
        message: '暂时无法连接网页账号工作区',
        detail: '可检查网络后从「工作区」菜单重试，也可以打开本机离线工作区。',
        buttons: ['确定', '打开离线工作区'],
        defaultId: 0,
        cancelId: 0,
      })
      if (answer.response === 1) {
        switching = false
        await openWorkspace(true)
      }
    }
  } finally {
    switching = false
  }
}

async function launch() {
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: '工作区', submenu: [
      { label: '网页账号工作区', click: () => void openWorkspace() },
      { label: '本机离线工作区', click: () => void openWorkspace(true) },
      { type: 'separator' },
      { label: '退出', role: 'quit' },
    ] },
    { label: '编辑', role: 'editMenu' },
  ]))
  localPermissions()
  mainWindow = new BrowserWindow({
    title: PRODUCT, width: 1240, height: 820, minWidth: 520, minHeight: 580,
    show: false, backgroundColor: '#F7F6FA',
    icon: path.join(__dirname, 'assets', 'icon.png'), webPreferences: SECURE_WEB,
  })
  protectWindow(mainWindow)
  mainWindow.on('page-title-updated', event => {
    event.preventDefault()
    if (mainWindow) mainWindow.setTitle(origin === WEB_ORIGIN ? `${PRODUCT} · 网页账号工作区`
      : origin ? `${PRODUCT} · 本机离线工作区` : PRODUCT)
  })
  mainWindow.once('ready-to-show', () => mainWindow.show())
  mainWindow.on('closed', () => { mainWindow = null })
  browserAgent = mainWindow.webContents.getUserAgent()
  await mainWindow.loadFile(path.join(__dirname, 'startup.html'))
  if (!exiting) await openWorkspace()
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return
    if (mainWindow.isMinimized()) mainWindow.restore()
    mainWindow.show()
    mainWindow.focus()
  })
  app.on('window-all-closed', () => app.quit())
  app.on('before-quit', event => {
    if (stopped) return
    event.preventDefault()
    if (exiting) return
    exiting = true
    void stopBackend().finally(() => {
      stopped = true
      app.quit()
    })
  })
  app.whenReady().then(launch).catch(error => {
    if (exiting) return
    dialog.showErrorBox(PRODUCT, `${error.message || '启动失败。'}\n\n启动日志位于 ${LOGS}`)
    app.quit()
  })
}
