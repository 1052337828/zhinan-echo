<script setup lang="ts">
/**
 * 日历订阅面板：一条只属于当前用户的 .ics 链接，加到手机 / 电脑日历后任务自动同步。
 * 弹窗（CalendarSubscribeDialog）和设置页的「日历订阅」标签共用这块内容。
 */
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api } from '../api'
import { copyText } from './viewUtils'
import { isDesktopApp } from '../utils/desktop'
import '../views/features.css'

const isDesktop = isDesktopApp()

const enabled = ref(false)
const url = ref('')
const loading = ref(true)
const unavailable = ref('')      // 接口不可用（例如这项功能还没部署）时，显示后端给的原因

/** 订阅链接和页面同源：地址用当前页面的域名 + 接口给的路径（经过代理时后端拼出来的域名手机访问不到） */
function feedUrlOf(d: any): string {
  let path = ''
  try {
    path = d?.url ? new URL(d.url, location.origin).pathname
      : d?.absolute_url ? new URL(d.absolute_url).pathname : ''
  } catch { path = '' }
  return path ? `${location.origin}${path}` : ''
}

/** 向服务器要当前的订阅链接；还没有的话会生成一条 */
async function load() {
  loading.value = true
  unavailable.value = ''
  try {
    const d = await api.calendarSubscribe()
    enabled.value = d?.enabled !== false
    url.value = enabled.value ? feedUrlOf(d) : ''
    if (enabled.value && !url.value) unavailable.value = '服务器没有返回订阅链接'
  } catch (e: any) {
    enabled.value = false
    url.value = ''
    unavailable.value = e?.message || '日历订阅暂时不可用'
  } finally { loading.value = false }
}

async function toggle() {
  if (enabled.value) {
    // 关闭：让链接立即作废
    loading.value = true
    try {
      await api.calendarUnsubscribe()
      enabled.value = false
      url.value = ''
      ElMessage.success('已关闭日历订阅，原来的链接立即失效')
    } catch { /* api 层已提示 */ } finally { loading.value = false }
  } else {
    await load()
    if (enabled.value) ElMessage.success('订阅链接已生成')
  }
}

const urlEl = ref<HTMLElement | null>(null)
/** 点一下链接就整段选中，方便手动复制 */
function selectAllUrl() {
  const sel = window.getSelection()
  if (!sel || !urlEl.value) return
  const range = document.createRange()
  range.selectNodeContents(urlEl.value)
  sel.removeAllRanges()
  sel.addRange(range)
}

async function copy() {
  const ok = await copyText(url.value)
  if (ok) ElMessage.success('订阅链接已复制')
  else ElMessage.warning('复制失败，请手动选中链接复制')
}

async function exportIcs() {
  try {
    await api.exportFile('/api/export/ddl.ics', 'zhinan-echo-ddl.ics')
    ElMessage.success('日历文件已导出，可在日历 App 里选择「导入 .ics 文件」')
  } catch { /* api 层已提示 */ }
}

onMounted(load)
</script>

<template>
  <div class="cal fx-scope" v-loading="loading">
    <div class="cal-head">
      <div class="cal-head-text">
        <div class="cal-title">日历订阅</div>
        <div class="fx-hint">
          {{ isDesktop
            ? '得到一条只属于本机的订阅链接：只在桌面程序打开、且日历访问的端口与桌面程序一致时可拉取；手机请使用 .ics 文件导入。'
            : '得到一条只属于你的链接，加到手机 / 电脑日历后，DDL、考试和复习任务会自动同步。' }}
        </div>
      </div>
      <el-switch :model-value="enabled" :disabled="!!unavailable" :loading="loading"
                 aria-label="日历订阅开关" @change="toggle" />
    </div>

    <!-- 接口不可用：退回到导出文件 -->
    <div v-if="unavailable" class="cal-body">
      <p class="cal-note">日历订阅暂时不可用：{{ unavailable }}</p>
      <div class="cal-fallback">
        <span>仍然可以把日历文件导出来，手动导入一次：</span>
        <el-button text type="primary" @click="exportIcs">下载 .ics 文件</el-button>
      </div>
    </div>

    <!-- 已开启 -->
    <div v-else-if="enabled" class="cal-body">
      <p class="cal-note">
        {{ isDesktop
          ? '订阅链接只在本机桌面程序打开时可用，请勿公开分享；关闭开关会让它立即失效。'
          : '任何人拿到这条链接都能看到你的任务标题和截止时间，请勿公开分享；关闭开关会让它立即失效。' }}
      </p>
      <div class="cal-url">
        <code ref="urlEl" class="cal-url-text" title="点击全选，方便复制" @click="selectAllUrl">{{ url }}</code>
        <el-button type="primary" class="cal-copy" @click="copy">
          <el-icon><CopyDocument /></el-icon><span>复制链接</span>
        </el-button>
      </div>
      <div v-if="isDesktop" class="cal-how">
        <div class="cal-how-title">怎么加到本机日历？</div>
        <ol class="cal-steps">
          <li><b>本机日历</b><span>在电脑的日历 App 里添加订阅日历，粘贴上面的链接。只有桌面程序保持打开、且日历访问的端口与桌面程序一致时，才能拉取到最新安排。</span></li>
          <li><b>手机 / 平板</b><span>手机无法直接访问本机订阅，请使用 .ics 文件导入日历。</span></li>
        </ol>
        <p class="fx-hint cal-foot">
          本机订阅只在桌面程序打开且端口一致时可拉取；手机等其它设备请直接
          <a class="cal-link" role="button" tabindex="0" @click="exportIcs" @keydown.enter="exportIcs">下载 .ics 文件</a>。
        </p>
      </div>
      <div v-else class="cal-how">
        <div class="cal-how-title">怎么加到日历？</div>
        <ol class="cal-steps">
          <li><b>iPhone / iPad</b><span>设置 → 日历 → 账户 → 添加账户 → 其他 → 添加订阅的日历 → 粘贴链接</span></li>
          <li><b>Android（Google 日历）</b><span>浏览器打开 Google 日历网页版 → 左侧「其他日历」旁的 ＋ → 通过网址添加 → 粘贴链接，手机 App 会自动同步</span></li>
          <li><b>Outlook</b><span>Outlook 网页版 → 左侧「添加日历」→ 从网络订阅 → 粘贴链接</span></li>
        </ol>
        <p class="fx-hint cal-foot">
          日历 App 会定期自动拉取最新安排。手机要能访问这台设备（同一局域网，或已部署到公网）。
          只想导入一次的话，也可以直接
          <a class="cal-link" role="button" tabindex="0" @click="exportIcs" @keydown.enter="exportIcs">下载 .ics 文件</a>。
        </p>
      </div>
    </div>

    <!-- 未开启 -->
    <div v-else class="cal-body">
      <p class="cal-off">日历订阅已关闭。打开右上角的开关，会生成一条新的订阅链接。</p>
      <div class="cal-fallback">
        <span>或者只导入一次：</span>
        <el-button text type="primary" @click="exportIcs">下载 .ics 文件</el-button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.cal { min-height: 120px; }
.cal-head {
  display: flex; align-items: flex-start; justify-content: space-between; gap: 16px;
}
.cal-head-text { min-width: 0; }
.cal-title { font-size: 15px; font-weight: 700; color: var(--ink-1); margin-bottom: 4px; }

/* 内容不再套一层带底色的小盒子，用细线分节 */
.cal-body { margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--fx-line); }
.cal-note {
  margin: 0 0 12px; font-size: 12.5px; line-height: 1.7;
  color: var(--fx-warning-ink);
}
.cal-off { margin: 0 0 10px; font-size: 13px; line-height: 1.7; color: var(--ink-2); }
.cal-url { display: flex; align-items: stretch; gap: 8px; flex-wrap: wrap; }
.cal-url-text {
  flex: 1 1 260px; min-width: 0; margin: 0;
  padding: 9px 12px; border-radius: var(--r-sm);
  background: var(--fx-surface); border: 1px solid var(--line-1);
  color: var(--brand); font-size: 12.5px; line-height: 1.6;
  word-break: break-all; user-select: all; cursor: copy;
}
.cal-copy { flex-shrink: 0; }
.cal-copy :deep(span) { margin-left: 4px; }
.cal-fallback { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; color: var(--ink-2); }
.cal-fallback :deep(.el-button.is-text) { padding: 2px 4px; font-size: 13px; }
.cal-how { margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--fx-line); }
.cal-how-title { font-size: 13px; font-weight: 600; color: var(--ink-1); margin-bottom: 2px; }
.cal-steps { margin: 0; padding: 0; list-style: none; }
.cal-steps li {
  display: grid; grid-template-columns: 150px minmax(0, 1fr); gap: 4px 14px;
  padding: 9px 0; font-size: 13px; line-height: 1.7; color: var(--ink-2);
}
.cal-steps li + li { border-top: 1px solid var(--line-1); }
.cal-steps b { font-size: 12.5px; font-weight: 600; color: var(--ink-1); }
.cal-foot { margin: 10px 0 0; }
.cal-link { color: var(--brand); cursor: pointer; font-weight: 600; text-decoration: underline; }

@media (max-width: 560px) {
  .cal-steps li { grid-template-columns: 1fr; gap: 1px; }
}
</style>