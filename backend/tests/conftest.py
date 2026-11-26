"""pytest 公共夹具：让测试可以直接 import app，并且绝不碰真实数据和真实 Key。

在 backend 目录下运行：python -m pytest tests -q
"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

# 环境变量的优先级高于 .env：在任何 app 模块被 import 之前，先把数据库、数据目录和 Key 都指向临时位置
_TMP = os.environ.get("ZHINAN_TEST_DATA_DIR") or tempfile.mkdtemp(prefix="echo-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP}/test.db"
os.environ["DATA_DIR"] = _TMP
os.environ.setdefault("ZHINAN_MATERIALS_DIR", str(Path(_TMP) / "no_materials"))
for _key in ("LLM_API_KEY", "EMBEDDING_API_KEY", "SMTP_HOST", "VISION_API_KEY", "VISION_MODEL"):
    os.environ[_key] = ""
