"""第②层的 HTTP 底座：requests 守护导入 + 限速 + 缓存 + 反爬页识别。

为什么 requests 用 try-import：技能硬性要求"只用标准库也能跑"，
缺 requests 时第②层必须整体降级为 unavailable 并如实报告，而不是 ImportError 崩掉。
反爬页识别是诚实性的关键：命中验证码/滑块页时返回 blocked，
绝不允许把"安全验证"四个字当成公司风险证据入库。
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from utils import RateLimiter, FileCache, clean_text, get_logger, load_config, strip_tags

try:  # 守护导入：缺失时 REQUESTS_AVAILABLE=False，上层据此降级
    import requests  # type: ignore
    REQUESTS_AVAILABLE = True
    _IMPORT_ERROR = ""
except ImportError as exc:  # pragma: no cover - 取决于运行环境
    requests = None  # type: ignore[assignment]
    REQUESTS_AVAILABLE = False
    _IMPORT_ERROR = str(exc)

logger = get_logger("http")

#: 反爬/验证页特征。命中即判 blocked，正文绝不入库。
_BLOCK_PATTERNS = re.compile(
    r"(安全验证|请完成验证|滑动验证|验证码加载|拖动滑块|人机验证|"
    r"captcha|CAPTCHA|Access denied|access denied|请登录后继续|访问过于频繁|"
    r"您的访问出错了|unusual traffic)",
    re.IGNORECASE,
)

_DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def is_block_page(html: str) -> bool:
    """只看头部与标题区，避免正文里正常讨论"验证码"的帖子被误判。"""
    if not html:
        return False
    head = html[:4000]
    title = re.search(r"<title[^>]*>(.{0,200}?)</title>", head, re.S | re.I)
    probe = head if not title else head + " " + title.group(1)
    return bool(_BLOCK_PATTERNS.search(probe))


class HttpFetcher:
    """带限速/缓存/重试的 GET 客户端。session 惰性创建，导入期零副作用。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = (config if config is not None else (load_config() or {})).get("network") or {}
        self.timeout = float(cfg.get("timeout") or 20)
        self.max_retries = int(cfg.get("max_retries") or 2)
        self.retry_backoff = float(cfg.get("retry_backoff") or 1.8)
        self.raise_on_block = bool(cfg.get("raise_on_block") or False)
        self.cache_ttl_days = float(cfg.get("cache_max_age_days") or 7)
        self._ua = str(cfg.get("user_agent") or _DEFAULT_UA)
        proxy = cfg.get("proxy")
        self.proxies = {"http": proxy, "https": proxy} if proxy else None
        self.rate = RateLimiter(cfg.get("rate_limit_min", 2.0), cfg.get("rate_limit_max", 6.0))
        self._session = None
        self._cache: Optional[FileCache] = None

    # -- 惰性资源：构造 HttpFetcher() 本身不碰磁盘/网络 -----------------------

    @property
    def cache(self) -> FileCache:
        if self._cache is None:
            self._cache = FileCache("http_cache", max_age_days=self.cache_ttl_days)
        return self._cache

    @property
    def session(self):
        if self._session is None and REQUESTS_AVAILABLE:
            self._session = requests.Session()  # type: ignore[union-attr]
            self._session.headers.update({
                "User-Agent": self._ua,
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            })
        return self._session

    def available(self) -> bool:
        return REQUESTS_AVAILABLE

    def unavailable_reason(self) -> str:
        return f"requests 库不可用（{_IMPORT_ERROR}），第②层直连抓取降级为不可用" if not REQUESTS_AVAILABLE else ""

    # -- 抓取 ---------------------------------------------------------------

    def get(self, url: str, params: Optional[Dict[str, Any]] = None,
            referer: str = "", extra_headers: Optional[Dict[str, str]] = None,
            use_cache: bool = True) -> Dict[str, Any]:
        """返回 {"ok","status_code","text","blocked","blocked_reason","from_cache","error"}。

        任何网络异常都收敛成结构化状态，不向上抛——单平台失败不能拖垮整层。
        """
        result = {"ok": False, "status_code": 0, "text": "", "blocked": False,
                  "blocked_reason": "", "from_cache": False, "error": ""}
        if not REQUESTS_AVAILABLE:
            result["error"] = self.unavailable_reason()
            return result
        key = url + "?" + urlencode({k: str(v) for k, v in (params or {}).items()})
        if use_cache:
            cached = self.cache.get(key)
            if isinstance(cached, dict):
                result.update(cached)
                result["from_cache"] = True
                return result

        headers = {"Referer": referer} if referer else {}
        headers.update(extra_headers or {})
        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self.rate.wait()
            try:
                resp = self.session.get(url, params=params, headers=headers,
                                        timeout=self.timeout, proxies=self.proxies)
                result["status_code"] = int(resp.status_code)
                text = self._decode(resp)
                if resp.status_code in (401, 403, 429) or is_block_page(text):
                    result["blocked"] = True
                    result["blocked_reason"] = (
                        f"HTTP {resp.status_code}" if resp.status_code in (401, 403, 429)
                        else "命中反爬/验证页")
                    if self.raise_on_block:
                        raise RuntimeError(result["blocked_reason"])
                    logger.info("blocked %s: %s", url, result["blocked_reason"])
                    self._store(key, result) if use_cache else None
                    return result
                if resp.status_code >= 400:
                    result["error"] = f"HTTP {resp.status_code}"
                    return result
                result.update({"ok": True, "text": text})
                if use_cache:
                    self._store(key, result)
                return result
            except Exception as exc:  # requests 的异常族太杂，统一兜底
                last_exc = exc
                if result["blocked"]:  # raise_on_block 路径：已被判 blocked，不再重试
                    return result
                wait = self.retry_backoff ** attempt
                logger.warning("抓取失败(%s/%s) %s: %s", attempt + 1, self.max_retries + 1, url, exc)
                if attempt < self.max_retries:
                    time.sleep(wait)
        result["error"] = f"网络异常：{last_exc}"[:200]
        return result

    @staticmethod
    def _decode(resp) -> str:
        """优先按响应头猜编码，避免 requests 默认 latin-1 把中文站解码成乱码。"""
        raw = resp.content or b""
        for enc in (resp.encoding, "utf-8", "gb18030"):
            if not enc:
                continue
            try:
                return raw.decode(enc, "strict")
            except (UnicodeDecodeError, LookupError):
                continue
        return raw.decode("utf-8", "replace")

    def _store(self, key: str, payload: Dict[str, Any]) -> None:
        try:
            self.cache.set(key, {k: payload[k] for k in
                                 ("ok", "status_code", "text", "blocked", "blocked_reason", "error")})
        except OSError as exc:  # 缓存写失败不能让抓到的数据丢
            logger.warning("http 缓存写入失败：%s", exc)

    def get_text(self, url: str, **kwargs: Any) -> str:
        return clean_text(strip_tags(self.get(url, **kwargs).get("text", "")))
