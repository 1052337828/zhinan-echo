"""接口限流：进程内的滑动窗口计数器。

登录、注册这类「带凭据来试一次」的接口必须防暴力破解。按「来源 IP（登录再加用户名）」计数，
窗口内超过上限就返回 429。数据只放在内存里，重启即清零——单进程部署足够用，不为这个引入 Redis。

其他路由接入只需要两行：
    enforce(get_limiter("feedback", 20), client_ip(request))
或者做成依赖：`rl = Depends(ip_rate_limit("feedback", 20))`。
"""
import math
import threading
import time

from fastapi import HTTPException, Request

from ..config import settings


class SlidingWindowLimiter:
    """滑动窗口限流器：window_seconds 内最多放行 limit 次。线程安全。

    limit <= 0 表示不限制。
    """

    def __init__(self, limit: int, window_seconds: int) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._hits: dict[str, list[float]] = {}       # key -> 窗口内每次放行的时间点（单调递增）
        self._lock = threading.Lock()
        self._pruned_at = time.monotonic()

    def allow(self, key: str) -> bool:
        """这次请求是否放行；放行的同时记一笔。被拒绝的请求不计数，不会被攻击者用来「锁死」别人。"""
        if self.limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            hits = [t for t in self._hits.get(key, ()) if t > cutoff]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            self._prune(now, cutoff)
            return True

    def retry_after(self, key: str) -> int:
        """还要等多少秒才会再放行（向上取整，至少 1 秒）。"""
        with self._lock:
            hits = self._hits.get(key, ())
            if not hits:
                return 0
            wait = self.window_seconds - (time.monotonic() - hits[0])
        return max(1, math.ceil(wait))

    def _prune(self, now: float, cutoff: float) -> None:
        """每个窗口清理一次早就没再出现的 key，避免内存随访问量无限增长。调用方需持锁。"""
        if now - self._pruned_at < self.window_seconds:
            return
        self._pruned_at = now
        for key in [k for k, v in self._hits.items() if v[-1] <= cutoff]:
            self._hits.pop(key, None)


_limiters: dict[str, SlidingWindowLimiter] = {}


def get_limiter(name: str, limit: int | None = None, window_seconds: int = 60) -> SlidingWindowLimiter:
    """按名字取限流器（同名复用同一个实例）。limit 不传就用 .env 里的 LOGIN_RATE_LIMIT_PER_MINUTE。"""
    limiter = _limiters.get(name)
    if limiter is None:
        limiter = _limiters[name] = SlidingWindowLimiter(
            settings.login_rate_limit_per_minute if limit is None else limit, window_seconds)
    return limiter


def client_ip(request: Request) -> str:
    """来源 IP：有 X-Forwarded-For（反向代理加的）取第一个，否则取直连地址。

    注意：直连后端时这个头可以伪造。所以限流只是防暴力破解的第二道防线，
    真正的保障是慢速密码哈希；生产环境请始终让后端只在 nginx 之后可达。
    """
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or "unknown"
    client = request.client
    return client.host if client else "unknown"


def enforce(limiter: SlidingWindowLimiter, key: str) -> None:
    """超过上限直接抛 429，并告诉客户端多久后再试。"""
    if limiter.allow(key):
        return
    wait = limiter.retry_after(key)
    raise HTTPException(status_code=429, detail=f"尝试次数过于频繁，请 {wait} 秒后再试",
                        headers={"Retry-After": str(wait)})


def ip_rate_limit(name: str, limit: int | None = None, window_seconds: int = 60):
    """FastAPI 依赖工厂：按来源 IP 限流。用法 `_: None = Depends(ip_rate_limit("feedback", 20))`。"""
    def dependency(request: Request) -> None:
        enforce(get_limiter(name, limit, window_seconds), client_ip(request))
    return dependency
