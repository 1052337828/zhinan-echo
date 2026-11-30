# 🌸 知南 · Echo —— 学习 DDL 与资料管理智能体

> **知南而行，必有回响。**
> “华泰杯”人工智能创新实践大赛 · 校园生活赛道 · 命题四参赛作品（团队：知安星落）

一个以**自然语言对话为核心入口**的个人学习管理智能体 Web 应用：把群通知、课件讲义、作业截图交给它，它负责记下截止时间、整理归档资料、双路检索问答并标明原文出处、按考试日期排好间隔复习计划并在打卡后自动重排、截止前分档主动提醒；所有数据支持随时导出与日历订阅，**不填任何 API Key 也能通过本地规则模式开箱即用**。

<p align="center">
  <img src="frontend/public/favicon.svg" width="120" height="120" alt="知南·Echo Logo"/>
</p>

📚 **配套文档**：[更新日志（新增功能与修复）](CHANGELOG.md) · [项目方案书](docs/方案书.md) · [技术文档](docs/技术文档.md) · [用例集](docs/用例集.md) · [合规说明](docs/合规说明.md) · [第三方组件与模型说明](docs/第三方组件与模型说明.md) · [答辩准备](docs/答辩准备.md) · [调研执行包](docs/调研执行包.md) · [浏览器划词扩展](extension/README.md)

---

## 🔄 相对最初版本的新增功能与修复一览

> 详细变更记录与逐条修复说明见 **[CHANGELOG.md](CHANGELOG.md)**（相对初始提交 `0dc3bdd` / `22ce4ea`）。

### 核心新增功能
- **智能体与对话工作台**：LangGraph SQLite Checkpointer 多轮记忆与 `pending_ask` 人机确认；SSE 流式步骤/停止/重试；工具扩展至 **18 个**（含今日学业简报 `daily_briefing`、课程管理 `manage_course`、复习改期保进度 `reschedule_review_plan`）；对话输入框直接 `Ctrl/⌘ + V` 粘贴群通知截图识别 DDL 并原地确认入库；多服务商模型管理（拉取 `/models` + 顶栏原地切换）。
- **学习闭环与笔记沉淀**：复习计划每条知识点支持一键 **「精讲 / 自测」** 自动跳转对话助教；新增 `POST /api/files/note`，支持**助教回复一键存为课程 Markdown 笔记**及**资料库站内新建笔记**并自动入库索引。
- **全链路业务流程重构**：课程独立全生命周期管理（增删改 + 重复课程合并 + 全站 `CourseSelect` 就地建课）；DDL 看板搜索/筛选/关联课件直达；复习计划改期/调时长保留已打卡进度并双向同步考试 DDL；主页透出逾期 DDL 与全站深链跳转。
- **多格式资料预览全面升级**：本地托管 `pdfjs-dist` CMap 与标准字体实现高清 PDF 分页/缩放/引用跳页；新增 `MarkdownViewer`（排版/源码/目录/复制/5 主题）；Word（`mammoth` 净化排版）与 PPTX 幻灯片卡片预览全站统一。
- **多端生态与演示保障**：新增 Chrome 划词采集扩展（支持在「系统设置 → 多端工具」**一键下载 `.zip` 压缩包**）、Windows x64 离线 Electron 桌面端打包方案、RFC 5545 手机日历 `.ics` 实时订阅、飞书/钉钉/企微/Server酱 Webhook 推送、演示账号一键重置 `POST /api/user/reset-demo`，以及覆盖 6 门核心课 14 份多格式原创资料的全学期真实感种子数据。
- **安全与测试体系**：60 万次 PBKDF2 密码哈希、10 分钟单路径预览票据、限流与防 SSRF/XSS/路径越权、GitHub Actions CI、**147 条后端 pytest** + **113 条前端 Vitest** + **162 条智能体三层评测**。

### 重点修复
- 修复无嵌入字体中文 PDF 预览空白页与快速翻页渲染竞态；修复 `.md` 文件仅纯文本展示未渲染排版格式的问题。
- 修复 `Course.files` 误设级联删除导致合并课程丢失资料、主页与复习页进度百分比统计口径不一致、上传文件 `ddl_hint` 漏绑课程落入「未分类」的问题。
- 修复登录页顶部「进入工作台」在注册态误报空表单、DDL 操作列按钮对齐偏移、实心主按钮浅色主题文字对比度偏暗、修改密码前后端位数校验不一致、Chrome 扩展登录字段与端口错配，以及复习提醒独立开关控制问题。

---

## ✨ 核心功能

| 模块 | 核心能力 | 亮点与兜底设计 |
|---|---|---|
| 🤖 **智能体对话** | LangGraph ReAct 循环 + SSE 流式执行 | 模型自主决定调用 **18 个结构化工具**（含 `daily_briefing`、`manage_course`、`reschedule_review_plan`），实时展示步骤并逐字流式输出；显式暂停/恢复实现**缺信息先问、指代不清先问、删除先确认**；单步超时 45s、整轮预算 120s、最多 12 步；支持 `Ctrl/⌘+V` 粘贴截图提 DDL 与助教回复一键存课程笔记；模型不可用自动降级规则模式 |
| ⏰ **DDL 规划与提醒** | 多通道录入 + 关联课件 + 过载预警 + 多端提醒 | 支持对话录入、粘贴通知「先预览编辑再确认入库」、**多模态视觉模型（VLM）识图提取群截图**（自动回退本地 PaddleOCR）、对话上传文件名 `ddl_hint` 一键入库（自动绑定课程）、**Chrome 划词扩展（站内一键下载 `.zip`）**；看板与提醒自动关联同课程相关课件一键预览；首页与对话实时检测逾期任务与多任务扎堆冲突；支持站内 4 档提醒 + 邮件 + **飞书/钉钉/企业微信/Server酱 Webhook 手机即时推送** |
| 📚 **资料索引** | 本地多格式解析 + 站内新建笔记 + 统一高清预览 | 支持 PDF / Word (`.docx`) / PPT (`.pptx`) / TXT / Markdown / 图片及站内新建 Markdown 笔记；演示账号内置全学期 6 门课 14 份原创多格式样例；本地 CMap + 标准字体保障中文 PDF 零空白渲染，Markdown 支持排版/源码/目录切换，短时票据在线预览与查重 |
| 🔍 **混合检索 (RAG)** | 向量 + BM25 双路召回 + PDF 跳页溯源 | BGE-M3 向量（无 Key 时自动降级本地哈希向量）与自研中文二字组 BM25 做 RRF 融合；回答末尾附 `[1][2]` 来源卡片，**点击 PDF 引用弹窗直跳 `#page=N` 对应页码**，Word/PPT/Markdown 支持统一排版预览 |
| 📈 **复习规划** | 知识树提取 + 间隔重复 + 精讲自测闭环 | 基于课程资料构建知识树（无模型时降级章节树）；每个知识点安排 1 次新学 + 第 1/3/7 天间隔回顾，打卡或改期/调时长后**保留进度自动重排**；每条知识点可一键触发助教**「精讲」或「自测」**；创建/改期/删除计划与看板考试 DDL 双向联动 |
| 📦 **导出与日历订阅** | 多格式导出 + 手机日历自动同步 + 全量备份 | 支持导出 RFC 5545 标准 `.ics`、Excel 兼容 `.csv`（含 BOM）、Markdown、沙箱打印版 HTML；一键生成保密日历订阅链接同步手机/Outlook；支持无敏全量数据 `.zip` 导出与账号彻底注销 |
| 🎨 **交互与主题** | 5 套主题 + 响应式适配 + 新手引导 | 二月兰（默认）/ 纯白 / 深黑 / 夏季暖阳 / 冬季雪花；适配桌面与手机（390×844）；首页展示今日学业简报 & 节奏预警；新账号三步上手指引；支持多行输入、流式停止与失败重试 |

---

## 🏗️ 系统架构

```mermaid
flowchart LR
    FE["前端 Vue 3 + TS + Element Plus<br/>流式对话 · 看板 · 资料预览 · 复习计划"] -->|"HTTP / SSE (JWT & 短时票据)"| API["FastAPI 后端 (Python 3.10+)<br/>限流 · 安全头/CSP · 脱敏日志"]
    API --> AG["LangGraph 智能体<br/>entry → load_context → llm_decision ⇄ tool_executor<br/>显式 pending_ask 暂停/恢复 · 规则模式自动降级"]
    API --> SVC["业务服务层<br/>本地文档解析 · 双路 RAG · 间隔复习 · 分档提醒 · 导出/订阅"]
    AG --> SVC
    SVC --> DB[("SQLite WAL / PostgreSQL<br/>按 user_id 隔离 + checkpoints.db + 本地向量库")]
    AG -.->|"可选 OpenAI 兼容协议"| LLM["DeepSeek / 用户自定义 LLM"]
    SVC -.->|"可选"| EMB["BGE-M3 Embedding / SMTP"]
```

> 完整模块说明、ER 数据模型、接口清单与状态机详述见 [技术文档](docs/技术文档.md)。

---

## Windows 桌面版

Windows 10 / 11 x64 可运行安装程序，或解压免安装版后双击 `知南·Echo.exe`。启动后使用网页账号登录，即可查看与编辑同一份线上资料、待办和复习计划。 [知南·Echo 网页版](https://122.51.170.64/)

从「工作区 → 本机离线工作区」打开电脑上原有的资料与账号。离线工作区单独保存在 `%LOCALAPPDATA%\ZhinanEcho\data`，安装和卸载会保留该目录。

重新构建时，准备 Node.js 22.13+、Python 3.12+、uv、curl 和 NSIS 3.13，在仓库根目录执行 `python desktop/build_windows.py`。产物写入 `dist/windows/`。构建脚本校验 Windows x64 运行时和锁定的 Python 依赖，可在 macOS 或 Windows 上组装安装包。发布未经商业签名的安装程序时，Windows 可能显示发布者提示。

## 🚀 快速开始

### 环境要求

- **Python**：3.10 及以上（`backend/requirements.txt` 已按 Python 3.10 与 3.13 分别锁定精确依赖版本，线上服务器 3.10.12 与本地 3.13 均已验证兼容）
- **Node.js**：22.13 及以上（推荐 22 LTS，npm 10+；旧版本无法构建前端与桌面包）

### 1. 克隆并安装依赖

```bash
# 后端依赖（建议使用虚拟环境）
cd backend
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt  # 如需跑测试与评测，请安装 requirements-dev.txt

# 前端依赖
cd ../frontend
npm install
```

### 2. 环境配置（可选）

不配置 `.env` 也能直接启动，系统会自动运行在**本地规则模式 + 本地哈希向量**。如需接入大模型或自定义参数：

```bash
cd backend
cp .env.example .env
# 按需编辑 backend/.env（切勿提交 .env 到 Git 仓库）
```

常用配置项（完整列表见 `backend/.env.example` 与 [技术文档 第 6 节](docs/技术文档.md#6-依赖环境与配置项)）：

| 变量 | 说明 | 默认值 |
|---|---|---|
| `LLM_API_KEY` | 大模型 API Key（OpenAI 兼容，默认 DeepSeek） | 空（自动降级规则模式） |
| `LLM_API_BASE` | 大模型接口地址 | `https://api.deepseek.com/v1` |
| `LLM_MODEL` | 模型名称 | `deepseek-chat` |
| `OCR_PYTHON` | 本地 PaddleOCR 环境的 Python 路径 | 空（使用应用的 Python 环境） |
| `EMBEDDING_API_KEY` | Embedding API Key（推荐 SiliconFlow `BAAI/bge-m3`） | 空（自动降级本地哈希向量） |
| `DATABASE_URL` | 数据库连接串（可切 PostgreSQL） | `sqlite:///./data/zhinan.db` |
| `JWT_SECRET` | JWT 签名密钥（≥32 字符） | 留空时自动生成 `0600` 随机密钥 |
| `ENVIRONMENT` | 运行环境（`development` / `production`） | `development`（生产关闭 `/docs`） |
| `MAX_UPLOAD_MB` | 单文件上传大小上限（MB） | `100` |

> 每个登录用户也可在「系统设置 → 模型」中保存多套自定义 OpenAI 兼容服务商配置档（DeepSeek / 智谱 GLM / 阿里百炼 / 硅基流动 / Kimi / OpenRouter / 自定义中转站），一键调用 `/models` 拉取可用模型、按服务商指定视觉模型，并在对话页顶栏原地切换当前生效模型。

### 3. 启动运行

**方式 A：前后端分离开发模式**

```bash
# 终端 1：启动后端（http://127.0.0.1:8000）
cd backend && python run.py

# 终端 2：启动前端（http://localhost:5173，自动代理 /api 到 8000）
cd frontend && npm run dev
```

**方式 B：一体化运行（后端托管前端构建产物）**

```bash
cd frontend && npm run build
cd ../backend && python run.py
# 访问 http://127.0.0.1:8000
```

**方式 C：Docker Compose 一键部署**

```bash
cp backend/.env.example backend/.env   # 按需编辑
docker compose up -d --build
# 访问 http://服务器IP/
```

**方式 D：Linux 服务器部署（systemd + Nginx）**

```bash
bash deploy_remote.sh
# 启用 HTTPS 请参考 deploy/nginx-https.conf.example
```

PPTX 的图文版式预览由服务器上的 LibreOffice Impress 生成。Ubuntu / Debian 可安装 `libreoffice-impress` 和 `fonts-noto-cjk`，并确保服务能从 PATH 找到 `soffice`。Docker 镜像已包含转换组件和中文字体。转换失败时，预览仍提供文本大纲和原文件下载。

---

## 🧪 内置演示账号

首次启动会自动初始化 3 个演示账号（演示数据按启动当天日期动态生成，无需手工导入）：

| 账号 | 密码 | 场景说明 |
|---|---|---|
| `demo1` | `echo123456` | 全学期完整演示库（6 门课 · 14 份多格式原创资料 · 16 条含逾期/已完成 DDL · 2 份进行中复习计划 · 2 段溯源历史对话） |
| `demo2` | `echo123456` | 硬件/基础方向演示库（5 门课 · 6 份资料 · 8 条 DDL · 1 份进行中复习计划 · 1 段历史对话） |
| `demo3` | `echo123456` | 空白新账号（展示首页三步上手引导） |

> 试用或答辩过程中若改动了示例数据，可在 **「系统设置 → 数据与隐私」** 一键恢复当前演示账号的初始数据。

---

## 💬 对话示例

```text
用户：下周五晚上 10 点交计算机网络实验报告，帮我记一下
Echo：记好了 ✅「计算机网络实验报告」（计算机网络），截止时间已写入看板，
      会提前 7 天 / 3 天 / 1 天 / 1 小时提醒你。（附「已加入看板」卡片，支持一键撤销）

用户：帮我记一下高数作业要交了
Echo：好的，我先记着这条「高数作业」，不过还缺截止时间——它是几月几号、几点截止呢？
用户：下周三下午 5 点
Echo：记好了 ✅「高数作业」已加入看板。

用户：二叉树有哪些遍历方式？
Echo：（双路检索资料，给出先序/中序/后序/层序说明，并附可点击打开原文的 [1][2] 引用卡片）

用户：把所有的待办任务都删掉
Echo：删除后无法恢复：确定要删除全部待办任务吗？（附「确定删除 / 先不删」确认按钮，点后锁定）

用户：下个月 25 号考数据结构，帮我生成复习计划
Echo：「数据结构」复习计划已生成 ✅ 提取知识树并完成每日间隔排期，打卡后自动重排。
```

---

## ✅ 测试与智能体评测

仓库内置覆盖前后端与智能体的完整自动化测试与评测套件（GitHub Actions CI 在 Python 3.10 / 3.13 与 Node 22 上自动执行）：

```bash
# 1. 后端单元与接口测试（147 条，零模型调用）
cd backend && python -m pytest -q

# 2. 智能体三层评测（在独立临时数据库运行，不碰真实数据）
cd backend
python -m evals.run_evals --mode mechanics         # 机制测试（48 条，零 API 调用）
python -m evals.run_evals --mode rule              # 行为评测 · 规则降级模式（51 条，零 API 调用）
python -m evals.run_evals --mode llm --verbose     # 行为评测 · LLM 模式（63 条，需配置 LLM Key）
python -m evals.run_evals --mode all --label final # 全量运行并输出 evals/results/final.json

# 3. 导出最新用例集文档
python -m evals.export_cases --results evals/results/final.json --out ../docs/用例集.md

# 4. 前端类型检查、单元测试与构建（113 条）
cd frontend && npm run typecheck && npm test && npm run build
```

### 最近一次全量实测结果

实测环境：模型 `deepseek-v4.1-flash-1017`（2026 年 11 月）；后端 Python 3.10.21 与 3.13.3 干净环境双版本复现。

| 阶段 / 套件 | 机制测试 | 规则降级模式 | LLM 模式 | 平均调用 / 轮 | 平均耗时 / 轮 |
|---|---|---|---|---|---|
| 改造前基线（初期 71 条） | 6 / 28 | 12 / 20 | 10 / 23 | 3.2 次 | 6.9 秒 |
| 改造后同集对比（71 条） | 28 / 28 | 20 / 20 | 23 / 23 | 2.2 次 | 3.6 秒 |
| **最终扩充全集（162 条）** | **48 / 48** | **51 / 51**（正常 30 · 异常 7 · 边界 14） | **63 / 63**（正常 32 · 异常 15 · 边界 16） | **2.1 次** | **6.2 秒** |

> 其余自动化测试包括 **147 条后端 pytest 测试**、**113 条前端 Vitest 单测**以及前端类型检查、生产构建与无头 Chrome 端到端真机回归，均已全部通过。LLM 模式结果会随模型或实测时间波动。

详细逐条用例见 **[docs/用例集.md](docs/用例集.md)**。

---

## 🔐 安全与合规概要

- **数据隔离与认证**：全业务表按 `user_id` 隔离并逐接口校验归属；密码使用 PBKDF2-HMAC-SHA256（60 万次迭代）+ 计时对齐防用户名枚举；登录限流（按 IP + 用户名）与对话每小时限流；预览/下载采用 10 分钟单路径短时票据。
- **Web 与智能体防线**：自定义模型地址严格防 SSRF 且严防系统 Key 外泄；前端 Markdown 先全量转义再渲染（93 条 XSS 回归测试）、Word 预览白名单 HTML 净化、全局 CSP 与安全响应头；资料路径导入目录白名单；防间接提示词注入与删除操作强制二次确认。
- **用户数据自主权**：不收集姓名/学号/手机号；支持一键导出全部数据（`.zip`，不含密码哈希与 API Key）、清空对话记忆及验证密码后彻底注销账号。
- **已知说明**：当前演示服务器仅有 IP、未配置 HTTPS 域名，试用时请勿上传真实高敏感隐私文件。完整说明见 **[docs/合规说明.md](docs/合规说明.md)**。

---

## ❓ 常见问题（FAQ）

**Q：没有配置 LLM API Key 能正常使用吗？**
可以。系统自动运行在规则降级模式：对话走意图分类与多轮追问衔接，资料检索使用本地哈希向量 + BM25，复习计划基于解析大纲生成章节知识树。

**Q：截图识别 DDL 提示「服务器尚未启用视觉模型或本地文字识别引擎」？**
截图优先由当前对话模型识别。模型不支持图片输入、请求失败或未识别出内容时，自动使用本地 PaddleOCR。Linux x86_64 可用 Python 3.10–3.12 创建独立虚拟环境，在该环境中运行 `pip install -r backend/requirements-ocr.txt`，并将 `OCR_PYTHON` 指向该环境的 Python。首轮 OCR 会下载模型权重，服务账号需要能写入模型缓存。

**Q：如何安装 Chrome 浏览器划词收集扩展？**
登录系统后进入 **「系统设置 → 多端工具」** 点击 **「下载扩展压缩包 (.zip)」** 并解压（或直接使用仓库根目录的 [`extension/`](extension/README.md) 目录），再打开 Chrome / Edge 的 `chrome://extensions/` → 开启右上角「开发者模式」→ 点击「加载已解压的扩展程序」选择解压目录即可在学习通/雨课堂等网页划词右键一键提取 DDL。

**Q：为什么对话里「按路径导入本地文件」被拒绝？**
为防止越权读取服务器任意文件，仅允许导入 `data/imports/`、`data/seed_files/`、项目「学习资料」目录及 `.env` 中 `IMPORT_DIRS` 显式放行的目录；其他文件请直接在「资料索引」上传。

**Q：`data/checkpoints.db` 是什么？删了会丢历史聊天吗？**
它保存 LangGraph 的多轮会话检查点状态，使智能体能接住上一轮追问。界面上显示的聊天记录存在主业务库 `zhinan.db` 中；删掉 `checkpoints.db` 不会丢失界面历史，下次对话会自动从数据库历史补齐上下文并重建检查点。

**Q：如何从 SQLite 切换到 PostgreSQL？**
安装驱动 `pip install psycopg2-binary`，在 `backend/.env` 中配置 `DATABASE_URL=postgresql+psycopg2://user:pass@host:5432/zhinan` 重启即可，启动时会自动建表。

---

## 📄 开源协议

本项目基于 [MIT License](LICENSE) 开源；第三方开源组件与外部模型清单及许可详见 [docs/第三方组件与模型说明.md](docs/第三方组件与模型说明.md)。

<p align="center">
  知南而行 · 必有回响 🌸
</p>
