<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import { broadcast } from './echoBus'
import { toPickerValue } from './viewUtils'
import PdfViewer from './PdfViewer.vue'
import MarkdownViewer from './MarkdownViewer.vue'
import { renderDocxFromUrl, splitPptxSlides, type PptxSlideCard } from '../utils/docxPreview'

const props = defineProps<{
  cards: any[]
  answered?: string
}>()
const emit = defineEmits<{
  (e: 'jump', v: string): void
  (e: 'uploaded', v: any[]): void
  (e: 'send', v: string): void
}>()

const ACCEPT = '.pdf,.doc,.docx,.ppt,.pptx,.txt,.md,.markdown,.text,.jpg,.jpeg,.png'

const picked = ref<{ idx: number; op: string } | null>(null)
function isAnswered(idx: number, card: any): boolean {
  return picked.value?.idx === idx || !!props.answered && (card.data.options || []).includes(props.answered)
}
function chosenOption(idx: number, card: any): string {
  if (picked.value?.idx === idx) return picked.value.op
  return (card.data.options || []).includes(props.answered) ? props.answered! : ''
}
function pick(idx: number, card: any, op: string) {
  if (isAnswered(idx, card)) return
  picked.value = { idx, op }
  emit('send', op)
}

const fmtDue = (iso: string) => (iso || '').replace('T', ' ').slice(5, 16)
const prioMap: Record<string, any> = { high: 'danger', medium: 'warning', low: 'info' }

const extOf = (f: any) => (f.file_type || (f.filename || '').split('.').pop() || '').toLowerCase()
function extLabel(f: any) {
  const e = extOf(f).toUpperCase()
  return (e || 'FILE').slice(0, 4)
}

async function openSource(s: any) {
  if (!s?.file_id) { emit('jump', 'library'); return }
  await openPreview({
    id: s.file_id,
    filename: s.filename,
    file_type: (s.filename || '').split('.').pop(),
    page: s.page || 0,
    section: s.section || '',
  })
}

// ============ 内嵌上传（upload_guide） ============
const guideDrag = ref(false)
const guideUploading = ref(false)
const guideInput = ref<HTMLInputElement | null>(null)

async function guideUpload(list: FileList | File[]) {
  const arr = Array.from(list)
  if (!arr.length) return
  guideUploading.value = true
  const form = new FormData()
  arr.forEach(f => form.append('files', f))
  try {
    const d = await api.upload('/api/files/upload', form)
    const ok: any[] = []
    d.results.forEach((r: any) => {
      if (r.ok) {
        ok.push({ ...r.file, ddl_hint: r.ddl_hint || null })
        ElMessage.success(`「${r.filename}」已入库`)
      } else ElMessage.error(`「${r.filename}」：${r.error}`)
    })
    if (ok.length) emit('uploaded', ok)
  } catch { /* api 层已提示 */ } finally {
    guideUploading.value = false
  }
}

function onGuideInput(e: Event) {
  const t = e.target as HTMLInputElement
  if (t.files) guideUpload(t.files)
  t.value = ''
}

function onGuideDrop(e: DragEvent) {
  guideDrag.value = false
  if (e.dataTransfer?.files) guideUpload(e.dataTransfer.files)
}

// ============ 共享预览弹窗 ============
const previewFile = ref<any>(null)
const previewUrl = ref('')
const previewText = ref('')
const previewHtml = ref('')
const previewSlides = ref<PptxSlideCard[]>([])
const previewLoading = ref(false)
const TEXT_EXT = ['md', 'markdown', 'txt', 'text']
const showPreview = ref(false)

const previewTitle = computed(() => {
  const f = previewFile.value
  if (!f) return ''
  const parts = [f.filename || '资料预览']
  if (f.page) parts.push(`第 ${f.page} 页`)
  if (f.section) parts.push(f.section)
  return parts.join(' · ')
})

const previewPage = computed<number>(() => {
  const n = Number(previewFile.value?.page)
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0
})

async function openPreview(f: any) {
  previewFile.value = f
  previewUrl.value = ''
  previewText.value = ''
  previewHtml.value = ''
  previewSlides.value = []
  showPreview.value = true
  previewLoading.value = true
  try {
    const ext = extOf(f)
    const baseUrl = await api.previewUrl(f.id)
    previewUrl.value = baseUrl
    if (TEXT_EXT.includes(ext)) {
      const r = await fetch(baseUrl)
      previewText.value = r.ok ? (await r.text()).slice(0, 100000) : ''
    } else if (ext === 'docx') {
      try {
        previewHtml.value = await renderDocxFromUrl(baseUrl)
      } catch {
        const detail = await api.fileDetail(f.id).catch(() => null)
        previewText.value = (detail?.content || '').slice(0, 60000)
      }
    } else if (['pptx', 'ppt'].includes(ext)) {
      const detail = await api.fileDetail(f.id).catch(() => null)
      const slides = splitPptxSlides(detail?.content || '', Array.isArray(detail?.outline) ? detail.outline : [])
      if (slides.length) previewSlides.value = slides
      else previewText.value = (detail?.content || '').slice(0, 60000)
    } else if (ext === 'doc') {
      const detail = await api.fileDetail(f.id).catch(() => null)
      previewText.value = (detail?.content || '').slice(0, 60000)
    }
  } catch {
    ElMessage.error('打不开这份文件，请刷新页面后再试')
    showPreview.value = false
  } finally {
    previewLoading.value = false
  }
}

const hintAdded = ref<Record<string, boolean>>({})
async function addFromHint(hint: any, key: string) {
  if (hintAdded.value[key]) return
  try {
    await api.addDdl({
      title: hint.title,
      due_at: hint.due_at,
      course_id: hint.course_id ?? undefined,
      priority: 'medium',
      detail: `来自上传文件「${hint.filename || ''}」的文件名截止时间识别`,
    })
    hintAdded.value[key] = true
    ElMessage.success(`已加入看板「${hint.title}」`)
    broadcast('ddl', 'chat')
  } catch { /* api 层已提示 */ }
}

// ============ 对话流内截图/文本识别出的 DDL 候选确认卡片 ============
const candCommitted = ref<Record<string, number>>({})
const candBusy = ref<Record<string, boolean>>({})

function candidateCheckedCount(items: any[]): number {
  return (items || []).filter(it => it && it._checked !== false && !it._locked).length
}

function onCandEdit(it: any) {
  if (!it) return
  if (it._locked) {
    const due = toPickerValue(it.due_at)
    const okDue = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(due) && new Date(due.replace(' ', 'T')).getTime() >= Date.now() - 60_000
    if (okDue && (it.title || '').trim()) {
      it._locked = false
      it._checked = true
      it.invalid = ''
      it.stale = false
    }
  }
}

async function commitCandidates(card: any, key: string) {
  if (candBusy.value[key] || candCommitted.value[key]) return
  const pickedList = (card.data?.items || []).filter((it: any) => it && it._checked !== false && !it._locked)
  if (!pickedList.length) {
    ElMessage.warning('请先勾选至少一条有效的截止任务')
    return
  }
  const payload = pickedList.map((it: any) => ({
    title: String(it.title || '').trim(),
    due_at: toPickerValue(it.due_at),
    detail: it.detail || '',
    priority: ['high', 'medium', 'low'].includes(it.priority) ? it.priority : 'medium',
    course: String(it.course || '').trim(),
    source: it.source === 'ocr' ? 'ocr' : 'text',
  }))
  if (payload.some((p: any) => !p.title || !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(p.due_at))) {
    ElMessage.warning('请确保已勾选任务的标题和截止时间（YYYY-MM-DD HH:MM）完整有效')
    return
  }
  candBusy.value[key] = true
  try {
    const d = await api.commitDdlCandidates(payload)
    const count = Array.isArray(d?.items) ? d.items.length : (typeof d?.count === 'number' ? d.count : payload.length)
    candCommitted.value[key] = count
    ElMessage.success(`已将 ${count} 条任务写入 DDL 看板`)
    broadcast('ddl', 'chat')
    if (payload.some((p: any) => p.course)) broadcast('courses', 'chat')
  } catch { /* api 层已提示 */ } finally {
    candBusy.value[key] = false
  }
}
function closePreview() {
  showPreview.value = false
  previewUrl.value = ''
  previewText.value = ''
  previewHtml.value = ''
  previewSlides.value = []
}
async function download(f: any) {
  if (!f?.id) return
  try {
    await api.downloadFile(f.id, f.filename || '文件')
  } catch { /* api 层已提示 */ }
}

async function undoAdded(card: any) {
  try {
    await ElMessageBox.confirm(`撤销刚才记下的「${card.data.title}」？这条任务会从看板里删除。`, '撤销',
                               { type: 'warning', confirmButtonText: '删除', cancelButtonText: '留着' })
  } catch { return }
  try {
    await api.deleteDdl(card.data.id)
    ElMessage.success('已删除')
    window.dispatchEvent(new CustomEvent('echo:refresh', { detail: { scope: 'ddl', source: 'chat' } }))
  } catch { /* api 层已提示 */ }
}
const previewKind = computed(() => {
  const t = previewFile.value ? extOf(previewFile.value) : ''
  if (t === 'pdf') return 'pdf'
  if (['jpg', 'jpeg', 'png', 'gif', 'webp'].includes(t)) return 'image'
  if (['md', 'markdown'].includes(t) && previewText.value) return 'markdown'
  if (previewHtml.value) return 'docx'
  if (previewSlides.value.length) return 'pptx'
  if (previewText.value) return 'text'
  return 'other'
})
</script>

<template>
  <div class="cards">
    <div v-for="(card, idx) in cards" :key="card.type + '-' + idx" class="card-inner">
      <!-- DDL 列表卡片 -->
      <template v-if="card.type === 'ddl_list' && card.data.items?.length">
        <div class="card-title" @click="emit('jump', 'ddl')">
          <el-icon :size="14"><AlarmClock /></el-icon>
          <span>待办清单</span>
          <span class="ct-hint">查看看板 →</span>
        </div>
        <div v-for="it in card.data.items.slice(0, 8)" :key="it.id" class="row ddl-row">
          <el-tag :type="prioMap[it.priority] || 'info'" size="small" effect="light">
            {{ it.days_left <= 1 ? '急' : it.priority === 'high' ? '高' : it.priority === 'low' ? '低' : '中' }}
          </el-tag>
          <span class="ddl-title">{{ it.title }}</span>
          <span class="ddl-due">{{ fmtDue(it.due_at) }}</span>
        </div>
      </template>

      <!-- 新增 DDL 确认 -->
      <template v-else-if="card.type === 'ddl_added'">
        <div class="card-title ok">
          <el-icon :size="14"><CircleCheck /></el-icon>
          <span>已加入 DDL 看板</span>
        </div>
        <div class="row">
          <span class="ddl-title">{{ card.data.title }}</span>
          <span class="ddl-due">{{ fmtDue(card.data.due_at) }}</span>
        </div>
        <div class="card-actions">
          <button class="link-btn" @click="emit('jump', 'ddl')">查看看板</button>
          <button v-if="card.data.id" class="link-btn danger" @click="undoAdded(card)">撤销</button>
        </div>
      </template>

      <!-- 引用来源 -->
      <template v-else-if="card.type === 'sources'">
        <div class="card-title">
          <el-icon :size="14"><Reading /></el-icon>
          <span>引用来源</span>
          <span class="ct-hint">点击打开原文</span>
        </div>
        <template v-if="card.data.items?.length">
          <div
            v-for="s in card.data.items"
            :key="s.index"
            class="src-row link"
            role="button"
            tabindex="0"
            @click="openSource(s)"
            @keydown.enter="openSource(s)"
          >
            <span class="src-no">[{{ s.index }}]</span>
            <span class="src-name">{{ s.filename }}</span>
            <span v-if="s.section" class="src-sec">{{ s.section }}</span>
            <span v-if="s.page" class="src-page">第 {{ s.page }} 页</span>
          </div>
        </template>
        <template v-else>
          <div v-for="(s, i) in card.data.sources" :key="i" class="src-row">{{ s }}</div>
        </template>
      </template>

      <!-- 相关资料列表 -->
      <template v-else-if="card.type === 'files'">
        <div class="card-title" @click="emit('jump', 'library')">
          <el-icon :size="14"><Collection /></el-icon>
          <span>相关资料</span>
          <span class="ct-hint">打开资料库 →</span>
        </div>
        <div v-for="f in card.data.items.slice(0, 6)" :key="f.id" class="file-line">
          <span class="ext-label">{{ extLabel(f) }}</span>
          <span class="file-name" :title="f.filename">{{ f.filename }}</span>
          <span class="file-meta">{{ [f.type, f.course].filter(Boolean).join(' · ') }}</span>
          <button v-if="f.id" class="icon-btn" @click="openPreview(f)" title="预览" aria-label="预览">
            <el-icon :size="14"><View /></el-icon>
          </button>
          <button v-if="f.id" class="icon-btn" @click="download(f)" title="下载" aria-label="下载">
            <el-icon :size="14"><Download /></el-icon>
          </button>
        </div>
      </template>

      <!-- 导出 -->
      <template v-else-if="card.type === 'export'">
        <div class="card-title">
          <el-icon :size="14"><Download /></el-icon>
          <span>导出清单</span>
        </div>
        <div v-for="it in card.data.items" :key="it.path" class="row export-row">
          <div class="export-text">
            <span>{{ it.label }}</span>
            <small v-if="it.hint">{{ it.hint }}</small>
          </div>
          <button class="link-btn" @click="api.exportFile(it.path, it.filename)">下载</button>
        </div>
      </template>

      <!-- 内嵌上传引导 -->
      <template v-else-if="card.type === 'upload_guide'">
        <div class="card-title">
          <el-icon :size="14"><UploadFilled /></el-icon>
          <span>上传资料到资料库</span>
        </div>
        <div
          class="guide-zone"
          :class="{ drag: guideDrag }"
          @dragover.prevent="guideDrag = true"
          @dragleave="guideDrag = false"
          @drop.prevent="onGuideDrop"
          @click="guideInput?.click()"
        >
          <div class="guide-icon">
            <el-icon :size="20" :class="{ 'is-loading': guideUploading }">
              <Loading v-if="guideUploading" />
              <UploadFilled v-else />
            </el-icon>
          </div>
          <div class="guide-text">
            <b>{{ guideUploading ? '解析入库中…' : '点击选择或拖拽文件到这里' }}</b>
            <p>{{ card.data.tip }}</p>
          </div>
          <input ref="guideInput" type="file" multiple hidden :accept="ACCEPT" @change="onGuideInput" />
        </div>
        <div v-if="card.data.recent?.length" class="recent-row">
          <span class="recent-label">最近上传的 {{ card.data.recent.length }} 份：</span>
          <span v-for="r in card.data.recent" :key="r.id" class="recent-chip" @click="openPreview(r)">
            <el-icon :size="12"><Document /></el-icon>
            <span>{{ r.filename }}</span>
          </span>
        </div>
      </template>

      <!-- 候选确认卡片 -->
      <template v-else-if="card.type === 'confirm'">
        <div v-if="card.data.options?.length" class="confirm-ops">
          <button
            v-for="op in card.data.options"
            :key="op"
            class="op-chip"
            :class="{ chosen: op === chosenOption(idx, card) }"
            :disabled="isAnswered(idx, card)"
            @click="pick(idx, card, op)"
          >{{ op }}</button>
        </div>
        <div v-else class="confirm-hint">直接回复即可，我会继续处理</div>
      </template>

      <!-- 文件名识别 DDL 提示 -->
      <template v-else-if="card.type === 'ddl_hint' && card.data?.title">
        <div class="card-title">
          <el-icon :size="14"><AlarmClock /></el-icon>
          <span>从文件名识别出截止时间</span>
          <span v-if="card.data.course" class="ct-hint">{{ card.data.course }}</span>
        </div>
        <div class="row">
          <span class="ddl-title">{{ card.data.title }}</span>
          <span class="ddl-due">{{ fmtDue(card.data.due_at) }}</span>
        </div>
        <div class="card-actions">
          <button
            class="link-btn"
            :disabled="!!hintAdded[idx + '-' + card.data.title]"
            @click="addFromHint(card.data, idx + '-' + card.data.title)"
          >
            {{ hintAdded[idx + '-' + card.data.title] ? '已加入看板' : '一键加入 DDL 看板' }}
          </button>
          <button class="link-btn" @click="emit('jump', 'ddl')">查看看板</button>
        </div>
      </template>

      <!-- 截图 / 群通知识别出的 DDL 候选确认卡片 -->
      <template v-else-if="card.type === 'ddl_candidates' && card.data">
        <div class="card-title">
          <el-icon :size="14"><AlarmClock /></el-icon>
          <span>从截图中识别到 {{ (card.data.items || []).length }} 条截止任务</span>
          <span v-if="card.data.engine" class="ct-hint">
            {{ card.data.engine === 'vision' ? '视觉模型识别' : 'OCR 识别' }}
          </span>
        </div>
        <div class="cand-list">
          <div
            v-for="(it, ci) in (card.data.items || [])"
            :key="'cand-' + ci"
            class="cand-row"
            :class="{ locked: it._locked }"
          >
            <input
              type="checkbox"
              class="cand-check"
              :checked="it._checked !== false && !it._locked"
              :disabled="it._locked || !!candCommitted['c-' + idx]"
              @change="it._checked = ($event.target as HTMLInputElement).checked"
            />
            <div class="cand-fields">
              <input
                v-model="it.title"
                class="cand-in title"
                placeholder="任务名称"
                :disabled="!!candCommitted['c-' + idx]"
                @input="onCandEdit(it)"
              />
              <div class="cand-sub">
                <input
                  v-model="it.course"
                  class="cand-in course"
                  placeholder="课程（可选）"
                  :disabled="!!candCommitted['c-' + idx]"
                />
                <input
                  v-model="it.due_at"
                  class="cand-in due"
                  placeholder="YYYY-MM-DD HH:MM"
                  :disabled="!!candCommitted['c-' + idx]"
                  @input="onCandEdit(it)"
                />
                <select v-model="it.priority" class="cand-sel" :disabled="!!candCommitted['c-' + idx]">
                  <option value="high">高</option>
                  <option value="medium">中</option>
                  <option value="low">低</option>
                </select>
                <span v-if="it.invalid" class="cand-flag err">日期无效</span>
                <span v-else-if="it.stale" class="cand-flag err">已过期</span>
                <span v-else-if="it.duplicate" class="cand-flag warn">看板已有</span>
              </div>
            </div>
          </div>
        </div>
        <div class="card-actions">
          <button
            v-if="!candCommitted['c-' + idx]"
            class="link-btn"
            :disabled="!!candBusy['c-' + idx] || !candidateCheckedCount(card.data.items)"
            @click="commitCandidates(card, 'c-' + idx)"
          >
            {{ candBusy['c-' + idx] ? '正在写入…' : `确认加入看板（${candidateCheckedCount(card.data.items)} 项）` }}
          </button>
          <span v-else class="cand-done">已加入 {{ candCommitted['c-' + idx] }} 条到 DDL 看板</span>
          <button class="link-btn" @click="emit('jump', 'ddl')">查看看板</button>
        </div>
      </template>

      <!-- 今日学业简报 -->
      <template v-else-if="card.type === 'briefing' && card.data">
        <div class="card-title" @click="emit('jump', 'dashboard')">
          <el-icon :size="14"><DataAnalysis /></el-icon>
          <span>今日学业简报 · {{ card.data.date }} {{ card.data.weekday }}</span>
        </div>
        <div v-for="(ov, oi) in (card.data.overloads || []).slice(0, 2)" :key="'ov' + oi" class="brief-warn">
          <el-icon :size="13"><Warning /></el-icon>
          <span>{{ ov.suggestion }}</span>
        </div>
        <div v-for="(act, ai) in (card.data.actions || []).slice(0, 3)" :key="'act' + ai" class="row brief-row">
          <span class="ddl-title">{{ Number(ai) + 1 }}. {{ act.title }}</span>
          <span class="ddl-due">{{ act.meta }}</span>
          <button v-if="act.related_files?.length" class="link-btn" @click="openPreview(act.related_files[0])">看课件</button>
        </div>
      </template>

      <!-- 复习计划 -->
      <template v-else-if="card.type === 'review_plan'">
        <div class="card-title" @click="emit('jump', 'review')">
          <el-icon :size="14"><Notebook /></el-icon>
          <span>{{ card.data.course_name }} 复习计划</span>
          <span class="ct-hint">查看全部 →</span>
        </div>
        <div class="row">
          <span>考试日期：{{ card.data.exam_date }}</span>
          <span class="ddl-due">进度 {{ card.data.progress?.done_points ?? 0 }}/{{ card.data.progress?.total_points ?? 0 }}</span>
        </div>
        <div class="days-preview">
          <span
            v-for="(d, i) in card.data.days.slice(0, 7)"
            :key="i"
            class="day-chip"
            :class="{ done: d.done, today: i === 0 }"
          >{{ d.date }}</span>
        </div>
      </template>
    </div>
  </div>

  <!-- ============ 预览弹窗 ============ -->
  <el-dialog
    v-model="showPreview"
    :title="previewTitle"
    width="80%"
    top="6vh"
    append-to-body
    @close="closePreview"
    class="preview-dialog chat-quote-dialog"
  >
    <div v-if="previewFile" class="preview-body">
      <div v-if="previewFile.section || previewFile.page" class="preview-loc">
        <el-icon :size="14"><Location /></el-icon>
        <span>引用定位：</span>
        <span v-if="previewFile.page">第 {{ previewFile.page }} 页</span>
        <span v-if="previewFile.page && previewFile.section"> · </span>
        <span v-if="previewFile.section">{{ previewFile.section }}</span>
      </div>
      <div v-if="previewLoading" class="preview-loading">正在打开…</div>
      <PdfViewer v-else-if="previewKind === 'pdf'" :url="previewUrl" :initial-page="previewPage" height="68vh" />
      <img v-else-if="previewKind === 'image'" :src="previewUrl" class="preview-img" />
      <MarkdownViewer v-else-if="previewKind === 'markdown'" :content="previewText" height="68vh" />
      <div v-else-if="previewKind === 'docx'" class="preview-docx" v-html="previewHtml"></div>
      <div v-else-if="previewKind === 'pptx'" class="preview-pptx">
        <div v-for="sl in previewSlides" :key="sl.page" class="pv-slide">
          <div class="pv-slide-head">
            <span class="pv-slide-page">第 {{ sl.page }} 页</span>
            <span class="pv-slide-title">{{ sl.title }}</span>
          </div>
          <div v-if="sl.body" class="pv-slide-body">{{ sl.body }}</div>
        </div>
      </div>
      <pre v-else-if="previewKind === 'text'" class="preview-text">{{ previewText }}</pre>
      <div v-else class="preview-fallback">
        <div class="fb-icon"><el-icon :size="28"><Document /></el-icon></div>
        <p>该格式不支持浏览器内嵌预览</p>
        <p class="fb-hint">可在「资料索引」查看解析后的文本内容，或直接下载原文件</p>
        <div style="display:flex;gap:8px;margin-top:6px">
          <el-button type="primary" @click="download(previewFile)">下载原文件</el-button>
          <el-button plain @click="emit('jump', 'library'); closePreview()">打开资料库</el-button>
        </div>
      </div>
    </div>
    <template #footer>
      <el-button v-if="previewFile && previewKind !== 'other'" type="primary" @click="download(previewFile)">下载原文件</el-button>
      <el-button @click="closePreview">关闭</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.cards { margin-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.card-inner {
  background: var(--brand-7);
  border-radius: 18px;
  padding: 12px 15px;
  border: 1px solid var(--brand-5);
  color: var(--ink-1);
  font-size: 13px;
}
body[data-theme="dark"] .card-inner {
  background: rgba(26, 18, 38, 0.88);
  border-color: rgba(201, 168, 224, 0.16);
}
.card-title {
  display: flex; align-items: center; gap: 6px;
  font-weight: 600; color: var(--ink-1); margin-bottom: 6px; cursor: pointer;
}
.card-title :deep(.el-icon) { color: var(--brand); }
.card-title.ok :deep(.el-icon), .card-title.ok { color: #26804B; }
.ct-hint { margin-left: auto; font-size: 11.5px; font-weight: 500; color: var(--ink-3); }
.card-title:hover .ct-hint { color: var(--brand); }
.row { display: flex; align-items: center; gap: 8px; padding: 4px 0; }
.ddl-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ddl-due { margin-left: auto; color: var(--ink-3); font-size: 12px; flex-shrink: 0; font-variant-numeric: tabular-nums; }
.src-row { padding: 4px 6px; color: var(--ink-2); font-size: 12px; }
.days-preview { display: flex; gap: 12px; flex-wrap: wrap; margin-top: 6px; }
.day-chip {
  padding: 2px 0; color: var(--ink-2); font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.day-chip.today { color: var(--brand); font-weight: 600; }
.day-chip.done { color: #26804B; }

/* 文件行 */
.file-line {
  display: flex; align-items: center; gap: 8px; padding: 5px 0;
  border-bottom: 1px solid var(--line-1);
}
.file-line:last-child { border-bottom: none; }
.ext-label {
  min-width: 36px; flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px; font-weight: 600; letter-spacing: 0.04em; color: var(--ink-3);
}
.file-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-meta {
  flex-shrink: 0; max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-size: 12px; color: var(--ink-3);
}
.icon-btn {
  display: inline-flex; align-items: center; justify-content: center;
  width: 26px; height: 26px; border-radius: var(--r-xs);
  background: none; border: none;
  cursor: pointer; color: var(--ink-3); transition: color 0.15s, background-color 0.15s;
}
.icon-btn:hover { color: var(--brand); background: var(--brand-6); }

/* 上传引导 */
.guide-zone {
  display: flex; align-items: center; gap: 12px;
  padding: 14px; margin-top: 4px;
  border: 1.5px dashed var(--line-2); border-radius: var(--r-md);
  background: var(--white); cursor: pointer; transition: all 0.15s;
}
.guide-zone:hover, .guide-zone.drag { border-color: var(--brand); background: var(--brand-6); }
.guide-icon {
  width: 38px; height: 38px; border-radius: var(--r-sm); flex-shrink: 0;
  background: none; color: var(--brand-3);
  display: flex; align-items: center; justify-content: center;
}
.guide-text b { color: var(--ink-1); font-size: 13px; font-weight: 600; display: block; }
.guide-text p { margin: 2px 0 0; font-size: 11.5px; color: var(--ink-3); }
.recent-row {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  margin-top: 8px; padding-top: 6px; border-top: 1px solid var(--line-1);
}
.recent-label { font-size: 11.5px; color: var(--ink-3); }
.recent-chip {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: 12px; color: var(--ink-2); cursor: pointer;
  padding: 0;
}
.recent-chip:hover { color: var(--brand); }

/* 预览弹窗 */
.preview-dialog :deep(.el-dialog__body) { padding: 0 16px 12px; }
.preview-body { min-height: 50vh; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; }
.preview-loc {
  align-self: stretch; display: flex; align-items: center; gap: 5px;
  padding: 10px 0 4px;
  color: var(--brand); font-size: 12.5px; font-weight: 600;
}
.brief-warn {
  display: flex; align-items: flex-start; gap: 6px;
  margin: 4px 0 6px; padding: 7px 10px; border-radius: 8px;
  background: rgba(209, 67, 91, 0.08); border-left: 3px solid #D1435B;
  color: #A62940; font-size: 12.5px; line-height: 1.5;
}
body[data-theme="dark"] .brief-warn { color: #F593A3; }
.brief-warn :deep(.el-icon) { margin-top: 2px; flex-shrink: 0; }
.brief-row { border-bottom: 1px solid var(--line-1); padding: 5px 0; }
.brief-row:last-child { border-bottom: none; }
.preview-iframe { width: 100%; height: 70vh; border: 1px solid var(--line-1); border-radius: var(--r-md); }
.preview-pdf {
  width: 100%; max-height: 70vh; overflow-y: auto;
  background: var(--brand-7); border: 1px solid var(--line-1);
  border-radius: var(--r-md); padding: 8px;
}
.preview-img { max-width: 100%; max-height: 70vh; border-radius: var(--r-md); border: 1px solid var(--line-1); }
.preview-fallback {
  text-align: center; padding: 36px 20px; color: var(--ink-2);
  display: flex; flex-direction: column; align-items: center; gap: 8px;
}
.fb-icon {
  width: 52px; height: 52px;
  display: flex; align-items: center; justify-content: center; color: var(--ink-3);
}
.fb-hint { font-size: 12px; color: var(--ink-3); margin: 0; }

.card-actions { display: flex; gap: 14px; margin-top: 6px; }
.link-btn {
  border: none; background: transparent; padding: 2px 0; cursor: pointer;
  color: var(--brand); font-size: 12.5px; font-weight: 600; font-family: inherit;
}
.link-btn:hover:not(:disabled) { text-decoration: underline; }
.link-btn:disabled { opacity: 0.55; cursor: default; }
.link-btn.danger { color: #C0324B; }
.src-row.link {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  cursor: pointer; border-radius: 6px; transition: background-color 0.15s;
}
.src-row.link:hover, .src-row.link:focus-visible { background: var(--brand-6); outline: none; }
.src-no { color: var(--brand); font-weight: 700; }
.src-name { color: var(--ink-1); font-weight: 500; }
.src-sec, .src-page { color: var(--ink-3); font-size: 12px; }
.export-row { padding: 6px 0; border-bottom: 1px solid var(--line-1); }
.export-row:last-child { border-bottom: none; }
.export-text { display: flex; flex-direction: column; gap: 1px; }
.export-text small { color: var(--ink-3); font-size: 11.5px; }
.export-row .link-btn { margin-left: auto; }
.preview-loading { color: var(--ink-3); font-size: 13.5px; }
.preview-text {
  width: 100%; max-height: 70vh; overflow: auto; margin: 0;
  padding: 16px 20px; border: 1px solid var(--line-1); border-radius: var(--r-md);
  background: var(--white); color: var(--ink-1);
  font-family: "SFMono-Regular", Consolas, "PingFang SC", "Microsoft YaHei", monospace;
  font-size: 13px; line-height: 1.75; white-space: pre-wrap; word-break: break-word;
}
.preview-docx {
  width: 100%; max-height: 68vh; overflow-y: auto; padding: 20px 24px;
  border: 1px solid var(--line-1); border-radius: var(--r-md);
  background: var(--white); color: var(--ink-1); font-size: 14px; line-height: 1.85;
}
.preview-docx :deep(h1), .preview-docx :deep(h2), .preview-docx :deep(h3) {
  margin: 14px 0 8px; font-weight: 700; color: var(--ink-1);
}
.preview-docx :deep(table) { width: 100%; border-collapse: collapse; margin: 10px 0; }
.preview-docx :deep(th), .preview-docx :deep(td) { border: 1px solid var(--line-1); padding: 6px 10px; }
.preview-pptx { width: 100%; max-height: 68vh; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.pv-slide { padding: 12px 15px; border-radius: var(--r-sm); border: 1px solid var(--line-1); background: var(--white); }
.pv-slide-head { display: flex; align-items: baseline; gap: 8px; margin-bottom: 5px; }
.pv-slide-page { font-size: 11px; font-weight: 600; color: var(--brand); background: var(--brand-6); padding: 1px 7px; border-radius: 5px; }
.pv-slide-title { font-size: 14px; font-weight: 600; color: var(--ink-1); }
.pv-slide-body { font-size: 13px; line-height: 1.75; color: var(--ink-2); white-space: pre-wrap; }

/* 确认卡片按钮 */
.confirm-ops { display: flex; flex-wrap: wrap; gap: 8px; }
.op-chip {
  padding: 6px 16px; border-radius: var(--r-full);
  border: 1.5px solid var(--brand-4); background: var(--white); color: var(--brand);
  font-size: 13px; font-weight: 600; font-family: inherit;
  cursor: pointer; transition: all 0.15s;
}
.op-chip:hover:not(:disabled) { background: var(--brand-6); border-color: var(--brand); }
.op-chip:disabled { cursor: default; opacity: 0.5; }
.op-chip.chosen { opacity: 1; background: var(--brand); color: #FFFFFF; border-color: var(--brand); }
.confirm-hint { font-size: 12px; color: var(--ink-3); }

/* 截图识别候选卡片 */
.cand-list { display: flex; flex-direction: column; gap: 8px; margin-top: 4px; }
.cand-row {
  display: flex; align-items: flex-start; gap: 8px;
  padding: 10px 12px; border-radius: 16px;
  background: var(--white); border: 1px solid var(--brand-5);
}
.cand-row.locked { opacity: 0.72; }
.cand-check { margin-top: 6px; accent-color: var(--brand); cursor: pointer; }
.cand-fields { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.cand-sub { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.cand-in, .cand-sel {
  height: 28px; padding: 0 8px; font: inherit; font-size: 12.5px;
  color: var(--ink-1); background: var(--brand-7);
  border: 1px solid var(--line-1); border-radius: var(--r-xs); outline: none;
}
.cand-in:focus, .cand-sel:focus { border-color: var(--brand); background: var(--white); }
.cand-in.title { width: 100%; font-weight: 500; }
.cand-in.course { width: 120px; }
.cand-in.due { width: 148px; font-variant-numeric: tabular-nums; }
.cand-flag { font-size: 11.5px; font-weight: 500; }
.cand-flag.err { color: #C0324B; }
.cand-flag.warn { color: #A66A0A; }
.cand-done { font-size: 12.5px; font-weight: 600; color: #26804B; }

/* 窄屏：卡片标题换行，引用与操作更容易点中 */
@media (max-width: 600px) {
  .card-inner { padding: 10px; }
  .row { align-items: flex-start; }
  .ddl-title {
    white-space: normal; overflow: visible; text-overflow: clip;
    line-height: 1.5; overflow-wrap: anywhere;
  }
  .ddl-due { margin-left: 0; padding-top: 1px; }
  .row .ddl-due { margin-left: auto; }
  .src-row.link { min-height: 36px; }
  .src-name { min-width: 0; overflow-wrap: anywhere; }
  .icon-btn { width: 32px; height: 32px; }
  .file-line { flex-wrap: wrap; }
  .file-name {
    flex: 1 1 0; min-width: 0;
    white-space: normal; overflow: visible; text-overflow: clip;
    overflow-wrap: anywhere;
  }
  .file-meta { flex: 1 1 100%; max-width: 100%; }
  .cand-row { padding: 8px; }
  .cand-in, .cand-sel { min-height: 34px; }
  .cand-in.course, .cand-in.due { flex: 1 1 100%; width: 100%; }
  .card-actions { flex-wrap: wrap; gap: 8px 14px; }
  .link-btn { min-height: 30px; }
}
</style>

<!-- 预览弹窗被 teleport 到 body，用专用类 + 非 scoped 样式保证 Element Plus 的 DOM 真正命中 -->
<style>
@media (max-width: 600px) {
  .el-dialog.chat-quote-dialog {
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
  .el-dialog.chat-quote-dialog .el-dialog__header {
    flex: 0 0 auto;
    margin: 0;
    padding: 12px 52px 10px 16px;
    border-bottom: 1px solid var(--line-1);
    background: var(--white);
  }
  .el-dialog.chat-quote-dialog .el-dialog__title {
    font-size: 14px;
    line-height: 1.5;
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .el-dialog.chat-quote-dialog .el-dialog__headerbtn { top: 4px; right: 4px; width: 44px; height: 44px; }
  .el-dialog.chat-quote-dialog .el-dialog__body {
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 8px 14px 12px;
  }
  .el-dialog.chat-quote-dialog .el-dialog__footer {
    flex: 0 0 auto;
    padding: 10px 14px calc(10px + env(safe-area-inset-bottom));
    border-top: 1px solid var(--line-1);
    background: var(--white);
  }
  .el-dialog.chat-quote-dialog .el-dialog__footer .el-button + .el-button { margin-left: 8px; }

  .chat-quote-dialog .preview-body {
    height: 100%;
    min-height: 0;
    align-items: stretch;
    justify-content: flex-start;
    gap: 8px;
  }
  .chat-quote-dialog .pdf-viewer { --pv-height: calc(100dvh - 230px) !important; }
  .chat-quote-dialog .md-viewer { --mv-height: calc(100dvh - 230px) !important; }
  .chat-quote-dialog .preview-img { align-self: center; max-height: calc(100dvh - 200px); }
  .chat-quote-dialog .preview-docx,
  .chat-quote-dialog .preview-pptx,
  .chat-quote-dialog .preview-text { max-height: calc(100dvh - 200px); }
}
</style>
