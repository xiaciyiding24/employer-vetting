"""共享工具：路径解析、配置加载、日期、URL 规范化、限速、缓存、原子写入、日志。

设计约束：
  - 仅标准库。网络相关能力在 sources/ 里按 requests 可用性降级。
  - 所有运行期产物默认落在技能包之外（系统临时目录），避免上传时被二进制拦截。
  - stdout 只能被 MCP 协议帧使用，日志一律走 stderr。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse, urlunparse

# 布局：{skill-root}/scripts/utils.py —— 技能根向上一层（Skill 包仅允许两级目录）
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
CONFIG_PATH = SCRIPTS_DIR / "config.json"
DATA_PACKAGE_DIR = PROJECT_ROOT / "references"
TEMPLATES_DIR = PROJECT_ROOT / "templates"

ENV_DATA_DIR = "EMPLOYER_VETTING_DATA_DIR"
ENV_EXPORT_DIR = "EMPLOYER_VETTING_EXPORT_DIR"

_KEEP_IN_QUERY = {"wd", "q", "query", "keyword", "kw", "searchword", "srchtxt", "searchKey", "kd"}
_TRACKING_PREFIXES = ("utm_", "ep_", "ie", "scn", "srcid", "cyc", "kt", "form", "ps", "pn")

_CONFIG_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# 日志：只写 stderr
# ---------------------------------------------------------------------------

def get_logger(name: str = "employer-vetting", level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger(f"ev.{name}")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------

def resolve_data_dir() -> Path:
    """运行期可写目录：只读知识库在 references/，台账一律不写回技能包。"""
    env = os.environ.get(ENV_DATA_DIR, "").strip()
    path = Path(env) if env else Path(tempfile.gettempdir()) / "employer-vetting" / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_export_dir(subdir: Optional[str] = None, config: Optional[Dict[str, Any]] = None) -> Path:
    """导出目录优先级：参数 env > config.report.default_output_dir > 系统临时目录。

    默认落临时目录，技能包内只留源码。
    """
    env = os.environ.get(ENV_EXPORT_DIR, "").strip()
    base = env
    if not base and config:
        base = str((config.get("report") or {}).get("default_output_dir") or "").strip()
    if not base:
        base = os.path.join(tempfile.gettempdir(), "employer-vetting")
    path = Path(base)
    if subdir:
        path = path / subdir
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_file(name: str) -> Path:
    """技能包内的静态知识文件（规则库/平台表/法条库）。"""
    return DATA_PACKAGE_DIR / name


def runtime_file(name: str) -> Path:
    """运行期可写文件（证据台账、MCP 源注册表、缓存）。"""
    path = resolve_data_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


# ---------------------------------------------------------------------------
# 配置与知识文件
# ---------------------------------------------------------------------------

def load_config() -> Dict[str, Any]:
    path = CONFIG_PATH
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        get_logger("config").warning("config.json 缺失，使用空配置")
        return {}
    except json.JSONDecodeError as exc:
        get_logger("config").error("config.json 解析失败：%s", exc)
        return {}


def load_json_asset(filename: str) -> Dict[str, Any]:
    """加载 references/ 下的静态知识文件。缺失时返回 {}，由调用方决定如何降级。"""
    path = data_file(filename)
    if not path.exists():
        get_logger("asset").warning("知识文件缺失：%s", filename)
        return {}
    try:
        with path.open(encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        get_logger("asset").error("知识文件 %s 解析失败：%s", filename, exc)
        return {}


def load_taxonomy() -> Dict[str, Any]:
    return load_json_asset("risk_taxonomy.json")


def load_platforms() -> Dict[str, Any]:
    return load_json_asset("platforms.json")


def load_legal_reference() -> Dict[str, Any]:
    return load_json_asset("legal_reference.json")


def load_salary_benchmarks() -> Dict[str, Any]:
    return load_json_asset("salary_benchmarks.json")


# ---------------------------------------------------------------------------
# 原子 JSON 读写
# ---------------------------------------------------------------------------

def read_json_file(path: Path, default: Any = None) -> Any:
    if not Path(path).exists():
        return default if default is not None else {}
    try:
        with Path(path).open(encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        # 损坏时备份而不是直接覆盖，用户数据不可再生。
        backup = Path(str(path) + ".corrupt")
        try:
            Path(path).replace(backup)
            get_logger("store").warning("%s 已损坏，原文件备份为 %s", path, backup)
        except OSError:
            pass
        return default if default is not None else {}


def write_json_atomic(path: Path, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}.{threading.get_ident()}")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


# ---------------------------------------------------------------------------
# 文本 / URL
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"[ \t　]+")
_NL_RE = re.compile(r"\n{3,}")
_TAG_RE = re.compile(r"<[^>]{0,400}>")
_ENTITIES = {
    "&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"',
    "&#39;": "'", "&apos;": "'", "&mdash;": "—", "&ndash;": "–",
    "&hellip;": "…", "&middot;": "·", "&ldquo;": "“", "&rdquo;": "”",
    "&lsquo;": "‘", "&rsquo;": "’", "&yen;": "¥",
}


def strip_tags(html: str) -> str:
    if not html:
        return ""
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    html = html.replace("<br", "\n<br").replace("</p>", "\n").replace("</div>", "\n")
    html = _TAG_RE.sub(" ", html)
    return unescape_html(html)


def unescape_html(text: str) -> str:
    if not text:
        return ""
    for entity, char in _ENTITIES.items():
        text = text.replace(entity, char)
    text = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))) if int(m.group(1)) < 0x110000 else "", text)
    text = re.sub(r"&#x([0-9a-fA-F]+);", lambda m: chr(int(m.group(1), 16)), text)
    return text


def clean_text(text: str, max_length: int = 0) -> str:
    """压缩空白、去零宽字符、可选截断。"""
    if not text:
        return ""
    text = unescape_html(text)
    text = re.sub(r"[\u200b-\u200f\u2028\u2029\ufeff]", "", text)
    text = _WS_RE.sub(" ", text)
    text = _NL_RE.sub("\n\n", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    text = text.strip()
    if max_length and len(text) > max_length:
        text = text[:max_length].rstrip() + "…"
    return text


def normalize_company_name(name: str) -> str:
    """公司名规范化：去常见后缀噪声与空白，用于同名归并。不改动主体字。"""
    if not name:
        return ""
    text = clean_text(str(name), max_length=120)
    text = re.sub(r"[（(]\s*(中国|上海|北京|深圳|广州|杭州)?\s*(区|市)?[^）)]{0,20}[)）]\s*$", "", text)
    text = re.sub(r"\s+", "", text)
    return text.strip(" -—·、,.，。;；:：")


def company_match_key(name: str) -> str:
    """用于把「XX科技有限公司」与「XX科技」归到同一实体的宽松键。"""
    text = normalize_company_name(name).lower()
    for token in ("股份有限公司", "有限责任公司", "有限公司", "集团", "科技", "信息", "技术",
                  "网络", "数据", "分公司", "子公司", "(", ")", "（", "）"):
        text = text.replace(token, "")
    return text or normalize_company_name(name).lower()


def evidence_text(item: Any, max_length: int = 0) -> str:
    """一条证据的可检索文本：正文优先，重复片段只留一份。

    标题、正文、摘录三份原样拼起来再截断，长帖的尾部会被前面的重复吃掉预算整段丢掉——
    用户明明粘了"无偿加班"，检测器却看不到，报告于是给出"未检出"。
    正文放在最前，是为了让万一的截断砍在次要字段上。
    """
    parts: List[str] = []
    for seg in (getattr(item, "content", "") or "",
                getattr(item, "title", "") or "",
                getattr(item, "quote", "") or ""):
        s = str(seg).strip()
        if s and not any(s == p or s in p for p in parts):
            parts.append(s)
    return clean_text("\n".join(parts), max_length=max_length)


_URL_RE = re.compile(r"https?://[^\s<>\"'，。；、）)】\[]+", re.IGNORECASE)


def extract_urls(text: str) -> List[str]:
    if not text:
        return []
    seen, out = set(), []
    for raw in _URL_RE.findall(text):
        url = raw.rstrip(".,;:!?、。」")
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def canonicalize_url(url: str) -> str:
    """剥离跟踪参数与小写化 host，让同一页面的不同链接归并为一条。"""
    if not url:
        return ""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return url.strip()
    if not parsed.netloc:
        return url.strip()
    kept: List[Tuple[str, str]] = []
    for pair in (parsed.query or "").split("&"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        low = key.lower()
        if low in _KEEP_IN_QUERY or not any(low.startswith(p) for p in _TRACKING_PREFIXES):
            if low in _KEEP_IN_QUERY:
                kept.append((key, value))
    query = "&".join(f"{k}={v}" for k, v in kept)
    path = unquote(parsed.path) or "/"
    path = re.sub(r"/index\.(html?|shtml|php)$", "/", path)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", query, ""))


def url_host(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except ValueError:
        return ""


def slugify(text: str, max_len: int = 60) -> str:
    """文件名安全化：中文保留，其余替换为下划线。"""
    cleaned = re.sub(r"[^\w一-鿿.-]+", "_", (text or "").strip())
    cleaned = re.sub(r"_{2,}", "_", cleaned).strip("._")
    return (cleaned or "untitled")[:max_len]


def encode_query(text: str) -> str:
    return quote(text or "", safe="")


def render_template(template: str, mapping: Dict[str, str]) -> str:
    """替换 {key} 与 {key_encoded}。缺键时留空并保留可读性。"""
    if not template:
        return ""
    out = template
    for key, value in (mapping or {}).items():
        encoded = encode_query(str(value))
        out = out.replace("{" + key + "_encoded}", encoded)
        out = out.replace("{" + key + "}", str(value))
    return re.sub(r"\{[a-z_]+(_encoded)?\}", "", out)


# ---------------------------------------------------------------------------
# 日期
# ---------------------------------------------------------------------------

_DATE_PATTERNS = [
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日", "%Y-%m", "%Y/%m",
    "%m-%d", "%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
]


def parse_date_loose(value: Any) -> Optional[str]:
    """尽力解析出 ISO yyyy-mm-dd；解析不出来返回 None（不猜日期）。"""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        except (OSError, ValueError, OverflowError):
            return None
    text = str(value).strip()
    if re.fullmatch(r"\d{10,13}", text):
        return parse_date_loose(int(text))
    m = re.search(r"(20\d{2})[-/.年]\s?(\d{1,2})(?:[-/.月]\s?(\d{1,2})?)?", text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        day = int(m.group(3)) if m.group(3) else 1
        try:
            return datetime(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            return None
    for pattern in _DATE_PATTERNS:
        try:
            return datetime.strptime(text[: len(pattern) + 4], pattern).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def days_ago(days: int) -> str:
    return (datetime.now() - timedelta(days=max(0, int(days)))).strftime("%Y-%m-%d")


def date_range(start: Optional[str] = None, end: Optional[str] = None,
               days: Optional[int] = None) -> Dict[str, Optional[str]]:
    """返回闭区间。days 优先（相对今天），end 按整天闭合。"""
    if days:
        start = days_ago(int(days))
        end = datetime.now().strftime("%Y-%m-%d")
    return {"start": start, "end": end,
            "start_parsed": parse_date_loose(start), "end_parsed": parse_date_loose(end)}


def in_date_range(date_str: Optional[str], start: Optional[str], end: Optional[str],
                  keep_undated: bool = True) -> bool:
    if not date_str:
        return keep_undated
    parsed = parse_date_loose(date_str)
    if not parsed:
        return keep_undated
    if start and parsed < parse_date_loose(start):
        return False
    if end:
        end_parsed = parse_date_loose(end)
        if end_parsed and parsed > end_parsed:
            return False
    return True


def age_days(date_str: Optional[str]) -> Optional[int]:
    parsed = parse_date_loose(date_str)
    if not parsed:
        return None
    try:
        return (datetime.now() - datetime.strptime(parsed, "%Y-%m-%d")).days
    except ValueError:
        return None


def time_bucket(date_str: Optional[str], buckets: Iterable[str]) -> str:
    """把日期落到 compare.timeline_buckets 里的桶。"""
    age = age_days(date_str)
    if age is None:
        return "未知时间"
    table = [("0-6月", 183), ("6-12月", 366), ("1-2年", 731), ("2-3年", 1096), ("3年以上", 10**9)]
    for label, upper in table:
        if age <= upper:
            return label
    return "3年以上"


# ---------------------------------------------------------------------------
# 限速 / 缓存 / 指纹
# ---------------------------------------------------------------------------

class RateLimiter:
    """随机间隔限速。min==max==0 时不限速。"""

    def __init__(self, min_seconds: float = 0.0, max_seconds: float = 0.0):
        self.min_seconds = max(0.0, float(min_seconds or 0))
        self.max_seconds = max(self.min_seconds, float(max_seconds or 0))
        self._last = 0.0

    def wait(self) -> float:
        if self.max_seconds <= 0:
            return 0.0
        elapsed = time.monotonic() - self._last
        needed = random.uniform(self.min_seconds, self.max_seconds)
        sleep_for = max(0.0, needed - elapsed)
        if sleep_for > 0:
            time.sleep(sleep_for)
        self._last = time.monotonic()
        return sleep_for

    @property
    def remaining(self) -> float:
        if self.max_seconds <= 0:
            return 0.0
        return max(0.0, random.uniform(self.min_seconds, self.max_seconds) - (time.monotonic() - self._last))


def content_fingerprint(text: str, extra: str = "") -> str:
    """内容指纹：小写、去空白与标点，用于跨来源去重。"""
    if not text:
        return hashlib.sha1((extra or "empty").encode("utf-8")).hexdigest()[:16]
    normalized = re.sub(r"[\s\W_]+", "", clean_text(text)).lower()
    normalized += (extra or "").lower()
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]


def stable_id(*parts: str) -> str:
    joined = "|".join(p or "" for p in parts)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]


class FileCache:
    """按 key 存 JSON 的小文件缓存，带 TTL。"""

    def __init__(self, subdir: str = "cache", max_age_days: Optional[float] = None):
        self.dir = resolve_data_dir() / subdir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.max_age_days = max_age_days

    def _path(self, key: str) -> Path:
        return self.dir / (stable_id(key) + ".json")

    def get(self, key: str) -> Optional[Any]:
        path = self._path(key)
        if not path.exists():
            return None
        if self.max_age_days:
            age = (time.time() - path.stat().st_mtime) / 86400.0
            if age > float(self.max_age_days):
                return None
        payload = read_json_file(path, default=None)
        return payload.get("value") if isinstance(payload, dict) else payload

    def set(self, key: str, value: Any) -> None:
        write_json_atomic(self._path(key), {"key": key, "saved_at": now_iso(), "value": value})

    def stats(self) -> Dict[str, Any]:
        files = list(self.dir.glob("*.json"))
        return {
            "entries": len(files),
            "bytes": sum(f.stat().st_size for f in files),
            "max_age_days": self.max_age_days,
            "dir": str(self.dir),
        }

    def clear(self) -> int:
        count = 0
        for path in self.dir.glob("*.json"):
            try:
                path.unlink()
                count += 1
            except OSError:
                continue
        return count


# ---------------------------------------------------------------------------
# 数值
# ---------------------------------------------------------------------------

def percentile(values: List[float], pct: float) -> Optional[float]:
    """线性插值分位数。样本 <2 返回 None（不编造）。"""
    nums = sorted(float(v) for v in (values or []) if isinstance(v, (int, float)) or str(v).replace(".", "", 1).isdigit())
    if len(nums) < 2:
        return None
    k = (len(nums) - 1) * max(0.0, min(1.0, float(pct)))
    lower = int(k)
    upper = min(lower + 1, len(nums) - 1)
    return nums[lower] + (nums[upper] - nums[lower]) * (k - lower)


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def safe_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if value is None or value == "":
            return default
        return float(str(value).replace(",", "").replace("，", "").strip())
    except (TypeError, ValueError):
        return default


def money_range(text: str) -> Tuple[Optional[float], Optional[float]]:
    """从『8-15K·13薪』『20k』『1.5万』这类薪资文本里抽出（月薪低, 月薪高），单位元。"""
    if not text:
        return None, None
    body = str(text).lower().replace(",", "")
    lo = hi = None
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~到至]\s*(\d+(?:\.\d+)?)\s*k", body)
    if m:
        lo, hi = float(m.group(1)) * 1000, float(m.group(2)) * 1000
    if lo is None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*k(?!\w)", body)
        if m:
            lo = hi = float(m.group(1)) * 1000
    if lo is None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*[-~到至]\s*(\d+(?:\.\d+)?)\s*(?:元|块)?\s*(?:/|每)?月?", body)
        if m:
            lo, hi = float(m.group(1)), float(m.group(2))
            if hi > 100000:
                lo = hi = None
    if lo is None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*万", body)
        if m:
            lo = hi = float(m.group(1)) * 10000
    if lo is None:
        m = re.search(r"(\d{3,6})\s*(?:元|块)?\s*(?:/|每)?月", body)
        if m:
            lo = hi = float(m.group(1))
    if lo is not None and hi is not None and hi < lo:
        lo, hi = hi, lo
    return lo, hi


def monthly_salary_from_annual(text: str) -> Optional[float]:
    """从年薪文本估算月薪，识别『N薪』结构。找不到返回 None。"""
    nums = [safe_float(n) for n in re.findall(r"\d+(?:\.\d+)?", str(text or "").replace(",", ""))]
    nums = [n for n in nums if n]
    if not nums:
        return None
    value = max(nums)
    if value < 20000:
        return None
    months = 12.0
    m = re.search(r"(\d{2})\s*薪", str(text or ""))
    if m and 12 <= int(m.group(1)) <= 24:
        months = float(m.group(1))
    return value / months


# ---------------------------------------------------------------------------
# 环境自检
# ---------------------------------------------------------------------------

def check_environment() -> Dict[str, Any]:
    report: Dict[str, Any] = {"python": sys.version.split()[0], "checks": []}
    try:
        import requests  # noqa: F401
        report["requests_available"] = True
    except ImportError:
        report["requests_available"] = False
    report["checks"].append({
        "item": "requests",
        "ok": report["requests_available"],
        "impact": "缺失时第②层直连抓取不可用，仍可用第①层 MCP 桥与第③层人工核查清单",
    })
    for name, loader in (("risk_taxonomy.json", load_taxonomy), ("platforms.json", load_platforms),
                         ("legal_reference.json", load_legal_reference),
                         ("salary_benchmarks.json", load_salary_benchmarks)):
        payload = loader()
        report["checks"].append({"item": name, "ok": bool(payload),
                                 "impact": "缺失时对应能力降级" if not payload else ""})
    dims = (load_taxonomy() or {}).get("dimensions") or []
    report["dimensions"] = len(dims)
    report["negative_dimensions"] = len([d for d in dims if d.get("category") == "negative"])
    report["positive_dimensions"] = len([d for d in dims if d.get("category") == "positive"])
    report["data_dir"] = str(resolve_data_dir())
    report["export_dir"] = str(resolve_export_dir())
    report["layer1_mcp_sources"] = len(list_external_sources())
    return report


def list_external_sources() -> List[Dict[str, Any]]:
    from mcp_registry import load_sources  # 延迟导入避免循环
    return load_sources()
