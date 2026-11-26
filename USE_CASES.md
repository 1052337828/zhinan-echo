# 知南·Echo 用例集

本文件已迁移并升级为自动化生成文档，请查看完整版：

👉 **[docs/用例集.md](docs/用例集.md)**

新版用例集直接由 `backend/evals/export_cases.py` 从评测代码（`backend/evals/mechanics.py` 与 `backend/evals/cases.py`）和最近一次评测结果自动生成，覆盖 **48 条确定性机制测试 + 规则模式 / LLM 模式行为评测（正常 / 异常 / 边界三类）+ 15 条界面手工用例**，支持一条命令在任意日期复现。
