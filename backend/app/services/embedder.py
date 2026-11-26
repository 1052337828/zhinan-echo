"""Embedding 服务：OpenAI 兼容 API（BGE-M3）优先，未配置时降级为本地 n-gram 哈希向量。

本地降级方案保证零 Key 演示可用；配置 SiliconFlow 的 BAAI/bge-m3 后即为报名表的技术路线。

两种向量是不同的「语言」：API 模型产出的是语义向量，本地是词面哈希向量，维度和数值分布都不一样，
放到同一个空间里比相似度没有意义。所以每次向量化都会报告「实际是哪种后端产出的」，
由 vector_store 保证同一个用户的向量只有一种；不一致时由 ingest 从资料正文整体重建。
"""
import hashlib
import logging
import math
import re
from collections import Counter

import httpx

from ..config import settings

logger = logging.getLogger("zhinan.embed")

_WORD = re.compile(r"[a-zA-Z0-9]+")
_LOCAL_DIM = 1024


class EmbeddingUnavailable(RuntimeError):
    """指定了后端（只要 API）而它偏偏不可用。"""


def tokenize_for_local(text: str) -> list[str]:
    """中文按字符 bigram + unigram，英文按单词，用于本地哈希向量与 BM25。"""
    tokens: list[str] = []
    for word in _WORD.findall(text.lower()):
        tokens.append(word)
    cjk = re.findall(r"[\u4e00-\u9fff]", text)
    tokens.extend(cjk)
    tokens.extend(a + b for a, b in zip(cjk, cjk[1:]))
    return tokens


def _local_embed(text: str) -> list[float]:
    """词面哈希向量：罕见词权重更高（近似 IDF），整体归一化。不依赖任何外部服务。"""
    vec = [0.0] * _LOCAL_DIM
    tf = Counter(tokenize_for_local(text))
    for token, count in tf.items():
        h = int(hashlib.md5(token.encode()).hexdigest(), 16)
        idx = h % _LOCAL_DIM
        sign = 1.0 if ((h >> 64) & 1) == 0 else -1.0
        weight = 1.0 + math.log(1.0 + count)
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


class EmbeddingService:
    @property
    def enabled(self) -> bool:
        return settings.embedding_enabled

    @property
    def backend(self) -> str:
        """配置上想用的后端：配了 Key 就是 api，否则是 local。"""
        return "api" if settings.embedding_enabled else "local"

    def model_name(self, backend: str) -> str:
        """向量库 _meta 里记的模型标识：换了嵌入模型，旧向量就得整体重建。"""
        return settings.embedding_model if backend == "api" else "local-hash"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """批量向量化；API 失败时降级本地方案，保证主流程不中断。"""
        return (await self.embed_with_backend(texts))[0]

    async def embed_with_backend(self, texts: list[str],
                                 backend: str | None = None) -> tuple[list[list[float]], str]:
        """返回 (向量列表, 实际使用的后端)。

        backend=None：用配置的后端，API 失败就降级本地并打 warning；
        backend="local"：只用本地哈希；backend="api"：只用 API，失败抛 EmbeddingUnavailable，
        由调用方决定怎么办（检索时这次只走关键词；重建向量库时整体退回本地）。
        """
        if not texts:
            return [], backend or self.backend
        want = backend or self.backend
        if want == "api":
            result = await self._embed_api(texts)
            if result is not None:
                return result, "api"
            if backend is None:
                logger.warning("Embedding API 调用失败，这批文本降级为本地哈希向量")
            else:
                raise EmbeddingUnavailable("Embedding API 暂时不可用")
        return await _local_embed_many(texts), "local"

    async def _embed_api(self, texts: list[str]) -> list[list[float]] | None:
        """调 OpenAI 兼容的 /embeddings；任何一批出错就整批放弃（返回 None），日志里不带 Key。"""
        all_vecs: list[list[float]] = []
        batch = 16
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                for i in range(0, len(texts), batch):
                    part = texts[i:i + batch]
                    resp = await client.post(
                        f"{settings.embedding_api_base.rstrip('/')}/embeddings",
                        json={"model": settings.embedding_model, "input": part},
                        headers={"Authorization": f"Bearer {settings.embedding_api_key}"},
                    )
                    resp.raise_for_status()
                    data = sorted(resp.json()["data"], key=lambda d: d["index"])
                    vecs = [d.get("embedding") for d in data]
                    # 条数对不上、不是数字列表、维度不一致，都当作这一批失败
                    ok = len(vecs) == len(part) and all(
                        isinstance(v, list) and v
                        and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)
                        for v in vecs)
                    ok = ok and len({len(v) for v in vecs}) == 1
                    if not ok:
                        logger.warning("Embedding API 第 %d 批返回格式不对，整批放弃", i // batch)
                        return None
                    all_vecs.extend(vecs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Embedding API 调用失败(%s): %s", type(exc).__name__, str(exc)[:160])
            return None
        return all_vecs


async def _local_embed_many(texts: list[str]) -> list[list[float]]:
    """本地哈希是纯 CPU 计算，分块多的时候放线程池，别卡住事件循环。"""
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(lambda: [_local_embed(t) for t in texts])


embedder = EmbeddingService()
