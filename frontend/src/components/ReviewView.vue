<script setup lang="ts">
/**
 * 复习计划：每场考试一份「知识树 + 每日任务」。
 *
 *  - 「今天」按浏览器本地日期判断（接口的 is_today 优先），有「回到今天」按钮；
 *  - 给某一天打勾后，用接口返回的（已经按进度重排过的）计划整体替换本地这份，并告诉用户后面重排了几天；
 *  - 课程默认显示今日任务；完整日程和知识树可以分别展开。
 */
import { computed, nextTick, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, type ReviewTopicEdit } from '../api'
import { broadcast, navigate, onNavigate, onRefresh, takeNavigation } from './echoBus'
import CourseSelect, { type CourseOption } from './CourseSelect.vue'
import CourseManagerDialog from './CourseManagerDialog.vue'
import {
  dayDiff, fmtMD, localYMD, parseDate, startOfDay, statusOf,
  summarizeReviewDay, type ReviewTopic,
} from './viewUtils'
import { isDesktopApp } from '../utils/desktop'
import '../views/features.css'

const SOURCE = 'ReviewView'
const isDesktop = isDesktopApp()
const TODAY_PREVIEW_LIMIT = 4

type Topic = ReviewTopic
type Day = { task_id: number; date: string; weekday: string; topics: Topic[]; done: boolean; is_today?: boolean; load?: number | string | null; revision: string; customized?: boolean }
type Progress = {
  total_points?: number; done_points?: number; percent?: number
  total_days?: number; done_days?: number; review_points?: number; days_left?: number
}
type Plan = {
  exam_id: number; course_id: number | null; course_name: string; exam_date: string
  progress: Progress
  knowledge_tree?: any[]
  topic_options?: Topic[]
  days: Day[]
}

const exams = ref<Plan[]>([])
const courses = ref<any[]>([])
const loading = ref(false)
const loaded = ref(false)
const loadError = ref('')
const todayStr = ref(localYMD())
const togglingId = ref<number | null>(null)
const treeOpen = ref<Record<number, boolean>>({})
const scheduleOpen = ref<Record<number, boolean>>({})
const todayTopicsOpen = ref<Record<number, boolean>>({})

const isPlan = (d: any): d is Plan => !!d && typeof d.exam_id === 'number' && Array.isArray(d.days)
const treeOf = (exam: Plan): any[] => (Array.isArray(exam.knowledge_tree) ? exam.knowledge_tree : [])
const topicsOf = (t: Day): Topic[] => (Array.isArray(t.topics) ? t.topics : [])
const FILLER_CHAPTERS = new Set(['考前回顾', '预热', '缓冲'])
const isFillerTopic = (p: Topic) => FILLER_CHAPTERS.has(String(p?.chapter || '').trim())

function topicTitle(topic: Topic): string {
  const full = topic.point || topic.section || ''
  const chapter = isFillerTopic(topic) ? full.match(/《([^》]+)》/)?.[1] : undefined
  const title = isFillerTopic(topic) ? topic.section || full : full.split(/[：；;。]/, 1)[0] || full
  const heading = chapter ? title + ' · ' + chapter : title
  return heading.length > 30 ? heading.slice(0, 30) + '…' : heading
}

function topicDetails(topic: Topic): string[] {
  const full = topic.point || ''
  return full && full !== topicTitle(topic) ? full.split(/[；;]\s*/).filter(Boolean) : []
}

const dayEditor = ref<{ exam: Plan; day: Day } | null>(null)
const dayEditorOpen = ref(false)
const savingDay = ref(false)
const dayDraft = ref<Array<{ topic: Topic; edit: ReviewTopicEdit }>>([])
const selectedPoint = ref<number>()
const customPoint = ref('')

function openDayEditor(exam: Plan, day: Day) {
  dayEditor.value = { exam, day }
  dayDraft.value = topicsOf(day).map((topic, index) => ({ topic, edit: { kind: 'existing', index } }))
  selectedPoint.value = undefined
  customPoint.value = ''
  dayEditorOpen.value = true
}

function addKnowledgePoint() {
  const index = selectedPoint.value
  if (index === undefined) return
  const topic = dayEditor.value?.exam.topic_options?.[index]
  if (!topic) return
  if (dayDraft.value.some(({ topic: item }) =>
    !item.review && item.chapter === topic.chapter && item.section === topic.section && item.point === topic.point)) {
    ElMessage.info('这项知识点已在当天清单中')
    return
  }
  dayDraft.value.push({ topic, edit: { kind: 'knowledge', index } })
  selectedPoint.value = undefined
}

function addCustomPoint() {
  const point = customPoint.value.trim()
  if (!point) return
  dayDraft.value.push({ topic: { chapter: '自定义', point }, edit: { kind: 'custom', point } })
  customPoint.value = ''
}

async function saveDayTopics() {
  const editor = dayEditor.value
  if (!editor || savingDay.value) return
  const items = dayDraft.value.map(item => item.edit)
  const point = customPoint.value.trim()
  if (point) items.push({ kind: 'custom', point })
  savingDay.value = true
  try {
    const updated = await api.editReviewTaskTopics(editor.day.task_id, editor.day.revision, items)
    const index = exams.value.findIndex(exam => exam.exam_id === editor.exam.exam_id)
    if (index >= 0 && isPlan(updated)) exams.value[index] = updated
    else await load()
    dayEditorOpen.value = false
    ElMessage.success('当天任务已保存')
    broadcast('review', SOURCE)
  } catch (error) {
    if (statusOf(error) === 409) {
      dayEditorOpen.value = false
      await load()
    }
  } finally {
    savingDay.value = false
  }
}

function studyTopic(exam: Plan, p: Topic, mode: 'explain' | 'quiz') {
  const label = [p.chapter, p.point || p.section].filter(Boolean).join(' · ')
  const prompt = mode === 'explain'
    ? `请结合我上传的《${exam.course_name}》课件，为我精讲「${label}」的核心概念、常见考法与易错点，并标注课件出处与页码。`
    : `请结合我上传的《${exam.course_name}》课件，针对「${label}」出 3 道考前自测题（2 道选择题 + 1 道简答题），先只出题不给答案，等我作答后再批改解析。`
  navigate({ view: 'chat', prefill: prompt, autoSend: true })
}

/** 「今天」：接口标了 is_today 就听接口的，否则按浏览器本地日期比（不能用 toISOString，那是 UTC） */
const isToday = (t: Day) => t.is_today === true || t.date === todayStr.value
const dayOffset = (t: Day) => (parseDate(t.date) ? dayDiff(parseDate(t.date) as Date, new Date()) : 0)
const daySummary = (t: Day) => summarizeReviewDay(topicsOf(t))

const todayDays = computed(() => new Map(exams.value.map(exam => [
  exam.exam_id, exam.days.filter(isToday),
])))
const nextDays = computed(() => new Map(exams.value.map(exam => [
  exam.exam_id, exam.days.find(day => day.date > todayStr.value && !day.done),
])))
const pendingTodayExam = computed(() => {
  const todayExams = exams.value.filter(exam => todayDays.value.get(exam.exam_id)?.length)
  return todayExams.find(exam => todayDays.value.get(exam.exam_id)?.some(day => !day.done)) ?? todayExams[0]
})

function hasHiddenTopics(exam: Plan, task: Day): boolean {
  return !scheduleOpen.value[exam.exam_id] && isToday(task) && topicsOf(task).length > TODAY_PREVIEW_LIMIT
}

function visibleTopics(exam: Plan, task: Day): Topic[] {
  const topics = topicsOf(task)
  return hasHiddenTopics(exam, task) && !todayTopicsOpen.value[task.task_id]
    ? topics.slice(0, TODAY_PREVIEW_LIMIT)
    : topics
}

const todayCount = computed(() => {
  let plans = 0
  let learn = 0
  let review = 0
  let pendingFillers = 0
  let pendingDays = 0
  for (const e of exams.value) {
    const todays = todayDays.value.get(e.exam_id) || []
    if (todays.some(day => !day.done)) plans += 1
    for (const d of todays) {
      if (d.done) continue
      pendingDays += 1
      const s = daySummary(d)
      learn += s.learn
      review += s.review
      if (s.fillerOnly) pendingFillers += 1
    }
  }
  return { plans, learn, review, pendingFillers, pendingDays }
})

async function load() {
  loading.value = true
  loadError.value = ''
  todayStr.value = localYMD()
  try {
    const [r, c] = await Promise.all([api.reviews(), api.courses()])
    exams.value = (Array.isArray(r?.items) ? r.items : []).filter(isPlan)
    courses.value = Array.isArray(c?.items) ? c.items : []
  } catch {
    loadError.value = '复习计划加载失败，请稍后重试'
  } finally {
    loading.value = false
    loaded.value = true
  }
}

function percentOf(p?: Progress): number {
  const n = Number(p?.percent)
  return Number.isFinite(n) ? Math.max(0, Math.min(100, Math.round(n * 10) / 10)) : 0
}
function daysToExam(exam: Plan): number {
  if (typeof exam.progress?.days_left === 'number') return exam.progress.days_left
  const d = parseDate(exam.exam_date)
  return d ? dayDiff(d, new Date()) : 0
}
function examLabel(exam: Plan): string {
  const n = daysToExam(exam)
  return n > 0 ? `还有 ${n} 天` : n === 0 ? '今天考试' : '考试已结束'
}
/** 每天的额外复习量文字：后端数字 load 表示知识点+回顾条目数（已由 daySummary 分类展示），这里只保留字符串提示 */
function loadLabel(load: number | string | null | undefined): string {
  if (typeof load === 'string') return load.trim()
  return ''
}
function treeStats(exam: Plan): { chapters: number; points: number } {
  let points = 0
  for (const ch of treeOf(exam)) {
    for (const sec of ch?.sections || []) points += (sec?.points || []).length
  }
  return { chapters: treeOf(exam).length, points }
}

/** 打勾之后，被重排过的「后面几天」有几个（用来给用户一句反馈） */
function changedLaterDays(oldDays: Day[], newDays: Day[], afterDate: string): number {
  const after = new Map((newDays || []).map(d => [d.date, JSON.stringify(d.topics || [])]))
  let n = 0
  for (const d of oldDays || []) {
    if (d.date <= afterDate) continue
    const now = after.get(d.date)
    if (now !== undefined && now !== JSON.stringify(d.topics || [])) n++
  }
  return n
}

async function toggleTask(exam: Plan, task: Day) {
  if (togglingId.value !== null) return
  const next = !task.done
  const oldDays = exam.days
  togglingId.value = task.task_id
  task.done = next                       // 界面上先反馈，失败再改回去
  try {
    const updated = await api.toggleReviewTask(task.task_id, next)
    const idx = exams.value.findIndex(e => e.exam_id === exam.exam_id)
    let rescheduled = 0
    if (idx >= 0 && isPlan(updated)) {
      rescheduled = changedLaterDays(oldDays, updated.days, task.date)
      exams.value[idx] = { ...updated, knowledge_tree: updated.knowledge_tree ?? exam.knowledge_tree }
    } else {
      await load()                       // 接口没把重排后的计划带回来：整体重新拉一次
    }
    const what = isToday(task) ? '今天的任务' : fmtMD(task.date)
    if (next) ElMessage.success(rescheduled > 0 ? `${what}已完成，后面 ${rescheduled} 天已按进度重排` : `${what}已完成，继续保持`)
    else ElMessage.info(rescheduled > 0 ? `已恢复为未完成，后面 ${rescheduled} 天已重新排期` : '已恢复为未完成')
    broadcast('review', SOURCE)
  } catch {
    task.done = !next                    // api 层已提示
  } finally {
    togglingId.value = null
  }
}

async function backToToday() {
  const exam = pendingTodayExam.value
  if (!exam) {
    ElMessage.info('今天没有安排复习任务（计划从明天开始，或者已经考完了）')
    return
  }
  scheduleOpen.value[exam.exam_id] = false
  await nextTick()
  const el = document.querySelector(`[data-exam-id="${exam.exam_id}"] [data-today="true"]`)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

// ---------- 生成计划 ----------

const dialogOpen = ref(false)
const creating = ref(false)
const courseMgrOpen = ref(false)
const flashExamId = ref<number | null>(null)
const planForm = ref({ course_id: null as number | null, exam_date: '', hours_per_day: 2 })

// 调整已有复习计划（改期 / 改每日时长，保留已完成进度）
const editPlanOpen = ref(false)
const editingPlan = ref(false)
const editPlanForm = ref({ exam_id: 0, course_name: '', exam_date: '', hours_per_day: 2 })

const disablePastDates = (d: Date) => startOfDay(d).getTime() < startOfDay(new Date()).getTime()
const selectedCourse = computed(() => courses.value.find(c => c.id === planForm.value.course_id) || null)

function onCourseCreated(c: CourseOption) {
  if (!courses.value.some(x => x.id === c.id)) {
    courses.value = [...courses.value, c]
  }
}

function openCreate(prefill?: { courseId?: number; examDate?: string }) {
  const preferred = prefill?.courseId && courses.value.some(c => c.id === prefill.courseId)
    ? prefill.courseId
    : null
  const freshWithFiles = courses.value.find(c => (c.file_count || 0) > 0 && !exams.value.some(e => e.course_id === c.id))
  const freshAny = courses.value.find(c => !exams.value.some(e => e.course_id === c.id))
  planForm.value = {
    course_id: preferred ?? freshWithFiles?.id ?? freshAny?.id ?? null,
    exam_date: prefill?.examDate || '',
    hours_per_day: 2,
  }
  dialogOpen.value = true
}

function openEditPlan(exam: Plan) {
  editPlanForm.value = {
    exam_id: exam.exam_id,
    course_name: exam.course_name,
    exam_date: exam.exam_date,
    hours_per_day: 2,
  }
  editPlanOpen.value = true
}

async function saveEditPlan() {
  const f = editPlanForm.value
  if (!f.exam_date) return ElMessage.warning('请选择新的考试日期')
  editingPlan.value = true
  try {
    const updated = await api.updateReviewPlan(f.exam_id, {
      exam_date: f.exam_date,
      hours_per_day: f.hours_per_day,
      sync_exam_ddl: true,
    })
    const idx = exams.value.findIndex(e => e.exam_id === f.exam_id)
    if (idx >= 0 && isPlan(updated)) {
      exams.value[idx] = { ...updated, knowledge_tree: updated.knowledge_tree ?? exams.value[idx].knowledge_tree }
    } else {
      await load()
    }
    editPlanOpen.value = false
    ElMessage.success('已调整考试安排，已打卡进度全部保留，剩余任务已重新排期')
    broadcast('review', SOURCE)
    broadcast('ddl', SOURCE)
  } catch { /* api 层已提示 */ } finally {
    editingPlan.value = false
  }
}

function focusExam(examId: number) {
  flashExamId.value = examId
  nextTick(() => {
    document.querySelector(`[data-exam-id="${examId}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
  setTimeout(() => { if (flashExamId.value === examId) flashExamId.value = null }, 3200)
}

async function createPlan() {
  const f = planForm.value
  if (!f.course_id) return ElMessage.warning('请选择课程')
  if (!f.exam_date) return ElMessage.warning('请选择考试日期')
  let replace = exams.value.some(e => e.course_id === f.course_id)     // 这门课已经有计划：先问一句
  if (replace) {
    creating.value = false
    try {
      await ElMessageBox.confirm('重新生成将替换该课程已有的计划，继续吗？', '已有复习计划', {
        type: 'warning', confirmButtonText: '重新生成', cancelButtonText: '取消',
      })
    } catch { return }
  }
  creating.value = true
  try {
    for (;;) {
      try {
        await api.makeReviewPlan({ course_id: f.course_id, exam_date: f.exam_date, hours_per_day: f.hours_per_day, replace })
        break
      } catch (e: any) {
        // 兜底：本地不知道这门课已有计划时，接口会用 409 拦一下，这里再问一次
        const already = statusOf(e) === 409 || /已有|已经有|替换/.test(String(e?.message || ''))
        if (!already || replace) return              // 别的错误 api 层已经提示过
        creating.value = false
        try {
          await ElMessageBox.confirm('重新生成将替换该课程已有的计划，继续吗？', '已有复习计划', {
            type: 'warning', confirmButtonText: '重新生成', cancelButtonText: '取消',
          })
        } catch { return }
        replace = true
        creating.value = true
      }
    }
    ElMessage.success('复习计划已生成，并已同步挂入 DDL 看板')
    dialogOpen.value = false
    await load()
    broadcast('review', SOURCE)
    broadcast('ddl', SOURCE)
  } finally {
    creating.value = false
  }
}

async function removeExam(exam: Plan) {
  try {
    await ElMessageBox.confirm(
      `删除「${exam.course_name}」的复习计划？每天的复习进度与自动同步到看板的考试日程会一并移除。`,
      '删除复习计划',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch { return }
  try {
    await api.deleteReviewPlan(exam.exam_id, true)
    ElMessage.success('已删除复习计划')
    await load()
    broadcast('review', SOURCE)
    broadcast('ddl', SOURCE)
  } catch { /* api 层已提示 */ }
}

// ---------- 导出 / 打印 ----------

async function exportAs(exam: Plan, kind: 'md' | 'ics') {
  try {
    if (kind === 'md') {
      await api.exportFile(`/api/export/review-${exam.exam_id}.md`, `${exam.course_name}-复习计划.md`)
      ElMessage.success('复习计划已导出为 Markdown')
    } else {
      await api.exportFile(`/api/export/review-${exam.exam_id}.ics`, `${exam.course_name}-复习计划.ics`)
      ElMessage.success('复习计划已导出为日历文件，可以导入手机 / 电脑日历')
    }
  } catch { /* api 层已提示 */ }
}

/** 打印 / 存为 PDF：在新标签页打开打印版。先同步开一个空白标签页（等接口回来再开会被浏览器当成弹窗拦掉），拿到链接后再跳过去 */
async function printPlan(exam: Plan) {
  // 桌面端主进程只放行同源的 /api/export/review-print，不支持 about:blank 占位；
  // 因此先换好短票据，再直接打开相对打印路径。
  if (isDesktop) {
    try {
      const url = await api.reviewPrintUrl(exam.exam_id)
      const w = window.open(url, '_blank')
      if (!w) return ElMessage.warning('打不开打印页面，请稍后重试')
      w.opener = null
    } catch { /* api 层已提示 */ }
    return
  }
  const w = window.open('', '_blank')
  try {
    const url = await api.reviewPrintUrl(exam.exam_id)
    if (!w) return ElMessage.warning('请允许弹出窗口，才能打开打印页面')
    w.opener = null
    w.location.href = url
  } catch {
    w?.close()                           // api 层已提示
  }
}

function applyNav(nav: ReturnType<typeof takeNavigation>) {
  if (!nav) return
  if (nav.action === 'create') {
    openCreate({ courseId: nav.courseId, examDate: nav.examDate })
  } else if (nav.examId) {
    focusExam(nav.examId)
  }
}

// 资料库上传 / 删除课件、课程改动、或对话生成计划：重新拉一次
onRefresh(SOURCE, ['review', 'files', 'courses'], () => load())
onNavigate('review', (nav) => { load().then(() => applyNav(nav)) })
onMounted(async () => {
  const nav = takeNavigation('review')
  await load()
  applyNav(nav)
})
</script>

<template>
  <div class="review-wrap fx-scope fx-touch">
    <div class="fx-panel review-head">
      <div class="head-text">
        <div class="review-title">复习计划</div>
        <div class="fx-hint">按课程资料提取知识树，结合剩余天数排好每一天的任务；当天没做完的会自动匀到后面几天</div>
      </div>
      <div class="head-ops">
        <el-button text @click="courseMgrOpen = true">课程管理</el-button>
        <el-button v-if="exams.length && !loadError" text @click="backToToday">回到今天</el-button>
        <el-button text class="fx-icon-btn" :disabled="loading" aria-label="刷新" title="刷新" @click="load()">
          <el-icon><Refresh /></el-icon>
        </el-button>
        <el-button v-if="exams.length && !loadError" type="primary" @click="openCreate()">
          <el-icon><Plus /></el-icon><span>生成复习计划</span>
        </el-button>
      </div>
    </div>

    <!-- 第一次加载 -->
    <div v-if="!loaded" class="fx-card skel">
      <el-skeleton :rows="6" animated />
    </div>

    <div v-else-if="loadError" class="fx-card fx-state" role="alert">
      <div class="fx-state-title">{{ loadError }}</div>
      <div class="fx-actions"><el-button type="primary" @click="load()">重新加载</el-button></div>
    </div>

    <!-- 还没有课程 -->
    <div v-else-if="!courses.length" class="fx-card fx-state">
      <div class="fx-state-title">还没有课程与资料</div>
      <div class="fx-state-desc">先添加课程并上传课件或笔记，系统会自动提取知识树并排出每日复习计划。</div>
      <div class="fx-actions">
        <el-button type="primary" @click="navigate({ view: 'library' })">去资料库上传</el-button>
        <el-button @click="courseMgrOpen = true">先添加课程</el-button>
      </div>
    </div>

    <!-- 有课程，还没有计划 -->
    <div v-else-if="!exams.length" class="fx-card fx-state">
      <div class="fx-state-title">还没有复习计划</div>
      <div class="fx-state-desc">选一门课和考试日期，系统会把每个知识点先学一遍、隔 1 天和 3 天各回顾一次，考前一天留作总复习。</div>
      <div class="fx-actions">
        <el-button type="primary" @click="openCreate()">生成第一份复习计划</el-button>
      </div>
    </div>

    <template v-else>
      <div v-if="pendingTodayExam" class="today-bar fx-card">
        <template v-if="todayCount.learn || todayCount.review">
          今天还有
          <template v-if="todayCount.learn"><b>{{ todayCount.learn }}</b> 个知识点</template>
          <template v-if="todayCount.learn && todayCount.review">、</template>
          <template v-if="todayCount.review"><b>{{ todayCount.review }}</b> 次回顾</template>
          要过，分布在 {{ todayCount.plans }} 门课里
        </template>
        <template v-else-if="todayCount.pendingFillers">
          今天有 <b>{{ todayCount.pendingFillers }}</b> 项轻度复习安排（预热 / 机动），分布在 {{ todayCount.plans }} 门课里
        </template>
        <template v-else>
          今天的复习任务已全部完成
        </template>
      </div>

      <div v-for="exam in exams" :key="exam.exam_id" class="exam-card fx-card"
           :class="{ ended: daysToExam(exam) < 0, flash: exam.exam_id === flashExamId }"
           :data-exam-id="exam.exam_id">
        <div class="e-head">
          <div class="e-head-main">
            <div class="e-title">{{ exam.course_name }}</div>
            <div class="e-meta">
              <span class="e-date">考试 {{ exam.exam_date }}</span>
              <span class="e-left" :class="{ urgent: daysToExam(exam) >= 0 && daysToExam(exam) <= 3 }">{{ examLabel(exam) }}</span>
            </div>
          </div>
          <div class="e-ops">
            <el-button text size="small" @click="openEditPlan(exam)">改期 / 调时长</el-button>
            <el-button text size="small" @click="exportAs(exam, 'md')">Markdown</el-button>
            <el-button text size="small" @click="exportAs(exam, 'ics')">日历 (.ics)</el-button>
            <el-button text size="small" @click="printPlan(exam)">打印 / 存为 PDF</el-button>
            <el-button text size="small" class="e-del" @click="removeExam(exam)">删除</el-button>
          </div>
        </div>

        <div class="e-progress">
          <div class="progress-row petal-progress">
            <el-progress :percentage="percentOf(exam.progress)" :stroke-width="14"
                         :format="() => `${exam.progress?.done_points ?? 0}/${exam.progress?.total_points ?? 0} 知识点`" />
          </div>
          <div class="e-stats">
            <span>已完成 {{ exam.progress?.done_days ?? 0 }} / {{ exam.progress?.total_days ?? exam.days.length }} 天</span>
            <span v-if="exam.progress?.review_points != null">· 含 {{ exam.progress.review_points }} 个回顾任务</span>
            <span v-if="exam.days.some(isToday)">· 今天的任务 {{ exam.days.find(isToday)?.done ? '已完成' : '待完成' }}</span>
          </div>
        </div>

        <!-- 知识树 -->
        <details class="tree" :open="!!treeOpen[exam.exam_id]" @toggle="treeOpen[exam.exam_id] = ($event.target as HTMLDetailsElement).open">
          <summary>
            <el-icon class="tree-chev"><ArrowRight /></el-icon>
            <span class="tree-title">知识树</span>
            <span class="fx-hint tree-meta">{{ treeStats(exam).chapters }} 章 · {{ treeStats(exam).points }} 个知识点</span>
          </summary>
          <div class="tree-body">
            <div v-for="(ch, i) in treeOf(exam)" :key="i" class="tree-ch">
              <div class="tree-ch-name">{{ ch.chapter }}</div>
              <div v-for="(sec, j) in ch.sections || []" :key="j" class="tree-sec">
                <span class="tree-sec-name">{{ sec.name }}</span>
                <span class="tree-pts">
                  <span v-for="p in sec.points || []" :key="p" class="tree-pt">{{ p }}</span>
                </span>
              </div>
            </div>
            <div v-if="!treeOf(exam).length" class="fx-hint">这份计划没有可展示的知识树</div>
          </div>
        </details>

        <div class="schedule-bar">
          <button v-if="exam.days.length" type="button" class="schedule-toggle"
                  :aria-expanded="!!scheduleOpen[exam.exam_id]"
                  :aria-controls="`schedule-${exam.exam_id}`"
                  @click="scheduleOpen[exam.exam_id] = !scheduleOpen[exam.exam_id]">
            <el-icon aria-hidden="true"><ArrowDown v-if="scheduleOpen[exam.exam_id]" /><ArrowRight v-else /></el-icon>
            {{ scheduleOpen[exam.exam_id] ? '收起完整日程' : '展开完整日程' }}
            <span class="schedule-count">{{ exam.days.length }} 天</span>
          </button>
          <span v-if="!scheduleOpen[exam.exam_id] && !todayDays.get(exam.exam_id)?.length"
                class="fx-hint schedule-empty">
            <template v-if="nextDays.get(exam.exam_id)">
              今天无任务 · 下次 {{ fmtMD(nextDays.get(exam.exam_id)!.date) }}
            </template>
            <template v-else>今天无任务</template>
          </span>
        </div>

        <div :id="`schedule-${exam.exam_id}`" class="days"
             :class="{ 'days-today': !scheduleOpen[exam.exam_id] }"
             v-show="scheduleOpen[exam.exam_id] || todayDays.get(exam.exam_id)?.length">
          <div v-for="t in (scheduleOpen[exam.exam_id] ? exam.days : todayDays.get(exam.exam_id))"
               :key="t.task_id" class="day"
               :class="{ done: t.done, today: isToday(t), past: !t.done && dayOffset(t) < 0 }"
               :data-today="isToday(t) ? 'true' : undefined">
            <div class="day-head" @click="toggleTask(exam, t)">
              <el-checkbox :model-value="t.done" :disabled="togglingId !== null" :aria-label="`完成 ${t.date} 的复习任务`"
                           @change="() => toggleTask(exam, t)" @click.stop />
              <span class="day-date">{{ t.date.slice(5) }}</span>
              <span class="day-week">{{ t.weekday }}</span>
              <span v-if="isToday(t)" class="today-tag">今天</span>
              <span v-else-if="!t.done && dayOffset(t) < 0" class="miss-tag">未完成</span>
              <button type="button" class="pt-act day-edit" :aria-label="`编辑 ${exam.course_name} ${t.date} 的任务`"
                      @click.stop="openDayEditor(exam, t)">编辑任务</button>
              <span v-if="daySummary(t).label || loadLabel(t.load) || t.customized" class="day-meta">
                <span v-if="t.customized" class="day-load">自定义</span>
                <span v-if="daySummary(t).label" class="day-count">{{ daySummary(t).label }}</span>
                <span v-if="loadLabel(t.load)" class="day-load">{{ loadLabel(t.load) }}</span>
              </span>
            </div>
            <ul :id="`review-topics-${t.task_id}`" class="points">
              <li v-for="(p, i) in visibleTopics(exam, t)" :key="i" class="point-item">
                <div class="point-text">
                  <span v-if="p.review" class="rv-mark" title="回顾：之前学过的知识点再过一遍">↻ 回顾</span>
                  <span v-if="p.chapter" class="point-chapter">{{ p.chapter }}</span>
                  <details v-if="topicDetails(p).length" class="point-detail">
                    <summary>{{ topicTitle(p) }}</summary>
                    <ul><li v-for="part in topicDetails(p)" :key="part">{{ part }}</li></ul>
                  </details>
                  <span v-else>{{ topicTitle(p) }}</span>
                </div>
                <span v-if="!isFillerTopic(p)" class="point-ops">
                  <button type="button" class="pt-act" title="结合课件精讲该知识点" @click.stop="studyTopic(exam, p, 'explain')">精讲</button>
                  <button type="button" class="pt-act" title="生成考前自测题" @click.stop="studyTopic(exam, p, 'quiz')">自测</button>
                </span>
              </li>
              <li v-if="!topicsOf(t).length" class="day-empty">这一天没有安排</li>
            </ul>
            <button v-if="hasHiddenTopics(exam, t)" type="button" class="pt-act more-topics"
                    :aria-expanded="!!todayTopicsOpen[t.task_id]"
                    :aria-controls="`review-topics-${t.task_id}`"
                    @click="todayTopicsOpen[t.task_id] = !todayTopicsOpen[t.task_id]">
              {{ todayTopicsOpen[t.task_id] ? '收起今日任务' : `查看其余 ${topicsOf(t).length - TODAY_PREVIEW_LIMIT} 项` }}
            </button>
          </div>
        </div>
      </div>
    </template>

    <el-dialog v-model="dayEditorOpen" :title="dayEditor ? `${dayEditor.day.date} · ${dayEditor.exam.course_name}` : '编辑任务'"
               width="min(600px, 94vw)" align-center append-to-body class="fx-dialog fx-scope fx-touch"
               :close-on-click-modal="false">
      <div v-if="dayEditor" class="day-editor">
        <p v-if="dayEditor.day.done" class="fx-hint">任务内容更改后，当天会标为待完成。</p>
        <ol v-if="dayDraft.length" class="day-draft">
          <li v-for="({ topic }, index) in dayDraft" :key="index">
            <span><small v-if="topic.chapter">{{ topic.chapter }} · </small>{{ topic.point || topic.section }}</span>
            <el-button text :aria-label="`移除第 ${index + 1} 项`" @click="dayDraft.splice(index, 1)">移除</el-button>
          </li>
        </ol>
        <p v-else class="fx-hint">当天暂无任务</p>
        <div v-if="dayEditor.exam.topic_options?.length" class="day-editor-add">
          <el-select v-model="selectedPoint" filterable fit-input-width placeholder="选择课程知识点" aria-label="选择课程知识点">
            <el-option v-for="(topic, index) in dayEditor.exam.topic_options" :key="index" :value="index"
                       :label="[topic.chapter, topic.section, topic.point].filter(Boolean).join(' · ')" />
          </el-select>
          <el-button :disabled="selectedPoint === undefined" @click="addKnowledgePoint">添加</el-button>
        </div>
        <div class="day-editor-add">
          <el-input v-model="customPoint" maxlength="500" placeholder="输入自定义任务" aria-label="输入自定义任务"
                    @keyup.enter="addCustomPoint" />
          <el-button :disabled="!customPoint.trim()" @click="addCustomPoint">添加</el-button>
        </div>
      </div>
      <template #footer>
        <el-button :disabled="savingDay" @click="dayEditorOpen = false">取消</el-button>
        <el-button type="primary" :loading="savingDay" @click="saveDayTopics">保存任务</el-button>
      </template>
    </el-dialog>

    <!-- 生成计划 -->
    <el-dialog v-model="dialogOpen" title="生成复习计划" width="min(480px, 94vw)" align-center append-to-body
               class="fx-dialog fx-scope fx-touch">
      <div class="how">
        <div class="how-title">怎么排的？</div>
        <p class="how-text">
          每个知识点先学一遍，隔 1 天、3 天各回顾一次，考前一天留作轻量总复习；每天的任务量按下面的「每日复习时长」控制。
        </p>
      </div>
      <el-form label-width="96" @submit.prevent="createPlan">
        <el-form-item label="课程" required>
          <CourseSelect
            v-model="planForm.course_id"
            :courses="courses"
            show-file-count
            placeholder="选择或输入新建课程"
            @created="onCourseCreated"
          />
        </el-form-item>
        <div v-if="selectedCourse && !(selectedCourse.file_count || 0)" class="no-file-tip">
          <span>「{{ selectedCourse.name }}」目前暂无已上传课件，直接生成将按通用考点排期。</span>
          <el-button
            size="small"
            link
            type="primary"
            @click="dialogOpen = false; navigate({ view: 'library', courseId: selectedCourse.id })"
          >去上传该课课件</el-button>
        </div>
        <el-form-item label="考试日期" required>
          <el-date-picker v-model="planForm.exam_date" type="date" value-format="YYYY-MM-DD"
                          :disabled-date="disablePastDates" placeholder="今天或以后的日期" style="width: 100%"
                          popper-class="fx-popper" />
        </el-form-item>
        <el-form-item label="每日复习时长">
          <el-input-number v-model="planForm.hours_per_day" :min="0.5" :max="8" :step="0.5" step-strictly />
          <span class="unit">小时</span>
        </el-form-item>
        <div class="fx-hint form-hint">第一次生成需要读一遍这门课的资料，大约要十几秒。</div>
      </el-form>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button text @click="dialogOpen = false">取消</el-button>
          <el-button type="primary" :loading="creating" @click="createPlan">{{ creating ? '正在生成…' : '生成' }}</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- 调整考试日期 / 每日时长（保留已打卡进度） -->
    <el-dialog v-model="editPlanOpen" :title="`调整「${editPlanForm.course_name}」考试安排`" width="min(460px, 94vw)"
               align-center append-to-body class="fx-dialog fx-scope fx-touch">
      <div class="how">
        <div class="how-title">不会丢失已打卡进度</div>
        <p class="how-text">
          修改考试日期或每日复习时长后，已完成的任务原样保留，剩余知识点会自动重新排期，并同步更新 DDL 看板中的考试日程。
        </p>
      </div>
      <el-form label-width="96" @submit.prevent="saveEditPlan">
        <el-form-item label="新考试日期" required>
          <el-date-picker v-model="editPlanForm.exam_date" type="date" value-format="YYYY-MM-DD"
                          :disabled-date="disablePastDates" placeholder="选择考试日期" style="width: 100%"
                          popper-class="fx-popper" />
        </el-form-item>
        <el-form-item label="每日复习时长">
          <el-input-number v-model="editPlanForm.hours_per_day" :min="0.5" :max="8" :step="0.5" step-strictly />
          <span class="unit">小时</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <div class="fx-dialog-footer">
          <div class="fx-grow" />
          <el-button text @click="editPlanOpen = false">取消</el-button>
          <el-button type="primary" :loading="editingPlan" @click="saveEditPlan">保存并重排</el-button>
        </div>
      </template>
    </el-dialog>

    <CourseManagerDialog v-model="courseMgrOpen" @changed="load()" />
  </div>
</template>

<style scoped>
.review-wrap {
  flex: 1; min-height: 0; overflow-y: auto;
  display: flex; flex-direction: column; gap: 14px;
  padding: 4px 8px 8px;
  font-variant-numeric: tabular-nums;
}

/* 让外层滚动容器承载完整的卡片高度。 */
.review-wrap > * { flex-shrink: 0; }

/* 顶部 */
.review-head {
  display: flex; align-items: flex-start; justify-content: space-between;
  gap: 12px 20px; flex-wrap: wrap;
  padding: 16px 22px;
  border-radius: 26px !important;
}
.head-text { flex: 1 1 320px; min-width: 0; }
.review-title { font-size: 16px; font-weight: 800; color: var(--ink-1); margin-bottom: 3px; }
.head-ops { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.head-ops :deep(.el-button + .el-button) { margin-left: 0; }
.head-ops :deep(.el-button [class*='el-icon'] + span) { margin-left: 5px; }
.head-ops :deep(.el-button.is-text) { color: var(--ink-2); font-size: 13px; }
.head-ops :deep(.el-button.is-text:hover) { color: var(--brand); background: var(--brand-6); }
.head-ops :deep(.fx-icon-btn) { color: var(--ink-3); padding: 0 8px; }
.head-ops :deep(.fx-icon-btn:hover) { color: var(--brand); background: var(--brand-6); }

.skel { padding: 18px 20px; }

/* 今日提示 */
.today-bar {
  padding: 13px 18px;
  font-size: 13.5px; line-height: 1.7; color: var(--ink-2);
  border-radius: 20px !important;
}
.today-bar b { color: var(--fx-primary); font-weight: 700; }

/* 计划：二月兰圆角大卡片 + 左侧渐变竖条 */
.exam-card {
  position: relative;
  overflow: hidden;
  padding: 22px 24px 20px;
  border-radius: 28px !important;
  transition: box-shadow 0.25s, border-color 0.25s;
}
.exam-card::before {
  content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 6px;
  background: linear-gradient(180deg, var(--brand), var(--brand-4));
  border-radius: 6px 0 0 6px;
}
.exam-card.flash {
  border-color: var(--brand);
  box-shadow: 0 0 0 3px var(--brand-5);
}
.no-file-tip {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin: -6px 0 14px 96px;
  padding: 8px 12px;
  border-radius: 14px;
  background: var(--brand-7);
  border: 1px solid var(--brand-5);
  font-size: 12px;
  color: var(--ink-2);
}
.exam-card.ended .e-title { color: var(--ink-2); }
.e-head { display: flex; align-items: center; justify-content: space-between; gap: 10px 16px; flex-wrap: wrap; }
.e-head-main { min-width: 0; }
.e-title { font-size: 18px; font-weight: 800; color: var(--ink-1); line-height: 1.4; }
.e-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; margin-top: 6px; }
.e-date {
  font-size: 12.5px; color: var(--ink-1); font-weight: 600;
  background: var(--brand-6); padding: 3px 12px; border-radius: var(--r-full);
  border: 1px solid var(--brand-5);
}
.e-left { font-size: 12.5px; font-weight: 700; color: var(--fx-primary); }
.e-left.urgent { color: var(--fx-danger-ink); }
.e-ops { display: flex; align-items: center; gap: 2px; flex-wrap: wrap; margin-left: auto; margin-right: -7px; }
.e-ops :deep(.el-button + .el-button) { margin-left: 0; }
.e-ops :deep(.el-button.is-text) {
  height: auto; padding: 6px 10px;
  font-size: 12.5px; font-weight: 500; color: var(--ink-2);
}
.e-ops :deep(.el-button.is-text:hover) { color: var(--brand); background: var(--brand-6); }
.e-ops :deep(.el-button.is-text.e-del) { color: var(--fx-danger-ink); }
.e-ops :deep(.el-button.is-text.e-del:hover) { color: var(--fx-danger-ink); background: var(--fx-danger-soft); }
@media (pointer: coarse) {
  .e-ops :deep(.el-button.is-text) { min-height: 36px; padding: 8px 12px; }
}

.e-progress { margin-top: 16px; }
.progress-row { margin: 0; }
.e-stats {
  display: flex; flex-wrap: wrap; gap: 0 4px; margin-top: 8px;
  font-size: 12.5px; color: var(--ink-3);
}

/* 知识树 */
.tree { margin-top: 16px; border-top: 1px solid var(--line-1); }
.tree summary {
  display: flex; align-items: center; gap: 8px;
  padding: 10px 0; cursor: pointer; list-style: none; user-select: none;
  font-size: 14px; font-weight: 700; color: var(--ink-1);
}
.tree summary::-webkit-details-marker { display: none; }
.tree-chev { color: var(--brand); font-size: 12px; transition: transform 0.2s; }
.tree[open] .tree-chev { transform: rotate(90deg); }
.tree-title { line-height: 1.5; }
.tree-meta { font-weight: 400; }
.tree-body { padding: 4px 0 10px 22px; display: flex; flex-direction: column; gap: 9px; max-height: 340px; overflow-y: auto; }
.tree-ch-name { font-size: 13px; font-weight: 700; color: var(--brand); margin-bottom: 3px; }
.tree-sec { display: flex; gap: 10px; align-items: baseline; padding: 1px 0; }
.tree-sec-name { flex-shrink: 0; min-width: 88px; max-width: 168px; font-size: 12.5px; font-weight: 600; color: var(--ink-2); }
.tree-pts { font-size: 13px; line-height: 1.7; color: var(--ink-2); }
.tree-pt + .tree-pt::before { content: '·'; margin: 0 6px; color: var(--ink-3); }

/* 日程入口和每日任务 */
.schedule-bar {
  display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px;
}
.schedule-toggle {
  display: inline-flex; align-items: center; gap: 8px;
  min-height: 36px; padding: 4px 8px; margin-left: -8px;
  border: 0; border-radius: var(--r-xs); background: transparent;
  color: var(--brand); font: inherit; font-size: 13px; font-weight: 700; cursor: pointer;
}
.schedule-toggle:hover { background: var(--brand-6); }
.schedule-count, .schedule-empty { color: var(--ink-3); font-size: 12px; font-weight: 400; }
.more-topics { margin-top: 8px; min-height: 32px; }

.days {
  margin: 10px 0 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(275px, 1fr));
  gap: 12px;
}
.days-today { grid-template-columns: 1fr; }
.day {
  position: relative;
  padding: 15px 16px 15px 18px;
  background: var(--white);
  border: 1px solid var(--brand-5);
  border-radius: 22px;
  box-shadow: 0 4px 14px rgba(123, 75, 154, 0.05);
  overflow: hidden;
  transition: transform 0.2s, box-shadow 0.2s;
}
body[data-theme="dark"] .day {
  background: rgba(26, 18, 38, 0.92);
  border-color: rgba(201, 168, 224, 0.16);
}
.day::before {
  content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 4px;
  background: linear-gradient(180deg, var(--brand-3), var(--brand-5));
  border-radius: 4px 0 0 4px;
}
.day:hover {
  transform: translateY(-1px);
  box-shadow: 0 10px 24px rgba(123, 75, 154, 0.10);
}
.day.done { opacity: 0.65; }
.day.today {
  background: var(--brand-7);
  border-color: var(--brand-3);
  box-shadow: 0 0 0 3px rgba(201, 168, 224, 0.35), 0 8px 22px rgba(123, 75, 154, 0.12);
  scroll-margin: 120px 0;
}
body[data-theme="dark"] .day.today {
  background: rgba(46, 31, 68, 0.90);
}
.day-head {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-height: 28px; cursor: pointer;
  padding-bottom: 10px; border-bottom: 1px dashed var(--brand-5); margin-bottom: 8px;
}
.day-date { font-size: 14.5px; font-weight: 800; color: var(--ink-1); }
.day.today .day-date { color: var(--brand); }
.day.done .day-date { color: var(--ink-3); }
.day-week { font-size: 12px; color: var(--ink-3); }
.today-tag {
  font-size: 11.5px; font-weight: 700; color: var(--brand);
  background: var(--brand-6); padding: 2px 8px; border-radius: var(--r-full);
}
.miss-tag { font-size: 11.5px; font-weight: 700; color: var(--fx-danger-ink); }
.day-edit { margin-left: auto; }
.day-meta { width: 100%; display: inline-flex; align-items: baseline; gap: 6px; }
.day-count {
  font-size: 11.5px; color: var(--brand); background: var(--brand-6);
  padding: 2px 9px; border-radius: var(--r-full); font-weight: 600;
}
.day-load { font-size: 12px; color: var(--ink-3); }
.points {
  margin: 4px 0 0; padding: 0 0 0 23px;
  list-style: none;
  font-size: 13px; line-height: 1.7; color: var(--ink-2);
}
.points li { word-break: break-word; }
.point-item {
  display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
  padding: 1px 0;
}
.point-text { min-width: 0; flex: 1; }
.point-chapter { display: block; color: var(--ink-3); font-size: 11px; line-height: 1.4; }
.point-detail summary { cursor: pointer; color: var(--ink-1); }
.point-detail ul { margin: 4px 0 6px; padding-left: 1.25em; color: var(--ink-2); }
.day-draft { margin: 0; padding-left: 24px; max-height: min(40vh, 340px); overflow: auto; }
.day-draft li { padding: 5px 0; }
.day-draft li > span { overflow-wrap: anywhere; }
.day-draft small { color: var(--ink-3); }
.day-editor-add { display: flex; gap: 8px; margin-top: 12px; }
.day-editor-add > :is(.el-input, .el-select) { flex: 1; min-width: 0; }

.point-ops {
  flex-shrink: 0; display: inline-flex; align-items: center; gap: 8px;
  opacity: 0.42; transition: opacity 0.15s ease;
}
.day.today .point-ops { opacity: 0.85; }
.point-item:hover .point-ops,
.point-item:focus-within .point-ops { opacity: 1; }
.pt-act {
  border: 0; background: none; padding: 1px 4px; border-radius: var(--r-xs);
  font: inherit; font-size: 12px; font-weight: 500; color: var(--brand);
  cursor: pointer; text-decoration: none;
  transition: background-color 0.12s ease, color 0.12s ease;
}
.pt-act:hover { background: var(--brand-6); color: var(--brand-dark); }
.day.done .point-text { color: var(--ink-3); text-decoration: line-through; }
.day.done .rv-mark { text-decoration: none; }
.day.done .point-ops { text-decoration: none; opacity: 0.35; }
.day.done .point-item:hover .point-ops { opacity: 0.9; }
@media (hover: none) {
  .point-ops { opacity: 0.9; }
}
.rv-mark { margin-right: 6px; font-size: 12px; font-weight: 600; color: var(--fx-primary); }
.day-empty { font-size: 12.5px; color: var(--ink-3); }

/* 弹窗 */
.how { padding: 0 0 12px; margin-bottom: 16px; border-bottom: 1px solid var(--line-1); }
.how-title { font-size: 13px; font-weight: 600; color: var(--ink-1); margin-bottom: 3px; }
.how-text { margin: 0; font-size: 12.5px; line-height: 1.7; color: var(--ink-3); }
.unit { margin-left: 8px; font-size: 13px; color: var(--ink-2); }
.form-hint { margin: -4px 0 0 96px; }

@media (max-width: 640px) {
  .review-wrap { padding: 2px 0 4px; gap: 12px; }
  .review-head { padding: 12px 14px; }
  .head-ops { width: 100%; }
  .exam-card { padding: 16px 14px; }
  .e-ops { margin-left: 0; }
  .days { grid-template-columns: 1fr; margin-left: 0; margin-right: 0; }
  .day { padding: 14px 14px 14px 16px; }
  .points { padding-left: 18px; }
  .tree-sec { flex-direction: column; gap: 1px; }
  .tree-sec-name { min-width: 0; max-width: none; }
  .form-hint { margin-left: 0; }
}

/* 窄屏：头部操作分出一行，任务标题与知识点可换行，操作始终可点 */
@media (max-width: 600px) {
  .review-head { padding: 12px 52px 10px 12px; gap: 8px; }
  .head-text { flex-basis: 100%; }
  .head-ops {
    width: 100%; gap: 6px; padding-top: 10px;
    border-top: 1px solid var(--line-1);
  }
  .head-ops :deep(.el-button) { min-height: 36px; }
  .head-ops :deep(.el-button.is-text) { padding-left: 6px; padding-right: 6px; }
  .head-ops :deep(.el-button--primary) { flex: 1 1 100%; margin-top: 2px; }

  .exam-card { padding: 14px 12px; }
  .e-head { gap: 8px; }
  .e-title { overflow-wrap: anywhere; }
  .e-meta { gap: 2px 10px; }
  .e-ops { width: 100%; margin: 2px 0 0; gap: 2px; }
  .e-ops :deep(.el-button.is-text) { min-height: 34px; padding: 6px 8px; }
  .e-progress { margin-top: 12px; }
  .e-stats { row-gap: 2px; }

  .tree summary { min-height: 40px; }
  .tree-body { padding-left: 12px; }
  .tree-pts { overflow-wrap: anywhere; }

  .days { margin-left: 0; margin-right: 0; }
  .day { padding: 12px 12px 12px 15px; }
  .day-meta { margin-left: 0; width: 100%; flex-wrap: wrap; gap: 2px 8px; }
  .points { padding-left: 20px; }
  .point-item { flex-wrap: wrap; }
  .point-text { flex-basis: 100%; }
  .point-ops { opacity: 1; margin-left: auto; }
  .pt-act { min-height: 30px; padding: 4px 8px; }

  .today-bar { padding: 10px 12px; }
}
</style>
