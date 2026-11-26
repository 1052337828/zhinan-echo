# 更新日志（相对最初版本的新增功能与修复）

本文档记录 **知南·Echo** 当前版本相对于最初提交（`0dc3bdd` / `22ce4ea`）的全部**新增功能**、**业务流程重构**与**缺陷修复**，便于快速了解演进脉络与改动清单。

---

## 一、核心新增功能

### 1. 智能体引擎与对话工作台升级
- **LangGraph 状态图持久化与人机协同**：新增 `backend/app/agent/checkpoint.py`（SQLite `checkpoints.db`），支持多轮对话记忆、显式 `pending_ask` 暂停追问与选项确认恢复（缺时间先问、指代不清先问、删除前强制二次确认）。
- **SSE 流式对话体验**：对话支持逐步展示工具执行状态、逐字流式输出、随时「停止生成」以及失败一键「重试」。
- **工具集扩充至 18 个**：在原有基础工具上新增：
  - `daily_briefing`：生成今日学业简报、未来 7 天 DDL 过载冲突预警与关联课件优先建议；
  - `manage_course`：在对话中直接查看、新建、重命名、合并课程；
  - `reschedule_review_plan`：在保留已打卡进度的前提下调整考试日期或每日复习时长，并同步更新看板考试 DDL；
  - `ingest_file_by_path` / `upload_file_guide` / `set_file_tags` / `mark_review_task` / `ask_user`。
- **对话内直接 `Ctrl/⌘ + V` 粘贴群通知截图提 DDL**：在 [ChatPanel.vue](frontend/src/components/ChatPanel.vue) 输入区支持直接粘贴截图或点击「识图提DDL」，自动调用多模态视觉模型（VLM，支持自动回退本地 PaddleOCR），在对话流中原地渲染可勾选、可编辑任务名/课程/时间/优先级的确认卡片（`ddl_candidates`）一键写入看板。
- **多服务商模型管理与原地切换**：支持用户在「系统设置 → 模型」保存多套 OpenAI 兼容服务商配置档（DeepSeek / 智谱 GLM / 阿里百炼 / 硅基流动 / Kimi / OpenRouter / OpenAI / 自定义中转站），一键调用 `/models` 拉取可用模型、测试连接与延迟、单独指定视觉识图模型，并在对话页顶栏随时切换生效模型。

### 2. 学习闭环：复习精讲自测 + 笔记沉淀
- **复习知识点一键「精讲 / 自测」**：[ReviewView.vue](frontend/src/components/ReviewView.vue) 每日复习任务的每条知识点右侧新增轻量「精讲」「自测」入口，点击直接跳转对话助教并自动发送结合课程与考点的提示词（精讲附课件页码溯源、自测先出 2 选择 + 1 简答再批改）。
- **助教回复一键存为课程 Markdown 笔记 & 站内新建笔记**：
  - 后端新增 `POST /api/files/note`（[files.py](backend/app/routers/files.py)），落盘 `.md` 并完整执行解析、打标、分块与向量入库，支持就地新建课程；
  - 对话助教回复底部提供「复制」「存为课程笔记」，保存后可一键直达资料库预览；
  - 资料索引页工具栏同步新增「新建笔记」弹窗。

### 3. 全链路业务流程重构（课程 / DDL / 复习 / 仪表盘联动）
- **课程独立全生命周期管理**：后端新增 `GET/POST/PATCH/DELETE /api/courses` 与 `POST /api/courses/{id}/merge`（[misc.py](backend/app/routers/misc.py)），前端新增 [CourseSelect.vue](frontend/src/components/CourseSelect.vue)（支持搜索与就地新建）与 [CourseManagerDialog.vue](frontend/src/components/CourseManagerDialog.vue)（重命名同步刷新资料标签与复习计划、合并去重、安全删除不删资料）。
- **DDL 看板增强**：支持按关键词/备注搜索、按课程筛选、备注编辑、自动关联同课程课件直达预览、考试类任务快捷「排复习」入口，以及粘贴文字/截图「先预览编辑再确认入库」弹窗（[DdlExtractDialog.vue](frontend/src/components/DdlExtractDialog.vue)）。
- **复习计划改期保进度与双向联动**：新增 `PATCH /api/review/{id}` 与 `DELETE /api/review/{id}?delete_exam_ddl=true`（[review.py](backend/app/routers/review.py)），支持改考试日期/每日学习时长而不丢已打卡进度，同步移动或清理关联考试 DDL；选到 0 资料课程时主动提示去上传课件。
- **主页逾期感知与全站实时深链**：仪表盘（[DashboardView.vue](frontend/src/components/DashboardView.vue)）显式透出已逾期 DDL、今日学业简报与过载预警；点击主页任务/资料/复习卡片或提醒抽屉条目可通过 [echoBus.ts](frontend/src/components/echoBus.ts) 实时深链定位并高亮目标项。

### 4. 多格式资料在线预览升级
- **PDF 高清预览与精准跳页**：新增 [PdfViewer.vue](frontend/src/components/PdfViewer.vue) 与 [pdfWorker.ts](frontend/src/utils/pdfWorker.ts)，并在 [vite.config.ts](frontend/vite.config.ts) 自动打包 `pdfjs-dist` 全部 169 个 CMap 与 16 套标准字体到本地 `/pdfjs/`，支持单页/连续滚动切换、缩放、跳页、文本选中层及引用卡片直跳 `#page=N`；彻底解决中文 PDF 空白页问题。
- **Markdown 专业阅读器**：新增 [MarkdownViewer.vue](frontend/src/components/MarkdownViewer.vue) 与安全渲染器 [md.ts](frontend/src/utils/md.ts)，支持排版预览/源码切换、自动目录大纲（TOC）、GFM 表格、代码块、任务清单、一键复制与 5 套主题（含深色模式）适配。
- **Word / PPTX 预览统一**：新增 [docxPreview.ts](frontend/src/utils/docxPreview.ts)，按需懒加载 `mammoth` 将 `.docx` 转 HTML 并经白名单净化渲染；`.pptx` 按幻灯片拆分为结构化页卡预览；资料库、DDL 看板、对话卡片三处预览体验完全统一。

### 5. 多端生态、通知推送与演示保障
- **Chrome 划词采集扩展 + 站内一键下载 `.zip`**：新增 Manifest V3 扩展（`extension/`），支持在教务处/学习通/网页微信划词右键提取 DDL 并行内编辑入库；通过 Vite 插件自动打包为 `/downloads/zhinan-echo-extension.zip`，在「系统设置 → 多端工具」一键下载并复制服务地址。
- **Windows x64 离线桌面版**：新增 `desktop/` 打包体系与 `backend/desktop_server.py`，支持生成免安装便携版（`Portable.zip`）与 NSIS 安装程序（`Setup.exe`），内嵌 Python 运行时与离线规则模式。
- **手机日历订阅与即时推送**：新增 `/api/calendar/subscribe`（RFC 5545 `.ics` 实时订阅）与飞书/钉钉/企业微信/Server酱 Webhook 推送（[webhook.py](backend/app/services/webhook.py)），通知页拆分为「DDL 主动提醒」与「每日复习提醒」双独立开关。
- **演示防玩坏一键恢复**：新增 `POST /api/user/reset-demo`（仅限预置演示账号，普通账号返回 403），在「系统设置 → 数据与隐私」支持一键清空演示过程中的临时修改并恢复全学期初始数据。
- **全学期高拟真原创合规数据**：升级 [seed.py](backend/app/services/seed.py)：
  - `demo1` 覆盖 6 门计算机核心课（数据结构、操作系统、算法设计与分析、计算机网络、离散数学、大学物理（下））、14 份原创多格式资料（内嵌 CJK 字体多页 PDF / 带表格 Word / 多页 PPTX / 精美 Markdown）、16 条 DDL（含 1 条逾期补交 + 9 条未来待办 + 4 条已完成 + 2 条同步考试）、2 份进行中复习计划与 2 段带真实页码引用卡片的历史对话；
  - `demo2` 覆盖 5 门硬件/基础课（6 份资料 + 8 条 DDL + 1 份复习计划 + 1 段历史对话）；`demo3` 保持空白冷启动。

### 6. 安全防线与工程质量体系
- **认证与防线加固**：密码升级为 PBKDF2-HMAC-SHA256（60 万次迭代）并加入计时对齐防用户名枚举；新增按 IP / 账号限流（[ratelimit.py](backend/app/services/ratelimit.py)）、10 分钟单路径预览/下载短时票据（[tickets.py](backend/app/services/tickets.py)）、自定义模型/Webhook 地址防 SSRF、路径导入白名单（[imports.py](backend/app/services/imports.py)）、全局 CSP 安全头与全量数据 `.zip` 导出/彻底注销账号。
- **测试、评测与 CI**：新增 GitHub Actions CI（`.github/workflows/ci.yml`）、**147 条后端 pytest 自动化测试**（`backend/tests/`）、**113 条前端 Vitest 单测**以及 **162 条三层智能体评测套件**（`backend/evals/`）。

---

## 二、重点缺陷修复明细（相对初始版本）

| 领域 | 问题描述 | 修复方案 |
|---|---|---|
| **PDF 预览空白** | 无嵌入字体的中文 CID PDF（如 `china-s`）在严格 CSP 下因缺少本地 CMap / 字体导致空白页；快速切页时 `pdf.js` 重复渲染报错 | 本地静态托管 `pdfjs-dist` 全部 CMap 与标准字体；`PdfViewer` 引入渲染令牌防竞态并改用 `ResizeObserver` 精准重绘；演示 PDF 改用 `TextWriter + Font("cjk") + subset_fonts()` 内嵌字体 |
| **Markdown 预览未渲染格式** | 资料库与弹窗预览 `.md` 仅展示纯文本 `<pre>`，无标题/表格/代码块排版 | 新增 `MarkdownViewer.vue`（基于安全转义 `renderMarkdown`），支持排版/源码切换、目录跳转与复制 |
| **课程合并误删资料** | `Course.files` 关系误设 `cascade="all, delete-orphan"`，合并删除源课程时级联删除已迁移资料 | 移除该 `cascade` 配置并在合并/删除路由中先 `db.flush()` 再删除源课程 |
| **主页与复习页进度百分比不一致** | 主页 `dashboard_data` 按含回顾/提示项的总条目算进度，复习页按基础知识点算进度，同一门课两侧数值不同 | 统一复用 `plan_progress(exam, tasks)` 计算逻辑，保证跨页面数据口径 100% 一致 |
| **上传文件 `ddl_hint` 漏绑课程** | 从文件名识别截止时间后一键加入看板，未携带文件所属 `course_id`，任务落入「未分类」 | `POST /api/files/upload` 的 `ddl_hint` 透传 `course_id` 与 `course`，前端 `addFromHint` 原样提交 |
| **DDL 看板操作列错位** | `.d-ops` 按行内按钮数量自然排版，带「排复习」按钮的行与普通行「完成」按钮及日期列未对齐 | 固定 `.d-ops` 右对齐最小宽度并将「排复习」置于「完成」左侧 |
| **登录页顶栏按钮注册态误触报错** | 切到「注册新账号」后点击顶部「进入工作台」直接提交空注册表单并报错 | 改为在登录态有凭据时直接登录，其余情况一键走演示体验登录 |
| **Chrome 扩展登录与端口错配** | 扩展默认端口与登录请求字段与后端不匹配，且候选 DDL 无法行内修改 | 修正默认端口 `8000` 与字段名，支持弹窗内直接修改任务名、课程与截止时间 |
| **复习提醒无法独立关闭** | 关闭或调整每日复习提醒与 DDL 提醒耦合，且未提示服务器是否开启 SMTP 邮件服务 | 新增 `notify_review` 独立开关并兼容老配置，设置页透出 `email_enabled` 诚实提示 |
| **皮肤切换需点底部保存 & 主按钮对比度偏暗** | 切换皮肤后未自动持久化；浅色/彩色主题下 `.el-button--primary` 缺少白色文字变量导致深紫底黑字 | 主题点击即自动保存；为 `.el-button--primary:not(.is-plain):not(.is-text):not(.is-link)` 补齐 `#FFFFFF` 文本色 |
| **修改密码前后端校验不一致** | 个人资料弹窗仅校验 6 位而后端强制 8 位，导致提交后才报错 | 前端 [UserProfile.vue](frontend/src/components/UserProfile.vue) 与后端统一校验 8–64 位 |
| **预览/下载令牌暴露在 URL** | 旧版预览与下载在查询参数中携带长期 JWT | 全面切换为 10 分钟单路径短时票据（`POST /api/tickets`）并定时自动续期 |
