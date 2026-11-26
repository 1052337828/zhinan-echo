"""全局配置：读取 .env / 环境变量，所有外部依赖均可留空并自动降级。"""
import os
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "知南·Echo"
    app_desc: str = "学习DDL与资料管理智能体"

    # LLM（OpenAI 兼容协议，DeepSeek 原生支持 function calling / tool_calls）
    llm_api_base: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_fast_model: str = "deepseek-chat"   # DeepSeek 无独立轻量模型，主模型即可
    llm_temperature: float = 0.3
    llm_max_tokens: int = 2048

    # 多模态视觉模型（可选，OpenAI Vision 兼容协议，用于群通知截图识别 DDL；
    # 未配置时自动回退到本地 PaddleOCR）
    vision_api_base: str = ""
    vision_api_key: str = ""
    vision_model: str = ""

    # Embedding（OpenAI 兼容协议，推荐 SiliconFlow BGE-M3）
    embedding_api_base: str = "https://api.siliconflow.cn/v1"
    embedding_api_key: str = ""
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024

    # 数据库：默认 SQLite，生产可切 PostgreSQL（与报名表技术路线一致）
    database_url: str = "sqlite:///./data/zhinan.db"

    jwt_secret: str = "zhinan-echo-dev-secret-change-me"
    jwt_expire_hours: int = 72

    # 运行环境：production 时启动会做更严格的检查（JWT 密钥必须是自定义值等）
    environment: str = "development"
    # 允许跨域访问接口的前端来源，逗号分隔。留空 = 只允许同源和本机开发地址（Vite 默认端口）
    cors_origins: str = ""
    desktop_mode: bool = False          # 桌面服务仅接受同源前端请求
    # 登录 / 注册接口的限流：同一来源每分钟最多尝试次数
    login_rate_limit_per_minute: int = 10

    # 模型调用的超时与重试上限（秒）。一轮对话里最多走十几步，所以单步必须有上限
    llm_timeout_seconds: int = 45
    # 一轮对话的总时限：超过就停下，把已经办成的部分如实告诉用户
    agent_turn_budget_seconds: int = 120

    # 日志：运行日志与访问日志写到这里（留空 = data/logs），按天切分、保留 N 天
    log_dir: str = ""
    log_backup_days: int = 14
    log_level: str = "INFO"

    # 演示与开放程度
    seed_demo: bool = True              # 启动时是否创建演示账号 demo1 / demo2 / demo3
    allow_register: bool = True         # 是否开放注册
    chat_rate_limit_per_hour: int = 120  # 每个用户每小时最多发起多少轮对话（保护模型额度）
    # 允许访问的主机名 / IP，逗号分隔（防 Host 头伪造）。留空 = 不限制
    trusted_hosts: str = ""

    # 邮件提醒（可选）
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""

    data_dir: str = "./data"
    max_upload_mb: int = 50
    # 对话里「按路径导入文件」时额外允许读取的目录，逗号或分号分隔。
    # 默认只放行数据目录下的 imports/、seed_files/ 和项目里的「学习资料」目录。
    import_dirs: str = ""

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key.strip())

    @property
    def vision_enabled(self) -> bool:
        return bool(self.vision_model.strip() and (self.vision_api_key.strip() or self.llm_api_key.strip()))

    @property
    def embedding_enabled(self) -> bool:
        return bool(self.embedding_api_key.strip())

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host.strip() and self.smtp_user.strip())

    def ensure_dirs(self) -> None:
        for sub in ("uploads", "vector_store", "exports"):
            os.makedirs(os.path.join(self.data_dir, sub), exist_ok=True)
        os.makedirs(os.path.dirname(self.database_url.split("///")[-1]) or ".", exist_ok=True)


settings = Settings()
