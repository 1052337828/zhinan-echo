"""轻量本地向量库：按用户隔离的 JSON + 内存缓存 + 余弦检索。

比赛/演示阶段零外部依赖（报名表 4.3：Demo 阶段可使用本地存储+轻量向量库）；
生产可无缝替换为 Milvus/Qdrant（接口保持一致）。

每个用户的文件形如：
    {"_meta": {"backend": "api" | "local", "model": "…", "dim": 1024},
     "<chunk_id>": {"chunk_id": 1, "file_id": 1, "course_id": 1, "vec": [...]}, ...}

同一个用户只允许一种后端的向量：API 嵌入模型产出语义向量，本地降级产出词面哈希向量，
两者放进同一个空间比相似度没有意义。写入时后端对不上会抛 BackendMismatch，
由上层（ingest.ensure_vector_backend）从资料正文整体重建一次。
"""
import json
import logging
import os
import threading
import time

import numpy as np

from ..config import settings

logger = logging.getLogger("zhinan.vector_store")

_META = "_meta"


class BackendMismatch(RuntimeError):
    """要写入的向量和库里存量向量的后端不一致：先整体重建，再写。"""


class LocalVectorStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[int, dict] = {}          # user_id -> 数据（内存里是权威副本，磁盘是它的快照）
        self._mats: dict[int, tuple | None] = {}   # user_id -> (data, 检索矩阵)；数据一变就作废
        os.makedirs(os.path.join(settings.data_dir, "vector_store"), exist_ok=True)

    def _path(self, user_id: int) -> str:
        return os.path.join(settings.data_dir, "vector_store", f"user_{user_id}.json")

    # ---------------- 读写文件 ----------------
    def _load(self, user_id: int) -> dict:
        if user_id in self._cache:
            return self._cache[user_id]
        path = self._path(user_id)
        data: dict = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    data = self._validate(json.load(f))
            except (OSError, ValueError, TypeError) as exc:      # json.JSONDecodeError 是 ValueError 的子类
                data = self._quarantine(path, exc)
        self._cache[user_id] = data
        self._mats[user_id] = None
        return data

    @staticmethod
    def _validate(data) -> dict:
        """结构不对就抛错，交给 _quarantine——宁可重建一次，也不要带着坏数据去检索。

        没有 _meta 的旧版文件不算坏：原样读进来，但 describe() 会说「来历不明」，上层随后整体重建。
        """
        if not isinstance(data, dict):
            raise ValueError("顶层不是一个对象")
        meta = data.get(_META)
        if _META in data and (not isinstance(meta, dict) or meta.get("backend") not in ("api", "local")):
            raise ValueError("_meta 不合法")
        dims = set()
        for key, item in data.items():
            if key == _META:
                continue
            vec = item.get("vec") if isinstance(item, dict) else None
            if not isinstance(vec, list) or not key.isdigit() or not isinstance(item.get("file_id"), int):
                raise ValueError(f"分块 {key} 的字段不合法")
            try:
                arr = np.asarray(vec, dtype=np.float32)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"分块 {key} 的向量不是数值列表") from exc
            if arr.ndim != 1 or arr.size == 0 or not bool(np.isfinite(arr).all()):
                raise ValueError(f"分块 {key} 的向量维度不对，或者含有 NaN / Inf")
            dims.add(int(arr.size))
        if len(dims) > 1 or (dims and isinstance(meta, dict) and meta.get("dim") and dims != {meta.get("dim")}):
            raise ValueError("向量维度不一致")
        return data

    def _quarantine(self, path: str, exc: Exception) -> dict:
        """文件读不出来（写了一半、磁盘坏块）：把原文件挪到一旁留证据，大声记日志，之后从资料正文重建。
        以前是悄悄当成空库、下一次写入直接覆盖，坏了都没人知道。"""
        backup = f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            os.replace(path, backup)
            logger.error("向量库文件 %s 已损坏（%s: %s），原文件挪到 %s；下一次写入 / 检索时会根据资料正文自动重建",
                         path, type(exc).__name__, exc, backup)
        except OSError as move_exc:
            logger.error("向量库文件 %s 已损坏（%s: %s），而且挪走备份失败（%s）；下一次写入时会直接重建覆盖",
                         path, type(exc).__name__, exc, move_exc)
        return {}

    def _save(self, user_id: int, data: dict) -> None:
        path = self._path(user_id)
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                # 先写临时文件再原子替换：写到一半断电也不会留下半个 JSON
                json.dump(data, f, ensure_ascii=False, allow_nan=False)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _commit(self, user_id: int, data: dict) -> None:
        """先落盘，成功后才把内存里的权威副本换成新的：任何一步失败，磁盘和内存都还是原来的样子。"""
        self._save(user_id, data)
        self._cache[user_id] = data
        self._mats[user_id] = None

    # ---------------- 元信息 ----------------
    def describe(self, user_id: int) -> tuple[str | None, str | None]:
        """(后端, 模型标识)。旧版文件没有 _meta，一律当作「来历不明」返回 (None, None)。"""
        with self._lock:
            data = self._load(user_id)
        meta = data.get(_META) or {}
        return meta.get("backend"), meta.get("model")

    def backend(self, user_id: int) -> str | None:
        return self.describe(user_id)[0]

    @staticmethod
    def _use_backend(data: dict, backend: str) -> None:
        have = (data.get(_META) or {}).get("backend")
        if have is not None and have != backend:
            raise BackendMismatch(f"向量库现在是 {have} 产出的，这次要写 {backend} 的向量")

    def _set_meta(self, data: dict, backend: str, model: str | None = None) -> None:
        # dim 从实际向量推导：嵌入模型换了维度，配置里的数字不一定跟得上
        dims = {len(v["vec"]) for _, v in self._items(data)}
        data[_META] = {"backend": backend,
                       "model": model if backend == "api" else "local-hash",
                       "dim": dims.pop() if len(dims) == 1 else 0}

    @staticmethod
    def _entry(it: dict) -> tuple[str, dict]:
        # 保留 6 位小数：文件小一半以上，余弦相似度的误差在 1e-5 量级
        vec = [round(float(x), 6) for x in it["vector"]]
        return str(int(it["chunk_id"])), {
            "chunk_id": int(it["chunk_id"]), "file_id": int(it["file_id"]),
            "course_id": it.get("course_id"), "vec": vec,
        }

    @staticmethod
    def _items(data: dict) -> list[tuple[str, dict]]:
        return [(k, v) for k, v in data.items() if k != _META and isinstance(v, dict)]

    # ---------------- 写 ----------------
    # 一律「先落盘、成功后再切换内存里的权威副本」：任何一步失败，磁盘和内存都还是原来的样子。
    def add(self, user_id: int, items: list[dict], backend: str = "local", model: str | None = None) -> None:
        """items: [{chunk_id, file_id, course_id, vector}]"""
        with self._lock:
            data = self._load(user_id)
            self._use_backend(data, backend)
            new = dict(data)
            for it in items:
                key, entry = self._entry(it)
                new[key] = entry
            self._set_meta(new, backend, model)
            self._commit(user_id, new)

    def replace_file(self, user_id: int, file_id: int, items: list[dict], backend: str = "local",
                     model: str | None = None) -> None:
        """整体替换一份资料的向量（换课程重建索引时用），只落盘一次。"""
        with self._lock:
            data = self._load(user_id)
            self._use_backend(data, backend)
            new = {k: v for k, v in data.items() if k == _META or v.get("file_id") != file_id}
            for it in items:
                key, entry = self._entry(it)
                new[key] = entry
            self._set_meta(new, backend, model)
            self._commit(user_id, new)

    def replace_all(self, user_id: int, items: list[dict], backend: str, model: str | None = None) -> None:
        """换后端 / 向量库损坏：这位用户的向量全部重写（上层已经从资料正文重新算过）。"""
        with self._lock:
            new = {}
            for it in items:
                key, entry = self._entry(it)
                new[key] = entry
            self._set_meta(new, backend, model)
            self._commit(user_id, new)

    def remove_file(self, user_id: int, file_id: int) -> None:
        with self._lock:
            data = self._load(user_id)
            if not any(v.get("file_id") == file_id for k, v in self._items(data)):
                return
            new = {k: v for k, v in data.items() if k == _META or v.get("file_id") != file_id}
            self._commit(user_id, new)

    # ---------------- 读 ----------------
    def audit(self, user_id: int, chunk_file: dict[int, int]) -> list[int]:
        """和数据库对账。chunk_file 是数据库里现有的分块 {chunk_id: file_id}。

        向量库里多出来的分块（数据库里已经没有这个分块了）直接清掉，省得越积越多；
        返回「有分块、却没有向量」的资料 id——进程在换向量和提交数据库之间崩溃会留下这种半成品，
        检索时发现就补上。
        """
        with self._lock:
            data = self._load(user_id)
            stale = [k for k, _ in self._items(data) if int(k) not in chunk_file]
            if stale:
                logger.info("用户 %s 的向量库里有 %d 个分块在数据库中已不存在，已清理", user_id, len(stale))
                new = {k: v for k, v in data.items() if k == _META or int(k) in chunk_file}
                self._commit(user_id, new)
                data = new
            covered = {v.get("file_id") for _, v in self._items(data)}
        out, seen = [], set()
        for file_id in chunk_file.values():
            if file_id not in covered and file_id not in seen:
                seen.add(file_id)
                out.append(file_id)
        return out

    def _matrix(self, user_id: int) -> tuple[list[int], np.ndarray, dict[int, dict]]:
        """(chunk_id 列表, 单位向量矩阵, chunk_id -> 条目)。矩阵只算一次，数据一变就重算。"""
        if user_id not in self._cache:
            self._load(user_id)
        data = self._cache[user_id]
        cached = self._mats.get(user_id)
        if cached is not None and cached[0] is data:
            return cached[1]
        items = self._items(data)
        ids = [v["chunk_id"] for _, v in items]
        info = {v["chunk_id"]: v for _, v in items}
        if items:
            arr = np.asarray([v["vec"] for _, v in items], dtype=np.float32)
            norms = np.linalg.norm(arr, axis=1)
            norms[norms == 0] = 1.0
            matrix = arr / norms[:, None]
        else:
            matrix = np.zeros((0, 0), dtype=np.float32)
        result = (ids, matrix, info)
        self._mats[user_id] = (data, result)
        return result

    def search(self, user_id: int, query_vec: list[float], top_k: int = 20,
               course_id: int | None = None, file_ids: list[int] | None = None) -> list[tuple[int, float]]:
        """余弦相似度检索，返回 [(chunk_id, score)]，分数从高到低。"""
        with self._lock:
            ids, matrix, info = self._matrix(user_id)
        if not ids:
            return []
        q = np.asarray(query_vec, dtype=np.float32)
        if q.ndim != 1 or q.shape[0] != matrix.shape[1] or not bool(np.isfinite(q).all()):
            # 维度都对不上还去比相似度，出来的分数纯属噪声
            logger.error("查询向量的维度和向量库不一致（%s vs %s），这次不做向量检索",
                         q.shape[0] if q.ndim == 1 else -1, matrix.shape[1])
            return []
        qn = float(np.linalg.norm(q)) or 1.0
        scores = matrix @ (q / qn)
        allowed = set(file_ids) if file_ids is not None else None
        for i, cid in enumerate(ids):
            entry = info[cid]
            if (course_id is not None and entry.get("course_id") != course_id) \
                    or (allowed is not None and entry.get("file_id") not in allowed):
                scores[i] = -np.inf
        order = np.argsort(-scores, kind="stable")[:top_k]
        return [(int(ids[i]), float(scores[i])) for i in order if np.isfinite(scores[i])]

    def count(self, user_id: int) -> int:
        with self._lock:
            return len(self._items(self._load(user_id)))


vector_store = LocalVectorStore()
