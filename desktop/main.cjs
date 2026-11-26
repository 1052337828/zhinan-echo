'use strict'

const { app, BrowserWindow, Menu, dialog, session, shell } = require('electron')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')
const readline = require('node:readline')

const PRODUCT = '知南·Echo'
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
      if (origin && !exiting && mainWindow && !mainWindow.isDestroyed()) {
        dialog.showErrorBox(PRODUCT, '本地服务已退出。请重新打开知南·Echo。')
        app.quit()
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

async function launch() {
  Menu.setApplicationMenu(null)
  localPermissions()
  mainWindow = new BrowserWindow({
    title: PRODUCT, width: 1240, height: 820, minWidth: 520, minHeight: 580,
    show: false, backgroundColor: '#F7F6FA', autoHideMenuBar: true,
    icon: path.join(__dirname, 'assets', 'icon.png'), webPreferences: SECURE_WEB,
  })
  protectWindow(mainWindow)
  mainWindow.once('ready-to-show', () => mainWindow.show())
  mainWindow.on('closed', () => { mainWindow = null })
  const currentUA = mainWindow.webContents.getUserAgent()
  mainWindow.webContents.setUserAgent(`${currentUA} ZhinanEchoDesktop/${app.getVersion()}`)
  await mainWindow.loadFile(path.join(__dirname, 'startup.html'))
  if (exiting) return
  origin = await startBackend()
  if (exiting || !mainWindow) return
  const health = await fetch(`${origin}/api/health`, { signal: AbortSignal.timeout(5000), redirect: 'error' })
  if (!health.ok || !(await health.json()).ok) throw new Error('本地服务的健康检查失败。')
  if (!exiting && mainWindow) await mainWindow.loadURL(`${origin}/`)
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
