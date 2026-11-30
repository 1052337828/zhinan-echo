/* API 封装：统一 token、错误提示 */
import { ElMessage } from 'element-plus'
import { isAndroidApp, saveAndroidFile } from './utils/androidFiles'

const BASE = import.meta.env.DEV ? '' : ''   // 开发模式走 vite proxy，生产同源

/** 登录态失效时通知 App 回到登录页（不整页刷新，免得丢掉用户正在输入的内容） */
export const AUTH_EXPIRED_EVENT = 'echo:auth-expired'

export let token = localStorage.getItem('echo_token') || ''

export function setToken(t: string) {
  token = t
  expiring = false
  localStorage.setItem('echo_token', t)
}

export function clearToken() {
  token = ''
  localStorage.removeItem('echo_token')
}

/** 接口报错：message 是给人看的一句话；status / detail 留给需要的地方用 */
export class ApiError extends Error {
  status: number
  detail: any
  constructor(message: string, status = 0, detail: any = undefined) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

// 字段名 → 中文名（Pydantic 校验错误里的 loc 用得到）
const FIELD_LABELS: Record<string, string> = {
  username: '用户名', password: '密码', nickname: '昵称', email: '邮箱',
  old_password: '原密码', new_password: '新密码',
  message: '消息内容', text: '文本', title: '标题', due_at: '截止时间', exam_date: '考试日期',
  course_id: '课程', hours_per_day: '每日复习时长', files: '文件', paths: '路径', items: '条目',
}

/** 把 Pydantic 的英文校验信息换成一句中文 */
function humanizeMsg(msg: string): string {
  const m = String(msg || '')
  const value = m.match(/^Value error,\s*([\s\S]*)$/)
  if (value) return value[1]
  let r = m.match(/String should have at least (\d+) characters/)
  if (r) return `至少 ${r[1]} 个字符`
  r = m.match(/String should have at most (\d+) characters/)
  if (r) return `最多 ${r[1]} 个字符`
  if (/Field required/i.test(m)) return '不能为空'
  if (/too_short/i.test(m)) return '太短了'
  if (/too_long/i.test(m)) return '太长了'
  if (/List should have at least/i.test(m)) return '至少需要一项'
  if (/should be a valid|invalid/i.test(m)) return '格式不正确'
  return m
}

/** 把后端的错误信息（一句话，或 Pydantic 的校验错误数组）变成一句给人看的话 */
export function errorText(detail: any): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((d: any) => {
        if (!d || typeof d !== 'object') return String(d)
        const keys = (Array.isArray(d.loc) ? d.loc : []).filter((x: any) => !['body', 'query', 'path', 'header'].includes(x))
        const label = keys.map((k: any) => FIELD_LABELS[k] || k).join('.')
        const msg = d.msg ? humanizeMsg(d.msg) : JSON.stringify(d)
        return label ? `${label}：${msg}` : msg
      })
      .join('；')
  }
  if (detail && typeof detail === 'object') return detail.message || detail.msg || JSON.stringify(detail)
  return detail ? String(detail) : ''
}

// 这几个接口本来就是「带着凭据来试一次」：401 只说明这次没通过，不代表登录过期，不能把人踢出去
const CREDENTIAL_PATHS = ['/api/auth/login', '/api/auth/register', '/api/user/password']
// 登录 / 注册的错误由登录卡片写在表单下面（比一闪而过的提示更清楚），这里不再弹提示
const SILENT_PATHS = ['/api/auth/login', '/api/auth/register']

let expiring = false
/** 登录态失效：清掉登录态并回到登录页。notify=false 表示安静处理（请求本来就没带登录态） */
function expireSession(notify = true) {
  clearToken()
  if (notify && !expiring) {
    expiring = true
    ElMessage.warning('登录已过期，请重新登录')
  }
  window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT))
}

async function request(method: string, path: string, body?: any, isForm = false) {
  const headers: Record<string, string> = {}
  if (token) headers['Authorization'] = `Bearer ${token}`
  if (!isForm && body !== undefined) headers['Content-Type'] = 'application/json'
  let resp: Response
  try {
    resp = await fetch(BASE + path, {
      method,
      headers,
      body: body === undefined ? undefined : (isForm ? body : JSON.stringify(body)),
    })
  } catch {
    const msg = '网络连接失败，请检查网络后重试'
    if (!SILENT_PATHS.includes(path)) ElMessage.error(msg)
    throw new ApiError(msg, 0)
  }
  const data = await resp.json().catch(() => ({}))
  if (resp.status === 401) {
    if (!CREDENTIAL_PATHS.includes(path)) {
      // 带着登录态却被拒：登录确实过期了。没带登录态（比如退出登录时还在路上的请求）：安静地回到未登录状态
      expireSession(!!token)
      throw new ApiError('未登录', 401, data.detail)
    }
    const msg = errorText(data.detail) || '用户名或密码不正确'
    if (!SILENT_PATHS.includes(path)) ElMessage.error(msg)
    throw new ApiError(msg, 401, data.detail)
  }
  if (!resp.ok) {
    const msg = errorText(data.detail) || `请求失败（${resp.status}）`
    if (!SILENT_PATHS.includes(path)) ElMessage.error(msg)
    throw new ApiError(msg, resp.status, data.detail)
  }
  return data
}

export type ChatEvent =
  | { type: 'meta'; session_id: number; user_message_id: number }
  | { type: 'step'; phase: 'start' | 'end'; name: string; label: string }
  | { type: 'token'; text: string }
  | { type: 'cards'; cards: any[] }
  | { type: 'confirm'; question: string; options: string[] }
  | { type: 'done'; reply: string; cards: any[]; intent: string; assistant_message_id: number }
  | { type: 'error'; message: string }

/**
 * 流式对话（SSE）：智能体每做完一个动作、每写出一段话，就立刻回调 onEvent。
 * 浏览器自带的 EventSource 不能带 Authorization 头，所以用 fetch 手动读流。
 * signal 用来「停止生成」：中止后抛出浏览器的 AbortError，由调用方按「用户主动停止」处理。
 * 返回是否至少收到了一个事件（用于判断要不要退回普通接口）。
 */
export async function chatStream(message: string, sessionId: number | null,
                                 onEvent: (ev: ChatEvent) => void, signal?: AbortSignal): Promise<boolean> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (token) headers['Authorization'] = `Bearer ${token}`
  let resp: Response
  try {
    resp = await fetch(BASE + '/api/chat/stream', {
      method: 'POST', headers, body: JSON.stringify({ message, session_id: sessionId }), signal,
    })
  } catch (err) {
    if (signal?.aborted) throw err                 // 用户点了停止：原样抛出 AbortError
    throw new ApiError('网络连接失败，请检查网络后重试', 0)
  }
  if (resp.status === 401) {
    // 只有带着登录态被拒才算登录过期；没带登录态时安静处理
    expireSession(!!token)
    throw new ApiError('未登录', 401)
  }
  if (!resp.ok || !resp.body) {
    const data = await resp.json().catch(() => ({}))
    throw new ApiError(errorText(data.detail) || `请求失败（${resp.status}）`, resp.status)
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let got = false
  const dispatch = (block: string) => {
    for (const line of block.split('\n')) {
      if (!line.startsWith('data:')) continue         // 以冒号开头的是保活注释，忽略
      const payload = line.slice(5).trim()
      if (!payload) continue
      let ev: ChatEvent | null = null
      try { ev = JSON.parse(payload) } catch { /* 半截数据，等下一块 */ }
      if (!ev) continue
      got = true
      onEvent(ev)
    }
  }
  for (;;) {
    let value: Uint8Array | undefined, done: boolean
    try {
      ({ value, done } = await reader.read())
    } catch (err) {
      if (signal?.aborted) throw err                  // 用户点了停止
      throw new ApiError('连接中断了', 0)
    }
    if (done) break
    buffer += decoder.decode(value!, { stream: true })
    // 一个事件以空行结束；跨网络块被切开的事件留在 buffer 里等齐
    let cut = buffer.indexOf('\n\n')
    while (cut >= 0) {
      dispatch(buffer.slice(0, cut))
      buffer = buffer.slice(cut + 2)
      cut = buffer.indexOf('\n\n')
    }
  }
  if (buffer.trim()) dispatch(buffer)
  return got
}

/** 带登录态取回一个文件并保存到本地（预览 / 下载 / 导出共用） */
async function fetchBlob(path: string, label: string): Promise<Blob> {
  if (!/^\/api\//.test(path)) throw new ApiError(`${label}失败：地址无效`)
  let resp: Response
  try {
    resp = await fetch(BASE + path, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  } catch {
    ElMessage.error(`${label}失败：网络连接失败`)
    throw new ApiError(`${label}失败：网络连接失败`, 0)
  }
  if (resp.status === 401) {
    expireSession(!!token)
    throw new ApiError('未登录', 401)
  }
  if (!resp.ok) {
    const msg = `${label}失败（${resp.status}）`
    ElMessage.error(msg)
    throw new ApiError(msg, resp.status)
  }
  return resp.blob()
}

export interface ExamChangeConfirmation {
  exam_id: number
  old_date: string
  new_date: string
  new_time: string | null
  revision: string
}

export type ExamChangeNotice =
  | { status: 'needs_details' | 'already_applied'; message: string }
  | {
    status: 'preview'
    message: string
    course_name: string
    old_due_at: string
    new_due_at: string
    ddl_action: 'update' | 'create'
    completed_days: string[]
    customized_days: string[]
    changes: Array<{ date: string; before: string[]; after: string[] }>
    confirmation: ExamChangeConfirmation
  }

export type ReviewTopicEdit =
  | { kind: 'existing' | 'knowledge'; index: number }
  | { kind: 'custom'; point: string }

export const api = {
  get: (p: string) => request('GET', p),
  post: (p: string, b?: any) => request('POST', p, b),
  patch: (p: string, b?: any) => request('PATCH', p, b),
  delete: (p: string) => request('DELETE', p),
  upload: (p: string, form: FormData) => request('POST', p, form, true),

  login: (username: string, password: string) =>
    request('POST', '/api/auth/login', { username, password }),
  register: (username: string, password: string, nickname: string) =>
    request('POST', '/api/auth/register', { username, password, nickname }),

  chat: (message: string, sessionId: number | null) =>
    request('POST', '/api/chat', { message, session_id: sessionId }),
  chatStream,
  chatSessions: async () => {
    const d = await request('GET', '/api/chat/sessions')
    return Array.isArray(d) ? d : (d.items || [])
  },
  chatMessages: (sessionId: number) => request('GET', `/api/chat/sessions/${sessionId}/messages`),
  deleteChatSession: (sessionId: number) => request('DELETE', `/api/chat/sessions/${sessionId}`),
  dashboard: () => request('GET', '/api/dashboard'),
  briefing: () => request('GET', '/api/dashboard/briefing'),

  // 资料列表：可按课程、关键词、类型、状态筛选；返回 { items, summary }
  files: (courseId?: number, params?: { q?: string; type?: string; status?: string }) => {
    const usp = new URLSearchParams()
    if (courseId) usp.set('course_id', String(courseId))
    if (params?.q) usp.set('q', params.q)
    if (params?.type) usp.set('type', params.type)
    if (params?.status) usp.set('status', params.status)
    const qs = usp.toString()
    return request('GET', `/api/files${qs ? `?${qs}` : ''}`)
  },
  fileDetail: (id: number) => request('GET', `/api/files/${id}`),
  deleteFile: (id: number) => request('DELETE', `/api/files/${id}`),
  // 改标签：课程 / 类型 / 关键词（course_name 给了一个还不存在的课程名时会新建）
  updateFile: (id: number, b: { course_id?: number | null; course_name?: string; doc_type?: string; keywords?: string[] }) =>
    request('PATCH', `/api/files/${id}`, b),
  createNote: (b: { title: string; content: string; course_id?: number | null; course_name?: string; doc_type?: string }) =>
    request('POST', '/api/files/note', b),

  // 预览 / 下载不再把长期登录令牌放进 URL：先换一张 10 分钟有效、只能访问这一个路径的票据
  tickets: async (paths: string[]): Promise<Record<string, string>> => {
    const d = await request('POST', '/api/tickets', { paths })
    return d.urls || {}
  },
  previewUrl: async (id: number): Promise<string> => {
    const path = `/api/files/${id}/preview`
    const url = (await api.tickets([path]))[path]
    if (!url) throw new ApiError('预览链接获取失败，请刷新后重试')
    return url
  },
  downloadUrl: async (id: number): Promise<string> => {
    const path = `/api/files/${id}/download`
    const url = (await api.tickets([path]))[path]
    if (!url) throw new ApiError('下载链接获取失败，请刷新后重试')
    return url
  },
  // 下载原文件：带登录态取回再保存（文件名用原始文件名）
  downloadFile: async (id: number, filename: string) => {
    await saveBlob(await fetchBlob(`/api/files/${id}/download`, '下载'), filename)
  },
  // 打印版复习计划：在新标签页打开，用票据链接
  reviewPrintUrl: async (examId: number): Promise<string> => {
    const path = '/api/export/review-print'
    const base = await api.tickets([path])
    if (!base[path]) throw new ApiError('打印链接获取失败，请刷新后重试')
    return `${base[path]}&exam_id=${examId}`
  },

  // 导出文件（带 JWT 认证，fetch 拿 blob 后触发下载）
  exportFile: async (path: string, filename: string) => {
    await saveBlob(await fetchBlob(path, '导出'), filename)
  },

  // 日历订阅：一个只属于这位用户的 .ics 链接，加到手机日历后 DDL / 考试 / 复习任务自动同步
  calendarSubscribe: () => request('POST', '/api/calendar/subscribe'),
  calendarUnsubscribe: () => request('DELETE', '/api/calendar/subscribe'),

  courses: () => request('GET', '/api/courses'),
  createCourse: (name: string, color = '#7B4B9A') => request('POST', '/api/courses', { name, color }),
  updateCourse: (id: number, b: { name?: string; color?: string }) => request('PATCH', `/api/courses/${id}`, b),
  mergeCourse: (sourceId: number, targetCourseId: number) =>
    request('POST', `/api/courses/${sourceId}/merge`, { target_course_id: targetCourseId }),
  deleteCourse: (id: number) => request('DELETE', `/api/courses/${id}`),
  ddls: (status = 'pending') => request('GET', `/api/ddl?status=${status}`),
  addDdl: (b: any) => request('POST', '/api/ddl', b),
  updateDdl: (id: number, b: any) => request('PATCH', `/api/ddl/${id}`, b),
  deleteDdl: (id: number) => request('DELETE', `/api/ddl/${id}`),
  // 从通知文字 / 截图里识别截止任务：先预览（不入库），用户确认后再提交
  extractDdlPreview: (text: string) => request('POST', '/api/ddl/extract', { text }),
  extractDdl: (text: string) => api.extractDdlPreview(text),          // 旧名字，等价于预览
  commitDdlCandidates: (items: any[]) => request('POST', '/api/ddl/extract', { items, commit: true }),
  ocrDdlPreview: (form: FormData) => request('POST', '/api/ddl/ocr', form, true),
  ocrDdl: (form: FormData) => api.ocrDdlPreview(form),                // 旧名字，等价于预览
  confirmExamChange: (b: ExamChangeConfirmation) => request('POST', '/api/ddl/exam-change/confirm', b),

  reviews: () => request('GET', '/api/review'),
  makeReviewPlan: (b: { course_id: number; course_name?: string; exam_date: string; hours_per_day?: number; replace?: boolean }) =>
    request('POST', '/api/review/plan', b),
  updateReviewPlan: (examId: number, b: { exam_date?: string; hours_per_day?: number; sync_exam_ddl?: boolean }) =>
    request('PATCH', `/api/review/${examId}`, b),
  deleteReviewPlan: (examId: number, deleteExamDdl = false) =>
    request('DELETE', `/api/review/${examId}${deleteExamDdl ? '?delete_exam_ddl=true' : ''}`),
  // 打勾后后端会自动把后面的任务按进度重排，返回重排后的整个计划
  toggleReviewTask: (taskId: number, done: boolean) =>
    request('PATCH', `/api/review/tasks/${taskId}`, { done }),
  editReviewTaskTopics: (taskId: number, revision: string, items: ReviewTopicEdit[]) =>
    request('PUT', `/api/review/tasks/${taskId}/topics`, { revision, items }),
  reviewToday: () => request('GET', '/api/review/today'),

  notifications: () => request('GET', '/api/notifications'),
  readNotifications: (id?: number) =>
    request('POST', '/api/notifications/read', id ? { id } : { all: true }),

  // 用户资料与设置
  profile: () => request('GET', '/api/user/profile'),
  updateProfile: (b: any) => request('PATCH', '/api/user/profile', b),
  changePassword: (old_password: string, new_password: string) =>
    request('POST', '/api/user/password', { old_password, new_password }),
  userSettings: () => request('GET', '/api/user/settings'),
  updateUserSettings: (b: any) => request('PATCH', '/api/user/settings', b),
  // 用填写的（或指定配置档 / 已保存的）模型配置试发一次请求，返回是否可用与耗时
  testLlm: (b: { provider_id?: string; llm_api_base?: string; llm_api_key?: string; llm_model?: string }) =>
    request('POST', '/api/user/settings/test-llm', b),
  // 多服务商模型配置管理（类似 ZCode：多配置档 + 拉取模型 + 一键切换）
  providers: () => request('GET', '/api/user/providers'),
  saveProvider: (b: {
    id?: string; name: string; api_base: string; api_key?: string;
    models: string[]; activate?: boolean
  }) => request('POST', '/api/user/providers', b),
  deleteProvider: (id: string) => request('DELETE', `/api/user/providers/${encodeURIComponent(id)}`),
  activateProvider: (provider_id: string, model: string) =>
    request('POST', '/api/user/providers/activate', { provider_id, model }),
  fetchProviderModels: (b: { provider_id?: string; api_base?: string; api_key?: string }) =>
    request('POST', '/api/user/providers/fetch-models', b),
  // 手机 / 群机器人 Webhook 测试推送
  testWebhook: (webhook_url: string) =>
    request('POST', '/api/user/settings/test-webhook', { webhook_url }),

  // 数据由用户自己做主：全部打包带走、清空对话、注销账号、演示账号恢复初始数据
  exportBackup: () => api.exportFile('/api/export/backup.zip', `zhinan-echo-backup-${new Date().toISOString().slice(0, 10)}.zip`),
  deleteChatHistory: () => request('DELETE', '/api/user/chat-history'),
  deleteAccount: (password: string) => request('DELETE', '/api/user/account', { password }),
  resetDemo: () => request('POST', '/api/user/reset-demo'),
}

/** 把 blob 保存成文件 */
async function saveBlob(blob: Blob, filename: string) {
  if (isAndroidApp()) {
    await saveAndroidFile(blob, filename)
    return
  }
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function authHeaders() {
  return { Authorization: `Bearer ${token}` }
}
