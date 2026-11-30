// 知南·Echo Chrome 扩展弹窗脚本（零外部依赖，所有 DOM 文本均用 textContent 防 XSS）

const ECHO_ORIGIN = 'https://122.51.170.64'

const $ = (id) => document.getElementById(id)

const state = {
  token: '',
  nickname: '',
  candidates: [],
}

function showPassword(visible) {
  $('password').type = visible ? 'text' : 'password'
  const button = $('passwordToggle')
  button.setAttribute('aria-label', visible ? '隐藏密码' : '显示密码')
}

function setMsg(el, text, cls = 'hint') {
  el.textContent = text || ''
  el.className = `msg ${cls}`
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) }
  const token = state.token
  if (token) headers['Authorization'] = `Bearer ${token}`
  if (options.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json'
  const resp = await fetch(`${ECHO_ORIGIN}${path}`, { ...options, headers, redirect: 'error' })
  const data = await resp.json().catch(() => ({}))
  if (resp.status === 401 && token) {
    state.token = ''
    await chrome.storage.local.remove(['token', 'nickname'])
    renderAuth()
    throw new Error('登录已过期，请重新登录')
  }
  if (!resp.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : `请求失败（HTTP ${resp.status}）`
    throw new Error(detail)
  }
  return data
}

function renderAuth() {
  const loggedIn = Boolean(state.token)
  $('loginCard').classList.toggle('hidden', loggedIn)
  $('extractCard').classList.toggle('hidden', !loggedIn)
  $('userBar').classList.toggle('hidden', !loggedIn)
  $('userLabel').textContent = state.nickname || '已登录'
}

function candStatus(c) {
  if (c.invalid) return { label: '日期不存在', cls: 'bad', locked: true }
  if (c.stale) return { label: '已过期', cls: 'bad', locked: true }
  if (c.duplicate) return { label: '看板已有', cls: 'warn', locked: true }
  if (c.year_rolled) return { label: '顺延至明年', cls: 'warn', locked: false }
  return { label: '可添加', cls: 'ok', locked: false }
}

function updateCommitSummary() {
  const checked = state.candidates.filter((x) => x._checked).length
  $('checkedSummary').textContent = `已勾选 ${checked} / ${state.candidates.length} 条`
  $('commitBtn').disabled = checked === 0
}

function renderCandidates() {
  const box = $('candList')
  box.textContent = ''
  if (!state.candidates.length) {
    $('commitBar').classList.add('hidden')
    return
  }
  $('commitBar').classList.remove('hidden')

  state.candidates.forEach((c) => {
    const st = candStatus(c)
    const row = document.createElement('div')
    row.className = `cand${st.locked ? ' locked' : ''}`

    const cb = document.createElement('input')
    cb.type = 'checkbox'
    cb.style.width = 'auto'
    cb.style.marginTop = '3px'
    cb.disabled = st.locked
    cb.checked = Boolean(c._checked)
    cb.addEventListener('change', () => {
      c._checked = cb.checked
      updateCommitSummary()
    })

    const body = document.createElement('div')
    body.className = 'cand-body'

    const head = document.createElement('div')
    head.className = 'cand-head'

    const titleIn = document.createElement('input')
    titleIn.type = 'text'
    titleIn.className = 'cand-input'
    titleIn.value = c.title || ''
    titleIn.placeholder = '任务名'
    titleIn.addEventListener('input', () => {
      c.title = titleIn.value
      if (st.cls === 'warn' && c.duplicate && c.title.trim()) {
        cb.disabled = false
        row.classList.remove('locked')
      }
    })

    const tag = document.createElement('span')
    tag.className = `tag ${st.cls}`
    tag.textContent = st.label
    head.appendChild(titleIn)
    head.appendChild(tag)

    const row2 = document.createElement('div')
    row2.className = 'cand-row-2'

    const courseIn = document.createElement('input')
    courseIn.type = 'text'
    courseIn.className = 'cand-input'
    courseIn.value = c.course || ''
    courseIn.placeholder = '课程（可选）'
    courseIn.addEventListener('input', () => { c.course = courseIn.value })

    const dueIn = document.createElement('input')
    dueIn.type = 'text'
    dueIn.className = 'cand-input'
    dueIn.value = c.due_at || ''
    dueIn.placeholder = 'YYYY-MM-DD HH:MM'
    dueIn.addEventListener('input', () => {
      c.due_at = dueIn.value.trim()
      if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(c.due_at)) {
        const ts = new Date(c.due_at.replace(' ', 'T')).getTime()
        if (Number.isFinite(ts) && ts > Date.now() - 60000) {
          cb.disabled = false
          row.classList.remove('locked')
        }
      }
    })

    row2.appendChild(courseIn)
    row2.appendChild(dueIn)
    body.appendChild(head)
    body.appendChild(row2)
    if (c.invalid) {
      const meta = document.createElement('div')
      meta.className = 'cand-meta'
      meta.textContent = c.invalid
      body.appendChild(meta)
    }
    row.appendChild(cb)
    row.appendChild(body)
    box.appendChild(row)
  })
  updateCommitSummary()
}

async function doExtract() {
  const text = $('noticeText').value.trim()
  if (text.length < 2) {
    setMsg($('extractMsg'), '请先选中或粘贴包含截止时间的通知文字', 'err')
    return
  }
  $('extractBtn').disabled = true
  setMsg($('extractMsg'), '正在识别截止任务…', 'hint')
  try {
    const res = await apiFetch('/api/ddl/extract', {
      method: 'POST',
      body: JSON.stringify({ text }),
    })
    const items = Array.isArray(res.items) ? res.items : []
    state.candidates = items.map((item) => {
      const st = candStatus(item)
      return { ...item, _checked: !st.locked && st.cls === 'ok' }
    })
    renderCandidates()
    if (!items.length) {
      setMsg($('extractMsg'), res.message || '没有识别到明确的截止任务，可以补全时间后再试', 'hint')
    } else {
      setMsg($('extractMsg'), `识别到 ${items.length} 条候选任务，确认勾选后点击加入看板`, 'ok')
    }
  } catch (e) {
    setMsg($('extractMsg'), e.message || '识别失败', 'err')
  } finally {
    $('extractBtn').disabled = false
  }
}

async function doCommit() {
  const picked = state.candidates.filter((x) => x._checked)
  if (!picked.length) return
  $('commitBtn').disabled = true
  try {
    const payload = picked.map((c) => ({
      title: c.title,
      due_at: c.due_at,
      detail: c.detail || '',
      priority: c.priority || 'medium',
      course: c.course || '',
      source: 'text',
    }))
    const res = await apiFetch('/api/ddl/extract', {
      method: 'POST',
      body: JSON.stringify({ items: payload, commit: true }),
    })
    const count = Array.isArray(res.items) ? res.items.length : (res.count || picked.length)
    setMsg($('extractMsg'), `已成功加入 ${count} 条任务到知南·Echo DDL 看板`, 'ok')
    state.candidates = []
    renderCandidates()
    await chrome.storage.local.remove(['pendingText', 'pendingSourceUrl', 'pendingAt'])
    await chrome.action.setBadgeText({ text: '' })
  } catch (e) {
    setMsg($('extractMsg'), e.message || '入库失败', 'err')
    updateCommitSummary()
  }
}

async function grabCurrentSelection() {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
    if (!tab?.id) return
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => String(window.getSelection ? window.getSelection() : '').trim(),
    })
    const picked = (results?.[0]?.result || '').trim()
    if (picked) {
      $('noticeText').value = picked
      setMsg($('extractMsg'), '已读取当前页面选中文字', 'ok')
    } else {
      setMsg($('extractMsg'), '当前页面没有选中文字，请先在网页中拖选通知内容', 'hint')
    }
  } catch {
    setMsg($('extractMsg'), '当前标签页不支持读取划词（例如浏览器设置页），可直接复制粘贴', 'hint')
  }
}

async function init() {
  const saved = await chrome.storage.local.get(['serverUrl', 'token', 'nickname', 'pendingText'])
  const sameOrigin = saved.serverUrl === undefined || String(saved.serverUrl).replace(/\/+$/, '') === ECHO_ORIGIN
  if (sameOrigin) {
    state.token = saved.token || ''
    state.nickname = saved.nickname || ''
  }
  if (saved.serverUrl !== undefined) {
    await chrome.storage.local.remove(sameOrigin ? 'serverUrl' : ['serverUrl', 'token', 'nickname'])
  }
  renderAuth()

  if (saved.pendingText) {
    $('noticeText').value = saved.pendingText
    await chrome.action.setBadgeText({ text: '' })
  }

  $('passwordToggle').addEventListener('click', () => {
    showPassword($('password').type === 'password')
  })

  $('loginCard').addEventListener('submit', async (event) => {
    event.preventDefault()
    if ($('loginBtn').disabled) return
    const username = $('username').value.trim()
    const password = $('password').value
    if (!username || !password) {
      return setMsg($('loginMsg'), '请填写用户名和密码', 'err')
    }
    $('loginBtn').disabled = true
    setMsg($('loginMsg'), '正在登录…', 'hint')
    showPassword(false)
    try {
      const res = await apiFetch('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      })
      state.token = res.token || res.access_token || ''
      state.nickname = res.nickname || res.user?.nickname || username
      if (!state.token) {
        throw new Error('知南·Echo 未返回登录凭证，请稍后重试')
      }
      await chrome.storage.local.set({
        token: state.token,
        nickname: state.nickname,
      })
      $('password').value = ''
      setMsg($('loginMsg'), '', 'hint')
      renderAuth()
      if ($('noticeText').value.trim()) doExtract()
    } catch (e) {
      setMsg($('loginMsg'), e.message || '登录失败', 'err')
    } finally {
      $('loginBtn').disabled = false
    }
  })

  $('logoutBtn').addEventListener('click', async () => {
    state.token = ''
    state.nickname = ''
    state.candidates = []
    await chrome.storage.local.remove(['token', 'nickname'])
    renderCandidates()
    renderAuth()
  })

  $('openWebBtn').addEventListener('click', () => {
    chrome.tabs.create({ url: ECHO_ORIGIN + '/' })
  })
  $('grabSelBtn').addEventListener('click', grabCurrentSelection)
  $('extractBtn').addEventListener('click', doExtract)
  $('commitBtn').addEventListener('click', doCommit)

  if (state.token && $('noticeText').value.trim()) {
    doExtract()
  }
}

init()
