<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, clearToken } from '../api'
import CalendarSubscribePanel from './CalendarSubscribePanel.vue'
import { broadcast, onNavigate, takeNavigation } from './echoBus'
import { copyText } from './viewUtils'
import { isDesktopApp } from '../utils/desktop'

const emit = defineEmits<{ (e: 'logout'): void }>()

const active = ref('appearance')
const loading = ref(false)
const saving = ref(false)

// 设置表单
const form = ref({
  theme: 'echo',
  notify_ddl: true,
  notify_review: true,
  email_enabled: false,
  webhook_url: '',
  webhook_url_set: false,
  webhook_url_hint: '',
  llm_api_base: '',
  llm_api_key: '',
  llm_model: '',
  llm_api_key_set: false,
  llm_api_key_hint: '',
})
const testing = ref(false)
const testingWebhook = ref(false)
const busy = ref(false)
const isDemo = ref(false)
const demoUsername = ref('')
const resettingDemo = ref(false)
const isDesktop = isDesktopApp()
const serverOrigin = typeof window !== 'undefined' ? window.location.origin : ''

// 多服务商模型配置（类似 ZCode / DeepSeek harness：多配置档 + 拉取模型 + 一键切换）
type ProviderItem = {
  id: string
  name: string
  api_base: string
  host?: string
  api_key_set: boolean
  api_key_hint: string
  models: string[]
  vision_model: string
}
type ProviderPreset = {
  key: string
  name: string
  api_base: string
  models: string[]
  vision_model: string
  hint: string
}
const provState = ref<{
  providers: ProviderItem[]
  active_provider_id: string
  active_model: string
  effective_model: string
  active_label: string
  active_vision_model: string
  system_llm: { enabled: boolean; model: string; fast_model: string; models: string[]; vision_model: string }
  presets: ProviderPreset[]
}>({
  providers: [],
  active_provider_id: '',
  active_model: '',
  effective_model: '',
  active_label: '加载中…',
  active_vision_model: '',
  system_llm: { enabled: false, model: '', fast_model: '', models: [], vision_model: '' },
  presets: [],
})
const provDialog = ref(false)
const provSaving = ref(false)
const fetchingModels = ref(false)
const testingPid = ref('')
const fetchedModels = ref<string[]>([])
const modelInput = ref('')
const provForm = ref({
  id: '',
  name: '',
  api_base: '',
  api_key: '',
  api_key_set: false,
  api_key_hint: '',
  models: [] as string[],
  vision_model: '',
  activate: true,
})

async function loadProviders() {
  try {
    const d = await api.providers()
    if (d) provState.value = d
  } catch { /* ignore */ }
}

function openNewProvider(preset?: ProviderPreset) {
  fetchedModels.value = []
  modelInput.value = ''
  provForm.value = {
    id: '',
    name: preset?.name || '',
    api_base: preset?.api_base || '',
    api_key: '',
    api_key_set: false,
    api_key_hint: '',
    models: preset ? [...preset.models] : [],
    vision_model: preset?.vision_model || '',
    activate: true,
  }
  provDialog.value = true
}

function openEditProvider(p: ProviderItem) {
  fetchedModels.value = []
  modelInput.value = ''
  provForm.value = {
    id: p.id,
    name: p.name,
    api_base: p.api_base,
    api_key: '',
    api_key_set: p.api_key_set,
    api_key_hint: p.api_key_hint,
    models: [...p.models],
    vision_model: p.vision_model || '',
    activate: provState.value.active_provider_id === p.id,
  }
  provDialog.value = true
}

function addModelTags() {
  const parts = modelInput.value.split(/[,，\s]+/).map(s => s.trim()).filter(Boolean)
  for (const m of parts) {
    if (!provForm.value.models.includes(m) && provForm.value.models.length < 40) {
      provForm.value.models.push(m)
    }
  }
  modelInput.value = ''
}

function removeModelTag(m: string) {
  provForm.value.models = provForm.value.models.filter(x => x !== m)
}

function toggleFetchedModel(m: string) {
  if (provForm.value.models.includes(m)) removeModelTag(m)
  else if (provForm.value.models.length < 40) provForm.value.models.push(m)
}

async function fetchModels() {
  if (!provForm.value.api_base.trim()) {
    ElMessage.warning('请先填写以 https:// 开头的 API Base URL')
    return
  }
  if (!provForm.value.api_key.trim() && !provForm.value.api_key_set) {
    ElMessage.warning('请先填写 API Key')
    return
  }
  fetchingModels.value = true
  try {
    const r = await api.fetchProviderModels({
      provider_id: provForm.value.id,
      api_base: provForm.value.api_base.trim(),
      api_key: provForm.value.api_key.trim(),
    })
    if (r.ok && Array.isArray(r.models)) {
      fetchedModels.value = r.models
      if (!provForm.value.models.length) provForm.value.models = r.models.slice(0, 5)
      ElMessage.success(r.message || `已拉取 ${r.models.length} 个模型`)
    } else {
      ElMessage.warning(r.message || '拉取模型列表失败，可直接手动填写')
    }
  } catch { /* api 层已提示 */ } finally {
    fetchingModels.value = false
  }
}

async function testProviderDraft() {
  if (modelInput.value.trim()) addModelTags()
  testing.value = true
  try {
    const r = await api.testLlm({
      provider_id: provForm.value.id,
      llm_api_base: provForm.value.api_base.trim(),
      llm_api_key: provForm.value.api_key.trim(),
      llm_model: provForm.value.models[0] || '',
    })
    if (r.ok) ElMessage.success(`连接成功：${r.model || ''}（${r.latency_ms} ms）`)
    else ElMessage.warning(r.message || '连接失败')
  } catch { /* api 层已提示 */ } finally {
    testing.value = false
  }
}

async function testSavedProvider(p: ProviderItem) {
  testingPid.value = p.id
  try {
    const r = await api.testLlm({ provider_id: p.id, llm_model: p.models[0] || '' })
    if (r.ok) ElMessage.success(`「${p.name}」连接成功（${r.model}，${r.latency_ms} ms）`)
    else ElMessage.warning(r.message || '连接失败')
  } catch { /* api 层已提示 */ } finally {
    testingPid.value = ''
  }
}

async function saveProvider() {
  if (modelInput.value.trim()) addModelTags()
  if (!provForm.value.name.trim()) return ElMessage.warning('请填写服务商名称')
  if (!provForm.value.api_base.trim()) return ElMessage.warning('请填写 API Base URL')
  if (!provForm.value.api_key.trim() && !provForm.value.api_key_set) return ElMessage.warning('请填写 API Key')
  if (!provForm.value.models.length) return ElMessage.warning('请至少添加或拉取 1 个模型名')
  provSaving.value = true
  try {
    const d = await api.saveProvider({
      id: provForm.value.id,
      name: provForm.value.name.trim(),
      api_base: provForm.value.api_base.trim(),
      api_key: provForm.value.api_key.trim(),
      models: provForm.value.models,
      vision_model: provForm.value.vision_model.trim(),
      activate: provForm.value.activate,
    })
    provState.value = d
    provDialog.value = false
    ElMessage.success(provForm.value.activate ? `已保存并切换至「${d.active_label}」` : '服务商配置已保存')
    broadcast('settings', 'SettingsView')
  } catch { /* api 层已提示 */ } finally {
    provSaving.value = false
  }
}

async function activateModel(providerId: string, model: string) {
  try {
    const d = await api.activateProvider(providerId, model)
    provState.value = d
    ElMessage.success(`已切换至「${d.active_label}」`)
    broadcast('settings', 'SettingsView')
  } catch { /* api 层已提示 */ }
}

async function removeProvider(p: ProviderItem) {
  try {
    await ElMessageBox.confirm(`确定删除服务商「${p.name}」？若正在使用，将自动切回系统默认。`, '删除配置档', { type: 'warning' })
  } catch { return }
  try {
    const d = await api.deleteProvider(p.id)
    provState.value = d
    ElMessage.success('已删除')
    broadcast('settings', 'SettingsView')
  } catch { /* api 层已提示 */ }
}

// 密码表单
const pwForm = ref({ old_password: '', new_password: '', confirm: '' })
const pwLoading = ref(false)

const themes = [
  { key: 'echo', label: '二月兰', desc: '学府淡紫', sidebar: '#1F182D', canvas: '#F7F6FA', accent: '#6B469B' },
  { key: 'light', label: '纯净白', desc: '极简灰白', sidebar: '#FFFFFF', canvas: '#F6F7F9', accent: '#272D38' },
  { key: 'dark', label: '深邃黑', desc: '低噪暗色', sidebar: '#13101C', canvas: '#0E0C15', accent: '#B794E6' },
  { key: 'summer', label: '暖阳杏', desc: '温润米纸', sidebar: '#2B1D16', canvas: '#FAF7F2', accent: '#C85D2B' },
  { key: 'winter', label: '雪霁蓝', desc: '清朗冰灰', sidebar: '#162634', canvas: '#F4F7FA', accent: '#2B6B94' },
]

// 立即应用主题（点击皮肤卡片后自动持久化，无需再点保存）
function applyTheme() {
  document.body.setAttribute('data-theme', form.value.theme)
}
watch(() => form.value.theme, applyTheme)

async function selectTheme(key: string, label: string) {
  if (form.value.theme === key) return
  const prev = form.value.theme
  form.value.theme = key
  applyTheme()
  try {
    const res = await api.updateUserSettings({ theme: key })
    Object.assign(form.value, res?.settings || res || {})
    ElMessage.success(`已切换为「${label}」主题并自动保存`)
    broadcast('settings', 'SettingsView')
  } catch {
    form.value.theme = prev
    applyTheme()
  }
}

onMounted(async () => {
  try {
    const [s, , prof] = await Promise.all([
      api.userSettings(),
      loadProviders(),
      api.profile().catch(() => null),
    ])
    Object.assign(form.value, s)
    applyTheme()
    if (prof) {
      isDemo.value = !!prof.is_demo
      demoUsername.value = prof.username || ''
    }
  } catch { /* ignore */ }
})

async function save() {
  saving.value = true
  try {
    // API key：若已设置且输入框为空，不覆盖；若输入了新值则更新
    // 留空的项不提交：后端对留空的 Key 理解为「保持不变」
    const payload: any = {
      theme: form.value.theme,
      notify_ddl: form.value.notify_ddl,
      notify_review: form.value.notify_review,
    }
    if (form.value.webhook_url.trim()) payload.webhook_url = form.value.webhook_url.trim()
    if (form.value.llm_api_base.trim()) payload.llm_api_base = form.value.llm_api_base.trim()
    if (form.value.llm_model.trim()) payload.llm_model = form.value.llm_model.trim()
    if (form.value.llm_api_key.trim()) payload.llm_api_key = form.value.llm_api_key.trim()
    const res = await api.updateUserSettings(payload)
    Object.assign(form.value, res?.settings || res || {})
    form.value.llm_api_key = ''
    form.value.webhook_url = ''
    ElMessage.success('设置已保存')
    broadcast('settings', 'SettingsView')        // 让侧栏的「模式」标签等跟着刷新
  } catch { /* api 层已提示 */ } finally {
    saving.value = false
  }
}

/** 试发一条测试提醒到手机 / 群机器人 Webhook */
async function testWebhook() {
  testingWebhook.value = true
  try {
    const r = await api.testWebhook(form.value.webhook_url.trim())
    if (r.ok) ElMessage.success(`${r.message || '推送测试成功'}（${r.latency_ms} ms）`)
    else ElMessage.warning(r.message || '推送测试失败')
  } catch { /* api 层已提示 */ } finally {
    testingWebhook.value = false
  }
}

async function clearWebhook() {
  try {
    await ElMessageBox.confirm('清除已保存的 Webhook 推送地址？之后仅保留站内与邮件提醒。', '清除推送地址', { type: 'warning' })
  } catch { return }
  try {
    const res = await api.updateUserSettings({ clear_webhook: true })
    Object.assign(form.value, res?.settings || res || {})
    form.value.webhook_url = ''
    ElMessage.success('已清除推送地址')
  } catch { /* api 层已提示 */ }
}

/** 用当前填写的（或已保存的）配置试发一次请求 */
async function testLlm() {
  testing.value = true
  try {
    const body: any = {}
    if (form.value.llm_api_base.trim()) body.llm_api_base = form.value.llm_api_base.trim()
    if (form.value.llm_model.trim()) body.llm_model = form.value.llm_model.trim()
    if (form.value.llm_api_key.trim()) body.llm_api_key = form.value.llm_api_key.trim()
    const r = await api.testLlm(body)
    if (r.ok) ElMessage.success(`连接成功：${r.model || ''}，耗时 ${r.latency_ms} 毫秒`)
    else ElMessage.warning(r.message || '连接失败')
  } catch { /* api 层已提示 */ } finally {
    testing.value = false
  }
}

async function clearKey() {
  try {
    await ElMessageBox.confirm('清除已保存的自定义 Key，之后使用系统默认配置？', '清除 Key', { type: 'warning' })
  } catch { return }
  try {
    // 地址一并恢复为默认：否则「自定义地址 + 没有 Key」会被后端拒绝（那等于让系统的 Key 发往自定义地址）
    const res = await api.updateUserSettings({ clear_llm_key: true, llm_api_base: '' })
    Object.assign(form.value, res?.settings || res || {})
    form.value.llm_api_key = ''
    ElMessage.success('已清除')
    broadcast('settings', 'SettingsView')
  } catch { /* api 层已提示 */ }
}

// ── 数据与隐私：数据由用户自己做主 ──
async function copyServerOrigin() {
  if (!serverOrigin) return
  const ok = await copyText(serverOrigin)
  if (ok) ElMessage.success('已复制当前服务地址，可直接粘贴到 Chrome 扩展设置中')
}

function downloadExtensionZip() {
  const a = document.createElement('a')
  a.href = '/downloads/zhinan-echo-extension.zip'
  a.download = 'zhinan-echo-extension.zip'
  document.body.appendChild(a)
  a.click()
  a.remove()
  ElMessage.success('正在下载扩展压缩包，解压后即可加载到 Chrome / Edge')
}

async function resetDemoData() {
  try {
    await ElMessageBox.confirm(
      `将演示账号「${demoUsername.value}」下的全部资料、课程、DDL、复习计划与对话恢复为初始全学期演示数据？当前临时的修改会被清空。`,
      '恢复演示初始数据',
      { type: 'warning', confirmButtonText: '恢复初始数据', cancelButtonText: '取消' },
    )
  } catch { return }
  resettingDemo.value = true
  try {
    const res = await api.resetDemo()
    const s = res?.summary
    const detail = s ? `（${s.courses} 门课、${s.files} 份资料、${s.ddls} 条 DDL、${s.exams} 份复习计划）` : ''
    ElMessage.success(`已恢复演示初始数据${detail}，即将刷新工作台`)
    broadcast('all', 'SettingsView')
    setTimeout(() => location.reload(), 700)
  } catch { /* api 层已提示 */ } finally {
    resettingDemo.value = false
  }
}

async function exportBackup() {
  busy.value = true
  try { await api.exportBackup(); ElMessage.success('已导出全部数据') } catch { /* 已提示 */ } finally { busy.value = false }
}
async function clearChats() {
  try {
    await ElMessageBox.confirm('清空全部对话记录？智能体对这些对话的记忆也会一起清除。DDL、资料、复习计划不受影响。',
                               '清空对话记录', { type: 'warning', confirmButtonText: '清空' })
  } catch { return }
  busy.value = true
  try { await api.deleteChatHistory(); ElMessage.success('对话记录已清空') } catch { /* 已提示 */ } finally { busy.value = false }
}
async function deleteAccount() {
  let pwd = ''
  try {
    const r = await ElMessageBox.prompt(
      '注销后，这个账号下的课程、资料、DDL、复习计划、对话记录会被全部删除，且无法恢复。请输入登录密码以确认：',
      '注销账号并删除全部数据',
      { type: 'warning', confirmButtonText: '永久删除', cancelButtonText: '取消', inputType: 'password' })
    pwd = r.value || ''
  } catch { return }
  if (!pwd) return
  busy.value = true
  try {
    await api.deleteAccount(pwd)
    clearToken()
    localStorage.removeItem('echo_first_run_done')
    ElMessage.success('账号与数据已删除')
    setTimeout(() => location.reload(), 600)
  } catch { /* 已提示 */ } finally { busy.value = false }
}
async function changePassword() {
  if (!pwForm.value.old_password || !pwForm.value.new_password) {
    ElMessage.warning('请填写原密码和新密码')
    return
  }
  if (pwForm.value.new_password !== pwForm.value.confirm) {
    ElMessage.error('两次输入的新密码不一致')
    return
  }
  if (pwForm.value.new_password.length < 8) {
    ElMessage.warning('新密码至少 8 位')
    return
  }
  pwLoading.value = true
  try {
    await api.changePassword(pwForm.value.old_password, pwForm.value.new_password)
    ElMessage.success('密码修改成功')
    pwForm.value = { old_password: '', new_password: '', confirm: '' }
  } finally {
    pwLoading.value = false
  }
}

const tabs = [
  { key: 'appearance', label: '外观', icon: 'Brush' },
  { key: 'notify', label: '通知', icon: 'Bell' },
  { key: 'calendar', label: '日历订阅', icon: 'Calendar' },
  { key: 'ecosystem', label: '多端工具', icon: 'Monitor' },
  { key: 'ai', label: '模型', icon: 'Cpu' },
  { key: 'privacy', label: '数据与隐私', icon: 'Lock' },
  { key: 'security', label: '密码', icon: 'Key' },
]
// 别的页面跳过来时可以指定打开哪个标签（例如「数据与隐私」入口）
const wanted = takeNavigation('settings')
if (wanted?.tab && tabs.some(t => t.key === wanted.tab)) active.value = wanted.tab
onNavigate('settings', (nav) => {
  if (nav.tab && tabs.some(t => t.key === nav.tab)) active.value = nav.tab
})
</script>

<template>
  <div class="settings-page">
    <div class="settings-header">
      <h2>系统设置</h2>
      <p>个性化你的知南·Echo 体验</p>
    </div>

    <div class="settings-body">
      <!-- 左侧 Tab -->
      <nav class="settings-tabs">
        <div
          v-for="t in tabs"
          :key="t.key"
          class="stab"
          :class="{ active: active === t.key }"
          @click="active = t.key"
        >
          <el-icon :size="16"><component :is="t.icon" /></el-icon>
          <span>{{ t.label }}</span>
        </div>
      </nav>

      <!-- 右侧内容 -->
      <div class="settings-content">
        <!-- 外观 -->
        <div v-if="active === 'appearance'" class="panel">
          <div class="section">
            <div class="sec-title">皮肤主题</div>
            <p class="sec-desc">点击卡片即刻切换并自动保存，刷新后保持生效。</p>
            <div class="theme-grid">
              <button
                v-for="th in themes"
                :key="th.key"
                type="button"
                class="theme-card"
                :class="{ active: form.theme === th.key }"
                :aria-pressed="form.theme === th.key"
                @click="selectTheme(th.key, th.label)"
              >
                <span class="theme-preview" :style="{ background: th.canvas }">
                  <span class="tp-side" :style="{ background: th.sidebar }"></span>
                  <span class="tp-body">
                    <span class="tp-bar" :style="{ background: th.accent }"></span>
                    <span class="tp-line"></span>
                    <span class="tp-line short"></span>
                  </span>
                </span>
                <span class="theme-label">
                  <span>{{ th.label }}</span>
                  <el-icon v-if="form.theme === th.key" class="theme-check" :size="13"><Check /></el-icon>
                </span>
                <span class="theme-desc">{{ th.desc }}</span>
              </button>
            </div>
          </div>
        </div>

        <!-- 日历订阅：一条只属于你的链接，加到手机日历后任务自动同步 -->
        <CalendarSubscribePanel v-if="active === 'calendar'" />

        <!-- 多端工具中心 -->
        <div v-if="active === 'ecosystem'" class="panel">
          <div class="section">
            <div class="sec-title">Chrome 划词采集扩展</div>
            <p class="sec-desc">
              在教务处、学习通、微信网页版等任意网页选中课程通知文字，右键点击「用知南·Echo 提取 DDL」，可直接在弹窗中编辑并一键写入看板，无需切回主站。
            </p>
            <div class="eco-actions eco-dl-row">
              <el-button type="primary" @click="downloadExtensionZip">
                <el-icon><Download /></el-icon><span class="btn-text">下载扩展压缩包 (.zip)</span>
              </el-button>
            </div>
            <div class="eco-url-row">
              <span class="eco-url-label">当前服务地址</span>
              <code class="eco-code">{{ serverOrigin }}</code>
              <el-button size="small" @click="copyServerOrigin">复制地址</el-button>
            </div>
            <ol class="eco-steps">
              <li>点击上方「下载扩展压缩包 (.zip)」并解压，得到 <code>zhinan-echo-extension</code> 文件夹。</li>
              <li>在 Chrome / Edge 地址栏打开 <code>chrome://extensions</code>，开启右上角「开发者模式」。</li>
              <li>点击「加载已解压的扩展程序」，选择解压后的 <code>zhinan-echo-extension</code> 文件夹。</li>
              <li>点击浏览器右上角扩展图标，填入上方服务地址并登录，即可在任意网页右键划词采集 DDL。</li>
            </ol>
          </div>

          <div class="section">
            <div class="sec-title">
              Windows 离线桌面版
              <span class="eco-badge">{{ isDesktop ? '当前运行于桌面端' : '支持完全本地离线运行' }}</span>
            </div>
            <p class="sec-desc">
              面向 Windows 10/11（x64）提供免安装便携版（Portable.zip）与安装向导（Setup.exe），内置本地 Python 后端与 SQLite 数据库，断网也可离线查阅课件、管理 DDL 与复习计划。
            </p>
            <div class="eco-meta-list">
              <div class="eco-meta-item">
                <b>本地数据安全</b>
                <span>课件原件、向量索引与任务全部保存在本机目录，支持随用随导备份。</span>
              </div>
              <div class="eco-meta-item">
                <b>项目内构建产物</b>
                <span>位于 <code>dist/windows/</code>（绿色免安装版与安装程序双交付）。</span>
              </div>
            </div>
          </div>

          <div class="section">
            <div class="sec-title">手机日历与即时消息联动</div>
            <p class="sec-desc">
              无需单独安装手机 App：通过标准 .ics 订阅即可在 iOS / Android / Outlook / 华为日历中自动同步 DDL 与复习排期，也可绑定飞书、钉钉、企业微信群机器人接收临期提醒。
            </p>
            <div class="eco-actions">
              <el-button type="primary" @click="active = 'calendar'">配置日历订阅 (.ics)</el-button>
              <el-button @click="active = 'notify'">配置手机 / 群机器人推送</el-button>
            </div>
          </div>
        </div>

        <!-- 通知 -->
        <div v-if="active === 'notify'" class="panel">
          <div class="section">
            <div class="switch-row">
              <div class="switch-copy">
                <div class="sec-title">DDL 主动提醒</div>
                <p class="sec-desc">
                  在截止前 7 天 / 3 天 / 1 天 / 1 小时发站内提醒，已过期未完成也会提醒一次。
                  {{ form.email_enabled ? '服务器已启用邮件通知，在「个人资料」填写邮箱即可同步收信。' : '当前服务器未配置 SMTP 邮件服务，如需手机提醒请使用下方 Webhook 或「日历订阅」。' }}
                </p>
              </div>
              <el-switch v-model="form.notify_ddl" />
            </div>
          </div>
          <div class="section">
            <div class="switch-row">
              <div class="switch-copy">
                <div class="sec-title">每日复习提醒</div>
                <p class="sec-desc">每天上午 08:00 后提醒当天的待复习知识点（可与 DDL 提醒独立开关）。想把复习排期同步进手机日历，请使用「日历订阅」。</p>
              </div>
              <el-switch v-model="form.notify_review" />
            </div>
          </div>
          <div class="section">
            <div class="sec-title">手机 / 群机器人即时推送（Webhook）</div>
            <p class="sec-desc">
              支持飞书、钉钉、企业微信群机器人、Server酱或通用 JSON Webhook（须为 https:// 公网地址，服务器会自动拦截内网地址）。
              DDL 临期提醒会自动附带关联课件名称同步推送到手机。
            </p>
            <div class="form-row">
              <label>Webhook 地址</label>
              <el-input
                v-model="form.webhook_url"
                :placeholder="form.webhook_url_set ? `已保存 ${form.webhook_url_hint || ''}，留空则不修改` : 'https://open.feishu.cn/open-apis/bot/v2/hook/…'"
                type="password"
                show-password
                clearable
              />
              <div class="hint">
                <el-icon :size="13"><InfoFilled /></el-icon>
                <span>推送地址仅保存在服务器且自动脱敏，不会完整回显，也不会被包含在备份导出包中。</span>
              </div>
            </div>
            <div class="webhook-ops">
              <el-button :loading="testingWebhook" @click="testWebhook">发送测试提醒</el-button>
              <el-button v-if="form.webhook_url_set" text type="danger" size="small" @click="clearWebhook">清除已保存的推送地址</el-button>
            </div>
          </div>
        </div>
        <!-- 智能（多服务商模型管理，类似 ZCode / DeepSeek harness） -->
        <div v-if="active === 'ai'" class="panel">
          <!-- 当前生效通道 -->
          <div class="section active-llm-bar">
            <div class="active-llm-left">
              <div class="active-llm-kicker">当前生效模型</div>
              <div class="active-llm-name">
                <el-icon :size="16" class="llm-ico"><Cpu /></el-icon>
                <span>{{ provState.active_label }}</span>
              </div>
              <div v-if="provState.active_vision_model" class="active-llm-sub">
                <el-icon :size="13"><View /></el-icon>
                <span>截图识图模型：{{ provState.active_vision_model }}</span>
              </div>
              <div v-else class="active-llm-sub">
                对话页顶栏也可一键切换已配置的任意模型，无需切回设置页。
              </div>
            </div>
            <el-button type="primary" @click="openNewProvider()">
              <el-icon><Plus /></el-icon><span class="btn-text">添加自定义接口</span>
            </el-button>
          </div>

          <!-- 常用服务商一键预设 -->
          <div class="section">
            <div class="sec-title">快速添加常用服务商</div>
            <p class="sec-desc">点击服务商即可预填官方 API 地址与常用模型，支持同时保存多套 Key 并随时切换。</p>
            <div class="preset-grid">
              <button
                v-for="pre in provState.presets"
                :key="pre.key"
                type="button"
                class="preset-chip"
                :title="pre.hint"
                @click="openNewProvider(pre)"
              >
                <el-icon class="pre-plus" :size="13"><Plus /></el-icon>
                <span class="pre-body">
                  <span class="pre-name">{{ pre.name }}</span>
                  <span class="pre-hint">{{ pre.hint }}</span>
                </span>
              </button>
            </div>
          </div>

          <!-- 已配置的服务商列表 -->
          <div class="section">
            <div class="sec-title">已配置的模型通道</div>
            <p class="sec-desc">点击模型标签即可切换当前使用的模型。</p>

            <div class="prov-list">
              <!-- 1. 系统默认通道 -->
              <div class="prov-row">
                <div class="prov-head">
                  <div class="prov-title-row">
                    <span class="prov-name">系统默认通道</span>
                    <span v-if="!provState.active_provider_id" class="prov-live">
                      <el-icon :size="12"><Check /></el-icon>当前生效
                    </span>
                  </div>
                  <el-button
                    v-if="provState.active_provider_id"
                    size="small"
                    text
                    @click="activateModel('', '')"
                  >切回系统默认</el-button>
                </div>
                <div class="prov-sub">
                  {{ provState.system_llm.enabled ? '使用服务器默认模型服务（主模型不可用时自动降级备选模型或规则模式）' : '服务器未配置默认 Key，未启用自定义服务商时运行在本地规则模式' }}
                </div>
                <div v-if="provState.system_llm.models.length" class="model-chips">
                  <button
                    v-for="m in provState.system_llm.models"
                    :key="'sys-' + m"
                    type="button"
                    class="m-chip"
                    :class="{ on: !provState.active_provider_id && provState.effective_model === m }"
                    @click="activateModel('', m)"
                  >
                    <el-icon v-if="!provState.active_provider_id && provState.effective_model === m" :size="12"><Check /></el-icon>
                    <span>{{ m }}</span>
                  </button>
                </div>
              </div>

              <!-- 2. 用户自定义服务商 -->
              <div v-for="p in provState.providers" :key="p.id" class="prov-row">
                <div class="prov-head">
                  <div class="prov-title-row">
                    <span class="prov-name">{{ p.name }}</span>
                    <span v-if="provState.active_provider_id === p.id" class="prov-live">
                      <el-icon :size="12"><Check /></el-icon>当前生效
                    </span>
                  </div>
                  <div class="prov-ops">
                    <el-button size="small" text :loading="testingPid === p.id" @click="testSavedProvider(p)">测试</el-button>
                    <el-button size="small" text type="primary" @click="openEditProvider(p)">编辑</el-button>
                    <el-button size="small" text type="danger" @click="removeProvider(p)">删除</el-button>
                  </div>
                </div>
                <div class="prov-meta">
                  <span class="mono">{{ p.host || p.api_base }}</span>
                  <span class="prov-sep" aria-hidden="true">·</span>
                  <span class="prov-key"><el-icon :size="12"><Key /></el-icon>{{ p.api_key_hint }}</span>
                  <template v-if="p.vision_model">
                    <span class="prov-sep" aria-hidden="true">·</span>
                    <span>识图 {{ p.vision_model }}</span>
                  </template>
                </div>
                <div class="model-chips">
                  <button
                    v-for="m in p.models"
                    :key="p.id + '-' + m"
                    type="button"
                    class="m-chip"
                    :class="{ on: provState.active_provider_id === p.id && provState.effective_model === m }"
                    @click="activateModel(p.id, m)"
                  >
                    <el-icon v-if="provState.active_provider_id === p.id && provState.effective_model === m" :size="12"><Check /></el-icon>
                    <span>{{ m }}</span>
                  </button>
                </div>
              </div>
            </div>
          </div>

          <!-- 新增 / 编辑服务商弹窗 -->
          <el-dialog
            v-model="provDialog"
            :title="provForm.id ? '编辑模型服务商' : '添加模型服务商'"
            width="min(560px, 94vw)"
            align-center
            append-to-body
          >
            <div class="prov-form">
              <div class="form-row">
                <label>服务商名称 *</label>
                <el-input v-model="provForm.name" placeholder="例如：DeepSeek 官方 / 我的中转站" maxlength="40" />
              </div>
              <div class="form-row">
                <label>API Base URL（OpenAI 兼容，必须 https://）*</label>
                <el-input v-model="provForm.api_base" placeholder="https://api.deepseek.com/v1" clearable />
              </div>
              <div class="form-row">
                <label>API Key *</label>
                <el-input
                  v-model="provForm.api_key"
                  :placeholder="provForm.api_key_set ? `已保存 ${provForm.api_key_hint}，留空则不修改` : 'sk-…'"
                  type="password"
                  show-password
                  clearable
                />
                <div class="hint">
                  <el-icon :size="13"><InfoFilled /></el-icon>
                  <span>Key 仅加密隔离保存在服务器且永不明文回显，不会包含在数据导出备份中。</span>
                </div>
              </div>
              <div class="form-row">
                <div class="label-row">
                  <label>可用模型列表 *</label>
                  <el-button size="small" :loading="fetchingModels" @click="fetchModels">
                    <el-icon><Refresh /></el-icon><span class="btn-text">自动拉取 /models</span>
                  </el-button>
                </div>
                <div v-if="provForm.models.length" class="selected-models">
                  <span v-for="m in provForm.models" :key="m" class="model-token">
                    <span>{{ m }}</span>
                    <button
                      type="button"
                      class="token-remove"
                      :aria-label="`移除 ${m}`"
                      @click="removeModelTag(m)"
                    >
                      <el-icon :size="11"><Close /></el-icon>
                    </button>
                  </span>
                </div>
                <div class="add-model-row">
                  <el-input
                    v-model="modelInput"
                    placeholder="输入模型名按回车添加（支持逗号分隔批量输入）"
                    @keyup.enter="addModelTags"
                  />
                  <el-button @click="addModelTags">添加</el-button>
                </div>
                <div v-if="fetchedModels.length" class="fetched-box">
                  <div class="fetched-title">从接口拉取到的模型（点击勾选加入 / 移出）</div>
                  <div class="fetched-list">
                    <button
                      v-for="fm in fetchedModels.slice(0, 60)"
                      :key="fm"
                      type="button"
                      class="m-chip sm"
                      :class="{ on: provForm.models.includes(fm) }"
                      @click="toggleFetchedModel(fm)"
                    >
                      <el-icon v-if="provForm.models.includes(fm)" :size="11"><Check /></el-icon>
                      <span>{{ fm }}</span>
                    </button>
                  </div>
                </div>
              </div>
              <div class="form-row">
                <label>视觉识图模型（可选，用于群通知截图提取 DDL）</label>
                <el-input
                  v-model="provForm.vision_model"
                  placeholder="留空则用系统默认（例如：glm-4v-flash / qwen-vl-max / gpt-4o-mini）"
                  clearable
                />
              </div>
              <div class="form-row">
                <el-checkbox v-model="provForm.activate">保存后立即启用此服务商</el-checkbox>
              </div>
            </div>
            <template #footer>
              <div class="prov-dialog-footer">
                <el-button :loading="testing" @click="testProviderDraft">测试连接</el-button>
                <div style="flex:1" />
                <el-button text @click="provDialog = false">取消</el-button>
                <el-button type="primary" :loading="provSaving" @click="saveProvider">保存配置档</el-button>
              </div>
            </template>
          </el-dialog>
        </div>

        <!-- 安全 -->
        <div v-if="active === 'security'" class="panel">
          <div class="section">
            <div class="sec-title">修改密码</div>
            <p class="sec-desc">建议使用 8 位以上、不与其他网站重复的密码。</p>
            <div class="form-stack">
              <div class="form-row">
                <label>原密码</label>
                <el-input v-model="pwForm.old_password" type="password" show-password placeholder="请输入原密码" />
              </div>
              <div class="form-row">
                <label>新密码</label>
                <el-input v-model="pwForm.new_password" type="password" show-password placeholder="至少 8 位" />
              </div>
              <div class="form-row">
                <label>确认新密码</label>
                <el-input v-model="pwForm.confirm" type="password" show-password placeholder="再次输入新密码" />
              </div>
            </div>
            <el-button type="primary" :loading="pwLoading" @click="changePassword">
              确认修改
            </el-button>
          </div>
        </div>

        <!-- 数据与隐私 -->
        <div v-if="active === 'privacy'" class="panel">
          <div v-if="isDemo" class="section demo-reset-sec">
            <div class="sec-title">演示环境维护（{{ demoUsername }}）</div>
            <p class="sec-desc">
              答辩或试用过程中修改、删除了示例资料或 DDL？点击下方按钮即可一键将当前演示账号恢复为完整的初始全学期演示数据，不影响其他账号。
            </p>
            <el-button type="primary" plain :loading="resettingDemo" @click="resetDemoData">
              一键恢复演示初始数据
            </el-button>
          </div>
          <div class="section">
            <div class="sec-title">你的数据只属于你</div>
            <p class="sec-desc">
              所有数据按账号隔离保存，每个接口都会校验归属；注册只需要用户名和密码，不收集姓名、学号、手机号。
              使用模型时，发出去的只有对话内容、资料片段、文件名和章节标题，不含任何账号信息。
            </p>
          </div>
          <div class="section">
            <div class="sec-title">导出全部数据</div>
            <p class="sec-desc">下载一个压缩包：上传的资料原件 + DDL、复习计划、对话记录等数据（JSON）。不含密码和模型 Key。</p>
            <el-button type="primary" :loading="busy" @click="exportBackup">导出全部数据 (.zip)</el-button>
          </div>
          <div class="section">
            <div class="sec-title">清空对话记录</div>
            <p class="sec-desc">删除全部对话，以及智能体对这些对话的记忆。DDL、资料和复习计划不受影响。</p>
            <el-button :loading="busy" @click="clearChats">清空对话记录</el-button>
          </div>
          <div class="section">
            <div class="sec-title">注销账号</div>
            <p class="sec-desc">删除账号以及它的全部数据（课程、资料、DDL、复习计划、对话、提醒），无法恢复。</p>
            <el-button type="danger" plain :loading="busy" @click="deleteAccount">注销账号并删除全部数据</el-button>
          </div>
        </div>
        <!-- 移动端没有侧栏：在设置页里也能退出登录 -->
        <div class="mobile-account">
          <el-button text type="danger" @click="emit('logout')">退出登录</el-button>
        </div>
        <!-- 保存按钮（仅通知页需要手动保存表单，皮肤与模型均点击即自动保存） -->
        <div v-if="active === 'notify'" class="save-bar">
          <el-button type="primary" :loading="saving" @click="save">
            <el-icon><Check /></el-icon><span class="btn-text">保存设置</span>
          </el-button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.settings-page {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--white);
  border: 1px solid var(--line-1);
  border-radius: var(--r-lg);
  padding: 24px 28px 0;
  overflow: hidden;
}
.settings-header {
  padding-bottom: 16px;
  border-bottom: 1px solid var(--line-1);
}
.settings-header h2 {
  margin: 0;
  color: var(--ink-1);
  font-size: 19px;
  font-weight: 700;
}
.settings-header p { margin: 3px 0 0; color: var(--ink-3); font-size: 12.5px; }

.settings-body {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 28px;
  overflow: hidden;
}

/* Tabs */
.mobile-account { display: none; }
.settings-tabs {
  width: 150px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding-top: 10px;
}
.stab {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-left: 2px solid transparent;
  border-radius: 0 var(--r-sm) var(--r-sm) 0;
  color: var(--ink-2);
  cursor: pointer;
  font-size: 13.5px;
  font-weight: 500;
  transition: background-color 0.15s, color 0.15s, border-color 0.15s;
}
.stab .el-icon { color: var(--ink-3); transition: color 0.15s; }
.stab:hover { background: var(--brand-7); color: var(--ink-1); }
.stab:hover .el-icon { color: var(--ink-2); }
.stab.active {
  background: var(--brand-7);
  border-left-color: var(--brand);
  color: var(--brand);
  font-weight: 600;
}
.stab.active .el-icon { color: var(--brand); }

/* Content */
.settings-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding-right: 10px;
  max-width: 760px;
}
.panel { padding-bottom: 8px; }
.section {
  padding: 20px 0;
  border-bottom: 1px solid var(--line-1);
}
.section:first-child { padding-top: 16px; }
.section:last-child { border-bottom: none; }
.sec-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--ink-1);
  margin: 0 0 6px;
}
.sec-desc {
  font-size: 12.5px;
  color: var(--ink-3);
  margin: 0 0 14px;
  line-height: 1.7;
  max-width: 620px;
}
.sec-desc:last-child { margin-bottom: 0; }

/* Theme grid（带迷你工作台结构预览） */
.theme-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(132px, 1fr));
  gap: 10px;
}
.theme-card {
  display: block;
  width: 100%;
  margin: 0;
  padding: 8px;
  border-radius: var(--r-md);
  background: var(--white);
  border: 1px solid var(--line-1);
  cursor: pointer;
  font-family: inherit;
  transition: border-color 0.15s, background-color 0.15s;
  text-align: left;
}
.theme-card:hover { border-color: var(--brand-4); }
.theme-card.active { border-color: var(--brand); background: var(--brand-7); }
.theme-preview {
  display: flex;
  width: 100%;
  height: 54px;
  border-radius: var(--r-xs);
  border: 1px solid var(--line-1);
  margin-bottom: 8px;
  overflow: hidden;
}
.tp-side { width: 28%; height: 100%; flex-shrink: 0; }
.tp-body { flex: 1; padding: 8px; display: flex; flex-direction: column; gap: 5px; justify-content: center; }
.tp-bar { width: 42%; height: 6px; border-radius: 3px; }
.tp-line { width: 85%; height: 4px; border-radius: 2px; background: rgba(137, 129, 155, 0.25); }
.tp-line.short { width: 58%; }
.theme-label {
  display: flex;
  align-items: center;
  gap: 4px;
  font-weight: 600;
  color: var(--ink-1);
  font-size: 13px;
}
.theme-card.active .theme-label { color: var(--brand); }
.theme-check { color: var(--brand); }
.theme-desc { display: block; font-size: 12px; color: var(--ink-3); margin-top: 1px; }

/* Switch & Form rows */
.switch-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}
.switch-copy { min-width: 0; max-width: 620px; }
.switch-copy .sec-desc { margin-bottom: 0; }
.switch-row .el-switch { flex-shrink: 0; margin-top: 3px; }

.form-row { margin-bottom: 16px; }
.form-row:last-child { margin-bottom: 0; }
.form-row > label {
  display: block;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink-2);
  margin-bottom: 6px;
}
.label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.label-row > label { margin-bottom: 0; }
.form-stack { max-width: 340px; }
.form-stack .form-row { margin-bottom: 14px; }
.hint {
  display: flex;
  align-items: flex-start;
  gap: 5px;
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--ink-3);
  line-height: 1.6;
}
.hint .el-icon { flex-shrink: 0; margin-top: 2px; color: var(--ink-3); }
.webhook-ops { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; margin-top: 6px; }

/* 多服务商模型管理 */
.active-llm-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
}
.active-llm-left { min-width: 0; }
.active-llm-kicker { font-size: 12px; font-weight: 500; color: var(--ink-3); }
.active-llm-name {
  display: flex; align-items: center; gap: 7px;
  font-size: 16px; font-weight: 700; color: var(--ink-1); margin-top: 2px;
}
.llm-ico { color: var(--brand); }
.active-llm-sub {
  display: flex; align-items: center; gap: 5px;
  font-size: 12.5px; color: var(--ink-3); margin-top: 3px;
}
.btn-text { margin-left: 5px; }

.preset-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 2px 12px; }
.preset-chip {
  display: flex; align-items: flex-start; gap: 7px;
  width: 100%; margin: 0; padding: 8px 10px;
  border: none; border-radius: var(--r-sm);
  background: none;
  cursor: pointer; font-family: inherit; text-align: left;
  transition: background-color 0.15s;
}
.preset-chip:hover { background: var(--brand-7); }
.preset-chip .pre-plus { flex-shrink: 0; margin-top: 3px; color: var(--ink-3); transition: color 0.15s; }
.preset-chip:hover .pre-plus { color: var(--brand); }
.pre-body { display: flex; flex-direction: column; min-width: 0; }
.pre-name { font-size: 13.5px; font-weight: 500; color: var(--ink-1); transition: color 0.15s; }
.preset-chip:hover .pre-name { color: var(--brand); }
.pre-hint { margin-top: 1px; font-size: 12px; color: var(--ink-3); line-height: 1.5; }

.prov-row { padding: 14px 0; border-top: 1px solid var(--line-1); }
.prov-row:first-child { padding-top: 0; border-top: none; }
.prov-row:last-child { padding-bottom: 0; }
.prov-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.prov-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.prov-name { font-size: 14px; font-weight: 600; color: var(--ink-1); }
.prov-live {
  display: inline-flex; align-items: center; gap: 3px;
  font-size: 12px; font-weight: 500; color: var(--brand);
}
.prov-meta {
  display: flex; flex-wrap: wrap; align-items: center; gap: 0 6px;
  margin-top: 4px; font-size: 12px; color: var(--ink-3); line-height: 1.6;
}
.prov-meta .mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.prov-sep { color: var(--ink-3); }
.prov-key {
  display: inline-flex; align-items: center; gap: 3px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.prov-sub { font-size: 12.5px; color: var(--ink-3); margin-top: 4px; line-height: 1.65; max-width: 620px; }
.prov-ops { display: flex; align-items: center; gap: 0; flex-shrink: 0; margin-top: -3px; }
.prov-ops .el-button { padding: 4px 8px; }
.model-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.m-chip {
  display: inline-flex; align-items: center; gap: 4px;
  margin: 0; padding: 3px 8px; border-radius: var(--r-xs);
  border: 1px solid var(--line-2);
  background: var(--white); color: var(--ink-2); font-size: 12px; font-weight: 500;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  line-height: 1.5;
  cursor: pointer; transition: border-color 0.15s, background-color 0.15s, color 0.15s;
}
.m-chip:hover { border-color: var(--brand-3); color: var(--brand); }
.m-chip.on { background: var(--brand-6); border-color: var(--brand); color: var(--brand); }
.m-chip.sm { padding: 2px 7px; font-size: 12px; }
.selected-models { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.model-token {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 4px 2px 7px;
  border: 1px solid var(--line-2); border-radius: var(--r-xs);
  background: var(--white); color: var(--ink-2);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px; line-height: 1.6;
}
.token-remove {
  display: inline-flex; align-items: center; justify-content: center;
  width: 16px; height: 16px; margin: 0; padding: 0;
  border: none; border-radius: var(--r-xs);
  background: none; color: var(--ink-3); cursor: pointer;
}
.token-remove:hover { background: var(--brand-7); color: var(--brand); }
.add-model-row { display: flex; gap: 8px; }
.fetched-box { margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line-1); }
.fetched-title { font-size: 12px; color: var(--ink-3); margin-bottom: 8px; }
.fetched-list { display: flex; flex-wrap: wrap; gap: 6px; max-height: 156px; overflow-y: auto; padding-right: 4px; }
.prov-dialog-footer { display: flex; align-items: center; gap: 8px; width: 100%; }

/* 多端工具中心 */
.eco-url-row {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 9px 12px; margin-bottom: 12px;
  border-radius: var(--r-sm); border: 1px solid var(--line-1);
  background: var(--brand-7);
}
.eco-url-label { font-size: 12px; font-weight: 600; color: var(--ink-3); }
.eco-code {
  flex: 1; min-width: 160px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px; color: var(--ink-1); word-break: break-all;
}
.eco-steps {
  margin: 0; padding-left: 18px; font-size: 12.5px; color: var(--ink-2); line-height: 1.85;
}
.eco-steps code, .eco-meta-item code {
  padding: 1px 5px; border-radius: var(--r-xs);
  background: var(--brand-6); color: var(--brand); font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.eco-badge {
  margin-left: 8px; font-size: 11.5px; font-weight: 500;
  color: var(--brand); vertical-align: 1px;
}
.eco-meta-list {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.eco-meta-item {
  padding: 10px 12px; border-radius: var(--r-sm);
  border: 1px solid var(--line-1); background: var(--brand-7);
}
.eco-meta-item b { display: block; font-size: 13px; color: var(--ink-1); margin-bottom: 3px; }
.eco-meta-item span { font-size: 12px; color: var(--ink-3); line-height: 1.65; }
.eco-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.eco-dl-row { margin-bottom: 12px; }

/* Save bar */
.save-bar {
  position: sticky;
  bottom: 0;
  margin-top: 4px;
  padding: 14px 0 20px;
  border-top: 1px solid var(--line-1);
  background: var(--white);
}

@media (max-width: 768px) {
  .settings-page { padding: 18px 16px 0; border-radius: var(--r-lg); }
  .settings-header { padding-right: 42px; }
  .settings-header h2 { font-size: 18px; }
  .mobile-account { display: block; margin-top: 14px; }
  .settings-body { flex-direction: column; gap: 12px; }
  .settings-tabs {
    width: 100%;
    flex-direction: row;
    gap: 4px;
    overflow-x: auto;
    padding: 0 0 6px;
    border-bottom: 1px solid var(--line-1);
  }
  .stab {
    flex-shrink: 0;
    padding: 7px 10px;
    border-left: none;
    border-bottom: 2px solid transparent;
    border-radius: var(--r-sm) var(--r-sm) 0 0;
  }
  .stab.active { border-left-color: transparent; border-bottom-color: var(--brand); }
  .settings-content { padding-right: 0; max-width: none; }
  .section:first-child { padding-top: 12px; }
  .theme-grid { grid-template-columns: repeat(2, 1fr); }
}
</style>
