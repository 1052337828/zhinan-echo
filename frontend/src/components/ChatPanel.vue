<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import MessageCards from './MessageCards.vue'
import EchoLogo from './EchoLogo.vue'
import CourseSelect, { type CourseOption } from './CourseSelect.vue'
import { onEchoEvent } from '../composables/useEvents'
import { broadcast, navigate, onRefresh } from './echoBus'
import { copyText, toPickerValue } from './viewUtils'
import { exampleDdlText, exampleExamText } from '../utils/dates'
import { renderMarkdown } from '../utils/md'

const emit = defineEmits<{ (e: 'jump', v: string): void }>()

interface Step { name: string; label: string; phase: 'start' | 'done' | 'broken'; failed?: boolean }
interface Attachment {
  name: string
  kind: 'image' | 'file'
  thumbnail?: string
}
interface DraftAttachment extends Attachment { id: number; file: File }

interface Msg {
  role: string
  content: string
  cards: any[]
  attachments?: Attachment[]
  streaming?: boolean
  steps?: Step[]
  lead?: string[]
  stopped?: boolean
  failed?: boolean
  retry?: string
  answered?: string
  savedNoteFileId?: number
}
const messages = ref<Msg[]>([])
const input = ref('')
const sending = ref(false)
const sessionId = ref<number | null>(null)
const sessions = ref<any[]>([])
const listEl = ref<HTMLElement>()
const dash = ref<any>({ today_ddl: [], overdue_ddl: [], overdue_count: 0, week_ddl_count: 0, files_count: 0, reviews: [] })
const urgentDdlCount = computed(() => (dash.value.today_ddl?.length || 0) + (dash.value.overdue_ddl?.length || 0))

async function refreshDash() {
  try {
    const d = await api.dashboard()
    if (d) dash.value = { overdue_ddl: [], overdue_count: 0, ...d }
  } catch { /* ignore */ }
}
const drawerOpen = ref(false)
const uploading = ref(false)
const drafts = ref<DraftAttachment[]>([])
const dragDepth = ref(0)
let nextAttachmentId = 0
const fileInput = ref<HTMLInputElement | null>(null)
const ocrInput = ref<HTMLInputElement | null>(null)
const courses = ref<CourseOption[]>([])

async function loadCourses() {
  try {
    const d = await api.courses()
    courses.value = Array.isArray(d?.items) ? d.items : []
  } catch { /* ignore */ }
}

// 助教回复一键存为课程 Markdown 笔记
const noteOpen = ref(false)
const noteSaving = ref(false)
const noteTarget = ref<Msg | null>(null)
const noteForm = ref({ title: '', course_id: null as number | null, doc_type: '笔记', content: '' })

function canSaveAsNote(m: Msg): boolean {
  if (m.role !== 'assistant' || m.streaming || m.failed) return false
  const text = (m.content || '').trim()
  if (!text || text === WELCOME.content.trim() || text.length < 24) return false
  if ((m.cards || []).some(c => c?.type === 'ddl_candidates')) return false
  return true
}

function guessNoteTitle(m: Msg, idx: number): string {
  const heading = (m.content || '').match(/^#{1,3}\s+(.+)$/m)?.[1]?.trim()
  if (heading) return heading.slice(0, 48)
  const prev = idx > 0 ? messages.value[idx - 1] : null
  if (prev?.role === 'user' && prev.content) {
    const q = prev.content.trim()
    const quoted = q.match(/「([^」]{2,40})」/)?.[1]
    if (quoted) return `${quoted}-精讲笔记`
    return q.replace(/[？?！!。，,]+$/g, '').slice(0, 36)
  }
  return '学习助教笔记'
}

async function openSaveNote(m: Msg, idx: number) {
  if (!courses.value.length) await loadCourses()
  const prevText = idx > 0 && messages.value[idx - 1]?.role === 'user' ? messages.value[idx - 1].content : ''
  const combined = `${prevText}\n${m.content || ''}`
  const matched = courses.value.find(c => c.name && combined.includes(c.name))
  noteTarget.value = m
  noteForm.value = {
    title: guessNoteTitle(m, idx),
    course_id: matched ? matched.id : null,
    doc_type: '笔记',
    content: m.content || '',
  }
  noteOpen.value = true
}

function onNoteCourseCreated(c: CourseOption) {
  if (!courses.value.some(x => x.id === c.id)) courses.value = [...courses.value, c]
}

async function saveAssistantNote() {
  const title = noteForm.value.title.trim()
  const content = noteForm.value.content.trim()
  if (!title) return ElMessage.warning('请填写笔记标题')
  if (!content) return ElMessage.warning('笔记内容不能为空')
  noteSaving.value = true
  try {
    const res = await api.createNote({
      title,
      content,
      course_id: noteForm.value.course_id,
      doc_type: noteForm.value.doc_type || '笔记',
    })
    if (noteTarget.value && res?.file?.id) {
      noteTarget.value.savedNoteFileId = res.file.id
    }
    noteOpen.value = false
    ElMessage.success(`已存为课程笔记《${res?.file?.filename || title}》并建立索引`)
    await refreshDash()
    broadcast('files', 'ChatPanel')
    broadcast('courses', 'ChatPanel')
  } catch { /* api 层已提示 */ } finally {
    noteSaving.value = false
  }
}

async function copyReply(m: Msg) {
  const ok = await copyText(m.content || '')
  if (ok) ElMessage.success('已复制回复内容')
}

function stageFiles(files: File[], mode: 'auto' | 'image' | 'file' = 'auto') {
  for (const file of files) {
    const image = mode === 'image' || (mode === 'auto' && (/\.(jpe?g|png)$/i.test(file.name) || file.type.startsWith('image/')))
    if (image && !/\.(jpe?g|png)$/i.test(file.name)) {
      ElMessage.warning('截图识别目前支持 JPG / PNG 图片')
      continue
    }
    if (drafts.value.length >= 30) {
      ElMessage.warning('一次最多发送 30 个附件')
      break
    }
    if (image && file.size > 10 * 1024 * 1024) {
      ElMessage.warning('单张截图不能超过 10MB')
      continue
    }
    drafts.value.push({
      id: ++nextAttachmentId, file, name: file.name, kind: image ? 'image' : 'file',
      thumbnail: image ? URL.createObjectURL(file) : undefined,
    })
  }
}

function removeDraft(id: number) {
  const index = drafts.value.findIndex(item => item.id === id)
  if (index === -1) return
  const [removed] = drafts.value.splice(index, 1)
  if (removed?.thumbnail) URL.revokeObjectURL(removed.thumbnail)
}

function clearDrafts() {
  for (const item of drafts.value) {
    if (item.thumbnail) URL.revokeObjectURL(item.thumbnail)
  }
  drafts.value = []
}

onUnmounted(clearDrafts)

function onPickFiles(event: Event, mode: 'image' | 'file') {
  const el = event.target as HTMLInputElement
  stageFiles(Array.from(el.files || []), mode)
  el.value = ''
  inputEl.value?.focus()
}

function onPaste(event: ClipboardEvent) {
  const images = Array.from(event.clipboardData?.files || []).filter(file => file.type.startsWith('image/'))
  if (!images.length || uploading.value) return
  stageFiles(images, 'image')
  if (!event.clipboardData?.getData('text/plain')) event.preventDefault()
}

function onDragEnter(event: DragEvent) {
  if (event.dataTransfer?.types.includes('Files')) dragDepth.value += 1
}
function onDragLeave() {
  dragDepth.value = Math.max(0, dragDepth.value - 1)
}
function onDrop(event: DragEvent) {
  dragDepth.value = 0
  if (uploading.value || sending.value) return
  stageFiles(Array.from(event.dataTransfer?.files || []))
  inputEl.value?.focus()
}

function prepareCards(cards: any[]) {
  return cards.map(c => {
    if (c?.type !== 'ddl_candidates') return c
    return {
      ...c,
      data: { ...c.data, items: (c.data?.items || []).map((item: any) => {
        const locked = !!(item.invalid || item.stale || item.duplicate)
        return {
          ...item,
          due_at: toPickerValue(item.due_at).slice(0, 16),
          _locked: locked,
          _checked: !locked && !item.year_rolled,
        }
      }) },
    }
  })
}
const provState = ref<{
  providers: Array<{ id: string; name: string; models: string[]; vision_model?: string }>
  active_provider_id: string
  effective_model: string
  active_label: string
  system_llm: { enabled: boolean; models: string[] }
}>({
  providers: [],
  active_provider_id: '',
  effective_model: '',
  active_label: '',
  system_llm: { enabled: false, models: [] },
})

const currentModelShort = computed(() => {
  const s = provState.value
  if (!s.active_label) return '切换模型'
  if (s.active_provider_id) {
    const p = s.providers.find(x => x.id === s.active_provider_id)
    return s.effective_model ? `${p?.name || '自定义'} · ${s.effective_model}` : (p?.name || '自定义')
  }
  return s.effective_model || s.active_label
})

async function loadProviders() {
  try {
    const d = await api.providers()
    if (d) provState.value = d
  } catch { /* ignore */ }
}

async function onPickModel(cmd: string) {
  if (cmd === '__manage__') {
    navigate({ view: 'settings', tab: 'ai' })
    return
  }
  try {
    const parsed = JSON.parse(cmd)
    const d = await api.activateProvider(parsed.pid || '', parsed.model || '')
    provState.value = d
    ElMessage.success(`已切换模型：${d.active_label}`)
    broadcast('settings', 'ChatPanel')
  } catch { /* api 层已提示 */ }
}

onRefresh('ChatPanel', ['settings'], loadProviders)
onRefresh('ChatPanel', ['courses'], loadCourses)
onRefresh('ChatPanel', ['ddl', 'files', 'review', 'courses'], refreshDash)

const currentTitle = computed(() => {
  if (!sessionId.value) return '新对话'
  const s = sessions.value.find(x => x.id === sessionId.value)
  return s?.title || '对话'
})

const WELCOME: Msg = {
  role: 'assistant',
  content: '你好，我是知南·Echo。\n记 DDL、查课程资料、生成复习计划或粘贴群通知，都可以直接用一句话告诉我。',
  cards: [],
}

const suggestions = [
  '下周有哪些DDL？',
  exampleDdlText(),
  '二叉树有哪些遍历方式？',
  exampleExamText(),
]

let stickToBottom = true
function onScroll() {
  const el = listEl.value
  if (!el) return
  stickToBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 90
}
function scrollBottom(force = false) {
  if (!force && !stickToBottom) return
  nextTick(() => {
    const el = listEl.value
    if (el) el.scrollTop = el.scrollHeight
    stickToBottom = true
  })
}

function formatTime(t: string) {
  if (!t) return ''
  const d = new Date(t)
  const now = new Date()
  const diff = (now.getTime() - d.getTime()) / 1000
  if (diff < 60) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400 && d.getDate() === now.getDate()) return `${d.getHours().toString().padStart(2,'0')}:${d.getMinutes().toString().padStart(2,'0')}`
  if (diff < 172800) return '昨天'
  return `${d.getMonth() + 1}/${d.getDate()}`
}

async function loadSessions() {
  try { sessions.value = await api.chatSessions() } catch { /* ignore */ }
}

async function openSession(s: any) {
  if (sending.value || uploading.value || s.id === sessionId.value) return
  sessionId.value = s.id
  try {
    const msgs = await api.chatMessages(s.id)
    if (sessionId.value !== s.id) return
    messages.value = (msgs || []).map((m: any, i: number) => {
      const cards = m.cards || []
      const attachmentCard = cards.find((card: any) => card?.type === 'attachments')
      const msg: Msg = {
        role: m.role, content: m.content, attachments: attachmentCard?.data?.items,
        cards: prepareCards(cards.filter((card: any) => card?.type !== 'attachments')),
      }
      const confirm = (m.cards || []).find((c: any) => c?.type === 'confirm')
      const next = msgs[i + 1]
      if (confirm?.data?.options?.length && next?.role === 'user' && confirm.data.options.includes(next.content)) {
        msg.answered = next.content
      }
      return msg
    })
  } catch {
    if (sessionId.value === s.id) messages.value = [{ ...WELCOME }]
  }
  scrollBottom()
}

function newSession() {
  if (sending.value || uploading.value) return
  sessionId.value = null
  messages.value = [{ ...WELCOME }]
}

function handleEvent(ev: any, live: Msg) {
  switch (ev.type) {
    case 'meta':
      pendingSessionId = ev.session_id
      break
    case 'token':
      live.content += ev.text
      scrollBottom()
      break
    case 'step':
      if (ev.phase === 'start') {
        if (live.content) { (live.lead ||= []).push(live.content); live.content = '' }
        ;(live.steps ||= []).push({ name: ev.name, label: ev.label, phase: 'start' })
      } else {
        const open = [...(live.steps || [])].reverse().find(s => s.name === ev.name && s.phase === 'start')
        if (open) {
          open.phase = 'done'
          open.failed = /未成功/.test(ev.label || '')
          if (ev.label) open.label = ev.label
        }
      }
      scrollBottom()
      break
    case 'cards':
      live.cards = ev.cards || []
      scrollBottom()
      break
    case 'confirm':
      live.content = ev.question
      live.cards = [{ type: 'confirm', data: { question: ev.question, options: ev.options || [] } }]
      scrollBottom()
      break
    case 'done':
      live.content = ev.reply
      live.cards = ev.cards?.length ? ev.cards : live.cards
      break
    case 'error':
      live.content = ev.message
      live.failed = true
      break
  }
}

let currentAbort: AbortController | null = null
function stopSending() {
  currentAbort?.abort()
}
function closeOpenSteps(live: Msg, broken: boolean) {
  for (const st of live.steps || []) {
    if (st.phase === 'start') st.phase = broken ? 'broken' : 'done'
  }
}

let pendingSessionId: number | null = null

async function send(text?: string) {
  const msg = (text ?? input.value).trim()
  if (uploading.value) return
  if (sending.value) {
    ElMessage.info('上一句还在处理，稍等一下，或者点右侧的停止按钮')
    return
  }
  if (text === undefined && drafts.value.length) {
    await sendAttachments(msg)
    return
  }
  if (!msg) return
  if (text === undefined) input.value = ''
  if (inputEl.value) inputEl.value.style.height = 'auto'
  messages.value.push({ role: 'user', content: msg, cards: [] })
  sending.value = true
  const live = reactive<Msg>({ role: 'assistant', content: '', cards: [], steps: [], lead: [], streaming: true, retry: msg })
  messages.value.push(live)
  pendingSessionId = null
  scrollBottom(true)
  currentAbort = new AbortController()
  let finished = false
  try {
    await api.chatStream(msg, sessionId.value, ev => {
      handleEvent(ev, live)
      if (ev.type === 'done') finished = true
    }, currentAbort.signal)
    if (!finished) throw new Error('stream ended without done')
  } catch {
    if (currentAbort.signal.aborted) {
      live.stopped = true
    } else if (!live.content && !live.steps!.length && !live.cards.length) {
      try {
        const d = await api.chat(msg, sessionId.value)
        live.content = d.reply
        live.cards = d.cards || []
        pendingSessionId = d.session_id
      } catch {
        live.content = '请求失败了，请稍后再试一次。'
        live.failed = true
      }
    } else {
      live.failed = true
      live.content = live.content
        ? live.content + '\n\n> 连接中断了，上面的内容可能不完整。'
        : '连接中断了，刚才的操作可能已经完成，可以到看板里确认一下。'
    }
  } finally {
    if (!finished && !live.stopped) closeOpenSteps(live, true)
    else closeOpenSteps(live, false)
    live.streaming = false
    if (pendingSessionId) sessionId.value = pendingSessionId
    sending.value = false
    currentAbort = null
    scrollBottom()
    await refreshDash()
    loadSessions()
    if ((live.steps && live.steps.length) || (live.cards && live.cards.length)) {
      broadcast('all', 'ChatPanel')
    }
  }
}

async function deleteSession(s: any) {
  if (s.id === sessionId.value && (sending.value || uploading.value)) return
  try {
    await ElMessageBox.confirm(`删除对话「${s.title || '未命名对话'}」？智能体对这段对话的记忆也会一起删除。`, '删除对话',
                               { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' })
  } catch { return }
  try {
    await api.deleteChatSession(s.id)
    if (s.id === sessionId.value) newSession()
    await loadSessions()
  } catch { /* api 层已提示 */ }
}

async function sendAttachments(text: string) {
  const form = new FormData()
  form.append('message', text)
  if (sessionId.value !== null) form.append('session_id', String(sessionId.value))
  const staged = [...drafts.value]
  for (const item of staged) form.append(item.kind === 'image' ? 'images' : 'files', item.file)

  const content = text || (staged.some(item => item.kind === 'image') ? '识图提取截止时间' : '上传文件')
  const userMessage = reactive<Msg>({ role: 'user', content, cards: [], attachments: staged })
  messages.value.push(userMessage)
  uploading.value = true
  scrollBottom(true)
  try {
    const result = await api.upload('/api/chat/attachments', form)
    userMessage.attachments = result.attachments || []
    messages.value.push({ role: 'assistant', content: result.reply, cards: prepareCards(result.cards || []) })
    sessionId.value = result.session_id
    for (const item of staged) removeDraft(item.id)
    if (input.value.trim() === text) input.value = ''
    await nextTick()
    autoGrow()
    void loadSessions()
    void refreshDash()
    broadcast('all', 'ChatPanel')
  } catch {
    const index = messages.value.indexOf(userMessage)
    if (index >= 0) messages.value.splice(index, 1)
  } finally {
    uploading.value = false
    scrollBottom(true)
  }
}

function onGuideFiles(files: File[]) {
  if (uploading.value || sending.value) return
  stageFiles(files, 'file')
  inputEl.value?.focus()
}

const inputEl = ref<HTMLTextAreaElement | null>(null)

function autoGrow() {
  const el = inputEl.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 168) + 'px'
}
function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    send()
  }
}
function retry(m: Msg) {
  if (!m.retry) return
  const i = messages.value.indexOf(m)
  if (i >= 0) messages.value.splice(Math.max(i - 1, 0), i > 0 ? 2 : 1)
  send(m.retry)
}
onEchoEvent<string | { text?: string; autoSend?: boolean }>('echo:prefill', (payload) => {
  const t = typeof payload === 'string' ? payload : payload?.text
  const auto = typeof payload === 'object' && !!payload?.autoSend
  if (!t) return
  if (auto) {
    if (sending.value) {
      input.value = t
      autoGrow()
      inputEl.value?.focus()
      ElMessage.info('上一轮还在回复，已帮你把问题填入输入框')
    } else {
      send(t)
    }
    return
  }
  input.value = t
  autoGrow()
  inputEl.value?.focus()
})

onMounted(async () => {
  messages.value = [{ ...WELCOME }]
  loadSessions()
  loadProviders()
  loadCourses()
  refreshDash()
  scrollBottom(true)
})
</script>

<template>
  <div class="chat-wrap">
    <!-- ========== 会话工具条 ========== -->
    <header class="session-bar surface-solid">
      <button class="sess-btn new" @click="newSession" :disabled="sending || uploading" title="开始新对话">
        <el-icon :size="15"><Plus /></el-icon>
        <span>新对话</span>
      </button>

      <div class="sess-title" :title="currentTitle">{{ currentTitle }}</div>

      <div class="context-pills desktop-only">
        <button type="button" class="ctx-pill" @click="emit('jump', 'ddl')" title="查看 DDL 看板">
          <span class="ctx-dot" :class="{ hot: urgentDdlCount > 0 }"></span>
          <span>{{ dash.overdue_count > 0 ? `临期/逾期 ${urgentDdlCount} DDL` : `今日 ${dash.today_ddl.length} DDL` }}</span>
        </button>
        <button type="button" class="ctx-pill" @click="emit('jump', 'library')" title="查看资料库">
          <span>{{ dash.files_count }} 份资料</span>
        </button>
      </div>

      <el-dropdown trigger="click" placement="bottom-end" @command="onPickModel">
        <button class="sess-btn model-pill" type="button" :title="`当前模型：${provState.active_label || '系统默认'}（点击切换）`">
          <el-icon :size="14" class="mp-ico"><Cpu /></el-icon>
          <span class="mp-text">{{ currentModelShort }}</span>
          <el-icon :size="12"><ArrowDown /></el-icon>
        </button>
        <template #dropdown>
          <el-dropdown-menu class="model-menu">
            <el-dropdown-item disabled class="mm-group">系统默认通道</el-dropdown-item>
            <el-dropdown-item
              v-for="m in (provState.system_llm.models.length ? provState.system_llm.models : ['自动'])"
              :key="'sys-' + m"
              :command="JSON.stringify({ pid: '', model: provState.system_llm.models.length ? m : '' })"
            >
              <span class="mm-item" :class="{ on: !provState.active_provider_id && (!provState.system_llm.models.length || provState.effective_model === m) }">
                {{ !provState.active_provider_id && (!provState.system_llm.models.length || provState.effective_model === m) ? '✓ ' : '' }}{{ m }}
              </span>
            </el-dropdown-item>
            <template v-for="p in provState.providers" :key="p.id">
              <el-dropdown-item disabled divided class="mm-group">{{ p.name }}</el-dropdown-item>
              <el-dropdown-item
                v-for="m in p.models"
                :key="p.id + '-' + m"
                :command="JSON.stringify({ pid: p.id, model: m })"
              >
                <span class="mm-item" :class="{ on: provState.active_provider_id === p.id && provState.effective_model === m }">
                  {{ provState.active_provider_id === p.id && provState.effective_model === m ? '✓ ' : '' }}{{ m }}
                </span>
              </el-dropdown-item>
            </template>
            <el-dropdown-item divided command="__manage__">
              <el-icon :size="14"><Setting /></el-icon>
              <span>管理模型接口与 Key…</span>
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>

      <button class="sess-btn hist" @click="drawerOpen = true" title="历史会话">
        <el-icon :size="15"><Clock /></el-icon>
        <span>历史</span>
      </button>
    </header>

    <!-- ========== 历史会话抽屉 ========== -->
    <el-drawer v-model="drawerOpen" title="历史会话" direction="ltr" size="320px" :with-header="true">
      <div class="drawer-sessions">
        <div v-if="!sessions.length" class="empty-tip">还没有历史会话，发一条消息开始吧</div>
        <div
          v-for="s in sessions"
          :key="s.id"
          class="session-item"
          :class="{ active: s.id === sessionId }"
          @click="openSession(s); drawerOpen = false"
        >
          <div class="s-icon"><el-icon :size="15"><ChatDotRound /></el-icon></div>
          <div class="s-main">
            <div class="s-title">{{ s.title || '未命名对话' }}</div>
            <div class="s-time">{{ formatTime(s.created_at || s.updated_at) }}</div>
          </div>
          <button class="s-del" title="删除对话" aria-label="删除对话" @click.stop="deleteSession(s)">
            <el-icon :size="14"><Delete /></el-icon>
          </button>
          <el-icon v-if="s.id === sessionId" class="s-check" :size="14"><Check /></el-icon>
        </div>
      </div>
    </el-drawer>

    <!-- ========== 阅读区 ========== -->
    <div class="chat-stage">
      <div class="msg-list" ref="listEl" @scroll.passive="onScroll">
        <div class="msg-col">
          <div v-for="(m, i) in messages" :key="i" class="msg-row" :class="m.role">
            <div v-if="m.role === 'assistant'" class="avatar agent">
              <EchoLogo :size="24" />
            </div>
            <div class="bubble" :class="m.role">
              <div v-for="(t, k) in m.lead || []" :key="'lead' + k" class="bubble-lead">{{ t }}</div>

              <div v-if="m.steps?.length" class="steps">
                <div
                  v-for="(st, k) in m.steps"
                  :key="k"
                  class="step"
                  :class="[st.phase, { failed: st.failed || st.phase === 'broken' }]"
                >
                  <span class="step-mark">
                    <el-icon v-if="st.phase === 'start'" class="is-loading" :size="11"><Loading /></el-icon>
                    <el-icon v-else-if="st.failed || st.phase === 'broken'" :size="11"><CloseBold /></el-icon>
                    <el-icon v-else :size="11"><Check /></el-icon>
                  </span>
                  <span>{{ st.phase === 'start' ? `正在${st.label}…` : st.phase === 'broken' ? `${st.label}（已中断）` : st.label }}</span>
                </div>
              </div>

              <ul v-if="m.attachments?.length" class="attachment-list" aria-label="消息附件">
                <li v-for="(item, index) in m.attachments" :key="index" class="attachment" :title="item.name">
                  <img v-if="item.thumbnail" :src="item.thumbnail" :alt="item.name" />
                  <el-icon v-else aria-hidden="true"><Picture v-if="item.kind === 'image'" /><Paperclip v-else /></el-icon>
                  <span>{{ item.name }}</span>
                </li>
              </ul>
              <div v-if="m.content && m.role === 'user'" class="bubble-text">{{ m.content }}</div>
              <div v-else-if="m.content" class="bubble-text md" v-html="renderMarkdown(m.content, !!m.streaming)"></div>
              <div v-else-if="m.streaming && !m.steps?.length" class="bubble-text typing">
                正在思考<span class="dots"><i></i><i></i><i></i></span>
              </div>

              <MessageCards
                v-if="m.cards?.length"
                :cards="m.cards"
                :answered="m.answered"
                @jump="emit('jump', $event)"
                @send="send($event)"
                @attach="onGuideFiles"
              />

              <div v-if="m.stopped" class="bubble-note">已停止，已完成的部分会保留。</div>
              <div v-else-if="m.failed && !m.streaming" class="bubble-note failed">
                <span>这一轮没有完成</span>
                <button v-if="m.retry" class="retry-btn" @click="retry(m)">重试</button>
              </div>
              <div v-if="canSaveAsNote(m)" class="msg-ops">
                <button type="button" class="msg-op-btn" @click="copyReply(m)">复制</button>
                <button
                  v-if="m.savedNoteFileId"
                  type="button"
                  class="msg-op-btn saved"
                  @click="navigate({ view: 'library', fileId: m.savedNoteFileId })"
                >已存笔记 · 查看</button>
                <button
                  v-else
                  type="button"
                  class="msg-op-btn"
                  @click="openSaveNote(m, i)"
                >存为课程笔记</button>
              </div>
            </div>
            <div v-if="m.role === 'user'" class="avatar user">我</div>
          </div>

          <div v-if="uploading" class="msg-row assistant">
            <div class="avatar agent"><EchoLogo :size="24" /></div>
            <div class="bubble assistant typing">
              正在处理附件<span class="dots"><i></i><i></i><i></i></span>
            </div>
          </div>

          <!-- 初始推荐问题 -->
          <div class="suggest-row" v-if="messages.length <= 2">
            <button v-for="s in suggestions" :key="s" type="button" class="suggest-chip" @click="send(s)">
              <span class="q-text">{{ s }}</span>
              <el-icon :size="13" class="q-arrow"><ArrowRight /></el-icon>
            </button>
          </div>
        </div>
      </div>

      <!-- ========== 底部输入区 ========== -->
      <div class="input-wrap"
        @dragenter.prevent="onDragEnter" @dragover.prevent @dragleave.prevent="onDragLeave" @drop.prevent="onDrop"
      >
        <ul v-if="drafts.length" class="attachment-list draft-attachments" aria-label="待发送附件">
          <li v-for="item in drafts" :key="item.id" class="attachment" :title="item.name">
            <img v-if="item.thumbnail" :src="item.thumbnail" :alt="item.name" />
            <el-icon v-else aria-hidden="true"><Paperclip /></el-icon>
            <span>{{ item.name }}</span>
            <button type="button" class="remove-attachment" :aria-label="'移除 ' + item.name"
              :disabled="uploading" @click="removeDraft(item.id)"
            ><el-icon><Close /></el-icon></button>
          </li>
        </ul>
        <div class="input-bar" :class="{ 'drag-over': dragDepth > 0 }">
          <button class="upload-btn" :disabled="sending || uploading" @click="fileInput?.click()" title="上传课件">
            <el-icon :size="16"><Paperclip /></el-icon>
            <span class="upload-label">上传课件</span>
          </button>
          <button class="upload-btn" :disabled="sending || uploading" @click="ocrInput?.click()" title="上传或直接 Ctrl/⌘+V 粘贴群通知截图提取 DDL">
            <el-icon :size="16"><Picture /></el-icon>
            <span class="upload-label">识图提DDL</span>
          </button>
          <input
            ref="fileInput"
            type="file"
            multiple
            hidden
            accept=".pdf,.doc,.docx,.ppt,.pptx,.txt,.md,.markdown,.text,.jpg,.jpeg,.png"
            @change="onPickFiles($event, 'file')"
          />
          <input
            ref="ocrInput"
            type="file"
            multiple
            hidden
            accept=".jpg,.jpeg,.png,image/jpeg,image/png"
            @change="onPickFiles($event, 'image')"
          />
          <textarea
            ref="inputEl"
            v-model="input"
            class="chat-input"
            rows="1"
            placeholder="记 DDL、问课件，或拖入图片和文件"
            @keydown="onKeydown"
            @input="autoGrow"
            @paste="onPaste"
          ></textarea>
          <button v-if="sending" class="send-btn stop" @click="stopSending" aria-label="停止" title="停止本轮">
            <svg viewBox="0 0 24 24" width="16" height="16"><rect x="6" y="6" width="12" height="12" rx="2" fill="#fff" /></svg>
          </button>
          <button v-else class="send-btn" :disabled="uploading || (!input.trim() && !drafts.length)" @click="send()" aria-label="发送" title="发送">
            <el-icon :size="16"><Top /></el-icon>
          </button>
        </div>
        <p class="hint">可拖入多个附件，或用 Ctrl/⌘+V 粘贴截图，再和文字一起发送</p>
      </div>
    </div>

    <!-- ========== 助教回复存为课程笔记 ========== -->
    <el-dialog v-model="noteOpen" title="存为课程 Markdown 笔记" width="min(600px, 94vw)" align-center
               append-to-body :close-on-click-modal="false">
      <el-form label-width="68" @submit.prevent="saveAssistantNote">
        <el-form-item label="笔记标题" required>
          <el-input v-model="noteForm.title" placeholder="输入笔记标题" maxlength="80" />
        </el-form-item>
        <el-form-item label="所属课程">
          <CourseSelect
            v-model="noteForm.course_id"
            :courses="courses"
            placeholder="选择课程或输入新建（可留空自动识别）"
            @created="onNoteCourseCreated"
          />
        </el-form-item>
        <el-form-item label="资料类型">
          <el-select v-model="noteForm.doc_type" style="width: 100%">
            <el-option value="笔记" label="笔记" />
            <el-option value="课件" label="课件" />
            <el-option value="试题" label="试题" />
            <el-option value="资料" label="资料" />
          </el-select>
        </el-form-item>
        <el-form-item label="笔记正文" required>
          <el-input v-model="noteForm.content" type="textarea" :rows="9" resize="vertical" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button text @click="noteOpen = false">取消</el-button>
        <el-button type="primary" :loading="noteSaving" @click="saveAssistantNote">保存到资料库</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.chat-wrap {
  flex: 1;
  min-height: 0;
  display: flex; flex-direction: column;
  gap: 12px;
}

/* ========== 会话工具条 ========== */
.session-bar {
  display: flex; align-items: center; gap: 8px;
  padding: 10px 16px;
  flex-shrink: 0;
  border-radius: var(--r-full) !important;
}
.sess-btn {
  display: inline-flex; align-items: center; gap: 5px;
  height: 34px; padding: 0 14px;
  border-radius: var(--r-full);
  font-size: 13px; font-weight: 600;
  cursor: pointer; flex-shrink: 0;
  font-family: inherit;
  transition: all 0.18s;
  border: 1px solid transparent;
}
.sess-btn.new {
  background: linear-gradient(135deg, var(--brand) 0%, var(--brand-2) 100%);
  color: #FFFFFF;
  box-shadow: 0 4px 12px rgba(123, 75, 154, 0.22);
}
.sess-btn.new:hover:not(:disabled) {
  transform: translateY(-1px);
  box-shadow: 0 6px 16px rgba(123, 75, 154, 0.30);
}
.sess-btn.new:disabled { opacity: 0.5; cursor: not-allowed; }
.sess-btn.hist {
  background: rgba(255, 255, 255, 0.85); color: var(--brand);
  border-color: var(--brand-4);
}
.sess-btn.hist:hover { background: var(--brand-6); border-color: var(--brand-3); }
.sess-btn.model-pill {
  background: rgba(255, 255, 255, 0.85); color: var(--ink-1);
  border-color: var(--brand-5); max-width: 220px;
}
body[data-theme="dark"] .sess-btn.hist,
body[data-theme="dark"] .sess-btn.model-pill {
  background: rgba(201, 168, 224, 0.12);
  border-color: rgba(201, 168, 224, 0.24);
  color: var(--ink-1);
}
.sess-btn.model-pill:hover { border-color: var(--brand-3); color: var(--brand); background: var(--brand-6); }
.mp-ico { color: var(--brand); flex-shrink: 0; }
.mp-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 150px; }
:deep(.mm-group) { font-size: 11px !important; font-weight: 700 !important; color: var(--ink-3) !important; opacity: 1 !important; }
.mm-item.on { color: var(--brand); font-weight: 600; }

.sess-title {
  flex: 1; min-width: 0;
  font-size: 14px; font-weight: 600; color: var(--ink-1);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  text-align: center;
  padding: 0 8px;
}
.context-pills { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.ctx-pill {
  display: inline-flex; align-items: center; gap: 5px;
  height: 30px; padding: 0 12px;
  background: var(--brand-7);
  border: 1px solid var(--brand-5);
  border-radius: var(--r-full);
  color: var(--ink-2); font-size: 12.5px; font-weight: 600;
  cursor: pointer; font-family: inherit; font-variant-numeric: tabular-nums;
  transition: all 0.15s;
}
.ctx-pill:hover { color: var(--brand); border-color: var(--brand-3); background: var(--brand-6); }
.ctx-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--brand-3); }
.ctx-dot.hot { background: #E85F77; }

/* ========== 历史抽屉 ========== */
.drawer-sessions { padding: 4px 0; }
.empty-tip { text-align: center; color: var(--ink-3); font-size: 13px; padding: 40px 16px; }
.session-item {
  display: flex; align-items: center; gap: 10px;
  padding: 10px 14px; cursor: pointer;
  border-radius: 14px; margin: 2px 6px;
  transition: background-color 0.15s;
}
.session-item:hover { background: var(--brand-6); }
.session-item.active { background: var(--brand-5); }
.s-icon { color: var(--brand); flex-shrink: 0; }
.session-item.active .s-icon { color: var(--brand-dark); }
.s-main { flex: 1; min-width: 0; }
.s-title {
  font-size: 13.5px; color: var(--ink-1); font-weight: 600;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.s-time { font-size: 11.5px; color: var(--ink-3); margin-top: 2px; font-variant-numeric: tabular-nums; }
.s-check { color: var(--brand); flex-shrink: 0; }
.s-del {
  border: none; background: transparent; cursor: pointer; padding: 4px;
  border-radius: 8px; color: var(--ink-3); flex-shrink: 0;
}
.s-del:hover { background: rgba(232, 95, 119, 0.14); color: #E85F77; }

/* ========== 阅读区（毛玻璃主舞台） ========== */
.chat-stage {
  flex: 1; min-height: 0;
  display: flex; flex-direction: column;
  background: rgba(255, 255, 255, 0.88);
  backdrop-filter: blur(20px) saturate(180%);
  -webkit-backdrop-filter: blur(20px) saturate(180%);
  border: 1px solid rgba(255, 255, 255, 0.92);
  border-radius: var(--r-lg);
  box-shadow: var(--sh-card);
  overflow: hidden;
}
body[data-theme="dark"] .chat-stage {
  background: rgba(30, 23, 48, 0.92);
  border-color: rgba(201, 168, 224, 0.16);
}
.msg-list {
  flex: 1; min-height: 0;
  overflow-y: auto;
  padding: 24px 26px 16px;
}
.msg-col {
  max-width: 860px; width: 100%; margin: 0 auto;
  display: flex; flex-direction: column; gap: 18px;
}
.msg-row { display: flex; gap: 12px; align-items: flex-start; }
.msg-row.user { justify-content: flex-end; }

.avatar {
  width: 36px; height: 36px; border-radius: 50%;
  flex-shrink: 0; display: flex; align-items: center; justify-content: center;
  margin-top: 2px;
}
.avatar.agent {
  background: linear-gradient(135deg, var(--brand-7), var(--brand-5));
  border: 2px solid #FFFFFF;
  box-shadow: 0 4px 12px rgba(123, 75, 154, 0.16);
}
.avatar.user {
  background: linear-gradient(135deg, var(--brand-3), var(--brand));
  color: #FFFFFF; font-weight: 700; font-size: 14px;
  box-shadow: 0 4px 12px rgba(123, 75, 154, 0.28);
}

.bubble {
  max-width: 78%;
  padding: 14px 18px;
  font-size: 14.5px; line-height: 1.8;
  word-break: break-word;
  white-space: pre-wrap;
}
.bubble.user {
  background: linear-gradient(135deg, var(--brand-5) 0%, var(--brand-6) 100%);
  color: var(--ink-1);
  border: 1px solid rgba(201, 168, 224, 0.35);
  border-radius: 22px 22px 6px 22px;
  box-shadow: 0 4px 14px rgba(201, 168, 224, 0.25);
}
body[data-theme="dark"] .bubble.user {
  background: linear-gradient(135deg, #4A3066 0%, #372350 100%);
  border-color: rgba(201, 168, 224, 0.22);
}
.bubble.assistant {
  flex: 1; min-width: 0; max-width: 84%;
  padding: 15px 19px;
  background: rgba(255, 255, 255, 0.95);
  color: var(--ink-1);
  border: 1px solid var(--brand-5);
  border-radius: 22px 22px 22px 6px;
  box-shadow: 0 4px 14px rgba(123, 75, 154, 0.06);
}
body[data-theme="dark"] .bubble.assistant {
  background: rgba(30, 23, 48, 0.95);
  border-color: rgba(201, 168, 224, 0.18);
}
.bubble.assistant a { color: var(--brand); }
.typing { color: var(--ink-3); font-style: italic; }

/* ========== 流式步骤 ========== */
.bubble-lead { font-size: 13px; color: var(--ink-2); margin-bottom: 8px; }
.steps { display: flex; flex-wrap: wrap; gap: 4px 14px; margin-bottom: 10px; }
.step {
  display: inline-flex; align-items: center; gap: 5px;
  font-size: 12.5px; line-height: 1.6;
  color: var(--ink-3);
}
.step.start { color: var(--brand); }
.step.done { color: var(--ink-3); }
.step-mark {
  width: 14px; height: 14px;
  display: inline-flex; align-items: center; justify-content: center;
  color: var(--brand-3);
}
.step.done .step-mark { color: #26804B; }
.step.failed { color: #C0324B; }
.step.failed .step-mark { color: #C0324B; }

.md-caret {
  display: inline-block; width: 2px; height: 1em; margin-left: 3px; vertical-align: -2px;
  background: var(--brand); animation: caret 1s steps(2) infinite;
}
@keyframes caret { 0%, 100% { opacity: 1; } 50% { opacity: 0; } }

/* ========== Markdown 排版 ========== */
.bubble-text.md { white-space: normal; }
.bubble-text.md :deep(p) { margin: 0; }
.bubble-text.md :deep(p + p),
.bubble-text.md :deep(p + ul), .bubble-text.md :deep(ul + p),
.bubble-text.md :deep(p + ol), .bubble-text.md :deep(ol + p),
.bubble-text.md :deep(p + table), .bubble-text.md :deep(table + p),
.bubble-text.md :deep(p + pre), .bubble-text.md :deep(pre + p),
.bubble-text.md :deep(p + .md-h), .bubble-text.md :deep(.md-h + p),
.bubble-text.md :deep(hr + p), .bubble-text.md :deep(p + hr),
.bubble-text.md :deep(blockquote + p), .bubble-text.md :deep(p + blockquote) { margin-top: 8px; }
.bubble-text.md :deep(ul), .bubble-text.md :deep(ol) { margin: 6px 0; padding-left: 1.35em; }
.bubble-text.md :deep(li) { margin: 3px 0; }
.bubble-text.md :deep(li.md-sub) { margin-left: 1em; }
.bubble-text.md :deep(strong) { font-weight: 700; color: var(--ink-1); }
.bubble-text.md :deep(a) { color: var(--brand); text-decoration: underline; }
.bubble-text.md :deep(code) {
  padding: 1px 6px; border-radius: 6px;
  background: var(--brand-6); color: var(--brand); font-size: 0.9em;
}
.bubble-text.md :deep(pre) {
  white-space: pre; overflow-x: auto;
  margin: 8px 0; padding: 12px 14px;
  background: var(--brand-7); border: 1px solid var(--brand-5); border-radius: 14px;
}
.bubble-text.md :deep(pre code) { padding: 0; background: none; color: inherit; }
.bubble-text.md :deep(table) {
  border-collapse: collapse; margin: 8px 0; font-size: 13px; display: block; overflow-x: auto;
}
.bubble-text.md :deep(th), .bubble-text.md :deep(td) {
  border: 1px solid var(--line-1); padding: 6px 10px; text-align: left; white-space: nowrap;
}
.bubble-text.md :deep(th) { background: var(--brand-7); font-weight: 600; }
.bubble-text.md :deep(.md-h) { font-weight: 700; margin-top: 10px; font-size: 1.04em; color: var(--ink-1); }
.bubble-text.md :deep(.md-h:first-child) { margin-top: 0; }
.bubble-text.md :deep(blockquote) {
  margin: 6px 0; padding: 6px 12px; border-left: 3px solid var(--brand-4); color: var(--ink-2);
  background: var(--brand-7); border-radius: 0 10px 10px 0;
}
.bubble-text.md :deep(hr.md-hr) { border: none; border-top: 1px solid var(--line-1); margin: 8px 0; }
.dots i {
  display: inline-block; width: 5px; height: 5px; margin-left: 3px;
  border-radius: 50%; background: var(--brand-3); animation: blink 1.2s infinite;
}
.dots i:nth-child(2) { animation-delay: .2s; }
.dots i:nth-child(3) { animation-delay: .4s; }
@keyframes blink { 0%, 80%, 100% { opacity: .25; transform: translateY(0); } 40% { opacity: 1; transform: translateY(-2px); } }

/* ========== 推荐问题：花瓣胶囊 ========== */
.suggest-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  padding-left: 48px;
}
.suggest-chip {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  text-align: left; font-family: inherit;
  padding: 12px 16px;
  background: rgba(255, 255, 255, 0.90);
  border: 1.5px solid var(--brand-5);
  border-radius: 20px;
  cursor: pointer; transition: all 0.18s;
  font-size: 13.5px; color: var(--ink-2); font-weight: 500;
}
body[data-theme="dark"] .suggest-chip {
  background: rgba(46, 31, 68, 0.84);
  border-color: rgba(201, 168, 224, 0.22);
  color: var(--ink-1);
}
.suggest-chip:hover {
  background: var(--brand-6); border-color: var(--brand-3);
  transform: translateY(-1px);
  box-shadow: 0 6px 18px rgba(123, 75, 154, 0.12);
  color: var(--brand);
}
.q-text { line-height: 1.45; }
.q-arrow { flex-shrink: 0; color: var(--brand-3); transition: color 0.15s; }
.suggest-chip:hover .q-arrow { color: var(--brand); }

/* ========== 状态提示与回复轻动作 ========== */
.bubble-note { margin-top: 8px; font-size: 12px; color: var(--ink-3); }
.bubble-note.failed { display: flex; align-items: center; gap: 10px; color: #C0324B; }
.msg-ops {
  display: flex; align-items: center; gap: 12px; margin-top: 8px;
  opacity: 0.72; transition: opacity 0.15s ease;
}
.msg-row:hover .msg-ops,
.msg-row:focus-within .msg-ops { opacity: 1; }
.msg-op-btn {
  border: none; background: var(--brand-7); padding: 3px 10px; border-radius: var(--r-full);
  cursor: pointer; font: inherit; font-size: 12px; font-weight: 500; color: var(--ink-2);
  transition: all 0.15s ease;
}
.msg-op-btn:hover { color: var(--brand); background: var(--brand-6); }
.msg-op-btn.saved { color: #26804B; }
@media (hover: none) {
  .msg-ops { opacity: 0.95; }
}
.retry-btn {
  padding: 4px 12px; border-radius: var(--r-full); cursor: pointer;
  border: 1px solid rgba(209, 67, 91, 0.35); background: var(--white); color: #C0324B;
  font-size: 12px; font-weight: 600; font-family: inherit;
}
.retry-btn:hover { background: rgba(209, 67, 91, 0.08); }

/* ========== 底部胶囊输入栏 ========== */
.input-wrap {
  flex-shrink: 0;
  padding: 10px 22px 14px;
  background: transparent;
}
.attachment-list {
  list-style: none; display: flex; flex-wrap: wrap; gap: 8px;
  margin: 0 0 8px; padding: 0;
}
.draft-attachments {
  max-width: 860px; margin: 0 auto 8px; max-height: 120px; overflow-y: auto; padding: 4px 6px;
}
.attachment {
  position: relative; min-width: 0; display: flex; align-items: center; gap: 6px;
  max-width: 190px; min-height: 34px; padding: 4px 8px; border-radius: 10px;
  border: 1px solid var(--brand-5); background: var(--brand-7); color: var(--ink-2);
  font-size: 12px;
}
.attachment img { width: 36px; height: 32px; object-fit: cover; border-radius: 4px; }
.attachment span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.draft-attachments .attachment { padding-right: 24px; }
.remove-attachment {
  position: absolute; right: 3px; top: 3px; border: 0; background: transparent;
  color: var(--ink-2); cursor: pointer; padding: 2px;
}
.remove-attachment:hover { color: var(--fx-danger-ink); }
.input-bar {
  max-width: 860px; width: 100%; margin: 0 auto;
  display: flex; align-items: flex-end; gap: 10px;
  padding: 7px 8px 7px 12px;
  background: rgba(255, 255, 255, 0.96);
  border: 1.5px solid var(--brand-5);
  border-radius: 28px;
  box-shadow: 0 8px 26px rgba(123, 75, 154, 0.10);
  backdrop-filter: blur(14px);
  transition: all 0.2s;
}
body[data-theme="dark"] .input-bar {
  background: rgba(26, 18, 38, 0.95);
  border-color: rgba(201, 168, 224, 0.22);
}
.input-bar:focus-within, .input-bar.drag-over {
  border-color: var(--brand);
  box-shadow: 0 0 0 3px rgba(201, 168, 224, 0.36), 0 12px 30px rgba(123, 75, 154, 0.14);
}
.upload-btn {
  display: inline-flex; align-items: center; gap: 6px;
  height: 38px; padding: 0 14px;
  border-radius: var(--r-full);
  background: var(--brand-6);
  border: 1px solid var(--brand-4);
  color: var(--brand);
  font-size: 13px; font-weight: 600;
  cursor: pointer; flex-shrink: 0; font-family: inherit;
  transition: all 0.18s;
}
.upload-btn:hover:not(:disabled) {
  background: var(--brand-5); border-color: var(--brand-3);
}
.upload-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.upload-label { white-space: nowrap; }

textarea.chat-input {
  flex: 1; min-width: 0;
  border: none; background: transparent; outline: none;
  font-size: 14.5px; color: var(--ink-1); font-family: inherit;
  resize: none; overflow-y: auto; min-height: 38px; max-height: 168px;
  line-height: 1.55; padding: 8px 4px;
}
textarea.chat-input::placeholder { color: var(--ink-3); }
textarea.chat-input:disabled { opacity: 0.5; cursor: not-allowed; }

.send-btn {
  width: 44px; height: 44px; flex-shrink: 0;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--brand) 0%, var(--brand-2) 100%);
  color: #FFFFFF;
  border: none; cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center;
  box-shadow: 0 6px 18px rgba(123, 75, 154, 0.34);
  transition: all 0.18s;
}
.send-btn:hover:not(:disabled) {
  transform: translateY(-1px) scale(1.03);
  box-shadow: 0 8px 22px rgba(123, 75, 154, 0.42);
}
.send-btn:disabled { opacity: 0.45; cursor: not-allowed; box-shadow: none; }
.send-btn.stop { background: #E85F77; box-shadow: 0 6px 18px rgba(232, 95, 119, 0.32); }

.hint {
  max-width: 860px; width: 100%; margin: 7px auto 0;
  font-size: 11.5px; color: var(--ink-3); text-align: center;
}

/* 响应式 */
@media (max-width: 768px) {
  .session-bar { padding: 8px 10px; min-width: 0; gap: 6px; border-radius: 22px !important; }
  .sess-btn { min-height: 40px; }
  textarea.chat-input { font-size: 16px; }
  .upload-btn, .send-btn { min-width: 42px; min-height: 42px; }
  .sess-title { display: none; }
  .sess-btn.model-pill { max-width: 140px; padding: 0 10px; }
  .mp-text { max-width: 84px; }
  .msg-list { padding: 14px 12px; }
  .bubble { max-width: 88%; }
  .bubble.assistant { max-width: 92%; }
  .suggest-row { grid-template-columns: 1fr; padding-left: 0; }
  .input-wrap { padding: 8px 10px 10px; }
  .upload-label { display: none; }
  .upload-btn { padding: 0 10px; }
  .sess-btn.new span, .sess-btn.hist span { display: none; }
  .sess-btn.new, .sess-btn.hist { padding: 0 10px; }
  .hint { display: none; }
}
</style>
