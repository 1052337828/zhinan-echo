<script setup lang="ts">
import { reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, setToken } from '../api'
import EchoLogo from '../components/EchoLogo.vue'

const emit = defineEmits<{ (e: 'authed'): void }>()
const isRegister = ref(false)
const loading = ref(false)
const formError = ref('')
const form = reactive({ username: 'demo1', password: 'echo123456', password2: '', nickname: '' })

async function demoLogin() {
  isRegister.value = false
  fill('demo1')
  await submit()
}

async function enterWorkspace() {
  if (!isRegister.value && form.username.trim() && form.password) {
    await submit()
    return
  }
  await demoLogin()
}

async function submit() {
  if (loading.value) return
  if (!form.username || !form.password) return ElMessage.warning('请输入用户名和密码')
  if (isRegister.value) {
    if (form.password.length < 8) return ElMessage.warning('密码至少 8 位')
    if (form.password !== form.password2) return ElMessage.warning('两次输入的密码不一致')
  }
  loading.value = true
  formError.value = ''
  try {
    const data = isRegister.value
      ? await api.register(form.username, form.password, form.nickname || form.username)
      : await api.login(form.username, form.password)
    setToken(data.token)
    ElMessage.success(`${isRegister.value ? '注册' : '登录'}成功，欢迎回来`)
    emit('authed')
  } catch (e: any) {
    formError.value = e?.message || (isRegister.value ? '注册没有成功，请稍后再试' : '用户名或密码不正确')
  } finally { loading.value = false }
}

const fill = (u: string) => { form.username = u; form.password = 'echo123456' }

function scrollTo(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth' })
}
</script>

<template>
  <div class="login-page">
    <!-- 顶部栏 -->
    <header class="top-nav">
      <div class="top-brand">
        <EchoLogo :size="28" />
        <div class="brand-text">
          <span class="zhinan">知南</span>
          <span class="sub-name">Echo · 学习管理智能体</span>
        </div>
      </div>
      <nav class="top-links">
        <span @click="scrollTo('intro-library')">资料索引</span>
        <span @click="scrollTo('intro-ddl')">DDL 看板</span>
        <span @click="scrollTo('intro-review')">复习规划</span>
      </nav>
      <button type="button" class="btn-cta ghost nav-cta" :disabled="loading" @click="enterWorkspace">进入工作台</button>
    </header>

    <!-- 主体：左侧产品价值 + 右侧登录卡片 -->
    <section class="hero">
      <div class="hero-left">
        <p class="hero-kicker">校园学习 DDL 与课程资料智能工作台</p>
        <h1 class="hero-title">让复习不再从翻文件夹开始</h1>
        <p class="hero-sub">
          一句话记下课程作业与截止时间，上传课件即可随问随答并直达出处页码，结合考试倒计时自动排出每日间隔复习计划。
        </p>
        <div class="hero-cta">
          <button type="button" class="btn-cta ghost" :disabled="loading" @click="demoLogin">一键体验演示</button>
          <button type="button" class="text-cta" @click="scrollTo('intro-library')">查看核心能力</button>
        </div>

        <ul class="hero-features">
          <li class="feat">
            <el-icon :size="15"><Collection /></el-icon>
            <span class="feat-title">资料自动索引</span>
            <span class="feat-desc">上传 PDF、Word、PPT、笔记，自动归类打标签并建立语义索引</span>
          </li>
          <li class="feat">
            <el-icon :size="15"><AlarmClock /></el-icon>
            <span class="feat-title">DDL 看板与提醒</span>
            <span class="feat-desc">对话记任务、识图提取群通知，分档提醒并关联对应课件</span>
          </li>
          <li class="feat">
            <el-icon :size="15"><Search /></el-icon>
            <span class="feat-title">跨文档问答溯源</span>
            <span class="feat-desc">自然语言提问知识点，回答附带可点击跳转的页码与章节来源</span>
          </li>
          <li class="feat">
            <el-icon :size="15"><Notebook /></el-icon>
            <span class="feat-title">间隔复习排期</span>
            <span class="feat-desc">抽取知识树并按 1 天 / 3 天间隔排程，勾选进度后自动重排</span>
          </li>
        </ul>
      </div>

      <div class="hero-right">
        <div class="login-card">
          <div class="card-head">
            <EchoLogo :size="34" class="card-logo" />
            <div class="card-heading">
              <p class="mobile-brand">知南·Echo</p>
              <h2 class="card-title">{{ isRegister ? '创建账号' : '欢迎回来' }}</h2>
              <p class="card-slogan">知南而行，必有回响</p>
            </div>
          </div>

          <form class="login-form" @submit.prevent="submit">
            <label class="field">
              <span class="field-label">用户名</span>
              <input v-model="form.username" class="field-input" placeholder="请输入用户名" autocomplete="username" />
            </label>
            <label class="field">
              <span class="field-label">密码</span>
              <input
                v-model="form.password"
                type="password"
                class="field-input"
                placeholder="请输入密码"
                :autocomplete="isRegister ? 'new-password' : 'current-password'"
                :enterkeyhint="isRegister ? 'next' : 'go'"
              />
            </label>
            <label class="field" v-if="isRegister">
              <span class="field-label">确认密码</span>
              <input v-model="form.password2" type="password" class="field-input" placeholder="再输入一次密码（至少 8 位）" />
            </label>
            <label class="field" v-if="isRegister">
              <span class="field-label">昵称（可选）</span>
              <input v-model="form.nickname" class="field-input" placeholder="显示名，默认同用户名" />
            </label>

            <p v-if="formError" class="form-error" role="alert">{{ formError }}</p>
            <button type="submit" class="btn-cta primary submit-btn" :disabled="loading">
              <span v-if="!loading">{{ isRegister ? '注册并进入' : '立即登录' }}</span>
              <span v-else>正在进入…</span>
            </button>
          </form>

          <div class="switch-row">
            <span v-if="!isRegister">还没有账号？</span>
            <span v-else>已经有账号？</span>
            <button type="button" class="switch-link" @click="isRegister = !isRegister">
              {{ isRegister ? '返回登录' : '注册新账号' }}
            </button>
          </div>

          <button v-if="!isRegister" type="button" class="mobile-demo btn-cta ghost" :disabled="loading" @click="demoLogin">
            体验演示
          </button>

          <div class="demo-row">
            <span class="demo-label">快速填入演示账号</span>
            <div class="demo-links">
              <button type="button" class="demo-link" :class="{ active: form.username === 'demo1' }" @click="fill('demo1')">
                <span class="demo-name">demo1</span><span class="demo-desc">完整演示库</span>
              </button>
              <span class="demo-sep">·</span>
              <button type="button" class="demo-link" :class="{ active: form.username === 'demo2' }" @click="fill('demo2')">
                <span class="demo-name">demo2</span><span class="demo-desc">少量资料</span>
              </button>
              <span class="demo-sep">·</span>
              <button type="button" class="demo-link" :class="{ active: form.username === 'demo3' }" @click="fill('demo3')">
                <span class="demo-name">demo3</span><span class="demo-desc">空白新用户</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- ===== 功能介绍区（用拟真界面预览说明能力） ===== -->
    <section id="intro-library" class="intro-section">
      <div class="intro-body">
        <div class="intro-mock">
          <div class="mock-head">
            <span class="mock-title">语义检索与出处定位</span>
            <span class="mock-badge">4 份课程资料</span>
          </div>
          <div class="mock-doc">
            <span class="ext-pill pdf">PDF</span>
            <div class="mock-doc-main">
              <div class="mock-doc-name">数据结构-第6章-图论与最短路径.pdf</div>
              <div class="mock-doc-meta">数据结构 · 课件 · 12 块索引</div>
            </div>
            <span class="mock-cite">第 2 页</span>
          </div>
          <div class="mock-doc">
            <span class="ext-pill docx">DOCX</span>
            <div class="mock-doc-main">
              <div class="mock-doc-name">操作系统-虚拟内存与页面置换复习.docx</div>
              <div class="mock-doc-meta">操作系统 · 笔记 · LRU / Belady 异常</div>
            </div>
            <span class="mock-cite">全文可读</span>
          </div>
          <div class="mock-quote">
            <span class="mq-idx">[1]</span>
            <span>Dijkstra 算法要求边权非负，利用最小堆可将时间复杂度优化至 O((V+E)logV)。</span>
          </div>
        </div>
        <div class="intro-text">
          <div class="intro-tag">资料索引</div>
          <h2 class="intro-title">上传即归档，提问直达原文页码</h2>
          <p class="intro-desc">
            将本地课件、笔记、往年真题拖拽上传，系统自动解析全文、归类到对应课程、提取章节与关键词标签并建立语义向量索引，问答时直接定位到具体页码。
          </p>
          <div class="intro-points">
            <div class="ip-item"><el-icon><Check /></el-icon>支持 PDF / Word / PPT / 图片 / Markdown 解析与预览</div>
            <div class="ip-item"><el-icon><Check /></el-icon>向量 + 关键词混合检索，不再依赖记住文件名</div>
            <div class="ip-item"><el-icon><Check /></el-icon>引用卡片点击直跳 PDF 对应页码与 Word 章节</div>
          </div>
        </div>
      </div>
    </section>

    <section id="intro-ddl" class="intro-section">
      <div class="intro-body reverse">
        <div class="intro-text">
          <div class="intro-tag">DDL 看板</div>
          <h2 class="intro-title">截止时间、过载预警与课件联动</h2>
          <p class="intro-desc">
            对话说一句「下周三交实验报告」或粘贴群通知截图，即可校验日期后入库；每条 DDL 自动关联对应课程的复习课件，并支持 .ics 日历订阅同步到手机。
          </p>
          <div class="intro-points">
            <div class="ip-item"><el-icon><Check /></el-icon>视觉模型 / OCR 自动识别课程通知截图中的多条截止日期</div>
            <div class="ip-item"><el-icon><Check /></el-icon>单日任务扎堆自动触发过载预警，给出分摊建议</div>
            <div class="ip-item"><el-icon><Check /></el-icon>支持 7 天 / 3 天 / 1 天 / 1 小时提醒与 Webhook 手机推送</div>
          </div>
        </div>
        <div class="intro-mock">
          <div class="mock-head">
            <span class="mock-title">本周截止任务</span>
            <span class="mock-badge warn">1 项 24 小时内</span>
          </div>
          <div class="mock-ddl urgent">
            <div class="md-main">
              <div class="md-name">数据结构 第6章 图论作业</div>
              <div class="md-file"><el-icon :size="12"><Document /></el-icon> 关联：图论与最短路径.pdf</div>
            </div>
            <span class="md-due urgent">明天 23:59</span>
          </div>
          <div class="mock-ddl">
            <div class="md-main">
              <div class="md-name">操作系统 实验三 内存管理报告</div>
              <div class="md-file"><el-icon :size="12"><Document /></el-icon> 关联：内存管理笔记.md</div>
            </div>
            <span class="md-due">3 天后</span>
          </div>
          <div class="mock-ddl">
            <div class="md-main">
              <div class="md-name">计算机网络 TCP 拥塞控制小测</div>
              <div class="md-file"><el-icon :size="12"><Document /></el-icon> 关联：运输层复习提纲.pptx</div>
            </div>
            <span class="md-due">5 天后</span>
          </div>
        </div>
      </div>
    </section>

    <section id="intro-review" class="intro-section">
      <div class="intro-body">
        <div class="intro-mock">
          <div class="mock-head">
            <span class="mock-title">数据结构 · 期末复习计划</span>
            <span class="mock-badge">还有 6 天</span>
          </div>
          <div class="mock-prog-bar"><div class="mock-prog-fill" style="width: 62%"></div></div>
          <div class="mock-prog-meta"><span>已完成 8 / 13 知识点</span><b>62%</b></div>
          <div class="mock-days">
            <div class="mock-day done">
              <span class="md-tag">已完成</span>
              <span class="md-desc">二叉树遍历 · 哈夫曼树</span>
            </div>
            <div class="mock-day today">
              <span class="md-tag active">今天</span>
              <span class="md-desc">图遍历 BFS/DFS · 哈夫曼回顾</span>
            </div>
            <div class="mock-day">
              <span class="md-tag">明天</span>
              <span class="md-desc">Dijkstra 最短路径 · 拓扑排序</span>
            </div>
          </div>
        </div>
        <div class="intro-text">
          <div class="intro-tag">复习规划</div>
          <h2 class="intro-title">拆解知识树，每日定量动态重排</h2>
          <p class="intro-desc">
            选定课程与考试日期，系统自动从已上传资料中抽取知识树，按照初学 + 1 天、3 天间隔回顾排定每日任务；若某天未完成或提前完成，后续排期一键重排。
          </p>
          <div class="intro-points">
            <div class="ip-item"><el-icon><Check /></el-icon>从真实课件自动提取章节知识树，杜绝脱离课程大纲</div>
            <div class="ip-item"><el-icon><Check /></el-icon>勾选进度自动重新均衡剩余天数，考前预留总览</div>
            <div class="ip-item"><el-icon><Check /></el-icon>一键导出 Markdown 清单、日历文件或打印 PDF</div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.login-page {
  height: 100%;
  display: flex; flex-direction: column;
  padding: 0 48px 56px;
  overflow-y: auto;
  overflow-x: hidden;
}

/* ====== 顶部栏 ====== */
.top-nav {
  max-width: 1120px; width: 100%; margin: 0 auto 40px;
  display: flex; align-items: center; gap: 28px;
  padding: 18px 0;
  border-bottom: 1px solid var(--line-1);
}
.top-brand { display: flex; align-items: center; gap: 10px; }
.brand-text { display: flex; align-items: baseline; gap: 8px; }
.zhinan { font-size: 18px; font-weight: 700; color: var(--ink-1); letter-spacing: 0.5px; }
.sub-name { font-size: 12.5px; color: var(--ink-3); }
.top-links { flex: 1; display: flex; justify-content: center; gap: 32px; }
.top-links span {
  font-size: 13.5px; color: var(--ink-2); cursor: pointer;
  padding: 4px 0; transition: color 0.15s;
}
.top-links span:hover { color: var(--brand); }
.nav-cta { height: 34px; padding: 0 14px; font-size: 13px; font-weight: 500; }
.btn-cta { border-radius: var(--r-sm); }

/* ====== 主区 ====== */
.hero {
  max-width: 1120px; width: 100%; margin: 0 auto;
  display: grid; grid-template-columns: minmax(0, 1fr) 396px; gap: 64px;
  align-items: center;
  padding: 8px 0 56px;
}
.hero-kicker {
  margin: 0 0 14px;
  font-size: 12.5px; font-weight: 600; color: var(--brand); letter-spacing: 0.06em;
}
.hero-title {
  margin: 0 0 16px; max-width: 560px;
  font-size: 34px; line-height: 1.3; font-weight: 700; color: var(--ink-1);
  letter-spacing: -0.4px;
}
.hero-sub {
  margin: 0 0 28px; max-width: 540px;
  font-size: 15px; line-height: 1.75; color: var(--ink-2);
}
.hero-cta { display: flex; align-items: center; gap: 16px; margin-bottom: 36px; }
.hero-cta .btn-cta { height: 42px; padding: 0 20px; font-size: 14px; }
.text-cta {
  display: inline-flex; align-items: center; height: 42px; padding: 0;
  border: 0; background: none; font-family: inherit;
  font-size: 13.5px; color: var(--ink-2); cursor: pointer; transition: color 0.15s;
}
.text-cta:hover { color: var(--brand); }
.nav-cta:disabled, .hero-cta .btn-cta:disabled { opacity: 0.6; cursor: not-allowed; }

.hero-features {
  list-style: none; margin: 0; padding: 0;
  max-width: 560px;
  display: flex; flex-direction: column; gap: 11px;
}
.feat {
  display: flex; align-items: flex-start; gap: 9px;
  font-size: 13px; line-height: 1.65; color: var(--ink-2);
}
.feat :deep(.el-icon) { color: var(--brand); flex-shrink: 0; margin-top: 2px; }
.feat-title { color: var(--ink-1); font-weight: 500; white-space: nowrap; }
.feat-title::after { content: '·'; margin: 0 6px; color: var(--ink-3); font-weight: 400; }
.feat-desc { color: var(--ink-2); }

/* ====== 登录卡片 ====== */
.hero-right { display: flex; justify-content: flex-end; }
.login-card {
  width: 100%; max-width: 396px;
  padding: 30px 28px 26px;
  background: var(--white);
  border: 1px solid var(--line-1);
  border-radius: var(--r-lg);
}
.card-head {
  display: flex; align-items: center; gap: 12px;
  margin-bottom: 24px;
}
.card-logo { flex-shrink: 0; }
.card-heading { min-width: 0; }
.card-title {
  margin: 0; font-size: 22px; line-height: 1.3; font-weight: 700;
  color: var(--ink-1); letter-spacing: -0.2px;
}
.card-slogan { margin: 3px 0 0; font-size: 13.5px; color: var(--ink-2); }

.login-form { display: flex; flex-direction: column; gap: 14px; }
.field { display: flex; flex-direction: column; gap: 6px; }
.field-label { font-size: 12.5px; color: var(--ink-2); font-weight: 500; }
.field-input {
  height: 40px; padding: 0 12px;
  border: 1px solid var(--line-2);
  border-radius: var(--r-sm);
  background: var(--white);
  color: var(--ink-1);
  font-size: 14px; font-family: inherit;
  outline: none; transition: border-color 0.15s;
}
.field-input:focus { border-color: var(--brand); }
.field-input::placeholder { color: var(--ink-3); }

.submit-btn { width: 100%; height: 42px; margin-top: 2px; font-size: 14px; border-radius: var(--r-sm); }
.submit-btn:disabled { opacity: 0.6; cursor: not-allowed; }

.form-error {
  margin: 0;
  font-size: 12.5px; line-height: 1.55;
  color: #C0324B;
}

.switch-row { margin-top: 16px; text-align: center; font-size: 13px; color: var(--ink-2); }
.switch-link {
  margin-left: 4px; padding: 0;
  border: 0; background: none; font-family: inherit;
  font-size: 13px; font-weight: 500; color: var(--brand); cursor: pointer;
}
.switch-link:hover { color: var(--brand-dark); }

.demo-row {
  margin-top: 22px; padding-top: 16px;
  border-top: 1px solid var(--line-1);
}
.demo-label { display: block; margin-bottom: 7px; font-size: 12.5px; color: var(--ink-3); }
.demo-links { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; }
.demo-link {
  display: inline-flex; align-items: baseline; gap: 5px;
  padding: 0; border: 0; background: none; font-family: inherit;
  font-size: 12.5px; color: var(--ink-2); cursor: pointer; white-space: nowrap;
}
.demo-name { color: var(--ink-1); font-weight: 500; transition: color 0.15s; }
.demo-desc { font-size: 12.5px; color: var(--ink-3); }
.demo-link:hover .demo-name { color: var(--brand); }
.demo-link.active .demo-name { color: var(--brand); }
.demo-sep { font-size: 11.5px; color: var(--line-2); }

/* ====== 功能介绍区与拟真界面预览 ====== */
.intro-section {
  max-width: 1120px; width: 100%; margin: 0 auto;
  padding: 44px 0;
  border-top: 1px solid var(--line-1);
  scroll-margin-top: 20px;
}
.intro-body {
  display: grid; grid-template-columns: 0.95fr 1.05fr; gap: 56px; align-items: center;
}
.intro-body.reverse { grid-template-columns: 1.05fr 0.95fr; }

.intro-mock {
  padding: 22px 24px;
  background: var(--white);
  border: 1px solid var(--line-1);
  border-radius: var(--r-lg);
  display: flex; flex-direction: column;
}
.mock-head {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding-bottom: 12px; border-bottom: 1px solid var(--line-1);
}
.mock-title { font-size: 13.5px; font-weight: 500; color: var(--ink-1); }
.mock-badge { font-size: 11.5px; color: var(--brand); white-space: nowrap; }
.mock-badge.warn { color: #A66A0A; }

.mock-doc {
  display: flex; align-items: center; gap: 12px;
  padding: 12px 0; border-bottom: 1px solid var(--line-1);
}
.ext-pill {
  width: 34px; flex-shrink: 0;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11px; font-weight: 700; letter-spacing: 0.04em;
}
.ext-pill.pdf { color: #C0324B; }
.ext-pill.docx { color: #245D82; }
.mock-doc-main { flex: 1; min-width: 0; }
.mock-doc-name {
  font-size: 13px; font-weight: 500; color: var(--ink-1);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.mock-doc-meta { margin-top: 3px; font-size: 12px; color: var(--ink-3); }
.mock-cite { flex-shrink: 0; font-size: 12px; color: var(--brand); font-variant-numeric: tabular-nums; }
.mock-quote {
  display: flex; gap: 8px; align-items: flex-start;
  padding: 12px 0 2px;
  font-size: 12.5px; line-height: 1.65; color: var(--ink-2);
}
.mq-idx { flex-shrink: 0; font-weight: 500; color: var(--brand); }

.mock-ddl {
  display: flex; align-items: center; justify-content: space-between; gap: 14px;
  padding: 12px 0; border-bottom: 1px solid var(--line-1);
}
.mock-ddl:last-child { border-bottom: 0; padding-bottom: 2px; }
.md-name { font-size: 13px; font-weight: 500; color: var(--ink-1); }
.md-file {
  display: inline-flex; align-items: center; gap: 4px;
  margin-top: 3px; font-size: 12px; color: var(--ink-3);
}
.md-due {
  font-size: 12px; color: var(--ink-2);
  white-space: nowrap; font-variant-numeric: tabular-nums;
}
.md-due.urgent { color: #C0324B; }

.mock-prog-bar {
  height: 6px; margin-top: 16px;
  border-radius: var(--r-xs);
  background: var(--brand-6); overflow: hidden;
}
.mock-prog-fill { height: 100%; border-radius: var(--r-xs); background: var(--brand); }
.mock-prog-meta {
  display: flex; justify-content: space-between;
  margin-top: 8px; font-size: 12px; color: var(--ink-3);
  font-variant-numeric: tabular-nums;
}
.mock-prog-meta b { font-weight: 500; color: var(--brand); }
.mock-days { display: flex; flex-direction: column; margin-top: 12px; }
.mock-day {
  display: flex; align-items: center; gap: 12px;
  padding: 10px 0; border-bottom: 1px solid var(--line-1);
  font-size: 12.5px; color: var(--ink-2);
}
.mock-day:last-child { border-bottom: 0; padding-bottom: 2px; }
.mock-day.today { color: var(--ink-1); }
.mock-day.done { opacity: 0.55; }
.md-tag { flex-shrink: 0; width: 44px; font-size: 11.5px; color: var(--ink-3); }
.md-tag.active { color: var(--brand); font-weight: 500; }
.md-desc { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.intro-tag {
  margin-bottom: 10px;
  font-size: 12px; font-weight: 600; letter-spacing: 0.08em; color: var(--brand);
}
.intro-title {
  margin: 0 0 14px;
  font-size: 24px; line-height: 1.35; font-weight: 700; color: var(--ink-1);
  letter-spacing: -0.2px;
}
.intro-desc {
  margin: 0 0 20px;
  font-size: 14px; line-height: 1.8; color: var(--ink-2);
}
.intro-points { display: flex; flex-direction: column; gap: 8px; }
.ip-item {
  display: flex; align-items: flex-start; gap: 8px;
  font-size: 13px; line-height: 1.65; color: var(--ink-2); font-weight: 400;
}
.ip-item :deep(.el-icon) { color: var(--brand); flex-shrink: 0; margin-top: 2px; }

/* 响应式 */
.mobile-brand, .mobile-demo { display: none; }

@media (max-width: 1040px) {
  .hero { grid-template-columns: 1fr; gap: 36px; padding-bottom: 40px; }
  .hero-right { justify-content: flex-start; }
  .login-card { max-width: 440px; }
  .hero-title { font-size: 30px; }
  .hero-features { max-width: 100%; }
  .intro-body, .intro-body.reverse { grid-template-columns: 1fr; gap: 28px; }
}
@media (max-width: 768px) {
  .login-page {
    padding: max(16px, env(safe-area-inset-top))
      max(16px, env(safe-area-inset-right))
      max(16px, env(safe-area-inset-bottom))
      max(16px, env(safe-area-inset-left));
  }
  .top-nav, .hero-left, .intro-section, .card-slogan, .demo-row { display: none; }
  .hero { flex: 0 0 auto; margin: auto; padding: 0; }
  .hero-right { justify-content: center; }
  .login-card { max-width: 396px; padding: 22px 18px; }
  .card-head { margin-bottom: 20px; }
  .mobile-brand { display: block; margin: 0 0 4px; font-size: 13px; color: var(--brand); }
  .login-form { gap: 12px; }
  .field-input { height: 46px; font-size: 16px; }
  .submit-btn { height: 46px; }
  .switch-row { margin-top: 8px; }
  .switch-link { min-height: 44px; padding: 0 4px; }
  .mobile-demo { display: flex; width: 100%; height: 44px; margin-top: 4px; }
  .mobile-demo:disabled { opacity: 0.6; cursor: not-allowed; }
}
</style>