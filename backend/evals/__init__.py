"""知南·Echo 智能体评测套件。

两层：
- mechanics：确定性机制测试。用脚本化的假模型驱动真实 agent 图，零 API 消耗，
  验证循环结构、中断恢复、会话记忆、工具权限这些“管道”是否正确。
- behavior：行为评测。对真实智能体说话，检查最终结果（数据库状态、回复、卡片），
  规则降级模式和 LLM 模式用同一套用例，便于公平对比。

用法（在 backend 目录下）：
    python -m evals.run_evals                      # 全部：机制 + 规则 + LLM
    python -m evals.run_evals --mode rule          # 只跑规则模式，零 API 消耗
    python -m evals.run_evals --mode mechanics     # 只跑机制测试，零 API 消耗
    python -m evals.run_evals --mode llm           # 只跑 LLM 模式（需 .env 里的 Key）
    python -m evals.run_evals --filter ddl         # 只跑 id 含 ddl 的用例
"""
