<script setup lang="ts">
import { computed, defineAsyncComponent, h, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage, ElSkeleton } from 'element-plus'
import { api, clearToken } from '../api'
import { onEchoEvent, type NavigateDetail, type RefreshDetail } from '../composables/useEvents'
import { navigate } from '../components/echoBus'
import { exampleDdlText } from '../utils/dates'
import ChatPanel from '../components/ChatPanel.vue'
import DdlBoard from '../components/DdlBoard.vue'
import ReviewView from '../components/ReviewView.vue'
import DashboardView from '../components/DashboardView.vue'
import SettingsView from '../components/SettingsView.vue'
import UserProfile from '../components/UserProfile.vue'
import EchoLogo from '../components/EchoLogo.vue'

// 资料库包含 pdf.js / mammoth，异步加载时给一个轻量骨架屏避免切换白屏
const LibraryLoading = {
  render: () => h('div', { class: 'async-skel' }, [h(ElSkeleton, { rows: 6, animated: true })]),
}
const LibraryView = defineAsyncComponent({
  loader: () => import('../components/LibraryView.vue'),
  loadingComponent: LibraryLoading,
  delay: 80,
})

const emit = defineEmits<{ (e: 'logout'): void }>()
type ViewKey = 'dashboard' | 'chat' | 'library' | 'ddl' | 'review' | 'settings'
const view = ref<ViewKey>('dashboard')
const nickname = ref(localStorage.getItem('echo_nickname') || '同学')
const avatar = ref('')
const username = ref('')
const llmEnabled = ref(false)
const notis = ref<any[]>([])
const unread = ref(0)
const showNotis = ref(false)
const showProfile = ref(false)
const firstRun = ref(false)
const browserNotify = ref(localStorage.getItem('echo_notify_browser') === '1')
const FIRST_RUN_KEY = 'echo_first_run_done'

const menu: { key: ViewKey; label: string; icon: string; disabled?: boolean }[] = [
  { key: 'dashboard', label: '主页', icon: 'HomeFilled' },
  { key: 'chat', label: '对话助教', icon: 'ChatDotRound' },
  { key: 'library', label: '资料索引', icon: 'Collection' },
  { key: 'ddl', label: 'DDL看板', icon: 'AlarmClock' },
  { key: 'review', label: '复习计划', icon: 'Notebook' },
  { key: 'settings', label: '系统设置', icon: 'Setting' },
]
const mobileMenu = [
  { key: 'dashboard', label: '首页', icon: 'HomeFilled' },
  { key: 'chat', label: '助教', icon: 'ChatDotRound' },
  { key: 'ddl', label: '待办', icon: 'AlarmClock' },
  { key: 'library', label: '资料', icon: 'Collection' },
] as const
const mobileTitle = computed(() => view.value === 'dashboard' ? '知南·Echo' : menu.find(item => item.key === view.value)?.label)
const showMobileMore = ref(false)

function handleAndroidBack(event: Event) {
  if (showMobileMore.value || showNotis.value || showProfile.value) {
    showMobileMore.value = showNotis.value = showProfile.value = false
    event.preventDefault()
    return
  }
  const overlays = Array.from(document.querySelectorAll<HTMLElement>('.el-overlay'))
    .filter(overlay => overlay.getClientRects().length > 0)
    .sort((a, b) => Number(getComputedStyle(b).zIndex) - Number(getComputedStyle(a).zIndex))
  const close = overlays[0]?.querySelector<HTMLButtonElement>('.el-dialog__headerbtn, .el-drawer__close-btn')
  if (close) {
    close.click()
    event.preventDefault()
  } else if (view.value !== 'dashboard') {
    switchView('dashboard')
    event.preventDefault()
  }
}

let timer: any = null
let polled = false

async function pollNotis() {
  try {
    const d = await api.notifications()
    const fresh = (d.unread || 0) - unread.value
    notis.value = d.items
    unread.value = d.unread
    if (polled && fresh > 0) {
      const newest = d.items.find((n: any) => !n.read)
      if (newest) {
        ElMessage.info({ message: newest.title, duration: 4500 })
        if (browserNotify.value && document.hidden && 'Notification' in window && Notification.permission === 'granted') {
          try { new Notification('知南·Echo', { body: newest.body || newest.title }) } catch { /* ignore */ }
        }
      }
    }
    polled = true
  } catch { /* 静默 */ }
}
async function openNotis() {
  showNotis.value = true
  if (unread.value) {
    await api.readNotifications().catch(() => {})
    unread.value = 0
  }
}
function openNoti(n: any) {
  showNotis.value = false
  if (n.ddl_id) navigate({ view: 'ddl', ddlId: Number(n.ddl_id) })
  else if ((n.title || '').includes('复习')) navigate({ view: 'review' })
  if (!n.read) {
    n.read = true
    api.readNotifications(n.id).catch(() => {})
  }
}
async function toggleBrowserNotify(on: boolean) {
  browserNotify.value = on
  localStorage.setItem('echo_notify_browser', on ? '1' : '0')
  if (!on) return
  try {
    const perm = await Notification.requestPermission()
    if (perm !== 'granted') {
      browserNotify.value = false
      localStorage.setItem('echo_notify_browser', '0')
      ElMessage.warning('浏览器没有允许通知，可以在地址栏的站点设置里打开')
    } else {
      ElMessage.success('已开启浏览器通知：页面在后台时也会提醒你')
    }
  } catch {
    browserNotify.value = false
  }
}
function switchView(k: any) {
  view.value = k as ViewKey
}
function startChat() {
  view.value = 'chat'
  window.dispatchEvent(new CustomEvent('echo:prefill', { detail: exampleDdlText() }))
}
function firstRunStorageKey() {
  return username.value ? `${FIRST_RUN_KEY}:${username.value}` : FIRST_RUN_KEY
}
function dismissFirstRun() {
  firstRun.value = false
  localStorage.setItem(firstRunStorageKey(), '1')
}

onEchoEvent<NavigateDetail>('echo:navigate', (d) => {
  if (!d) return
  switchView(d.view)
  if (d.view === 'chat' && d.prefill) {
    window.dispatchEvent(new CustomEvent('echo:prefill', {
      detail: d.autoSend ? { text: d.prefill, autoSend: true } : d.prefill,
    }))
  }
})
onEchoEvent<RefreshDetail>('echo:refresh', async (d) => {
  pollNotis()
  const scope = d?.scope || 'all'
  if (scope === 'all' || scope === 'settings' || scope === 'profile') {
    try {
      const me = await api.get('/api/auth/me')
      nickname.value = me.nickname || me.username
      username.value = me.username
      avatar.value = me.avatar || ''
      llmEnabled.value = me.llm_enabled
      localStorage.setItem('echo_nickname', nickname.value)
    } catch { /* ignore */ }
  }
})

onMounted(async () => {
  window.addEventListener('echo:android-back', handleAndroidBack)
  pollNotis()
  timer = setInterval(pollNotis, 30000)
  try {
    const me = await api.get('/api/auth/me')
    nickname.value = me.nickname || me.username
    username.value = me.username
    avatar.value = me.avatar || ''
    llmEnabled.value = me.llm_enabled
    localStorage.setItem('echo_nickname', nickname.value)
  } catch { /* ignore */ }
  try {
    const s = await api.userSettings()
    document.body.setAttribute('data-theme', s.theme || 'echo')
  } catch { /* ignore */ }
  if (!localStorage.getItem(firstRunStorageKey())) {
    try {
      const d = await api.dashboard()
      const empty = !(d.today_ddl || []).length && !(d.overdue_ddl || []).length
        && !d.week_ddl_count && !d.files_count && !(d.reviews || []).length
      firstRun.value = !!empty
    } catch { /* ignore */ }
  }
})
onUnmounted(() => {
  clearInterval(timer)
  window.removeEventListener('echo:android-back', handleAndroidBack)
})

function logout() {
  clearToken()
  localStorage.removeItem('echo_nickname')
  emit('logout')
}
</script>

<template>
  <div class="layout">
    <!-- ========== 左侧：一体化贴边侧栏 ========== -->
    <aside class="sidebar">
      <div class="side-brand">
        <EchoLogo :size="30" />
        <div class="brand-text">
          <div class="name">知南</div>
          <div class="sub">Echo</div>
        </div>
        <div class="noti-float" role="button" tabindex="0" aria-label="提醒" title="提醒" @click="openNotis" @keydown.enter="openNotis">
          <el-badge :value="unread" :hidden="!unread" :max="99" class="noti-badge">
            <div class="noti-btn">
              <el-icon :size="16"><Bell /></el-icon>
            </div>
          </el-badge>
        </div>
      </div>

      <nav class="side-menu">
        <div
          v-for="m in menu"
          :key="m.key"
          class="menu-item"
          :class="{ active: view === m.key, disabled: m.disabled }"
          @click="switchView(m.key)"
        >
          <div class="active-bar" v-if="view === m.key"></div>
          <el-icon :size="17"><component :is="m.icon" /></el-icon>
          <span class="menu-label">{{ m.label }}</span>
        </div>
      </nav>

      <div class="side-footer">
        <div class="mode-tag" :class="llmEnabled ? 'llm' : 'local'" @click="switchView('settings')" title="点击配置模型">
          <span class="mode-dot"></span>
          <span>{{ llmEnabled ? 'LLM 已接入' : '本地规则模式' }}</span>
        </div>
        <div class="user-row" @click="showProfile = true">
          <div class="avatar-wrap">
            <div class="avatar">
              <img v-if="avatar" :src="avatar" alt="头像" />
              <span v-else>{{ nickname[0] }}</span>
            </div>
          </div>
          <div class="user-info">
            <div class="nick">{{ nickname }}</div>
            <div class="user-tag">个人空间</div>
          </div>
          <div class="logout-btn" title="退出登录" @click.stop="logout">
            <el-icon :size="15"><SwitchButton /></el-icon>
          </div>
        </div>
      </div>
    </aside>

    <header class="mobile-header">
      <EchoLogo :size="25" />
      <span>{{ mobileTitle }}</span>
      <button type="button" class="mobile-bell" aria-label="提醒" @click="openNotis">
        <el-badge :value="unread" :hidden="!unread" :max="99">
          <el-icon :size="21"><Bell /></el-icon>
        </el-badge>
      </button>
    </header>

    <!-- ========== 主内容区 ========== -->
    <main class="main">
      <div class="content">
        <div v-if="firstRun" class="first-run">
          <div class="fr-text">
            <div class="fr-title">欢迎使用知南·Echo，三步上手</div>
            <div class="fr-sub">说一句话就能记 DDL、传一份课件就能提问、告诉我考试日期就能排复习计划。</div>
          </div>
          <div class="fr-steps">
            <button class="fr-step" @click="navigate({ view: 'library', action: 'manage-courses' })">
              <span class="fr-num">1</span>
              <span><b>建课程并传资料</b><small>添加本学期课程与课件</small></span>
            </button>
            <button class="fr-step" @click="startChat">
              <span class="fr-num">2</span>
              <span><b>一句话记 DDL</b><small>对话或粘贴群通知提取</small></span>
            </button>
            <button class="fr-step" @click="switchView('review')">
              <span class="fr-num">3</span>
              <span><b>生成复习计划</b><small>选课程和考试日期</small></span>
            </button>
          </div>
          <button class="fr-close" aria-label="关闭引导" @click="dismissFirstRun">知道了</button>
        </div>
        <DashboardView v-if="view === 'dashboard'" @jump="switchView" />
        <ChatPanel v-show="view === 'chat'" @jump="switchView" />
        <LibraryView v-if="view === 'library'" />
        <DdlBoard v-if="view === 'ddl'" />
        <ReviewView v-if="view === 'review'" />
        <SettingsView v-if="view === 'settings'" @logout="logout" />
      </div>
    </main>

    <!-- ========== 移动端底部 Tab ========== -->
    <nav class="mobile-tabs" aria-label="手机导航">
      <button
        v-for="item in mobileMenu"
        :key="item.key"
        type="button"
        class="mtab"
        :class="{ active: view === item.key }"
        :aria-current="view === item.key ? 'page' : undefined"
        @click="switchView(item.key)"
      >
        <el-icon :size="21"><component :is="item.icon" /></el-icon>
        <span>{{ item.label }}</span>
      </button>
      <button type="button" class="mtab" :class="{ active: view === 'review' || view === 'settings' }"
              :aria-expanded="showMobileMore" @click="showMobileMore = true">
        <el-icon :size="21"><MoreFilled /></el-icon>
        <span>更多</span>
      </button>
    </nav>
    <el-drawer v-model="showMobileMore" title="更多" direction="btt" size="auto" class="mobile-more-sheet" append-to-body>
      <div class="mobile-more-options">
        <button type="button" @click="showMobileMore = false; switchView('review')">
          <el-icon :size="19"><Notebook /></el-icon> 复习计划
        </button>
        <button type="button" @click="showMobileMore = false; switchView('settings')">
          <el-icon :size="19"><Setting /></el-icon> 系统设置
        </button>
      </div>
    </el-drawer>

    <!-- ========== 通知抽屉 ========== -->
    <el-drawer v-model="showNotis" title="提醒中心" size="min(400px, 92vw)" :destroy-on-close="true">
      <div class="noti-tools">
        <span class="noti-hint">截止前 7 天 / 3 天 / 1 天 / 1 小时，以及当天的复习任务</span>
        <el-switch :model-value="browserNotify" size="small" aria-label="浏览器通知" @change="toggleBrowserNotify" />
        <span class="noti-switch-label">浏览器通知</span>
      </div>
      <div v-if="!notis.length" class="empty-noti">
        <div class="empty-icon"><el-icon :size="24"><Bell /></el-icon></div>
        <div class="empty-text">暂无提醒，安心学习</div>
      </div>
      <div v-for="n in notis" :key="n.id" class="noti-item" :class="{ unread: !n.read }"
           role="button" tabindex="0" @click="openNoti(n)" @keydown.enter="openNoti(n)">
        <div class="noti-title" :class="n.level">{{ n.title }}</div>
        <div class="noti-body">{{ n.body }}</div>
        <div class="noti-time">{{ (n.created_at || '').replace('T', ' ').slice(0, 16) }}</div>
      </div>
      <template #footer>
        <div class="noti-account">
          <span class="noti-account-name">{{ nickname }}</span>
          <el-button size="small" @click="showNotis = false; showProfile = true">个人资料</el-button>
          <el-button size="small" text type="danger" @click="logout">退出登录</el-button>
        </div>
      </template>
    </el-drawer>

    <!-- ========== 用户信息弹窗 ========== -->
    <UserProfile
      v-model="showProfile"
      v-model:nickname="nickname"
      v-model:avatar="avatar"
      :username="username"
      @logout="logout"
    />
  </div>
</template>

<style scoped>
.layout {
  display: flex;
  height: 100%;
  position: relative;
  overflow: hidden;
}

/* ============ 一体化贴边侧栏 ============ */
.sidebar {
  width: 224px;
  display: flex; flex-direction: column;
  padding: 18px 12px 14px;
  background: var(--sb-bg);
  border-right: 1px solid var(--sb-border);
  position: relative;
  flex-shrink: 0;
}

.side-brand {
  display: flex; align-items: center; gap: 10px;
  padding: 2px 6px 20px;
}
.brand-text { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
.brand-text .name {
  font-weight: 700; color: var(--sb-text); font-size: 17px; letter-spacing: 0.8px;
}
.brand-text .sub {
  font-size: 11.5px; font-weight: 500; color: var(--sb-text-dim); letter-spacing: 0.4px;
}

/* 菜单 */
.side-menu {
  flex: 1;
  display: flex; flex-direction: column; gap: 2px;
}
.menu-item {
  position: relative;
  display: flex; align-items: center; gap: 10px;
  padding: 9px 12px;
  border-radius: var(--r-sm);
  cursor: pointer;
  color: var(--sb-text-muted);
  font-size: 13.5px; font-weight: 500;
  transition: background-color 0.15s ease, color 0.15s ease;
}
.menu-item:hover {
  background: var(--sb-hover-bg);
  color: var(--sb-text);
}
.menu-item.active {
  background: var(--sb-active-bg);
  color: var(--sb-active-text);
  font-weight: 600;
}
.menu-item.disabled {
  opacity: .45; cursor: not-allowed; pointer-events: none;
}
.active-bar {
  position: absolute; left: 0; top: 50%; transform: translateY(-50%);
  width: 3px; height: 18px; border-radius: 0 3px 3px 0;
  background: var(--sb-bar);
}
.menu-label { flex: 1; }

/* 底栏 */
.side-footer {
  border-top: 1px solid var(--sb-footer-border);
  padding-top: 12px;
}
.mode-tag {
  display: inline-flex; align-items: center; gap: 7px;
  padding: 4px 2px;
  font-size: 12px; font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s;
}
.mode-tag.local { color: var(--sb-text-muted); }
.mode-tag.llm { color: #7EE0A3; }
.mode-tag:hover { color: var(--sb-text); }
body[data-theme="light"] .mode-tag.llm { color: #26804B; }
.mode-dot {
  width: 6px; height: 6px; border-radius: 50%;
  background: currentColor;
}
.user-row {
  display: flex; align-items: center; gap: 9px;
  margin-top: 10px;
  padding: 6px 8px;
  border-radius: var(--r-sm);
  transition: background-color 0.15s;
  cursor: pointer;
}
.user-row:hover { background: var(--sb-hover-bg); }
.avatar-wrap { flex-shrink: 0; }
.avatar {
  width: 32px; height: 32px; border-radius: var(--r-sm);
  background: var(--sb-avatar-bg);
  color: #FFFFFF; font-weight: 600; font-size: 13px;
  display: flex; align-items: center; justify-content: center;
  overflow: hidden;
}
.avatar img { width: 100%; height: 100%; object-fit: cover; }
.avatar span { line-height: 1; }
.user-info { flex: 1; min-width: 0; }
.nick {
  color: var(--sb-text); font-size: 13px; font-weight: 600;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.user-tag { color: var(--sb-text-dim); font-size: 11px; margin-top: 1px; }
.logout-btn {
  width: 28px; height: 28px; border-radius: 6px;
  display: flex; align-items: center; justify-content: center;
  color: var(--sb-text-dim); cursor: pointer;
  transition: all 0.15s;
}
.logout-btn:hover { background: rgba(220, 76, 100, 0.16); color: #F28B9C; }

/* ============ 主区 ============ */
.main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 20px 26px;
  overflow: hidden;
}
.content {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.content :deep(.async-skel) {
  padding: 24px;
  background: var(--white);
  border: 1px solid var(--line-1);
  border-radius: var(--r-md);
}

/* ============ 侧栏低调铃铛 ============ */
.noti-float {
  margin-left: auto;
  cursor: pointer;
}
.noti-mobile { display: none; }
.noti-btn {
  width: 32px; height: 32px; border-radius: var(--r-sm);
  background: var(--sb-icon-btn-bg);
  color: var(--sb-icon-btn-color);
  display: flex; align-items: center; justify-content: center;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}
.noti-float:hover .noti-btn {
  background: var(--sb-active-bg);
  color: var(--sb-text);
}
.noti-btn.mobile {
  width: 38px; height: 38px; border-radius: var(--r-md);
  background: var(--white);
  border: 1px solid var(--line-1);
  color: var(--ink-1);
  box-shadow: var(--sh-card);
}
.noti-badge :deep(.el-badge__content) {
  top: 2px; right: 2px;
  font-size: 10px; min-width: 15px; height: 15px; line-height: 15px; padding: 0 4px;
}

/* ============ 通知抽屉 ============ */
.empty-noti {
  display: flex; flex-direction: column; align-items: center; gap: 10px;
  padding: 64px 20px;
  color: var(--ink-3);
}
.empty-icon {
  display: flex; align-items: center; justify-content: center;
  color: var(--ink-3);
}
.empty-text { font-size: 13.5px; }

.noti-item {
  padding: 13px 2px;
  border-top: 1px solid var(--line-1);
  cursor: pointer; transition: background-color 0.15s;
}
.noti-item:hover, .noti-item:focus-visible { outline: none; }
.noti-item:hover .noti-title { color: var(--brand); }
.noti-item.unread .noti-title { color: var(--brand); }
.noti-tools {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
  margin-bottom: 14px; font-size: 12.5px; color: var(--ink-3);
}
.noti-hint { flex: 1 1 100%; }
.noti-switch-label { color: var(--ink-2); }
.noti-account {
  display: flex; align-items: center; gap: 10px; justify-content: flex-end;
  color: var(--ink-3); font-size: 13px;
}
.noti-title { font-weight: 600; color: var(--ink-1); font-size: 14px; margin-bottom: 4px; }
.noti-title.urgent { color: #D1435B; }
.noti-title.warning { color: #B87514; }
.noti-body { font-size: 12.5px; color: var(--ink-2); line-height: 1.6; }
.noti-time { font-size: 11.5px; color: var(--ink-3); margin-top: 6px; font-variant-numeric: tabular-nums; }

/* ============ 移动端导航 ============ */
.mobile-header, .mobile-tabs { display: none; }
.mobile-header {
  align-items: center; gap: 10px; padding: env(safe-area-inset-top, 0px) max(12px, env(safe-area-inset-right)) 0 max(12px, env(safe-area-inset-left));
  min-height: calc(52px + env(safe-area-inset-top, 0px));
  background: var(--white); border-bottom: 1px solid var(--line-1);
  color: var(--ink-1); font-size: 15px; font-weight: 700;
}
.mobile-bell {
  margin-left: auto; display: grid; place-items: center;
  width: 44px; min-height: 44px; color: var(--ink-1); background: none; border: 0;
}
.mobile-tabs {
  background: var(--white); border-top: 1px solid var(--line-1);
  padding: 3px max(6px, env(safe-area-inset-right)) calc(3px + env(safe-area-inset-bottom)) max(6px, env(safe-area-inset-left));
}
.mtab {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 3px;
  min-height: 48px; min-width: 0; flex: 1; padding: 4px;
  font: inherit; font-size: 11px; color: var(--ink-2); white-space: nowrap;
  background: none; border: 0; border-radius: var(--r-sm); cursor: pointer;
}
.mtab.active { color: var(--brand); font-weight: 600; background: var(--brand-6); }
.mobile-more-options { display: grid; gap: 8px; padding-bottom: env(safe-area-inset-bottom, 0px); }
.mobile-more-options button {
  display: flex; align-items: center; gap: 10px; min-height: 48px; padding: 8px 12px;
  text-align: left; font: inherit; color: var(--ink-1); background: var(--white);
  border: 1px solid var(--line-1); border-radius: var(--r-sm);
}

/* ============ 新账号三步引导 ============ */
.first-run {
  display: flex; align-items: center; flex-wrap: wrap; gap: 12px 16px;
  margin-bottom: 14px; padding: 14px 16px;
  background: var(--white);
  border: 1px solid var(--line-1);
  border-left: 3px solid var(--brand);
  border-radius: var(--r-md);
  box-shadow: var(--sh-card);
}
.fr-text { flex: 1 1 220px; }
.fr-title { font-weight: 700; color: var(--ink-1); font-size: 14.5px; }
.fr-sub { font-size: 12.5px; color: var(--ink-3); margin-top: 3px; }
.fr-steps { display: flex; flex-wrap: wrap; gap: 8px; }
.fr-step {
  display: flex; align-items: center; gap: 9px; text-align: left;
  padding: 7px 12px; border-radius: var(--r-sm); cursor: pointer;
  border: 1px solid var(--line-1); background: var(--white);
  color: var(--ink-1); font-size: 13px; font-family: inherit;
  transition: border-color 0.15s, background-color 0.15s;
}
.fr-step b { display: block; font-weight: 600; color: var(--ink-1); }
.fr-step small { display: block; font-size: 11.5px; font-weight: 400; color: var(--ink-3); margin-top: 1px; }
.fr-num {
  width: 18px; flex-shrink: 0;
  color: var(--brand);
  font-size: 13px; font-weight: 700; font-variant-numeric: tabular-nums;
}
.fr-step:hover { border-color: var(--brand-3); background: var(--brand-7); }
.fr-close {
  border: none; background: transparent; cursor: pointer;
  color: var(--ink-3); font-size: 12.5px; font-family: inherit; padding: 4px 6px;
}
.fr-close:hover { color: var(--ink-1); }

@media (max-width: 900px) {
  .sidebar { display: none; }
  .layout { flex-direction: column; height: 100%; height: 100dvh; }
  .mobile-header, .mobile-tabs { display: flex; flex-shrink: 0; }
  .main { min-height: 0; padding: 10px max(10px, env(safe-area-inset-right)) 0 max(10px, env(safe-area-inset-left)); }
  .first-run { padding: 10px 12px; gap: 6px; }
  .fr-steps { flex: 1 1 100%; }
  .fr-step { flex: 1 1 108px; min-height: 44px; padding: 6px; }
}
@media (max-width: 900px) and (max-height: 500px) {
  .layout:has(textarea.chat-input:focus) .mobile-tabs { display: none; }
}
</style>
