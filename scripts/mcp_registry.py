"""外部 MCP Server 注册表。

第①层（MCP 桥）的配置来源：data/mcp_sources.json + 环境变量。
凭证一律只存环境变量名，不存值，注册表本身可以安全提交与打包。
"""
from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils import get_logger, load_config, now_iso, read_json_file, runtime_file, write_json_atomic

logger = get_logger("mcp-registry")

SOURCES_FILE = "mcp_sources.json"

ENV_COMMAND = "EMPLOYER_VETTING_MCP_COMMAND"
ENV_NAME = "EMPLOYER_VETTING_MCP_NAME"
ENV_CATEGORIES = "EMPLOYER_VETTING_MCP_CATEGORIES"
ENV_PASSTHROUGH_PREFIX = "EMPLOYER_VETTING_MCP_ENV_"


def _config() -> Dict[str, Any]:
    return (load_config() or {}).get("mcp_bridge") or {}


def load_raw() -> Dict[str, Any]:
    return read_json_file(runtime_file(SOURCES_FILE), default={"version": 1, "sources": []})


def save_raw(payload: Dict[str, Any]) -> Path:  # noqa: F821
    return write_json_atomic(runtime_file(SOURCES_FILE), payload)


def env_default_source() -> Optional[Dict[str, Any]]:
    """从环境变量构造一个默认源，方便不写配置文件就能接上。"""
    command = os.environ.get(ENV_COMMAND, "").strip()
    if not command:
        return None
    categories = [c.strip() for c in os.environ.get(ENV_CATEGORIES, "").split(",") if c.strip()]
    return {
        "name": os.environ.get(ENV_NAME, "外部MCP").strip() or "外部MCP",
        "command": command,
        "categories": categories or ["search", "recruitment", "social", "forum", "authoritative"],
        "enabled": True,
        "env_passthrough": _env_passthrough(),
        "source": "env",
    }


def _env_passthrough() -> Dict[str, str]:
    """把 EMPLOYER_VETTING_MCP_ENV_X=... 映射成子进程里的 X=...。"""
    out: Dict[str, str] = {}
    for key, value in os.environ.items():
        if key.startswith(ENV_PASSTHROUGH_PREFIX) and len(key) > len(ENV_PASSTHROUGH_PREFIX):
            out[key[len(ENV_PASSTHROUGH_PREFIX):]] = value
    return out


def load_sources(include_disabled: bool = False) -> List[Dict[str, Any]]:
    payload = load_raw()
    sources = [dict(s) for s in (payload.get("sources") or []) if isinstance(s, dict)]
    env_source = env_default_source()
    if env_source:
        existing = {s.get("command") for s in sources}
        if env_source["command"] not in existing:
            sources.insert(0, env_source)
    if not include_disabled:
        sources = [s for s in sources if s.get("enabled", True)]
    return sources


def register_source(name: str, command: str, categories: Optional[List[str]] = None,
                    env: Optional[Dict[str, str]] = None, enabled: bool = True,
                    working_dir: str = "", note: str = "") -> Dict[str, Any]:
    """注册（或按名称覆盖）一个外部 MCP Server。command 会以 shell 词法拆分后直接 exec，不经 shell。"""
    if not name or not command:
        raise ValueError("name 与 command 均不能为空")
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"command 无法解析：{exc}") from exc
    if not argv:
        raise ValueError("command 为空")

    payload = load_raw()
    items = payload.setdefault("sources", [])
    entry = {
        "name": str(name).strip(),
        "command": str(command).strip(),
        "argv": argv,
        "categories": [c for c in (categories or []) if c],
        "env": dict(env or {}),
        "enabled": bool(enabled),
        "working_dir": str(working_dir or ""),
        "note": str(note or ""),
        "registered_at": now_iso(),
        "last_status": "unknown",
    }
    replaced = False
    for index, existing in enumerate(items):
        if isinstance(existing, dict) and existing.get("name") == entry["name"]:
            items[index] = entry
            replaced = True
            break
    if not replaced:
        items.append(entry)
    payload["updated_at"] = now_iso()
    save_raw(payload)
    logger.info("已%s外部 MCP 源：%s", "更新" if replaced else "注册", entry["name"])
    return entry


def set_enabled(name: str, enabled: bool) -> bool:
    payload = load_raw()
    touched = False
    for item in payload.get("sources") or []:
        if isinstance(item, dict) and item.get("name") == name:
            item["enabled"] = bool(enabled)
            touched = True
    if touched:
        save_raw(payload)
    return touched


def remove_source(name: str) -> bool:
    payload = load_raw()
    items = payload.get("sources") or []
    kept = [s for s in items if not (isinstance(s, dict) and s.get("name") == name)]
    if len(kept) == len(items):
        return False
    payload["sources"] = kept
    save_raw(payload)
    return True


def record_status(name: str, status: str, detail: str = "") -> None:
    payload = load_raw()
    for item in payload.get("sources") or []:
        if isinstance(item, dict) and item.get("name") == name:
            item["last_status"] = status
            item["last_status_at"] = now_iso()
            item["last_detail"] = (detail or "")[:300]
    save_raw(payload)


def sources_for_category(category: str) -> List[Dict[str, Any]]:
    return [s for s in load_sources() if not s.get("categories") or category in (s.get("categories") or [])]


def summary() -> Dict[str, Any]:
    all_sources = load_sources(include_disabled=True)
    return {
        "registered": len(all_sources),
        "enabled": len([s for s in all_sources if s.get("enabled", True)]),
        "from_env": bool(env_default_source()),
        "file": str(runtime_file(SOURCES_FILE)),
        "sources": [{
            "name": s.get("name"), "enabled": s.get("enabled", True),
            "categories": s.get("categories") or [], "command": s.get("command"),
            "last_status": s.get("last_status", "unknown"),
        } for s in all_sources],
    }
