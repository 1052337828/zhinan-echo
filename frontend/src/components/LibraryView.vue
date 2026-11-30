<script setup lang="ts">
/**
 * 资料库：上传（自动解析 + 结构化标签 + 语义索引）→ 搜索 / 筛选 → 预览 / 编辑标签 / 批量管理 → 导出。
 *
 * 几个要点：
 *  - 列表接口支持 q / type / status / course_id 筛选；「全部」上的数字始终是资料总数，不随筛选变；
 *  - 预览和下载都先换一张 10 分钟有效的票据链接（不把登录令牌放进 URL），过期前自动换新的；
 *  - Word 预览把 .docx 转成 HTML，转出来的内容只按白名单净化后才渲染；
 *  - 上传是逐个文件给结果；文件名里带截止时间的，会问一句要不要加进 DDL 看板。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import { broadcast, onNavigate, onRefresh, takeNavigation } from './echoBus'
import { copyText, fmtDT, fmtSize, statusOf } from './viewUtils'
import PdfViewer from './PdfViewer.vue'
import SlideViewer from './SlideViewer.vue'
import MarkdownViewer from './MarkdownViewer.vue'
import CourseSelect, { type CourseOption } from './CourseSelect.vue'
import CourseManagerDialog from './CourseManagerDialog.vue'
import { renderDocxFromUrl } from '../utils/docxPreview'
import '../views/features.css'

const SOURCE = 'LibraryView'
const TYPES = ['课件', '试题', '笔记', '论文', '资料']
const NEW_COURSE = '__new__'
const TICKET_REFRESH_MS = 8 * 60 * 1000     // 票据 10 分钟有效，过 8 分钟就提前换一张
const REPARSE_KEY = 'echo_reparse_unavailable'

type FFile = {
  id: number
  filename: string
  file_type: string
  size?: number
  size_kb?: number
  course_id: number | null
  course: string
  type?: string
  keywords?: string[]
  sections?: any[]
  tags?: { type?: string; keywords?: string[]; sections?: any[] }
  chunk_count: number
  status: string
  error: string
  created_at?: string
  outline?: any[]
  content?: string
  content_preview?: string
  has_file?: boolean
}

// 字段访问：接口把标签放在 tags 里（旧版是平铺的），两种都认
const typeOf = (f: any): string => f?.tags?.type || f?.type || ''
const keywordsOf = (f: any): string[] => {
  const k = f?.tags?.keywords ?? f?.keywords
  return Array.isArray(k) ? k.filter(x => typeof x === 'string' && x) : []
}
const sectionsOf = (f: any): any[] => {
  const s = f?.tags?.sections ?? f?.sections
  return Array.isArray(s) ? s : []
}
const outlineOf = (f: any): any[] => (Array.isArray(f?.outline) ? f.outline : [])
const titleOf = (sec: any): string => (typeof sec === 'string' ? sec : (sec?.title || sec?.name || ''))
const extOf = (f: any): string => {
  const raw = String(f?.file_type || '').toLowerCase()
  if (raw && raw !== 'img') return raw
  const ext = String(f?.filename || '').split('.').pop()?.toLowerCase() || ''
  return raw === 'img' ? (ext || 'img') : ext
}
const isPdf = (f: any) => extOf(f) === 'pdf'
const isImage = (f: any) => ['jpg', 'jpeg', 'png', 'gif', 'webp', 'img'].includes(extOf(f))
const isMarkdown = (f: any) => ['md', 'markdown'].includes(extOf(f))
const isTextLike = (f: any) => ['txt', 'text', 'md', 'markdown'].includes(extOf(f))
const isDocx = (f: any) => extOf(f) === 'docx'
const isPresentation = (f: any) => ['ppt', 'pptx'].includes(extOf(f))
const canInlinePreview = (f: any) => isPdf(f) || isImage(f) || isTextLike(f) || isDocx(f) || isPresentation(f)

function extLabel(f: any): string {
  const e = extOf(f).toUpperCase()
  return (e || 'FILE').slice(0, 4)
}

function sessionGet(key: string): string {
  try { return sessionStorage.getItem(key) || '' } catch { return '' }
}
function sessionSet(key: string, value: string) {
  try { sessionStorage.setItem(key, value) } catch { /* 隐私模式下不可用，忽略 */ }
}
const short = (s: string) => (s && s.length > 24 ? `${s.slice(0, 22)}…` : s || '')

// ---------- 列表与筛选 ----------

const files = ref<FFile[]>([])
const allCount = ref(0)            // 资料总数（「全部」上显示的数字）
const summary = ref<{ total?: number; courses?: any[]; types?: any[]; statuses?: any[] }>({})
const serverFiltered = ref(true)   // 接口是否已经按 q / type / status 筛过（没有 summary 的旧接口只会在本地筛）
const courses = ref<any[]>([])     // 用户的全部课程（上传、编辑时选）
const loading = ref(false)
const loaded = ref(false)
const loadError = ref('')
let loadSeq = 0
let coursesLoaded = false

const q = ref('')                  // 输入框里的文字，停顿 300ms 后才真正去搜
const query = ref('')
const typeFilter = ref('')
const statusFilter = ref('')
const courseFilter = ref<number | 'none' | null>(null)     // 'none' = 未分类

let debounce: any = null
watch(q, () => {
  clearTimeout(debounce)
  debounce = setTimeout(() => { query.value = q.value.trim(); load() }, 300)
})
function searchNow() {
  clearTimeout(debounce)
  query.value = q.value.trim()
  load()
}
function searchKeyword(k: string) {
  q.value = k
  searchNow()
}

const hasFilters = computed(() => !!(query.value || typeFilter.value || statusFilter.value || courseFilter.value !== null))

function localFilter(list: FFile[]): FFile[] {
  const kw = query.value.toLowerCase()
  return list.filter(f => {
    if (typeFilter.value && typeOf(f) !== typeFilter.value) return false
    if (statusFilter.value && (f.status || 'ready') !== statusFilter.value) return false
    if (courseFilter.value === 'none' && f.course_id != null) return false
    if (kw) {
      const hay = [f.filename, f.course, typeOf(f), ...keywordsOf(f), ...sectionsOf(f).map(titleOf), f.content_preview || '']
        .join('\n').toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
}

const typeChips = computed(() => {
  const counts: Record<string, number> = {}
  const names = [...TYPES]
  for (const t of summary.value.types || []) {
    if (!t?.name) continue
    counts[t.name] = t.count
    if (!names.includes(t.name)) names.push(t.name)
  }
  return [{ value: '', label: '全部', count: allCount.value }, ...names.map(n => ({ value: n, label: n, count: counts[n] ?? null }))]
})
const statusChips = computed(() => {
  const counts: Record<string, number> = {}
  for (const s of summary.value.statuses || []) if (s?.name) counts[s.name] = s.count
  const base = [
    { value: '', label: '全部', count: allCount.value },
    { value: 'ready', label: '已解析', count: counts.ready ?? null },
    { value: 'failed', label: '解析失败', count: counts.failed ?? null },
  ]
  for (const s of summary.value.statuses || []) {
    if (s?.name && !['ready', 'failed'].includes(s.name)) {
      base.push({ value: s.name, label: s.name === 'parsing' ? '解析中' : s.name, count: s.count })
    }
  }
  return base
})
const courseOptions = computed(() => {
  // 优先用列表接口顺带返回的课程统计；旧接口没有 summary 时退回到课程接口里的资料数
  const src = (summary.value.courses && summary.value.courses.length)
    ? summary.value.courses.filter(c => c?.name).map(c => ({ id: c.id, name: c.name, count: c.count ?? 0 }))
    : courses.value.filter(c => (c.file_count || 0) > 0).map(c => ({ id: c.id, name: c.name, count: c.file_count }))
  const list: { value: number | 'none'; name: string; count: number }[] = []
  for (const c of src) list.push({ value: c.id == null ? 'none' : c.id, name: c.id == null ? '未分类' : c.name, count: c.count })
  return list
})

async function load() {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  const courseId = typeof courseFilter.value === 'number' ? courseFilter.value : undefined
  try {
    const [f, c] = await Promise.all([
      api.files(courseId, { q: query.value || undefined, type: typeFilter.value || undefined, status: statusFilter.value || undefined }),
      coursesLoaded ? Promise.resolve(null) : api.courses().catch(() => null),
    ])
    if (seq !== loadSeq) return                 // 已经有更新的一次请求，丢弃这次的结果
    const raw: FFile[] = Array.isArray(f?.items) ? f.items : []
    serverFiltered.value = !!f && typeof f === 'object' && 'summary' in f
    if (f?.summary && typeof f.summary === 'object') summary.value = f.summary
    if (!hasFilters.value) allCount.value = typeof f?.total === 'number' ? f.total : raw.length
    if (typeof summary.value.total === 'number') allCount.value = summary.value.total
    files.value = serverFiltered.value ? raw : localFilter(raw)
    // 选中的课程已经没有资料了（被移走或删除）：取消这个筛选
    if (courseFilter.value !== null && !courseOptions.value.some(o => o.value === courseFilter.value)) courseFilter.value = null
    // 批量选择只保留还在列表里的
    const ids = new Set(files.value.map(x => x.id))
    for (const id of Array.from(selected.value)) if (!ids.has(id)) selected.value.delete(id)
    if (c?.items) { courses.value = c.items; coursesLoaded = true }
  } catch {
    if (seq === loadSeq) loadError.value = '资料列表加载失败，请稍后重试'
  } finally {
    if (seq === loadSeq) { loading.value = false; loaded.value = true }
  }
}

function clearFilters() {
  q.value = ''
  query.value = ''
  typeFilter.value = ''
  statusFilter.value = ''
  courseFilter.value = null
  load()
}

// ---------- 上传 ----------

const uploading = ref(false)
type UploadEntry = {
  filename: string
  status: 'pending' | 'working' | 'ready' | 'duplicate' | 'failed'
  error?: string
}
const uploadEntries = ref<UploadEntry[]>([])
const uploadFinished = computed(() => uploadEntries.value.filter(entry => entry.status !== 'pending' && entry.status !== 'working').length)
const uploadLabels = { pending: '等待上传', working: '上传并解析中', ready: '已入库', duplicate: '重复资料', failed: '未能入库' }
const uploadCourse = ref<number | null>(null)
const dragOver = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

function pickFiles() {
  if (!uploading.value) fileInput.value?.click()
}
function onFileInput(e: Event) {
  const t = e.target as HTMLInputElement
  const list = Array.from(t.files || [])
  t.value = ''
  upload(list)
}
function onDrop(e: DragEvent) {
  dragOver.value = false
  const list = Array.from(e.dataTransfer?.files || [])
  if (list.length) upload(list)
}

/** 结果里的「重复文件」：新版接口用 status，旧版只有一句提示文字 */
const isDuplicate = (r: any) => r?.status === 'duplicate' || r?.duplicate === true || /重复|已存在|已经有这份文件|相同/.test(r?.error || '')

function reportResults(results: any[]) {
  const ok = results.filter(r => r?.ok)
  const dup = results.filter(r => !r?.ok && isDuplicate(r))
  const bad = results.filter(r => !r?.ok && !isDuplicate(r))
  const MAX = 5
  ok.slice(0, MAX).forEach(r => ElMessage.success({ message: `「${short(r.filename)}」已解析归档`, duration: 2200 }))
  if (ok.length > MAX) ElMessage.success({ message: `另有 ${ok.length - MAX} 份资料已解析归档`, duration: 2500 })
  bad.slice(0, MAX).forEach(r => ElMessage.error({ message: `「${short(r.filename)}」未能入库：${r.error || '未知原因'}`, duration: 5500 }))
  if (bad.length > MAX) ElMessage.error({ message: `另有 ${bad.length - MAX} 份资料未能入库`, duration: 5500 })
  return { ok, dup, bad }
}

async function upload(list: File[], force = false, courseId = uploadCourse.value) {
  if (!list.length) return
  if (uploading.value) return ElMessage.info('上一批资料还在解析，请稍候')
  uploading.value = true
  const startIndex = force ? uploadEntries.value.length : 0
  uploadEntries.value.splice(startIndex, uploadEntries.value.length - startIndex,
    ...list.map(file => ({ filename: file.name, status: 'pending' as const })))
  const results: any[] = []
  try {
    // Each request has only one file, so a batch of individually valid files cannot hit the proxy's body limit.
    for (const [i, file] of list.entries()) {
      const entry = uploadEntries.value[startIndex + i]!
      entry.status = 'working'
      const form = new FormData()
      form.append('files', file)
      if (courseId) form.append('course_id', String(courseId))
      if (force) form.append('allow_duplicate', '1')
      try {
        const data = await api.upload('/api/files/upload', form)
        const result = data?.results?.[0]
        if (!result) throw new Error('服务器没有返回上传结果')
        results.push(result)
        entry.status = result.ok ? 'ready' : isDuplicate(result) ? 'duplicate' : 'failed'
        entry.error = result.error
      } catch (error: any) {
        const message = statusOf(error) === 413 ? '文件超过服务器的上传大小限制' : error?.message || '上传失败，请重试'
        entry.status = 'failed'
        entry.error = message
      }
    }
  } finally {
    uploading.value = false
  }

  if (!results.length) return
  const { dup } = reportResults(results)
  await handleDdlHints(results)
  coursesLoaded = false
  await load()
  broadcast('files', SOURCE)

  // 已经在资料库里的文件：问一次要不要仍然添加
  if (dup.length && !force) {
    const names = dup.slice(0, 3).map(r => `《${short(r.filename)}》`).join('、') + (dup.length > 3 ? ` 等 ${dup.length} 份` : '')
    try {
      await ElMessageBox.confirm(`${names}已经在资料库里了，仍然再添加一份吗？`, '发现重复资料', {
        type: 'warning', confirmButtonText: '仍然添加', cancelButtonText: '跳过',
      })
    } catch { return }
    const again = dup.map(r => list.find(f => f.name === r.filename)).filter((f): f is File => !!f)
    if (again.length) upload(again, true, courseId)
  }
}

/** 文件名里带截止时间的（如「算法作业-0820截止.pdf」）：问一句要不要加进 DDL 看板 */
async function handleDdlHints(results: any[]) {
  let added = false
  for (const r of results) {
    const h = r?.ddl_hint
    if (!r?.ok || !h?.title || !h?.due_at) continue
    try {
      await ElMessageBox.confirm(`文件名里检测到截止时间：《${h.title}》${fmtDT(h.due_at)}。加入 DDL 看板吗？`, '发现截止时间', {
        type: 'info', confirmButtonText: '加入 DDL 看板', cancelButtonText: '不用了',
      })
    } catch { continue }                 // 不加
    try {
      await api.addDdl({
        title: h.title, due_at: h.due_at,
        detail: `来自资料：${r.filename}`,
        course_id: r.file?.course_id ?? undefined,
      })
      added = true
      ElMessage.success(`已加入看板：《${h.title}》`)
    } catch { /* api 层已提示（比如这个时间已经过去） */ }
  }
  if (added) broadcast('ddl', SOURCE)
}

// ---------- 详情抽屉 ----------

const detail = ref<any>(null)
const showDetail = ref(false)
const detailLoading = ref(false)
const detailTab = ref('preview')
const ticketLoading = ref(false)
const previewSrc = ref('')
const downloadSrc = ref('')
let ticketAt = 0
const previewError = ref('')
const rawText = ref('')
const textLoading = ref(false)
const docxHtml = ref('')
const docxLoading = ref(false)
const docxError = ref('')
const showAllContent = ref(false)
const downloadingId = ref<number | null>(null)

const contentLen = computed(() => (detail.value?.content || '').length)
const contentShown = computed(() => {
  const c = detail.value?.content || ''
  return showAllContent.value ? c : c.slice(0, 3000)
})
async function copyRawText() {
  const ok = await copyText(rawText.value || '')
  if (ok) ElMessage.success('已复制原文')
}

async function openDetail(f: FFile) {
  previewError.value = ''
  docxHtml.value = ''
  docxError.value = ''
  rawText.value = ''
  previewSrc.value = ''
  downloadSrc.value = ''
  showAllContent.value = false
  detail.value = null                 // 先把抽屉打开显示「加载中」，详情回来后再填内容
  showDetail.value = true
  detailLoading.value = true
  try {
    detail.value = await api.fileDetail(f.id)
  } catch {
    detail.value = f                  // 详情拿不到时先用列表里的信息
  } finally { detailLoading.value = false }
  const d = detail.value
  detailTab.value = canInlinePreview(d) ? 'preview' : 'content'
  if (!isPresentation(d)) {
    await ensureTicket(true)
    loadPreviewFor(d)
  }
}

/** 换取预览 / 下载用的票据链接；离签发超过 8 分钟就重新换一张，免得看着看着过期 */
async function ensureTicket(force = false) {
  const id = detail.value?.id
  if (!id) return
  if (!force && previewSrc.value && Date.now() - ticketAt < TICKET_REFRESH_MS) return
  ticketLoading.value = true
  try {
    const [p, d] = await Promise.all([api.previewUrl(id), api.downloadUrl(id)])
    previewSrc.value = p
    downloadSrc.value = d
    ticketAt = Date.now()
  } catch {
    previewSrc.value = ''
    downloadSrc.value = ''
  } finally { ticketLoading.value = false }
}

function loadPreviewFor(d: any) {
  if (!d || !previewSrc.value) return
  if (isDocx(d)) loadDocxPreview()
  else if (isTextLike(d)) loadTextPreview()
}

watch(detailTab, (t) => {
  if (t !== 'preview' || !detail.value || isPresentation(detail.value)) return
  ensureTicket().then(() => loadPreviewFor(detail.value))
})

async function retryPreview() {
  previewError.value = ''
  docxError.value = ''
  await ensureTicket(true)
  loadPreviewFor(detail.value)
}

async function loadTextPreview() {
  rawText.value = ''
  textLoading.value = true
  try {
    const resp = await fetch(previewSrc.value)
    if (!resp.ok) throw new Error(String(resp.status))
    rawText.value = await resp.text()
  } catch {
    previewError.value = '原文加载失败，可以下载原文件查看'
  } finally { textLoading.value = false }
}

/** Word：按需加载 mammoth 转成 HTML → 白名单净化后渲染 */
async function loadDocxPreview() {
  docxLoading.value = true
  docxHtml.value = ''
  docxError.value = ''
  try {
    docxHtml.value = await renderDocxFromUrl(previewSrc.value)
  } catch {
    docxError.value = '这份 Word 文档暂时没法在浏览器里排版预览'
  } finally { docxLoading.value = false }
}

function onDrawerClosed() {
  detail.value = null
  previewSrc.value = ''
  downloadSrc.value = ''
  docxHtml.value = ''
  rawText.value = ''
}

async function download(f: FFile) {
  downloadingId.value = f.id
  try {
    await api.downloadFile(f.id, f.filename)
  } catch { /* api 层已提示 */ } finally { downloadingId.value = null }
}

// ---------- 重新解析 / 删除 ----------

const reparsingId = ref<number | null>(null)
const reparseOff = ref(sessionGet(REPARSE_KEY) === '1')     // 接口不支持重新解析时，这次会话里不再显示按钮

async function reparse(f: FFile) {
  reparsingId.value = f.id
  try {
    const res = await api.patch(`/api/files/${f.id}`, { reparse: true })
    if (res?.status === 'ready') {
      ElMessage.success(`「${short(f.filename)}」已重新解析成功`)
      if (detail.value?.id === f.id) detail.value = await api.fileDetail(f.id).catch(() => detail.value)
    } else if (res?.status === 'failed') {
      ElMessage.warning('重新解析后仍然读不出正文，可以下载原文件检查，或删掉换一份再传')
    }
    await load()
    broadcast('files', SOURCE)
  } catch (e: any) {
    // 400 / 404 这类说明接口不认识这个操作：记住，之后不再显示按钮。别的错误 api 层已经提示过
    const st = statusOf(e)
    if (st !== null && [400, 404, 405, 422].includes(st)) {
      reparseOff.value = true
      sessionSet(REPARSE_KEY, '1')
    }
  } finally { reparsingId.value = null }
}

async function removeFile(f: FFile) {
  try {
    await ElMessageBox.confirm(`确定删除「${f.filename}」？它的索引与向量会一并移除，无法恢复。`, '删除资料', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
    })
  } catch { return }
  try {
    await api.deleteFile(f.id)
    ElMessage.success('已删除')
    if (detail.value?.id === f.id) showDetail.value = false
    await load()
    broadcast('files', SOURCE)
  } catch { /* api 层已提示 */ }
}

// ---------- 编辑标签 ----------

const editOpen = ref(false)
const editSaving = ref(false)
const editForm = ref({ id: 0, filename: '', course: null as number | string | null, type: '资料', keywords: [] as string[] })
const courseNew = ref('')

function openEdit(f: any) {
  editForm.value = {
    id: f.id,
    filename: f.filename,
    course: typeof f.course_id === 'number' ? f.course_id : null,
    type: TYPES.includes(typeOf(f)) ? typeOf(f) : '资料',
    keywords: keywordsOf(f).slice(0, 10),
  }
  courseNew.value = ''
  editOpen.value = true
}

/** 下拉框的值 → 接口要的字段：数字是已有课程，文字是新课程的名字 */
function resolveCourse(val: any, newName: string): { course_id?: number | null; course_name?: string } {
  if (val === NEW_COURSE) return { course_name: newName.trim() }
  if (typeof val === 'number') return { course_id: val }
  if (typeof val === 'string' && val.trim()) return { course_name: val.trim() }
  return { course_id: null }
}

async function saveEdit() {
  const f = editForm.value
  const course = resolveCourse(f.course, courseNew.value)
  if (course.course_name !== undefined && !course.course_name) return ElMessage.warning('请输入新课程的名字')
  editSaving.value = true
  try {
    await api.updateFile(f.id, {
      ...course,
      doc_type: f.type,
      keywords: f.keywords.map(k => String(k).trim()).filter(Boolean).slice(0, 10),
    })
    ElMessage.success('标签已更新，检索索引正在同步重建')
    editOpen.value = false
    if (course.course_name !== undefined) coursesLoaded = false
    if (detail.value?.id === f.id) detail.value = await api.fileDetail(f.id).catch(() => detail.value)
    await load()
    broadcast('files', SOURCE)
  } catch { /* api 层已提示 */ } finally { editSaving.value = false }
}

// ---------- 批量 ----------

const batchMode = ref(false)
const selected = ref(new Set<number>())
const batchBusy = ref(false)
const batchStatus = ref('')
const moveOpen = ref(false)
const moveForm = ref({ course: null as number | string | null })
const moveNew = ref('')

const selectedFiles = computed(() => files.value.filter(f => selected.value.has(f.id)))
const selectedCount = computed(() => selectedFiles.value.length)
const allSelected = computed(() => files.value.length > 0 && files.value.every(f => selected.value.has(f.id)))
const someSelected = computed(() => selectedCount.value > 0 && !allSelected.value)

function toggleSelect(id: number, on: boolean) {
  on ? selected.value.add(id) : selected.value.delete(id)
}
function toggleAll(on: boolean) {
  files.value.forEach(f => toggleSelect(f.id, on))
}
function exitBatch() {
  batchMode.value = false
  selected.value.clear()
}

async function batchDelete() {
  const list = selectedFiles.value
  try {
    await ElMessageBox.confirm(`确定删除选中的 ${list.length} 份资料？它们的索引与向量会一并移除，无法恢复。`, '批量删除', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
    })
  } catch { return }
  batchBusy.value = true
  let done = 0
  const failed: string[] = []
  try {
    for (const [i, f] of list.entries()) {
      batchStatus.value = `正在删除 ${i + 1}/${list.length}：${short(f.filename)}`
      try { await api.deleteFile(f.id); done++ } catch { failed.push(f.filename) }
    }
  } finally { batchBusy.value = false }
  if (failed.length) ElMessage.warning(`已删除 ${done} 份，${failed.length} 份没能删除`)
  else ElMessage.success(`已删除 ${done} 份资料`)
  selected.value.clear()
  await load()
  broadcast('files', SOURCE)
}

function openBatchMove() {
  moveForm.value = { course: null }
  moveNew.value = ''
  moveOpen.value = true
}

async function batchMove() {
  const list = selectedFiles.value
  const course = resolveCourse(moveForm.value.course, moveNew.value)
  if (course.course_name !== undefined && !course.course_name) return ElMessage.warning('请输入新课程的名字')
  batchBusy.value = true
  let done = 0
  const failed: string[] = []
  try {
    for (const [i, f] of list.entries()) {
      batchStatus.value = `正在移动 ${i + 1}/${list.length}：${short(f.filename)}`
      try { await api.updateFile(f.id, course); done++ } catch { failed.push(f.filename) }
    }
  } finally { batchBusy.value = false }
  if (failed.length) ElMessage.warning(`已移动 ${done} 份，${failed.length} 份没能移动`)
  else ElMessage.success(`已把 ${done} 份资料移动到「${course.course_name || courses.value.find(c => c.id === course.course_id)?.name || '未分类'}」`)
  moveOpen.value = false
  selected.value.clear()
  coursesLoaded = false
  await load()
  broadcast('files', SOURCE)
}

// ---------- 导出 ----------

const exporting = ref(false)
async function onExport(cmd: string) {
  exporting.value = true
  try {
    if (cmd === 'csv') {
      await api.exportFile('/api/export/files.csv', 'zhinan-echo-files.csv')
      ElMessage.success('资料目录已导出为 CSV，可以用 Excel 打开')
    } else if (cmd === 'md') {
      await api.exportFile('/api/export/files.md', 'zhinan-echo-files.md')
      ElMessage.success('资料目录已导出为 Markdown')
    }
  } catch { /* api 层已提示 */ } finally { exporting.value = false }
}

const courseMgrOpen = ref(false)

// ---------- 站内新建 Markdown 笔记 ----------
const noteOpen = ref(false)
const noteSaving = ref(false)
const noteForm = ref({ title: '', course_id: null as number | null, doc_type: '笔记', content: '' })

function openNewNote() {
  const defaultCourse = typeof courseFilter.value === 'number'
    ? courseFilter.value
    : (uploadCourse.value ?? null)
  noteForm.value = { title: '', course_id: defaultCourse, doc_type: '笔记', content: '' }
  noteOpen.value = true
}

async function saveNewNote() {
  const title = noteForm.value.title.trim()
  const content = noteForm.value.content.trim()
  if (!title) return ElMessage.warning('请填写笔记标题')
  if (!content) return ElMessage.warning('请填写笔记内容')
  noteSaving.value = true
  try {
    const res = await api.createNote({
      title,
      content,
      course_id: noteForm.value.course_id,
      doc_type: noteForm.value.doc_type || '笔记',
    })
    ElMessage.success(`笔记《${res?.file?.filename || title}》已入库并建立检索索引`)
    noteOpen.value = false
    coursesLoaded = false
    await load()
    broadcast('files', SOURCE)
    broadcast('courses', SOURCE)
  } catch { /* api 层已提示 */ } finally {
    noteSaving.value = false
  }
}

function onCourseCreated(c: CourseOption) {
  if (!courses.value.some(x => x.id === c.id)) {
    courses.value = [...courses.value, c]
  }
}

function onCoursesChanged() {
  coursesLoaded = false
  load()
}

async function applyNav(nav: ReturnType<typeof takeNavigation>) {
  if (!nav) return
  if (nav.action === 'manage-courses') {
    courseMgrOpen.value = true
  } else if (nav.fileId) {
    const hit = files.value.find(f => f.id === nav.fileId)
    if (hit) {
      openDetail(hit)
    } else {
      try {
        const d = await api.fileDetail(nav.fileId)
        if (d?.id) openDetail(d)
      } catch { /* ignore */ }
    }
  }
}

// 对话或课程管理等别的地方改了资料 / 课程时重新拉列表
onRefresh(SOURCE, ['files', 'courses'], () => {
  coursesLoaded = false
  load()
})
onNavigate('library', async (nav) => {
  if (nav.courseId) {
    courseFilter.value = nav.courseId
    uploadCourse.value = nav.courseId
  }
  await load()
  await applyNav(nav)
})
onMounted(async () => {
  const nav = takeNavigation('library')
  if (nav?.courseId) {
    courseFilter.value = nav.courseId
    uploadCourse.value = nav.courseId
  }
  await load()
  await applyNav(nav)
})
</script>

<template>
  <div class="lib-wrap fx-scope fx-touch">
    <!-- 上传区 -->
    <div class="upload" :class="{ drag: dragOver }" role="button" tabindex="0"
         aria-label="上传资料：点击选择文件，或把文件拖到这里"
         @click="pickFiles" @keydown.enter="pickFiles"
         @dragover.prevent="dragOver = true" @dragleave="dragOver = false" @drop.prevent="onDrop">
      <input ref="fileInput" type="file" multiple hidden
             accept=".pdf,.doc,.docx,.ppt,.pptx,.txt,.text,.md,.markdown,.jpg,.jpeg,.png" @change="onFileInput" />
      <el-icon :size="18" class="up-icon" :class="{ 'is-loading': uploading }">
        <Loading v-if="uploading" />
        <UploadFilled v-else />
      </el-icon>
      <div class="up-text">
        <b>{{ uploading ? `正在处理 ${uploadFinished} / ${uploadEntries.length} 份资料` : '拖拽资料到这里，或点击选择文件' }}</b>
        <p>支持 PDF / Word / PPT / TXT / Markdown / 图片 · 逐文件解析并建立索引</p>
      </div>
      <div class="up-target" @click.stop @keydown.stop>
        <span class="fx-hint">上传到</span>
        <div class="up-target-sel">
          <CourseSelect
            v-model="uploadCourse"
            :courses="courses"
            placeholder="自动归类 / 新建"
            @created="onCourseCreated"
          />
        </div>
      </div>
      <el-button type="primary" :loading="uploading" @click.stop="pickFiles">
        {{ uploading ? '解析入库中…' : '选择文件' }}
      </el-button>
    </div>

    <div v-if="uploadEntries.length" class="upload-results fx-panel" aria-label="上传记录">
      <div class="upload-results-head">
        <b>上传记录</b>
        <span role="status">{{ uploadFinished }} / {{ uploadEntries.length }} 份已处理</span>
        <el-button v-if="!uploading" text size="small" @click="uploadEntries = []">清除记录</el-button>
      </div>
      <ul>
        <li v-for="(entry, index) in uploadEntries" :key="index">
          <span class="upload-filename" :title="entry.filename">{{ entry.filename }}</span>
          <strong :class="`upload-${entry.status}`">{{ uploadLabels[entry.status] }}</strong>
          <span v-if="entry.error" class="upload-error">{{ entry.error }}</span>
        </li>
      </ul>
    </div>

    <!-- 搜索 + 筛选 -->
    <div class="lib-toolbar fx-panel">
      <div class="row">
        <el-input v-model="q" clearable placeholder="搜索文件名、章节或关键词" class="search" aria-label="搜索资料"
                  @keyup.enter="searchNow" @clear="searchNow">
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select v-model="courseFilter" clearable placeholder="全部课程" class="course-sel" aria-label="按课程筛选"
                   popper-class="fx-popper" @change="load">
          <el-option v-for="c in courseOptions" :key="String(c.value)" :label="`${c.name}（${c.count}）`" :value="c.value" />
        </el-select>
        <div class="fx-grow" />
        <el-icon v-if="loading && loaded" class="is-loading refreshing" aria-label="正在刷新">
          <Loading />
        </el-icon>
        <span v-if="loaded" class="count fx-hint">共 {{ allCount }} 份</span>
        <el-button text @click="openNewNote">新建笔记</el-button>
        <el-button text @click="courseMgrOpen = true">课程管理</el-button>
        <el-button text :type="batchMode ? 'primary' : 'default'" @click="batchMode ? exitBatch() : (batchMode = true)">
          {{ batchMode ? '退出批量' : '批量管理' }}
        </el-button>
        <el-dropdown trigger="click" @command="onExport">
          <el-button :loading="exporting" aria-label="导出资料目录" title="导出资料目录">
            <el-icon><Download /></el-icon><span>导出</span>
            <el-icon class="el-icon--right"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="csv">资料目录（CSV）</el-dropdown-item>
              <el-dropdown-item command="md">资料目录（Markdown）</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
      <div class="row chips">
        <div class="chip-group" role="group" aria-label="按类型筛选">
          <button v-for="t in typeChips" :key="t.value" type="button" class="chip"
                  :class="{ on: typeFilter === t.value }" :aria-pressed="typeFilter === t.value"
                  @click="typeFilter = typeFilter === t.value ? '' : t.value; load()">
            {{ t.label }}<span v-if="t.count !== null" class="chip-n">{{ t.count }}</span>
          </button>
        </div>
        <span class="chip-sep" aria-hidden="true"></span>
        <div class="chip-group" role="group" aria-label="按解析状态筛选">
          <button v-for="s in statusChips" :key="s.value" type="button" class="chip"
                  :class="{ on: statusFilter === s.value, warn: s.value === 'failed' }" :aria-pressed="statusFilter === s.value"
                  @click="statusFilter = statusFilter === s.value ? '' : s.value; load()">
            {{ s.label }}<span v-if="s.count !== null" class="chip-n">{{ s.count }}</span>
          </button>
        </div>
      </div>
    </div>

    <!-- 批量操作条 -->
    <div v-if="batchMode" class="batch-bar">
      <el-checkbox :model-value="allSelected" :indeterminate="someSelected" aria-label="全选当前列表"
                   @change="(v: any) => toggleAll(!!v)">全选当前列表</el-checkbox>
      <span class="fx-hint">已选 {{ selectedCount }} 项</span>
      <div class="fx-grow" />
      <el-button size="small" text :disabled="!selectedCount" @click="openBatchMove">移动到课程</el-button>
      <el-button size="small" text type="danger" :disabled="!selectedCount" @click="batchDelete">批量删除</el-button>
      <el-button size="small" text aria-label="退出批量模式" title="退出批量模式" @click="exitBatch">
        <el-icon><Close /></el-icon>
      </el-button>
    </div>

    <!-- 资料列表 -->
    <div v-if="!loaded" class="file-panel fx-panel">
      <div v-for="i in 4" :key="i" class="file-row skel-row">
        <el-skeleton animated>
          <template #template>
            <div class="skel-head">
              <el-skeleton-item variant="text" style="width:44px" />
              <el-skeleton-item variant="text" style="width:34%" />
            </div>
            <el-skeleton-item variant="text" style="width:62%" />
          </template>
        </el-skeleton>
      </div>
    </div>

    <div v-else-if="loadError" class="fx-panel fx-state" role="alert">
      <el-icon class="state-icon" :size="20"><Warning /></el-icon>
      <div class="fx-state-title">{{ loadError }}</div>
      <div class="fx-actions"><el-button @click="load()">重新加载</el-button></div>
    </div>

    <div v-else-if="!files.length && !hasFilters" class="fx-panel fx-state">
      <el-icon class="state-icon" :size="20"><FolderOpened /></el-icon>
      <div class="fx-state-title">资料库还是空的</div>
      <div class="fx-state-desc">上传第一份课件、试题或笔记，我会自动解析全文、打上「课程 / 类型 / 关键词 / 章节」标签，并建立可以语义检索的索引。</div>
      <div class="fx-actions">
        <el-button type="primary" @click="pickFiles">上传第一份资料</el-button>
        <el-button @click="openNewNote">新建 Markdown 笔记</el-button>
      </div>
    </div>

    <div v-else-if="!files.length" class="fx-panel fx-state">
      <el-icon class="state-icon" :size="20"><Search /></el-icon>
      <div class="fx-state-title">没有符合条件的资料</div>
      <div class="fx-state-desc">换个关键词，或者清除筛选条件再看看。</div>
      <div class="fx-actions"><el-button @click="clearFilters">清除筛选</el-button></div>
    </div>

    <div v-else class="file-panel fx-panel">
      <div v-for="f in files" :key="f.id" class="file-row"
           :class="{ selected: selected.has(f.id) }">
        <el-checkbox v-if="batchMode" class="f-check" :model-value="selected.has(f.id)"
                     :aria-label="`选择 ${f.filename}`" @change="(v: any) => toggleSelect(f.id, !!v)" />
        <span class="f-ext">{{ extLabel(f) }}</span>
        <div class="f-main">
          <div class="f-line">
            <button type="button" class="f-title" :title="f.filename" @click="openDetail(f)">{{ f.filename }}</button>
            <template v-if="f.status === 'failed'">
              <el-tooltip :content="f.error || '正文解析失败，暂时无法检索'" placement="top">
                <el-tag size="small" type="danger" effect="plain" class="f-status">未能解析正文</el-tag>
              </el-tooltip>
              <el-button v-if="!reparseOff" size="small" link type="primary" class="f-reparse"
                         :loading="reparsingId === f.id" @click="reparse(f)">重新解析</el-button>
            </template>
          </div>
          <div class="f-sub">
            <span class="f-course">{{ f.course || '未分类' }}</span>
            <span class="f-dot">·</span>
            <span class="f-type">{{ typeOf(f) || '资料' }}</span>
            <template v-for="k in keywordsOf(f).slice(0, 3)" :key="k">
              <span class="f-dot">·</span>
              <button type="button" class="f-kw" role="button" tabindex="0" title="搜索这个关键词"
                      @click="searchKeyword(k)" @keydown.enter="searchKeyword(k)">{{ k }}</button>
            </template>
            <span v-if="keywordsOf(f).length > 3" class="f-more">+{{ keywordsOf(f).length - 3 }}</span>
            <span class="f-dot">·</span>
            <span class="f-num">{{ fmtSize(f) }} · {{ f.chunk_count }} 块索引</span>
          </div>
        </div>
        <span class="f-actions">
          <el-button link size="small" @click="openDetail(f)">预览</el-button>
          <el-button link size="small" :loading="downloadingId === f.id" @click="download(f)">下载</el-button>
          <el-button link size="small" aria-label="编辑标签" title="编辑标签" @click="openEdit(f)">编辑标签</el-button>
          <el-button link size="small" class="act-danger" aria-label="删除" title="删除" @click="removeFile(f)">删除</el-button>
        </span>
      </div>
    </div>

    <CourseManagerDialog v-model="courseMgrOpen" @changed="onCoursesChanged" />

    <!-- 站内新建 Markdown 笔记 -->
    <el-dialog v-model="noteOpen" title="新建 Markdown 笔记" width="min(620px, 95vw)" align-center
               append-to-body :close-on-click-modal="false" class="fx-dialog fx-scope fx-touch">
      <el-form label-width="64" @submit.prevent="saveNewNote">
        <el-form-item label="标题" required>
          <el-input v-model="noteForm.title" placeholder="例如：数据结构-红黑树错题总结" maxlength="80" />
        </el-form-item>
        <el-form-item label="课程">
          <CourseSelect
            v-model="noteForm.course_id"
            :courses="courses"
            placeholder="选择课程或输入新建（可留空自动识别）"
            @created="onCourseCreated"
          />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="noteForm.doc_type" style="width: 100%" popper-class="fx-popper">
            <el-option v-for="t in TYPES" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="内容" required>
          <el-input
            v-model="noteForm.content"
            type="textarea"
            :rows="10"
            resize="vertical"
            placeholder="支持标准 Markdown 标题（# / ##）、列表、表格与代码块；保存后自动解析章节并建立检索索引。"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button text @click="noteOpen = false">取消</el-button>
          <el-button type="primary" :loading="noteSaving" @click="saveNewNote">保存并入库</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 详情抽屉 -->
    <el-drawer v-model="showDetail" :title="detail?.filename || '资料详情'" size="min(760px, 100vw)"
               append-to-body destroy-on-close class="fx-drawer fx-scope fx-touch lib-preview-drawer" @closed="onDrawerClosed">
      <div v-loading="detailLoading" class="detail">
        <template v-if="detail">
        <div class="detail-toolbar">
          <el-button link size="small" :loading="downloadingId === detail.id" @click="download(detail)">
            <el-icon><Download /></el-icon><span>下载原文件</span>
          </el-button>
          <el-button link size="small" @click="openEdit(detail)">
            <el-icon><EditPen /></el-icon><span>编辑标签</span>
          </el-button>
          <span class="fx-hint meta">{{ fmtSize(detail) }} · {{ detail.chunk_count }} 块索引 · {{ fmtDT(detail.created_at) }} 入库</span>
        </div>

        <div v-if="detail.status === 'failed'" class="detail-note" role="note">
          <el-icon class="note-icon" :size="15"><Warning /></el-icon>
          <div class="note-text">
            <p>这份资料的正文没能解析出来，暂时无法被检索，也不会进入知识树</p>
            <span class="note-detail">{{ detail.error || '解析时出了点问题' }}</span>
          </div>
          <el-button v-if="!reparseOff" size="small" link type="primary" :loading="reparsingId === detail.id" @click="reparse(detail)">重新解析</el-button>
        </div>

        <el-tabs v-model="detailTab" class="detail-tabs">
          <el-tab-pane label="预览" name="preview">
            <div class="preview-area" v-loading="ticketLoading" element-loading-text="正在获取预览链接…">
              <div v-if="previewError" class="pv-fallback">
                <el-icon class="pv-icon" :size="24"><Warning /></el-icon>
                <p>{{ previewError }}</p>
                <div class="fx-actions">
                  <el-button link type="primary" @click="retryPreview">重试</el-button>
                  <el-button link @click="detailTab = 'content'">查看解析文本</el-button>
                </div>
              </div>
              <SlideViewer v-else-if="isPresentation(detail)" :key="detail.id" :file-id="detail.id" :detail="detail" />
              <template v-else-if="previewSrc">
                <PdfViewer
                  v-if="isPdf(detail)"
                  :url="previewSrc"
                  height="68vh"
                  show-text-fallback
                  @fallback-text="detailTab = 'content'"
                />
                <img v-else-if="isImage(detail)" :src="previewSrc" :alt="detail.filename" class="preview-img"
                     @error="previewError = '图片加载失败，可以下载原文件查看'" />
                <div v-else-if="isTextLike(detail)" class="preview-text-wrap">
                  <div v-if="textLoading" class="pv-loading">正在读取原文…</div>
                  <MarkdownViewer
                    v-else-if="isMarkdown(detail)"
                    :content="rawText"
                    height="68vh"
                    :truncated="rawText.length >= 200000"
                  />
                  <template v-else>
                    <div class="txt-bar">
                      <span>纯文本预览</span>
                      <button type="button" class="txt-copy" @click="copyRawText">复制原文</button>
                    </div>
                    <pre class="preview-text">{{ rawText }}</pre>
                    <div v-if="rawText.length >= 200000" class="fx-hint pv-more">内容较长，只显示前 20 万字；完整内容请下载原文件。</div>
                  </template>
                </div>
                <div v-else-if="isDocx(detail)" class="docx-preview">
                  <div v-if="docxLoading" class="pv-loading">正在排版 Word 文档…</div>
                  <div v-else-if="docxError" class="pv-fallback">
                    <el-icon class="pv-icon" :size="24"><Document /></el-icon>
                    <p>{{ docxError }}</p>
                    <el-button link @click="detailTab = 'content'">查看解析文本</el-button>
                  </div>
                  <div v-else class="docx-html" v-html="docxHtml"></div>
                </div>
                <div v-else class="pv-fallback">
                  <el-icon class="pv-icon" :size="24"><Document /></el-icon>
                  <p>{{ detail.file_type || '这个' }} 格式暂不支持在浏览器里预览</p>
                  <div class="fx-actions">
                    <el-button link type="primary" :loading="downloadingId === detail.id" @click="download(detail)">下载原文件</el-button>
                    <el-button link @click="detailTab = 'content'">查看解析文本</el-button>
                  </div>
                </div>
              </template>
            </div>
          </el-tab-pane>

          <el-tab-pane label="解析文本" name="content">
            <div v-if="!detail.content" class="pv-fallback"><p>这份资料没有解析出正文。</p></div>
            <template v-else>
              <div class="content-preview">{{ contentShown }}{{ contentLen > 3000 && !showAllContent ? '\n\n…' : '' }}</div>
              <el-button v-if="contentLen > 3000 && !showAllContent" text type="primary" @click="showAllContent = true">
                显示全部（共 {{ contentLen }} 字）
              </el-button>
            </template>
          </el-tab-pane>

          <el-tab-pane label="结构化标签" name="tags">
            <div class="tags-grid">
              <div class="tag-row">
                <span class="tag-label">课程</span>
                <span class="tag-val">{{ detail.course || '未分类' }}</span>
              </div>
              <div class="tag-row">
                <span class="tag-label">类型</span>
                <span class="tag-val">{{ typeOf(detail) || '未分类' }}</span>
              </div>
              <div class="tag-row">
                <span class="tag-label">关键词</span>
                <span class="tag-val tags">
                  <template v-for="(k, i) in keywordsOf(detail)" :key="k">
                    <span v-if="i" class="sep">·</span>
                    <button type="button" class="kw-link" role="button" tabindex="0" title="搜索这个关键词"
                            @click="searchKeyword(k); showDetail = false" @keydown.enter="searchKeyword(k); showDetail = false">{{ k }}</button>
                  </template>
                  <span v-if="!keywordsOf(detail).length" class="fx-hint">还没有关键词，点「编辑标签」补几个</span>
                </span>
              </div>
              <div class="tag-row">
                <span class="tag-label">章节</span>
                <span class="tag-val tags">
                  <template v-for="(s, i) in (sectionsOf(detail).length ? sectionsOf(detail) : outlineOf(detail)).slice(0, 30)" :key="i">
                    <span v-if="i" class="sep">·</span>
                    <span class="sec-item">{{ titleOf(s) }}</span>
                  </template>
                  <span v-if="!sectionsOf(detail).length && !outlineOf(detail).length" class="fx-hint">没有识别出章节结构</span>
                </span>
              </div>
              <div class="tag-row">
                <span class="tag-label">其它</span>
                <span class="tag-val fx-hint">{{ fmtSize(detail) }} · {{ detail.chunk_count }} 个索引块 · {{ detail.status === 'failed' ? '正文解析失败' : '已解析并可检索' }}</span>
              </div>
            </div>
            <div class="tags-ops">
              <el-button link type="primary" size="small" @click="openEdit(detail)">修改这些标签</el-button>
            </div>
          </el-tab-pane>
        </el-tabs>
        </template>
      </div>
    </el-drawer>

    <!-- 编辑标签 -->
    <el-dialog v-model="editOpen" :title="`编辑标签 · ${editForm.filename}`" width="min(480px, 94vw)" align-center
               append-to-body :close-on-click-modal="false" class="fx-dialog fx-scope fx-touch">
      <el-form label-width="64" @submit.prevent="saveEdit">
        <el-form-item label="课程">
          <el-select v-model="editForm.course" filterable clearable placeholder="选择课程，或输入新课程名" style="width: 100%" popper-class="fx-popper">
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
            <el-option :value="NEW_COURSE" label="＋ 新建课程…" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="editForm.course === NEW_COURSE" label="新课程">
          <el-input v-model="courseNew" placeholder="输入课程名，如：数据结构" maxlength="40" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="editForm.type" style="width: 100%" popper-class="fx-popper">
            <el-option v-for="t in TYPES" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="关键词">
          <el-select v-model="editForm.keywords" multiple filterable allow-create default-first-option
                     :multiple-limit="10" :reserve-keyword="false" placeholder="输入后回车添加，最多 10 个" style="width: 100%" popper-class="fx-popper">
            <el-option v-for="k in editForm.keywords" :key="k" :label="k" :value="k" />
          </el-select>
        </el-form-item>
        <div class="fx-hint form-hint">标签越准确，检索和复习计划的章节划分就越准。改动保存后，这份资料的索引会自动重建。</div>
      </el-form>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button @click="editOpen = false">取消</el-button>
          <el-button type="primary" :loading="editSaving" @click="saveEdit">保存</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 批量移动 -->
    <el-dialog v-model="moveOpen" :title="`移动 ${selectedCount} 份资料到课程`" width="min(440px, 94vw)" align-center
               append-to-body class="fx-dialog fx-scope fx-touch">
      <el-form label-width="64" @submit.prevent="batchMove">
        <el-form-item label="课程">
          <el-select v-model="moveForm.course" filterable clearable placeholder="选择课程，或输入新课程名" style="width: 100%" popper-class="fx-popper">
            <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
            <el-option :value="NEW_COURSE" label="＋ 新建课程…" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="moveForm.course === NEW_COURSE" label="新课程">
          <el-input v-model="moveNew" placeholder="输入课程名" maxlength="40" />
        </el-form-item>
      </el-form>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button @click="moveOpen = false">取消</el-button>
          <el-button type="primary" @click="batchMove">移动</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 批量操作进行中的遮罩 -->
    <div v-if="batchBusy" class="batch-mask" role="status" aria-live="polite">
      <el-icon class="is-loading"><Loading /></el-icon>
      <span>{{ batchStatus }}</span>
    </div>
  </div>
</template>

<style scoped>
.lib-wrap {
  flex: 1; min-height: 0; overflow-y: auto;
  display: flex; flex-direction: column; gap: 16px;
  padding: 4px 8px 8px;
}
.lib-toolbar :deep(.el-button + .el-button) { margin-left: 0; }
.lib-toolbar :deep(.el-button [class*='el-icon'] + span) { margin-left: 6px; }

/* 上传区 */
.upload {
  display: flex; align-items: center; gap: 16px; padding: 18px 24px;
  border: 1px dashed var(--brand-4); border-radius: 26px;
  background: var(--brand-7);
  background: color-mix(in srgb, var(--white) 42%, var(--brand-6));
  cursor: pointer;
  transition: background-color 0.2s, border-color 0.2s;
}
.upload:hover {
  border-color: var(--brand-3);
  background: var(--brand-6);
}
.upload.drag {
  border-color: var(--brand);
  background: var(--brand-5);
}
.upload:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; }
.up-icon {
  flex-shrink: 0; color: var(--brand-dark);
  width: 44px; height: 44px; border-radius: 14px;
  background: var(--brand-5);
  display: flex; align-items: center; justify-content: center;
}
.up-text { flex: 1; min-width: 0; }
.up-text b { color: var(--ink-1); font-size: 15px; font-weight: 800; }
.up-text p { margin: 4px 0 0; font-size: 12.5px; color: var(--ink-2); line-height: 1.55; }
.up-target { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
.up-target .fx-hint { color: var(--ink-2); }
.up-target-sel { width: 150px; }
.up-target-sel :deep(.el-select__wrapper),
.up-target-sel :deep(.el-input__wrapper) {
  background: var(--white);
  box-shadow: 0 0 0 1px var(--line-2) inset;
  --el-text-color-placeholder: var(--ink-2);
}
.up-target-sel :deep(.el-input) { --el-input-border-color: var(--line-2); }
.up-target-sel :deep(.el-select__placeholder),
.up-target-sel :deep(.el-select__caret) { color: var(--ink-2); }
.up-target-sel :deep(.el-select__wrapper.is-focused) {
  box-shadow: 0 0 0 2px var(--brand-4) inset;
}

/* 上传记录 */
.upload-results { padding: 12px 18px; }
.upload-results-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.upload-results-head span { color: var(--ink-2); font-size: 12px; }
.upload-results-head .el-button { margin-left: auto; }
.upload-results ul { list-style: none; margin: 4px 0 0; padding: 0; max-height: 160px; overflow-y: auto; }
.upload-results li {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px;
  padding: 6px 0; border-top: 1px solid var(--line-1);
  color: var(--ink-2); font-size: 12px;
}
.upload-filename { min-width: 0; overflow-wrap: anywhere; color: var(--ink-1); }
.upload-error { width: 100%; overflow-wrap: anywhere; }
.upload-ready { color: var(--fx-success); }
.upload-failed { color: var(--fx-danger-ink); }

/* 工具栏 */
.lib-toolbar { display: flex; flex-direction: column; gap: 10px; padding: 14px 18px; border-radius: 24px !important; }
.row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.search { flex: 1 1 240px; min-width: 0; max-width: 400px; }
.course-sel { width: 185px; }
.refreshing { color: var(--ink-3); font-size: 16px; }
.count { white-space: nowrap; font-variant-numeric: tabular-nums; }
.chips { gap: 8px; }
.chip-group { display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  display: inline-flex; align-items: center; gap: 5px;
  min-height: 30px; padding: 3px 13px;
  font: inherit; font-size: 12.5px; font-weight: 600; color: var(--ink-2);
  background: var(--brand-7); border: 1px solid var(--brand-5); border-radius: var(--r-full);
  cursor: pointer; transition: all 0.15s;
}
.chip:hover { border-color: var(--fx-primary); color: var(--fx-primary); background: var(--brand-6); }
.chip.on { background: var(--fx-primary); border-color: var(--fx-primary); color: #FFFFFF; }
.chip.on .chip-n { background: rgba(255, 255, 255, 0.24); color: #FFFFFF; }
.chip-n {
  min-width: 18px; padding: 0 5px; border-radius: var(--r-full);
  background: var(--brand-6); color: var(--brand);
  font-size: 11px; font-weight: 700; line-height: 17px; text-align: center;
  font-variant-numeric: tabular-nums;
}
.chip-sep { width: 1px; height: 18px; background: var(--fx-line); }

/* 批量条 */
.batch-bar {
  display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
  padding: 10px 18px;
  background: var(--fx-surface);
  border: 1.5px solid var(--fx-primary); border-radius: 22px;
}
.batch-bar :deep(.el-button + .el-button) { margin-left: 0; }

/* 资料卡片网格：二月兰圆角白卡 + 渐变竖条 */
.file-panel {
  background: transparent !important;
  backdrop-filter: none !important;
  border: none !important;
  box-shadow: none !important;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
  gap: 14px;
  overflow: visible;
}
.file-row {
  position: relative;
  display: flex; flex-wrap: wrap; align-items: flex-start; gap: 10px 12px;
  padding: 18px 18px 14px 22px;
  background: var(--fx-surface);
  backdrop-filter: blur(16px);
  border: 1px solid var(--brand-5);
  border-radius: 24px;
  box-shadow: 0 6px 20px rgba(123, 75, 154, 0.06);
  overflow: hidden;
  transition: transform 0.2s, box-shadow 0.2s, border-color 0.2s;
}
body[data-theme="dark"] .file-row {
  border-color: rgba(201, 168, 224, 0.16);
}
.file-row::before {
  content: ''; position: absolute; left: 0; top: 0; bottom: 0;
  width: 5px; border-radius: 5px 0 0 5px;
  background: linear-gradient(180deg, var(--brand-3), var(--brand-5));
}
.file-row:hover {
  transform: translateY(-2px);
  box-shadow: 0 14px 32px rgba(123, 75, 154, 0.14);
  border-color: var(--brand-4);
}
.file-row.selected {
  background: var(--brand-6);
  border-color: var(--brand-3);
}
.file-row.selected:hover { background: var(--brand-6); }
.f-check { flex-shrink: 0; margin-top: 4px; }
.f-ext {
  flex: 0 0 auto; min-width: 46px; height: 34px; padding: 0 8px;
  border-radius: 12px;
  background: var(--brand-6); color: var(--brand);
  display: inline-flex; align-items: center; justify-content: center;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px; font-weight: 700; letter-spacing: 0.04em;
  text-transform: uppercase;
}
.f-main { flex: 1 1 180px; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.f-line { display: flex; align-items: center; gap: 8px; min-width: 0; }
.f-title {
  flex: 0 1 auto; min-width: 0; padding: 0; border: none; background: none; text-align: left;
  font: inherit; font-weight: 700; font-size: 14.5px; color: var(--ink-1); line-height: 1.45;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer;
}
.f-title:hover { color: var(--fx-primary); }
.f-title:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; border-radius: var(--r-xs); }
.f-status {
  flex-shrink: 0; height: 20px; padding: 0 8px;
  font-size: 11.5px; line-height: 18px;
}
.f-reparse { flex-shrink: 0; height: auto; padding: 0; font-size: 12px; }
.f-sub {
  display: flex; flex-wrap: wrap; align-items: baseline;
  font-size: 12px; line-height: 1.65; color: var(--ink-3);
}
.f-course { color: var(--brand); font-weight: 600; }
.f-dot { margin: 0 6px; }
.f-type, .f-more { color: var(--ink-3); }
.f-more { margin-left: 4px; }
.f-kw {
  padding: 1px 7px; margin: 1px 2px; border: 0; border-radius: var(--r-full);
  background: var(--brand-7);
  font: inherit; font-size: 11.5px; color: var(--ink-2); cursor: pointer;
}
.f-kw:hover { color: var(--fx-primary); background: var(--brand-6); }
.f-kw:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; border-radius: var(--r-xs); }
.f-num { white-space: nowrap; font-variant-numeric: tabular-nums; }
.f-actions {
  flex: 0 0 100%; display: flex; align-items: center; justify-content: flex-end; gap: 14px;
  padding-top: 8px; margin-top: 2px;
  border-top: 1px solid var(--line-1);
  opacity: 0.9; transition: opacity 0.12s ease;
}
.file-row:hover .f-actions,
.file-row:focus-within .f-actions { opacity: 1; }
.f-actions :deep(.el-button) {
  height: auto; padding: 0; margin: 0;
  font-size: 12.5px; font-weight: 500; color: var(--ink-2);
}
.f-actions :deep(.el-button:hover) { color: var(--fx-primary); }
.f-actions :deep(.el-button.act-danger:hover) { color: var(--fx-danger-ink); }
.f-actions :deep(.el-button + .el-button) { margin-left: 0; }

/* 骨架 */
.skel-row { display: block; }
.skel-head { display: flex; align-items: center; gap: 16px; margin-bottom: 8px; }
.state-icon { color: var(--ink-3); }

/* 详情 */
.detail { display: flex; flex-direction: column; gap: 16px; min-height: 200px; }
.detail-toolbar {
  display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
  padding-bottom: 10px; border-bottom: 1px solid var(--line-1);
}
.detail-toolbar :deep(.el-button) { height: auto; padding: 0; font-size: 12.5px; color: var(--ink-2); }
.detail-toolbar :deep(.el-button:hover) { color: var(--fx-primary); }
.detail-toolbar :deep(.el-button + .el-button) { margin-left: 0; }
.detail-toolbar :deep(.el-button [class*='el-icon'] + span) { margin-left: 5px; }
.meta { margin-left: auto; font-size: 12px; font-variant-numeric: tabular-nums; }
.detail-note {
  display: flex; align-items: flex-start; gap: 10px;
  padding: 10px 0; border-bottom: 1px solid var(--line-1);
  font-size: 12.5px;
}
.note-icon { flex-shrink: 0; margin-top: 2px; color: var(--fx-warning); }
.note-text { flex: 1; min-width: 0; }
.note-text p { margin: 0; color: var(--ink-2); line-height: 1.65; }
.note-detail { display: block; margin-top: 2px; color: var(--ink-3); font-size: 12px; line-height: 1.6; }
.detail-note :deep(.el-button) { flex-shrink: 0; height: auto; padding: 0; font-size: 12.5px; }
.detail-tabs :deep(.el-tabs__header) { margin: 0 0 12px; }
.detail-tabs :deep(.el-tabs__item) { font-size: 13px; }
.preview-area { min-height: 300px; }
.preview-pdf {
  width: 100%; max-height: 74vh; overflow-y: auto;
  background: var(--fx-surface-2); border: 1px solid var(--line-1);
  border-radius: var(--r-sm); padding: 8px;
}
.preview-img {
  max-width: 100%; max-height: 74vh;
  border-radius: var(--r-sm); border: 1px solid var(--line-1);
}
.preview-text-wrap { width: 100%; }
.txt-bar {
  display: flex; align-items: center; justify-content: space-between;
  padding: 6px 12px; border: 1px solid var(--line-1); border-bottom: none;
  border-radius: var(--r-sm) var(--r-sm) 0 0;
  background: var(--fx-surface-2); font-size: 12px; color: var(--ink-3);
}
.txt-copy {
  border: 1px solid var(--line-1); background: var(--white); color: var(--ink-2);
  border-radius: 5px; padding: 2px 8px; font: inherit; font-size: 12px; cursor: pointer;
}
.txt-copy:hover { border-color: var(--brand-3); color: var(--brand); }
.preview-text {
  margin: 0; max-height: 66vh; overflow: auto; padding: 16px 18px;
  background: var(--white); border: 1px solid var(--line-1); border-radius: 0 0 var(--r-sm) var(--r-sm);
  color: var(--ink-1); font-size: 13px; line-height: 1.8;
  white-space: pre-wrap; word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.pv-more { padding-top: 6px; }
.pv-loading { padding: 56px 20px; text-align: center; color: var(--ink-3); font-size: 13px; }
.pv-fallback {
  display: flex; flex-direction: column; align-items: center; gap: 12px;
  padding: 40px 16px; text-align: center; color: var(--ink-2); font-size: 13.5px;
}
.pv-fallback p { margin: 0; line-height: 1.7; }
.pv-icon { color: var(--ink-3); }
.docx-preview { width: 100%; }
.docx-html {
  max-height: 74vh; overflow-y: auto; padding: 22px 24px;
  background: var(--fx-surface-2); border: 1px solid var(--line-1); border-radius: var(--r-sm);
  color: var(--ink-1); line-height: 1.85; font-size: 14px;
  overflow-wrap: break-word;
}
.docx-html :deep(h1), .docx-html :deep(h2), .docx-html :deep(h3),
.docx-html :deep(h4), .docx-html :deep(h5), .docx-html :deep(h6) {
  margin: 16px 0 8px; font-weight: 600; color: var(--ink-1); line-height: 1.45;
}
.docx-html :deep(h1) { font-size: 20px; }
.docx-html :deep(h2) { font-size: 17px; }
.docx-html :deep(h3) { font-size: 15.5px; }
.docx-html :deep(h4), .docx-html :deep(h5), .docx-html :deep(h6) { font-size: 14px; }
.docx-html :deep(p) { margin: 8px 0; }
.docx-html :deep(a) { color: var(--fx-primary); }
.docx-html :deep(table) { border-collapse: collapse; width: 100%; margin: 12px 0; }
.docx-html :deep(td), .docx-html :deep(th) { border: 1px solid var(--fx-line); padding: 6px 10px; }
.docx-html :deep(img) { max-width: 100%; border-radius: var(--r-xs); }
.docx-html :deep(ul), .docx-html :deep(ol) { padding-left: 24px; margin: 8px 0; }
.docx-html :deep(blockquote) { margin: 10px 0; padding: 4px 14px; border-left: 3px solid var(--fx-primary); color: var(--ink-2); }
.docx-html :deep(pre), .docx-html :deep(code) { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px; }
.content-preview {
  white-space: pre-wrap; word-break: break-word; font-size: 13px; line-height: 1.85;
  background: var(--fx-surface-2); padding: 16px 18px;
  border-radius: var(--r-sm); border: 1px solid var(--line-1);
  color: var(--ink-1); max-height: 68vh; overflow-y: auto;
}
.tags-grid { display: flex; flex-direction: column; }
.tag-row {
  display: grid; grid-template-columns: 64px minmax(0, 1fr); gap: 12px;
  padding: 10px 0; font-size: 13px; align-items: baseline;
  border-bottom: 1px solid var(--line-1);
}
.tag-row:last-child { border-bottom: 0; }
.tag-label { color: var(--ink-3); font-weight: 400; font-size: 12px; }
.tag-val { color: var(--ink-1); font-weight: 400; line-height: 1.7; word-break: break-word; font-variant-numeric: tabular-nums; }
.tag-val.tags { display: flex; flex-wrap: wrap; align-items: baseline; }
.sep { margin: 0 6px; color: var(--ink-3); }
.kw-link {
  padding: 0; border: 0; background: none;
  font: inherit; font-size: 13px; color: var(--ink-2); cursor: pointer;
}
.kw-link:hover { color: var(--fx-primary); }
.kw-link:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; border-radius: var(--r-xs); }
.sec-item { color: var(--ink-2); }
.tags-ops { padding-top: 12px; }
.form-hint { margin: -4px 0 0 64px; }

/* 批量操作遮罩 */
.batch-mask {
  position: fixed; inset: 0; z-index: 4000;
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px;
  background: rgba(43, 28, 58, 0.45);
  color: #fff; font-size: 14px; font-weight: 500;
}
.batch-mask :deep(.el-icon) { font-size: 28px; }

/* 窄屏 */
@media (max-width: 768px) {
  .upload { flex-wrap: wrap; gap: 10px 14px; padding: 14px 16px; }
  .up-text { flex-basis: calc(100% - 50px); }
  .up-target { margin-left: auto; }
  .upload > :deep(.el-button) { margin-left: 0; }
  .file-row { flex-wrap: wrap; }
  .f-main { flex: 1 1 160px; }
  .f-actions { flex: 0 0 100%; justify-content: flex-end; opacity: 1; padding-top: 0; }
  .search { max-width: none; flex-basis: 100%; }
  .meta { margin-left: 0; flex-basis: 100%; }
}

/* 窄屏：上传、工具栏分层，文件名换行，操作常驻 */
@media (max-width: 600px) {
  .file-panel { grid-template-columns: 1fr; gap: 10px; }
  .lib-wrap { padding: 2px 0 4px; gap: 12px; }
  .upload { padding: 12px; gap: 10px; }
  .up-text { flex-basis: 100%; }
  .up-text b { font-size: 13.5px; }
  .up-target { width: 100%; margin-left: 0; gap: 6px; }
  .up-target-sel { flex: 1; width: auto; min-width: 0; }
  .upload > :deep(.el-button) { width: 100%; min-height: 38px; }

  .lib-toolbar { padding: 10px 12px; gap: 8px; }
  .lib-toolbar .row > .fx-grow { display: none; }
  .lib-toolbar :deep(.el-button) { min-height: 34px; }
  .search { flex-basis: 100%; max-width: none; }
  .course-sel { width: 100%; }
  .lib-toolbar :deep(.el-input__wrapper),
  .lib-toolbar :deep(.el-select__wrapper) { min-height: 36px; }
  .chips {
    padding-top: 10px; gap: 6px;
    border-top: 1px solid var(--line-1);
  }
  .chip { min-height: 32px; }
  .chip-sep { display: none; }

  .batch-bar { padding: 8px 12px; gap: 8px 10px; }
  .batch-bar :deep(.el-button) { min-height: 32px; }

  .file-row { padding: 12px; gap: 8px 10px; }
  .f-ext { flex-basis: 38px; }
  .f-main { min-width: 0; }
  .f-line { flex-wrap: wrap; align-items: flex-start; gap: 4px 8px; }
  .f-title {
    white-space: normal; overflow: visible; text-overflow: clip;
    line-height: 1.5; overflow-wrap: anywhere;
  }
  .f-sub { row-gap: 2px; }
  .f-kw { padding: 2px 0; }
  .f-actions {
    flex: 0 0 100%; justify-content: flex-start;
    flex-wrap: wrap; gap: 14px; padding-top: 2px;
  }
  .f-actions :deep(.el-button) { min-height: 32px; }

  .detail { gap: 12px; }
  .detail-toolbar { gap: 8px 12px; padding-bottom: 8px; }
  .detail-toolbar :deep(.el-button) { min-height: 32px; }
  .meta { flex-basis: 100%; margin-left: 0; font-size: 11.5px; }
  .detail-tabs :deep(.el-tabs__header) {
    position: sticky; top: 0; z-index: 2;
    margin: 0 0 10px; padding-top: 4px;
    background: var(--white);
  }
  .detail-tabs :deep(.el-tabs__nav-wrap::after) { height: 1px; }
  .preview-area { min-height: 0; }
  .docx-html { padding: 14px; }
  .content-preview { padding: 12px 14px; }
  .form-hint { margin-left: 0; }
}

@media (max-width: 480px) {
  .course-sel { flex: 1 1 100%; width: auto; }
  .chip-sep { display: none; }
  .form-hint { margin-left: 0; }
  .tag-row { grid-template-columns: 52px minmax(0, 1fr); gap: 10px; }
}
@media (hover: none) {
  .f-actions { opacity: 1; }
}
</style>

<!-- 详情抽屉被 teleport 到 body，用专用类 + 非 scoped 样式保证 Element Plus 的 DOM 真正命中 -->
<style>
@media (max-width: 600px) {
  .el-drawer.lib-preview-drawer {
    width: 100vw !important;
    max-width: 100vw !important;
    height: 100vh !important;
    height: 100dvh !important;
    border-radius: 0 !important;
  }
  .el-drawer.lib-preview-drawer .el-drawer__header {
    flex: 0 0 auto;
    position: relative;
    margin: 0;
    padding: 12px 52px 10px 16px;
    border-bottom: 1px solid var(--line-1);
    background: var(--white);
  }
  .el-drawer.lib-preview-drawer .el-drawer__title {
    max-width: 100%;
    font-size: 14px;
    line-height: 1.5;
    white-space: normal;
    overflow: visible;
    text-overflow: clip;
    overflow-wrap: anywhere;
  }
  .el-drawer.lib-preview-drawer .el-drawer__close-btn {
    position: absolute; top: 4px; right: 4px;
    width: 44px; height: 44px;
    display: flex; align-items: center; justify-content: center;
  }
  .el-drawer.lib-preview-drawer .el-drawer__body {
    padding: 12px 14px calc(16px + env(safe-area-inset-bottom));
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  .lib-preview-drawer .pdf-viewer { --pv-height: calc(100dvh - 230px) !important; }
  .lib-preview-drawer .md-viewer { --mv-height: calc(100dvh - 230px) !important; }
  .lib-preview-drawer .preview-img { max-height: calc(100dvh - 240px); }
  .lib-preview-drawer .docx-html,
  .lib-preview-drawer .preview-text,
  .lib-preview-drawer .content-preview { max-height: calc(100dvh - 240px); }
}
</style>
