<script setup lang="ts">
/**
 * DDL 看板：待办按「已过期 / 今天 / 明天 / 本周 / 更远」分组，另有四象限优先级矩阵。
 * 所有改动（完成 / 改期 / 删除 / 批量提取）完成后都会重新拉列表，并广播 echo:refresh 让主页等处同步。
 */
import { computed, nextTick, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import DdlExtractDialog from './DdlExtractDialog.vue'
import CalendarSubscribeDialog from './CalendarSubscribeDialog.vue'
import CourseSelect, { type CourseOption } from './CourseSelect.vue'
import CourseManagerDialog from './CourseManagerDialog.vue'
import PdfViewer from './PdfViewer.vue'
import MarkdownViewer from './MarkdownViewer.vue'
import { broadcast, navigate, onNavigate, onRefresh, takeNavigation } from './echoBus'
import { dayDiff, fmtDT, parseDate, prioLabel, startOfDay, toPickerValue, weekdayOf } from './viewUtils'
import { isDesktopApp } from '../utils/desktop'
import { renderDocxFromUrl, splitPptxSlides, type PptxSlideCard } from '../utils/docxPreview'
import '../views/features.css'

const isDesktop = isDesktopApp()

type RelatedFile = {
  id: number
  filename: string
  file_type?: string
  course?: string
  reason?: string
}
type Item = {
  id: number
  title: string
  detail: string
  due_at: string
  course_id: number | null
  course: string
  priority: string
  status: string
  source: string
  related_files?: RelatedFile[]
  days_left?: number
  hours_left?: number
  weekday?: string
  overdue?: boolean
  relative?: string
  created_at?: string
}
/** 列表项用起来方便的字段：接口给了就用接口的，没给就按本地时间算 */
type Enriched = Item & {
  due: Date | null
  days: number
  hours: number
  overdue: boolean
  hot: boolean            // 24 小时内截止
  weekday: string
  relative: string
  dueText: string
}

const SOURCE = 'DdlBoard'
const DONE_LIMIT = 30      // 「已完成」默认只展开最近这么多条

const items = ref<Item[]>([])
const doneItems = ref<Item[]>([])
const courses = ref<any[]>([])
const loading = ref(false)
const loaded = ref(false)      // 第一次加载完成之前不显示空状态，避免闪一下
const loadError = ref('')
const viewMode = ref<'list' | 'matrix'>('list')
const busyId = ref<number | null>(null)
const exporting = ref(false)
const flashTaskId = ref<number | null>(null)

const extractOpen = ref(false)
const calendarOpen = ref(false)
const courseMgrOpen = ref(false)
const searchQ = ref('')
const courseFilter = ref<number | 'none' | null>(null)

function enrich(it: Item): Enriched {
  const due = parseDate(it.due_at)
  const now = new Date()
  const days = typeof it.days_left === 'number' ? it.days_left : (due ? dayDiff(due, now) : 0)
  const hours = typeof it.hours_left === 'number' ? it.hours_left : (due ? (due.getTime() - now.getTime()) / 3600000 : 0)
  const overdue = typeof it.overdue === 'boolean' ? it.overdue : hours < 0
  // 「24 小时内」按小时算：明天上午截止的也算进来
  const hot = !overdue && hours >= 0 && hours <= 24
  let relative = it.relative || ''
  if (!relative) {
    if (overdue) relative = days < 0 ? `已过期 ${-days} 天` : '今天已截止'
    else if (days === 0) relative = '今天截止'
    else if (days === 1) relative = '明天'
    else if (days === 2) relative = '后天'
    else relative = `${days} 天后`
  }
  return {
    ...it, due, days, hours, overdue, hot, relative,
    weekday: it.weekday || weekdayOf(due),
    dueText: fmtDT(due),
  }
}

const enriched = computed(() => items.value.map(enrich))

const hasDdlFilter = computed(() => !!(searchQ.value.trim() || courseFilter.value !== null))

const filteredEnriched = computed(() => {
  const kw = searchQ.value.trim().toLowerCase()
  return enriched.value.filter(it => {
    if (courseFilter.value === 'none' && it.course_id != null) return false
    if (typeof courseFilter.value === 'number' && it.course_id !== courseFilter.value) return false
    if (kw) {
      const hay = `${it.title || ''}\n${it.detail || ''}\n${it.course || ''}`.toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
})

const groups = computed(() => {
  const bucket: Record<string, Enriched[]> = { overdue: [], today: [], tomorrow: [], week: [], later: [] }
  for (const it of filteredEnriched.value) {
    if (it.overdue) bucket.overdue.push(it)
    else if (it.days <= 0) bucket.today.push(it)
    else if (it.days === 1) bucket.tomorrow.push(it)
    else if (it.days <= 7) bucket.week.push(it)
    else bucket.later.push(it)
  }
  return [
    { key: 'overdue', label: '已过期', hint: '尽快补交，或改期后继续跟进', tone: 'overdue', list: bucket.overdue },
    { key: 'today', label: '今天', hint: '', tone: 'today', list: bucket.today },
    { key: 'tomorrow', label: '明天', hint: '', tone: 'normal', list: bucket.tomorrow },
    { key: 'week', label: '本周', hint: '未来 7 天内', tone: 'normal', list: bucket.week },
    { key: 'later', label: '更远', hint: '7 天以后', tone: 'normal', list: bucket.later },
  ].filter(g => g.list.length > 0)
})

const stats = computed(() => ({
  total: enriched.value.length,
  today: enriched.value.filter(i => !i.overdue && i.days === 0).length,
  hot: enriched.value.filter(i => i.hot).length,
  overdue: enriched.value.filter(i => i.overdue).length,
}))

/** 四象限：紧急看截止时间（已过期和两天内的最急），重要看优先级 */
const matrix = computed(() => filteredEnriched.value.map(it => ({
  ...it,
  urgency: it.overdue || it.days <= 1 ? 3 : it.days <= 3 ? 2 : it.days <= 7 ? 1 : 0,
  importance: it.priority === 'high' ? 3 : it.priority === 'medium' ? 2 : 1,
})))
const QUADRANTS = [
  { key: 'q1', name: '紧急且重要', hint: '先做这些', tone: 'danger', match: (m: any) => m.urgency >= 2 && m.importance >= 2 },
  { key: 'q2', name: '重要不紧急', hint: '提前排期', tone: 'brand', match: (m: any) => m.urgency < 2 && m.importance >= 2 },
  { key: 'q3', name: '紧急不重要', hint: '尽快了结', tone: 'warning', match: (m: any) => m.urgency >= 2 && m.importance < 2 },
  { key: 'q4', name: '不急不重要', hint: '有空再看', tone: 'muted', match: (m: any) => m.urgency < 2 && m.importance < 2 },
]
const ofQuadrant = (match: (m: any) => boolean) => matrix.value.filter(match)

/** 已完成的任务：按完成时最接近的截止时间排，只留最近的一部分 */
const doneShown = computed(() => doneShownOf(doneItems.value))
function doneShownOf(list: Item[]): Item[] {
  const dated = list.map(it => ({ it, t: parseDate(it.due_at)?.getTime() ?? 0 }))
  dated.sort((a, b) => b.t - a.t)
  return dated.slice(0, DONE_LIMIT).map(x => x.it)
}

// ---------- 加载 ----------

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const [p, d, c] = await Promise.allSettled([api.ddls('pending'), api.ddls('done'), api.courses()])
    if (p.status === 'fulfilled') items.value = Array.isArray(p.value?.items) ? p.value.items : []
    if (d.status === 'fulfilled') doneItems.value = Array.isArray(d.value?.items) ? d.value.items : []
    if (c.status === 'fulfilled') courses.value = Array.isArray(c.value?.items) ? c.value.items : []
    if (p.status === 'rejected' || d.status === 'rejected') loadError.value = '任务列表加载失败，请稍后重试'
  } finally {
    loading.value = false
    loaded.value = true
  }
}

/** 新增 / 改期之后定位到那条任务并高亮一下（它可能落在靠下的分组里） */
function locate(id: number | null | undefined) {
  if (!id || viewMode.value !== 'list') return
  flashTaskId.value = id
  nextTick(() => {
    document.querySelector(`[data-ddl-id="${id}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
  setTimeout(() => { if (flashTaskId.value === id) flashTaskId.value = null }, 3200)
}

async function afterChange() {
  await load()
  broadcast('ddl', SOURCE)
}

// ---------- 单条操作 ----------

async function markDone(it: Item) {
  busyId.value = it.id
  try {
    await api.updateDdl(it.id, { status: 'done' })
    ElMessage.success(`「${it.title}」已完成`)
    await afterChange()
  } catch { /* api 层已提示 */ } finally { busyId.value = null }
}

async function reopen(it: Item) {
  try {
    await api.updateDdl(it.id, { status: 'pending' })
    const due = parseDate(it.due_at)
    const past = !!due && (due.getTime() < Date.now() || dayDiff(due, new Date()) < 0)
    ElMessage.success(past ? '已恢复为待办。它的截止时间已经过了，记得改期' : '已恢复为待办')
    viewMode.value = 'list'
    await afterChange()
    locate(it.id)
  } catch { /* api 层已提示 */ }
}

async function remove(it: Item) {
  try {
    await ElMessageBox.confirm(`确定删除「${it.title}」？删除后无法恢复。`, '删除任务', {
      type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消',
    })
  } catch { return }        // 用户取消
  busyId.value = it.id
  try {
    await api.deleteDdl(it.id)
    ElMessage.success('已删除')
    await afterChange()
  } catch { /* api 层已提示 */ } finally { busyId.value = null }
}

// ---------- 手动新增 / 编辑 ----------

const addOpen = ref(false)
const submitting = ref(false)
const addForm = ref({
  id: null as number | null,
  title: '',
  detail: '',
  due: '',
  priority: 'medium',
  course_id: null as number | null,
})
const origDue = ref('')        // 编辑时原来的截止时间：没改时间就允许保存（比如只改任务名）
const editing = computed(() => addForm.value.id !== null)

function onCourseCreated(c: CourseOption) {
  if (!courses.value.some(x => x.id === c.id)) {
    courses.value = [...courses.value, c]
  }
}

function isExamDdl(it: Enriched): boolean {
  return !it.overdue && it.course_id != null && /考|测|答辩/.test(it.title || '')
}

function goReviewForDdl(it: Enriched) {
  if (!it.course_id) return
  navigate({
    view: 'review',
    action: 'create',
    courseId: it.course_id,
    examDate: (it.due_at || '').slice(0, 10),
  })
}

function openAdd() {
  addForm.value = {
    id: null,
    title: '',
    detail: '',
    due: '',
    priority: 'medium',
    course_id: typeof courseFilter.value === 'number' ? courseFilter.value : null,
  }
  origDue.value = ''
  addOpen.value = true
}

function openEdit(it: Item) {
  addForm.value = {
    id: it.id,
    title: it.title,
    detail: it.detail || '',
    due: toPickerValue(it.due_at),
    priority: it.priority || 'medium',
    course_id: it.course_id ?? null,
  }
  origDue.value = addForm.value.due
  addOpen.value = true
}

/** 今天可以选，今天之前的日期不能选 */
const disablePastDates = (d: Date) => startOfDay(d).getTime() < startOfDay(new Date()).getTime()

async function submitAdd() {
  const f = addForm.value
  if (!f.title.trim()) return ElMessage.warning('请填写任务名')
  if (!f.due) return ElMessage.warning('请选择截止时间')
  const dueTime = new Date(f.due.replace(' ', 'T')).getTime()
  if (isNaN(dueTime)) return ElMessage.warning('截止时间格式不对，请重新选择')
  // 新任务、或把时间改过的任务：截止时间要晚于现在（今天稍晚的时间也可以）
  if (f.due !== origDue.value && dueTime < Date.now() - 60 * 1000) {
    return ElMessage.warning('截止时间需要晚于现在，可以选今天稍晚的时间')
  }
  const payload = {
    title: f.title.trim(),
    detail: (f.detail || '').trim(),
    due_at: f.due.replace(' ', 'T'),
    priority: f.priority,
    course_id: f.course_id,
  }
  submitting.value = true
  try {
    let savedId: number | undefined
    if (editing.value) {
      const updated = await api.updateDdl(f.id as number, payload)
      savedId = updated?.id ?? (f.id as number)
      ElMessage.success('已保存修改')
    } else {
      const created = await api.addDdl(payload)
      savedId = created?.id
      ElMessage.success('已添加，会按 7 天 / 3 天 / 1 天 / 1 小时分档提醒')
    }
    addOpen.value = false
    await afterChange()
    locate(savedId)
  } catch { /* api 层已提示 */ } finally { submitting.value = false }
}

// ---------- 提取 / 导出 ----------

async function onExtractCommitted() {
  await afterChange()
}

async function onExport(cmd: string) {
  if (cmd === 'calendar') { calendarOpen.value = true; return }
  exporting.value = true
  try {
    if (cmd === 'ics') {
      await api.exportFile('/api/export/ddl.ics', 'zhinan-echo-ddl.ics')
      ElMessage.success('日历文件已导出，可以导入手机 / 电脑日历')
    } else if (cmd === 'csv') {
      await api.exportFile('/api/export/ddl.csv', 'zhinan-echo-ddl.csv')
      ElMessage.success('CSV 已导出，可以用 Excel 打开')
    } else if (cmd === 'md') {
      await api.exportFile('/api/export/ddl.md', 'zhinan-echo-ddl.md')
      ElMessage.success('Markdown 清单已导出')
    }
  } catch { /* api 层已提示 */ } finally { exporting.value = false }
}

// ---------- 关联资料预览 ----------

const previewOpen = ref(false)
const previewFile = ref<RelatedFile | null>(null)
const previewLoading = ref(false)
const previewKind = ref<'pdf' | 'image' | 'markdown' | 'docx' | 'pptx' | 'text' | 'other'>('other')
const previewUrl = ref('')
const previewText = ref('')
const previewHtml = ref('')
const previewSlides = ref<PptxSlideCard[]>([])

function extOf(name = '') {
  return (name.split('.').pop() || '').toLowerCase()
}

async function openRelatedFile(rf: RelatedFile) {
  previewFile.value = rf
  previewOpen.value = true
  previewLoading.value = true
  previewUrl.value = ''
  previewText.value = ''
  previewHtml.value = ''
  previewSlides.value = []
  const ext = extOf(rf.filename)
  try {
    if (ext === 'pdf') {
      previewKind.value = 'pdf'
      previewUrl.value = await api.previewUrl(rf.id)
    } else if (['png', 'jpg', 'jpeg', 'gif', 'webp'].includes(ext)) {
      previewKind.value = 'image'
      previewUrl.value = await api.previewUrl(rf.id)
    } else if (['md', 'markdown'].includes(ext)) {
      previewKind.value = 'markdown'
      const url = await api.previewUrl(rf.id)
      const resp = await fetch(url)
      previewText.value = resp.ok ? (await resp.text()).slice(0, 100000) : '加载失败'
    } else if (ext === 'docx') {
      try {
        const url = await api.previewUrl(rf.id)
        previewHtml.value = await renderDocxFromUrl(url)
        previewKind.value = 'docx'
      } catch {
        const d = await api.fileDetail(rf.id)
        previewText.value = (d?.content || '').slice(0, 60000) || '（暂无解析文本，可点击下方下载原文件）'
        previewKind.value = 'text'
      }
    } else if (['pptx', 'ppt'].includes(ext)) {
      const d = await api.fileDetail(rf.id)
      const slides = splitPptxSlides(d?.content || '', Array.isArray(d?.outline) ? d.outline : [])
      if (slides.length) {
        previewSlides.value = slides
        previewKind.value = 'pptx'
      } else {
        previewText.value = (d?.content || '').slice(0, 60000) || '（暂无解析文本，可点击下方下载原文件）'
        previewKind.value = 'text'
      }
    } else if (['txt', 'text', 'py', 'js', 'ts', 'json', 'csv', 'doc'].includes(ext)) {
      previewKind.value = 'text'
      if (ext === 'doc') {
        const d = await api.fileDetail(rf.id)
        previewText.value = (d?.content || '').slice(0, 60000) || '（暂无解析文本，可点击下方下载原文件）'
      } else {
        const url = await api.previewUrl(rf.id)
        const resp = await fetch(url)
        previewText.value = resp.ok ? (await resp.text()).slice(0, 100000) : '加载失败'
      }
    } else {
      previewKind.value = 'other'
    }
  } catch {
    previewKind.value = 'other'
  } finally {
    previewLoading.value = false
  }
}

async function downloadRelated(rf: RelatedFile) {
  try { await api.downloadFile(rf.id, rf.filename || 'download') } catch { /* api 层已提示 */ }
}

function applyNav(nav: ReturnType<typeof takeNavigation>) {
  if (!nav) return
  if (nav.courseId) courseFilter.value = nav.courseId
  if (nav.action === 'manage-courses') {
    courseMgrOpen.value = true
  } else if (nav.ddlId) {
    searchQ.value = ''
    courseFilter.value = null
    viewMode.value = 'list'
    locate(nav.ddlId)
  }
}

// 别的视图（对话、资料库、课程管理）改了任务或课程时重新拉列表
onRefresh(SOURCE, ['ddl', 'courses'], () => load())
onNavigate('ddl', (nav) => { load().then(() => applyNav(nav)) })
onMounted(async () => {
  const nav = takeNavigation('ddl')
  if (nav?.courseId) courseFilter.value = nav.courseId
  await load()
  applyNav(nav)
})
</script>

<template>
  <div class="ddl-wrap fx-scope fx-touch">
    <div class="fx-panel fx-toolbar">
      <el-radio-group v-model="viewMode" class="ddl-view-switch" aria-label="视图方式">
        <el-radio-button value="list">列表视图</el-radio-button>
        <el-radio-button value="matrix">优先级矩阵</el-radio-button>
      </el-radio-group>
      <div class="fx-grow" />
      <el-button text @click="courseMgrOpen = true">课程管理</el-button>
      <el-button @click="extractOpen = true">
        <el-icon><MagicStick /></el-icon><span>从通知提取</span>
      </el-button>
      <el-dropdown trigger="click" @command="onExport">
        <el-button :loading="exporting" aria-label="导出" title="导出">
          <el-icon><Download /></el-icon><span>导出</span>
          <el-icon class="el-icon--right"><ArrowDown /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="ics">日历文件（.ics）</el-dropdown-item>
            <el-dropdown-item command="csv">表格（CSV）</el-dropdown-item>
            <el-dropdown-item command="md">清单（Markdown）</el-dropdown-item>
            <el-dropdown-item command="calendar" divided>{{ isDesktop ? '订阅到本机日历…' : '订阅到手机日历…' }}</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <el-button class="fx-icon-btn" :disabled="loading" aria-label="刷新" title="刷新" @click="load()">
        <el-icon><Refresh /></el-icon>
      </el-button>
      <el-button type="primary" @click="openAdd">
        <el-icon><Plus /></el-icon><span>手动新增</span>
      </el-button>
    </div>

    <!-- 概览 + 按课程筛选与搜索 -->
    <div v-if="loaded && !loadError" class="ddl-subbar">
      <div class="stats">
        <span class="stat"><b>{{ stats.total }}</b><span>项待办</span></span>
        <span class="stat-sep" aria-hidden="true">·</span>
        <span class="stat" :class="{ danger: stats.overdue }"><b>{{ stats.overdue }}</b><span>已过期</span></span>
        <span class="stat-sep" aria-hidden="true">·</span>
        <span class="stat" :class="{ hot: stats.today }"><b>{{ stats.today }}</b><span>今天截止</span></span>
        <span class="stat-sep" aria-hidden="true">·</span>
        <span class="stat" :class="{ hot: stats.hot }"><b>{{ stats.hot }}</b><span>24 小时内</span></span>
      </div>
      <div v-if="enriched.length || hasDdlFilter" class="ddl-filters">
        <el-input
          v-model="searchQ"
          size="small"
          clearable
          placeholder="搜索任务名或备注"
          class="ddl-search"
          aria-label="搜索任务"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select
          v-model="courseFilter"
          size="small"
          clearable
          placeholder="全部课程"
          class="ddl-course-sel"
          popper-class="fx-popper"
          aria-label="按课程筛选任务"
        >
          <el-option v-for="c in courses" :key="c.id" :label="c.name" :value="c.id" />
          <el-option label="未分类" value="none" />
        </el-select>
      </div>
    </div>

    <!-- 第一次加载 -->
    <div v-if="!loaded" class="fx-card skel">
      <el-skeleton :rows="5" animated />
    </div>

    <!-- 加载失败 -->
    <div v-else-if="loadError" class="fx-card fx-state" role="alert">
      <el-icon class="state-icon"><Warning /></el-icon>
      <div class="fx-state-title">{{ loadError }}</div>
      <div class="fx-actions">
        <el-button type="primary" @click="load()">重新加载</el-button>
      </div>
    </div>

    <template v-else>
      <!-- 没有待办 -->
      <div v-if="!enriched.length" class="fx-card fx-state">
        <el-icon class="state-icon"><CircleCheck /></el-icon>
        <div class="fx-state-title">当前没有待办任务</div>
        <div class="fx-state-desc">把群通知粘贴进来自动提取，或者手动记一条。系统会按 7 天 / 3 天 / 1 天 / 1 小时提醒你。</div>
        <div class="fx-actions">
          <el-button type="primary" @click="openAdd">手动新增</el-button>
          <el-button @click="extractOpen = true">从通知提取</el-button>
        </div>
      </div>

      <!-- 没有匹配筛选条件的待办 -->
      <div v-else-if="!filteredEnriched.length && hasDdlFilter" class="fx-card fx-state">
        <div class="fx-state-title">没有匹配的任务</div>
        <div class="fx-state-desc">换个关键词或课程条件试试。</div>
        <div class="fx-actions">
          <el-button @click="searchQ = ''; courseFilter = null">清空筛选</el-button>
        </div>
      </div>

      <!-- 列表视图 -->
      <template v-else-if="viewMode === 'list'">
        <div class="board">
          <section v-for="g in groups" :key="g.key" class="group">
            <div class="group-head" :class="g.tone">
              <h3 class="group-name">{{ g.label }}</h3>
              <span class="group-count">{{ g.list.length }}</span>
              <span v-if="g.hint" class="group-hint">{{ g.hint }}</span>
            </div>
            <div v-for="it in g.list" :key="it.id" class="ddl-item"
                 :class="{ overdue: it.overdue, urgent: g.tone === 'today', hot: it.hot, flash: it.id === flashTaskId }"
                 :data-ddl-id="it.id">
              <div class="d-main">
                <div class="d-title">{{ it.title }}</div>
                <div class="d-sub">
                  <span v-if="it.course" class="d-course">{{ it.course }}</span>
                  <span class="d-prio" :class="{ high: it.priority === 'high' }">{{ prioLabel(it.priority) }}优先级</span>
                  <span v-if="it.hot" class="d-flag">24 小时内</span>
                  <span v-if="it.detail" class="d-detail" :title="it.detail">{{ it.detail }}</span>
                </div>
                <div v-if="it.related_files?.length" class="d-files">
                  <span class="d-files-label">关联资料</span>
                  <template v-for="(rf, idx) in (it.related_files || []).slice(0, 2)" :key="rf.id">
                    <span v-if="idx" class="d-sep" aria-hidden="true">·</span>
                    <button type="button" class="d-file-link"
                            :title="`${rf.filename}（${rf.reason || rf.course || '相关课件'}）`"
                            @click="openRelatedFile(rf)">{{ rf.filename }}</button>
                  </template>
                  <template v-if="(it.related_files?.length || 0) > 2">
                    <span class="d-sep" aria-hidden="true">·</span>
                    <span class="d-file-more">+{{ (it.related_files?.length || 0) - 2 }}</span>
                  </template>
                </div>
              </div>
              <div class="d-side">
                <div class="d-due">{{ it.dueText }}</div>
                <div class="d-when">
                  <span v-if="it.weekday">{{ it.weekday }}</span>
                  <span class="d-rel" :class="{ overdue: it.overdue }">{{ it.relative }}</span>
                </div>
              </div>
              <div class="d-ops">
                <button v-if="isExamDdl(it)" type="button" class="d-op review-go" @click="goReviewForDdl(it)">排复习</button>
                <el-button size="small" :loading="busyId === it.id" @click="markDone(it)">完成</el-button>
                <button type="button" class="d-op" @click="openEdit(it)">{{ it.overdue ? '改期' : '编辑' }}</button>
                <button type="button" class="d-op danger" :disabled="busyId === it.id" @click="remove(it)">删除</button>
              </div>
            </div>
          </section>
        </div>
      </template>

      <!-- 优先级矩阵 -->
      <div v-else class="matrix">
        <div v-for="q in QUADRANTS" :key="q.key" class="m-cell" :class="q.tone">
          <div class="m-head">
            <span class="m-name">{{ q.name }}</span>
            <span class="m-count">{{ ofQuadrant(q.match).length }}</span>
            <span class="m-hint">{{ q.hint }}</span>
          </div>
          <button v-for="m in ofQuadrant(q.match)" :key="m.id" type="button" class="m-item"
                  :class="{ overdue: m.overdue, flash: m.id === flashTaskId }" title="点击编辑"
                  :data-ddl-id="m.id" @click="openEdit(m)">
            <span class="m-title">{{ m.title }}</span>
            <span class="m-meta">{{ m.course ? `${m.course} · ` : '' }}{{ m.relative }}</span>
          </button>
          <div v-if="!ofQuadrant(q.match).length" class="m-empty">这里暂时没有任务</div>
        </div>
      </div>
    </template>

    <!-- 已完成 -->
    <details v-if="loaded && doneItems.length" class="done-box fx-panel">
      <summary>
        <el-icon class="done-chev"><ArrowRight /></el-icon>
        <span>已完成</span>
        <span class="done-count">{{ doneItems.length }}</span>
      </summary>
      <div class="done-list">
        <div v-for="d in doneShown" :key="d.id" class="done-row">
          <span class="done-name" :title="d.title">{{ d.title }}</span>
          <span class="done-due">{{ fmtDT(d.due_at) }}</span>
          <span class="done-ops">
            <el-button size="small" text type="primary" @click="reopen(d)">恢复为待办</el-button>
            <el-button size="small" text type="danger" aria-label="删除" title="删除" @click="remove(d)">删除</el-button>
          </span>
        </div>
      </div>
      <div v-if="doneItems.length > DONE_LIMIT" class="fx-hint done-more">仅显示最近完成的 {{ DONE_LIMIT }} 条</div>
    </details>

    <!-- 手动新增 / 编辑 -->
    <el-dialog v-model="addOpen" :title="editing ? '编辑截止任务' : '新增截止任务'" width="min(480px, 94vw)"
               align-center append-to-body class="fx-dialog fx-scope fx-touch">
      <el-form label-width="80" @submit.prevent="submitAdd">
        <el-form-item label="任务名" required>
          <el-input v-model="addForm.title" placeholder="如：算法第 3 章作业" maxlength="60" show-word-limit @keyup.enter="submitAdd" />
        </el-form-item>
        <el-form-item label="截止时间" required>
          <el-date-picker v-model="addForm.due" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" format="YYYY-MM-DD HH:mm"
                          :disabled-date="disablePastDates" placeholder="选择日期与时间" style="width: 100%"
                          popper-class="fx-popper" />
        </el-form-item>
        <el-form-item label="优先级">
          <el-radio-group v-model="addForm.priority">
            <el-radio-button value="high">高</el-radio-button>
            <el-radio-button value="medium">中</el-radio-button>
            <el-radio-button value="low">低</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="课程">
          <CourseSelect
            v-model="addForm.course_id"
            :courses="courses"
            placeholder="选择或输入新建课程（可选）"
            @created="onCourseCreated"
          />
        </el-form-item>
        <el-form-item label="备注">
          <el-input
            v-model="addForm.detail"
            type="textarea"
            :rows="2"
            maxlength="500"
            resize="vertical"
            placeholder="可选：提交平台、文件命名要求、参考范围等"
          />
        </el-form-item>
        <div v-if="editing" class="fx-hint form-hint">提示：只改任务名、备注、课程或优先级时，截止时间可以保持不变。</div>
      </el-form>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button @click="addOpen = false">取消</el-button>
          <el-button type="primary" :loading="submitting" @click="submitAdd">保存</el-button>
        </div>
      </template>
    </el-dialog>

    <DdlExtractDialog v-model="extractOpen" :courses="courses" @committed="onExtractCommitted" />
    <CalendarSubscribeDialog v-model="calendarOpen" />
    <CourseManagerDialog v-model="courseMgrOpen" @changed="load()" />

    <!-- 关联资料快捷预览 -->
    <el-dialog v-model="previewOpen" :title="previewFile ? previewFile.filename : '资料预览'"
               width="min(860px, 94vw)" top="6vh" append-to-body class="fx-dialog fx-scope ddl-related-dialog">
      <div v-if="previewFile" class="rf-preview-body">
        <div v-if="previewFile.reason" class="rf-preview-reason">
          关联依据：{{ previewFile.course ? `${previewFile.course} · ` : '' }}{{ previewFile.reason }}
        </div>
        <div v-if="previewLoading" class="rf-preview-loading">正在打开资料…</div>
        <PdfViewer v-else-if="previewKind === 'pdf'" :url="previewUrl" height="66vh" />
        <img v-else-if="previewKind === 'image'" :src="previewUrl" class="rf-preview-img" />
        <MarkdownViewer v-else-if="previewKind === 'markdown'" :content="previewText" height="66vh" />
        <div v-else-if="previewKind === 'docx'" class="rf-preview-docx" v-html="previewHtml"></div>
        <div v-else-if="previewKind === 'pptx'" class="rf-preview-pptx">
          <div v-for="sl in previewSlides" :key="sl.page" class="rf-slide">
            <div class="rf-slide-head">
              <span class="rf-slide-page">第 {{ sl.page }} 页</span>
              <span class="rf-slide-title">{{ sl.title }}</span>
            </div>
            <div v-if="sl.body" class="rf-slide-body">{{ sl.body }}</div>
          </div>
        </div>
        <pre v-else-if="previewKind === 'text'" class="rf-preview-text">{{ previewText }}</pre>
        <div v-else class="rf-preview-loading">该格式暂不支持内嵌预览，可直接下载查看原文件</div>
      </div>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button v-if="previewFile" type="primary" @click="downloadRelated(previewFile)">下载原文件</el-button>
          <el-button @click="previewOpen = false">关闭</el-button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.ddl-wrap {
  flex: 1; min-height: 0; overflow-y: auto;
  display: flex; flex-direction: column; gap: 14px;
  padding: 4px 8px 8px;
}
.fx-toolbar.fx-panel { box-shadow: none; }
.fx-toolbar :deep(.el-button + .el-button) { margin-left: 0; }
.fx-toolbar :deep(.el-button [class*='el-icon'] + span) { margin-left: 6px; }
.ddl-subbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px 14px;
  flex-wrap: wrap;
}
.ddl-filters {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ddl-search { width: 185px; }
.ddl-course-sel { width: 136px; }
.d-op.review-go { color: var(--brand); }
.fx-card.skel { padding: 20px; box-shadow: none; }
.fx-card.fx-state { box-shadow: none; }
.state-icon { font-size: 24px; color: var(--ink-3); }

/* 概览 */
.stats {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px;
  padding: 8px 16px;
  background: var(--fx-surface);
  backdrop-filter: blur(14px);
  border: 1px solid rgba(255, 255, 255, 0.85);
  border-radius: var(--r-full);
  box-shadow: 0 4px 16px rgba(123, 75, 154, 0.06);
}
body[data-theme="dark"] .stats {
  border-color: rgba(201, 168, 224, 0.16);
}
.stat {
  display: inline-flex; align-items: baseline; gap: 6px;
  font-size: 12.5px; color: var(--ink-3); font-variant-numeric: tabular-nums;
}
.stat b { font-size: 16px; font-weight: 800; color: var(--ink-1); line-height: 1.2; }
.stat.danger b { color: var(--fx-danger-ink); }
.stat.hot b { color: var(--fx-warning-ink); }
.stat-sep { color: var(--ink-3); font-size: 12px; }

/* 列表面板：二月兰圆角独立任务卡 + 渐变竖条 */
.board {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.group { margin-top: 2px; }
.group-head {
  display: inline-flex; align-items: center; gap: 8px;
  padding: 4px 0 10px;
}
.group-head::before {
  content: ''; display: inline-block;
  width: 6px; height: 20px; border-radius: 3px;
  background: linear-gradient(180deg, var(--brand), var(--brand-4));
}
.group-name { margin: 0; font-size: 15px; font-weight: 800; color: var(--brand); }
.group-count { font-size: 12.5px; color: var(--ink-3); font-variant-numeric: tabular-nums; }
.group-hint { font-size: 12px; color: var(--ink-3); }
.group-head.today .group-name,
.group-head.overdue .group-name { color: var(--fx-danger-ink); }
.group-head.today::before,
.group-head.overdue::before { background: linear-gradient(180deg, #E85F77, #FFB3BE); }

.ddl-item {
  position: relative;
  display: flex; align-items: center; gap: 18px;
  padding: 16px 20px 16px 22px;
  margin-bottom: 10px;
  background: var(--fx-surface);
  backdrop-filter: blur(14px);
  border: 1px solid var(--brand-5);
  border-radius: 24px;
  box-shadow: 0 6px 20px rgba(123, 75, 154, 0.06);
  overflow: hidden;
  transition: transform 0.2s, box-shadow 0.2s, border-color 0.2s;
}
body[data-theme="dark"] .ddl-item {
  border-color: rgba(201, 168, 224, 0.16);
}
.ddl-item::before {
  content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 5px;
  border-radius: 5px 0 0 5px;
  background: linear-gradient(180deg, var(--brand-3), var(--brand-5));
}
.ddl-item:hover {
  transform: translateY(-1px);
  box-shadow: 0 12px 28px rgba(123, 75, 154, 0.12);
  border-color: var(--brand-4);
}
.ddl-item.hot::before { background: linear-gradient(180deg, #E6A23C, #FAD19B); }
.ddl-item.urgent::before,
.ddl-item.overdue::before { background: linear-gradient(180deg, #E85F77, #FFB3BE); }
.ddl-item.flash { animation: flashNew .9s ease-in-out 3; }
@keyframes flashNew {
  0%, 100% { background: var(--fx-surface); }
  50% { background: var(--brand-6); }
}

.d-main { flex: 1; min-width: 0; }
.d-title {
  font-size: 14px; font-weight: 600; color: var(--ink-1);
  line-height: 1.5; word-break: break-word;
}
.d-sub {
  display: flex; flex-wrap: wrap; align-items: baseline;
  margin-top: 2px; font-size: 12.5px; line-height: 1.6; color: var(--ink-3);
}
.d-sub > span + span::before { content: '·'; margin: 0 6px; color: var(--ink-3); }
.d-course { color: var(--ink-2); }
.d-prio.high { color: var(--ink-2); }
.d-flag { font-weight: 600; color: var(--fx-warning-ink); }
.d-detail {
  flex: 1; min-width: 140px; color: var(--ink-3);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}

.d-files {
  display: flex; flex-wrap: wrap; align-items: baseline;
  margin-top: 3px; font-size: 12.5px; line-height: 1.6;
}
.d-files-label { color: var(--ink-3); margin-right: 8px; }
.d-sep { margin: 0 6px; color: var(--ink-3); }
.d-file-link {
  max-width: 240px; padding: 0; border: 0; background: none;
  font-family: inherit; font-size: 12.5px; color: var(--ink-2);
  text-decoration: underline; text-decoration-color: var(--line-2);
  text-underline-offset: 2px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  cursor: pointer; transition: color .15s, text-decoration-color .15s;
}
.d-file-link:hover { color: var(--brand); text-decoration-color: var(--brand); }
.d-file-link:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; }
.d-file-more { color: var(--ink-3); }

/* 右侧：日期时间是视觉重点 */
.d-side {
  flex-shrink: 0; padding-top: 1px;
  text-align: right; font-variant-numeric: tabular-nums;
}
.d-due { font-size: 14px; font-weight: 600; color: var(--ink-1); line-height: 1.5; white-space: nowrap; }
.d-when { margin-top: 2px; font-size: 12.5px; color: var(--ink-3); line-height: 1.6; white-space: nowrap; }
.d-when span + span::before { content: '·'; margin: 0 5px; color: var(--ink-3); }
.d-rel.overdue { color: var(--fx-danger-ink); font-weight: 600; }
.d-when .d-rel::before { color: var(--ink-3); }

/* 操作：完成是描边小按钮，编辑 / 删除是悬停才出现的文字链接；右对齐定宽让所有行的日期列与完成按钮垂直对齐 */
.d-ops { display: flex; align-items: center; justify-content: flex-end; gap: 10px; min-width: 174px; flex-shrink: 0; align-self: center; }
.d-op {
  padding: 0; border: 0; background: none;
  font-family: inherit; font-size: 12.5px; color: var(--ink-2);
  white-space: nowrap; cursor: pointer;
  opacity: 0; pointer-events: none;
  transition: opacity .15s, color .15s;
}
.ddl-item:hover .d-op,
.ddl-item:focus-within .d-op { opacity: 1; pointer-events: auto; }
.d-op:hover { color: var(--brand); }
.d-op.danger:hover { color: var(--fx-danger-ink); }
.d-op:disabled { color: var(--ink-3); cursor: default; }
.d-op:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; border-radius: var(--r-xs); }
@media (hover: none) {
  .d-op { opacity: 1; pointer-events: auto; }
}

/* 关联资料预览 */
.rf-preview-body {
  min-height: 46vh; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;
}
.rf-preview-reason {
  align-self: stretch; padding: 2px 0 2px 10px;
  border-left: 2px solid var(--brand-4);
  color: var(--ink-2); font-size: 12.5px; line-height: 1.65;
}
.rf-preview-loading { color: var(--ink-3); font-size: 13px; padding: 30px 0; }
.rf-preview-iframe { width: 100%; height: 68vh; border: 1px solid var(--fx-line); border-radius: var(--r-md); }
.rf-preview-pdf {
  width: 100%; max-height: 68vh; overflow-y: auto;
  background: var(--brand-7); border: 1px solid var(--fx-line);
  border-radius: var(--r-md); padding: 8px;
}
.rf-preview-img { max-width: 100%; max-height: 68vh; border-radius: var(--r-md); border: 1px solid var(--fx-line); }
.rf-preview-text {
  width: 100%; max-height: 68vh; overflow: auto; margin: 0;
  padding: 16px 20px; border: 1px solid var(--fx-line); border-radius: var(--r-md);
  background: var(--white); color: var(--ink-1);
  font-family: "SFMono-Regular", Consolas, "PingFang SC", "Microsoft YaHei", monospace;
  font-size: 13px; line-height: 1.75; white-space: pre-wrap; word-break: break-word;
}
.rf-preview-docx {
  width: 100%; max-height: 66vh; overflow-y: auto; padding: 20px 24px;
  border: 1px solid var(--fx-line); border-radius: var(--r-md);
  background: var(--white); color: var(--ink-1); font-size: 14px; line-height: 1.85;
}
.rf-preview-docx :deep(h1), .rf-preview-docx :deep(h2), .rf-preview-docx :deep(h3) {
  margin: 14px 0 8px; font-weight: 700; color: var(--ink-1);
}
.rf-preview-docx :deep(table) { width: 100%; border-collapse: collapse; margin: 10px 0; }
.rf-preview-docx :deep(th), .rf-preview-docx :deep(td) { border: 1px solid var(--fx-line); padding: 6px 10px; }
.rf-preview-pptx { width: 100%; max-height: 66vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.rf-slide { padding: 12px 15px; border-radius: var(--r-sm); border: 1px solid var(--fx-line); background: var(--white); }
.rf-slide-head { display: flex; align-items: baseline; gap: 8px; margin-bottom: 5px; }
.rf-slide-page { font-size: 11px; font-weight: 600; color: var(--brand); background: var(--brand-6); padding: 1px 7px; border-radius: 5px; }
.rf-slide-title { font-size: 14px; font-weight: 600; color: var(--ink-1); }
.rf-slide-body { font-size: 13px; line-height: 1.75; color: var(--ink-2); white-space: pre-wrap; }

/* 优先级矩阵：2×2 卡片网格 */
.matrix {
  display: grid; grid-template-columns: 1fr 1fr; gap: 14px; padding: 20px;
  background: var(--fx-surface);
  backdrop-filter: blur(18px);
  border: 1px solid var(--brand-5);
  border-radius: 28px;
  box-shadow: var(--sh-card);
}
body[data-theme="dark"] .matrix {
  border-color: rgba(201, 168, 224, 0.16);
}
.m-cell {
  padding: 16px 18px;
  border-radius: 22px;
  background: var(--brand-6);
  border: 1px solid var(--brand-5);
  display: flex; flex-direction: column; gap: 7px;
}
body[data-theme="dark"] .m-cell {
  background: rgba(46, 31, 68, 0.56);
  border-color: rgba(201, 168, 224, 0.14);
}
.m-head { display: flex; align-items: baseline; gap: 8px; padding: 0 0 6px; }
.m-name { font-size: 14.5px; font-weight: 800; color: var(--ink-1); }
.m-count { font-size: 12px; color: var(--ink-3); font-variant-numeric: tabular-nums; }
.m-hint { margin-left: auto; font-size: 12px; color: var(--ink-3); }
.m-cell.danger .m-name { color: var(--fx-danger-ink); }
.m-cell.brand .m-name { color: var(--brand); }
.m-cell.warning .m-name { color: var(--fx-warning-ink); }
.m-cell.muted .m-name { color: var(--ink-2); }
.m-item {
  display: flex; justify-content: space-between; align-items: baseline; gap: 12px;
  width: 100%; padding: 9px 14px;
  border: 1px solid var(--brand-5); border-radius: var(--r-full);
  background: var(--white); font-family: inherit; text-align: left;
  color: var(--ink-1); cursor: pointer;
  transition: all 0.15s;
}
body[data-theme="dark"] .m-item {
  background: rgba(30, 23, 48, 0.90);
  border-color: rgba(201, 168, 224, 0.18);
}
.m-item:hover { background: var(--brand-7); border-color: var(--brand-3); transform: translateY(-1px); }
.m-item:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: -2px; }
.m-item.flash { animation: flashNew .9s ease-in-out 3; }
.m-title {
  flex: 1; min-width: 0; font-size: 13px; font-weight: 600;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.m-meta { flex-shrink: 0; font-size: 12px; color: var(--ink-3); white-space: nowrap; }
.m-item.overdue .m-meta { color: var(--fx-danger-ink); }
.m-empty { padding: 10px 0 8px; font-size: 12.5px; color: var(--ink-3); text-align: center; }

/* 已完成 */
.done-box.fx-panel { padding: 8px 20px 12px; border-radius: 22px; }
.done-box summary {
  display: flex; align-items: baseline; gap: 8px;
  padding: 8px 0; cursor: pointer; list-style: none;
  font-size: 13px; font-weight: 600; color: var(--ink-2); user-select: none;
}
.done-box summary::-webkit-details-marker { display: none; }
.done-chev { align-self: center; color: var(--ink-3); font-size: 12px; transition: transform .2s; }
.done-box[open] .done-chev { transform: rotate(90deg); }
.done-count { font-size: 12px; font-weight: 400; color: var(--ink-3); font-variant-numeric: tabular-nums; }
.done-list { display: flex; flex-direction: column; }
.done-row {
  display: grid; grid-template-columns: minmax(0, 1fr) auto auto; align-items: center; gap: 12px;
  padding: 7px 0; font-size: 13px; border-top: 1px solid var(--line-1);
}
.done-name { color: var(--ink-3); text-decoration: line-through; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.done-due { font-size: 12.5px; color: var(--ink-3); white-space: nowrap; font-variant-numeric: tabular-nums; }
.done-ops { display: flex; }
.done-ops :deep(.el-button + .el-button) { margin-left: 0; }
.done-more { padding-top: 8px; }
.form-hint { margin: -4px 0 0 80px; }

/* 窄屏 */
@media (max-width: 720px) {
  .matrix { grid-template-columns: 1fr; }
  .m-cell:nth-child(odd) { border-right: 0; }
  .m-cell + .m-cell { border-top: 1px solid var(--line-1); }
  .ddl-item { flex-wrap: wrap; gap: 8px 16px; padding: 12px 14px 12px 17px; }
  .d-main { flex-basis: 100%; }
  .d-side { display: flex; align-items: baseline; gap: 8px; text-align: left; padding-top: 0; }
  .d-when { margin-top: 0; }
  .d-ops { margin-left: auto; }
}
@media (max-width: 640px) {
  .fx-toolbar { padding-right: 54px; }
  .done-row { grid-template-columns: minmax(0, 1fr) auto; }
  .done-due { display: none; }
  .form-hint { margin-left: 0; }
}

/* 窄屏：工具条与筛选分成清晰两组，条目操作常驻，长标题换行 */
@media (max-width: 600px) {
  .ddl-wrap { padding: 2px 0 4px; gap: 12px; }
  .fx-toolbar { padding: 10px 54px 10px 12px; row-gap: 8px; }
  .fx-toolbar .fx-grow { display: none; }
  .ddl-view-switch { width: 100%; }
  .ddl-view-switch :deep(.el-radio-button) { flex: 1 1 0; }
  .ddl-view-switch :deep(.el-radio-button__inner) {
    width: 100%; min-height: 36px;
    display: flex; align-items: center; justify-content: center;
  }
  .fx-toolbar :deep(.el-button) { min-height: 36px; }

  .ddl-subbar { align-items: stretch; gap: 10px; }
  .stats { gap: 4px 14px; }
  .ddl-filters {
    width: 100%; gap: 8px; padding-top: 10px;
    border-top: 1px solid var(--line-1);
  }
  .ddl-search, .ddl-course-sel { flex: 1 1 100%; width: auto; }
  .ddl-filters :deep(.el-input__wrapper),
  .ddl-filters :deep(.el-select__wrapper) { min-height: 36px; }

  .board { padding: 0; }
  .ddl-item { margin: 0 0 10px; padding: 14px 14px 14px 18px; gap: 8px 12px; border-radius: 20px; }
  .d-main { flex-basis: 100%; }
  .d-title { line-height: 1.5; overflow-wrap: anywhere; }
  .d-sub { line-height: 1.65; }
  .d-detail {
    flex-basis: 100%; min-width: 0;
    white-space: normal; overflow: visible; text-overflow: clip;
  }
  .d-file-link { max-width: 100%; white-space: normal; text-align: left; overflow-wrap: anywhere; }
  .d-side { flex-wrap: wrap; gap: 4px 8px; }
  .d-ops {
    width: 100%; min-width: 0; margin-left: 0;
    justify-content: flex-start; flex-wrap: wrap; gap: 8px;
  }
  .d-op { opacity: 1; pointer-events: auto; min-height: 32px; padding: 0 4px; }
  .d-ops :deep(.el-button) { min-height: 32px; }

  .m-title { white-space: normal; overflow: visible; text-overflow: clip; line-height: 1.5; }
  .m-item { align-items: flex-start; }
  .m-meta { white-space: normal; text-align: right; }

  .done-box.fx-panel { padding-left: 14px; padding-right: 14px; }
  .done-row { gap: 8px; }
  .done-name { white-space: normal; overflow: visible; text-overflow: clip; line-height: 1.45; }
  .done-ops :deep(.el-button) { min-height: 32px; }
}
</style>

<!-- 预览弹窗被 teleport 到 body，用专用类 + 非 scoped 样式保证 Element Plus 的 DOM 真正命中 -->
<style>
@media (max-width: 600px) {
  .ddl-related-dialog.el-dialog {
    --el-dialog-width: 100vw !important;
    --el-dialog-margin-top: 0 !important;
    width: 100vw !important;
    max-width: 100vw !important;
    height: 100vh;
    height: 100dvh;
    max-height: 100vh;
    max-height: 100dvh;
    margin: 0 !important;
    border-radius: 0 !important;
    padding: 0 !important;
    display: flex;
    flex-direction: column;
  }
  .el-dialog.ddl-related-dialog .el-dialog__header {
    flex: 0 0 auto;
    margin: 0;
    padding: 12px 52px 10px 16px;
    border-bottom: 1px solid var(--line-1);
    background: var(--white);
  }
  .el-dialog.ddl-related-dialog .el-dialog__title {
    font-size: 14px;
    line-height: 1.5;
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .el-dialog.ddl-related-dialog .el-dialog__headerbtn { top: 4px; right: 4px; width: 44px; height: 44px; }
  .el-dialog.ddl-related-dialog .el-dialog__body {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 10px 14px 12px;
  }
  .el-dialog.ddl-related-dialog .el-dialog__footer {
    flex: 0 0 auto;
    padding: 10px 14px calc(10px + env(safe-area-inset-bottom));
    border-top: 1px solid var(--line-1);
    background: var(--white);
  }
  .el-dialog.ddl-related-dialog .el-dialog__footer .el-button + .el-button { margin-left: 8px; }

  .ddl-related-dialog .rf-preview-body {
    height: 100%;
    min-height: 0;
    align-items: stretch;
    justify-content: flex-start;
    gap: 8px;
  }
  .ddl-related-dialog .pdf-viewer { --pv-height: calc(100dvh - 230px) !important; }
  .ddl-related-dialog .md-viewer { --mv-height: calc(100dvh - 230px) !important; }
  .ddl-related-dialog .rf-preview-img { align-self: center; max-height: calc(100dvh - 200px); }
  .ddl-related-dialog .rf-preview-docx,
  .ddl-related-dialog .rf-preview-pptx,
  .ddl-related-dialog .rf-preview-text { max-height: calc(100dvh - 200px); }
}
</style>
