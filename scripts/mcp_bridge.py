"""第①层：外部 MCP Server 桥（stdio 子进程 + JSON-RPC 2.0 行分隔协议）。

关键约束与对策：
  - stdout 被协议帧独占：本模块任何地方不得 print，日志走 core.utils.get_logger（stderr）。
  - 凭证零明文：配置里只写环境变量名（env: {"PARAM": "ENV_VAR_NAME"}），
    桥在 spawn 时查 os.environ 注入子进程；值不落任何文件、不进任何日志。
  - 未配置任何源时静默返回 {"status": "not_configured"}，绝不抛错——
    第②③层必须照常运行。
  - 协议帧同时兼容换行分隔 JSON 与 LSP 式 Content-Length 头（现实服务器两种都有），
    读线程按字节读，坏帧跳过而不崩连接。
  - 连续失败进入冷却，避免每次都拖慢整个 collect；恢复靠健康文件时间戳。
"""
from __future__ import annotations

import json
import os
import queue
import shlex
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from models import (
    Evidence, LAYER_MCP, SOURCE_AUTHORITATIVE, SOURCE_FORUM,
    SOURCE_RECRUITMENT, SOURCE_REVIEW, SOURCE_SOCIAL, SOURCE_USER,
)
from text_analysis import annotate
from mcp_registry import load_sources, record_status
from utils import (
    FileCache, clean_text, get_logger, load_config, now_iso, read_json_file,
    runtime_file, write_json_atomic,
)

logger = get_logger("mcp-bridge")

PROTOCOL_VERSION = "2024-11-05"
HEALTH_FILE = "mcp_health.json"
_FAILURE_THRESHOLD = 3
_COOLDOWN_SECONDS = 600

_CATEGORY_SOURCE_TYPE = {
    "recruitment": SOURCE_RECRUITMENT,
    "review": SOURCE_REVIEW,
    "social": SOURCE_SOCIAL,
    "forum": SOURCE_FORUM,
    "authoritative": SOURCE_AUTHORITATIVE,
    "arbitration": SOURCE_AUTHORITATIVE,
    "search": SOURCE_USER,
}


class McpBridgeError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 stdio 客户端
# ---------------------------------------------------------------------------

class StdioMcpClient:
    """一个外部 MCP Server 的子进程客户端。只在与服务器通信时使用日志，不打印。"""

    def __init__(self, argv: List[str], env: Optional[Dict[str, str]] = None,
                 working_dir: str = "", handshake_timeout: float = 15.0,
                 call_timeout: float = 60.0, name: str = "mcp") -> None:
        self.argv = list(argv)
        self.env_add = dict(env or {})
        self.working_dir = working_dir or None
        self.handshake_timeout = float(handshake_timeout)
        self.call_timeout = float(call_timeout)
        self.name = name
        self._proc: Optional[subprocess.Popen] = None
        self._next_id = 0
        self._lock = threading.Lock()
        self._responses: Dict[int, Dict[str, Any]] = {}
        self._events: Dict[int, threading.Event] = {}
        self._reader: Optional[threading.Thread] = None
        self._stderr_tail: List[str] = []
        self.server_info: Dict[str, Any] = {}

    # -- 生命周期 -----------------------------------------------------------

    def start(self) -> None:
        if self._proc is not None:
            return
        env = os.environ.copy()
        env.update({k: str(v) for k, v in self.env_add.items()})
        try:
            self._proc = subprocess.Popen(
                self.argv, cwd=self.working_dir, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, bufsize=0)
        except OSError as exc:
            raise McpBridgeError(f"无法启动子进程 {self.argv[:2]}：{exc}") from exc
        self._reader = threading.Thread(target=self._read_loop, daemon=True, name=f"mcp-read-{self.name}")
        self._reader.start()
        threading.Thread(target=self._drain_stderr, daemon=True, name=f"mcp-err-{self.name}").start()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass

    def __enter__(self) -> "StdioMcpClient":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- 协议 ---------------------------------------------------------------

    def _write(self, payload: Dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise McpBridgeError("客户端未启动")
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        except OSError as exc:
            raise McpBridgeError(f"写管道失败：{exc}") from exc

    def _read_message(self) -> Optional[Dict[str, Any]]:
        """兼容两种帧格式：裸 JSON 行；Content-Length 头 + JSON 体。"""
        assert self._proc and self._proc.stdout
        stream = self._proc.stdout
        while True:
            line = stream.readline()
            if not line:
                return None
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            if text.lower().startswith("content-length:"):
                try:
                    length = int(text.split(":", 1)[1].strip())
                except ValueError:
                    continue
                while True:
                    blank = stream.readline()
                    if not blank or blank.strip() == b"":
                        break
                body = stream.read(length)
                try:
                    return json.loads(body.decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    continue
                # 下一条
                continue
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                logger.debug("跳过坏帧：%s", text[:120])
                continue

    def _read_loop(self) -> None:
        while True:
            try:
                msg = self._read_message()
            except (OSError, ValueError):
                return
            if msg is None:
                return
            mid = msg.get("id")
            if isinstance(mid, int) and mid in self._events:
                with self._lock:
                    self._responses[mid] = msg
                self._events[mid].set()
            # 通知/进度：忽略但留最后一条供错误诊断
            elif "method" in msg:
                with self._lock:
                    self._responses.setdefault("_last_notify", msg)

    def _drain_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        for raw in self._proc.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self._stderr_tail.append(line)
                del self._stderr_tail[:-8]

    def request(self, method: str, params: Optional[Dict[str, Any]] = None,
                timeout: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            self._next_id += 1
            mid = self._next_id
            event = threading.Event()
            self._events[mid] = event
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)
        if not event.wait(timeout or self.call_timeout):
            raise McpBridgeError(f"{method} 超时（{timeout or self.call_timeout}s）。stderr: "
                                 + " | ".join(self._stderr_tail[-3:])[:200])
        with self._lock:
            msg = self._responses.pop(mid, {})
            self._events.pop(mid, None)
        if "error" in msg:
            err = msg["error"] or {}
            raise McpBridgeError(f"{method} 返回错误 {err.get('code')}: {str(err.get('message'))[:200]}")
        return msg.get("result") or {}

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._write(payload)

    # -- MCP 语义 -----------------------------------------------------------

    def initialize(self) -> Dict[str, Any]:
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "employer-vetting",
                           "version": str((load_config() or {}).get("version") or "0.0.0")},
        }, timeout=self.handshake_timeout)
        self.server_info = result
        self.notify("notifications/initialized", {})
        return result

    def list_tools(self) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = []
        cursor = ""
        for _ in range(5):  # 游标分页上限，防坏服务器无限循环
            result = self.request("tools/list", {"cursor": cursor} if cursor else {},
                                  timeout=self.handshake_timeout)
            tools.extend(t for t in (result.get("tools") or []) if isinstance(t, dict))
            cursor = str(result.get("nextCursor") or "")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: Dict[str, Any],
                  timeout: Optional[float] = None) -> Dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments},
                            timeout=timeout or self.call_timeout)


# ---------------------------------------------------------------------------
# 路由与参数构造
# ---------------------------------------------------------------------------

def routing_table(config: Optional[Dict[str, Any]] = None) -> Dict[str, List[str]]:
    cfg = config if config is not None else (load_config() or {})
    table = {k: [str(w).lower() for w in v]
             for k, v in (cfg.get("routing_keywords") or {}).items() if isinstance(v, list)}
    table.pop("note", None)
    return table


def classify_tool(tool: Dict[str, Any], table: Dict[str, List[str]]) -> List[str]:
    """按工具名+描述命中 routing_keywords，返回类别列表（可能多类）。"""
    blob = " ".join([str(tool.get("name") or ""), str(tool.get("description") or ""),
                     str(tool.get("title") or "")]).lower()
    hits = []
    for category, keywords in table.items():
        if category == "note":
            continue
        if any(k and k in blob for k in keywords):
            hits.append(category)
    return hits


def wanted_categories(dimensions: Optional[List[str]] = None) -> List[str]:
    """维度粗归到路由类别：仲裁/工商→authoritative+arbitration，其余默认全类别扫描。"""
    base = ["recruitment", "review", "social", "forum", "authoritative", "arbitration", "search"]
    if not dimensions:
        return base
    wanted: List[str] = []
    joined = " ".join(dimensions)
    if "arbitration" in joined or "labor" in joined:
        wanted += ["authoritative", "arbitration"]
    if "wage" in joined or "overtime" in joined or "layoff" in joined:
        wanted += ["forum", "social"]
    if "recruit" in joined or "scheme" in joined:
        wanted += ["recruitment", "review"]
    return list(dict.fromkeys(wanted + ["search"])) or base


def _string_props(schema: Dict[str, Any]) -> List[str]:
    props = (schema or {}).get("properties") or {}
    return [k for k, v in props.items()
            if isinstance(v, dict) and str(v.get("type", "string")).lower() in ("string", "array")]


_QUERY_PARAM_HINTS = ("query", "keyword", "q", "search", "company", "name", "text", "question", "wd")


def build_arguments(tool: Dict[str, Any], company: str, city: str, query: str) -> Dict[str, Any]:
    """猜参数名填检索式：只填字符串型且名字像检索词的参数，宁缺毋滥。"""
    schema = tool.get("inputSchema") or {}
    props = _string_props(schema)
    required = list(schema.get("required") or [])
    args: Dict[str, Any] = {}
    for prop in props:
        low = prop.lower()
        if any(h in low for h in _QUERY_PARAM_HINTS):
            args[prop] = query
            break
    else:
        if required:
            args[required[0]] = query
    if city:
        for prop in props:
            if prop.lower() in ("city", "location", "region"):
                args[prop] = city
                break
    return args


def queries_for_tool(company: str, dimensions: Optional[List[str]]) -> List[str]:
    queries = [company]
    dim_words = {
        "labor_arbitration": "劳动仲裁", "wage_arrears": "拖欠工资",
        "overtime_996": "加班 996", "malicious_layoff": "裁员",
        "fake_recruitment": "虚假招聘", "hr_scheme_theft": "面试 方案",
    }
    for dim in dimensions or []:
        word = dim_words.get(dim)
        if word and len(queries) < 3:
            queries.append(f"{company} {word}")
    return queries


# ---------------------------------------------------------------------------
# 结果归一化
# ---------------------------------------------------------------------------

def _pick(item: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def normalize_call_result(tool: Dict[str, Any], categories: List[str], company: str,
                          call_result: Dict[str, Any]) -> List[Evidence]:
    """tools/call 结果 → Evidence。结构化条目逐条建，纯文本整段建一条。"""
    source_type = SOURCE_USER
    for cat in categories:
        if cat in _CATEGORY_SOURCE_TYPE:
            source_type = _CATEGORY_SOURCE_TYPE[cat]
            if cat != "search":
                break
    platform = _pick(tool, "name", "title") or "外部MCP"
    content_items = call_result.get("content") or []
    texts: List[str] = []
    for part in content_items:
        if isinstance(part, dict) and part.get("type") == "text":
            texts.append(str(part.get("text") or ""))
        elif isinstance(part, dict) and part.get("type") == "resource":
            resource = part.get("resource") or {}
            texts.append(str(resource.get("text") or ""))
    embedded = call_result.get("structuredContent")
    if isinstance(embedded, (dict, list)):
        texts.append(json.dumps(embedded, ensure_ascii=False))

    evidence: List[Evidence] = []
    for text in texts:
        if not text.strip():
            continue
        parsed: Any = None
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            parsed = None
        records = _extract_records(parsed)
        if records:
            for rec in records:
                title = _pick(rec, "title", "name", "subject")
                body = _pick(rec, "content", "text", "description", "summary", "snippet", "abstract") \
                    or title or json.dumps(rec, ensure_ascii=False)[:1500]
                ev = Evidence(
                    company=company, title=title, content=body,
                    url=_pick(rec, "url", "link", "href"), platform=platform,
                    source_type=source_type, layer=LAYER_MCP,
                    author=_pick(rec, "author", "user", "nickname"),
                    published_at=clean_text(_pick(rec, "date", "published_at", "publishedAt",
                                                  "create_time", "time"), max_length=32),
                    meta={"mcp_tool": tool.get("name", ""), "raw_keys": sorted(rec.keys())[:12]},
                )
                evidence.append(annotate(ev))
        else:
            ev = Evidence(company=company, title=text[:80], content=text,
                          platform=platform, source_type=source_type, layer=LAYER_MCP,
                          meta={"mcp_tool": tool.get("name", "")})
            evidence.append(annotate(ev))
    return evidence


def _extract_records(parsed: Any, cap: int = 25) -> List[Dict[str, Any]]:
    """尽力从 JSON 里挖出"记录列表"：list[dict] 直接取，dict 里找首个 list[dict] 值。"""
    if isinstance(parsed, list):
        return [p for p in parsed if isinstance(p, dict)][:cap]
    if isinstance(parsed, dict):
        for key in ("results", "data", "items", "list", "records", "hits", "posts", "jobs", "reviews"):
            value = parsed.get(key)
            if isinstance(value, list):
                recs = [v for v in value if isinstance(v, dict)]
                if recs:
                    return recs[:cap]
                if value and all(isinstance(v, str) for v in value):
                    return [{"content": t} for t in value[:cap]]
        for value in parsed.values():
            if isinstance(value, dict):
                recs = _extract_records(value, cap)
                if recs:
                    return recs
    return []


# ---------------------------------------------------------------------------
# 健康度
# ---------------------------------------------------------------------------

def _load_health() -> Dict[str, Dict[str, Any]]:
    payload = read_json_file(runtime_file(HEALTH_FILE), default={})
    return payload if isinstance(payload, dict) else {}


def _save_health(health: Dict[str, Dict[str, Any]]) -> None:
    try:
        write_json_atomic(runtime_file(HEALTH_FILE), health)
    except OSError as exc:
        logger.warning("健康文件写入失败：%s", exc)


def _in_cooldown(state: Dict[str, Any], now: float) -> bool:
    until = state.get("cooldown_until_epoch")
    return isinstance(until, (int, float)) and now < float(until)


def mark_failure(health: Dict[str, Dict[str, Any]], name: str, detail: str) -> Dict[str, Any]:
    state = health.get(name) or {}
    fails = int(state.get("consecutive_failures") or 0) + 1
    state.update({"consecutive_failures": fails, "last_error": detail[:300],
                  "last_error_at": now_iso()})
    if fails >= _FAILURE_THRESHOLD:
        state["cooldown_until_epoch"] = time.time() + _COOLDOWN_SECONDS
        state["cooldown_until"] = now_iso()
    health[name] = state
    return state


def mark_success(health: Dict[str, Dict[str, Any]], name: str) -> Dict[str, Any]:
    state = health.get(name) or {}
    state.update({"consecutive_failures": 0, "last_success_at": now_iso(),
                  "cooldown_until_epoch": 0})
    health[name] = state
    return state


def health_summary() -> Dict[str, Any]:
    return {k: {"consecutive_failures": v.get("consecutive_failures", 0),
                "last_error": v.get("last_error", ""),
                "cooldown": _in_cooldown(v, time.time())}
            for k, v in _load_health().items()}


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------

def _cache(config: Optional[Dict[str, Any]]) -> FileCache:
    cfg = (config if config is not None else (load_config() or {})).get("mcp_bridge") or {}
    ttl_seconds = float(cfg.get("cache_ttl_seconds") or 1800)
    # FileCache 只有天粒度 TTL：把秒折算成天，最短 1/24 天，保持语义不劣化
    return FileCache("mcp_cache", max_age_days=max(ttl_seconds / 86400.0, 1 / 86400.0 * 0.01))


def _source_argv(entry: Dict[str, Any]) -> List[str]:
    if entry.get("argv") and isinstance(entry["argv"], list):
        return [str(a) for a in entry["argv"]]
    command = str(entry.get("command") or "").strip()
    if not command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _source_env(entry: Dict[str, Any]) -> Dict[str, str]:
    """把 {"PARAM": "ENV_VAR_NAME"} 解析成 {"PARAM": <实际值>}；只透传名字，值不落盘。"""
    out: Dict[str, str] = {}
    for param, env_name in (entry.get("env") or {}).items():
        value = os.environ.get(str(env_name), "")
        if value:
            out[str(param)] = value
    return out


def _tool_cache_key(entry_name: str, tool_name: str, args: Dict[str, Any]) -> str:
    return f"mcp|{entry_name}|{tool_name}|{json.dumps(args, sort_keys=True, ensure_ascii=False)}"


def collect(company: str, city: str = "", dimensions: Optional[List[str]] = None,
            limit: int = 20, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """第①层主入口。任何异常都被吞成结构化状态——本层永远不让整包崩。

    返回 {"status": ok|partial|blocked|unavailable|not_configured, "evidence", "sources", "note"}
    """
    cfg = config if config is not None else (load_config() or {})
    bridge_cfg = cfg.get("mcp_bridge") or {}
    out: Dict[str, Any] = {"status": "not_configured", "evidence": [], "sources": [], "note": ""}
    if not bridge_cfg.get("enabled", True):
        out["status"] = "unavailable"
        out["note"] = "config.mcp_bridge.enabled=false"
        return out
    sources = load_sources()
    if not sources:
        out["note"] = ("未注册外部 MCP 源：可在 data/mcp_sources.json 的 sources 里登记，"
                       "或设环境变量 EMPLOYER_VETTING_MCP_COMMAND。本层静默跳过，不影响第②③层。")
        return out

    table = routing_table(cfg)
    wanted = wanted_categories(dimensions)
    cache = _cache(cfg)
    health = _load_health()
    now = time.time()
    evidence: List[Evidence] = []
    per_source: List[Dict[str, Any]] = []

    for entry in sources:
        name = str(entry.get("name") or "mcp-source")
        state = health.get(name) or {}
        if _in_cooldown(state, now):
            per_source.append({"name": name, "status": "cooldown",
                               "detail": f"连续失败 {state.get('consecutive_failures')} 次，冷却至 "
                                         f"{state.get('cooldown_until', '')}"})
            continue
        argv = _source_argv(entry)
        if not argv:
            per_source.append({"name": name, "status": "unavailable", "detail": "command/argv 为空"})
            continue
        client: Optional[StdioMcpClient] = None
        try:
            client = StdioMcpClient(argv, env=_source_env(entry),
                                    working_dir=str(entry.get("working_dir") or ""),
                                    handshake_timeout=float(bridge_cfg.get("handshake_timeout") or 15),
                                    call_timeout=float(bridge_cfg.get("call_timeout") or 60),
                                    name=name)
            client.start()
            client.initialize()
            tools_key = f"mcp-tools|{name}"
            tools = cache.get(tools_key)
            if not isinstance(tools, list) or not tools:
                tools = client.list_tools()
                cache.set(tools_key, tools)
            relevant = [(t, classify_tool(t, table)) for t in tools]
            relevant = [(t, cats) for t, cats in relevant
                        if cats and any(c in wanted for c in cats)]
            max_reconnects = int(bridge_cfg.get("max_reconnects") or 2)
            calls = 0
            for tool, cats in relevant[:8]:
                for query in queries_for_tool(company, dimensions):
                    if calls >= 6:
                        break
                    args = build_arguments(tool, company, city, query)
                    key = _tool_cache_key(name, str(tool.get("name")), args)
                    cached = cache.get(key)
                    if isinstance(cached, dict) and "evidence_dicts" in cached:
                        evidence.extend(Evidence.from_dict(d) for d in cached["evidence_dicts"])
                        calls += 1
                        continue
                    for attempt in range(max_reconnects + 1):
                        try:
                            result = client.call_tool(str(tool.get("name")), args)
                            got = normalize_call_result(tool, cats, company, result)
                            evidence.extend(got)
                            cache.set(key, {"evidence_dicts": [e.to_dict() for e in got],
                                            "collected_at": now_iso()})
                            calls += 1
                            break
                        except McpBridgeError as exc:
                            if attempt < max_reconnects:
                                client.close()
                                client = StdioMcpClient(argv, env=_source_env(entry),
                                                        working_dir=str(entry.get("working_dir") or ""),
                                                        handshake_timeout=client.handshake_timeout,
                                                        call_timeout=client.call_timeout, name=name)
                                try:
                                    client.start()
                                    client.initialize()
                                except McpBridgeError:
                                    break
                            else:
                                raise
            mark_success(health, name)
            record_status(name, "ok", f"命中 {len(relevant)} 个相关工具")
            per_source.append({"name": name, "status": "ok",
                               "tools_total": len(tools), "tools_routed": len(relevant),
                               "tool_calls": calls})
        except (McpBridgeError, OSError) as exc:
            mark_failure(health, name, str(exc))
            record_status(name, "error", str(exc))
            per_source.append({"name": name, "status": "error", "detail": str(exc)[:300]})
        except Exception as exc:  # 子进程协议外的任何意外都不能冒出去
            mark_failure(health, name, repr(exc))
            per_source.append({"name": name, "status": "error", "detail": repr(exc)[:300]})
        finally:
            if client is not None:
                client.close()

    _save_health(health)
    out["evidence"] = evidence[:limit]
    out["sources"] = per_source
    statuses = [s["status"] for s in per_source]
    if not statuses:
        out["status"] = "unavailable"
    elif all(s == "ok" for s in statuses):
        out["status"] = "ok"
    elif "ok" in statuses:
        out["status"] = "partial"
    else:
        out["status"] = "blocked"
        out["note"] = "全部外部 MCP 源连接/调用失败，请使用第③层清单"
    return out
