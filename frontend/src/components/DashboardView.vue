<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { navigate, onRefresh } from './echoBus'

const emit = defineEmits<{ (e: 'jump', key: string): void }>()

const nickname = ref(localStorage.getItem('echo_nickname') || '同学')
const loading = ref(true)
const data = ref<any>({
  today_ddl: [],
  overdue_ddl: [],
  overdue_count: 0,
  week_ddl_count: 0,
  files_count: 0,
  reviews: [],
  recent_files: [],
  briefing: null,
})

const urgentDdls = computed(() => [
  ...(Array.isArray(data.value.overdue_ddl) ? data.value.overdue_ddl : []),
  ...(Array.isArray(data.value.today_ddl) ? data.value.today_ddl : []),
])

async function loadDashboard() {
  try {
    const [dash, me] = await Promise.all([
      api.dashboard(),
      api.get('/api/auth/me').catch(() => null),
    ])
    data.value = {
      overdue_ddl: [],
      overdue_count: 0,
      ...dash,
    }
    if (me?.nickname || me?.username) {
      nickname.value = me.nickname || me.username
      localStorage.setItem('echo_nickname', nickname.value)
    }
  } catch { /* 静默 */ } finally { loading.value = false }
}

function goBriefAction(act: any) {
  const view = (act?.action_view || 'ddl') as any
  navigate({
    view,
    ddlId: typeof act?.ddl_id === 'number' ? act.ddl_id : undefined,
    examId: typeof act?.exam_id === 'number' ? act.exam_id : undefined,
  })
}

function goDdl(id: number) {
  navigate({ view: 'ddl', ddlId: id })
}

function goReview(examId: number) {
  navigate({ view: 'review', examId })
}

function goFile(fileId: number) {
  navigate({ view: 'library', fileId })
}

const greeting = computed(() => {
  const h = new Date().getHours()
  if (h < 6) return '夜深了'
  if (h < 11) return '早上好'
  if (h < 14) return '中午好'
  if (h < 18) return '下午好'
  return '晚上好'
})

const todayStr = computed(() => {
  const d = new Date()
  const w = ['日', '一', '二', '三', '四', '五', '六'][d.getDay()]
  return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日 · 星期${w}`
})

onRefresh('DashboardView', ['ddl', 'files', 'review', 'courses'], loadDashboard)
onMounted(loadDashboard)

function priorityLabel(p: string) {
  return { high: '高', medium: '中', low: '低' }[p] || '中'
}
function priorityColor(p: string) {
  return { high: '#D1435B', medium: '#D08716', low: '#26804B' }[p] || '#D08716'
}
function fileExt(name = '') {
  const ext = (name.split('.').pop() || 'FILE').toUpperCase()
  return ext.length > 4 ? ext.slice(0, 4) : ext
}
</script>
<template>
  <div class="dashboard">
    <!-- ===== 页头 ===== -->
    <header class="page-head">
      <div class="head-left">
        <div class="greet">{{ greeting }}，{{ nickname }}</div>
        <div class="date">{{ todayStr }} · 知南而行，必有回响</div>
      </div>
      <div class="head-actions">
        <el-button @click="emit('jump', 'ddl')">
          <el-icon><Plus /></el-icon>
          <span style="margin-left:5px">管理 DDL</span>
        </el-button>
        <el-button type="primary" @click="emit('jump', 'chat')">
          <el-icon><ChatDotRound /></el-icon>
          <span style="margin-left:5px">打开对话助教</span>
        </el-button>
      </div>
    </header>

    <!-- ===== 关键数字：一栏四格，格与格之间用细线分隔 ===== -->
    <section class="stats">
      <div class="stat" @click="emit('jump', 'ddl')">
        <div class="sc-label">{{ data.overdue_count > 0 ? '今日与逾期 DDL' : '今日 DDL' }}</div>
        <div class="sc-num" :class="{ alert: urgentDdls.length > 0 }">{{ urgentDdls.length }}</div>
        <div class="sc-foot" :class="{ 'sc-foot-alert': data.overdue_count > 0 }">
          {{ data.overdue_count > 0 ? `含 ${data.overdue_count} 项已逾期未完成` : '点击前往看板处理' }}
        </div>
      </div>
      <div class="stat" @click="emit('jump', 'ddl')">
        <div class="sc-label">未来 7 天 DDL</div>
        <div class="sc-num">{{ data.week_ddl_count }}</div>
        <div class="sc-foot">含本周待办与考试</div>
      </div>
      <div class="stat" @click="emit('jump', 'library')">
        <div class="sc-label">已索引资料</div>
        <div class="sc-num">{{ data.files_count }}</div>
        <div class="sc-foot">支持语义问答与溯源</div>
      </div>
      <div class="stat" @click="emit('jump', 'review')">
        <div class="sc-label">进行中复习计划</div>
        <div class="sc-num">{{ data.reviews.length }}</div>
        <div class="sc-foot">按知识树动态排期</div>
      </div>
    </section>

    <!-- ===== 今日学业简报 & 节奏过载预警 ===== -->
    <section
      v-if="data.briefing && ((data.briefing.overloads?.length || 0) > 0 || (data.briefing.actions?.length || 0) > 0)"
      class="briefing-card surface-solid"
    >
      <div class="brief-head">
        <div class="brief-title-row">
          <span class="brief-dot"></span>
          <h3>今日学业简报与节奏预警</h3>
          <span class="brief-date">{{ data.briefing.date }} {{ data.briefing.weekday }}</span>
        </div>
        <a class="more-link" @click="emit('jump', 'chat')">
          <span>去对话里排期</span>
          <el-icon :size="13"><ArrowRight /></el-icon>
        </a>
      </div>

      <div v-if="data.briefing.overloads?.length" class="brief-alerts">
        <div
          v-for="(ov, oi) in data.briefing.overloads.slice(0, 2)"
          :key="'ov-' + oi"
          class="brief-alert"
          :class="{ urgent: ov.severity === 'urgent' }"
        >
          <el-icon :size="15" class="ba-icon"><Warning /></el-icon>
          <span class="ba-text">{{ ov.suggestion }}</span>
        </div>
      </div>

      <div v-if="data.briefing.actions?.length" class="brief-actions">
        <div
          v-for="(act, ai) in data.briefing.actions.slice(0, 3)"
          :key="'act-' + ai"
          class="brief-act"
          @click="goBriefAction(act)"
        >
          <span class="brief-idx" :class="act.urgency || 'info'">{{ Number(ai) + 1 }}</span>
          <div class="brief-act-main">
            <div class="brief-act-title">{{ act.title }}</div>
            <div class="brief-act-meta">
              <span>{{ act.meta }}</span>
              <span v-if="act.related_files?.length" class="brief-file-tag">
                <el-icon :size="11"><Document /></el-icon>
                <span>{{ act.related_files[0].filename }}</span>
              </span>
            </div>
          </div>
          <el-icon class="brief-go" :size="14"><ArrowRight /></el-icon>
        </div>
      </div>
    </section>

    <!-- ===== 双栏：今日 DDL + 复习进度 / 最近资料 ===== -->
    <section class="two-col">
      <!-- 今日与逾期 DDL -->
      <div class="col-card surface-solid">
        <div class="card-head">
          <div class="ch-left">
            <el-icon :size="16" class="ch-icon"><AlarmClock /></el-icon>
            <h3>{{ data.overdue_count > 0 ? '逾期与今日 DDL' : '今日 DDL' }}</h3>
          </div>
          <a class="more-link" @click="emit('jump', 'ddl')">
            <span>查看全部</span><el-icon :size="13"><ArrowRight /></el-icon>
          </a>
        </div>
        <div v-if="loading" class="empty">加载中…</div>
        <div v-else-if="!urgentDdls.length" class="empty">
          <el-icon :size="20" class="empty-icon"><CircleCheck /></el-icon>
          <div class="empty-title">今天没有逾期或临期 DDL</div>
          <div class="empty-sub">可以趁空推进本周作业或复习安排</div>
        </div>
        <div v-else class="ddl-list">
          <div
            v-for="d in urgentDdls"
            :key="d.id"
            class="ddl-item"
            :class="{ 'is-overdue': d.overdue }"
            @click="goDdl(d.id)"
          >
            <span class="ddl-dot" :style="{ background: d.overdue ? '#C0324B' : priorityColor(d.priority) }"></span>
            <div class="ddl-main">
              <div class="ddl-title">{{ d.title }}</div>
              <div class="ddl-meta">
                <span v-if="d.overdue" class="ddl-overdue-tag">
                  {{ d.days_overdue > 0 ? `已逾期 ${d.days_overdue} 天` : '今日已过期' }}
                </span>
                <span v-else class="ddl-pri" :style="{ color: priorityColor(d.priority) }">{{ priorityLabel(d.priority) }}优先级</span>
                <span v-if="d.course" class="ddl-course">{{ d.course }}</span>
                <span class="ddl-time">{{ d.due_at }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 右列 -->
      <div class="right-col">
        <!-- 复习进度 -->
        <div class="col-card surface-solid">
          <div class="card-head">
            <div class="ch-left">
              <el-icon :size="16" class="ch-icon"><Notebook /></el-icon>
              <h3>复习进度</h3>
            </div>
            <a class="more-link" @click="emit('jump', 'review')">
              <span>进入复习</span><el-icon :size="13"><ArrowRight /></el-icon>
            </a>
          </div>
          <div v-if="loading" class="empty">加载中…</div>
          <div v-else-if="!data.reviews.length" class="empty compact">
            <div class="empty-title">暂无进行中的复习计划</div>
            <div class="empty-sub">上传课程课件并设定考试日期即可生成每日排期</div>
          </div>
          <div v-else class="review-list">
            <div v-for="r in data.reviews" :key="r.exam_id" class="review-item" @click="goReview(r.exam_id)">
              <div class="rv-top">
                <span class="rv-course">{{ r.course_name }}</span>
                <span class="rv-days" :class="{ urgent: r.days_to_exam <= 3 }">
                  {{ r.days_to_exam > 0 ? `还有 ${r.days_to_exam} 天` : '今天考试' }}
                </span>
              </div>
              <div class="rv-bar">
                <div class="rv-bar-inner" :style="{ width: r.percent + '%' }"></div>
              </div>
              <div class="rv-bottom">
                <span>{{ r.exam_date }} 考试</span>
                <span class="rv-percent">{{ r.percent }}%</span>
              </div>
              <div v-if="r.today_topics.length" class="rv-today">
                <span class="rv-today-label">今日任务：</span>
                <span class="rv-topics">{{ r.today_topics.slice(0, 3).join('、') }}{{ r.today_topics.length > 3 ? '…' : '' }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 最近资料 -->
        <div class="col-card surface-solid">
          <div class="card-head">
            <div class="ch-left">
              <el-icon :size="16" class="ch-icon"><Collection /></el-icon>
              <h3>最近资料</h3>
            </div>
            <a class="more-link" @click="emit('jump', 'library')">
              <span>资料库</span><el-icon :size="13"><ArrowRight /></el-icon>
            </a>
          </div>
          <div v-if="loading" class="empty">加载中…</div>
          <div v-else-if="!data.recent_files.length" class="empty compact">
            <div class="empty-title">还没有课程资料</div>
            <div class="empty-sub">前往资料库拖拽上传课件、讲义或笔记</div>
          </div>
          <div v-else class="file-list">
            <div v-for="f in data.recent_files" :key="f.id" class="file-item" @click="goFile(f.id)">
              <span class="ext-badge">{{ fileExt(f.filename) }}</span>
              <div class="file-main">
                <div class="file-name">{{ f.filename }}</div>
                <div class="file-course">{{ f.course }}</div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.dashboard {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 0 2px 16px;
  overflow-y: auto;
  overflow-x: hidden;
  flex: 1;
  min-height: 0;
}

/* ===== 页头 ===== */
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 2px 2px 4px;
  flex-shrink: 0;
}
.greet {
  font-size: 22px;
  font-weight: 700;
  color: var(--ink-1);
  letter-spacing: -0.3px;
}
.date {
  font-size: 13px;
  color: var(--ink-3);
  margin-top: 3px;
}
.head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* ===== 关键数字：一格一块面，格与格之间是一条细线 ===== */
.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 1px;
  background: var(--line-1);
  border: 1px solid var(--line-1);
  border-radius: var(--r-md);
  overflow: hidden;
  flex-shrink: 0;
}
.stat {
  padding: 16px 20px;
  background: var(--white);
  cursor: pointer;
  transition: background-color 0.15s ease;
}
.stat:hover { background: var(--brand-7); }
.sc-label { font-size: 13px; color: var(--ink-2); }
.sc-num {
  font-size: 30px; font-weight: 700; color: var(--ink-1);
  line-height: 1.15; margin-top: 8px;
  font-variant-numeric: tabular-nums;
}
.sc-num.alert { color: #C0324B; }
.sc-foot { font-size: 12px; color: var(--ink-3); margin-top: 6px; }
.sc-foot.sc-foot-alert { color: #C0324B; font-weight: 500; }

/* ===== 学业简报与节奏预警 ===== */
.briefing-card { padding: 0 20px 4px; flex-shrink: 0; }
.brief-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 14px 0 12px;
}
.brief-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.brief-dot {
  width: 8px; height: 8px; border-radius: 50%; background: var(--brand);
}
.brief-title-row h3 { margin: 0; font-size: 15px; font-weight: 700; color: var(--ink-1); }
.brief-date { font-size: 12.5px; color: var(--ink-3); font-variant-numeric: tabular-nums; }
.brief-alerts { display: flex; flex-direction: column; gap: 8px; padding: 2px 0 14px; }
.brief-alert {
  display: flex; align-items: flex-start; gap: 8px;
  padding: 9px 12px; border-radius: var(--r-sm);
  background: rgba(208, 135, 22, 0.09);
  border: 1px solid rgba(208, 135, 22, 0.22);
  border-left: 3px solid #D08716;
  color: #8A5809; font-size: 13px; line-height: 1.55;
}
.brief-alert.urgent {
  background: rgba(209, 67, 91, 0.08);
  border-color: rgba(209, 67, 91, 0.22);
  border-left-color: #D1435B;
  color: #A62940;
}
body[data-theme="dark"] .brief-alert { color: #F0C37C; }
body[data-theme="dark"] .brief-alert.urgent { color: #F593A3; }
.ba-icon { flex-shrink: 0; margin-top: 2px; }
.ba-text { flex: 1; min-width: 0; }

/* 简报条目：面板里的一行行，靠细线分隔，不再是一张张小卡片 */
.brief-actions { margin: 0 -20px; border-top: 1px solid var(--line-1); }
.brief-act {
  display: flex; align-items: center; gap: 12px;
  padding: 12px 20px;
  cursor: pointer; transition: background-color 0.15s;
}
.brief-act + .brief-act { border-top: 1px solid var(--line-1); }
.brief-act:hover { background: var(--brand-7); }
.brief-idx {
  flex-shrink: 0; min-width: 14px;
  font-size: 13px; font-weight: 600; color: var(--ink-3);
  font-variant-numeric: tabular-nums;
}
.brief-idx.urgent { color: #C0324B; }
.brief-idx.warning { color: #A66A0A; }
.brief-act-main { flex: 1; min-width: 0; }
.brief-act-title {
  font-size: 14px; font-weight: 600; color: var(--ink-1);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  transition: color 0.15s;
}
.brief-act:hover .brief-act-title { color: var(--brand); }
.brief-act-meta {
  display: flex; align-items: center;
  margin-top: 3px; font-size: 12px; color: var(--ink-3);
  font-variant-numeric: tabular-nums; min-width: 0;
}
.brief-act-meta > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.brief-act-meta > span + span::before { content: "·"; margin: 0 6px; }
.brief-file-tag {
  display: inline-flex; align-items: center; gap: 3px;
  max-width: 260px; color: var(--ink-2);
}
.brief-go { color: var(--ink-3); flex-shrink: 0; transition: color 0.15s; }
.brief-act:hover .brief-go { color: var(--brand); }

/* ===== 双栏主体 ===== */
.two-col {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 14px;
  flex-shrink: 0;
}
.col-card { padding: 0 20px 6px; }
.card-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 0 10px;
}
.ch-left { display: flex; align-items: center; gap: 7px; }
.ch-icon { color: var(--ink-3); }
.card-head h3 { margin: 0; font-size: 15px; font-weight: 700; color: var(--ink-1); }
.more-link {
  display: inline-flex; align-items: center; gap: 3px;
  font-size: 12.5px; color: var(--ink-2); cursor: pointer; font-weight: 500;
  transition: color 0.15s;
}
.more-link:hover { color: var(--brand); }

.empty {
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  padding: 28px 16px 32px; text-align: center;
  color: var(--ink-3); font-size: 13px;
}
.empty.compact { padding: 20px 16px 28px; }
.empty-icon { color: var(--ink-3); margin-bottom: 8px; }
.empty-title { font-size: 13.5px; font-weight: 600; color: var(--ink-2); }
.empty-sub { font-size: 12px; color: var(--ink-3); margin-top: 3px; }

/* 列表条目：左右贴到面板边缘，hover 的淡底铺满整行 */
.ddl-list, .review-list, .file-list { margin: 0 -20px; }

/* 今日 DDL */
.ddl-item {
  display: flex; align-items: center; gap: 12px;
  padding: 12px 20px;
  border-top: 1px solid var(--line-1);
  cursor: pointer; transition: background-color 0.15s;
}
.ddl-item:hover { background: var(--brand-7); }
.ddl-dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
.ddl-main { flex: 1; min-width: 0; }
.ddl-title { font-weight: 600; color: var(--ink-1); font-size: 14px; }
.ddl-meta { display: flex; align-items: center; gap: 8px; margin-top: 3px; }
.ddl-pri { font-size: 12px; font-weight: 600; }
.ddl-overdue-tag { font-size: 12px; font-weight: 600; color: #C0324B; }
.ddl-course { font-size: 12px; color: var(--ink-3); }
.ddl-time { font-size: 12.5px; color: var(--ink-2); font-variant-numeric: tabular-nums; }

/* 右列 */
.right-col { display: flex; flex-direction: column; gap: 14px; }

/* 复习列表 */
.review-item {
  padding: 12px 20px;
  border-top: 1px solid var(--line-1);
  cursor: pointer; transition: background-color 0.15s;
}
.review-item:hover { background: var(--brand-7); }
.rv-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
.rv-course { font-weight: 600; color: var(--ink-1); font-size: 14px; }
.rv-days { font-size: 12.5px; font-weight: 600; color: var(--brand); font-variant-numeric: tabular-nums; }
.rv-days.urgent { color: #C0324B; }
.rv-bar {
  height: 4px; border-radius: 2px;
  background: var(--brand-5);
  overflow: hidden;
}
.rv-bar-inner {
  height: 100%; border-radius: 2px;
  background: var(--brand);
  transition: width 0.5s ease;
}
.rv-bottom {
  display: flex; justify-content: space-between; margin-top: 6px;
  font-size: 12px; color: var(--ink-3); font-variant-numeric: tabular-nums;
}
.rv-percent { font-weight: 600; color: var(--ink-1); }
.rv-today { margin-top: 8px; font-size: 12px; color: var(--ink-2); }
.rv-today-label { color: var(--brand); font-weight: 600; }

/* 最近资料：类型是文字，不是彩色角标 */
.file-item {
  display: flex; align-items: center; gap: 12px;
  padding: 8px 20px;
  border-top: 1px solid var(--line-1);
  cursor: pointer; transition: background-color 0.15s;
}
.file-item:hover { background: var(--brand-7); }
.ext-badge {
  flex-shrink: 0; min-width: 40px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px; font-weight: 600; letter-spacing: 0.04em;
  color: var(--ink-3);
}
.file-main { flex: 1; min-width: 0; }
.file-name {
  font-size: 13.5px; font-weight: 500; color: var(--ink-1);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.file-course { font-size: 11.5px; color: var(--ink-3); margin-top: 1px; }

/* 响应式 */
@media (max-width: 1080px) {
  .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .two-col { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .page-head { padding-right: 46px; }
  .greet { font-size: 19px; }
  .head-actions { width: 100%; }
  .head-actions :deep(.el-button) { flex: 1; }
  .stat { padding: 14px 16px; }
  .briefing-card, .col-card { padding-left: 16px; padding-right: 16px; }
  .brief-actions, .ddl-list, .review-list, .file-list { margin: 0 -16px; }
  .brief-act, .ddl-item, .review-item { padding-left: 16px; padding-right: 16px; }
  .file-item { padding-left: 16px; padding-right: 16px; }
}

/* 窄屏首页：先看待办与复习，再展开数字和简报，全部单列阅读 */
@media (max-width: 600px) {
  .dashboard { gap: 12px; padding-bottom: 12px; }
  .page-head { order: 0; }
  .two-col { order: 1; }
  .stats { order: 2; }
  .briefing-card { order: 3; }

  .stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stat { padding: 12px 14px; }
  .sc-label { font-size: 12.5px; }
  .sc-num { font-size: 26px; margin-top: 5px; }
  .sc-foot { margin-top: 4px; line-height: 1.45; }

  .two-col { gap: 12px; }
  .col-card { padding-bottom: 4px; }
  .card-head { gap: 8px; padding: 12px 0 8px; }
  .more-link { min-height: 28px; }

  .head-actions { gap: 6px; }
  .head-actions :deep(.el-button) { min-height: 38px; }
  .head-actions :deep(.el-button + .el-button) { margin-left: 0; }

  .brief-act { align-items: flex-start; }
  .brief-act-title { white-space: normal; overflow: visible; text-overflow: clip; line-height: 1.5; overflow-wrap: anywhere; }
  .brief-act-meta { flex-wrap: wrap; margin-top: 2px; }
  .brief-act-meta > span { white-space: normal; overflow: visible; text-overflow: clip; }
  .brief-file-tag { max-width: 100%; }

  .ddl-item { align-items: flex-start; }
  .ddl-title { line-height: 1.5; overflow-wrap: anywhere; }
  .ddl-meta { flex-wrap: wrap; gap: 3px 8px; }
  .rv-top { align-items: flex-start; gap: 8px; }
  .rv-course { line-height: 1.45; overflow-wrap: anywhere; }
  .rv-days { flex-shrink: 0; }
  .rv-topics { line-height: 1.6; }

  .file-item { align-items: flex-start; }
  .file-name { white-space: normal; overflow: visible; text-overflow: clip; line-height: 1.45; overflow-wrap: anywhere; }
}
</style>
