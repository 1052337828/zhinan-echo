<script setup lang="ts">
/**
 * 从通知文字 / 截图里提取截止任务 —— 先预览、再由用户确认。
 *
 * 流程：粘贴文字或选图 → 调预览接口（不入库）→ 表格里逐条过目、改任务名和时间 →
 * 勾选要加的 → 「确认添加」才真正写入看板。
 * 日期不存在 / 已过期 / 已存在的条目默认锁定；用户把时间（或任务名）改好后可以照常添加。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage, ElNotification } from 'element-plus'
import { api, type ExamChangeNotice } from '../api'
import ExamChangeCard from './ExamChangeCard.vue'
import { broadcast } from './echoBus'
import { toPickerValue } from './viewUtils'
import '../views/features.css'

/** 预览接口返回的候选任务（还没入库） */
type Candidate = {
  title: string
  due_at: string
  detail?: string
  priority: string
  course?: string
  invalid?: string        // 日历上不存在的日期，如「2月30日」
  stale?: boolean         // 截止时间已经过去
  year_rolled?: boolean   // 没写年份、今年的这个日子又已经过了，按明年记
  duplicate?: boolean     // 看板里已经有同名的任务
  source?: string
}
/** 表格里的一行：候选 + 勾选状态 */
type Row = {
  c: Candidate
  origTitle: string       // 刚识别出来时的任务名，用来判断用户改过没有
  origDue: string
  checked: boolean
  locked: boolean         // 日期不存在 / 已过期 / 已存在：改好之前不能勾选
  err: string
}
type Status = 'invalid' | 'stale' | 'dup' | 'rolled' | 'ok'

const props = defineProps<{
  modelValue: boolean
  courses?: Array<{ id: number; name: string }>
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'committed', count: number): void
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const localCourses = ref<Array<{ id: number; name: string }>>([])
const courseNames = computed(() => {
  const src = (props.courses && props.courses.length) ? props.courses : localCourses.value
  return Array.from(new Set(src.map(c => (c.name || '').trim()).filter(Boolean)))
})
watch(visible, async (open) => {
  if (open && (!props.courses || !props.courses.length)) {
    try {
      const res = await api.courses()
      localCourses.value = Array.isArray(res?.items) ? res.items : []
    } catch { /* ignore */ }
  }
})

const PRIORITIES = [
  { value: 'high', label: '高' },
  { value: 'medium', label: '中' },
  { value: 'low', label: '低' },
]

const mode = ref<'paste' | 'ocr'>('paste')
const text = ref('')
const recognizing = ref(false)
const committing = ref(false)
const looked = ref(false)        // 是否已经识别过一次
const message = ref('')          // 后端给的一句话说明（没识别到时给用户看）
const rows = ref<Row[]>([])
const examChange = ref<ExamChangeNotice | null>(null)
const resultEl = ref<HTMLElement | null>(null)

// 截图识别
const imgInput = ref<HTMLInputElement | null>(null)
const dragOver = ref(false)
const ocrText = ref('')
const ocrDown = ref('')          // 服务器没有 OCR 引擎时，显示后端给的原因
const ocrEngine = ref('')        // vision（多模态大模型）或 paddleocr（本地 OCR）

/** 输入框里的示例日期跟着今天的日期走（写死的话过了日子就成了过期示例） */
function dateAfter(offset: number): string {
  const d = new Date()
  d.setDate(d.getDate() + offset)
  return `${d.getMonth() + 1}月${d.getDate()}日`
}
const exampleDate = dateAfter(3)
const placeholder = [
  '把群通知、作业要求、课程安排粘贴到这里，我会找出其中所有带截止时间的任务。',
  '示例：',
  `各位同学：数据库第 4 次作业请于 ${exampleDate} 23:59 前提交至学习通。`,
  `软件工程中期报告 ${dateAfter(6)} 下午 5 点截止。`,
].join('\n')

const checkedRows = computed(() => rows.value.filter(r => r.checked))
const addableRows = computed(() => rows.value.filter(r => !r.locked))
const allAddableChecked = computed(() =>
  addableRows.value.length > 0 && addableRows.value.every(r => r.checked))

function statusOf(r: Row): Status {
  const c = r.c
  if (c.invalid) return 'invalid'
  if (c.stale) return 'stale'
  if (c.duplicate) return 'dup'
  if (c.year_rolled) return 'rolled'
  return 'ok'
}

function isValidFutureDue(dueStr: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(dueStr || '')) return false
  const t = new Date(dueStr.replace(' ', 'T')).getTime()
  return Number.isFinite(t) && t >= Date.now() - 60 * 1000
}

/** 这一行现在能不能勾选：日期不存在 / 已过期的，必须改为晚于现在的有效时间；已存在的，改任务名或时间即可 */
function isLocked(r: Row): boolean {
  const s = statusOf(r)
  if (s === 'ok' || s === 'rolled') return false
  const dueChanged = r.c.due_at !== r.origDue
  if (s === 'dup') return !(dueChanged || r.c.title.trim() !== r.origTitle)
  return !(dueChanged && isValidFutureDue(r.c.due_at))
}

function tagOf(r: Row): { label: string; type: 'success' | 'info' | 'warning' | 'danger' } {
  const s = statusOf(r)
  if (!r.locked) {
    if (s === 'rolled') return { label: '日期已过，按明年记，请确认', type: 'warning' }
    if (s !== 'ok') return { label: '已修改', type: 'success' }
    return { label: '可添加', type: 'success' }
  }
  if (s === 'invalid') return { label: '日期不存在', type: 'danger' }
  if (s === 'stale') return { label: '已过期', type: 'danger' }
  return { label: '已存在', type: 'warning' }
}

/** 用户改了任务名 / 时间之后重新判断能不能添加；刚改好的那一行自动帮你勾上 */
function onEdit(r: Row) {
  const lock = isLocked(r)
  if (lock) r.checked = false
  else if (r.locked) r.checked = true
  r.locked = lock
  r.err = ''
}

function selectAll() {
  const on = !allAddableChecked.value
  rows.value.forEach((r) => { if (!r.locked) r.checked = on })
}

/** 把预览接口的结果铺到表格里：可添加的默认勾选，其余锁定 */
function applyResult(d: any) {
  const list: Candidate[] = Array.isArray(d?.items) ? d.items : []
  message.value = d?.message || ''
  examChange.value = d?.exam_change || null
  rows.value = list.map((raw, i) => {
    const c: Candidate = { ...raw }
    c.title = c.title || ''
    c.due_at = toPickerValue(c.due_at)
    if (!PRIORITIES.some(p => p.value === c.priority)) c.priority = 'medium'
    const row: Row = { c, origTitle: c.title.trim(), origDue: c.due_at, checked: false, locked: false, err: '' }
    row.locked = isLocked(row)
    // 默认只勾选「原样就能加」的。顺延到明年的那条多半是早就过期的旧通知，留给用户自己确认
    row.checked = !row.locked && statusOf(row) === 'ok'
    return row
  })
  looked.value = true
  nextTick(() => resultEl.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }))
}

/** 文字提取：预览，不写入 */
async function recognize(content: string) {
  const t = (content || '').trim()
  if (t.length < 2) return ElMessage.warning('先粘贴一段写了截止时间的文字')
  recognizing.value = true
  examChange.value = null
  try {
    applyResult(await api.extractDdlPreview(t))
  } catch { /* api 层已提示 */ } finally { recognizing.value = false }
}

function pickImage() { imgInput.value?.click() }

function onImgPick(e: Event) {
  const t = e.target as HTMLInputElement
  const file = t.files?.[0]
  t.value = ''
  if (file) runOcr(file)
}

function onDrop(e: DragEvent) {
  dragOver.value = false
  const file = e.dataTransfer?.files?.[0]
  if (file) runOcr(file)
}

/** 直接把截图粘贴进来（Ctrl / ⌘ + V） */
function onPaste(e: ClipboardEvent) {
  if (mode.value !== 'ocr') return          // 粘贴文字模式下让输入框照常处理
  const items = Array.from(e.clipboardData?.items || [])
  for (const it of items) {
    if (!it.type.startsWith('image/')) continue
    const file = it.getAsFile()
    if (file) {
      e.preventDefault()
      runOcr(file)
      return
    }
  }
}

/** 截图识别：OCR → 提取，同样只是预览 */
async function runOcr(file: File) {
  const isImage = /^image\/(jpeg|png)$/.test(file.type) || /\.(jpe?g|png)$/i.test(file.name)
  if (!isImage) return ElMessage.warning('请选择 JPG / PNG 图片')
  if (file.size > 10 * 1024 * 1024) return ElMessage.warning('图片请小于 10MB')
  const form = new FormData()
  form.append('image', file)
  recognizing.value = true
  examChange.value = null
  ocrDown.value = ''
  ocrEngine.value = ''
  try {
    const d = await api.ocrDdlPreview(form)
    ocrText.value = d?.ocr_text || ''
    ocrEngine.value = d?.engine || ''
    applyResult(d)
  } catch (e: any) {
    // 服务器没有 OCR 引擎（或识别失败）：把后端给的原因留在面板上，并请用户改用粘贴文字
    rows.value = []
    looked.value = false
    ocrText.value = ''
    ocrEngine.value = ''
    ocrDown.value = e?.message || '服务器暂时无法识别图片'
  } finally { recognizing.value = false }
}

/** 确认添加：只有勾选的、信息完整的条目会写入看板 */
async function commit() {
  const list = checkedRows.value
  if (!list.length) return ElMessage.warning('请先勾选要添加的任务')
  let bad = 0
  for (const r of list) {
    r.err = ''
    if (!r.c.title.trim()) r.err = '请填写任务名'
    else if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(r.c.due_at)) r.err = '请选择有效的截止时间'
    if (r.err) bad++
  }
  if (bad) {
    ElMessage.warning(`有 ${bad} 条信息不完整，请补全后再添加`)
    return
  }
  committing.value = true
  try {
    const d = await api.commitDdlCandidates(list.map(r => ({
      title: r.c.title.trim(),
      due_at: r.c.due_at,
      detail: r.c.detail || '',
      priority: r.c.priority,
      course: r.c.course || '',
      source: r.c.source === 'ocr' ? 'ocr' : 'text',
    })))
    const created = Array.isArray(d?.items) ? d.items.length : (typeof d?.count === 'number' ? d.count : list.length)
    const skipped: string[] = Array.isArray(d?.skipped) ? d.skipped : []
    ElNotification({
      type: skipped.length ? 'warning' : 'success',
      title: skipped.length ? `已添加 ${created} 条，跳过 ${skipped.length} 条` : `已添加 ${created} 条截止任务`,
      message: skipped.length ? skipped.join('；') : '到时间会按 7 天 / 3 天 / 1 天 / 1 小时分档提醒',
      duration: 4500,
    })
    if (list.some(r => (r.c.course || '').trim())) {
      broadcast('courses', 'DdlExtractDialog')
    }
    emit('committed', created)
    visible.value = false
  } catch { /* api 层已提示 */ } finally { committing.value = false }
}

/** 关掉弹窗后清空，下次打开从头开始 */
function reset() {
  mode.value = 'paste'
  text.value = ''
  rows.value = []
  looked.value = false
  message.value = ''
  examChange.value = null
  ocrText.value = ''
  ocrDown.value = ''
  ocrEngine.value = ''
}
</script>

<template>
  <el-dialog v-model="visible" title="从通知里提取截止任务" width="min(840px, 95vw)" align-center append-to-body
             :close-on-click-modal="false" class="fx-dialog fx-scope fx-touch" @closed="reset" @paste="onPaste">
    <div class="fx-dialog-body extract">
      <el-radio-group v-model="mode" class="extract-mode" aria-label="提取方式">
        <el-radio-button value="paste">粘贴文字</el-radio-button>
        <el-radio-button value="ocr">截图识别</el-radio-button>
      </el-radio-group>

      <!-- 粘贴文字 -->
      <template v-if="mode === 'paste'">
        <el-input v-model="text" type="textarea" :rows="6" maxlength="20000" resize="vertical"
                  :placeholder="placeholder" aria-label="粘贴通知文字" />
        <div class="extract-ops">
          <span class="fx-hint">识别结果会先给你过目，确认之后才会加入看板</span>
          <el-button type="primary" :loading="recognizing" @click="recognize(text)">识别截止任务</el-button>
        </div>
      </template>

      <!-- 截图识别 -->
      <div v-else class="ocr">
        <div class="ocr-zone" :class="{ drag: dragOver, busy: recognizing }"
             role="button" tabindex="0" aria-label="选择或粘贴截图"
             @click="pickImage" @keydown.enter="pickImage"
             @dragover.prevent="dragOver = true" @dragleave="dragOver = false" @drop.prevent="onDrop">
          <input ref="imgInput" type="file" accept="image/jpeg,image/png,.jpg,.jpeg,.png" hidden @change="onImgPick" />
          <div class="ocr-icon"><el-icon :size="20"><Picture /></el-icon></div>
          <div class="ocr-main">
            <b>{{ recognizing ? '正在识别图片里的截止任务…' : '点击选择截图，或把图片拖到这里' }}</b>
            <p>支持 JPG / PNG · 视觉大模型或本地 OCR 识图 · 支持 Ctrl / ⌘ + V 粘贴截图</p>
          </div>
          <el-button v-if="!recognizing" @click.stop="pickImage">选择图片</el-button>
        </div>

        <div v-if="ocrDown" class="ocr-down">
          <div class="ocr-down-title">
            <el-icon><Warning /></el-icon>
            <span>截图识别暂时不可用</span>
          </div>
          <p>{{ ocrDown }}</p>
          <el-button size="small" text type="primary" @click="mode = 'paste'">改用粘贴文字</el-button>
        </div>

        <div v-if="ocrText && !ocrDown" class="ocr-text">
          <div class="ocr-text-head">识别出的文字（可以修改，改完点「重新提取」）</div>
          <el-input v-model="ocrText" type="textarea" :rows="4" maxlength="20000" resize="vertical" aria-label="识别出的文字" />
          <div class="extract-ops">
            <span class="fx-hint">识别有错字时，直接在上面改正即可</span>
            <el-button :loading="recognizing" @click="recognize(ocrText)">重新提取</el-button>
          </div>
        </div>
      </div>

      <!-- 识别结果 -->
      <div v-if="examChange && !recognizing" ref="resultEl">
        <ExamChangeCard :key="examChange.status === 'preview' ? examChange.confirmation.revision : examChange.message" :change="examChange" />
      </div>
      <div v-else-if="looked && !rows.length && !recognizing" ref="resultEl" class="result">
        <div class="result-empty">
          <el-icon :size="16"><Search /></el-icon>
          <div>
            <b>{{ message || '没有识别到截止任务' }}</b>
            <p>请确认文字里同时写清楚了「要做什么」和「什么时候截止」（例如「数据库作业 {{ exampleDate }} 23:59 截止」），可以直接在上面改一改再识别一次。</p>
          </div>
        </div>
      </div>

      <div v-if="rows.length" ref="resultEl" class="result">
        <div class="result-head">
          <b>识别到 {{ rows.length }} 条</b>
          <span v-if="mode === 'ocr' && ocrEngine" class="result-engine">
            {{ ocrEngine === 'vision' ? '当前模型识图' : 'OCR 识别' }}
          </span>
          <span class="fx-hint">· 任务名和时间都可以直接改</span>
          <div class="fx-grow" />
          <el-button size="small" text type="primary" @click="selectAll">
            {{ allAddableChecked ? '取消全选' : '全选可添加项' }}
          </el-button>
        </div>

        <div class="cand-table">
          <div class="cand cand-th" aria-hidden="true">
            <span></span><span>状态</span><span>任务名</span><span>课程</span><span>截止时间</span><span>优先级</span>
          </div>

          <div v-for="(r, i) in rows" :key="i" class="cand" :class="{ locked: r.locked, on: r.checked, 'has-err': !!r.err }">
            <div class="c-check">
              <el-checkbox :model-value="r.checked" :disabled="r.locked" :aria-label="`选择第 ${i + 1} 条`"
                           @change="(v: any) => { r.checked = !!v }" />
            </div>
            <div class="c-status">
              <el-tooltip :disabled="!r.c.invalid" :content="r.c.invalid" placement="top">
                <span class="c-status-text" :class="tagOf(r).type">{{ tagOf(r).label }}</span>
              </el-tooltip>
            </div>
            <div class="c-title">
              <el-input v-model="r.c.title" placeholder="任务名（必填）" maxlength="60" aria-label="任务名" @input="onEdit(r)" />
            </div>
            <div class="c-course">
              <el-select
                v-model="r.c.course"
                clearable
                filterable
                allow-create
                default-first-option
                placeholder="可选/新建"
                popper-class="fx-popper"
                aria-label="所属课程"
              >
                <el-option v-for="cn in courseNames" :key="cn" :label="cn" :value="cn" />
              </el-select>
            </div>
            <div class="c-due">
              <el-date-picker v-model="r.c.due_at" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" format="YYYY-MM-DD HH:mm"
                              :clearable="false" placeholder="截止时间" popper-class="fx-popper" aria-label="截止时间"
                              @change="onEdit(r)" />
            </div>
            <div class="c-prio">
              <el-select v-model="r.c.priority" popper-class="fx-popper" aria-label="优先级">
                <el-option v-for="p in PRIORITIES" :key="p.value" :label="`${p.label}优先级`" :value="p.value" />
              </el-select>
            </div>
            <div class="c-detail">
              <span v-if="r.err" class="c-err">{{ r.err }}</span>
              <span v-else>{{ r.c.detail }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="fx-dialog-footer">
        <span v-if="!examChange" class="fx-hint">{{ rows.length ? `已勾选 ${checkedRows.length} / ${rows.length} 条` : '确认之前不会写入看板' }}</span>
        <div class="fx-grow" />
        <el-button @click="visible = false">{{ examChange ? '关闭' : '取消' }}</el-button>
        <el-button v-if="!examChange" type="primary" :loading="committing" :disabled="!checkedRows.length" @click="commit">
          确认添加 {{ checkedRows.length }} 条
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.extract { display: flex; flex-direction: column; gap: 16px; }
.extract-mode { align-self: flex-start; }
.extract-ops { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }

/* 截图 */
.ocr { display: flex; flex-direction: column; gap: 12px; }
.ocr-zone {
  display: flex; align-items: center; gap: 14px; padding: 16px 18px;
  border: 1px dashed var(--line-2); border-radius: var(--r-md);
  background: transparent; cursor: pointer;
  transition: border-color .15s, background-color .15s;
}
.ocr-zone:hover, .ocr-zone.drag { border-color: var(--fx-primary); background: var(--brand-7); }
.ocr-zone.busy { pointer-events: none; opacity: 0.7; }
.ocr-zone:focus-visible { outline: 2px solid var(--fx-primary); outline-offset: 2px; }
.ocr-icon { color: var(--ink-3); flex-shrink: 0; display: flex; align-items: center; }
.ocr-main { flex: 1; min-width: 0; }
.ocr-main b { color: var(--ink-1); font-size: 14px; font-weight: 600; }
.ocr-main p { margin: 4px 0 0; font-size: 12.5px; color: var(--ink-3); line-height: 1.6; }
.ocr-down { padding: 2px 0 2px 12px; border-left: 2px solid var(--fx-warning); }
.ocr-down-title { display: flex; align-items: center; gap: 6px; font-size: 13px; font-weight: 600; color: var(--ink-1); }
.ocr-down-title .el-icon { color: var(--fx-warning-ink); }
.ocr-down p { margin: 3px 0 4px; font-size: 12.5px; color: var(--ink-2); line-height: 1.7; }
.ocr-text-head { font-size: 13px; font-weight: 600; color: var(--ink-2); margin-bottom: 6px; }

/* 识别结果 */
.result { display: flex; flex-direction: column; gap: 10px; }
.result-head { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; font-size: 13.5px; color: var(--ink-1); }
.result-head b { font-weight: 600; }
.result-engine { font-size: 12.5px; color: var(--ink-3); }
.result-engine::before { content: '·'; margin-right: 6px; color: var(--ink-3); }
.result-empty { display: flex; gap: 10px; padding: 2px 0 2px 12px; border-left: 2px solid var(--line-2); }
.result-empty .el-icon { color: var(--ink-3); margin-top: 3px; flex-shrink: 0; }
.result-empty b { font-size: 13.5px; font-weight: 600; color: var(--ink-1); }
.result-empty p { margin: 4px 0 0; font-size: 12.5px; color: var(--ink-2); line-height: 1.7; }

/* 预览表格：行与行之间只用细线 */
.cand-table { display: block; }
.cand {
  display: grid;
  grid-template-columns: 28px 92px minmax(0, 1fr) 128px 186px 98px;
  grid-template-areas: "check status title course due prio" "check status detail detail detail detail";
  gap: 6px 8px; align-items: center;
  margin: 0 -12px; padding: 10px 12px;
  border-top: 1px solid var(--line-1);
  transition: background-color .15s;
}
.cand.on { background: var(--brand-7); }
.cand.locked { opacity: .78; }
.cand-th {
  padding: 4px 12px 2px; margin: 0 -12px;
  background: transparent; border: 0;
  font-size: 12px; color: var(--ink-3);
}
.c-check { grid-area: check; }
.c-status { grid-area: status; }
.c-title { grid-area: title; }
.c-course { grid-area: course; }
.c-due { grid-area: due; }
.c-prio { grid-area: prio; }
.c-detail {
  grid-area: detail; min-width: 0;
  font-size: 12.5px; color: var(--ink-3);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.c-status-text { font-size: 12px; font-weight: 500; line-height: 1.45; }
.c-status-text.success { color: var(--fx-success); }
.c-status-text.warning { color: var(--fx-warning-ink); }
.c-status-text.danger { color: var(--fx-danger-ink); }
.c-status-text.info { color: var(--ink-3); }
.c-err { color: var(--fx-danger-ink); font-weight: 600; }

/* 表格里的输入框排得紧一些（全局给输入框留的左右留白在这里太宽） */
.cand :deep(.el-input__wrapper) { padding: 1px 10px !important; border-radius: var(--r-sm) !important; }
.cand :deep(.el-select__wrapper) { border-radius: var(--r-sm); min-height: 32px; padding: 4px 10px; }
.cand :deep(.el-date-editor) { width: 100%; }

@media (max-width: 720px) {
  .cand {
    grid-template-columns: 24px 1fr;
    grid-template-areas: "check status" ". title" ". course" ". due" ". prio" ". detail";
    padding: 10px 12px;
  }
  .cand-th { display: none; }
  .c-detail { white-space: normal; }
  .ocr-zone { flex-wrap: wrap; padding: 14px; }
}
</style>
