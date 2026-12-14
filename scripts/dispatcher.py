"""统一入口：三层降级编排。

collect_evidence 是唯一对外的门面；三层各自的状态原样收进 layers，
任何一层失败都不阻断其他层，也不得被伪装成"查过了没问题"。

coverage.missing_dimensions 是给 analysis/workflow 判"证据不足"的唯一依据：
它只统计"确实有证据挂上去的维度"，空白维度必须出现在 missing 里，
哪怕第②层是被风控挡住的——挡住≠没问题。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from models import (
    Company, Evidence, LAYER_FETCH, dedup_evidence,
)
from text_analysis import dimension_codes, dimension_meta
from utils import clean_text, get_logger, load_config

from source_base import load_registry, resolve_dimensions
import manual_intake

logger = get_logger("dispatcher")


def _company_name(spec: Any) -> str:
    if isinstance(spec, Company):
        return spec.display_name or spec.name
    if isinstance(spec, dict):
        company = Company.from_dict(spec)
        return company.display_name or company.name
    return clean_text(str(spec or ""), max_length=120)


# ---------------------------------------------------------------------------
# 第②层：适配器 + 引擎扫描
# ---------------------------------------------------------------------------

def _fetch_adapters(platforms: Optional[Dict[str, Any]] = None,
                    config: Optional[Dict[str, Any]] = None) -> List[Any]:
    import source_recruitment as recruitment
    import social_media
    import forums
    import authoritative
    adapters: List[Any] = []
    for module in (recruitment, social_media, forums, authoritative):
        try:
            adapters.extend(module.build_adapters(platforms=platforms, config=config))
        except Exception as exc:  # 单模块异常只损失该类别，不能带走整层
            logger.warning("适配器模块 %s 构建失败：%s", module.__name__, exc)
    return adapters


def run_fetch_layer(company: str, city: str = "", industry: str = "",
                   dimensions: Optional[List[str]] = None, limit: int = 30,
                   config: Optional[Dict[str, Any]] = None,
                   platforms: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import http_base
    import search_engine
    registry = platforms if platforms is not None else load_registry()
    dims = resolve_dimensions(dimensions, registry)
    layer: Dict[str, Any] = {"status": "ok", "evidence": [], "adapters": [],
                             "requests_available": http_base.REQUESTS_AVAILABLE,
                             "queries_run": 0, "engine": "", "note": "",
                             "blocked_platforms": []}
    if not http_base.REQUESTS_AVAILABLE:
        layer["status"] = "unavailable"
        layer["note"] = ("requests 未安装：第②层直连抓取与引擎扫描全部不可用；"
                         "第①③层不受影响。可 pip install requests 后重试。")

    evidence: List[Evidence] = []
    if layer["requests_available"]:
        for adapter in _fetch_adapters(registry, config):
            try:
                result = adapter.search(company, dims, city, industry, limit=10)
            except Exception as exc:
                result = {"status": "blocked", "blocked_reason": repr(exc)[:160],
                          "evidence": [], "platform": adapter.platform,
                          "platform_name": adapter.platform_name}
            evidence.extend(result.get("evidence") or [])
            summary = {
                "platform": result.get("platform", adapter.platform),
                "platform_name": result.get("platform_name", adapter.platform_name),
                "status": result.get("status", "blocked"),
                "evidence_count": len(result.get("evidence") or []),
            }
            if result.get("blocked_reason"):
                summary["blocked_reason"] = result["blocked_reason"]
            if result.get("note"):
                summary["note"] = result["note"]
            layer["adapters"].append(summary)
            if summary["status"] == "blocked":
                layer["blocked_platforms"].append(
                    f"{summary['platform_name']}：{summary.get('blocked_reason', '')}")

        engine_res = search_engine.collect_via_engines(
            company, city, industry, dims, limit=limit, config=config, registry=registry)
        evidence.extend(engine_res.get("evidence") or [])
        layer["queries_run"] = engine_res.get("queries_run", 0)
        layer["engine"] = engine_res.get("engine", "")
        layer["engine_status"] = engine_res.get("status")
        layer["engine_note"] = engine_res.get("note")

    layer["evidence"] = evidence
    direct_ok = any(a["status"] == "ok" and a["evidence_count"] > 0 for a in layer["adapters"])
    if layer["status"] == "unavailable":
        pass
    elif evidence and (direct_ok or layer.get("engine_status") in ("ok", "partial")):
        layer["status"] = "ok" if not layer.get("blocked_platforms") else "partial"
    elif evidence:
        layer["status"] = "partial"
    elif layer["adapters"] or layer.get("queries_run"):
        layer["status"] = "blocked" if layer.get("engine_status") == "blocked" else "partial"
        layer["note"] = layer.get("note") or "引擎与可抓平台均未返回命中结果（不等于没有问题）"
    return layer


# ---------------------------------------------------------------------------
# 第③层
# ---------------------------------------------------------------------------

def run_manual_layer(company: str, city: str = "", industry: str = "",
                     dimensions: Optional[List[str]] = None,
                     pasted_texts: Optional[Sequence[str]] = None,
                     urls: Optional[Sequence[str]] = None,
                     config: Optional[Dict[str, Any]] = None,
                     platforms: Optional[Dict[str, Any]] = None,
                     unit_type: str = "") -> Dict[str, Any]:
    registry = platforms if platforms is not None else load_registry()
    dims = resolve_dimensions(dimensions, registry)
    checklist = manual_intake.build_checklist(company, city, industry, dims, registry,
                                              unit_type=unit_type)
    evidence: List[Evidence] = []
    notes: List[str] = []
    if pasted_texts:
        ingested = manual_intake.ingest_texts(list(pasted_texts), company, registry=registry)
        evidence.extend(ingested["evidence"])
        notes.extend(ingested["notes"])
    if urls:
        urled = manual_intake.ingest_urls(list(urls), company, config=config, registry=registry)
        evidence.extend(urled["evidence"])
        notes.extend(urled["notes"])
    placeholders = len([e for e in evidence if (e.meta or {}).get("needs_backfill")])
    layer: Dict[str, Any] = {
        "status": "ok",
        "evidence": evidence,
        "checklist_size": len(checklist),
        "pasted_chunks": len(list(pasted_texts or [])),
        "url_items": len(list(urls or [])),
        "needs_backfill": placeholders,
        "notes": notes,
        "note": ("回填进行中" if evidence else
                 "尚无回填证据：请按 checklist 人工核查后粘贴文本（本层是主要产出路径）"),
    }
    return {"layer": layer, "checklist": checklist}


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def collect_evidence(company: Any, city: str = "", industry: str = "",
                     dimensions: Optional[List[str]] = None,
                     layers: Sequence[str] = ("mcp", "fetch", "manual"),
                     max_items: int = 40, pasted_texts: Optional[Sequence[str]] = None,
                     urls: Optional[Sequence[str]] = None,
                     config: Optional[Dict[str, Any]] = None,
                     unit_type: str = "") -> Dict[str, Any]:
    """三层降级采集。返回契约见模块设计：evidence/layers/checklist/coverage/status/warnings。"""
    cfg = config if config is not None else (load_config() or {})
    registry = load_registry()
    name = _company_name(company)
    if not name:
        return {"evidence": [], "layers": {}, "checklist": [],
                "coverage": {"covered_dimensions": [], "missing_dimensions":
                                 resolve_dimensions(None, registry)},
                "status": "blocked",
                "warnings": ["未提供公司名，无法背调"]}
    dims = resolve_dimensions(dimensions, registry)
    requested = dims or [c for c in resolve_dimensions(None, registry)]

    warnings: List[str] = []
    result_layers: Dict[str, Any] = {}
    evidence: List[Evidence] = []
    checklist: List[Dict[str, Any]] = []

    # ① MCP 桥 ---------------------------------------------------------------
    if "mcp" in layers:
        import mcp_bridge
        try:
            mcp_res = mcp_bridge.collect(name, city, dims, limit=max_items)
        except Exception as exc:  # 双保险：桥内部已吞异常
            mcp_res = {"status": "unavailable", "evidence": [], "sources": [],
                       "note": f"MCP 桥异常：{exc}"[:200]}
        evidence.extend(mcp_res.get("evidence") or [])
        result_layers["mcp"] = {k: mcp_res.get(k) for k in
                                ("status", "note", "sources") if k in mcp_res}
        result_layers["mcp"]["evidence_count"] = len(mcp_res.get("evidence") or [])
        if mcp_res.get("status") == "not_configured":
            warnings.append("第①层未配置：注册外部 MCP 源可解锁招聘/工商类实时数据（见 config.mcp_bridge）")

    # ② 直连抓取 -------------------------------------------------------------
    if "fetch" in layers:
        fetch_layer = run_fetch_layer(name, city, industry, dims, max_items, cfg, registry)
        evidence.extend(fetch_layer.pop("evidence", []))
        result_layers["fetch"] = fetch_layer
        if fetch_layer["status"] == "unavailable":
            warnings.append(fetch_layer.get("note", ""))
        for blocked in (fetch_layer.get("blocked_platforms") or [])[:6]:
            warnings.append(f"第②层被挡：{blocked}")

    # ③ 人工核查清单 + 回填 ---------------------------------------------------
    if "manual" in layers:
        manual_out = run_manual_layer(name, city, industry, dims,
                                      pasted_texts, urls, cfg, registry,
                                      unit_type=unit_type)
        manual_layer = manual_out["layer"]
        evidence.extend(manual_layer.pop("evidence", []))
        checklist = manual_out["checklist"]
        result_layers["manual"] = manual_layer
    else:
        checklist = manual_intake.build_checklist(name, city, industry, dims, registry,
                                                  unit_type=unit_type)
        result_layers["manual"] = {"status": "skipped", "note": "调用方未启用 manual 层",
                                   "evidence_count": 0}

    evidence = dedup_evidence(evidence)
    from authoritative import sanitize_legal_basis
    for ev in evidence:
        # annotate 会带入 taxonomy 里法律库不存在的法条 id，出口统一清洗（反编造）
        sanitize_legal_basis(ev)
    negative_codes = set(dimension_codes("negative"))
    evidence.sort(key=lambda e: (e.confidence, len(e.content or "")), reverse=True)
    evidence = evidence[:max_items]

    cov = manual_intake.coverage(evidence, requested, registry)
    fetch_ev_count = len([e for e in evidence if e.layer == LAYER_FETCH])
    mcp_ev_count = len([e for e in evidence if e.layer == "mcp"])

    if (mcp_ev_count + fetch_ev_count) > 0:
        status = "ok" if (result_layers.get("fetch", {}).get("status") in ("ok", "partial")
                          or mcp_ev_count > 0) else "partial"
    elif len(evidence) > 0:
        status = "partial"   # 只有人工回填证据：自动化两层没帮上忙，如实降级
    else:
        status = "blocked"

    insufficient = not any(e.is_negative for e in evidence) or len(evidence) < 3
    if insufficient:
        warnings.append("样本不足：结论必须以第③层回填为准，任何维度评分都应标 insufficient_data")

    for dim in cov["missing_dimensions"]:
        import unit_types
        note = unit_types.dimension_note(unit_type, dim) if unit_type else ""
        warnings.append(f"维度『{dimension_meta(dim).get('name', dim)}』暂无证据（未检出≠没有问题），"
                        f"请用 checklist 人工核查后回填"
                        + (f"；{unit_types.type_meta(unit_type).get('short', '')}口径提示：{note}"
                           if note else ""))

    negative_codes_seen = {d for e in evidence for d in (e.dimensions or []) if d in negative_codes}
    progress = manual_intake.backfill_progress(evidence, name, requested, checklist, registry)

    return {
        "company": name,
        "evidence": evidence,
        "layers": result_layers,
        "checklist": checklist,
        "coverage": {"covered_dimensions": cov["covered_dimensions"],
                     "missing_dimensions": cov["missing_dimensions"],
                     "evidence_per_dimension": cov["evidence_per_dimension"],
                     "negative_dimensions_seen": sorted(negative_codes_seen)},
        "progress": progress,
        "status": status,
        "insufficient_data": bool(insufficient),
        "requested_dimensions": requested,
        "unit_type": unit_type,
        "warnings": list(dict.fromkeys(w for w in warnings if w)),
    }
