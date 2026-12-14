#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""雇主背调 Skill 的 MCP Server（stdio，除标准库外零依赖）。

协议：MCP stdio = 换行分隔的 JSON-RPC 2.0，一行一个 JSON 对象。
★ stdout 只走协议帧：任何 print / logging 到标准输出的日志都会让对端解析崩掉，
  所以 serve_stdio 用 _silent() 把整段处理期间的 stdout 改道到 stderr。
  改道必须发生在运行时（serve_stdio 内），绝不能放导入期——
  否则宿主进程 import 本模块时自己的 stdout 也被我们改了。

工具分层（与三层降级架构一一对应）：
  整条流水线   run_vetting / quick_verdict / render_report
  第①②层     mcp_sources / collect_evidence / build_checklist（第③层回填清单）
  第③层与规则  scan_text / score_evidence / analyze_* / compare_evidence / timeline_evidence
  知识层       list_dimensions / list_platforms / legal_reference / minimum_wage
  台账与体检   evidence_ledger / health_check

启动：python mcp_server.py
自检：python mcp_server.py --selftest
"""
from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SERVER_NAME = "employer-vetting"
PROTOCOL_VERSION = "2024-11-05"


def _version() -> str:
    try:
        with (ROOT / "config.json").open(encoding="utf-8") as fh:
            return str(json.load(fh).get("version") or "0.0.0")
    except (OSError, ValueError):
        return "0.0.0"


VERSION = _version()


def _log(msg: str) -> None:
    print(f"[mcp:{SERVER_NAME}] {msg}", file=sys.stderr, flush=True)


@contextmanager
def _silent():
    """处理请求期间把 stdout 改道到 stderr，保证协议帧是唯一写到 stdout 的东西。"""
    real = sys.stdout
    sys.stdout = sys.stderr
    try:
        yield
    finally:
        sys.stdout = real


def _dumps(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _fail(msg: str) -> str:
    return _dumps({"ok": False, "error": str(msg)[:500]})


# ---------------------------------------------------------------------------
# 参数 → 领域对象
# ---------------------------------------------------------------------------

def _evidence_list(args: dict, key: str = "evidence"):
    """接受 Evidence 字典列表，或纯文本列表（后者当作用户粘贴的第③层材料）。"""
    from models import Evidence
    from text_analysis import annotate
    rows = args.get(key) or []
    company = str(args.get("company") or "")
    out = []
    for row in rows:
        if isinstance(row, str):
            out.append(annotate(Evidence(company=company, content=row,
                                         platform="pasted", source_type="user", layer="user")))
        elif isinstance(row, dict):
            item = Evidence.from_dict(row)
            out.append(item if item.dimensions else annotate(item))
    return out


def _report_payload(args: dict):
    from formatting import as_report
    payload = args.get("report")
    if payload is None:
        raise ValueError("缺少 report（run_vetting 返回的 report 字段）")
    return as_report(payload)


# ---------------------------------------------------------------------------
# 工具实现
# ---------------------------------------------------------------------------

def t_run_vetting(args: dict) -> str:
    from pipeline import run
    res = run(request=args.get("request", ""),
              companies=args.get("companies"),
              city=str(args.get("city") or ""), industry=str(args.get("industry") or ""),
              mode=str(args.get("mode") or ""),
              dimensions=args.get("dimensions"), formats=args.get("formats"),
              layers=tuple(args.get("layers") or ("mcp", "fetch", "manual")),
              pasted_texts=args.get("pasted_texts"), urls=args.get("urls"),
              inputs=args.get("inputs"), company_profiles=args.get("company_profiles"),
              max_items=int(args.get("max_items") or 40),
              unit_type=str(args.get("unit_type") or ""),
              store=bool(args.get("store", False)))
    dialog = res.get("dialog", "")
    if args.get("full_report"):
        return _dumps(res)
    return _dumps({"ok": res["ok"], "status": res["status"], "dialog": dialog,
                   "one_line": _one_line(res.get("report")),
                   "outputs": res.get("outputs"), "warnings": res.get("warnings"),
                   "scope": res.get("scope"), "report": res.get("report")})


def _one_line(report) -> str:
    if not report:
        return "本轮未产出报告"
    from dialog_renderer import one_line_verdict
    try:
        return one_line_verdict(report)
    except Exception as exc:                                    # noqa: BLE001
        return f"单行结论生成失败：{type(exc).__name__}"


def t_quick_verdict(args: dict) -> str:
    from pipeline import run
    res = run(request=args.get("request", ""), companies=args.get("companies"),
              city=str(args.get("city") or ""), industry=str(args.get("industry") or ""),
              layers=tuple(args.get("layers") or ("manual",)),
              unit_type=str(args.get("unit_type") or ""),
              pasted_texts=args.get("pasted_texts"), formats=["dialog"])
    report = res.get("report") or {}
    dims = [d for d in (report.get("dimensions") or []) if d.get("score", 0) > 0]
    return _dumps({"ok": res["ok"], "status": res["status"],
                   "one_line": _one_line(res.get("report")),
                   "grade": report.get("grade"), "grade_label": report.get("grade_label"),
                   "total_score": report.get("total_score"),
                   "hit_dimensions": [{"code": d.get("code"), "name": d.get("name"),
                                       "score": d.get("score")} for d in dims],
                   "veto_count": len(report.get("veto_items") or [])})


def t_scan_text(args: dict) -> str:
    from text_analysis import scan_hits, summarize_hits
    text = args.get("text") or ""
    codes = args.get("codes")
    return _dumps({"ok": True, "summary": summarize_hits(text, codes),
                   "hits": scan_hits(text, codes)})


def t_score_evidence(args: dict) -> str:
    from risk_scoring import evaluate
    res = evaluate(_evidence_list(args), unit_type=str(args.get("unit_type") or ""))
    return _dumps({"ok": True, **res})


def t_collect_evidence(args: dict) -> str:
    from dispatcher import collect_evidence
    res = collect_evidence(args.get("company") or "",
                           city=str(args.get("city") or ""),
                           industry=str(args.get("industry") or ""),
                           dimensions=args.get("dimensions"),
                           layers=tuple(args.get("layers") or ("mcp", "fetch", "manual")),
                           max_items=int(args.get("max_items") or 40),
                           pasted_texts=args.get("pasted_texts"), urls=args.get("urls"),
                           unit_type=str(args.get("unit_type") or ""))
    res["evidence"] = [e.to_dict() for e in res.get("evidence") or []]
    return _dumps({"ok": res.get("status") != "blocked", **res})


def t_unit_types(args: dict) -> str:
    """单位类型目录：代码、名称、家族、识别词。用于告诉调用方本工具认哪些单位类型。"""
    import unit_types as ut
    family = str(args.get("family") or "")
    rows = [row for row in ut.catalog() if not family or row.get("family") == family]
    return _dumps({"ok": True, "count": len(rows), "types": rows,
                   "note": "类型只改变解读口径与核查渠道，不改变任何维度的分数。"})


def t_unit_playbook(args: dict) -> str:
    import unit_types as ut
    code = str(args.get("unit_type") or args.get("code") or "")
    if not code:
        raise ValueError("缺少 unit_type（先用 unit_types 或 identify_unit_type 拿到代码）")
    return _dumps({"ok": True, **ut.playbook(code)})


def t_identify_unit_type(args: dict) -> str:
    """按名称 + 用户原话判单位类型，返回画像（含分支形态与用工身份）。"""
    import unit_types as ut
    name = str(args.get("company") or args.get("name") or "")
    if not name:
        raise ValueError("缺少 company（单位名或用户原话里的说法）")
    profile = ut.profile_for({"name": name, "city": str(args.get("city") or "")},
                             question=str(args.get("question") or ""))
    return _dumps({"ok": not profile.get("is_unknown"), "profile": profile,
                   "playbook": ut.playbook(profile.get("code") or "")})


def t_analyze_overtime(args: dict) -> str:
    from analysis import analyze_overtime
    return _dumps({"ok": True, "result": analyze_overtime(
        _evidence_list(args), city=str(args.get("city") or ""),
        pay_base=args.get("pay_base"), workday_hours=args.get("workday_hours"),
        rest_day_days=args.get("rest_day_days"), statutory_holidays=args.get("statutory_holidays"),
        months=args.get("months"))})


def t_analyze_salary(args: dict) -> str:
    from analysis import analyze_salary
    return _dumps({"ok": True, "result": analyze_salary(
        _evidence_list(args), offer=args.get("offer"),
        benchmark_samples=args.get("benchmark_samples"),
        city=str(args.get("city") or ""), position=str(args.get("position") or ""),
        years=args.get("years"))})


def t_analyze_recruitment(args: dict) -> str:
    from analysis import analyze_recruitment
    return _dumps({"ok": True, "result": analyze_recruitment(
        _evidence_list(args), jd=args.get("jd"), hr_messages=args.get("hr_messages"))})


def t_analyze_reviews(args: dict) -> str:
    from analysis import analyze_reviews
    return _dumps({"ok": True, "result": analyze_reviews(
        _evidence_list(args), focus=args.get("focus"))})


def t_analyze_turnover(args: dict) -> str:
    from analysis import analyze_turnover
    return _dumps({"ok": True, "result": analyze_turnover(
        _evidence_list(args), company=args.get("company_name") or args.get("company"),
        hiring_scale=args.get("hiring_scale"), insured_count=args.get("insured_count"),
        claimed_headcount=args.get("claimed_headcount"))})


def _compare_groups(args: dict):
    groups = args.get("groups") or []
    out = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        name = str(g.get("company") or g.get("name") or "")
        out.append({"company": name,
                    "evidence": _evidence_list({"evidence": g.get("evidence"), "company": name})})
    return out


def t_compare_evidence(args: dict) -> str:
    from analysis import compare_companies
    groups = _compare_groups(args)
    if len(groups) < 2:
        return _fail("横向对比至少需要两组证据（groups=[{company, evidence:[...]}]）")
    return _dumps({"ok": True, "result": compare_companies(groups, dimensions=args.get("dimensions"))})


def t_timeline_evidence(args: dict) -> str:
    from analysis import timeline
    groups = _compare_groups(args) or [{"company": str(args.get("company") or ""),
                                       "evidence": _evidence_list(args)}]
    if not groups or not groups[0]["evidence"]:
        return _fail("纵向时间线需要带发布时间的证据（evidence[].published_at）")
    return _dumps({"ok": True, "result": timeline(groups, buckets=args.get("buckets"),
                                                  dimensions=args.get("dimensions"))})


def t_build_checklist(args: dict) -> str:
    from manual_intake import build_checklist
    items = build_checklist(str(args.get("company") or ""), city=str(args.get("city") or ""),
                            industry=str(args.get("industry") or ""),
                            dimensions=args.get("dimensions"),
                            include_positive=bool(args.get("include_positive", False)),
                            unit_type=str(args.get("unit_type") or ""))
    return _dumps({"ok": True, "count": len(items), "checklist": items})


def t_render_report(args: dict) -> str:
    from output import deliver
    rep = _report_payload(args)
    formats = list(args.get("formats") or ["dialog", "markdown"])
    return _dumps({"ok": True, "outputs": deliver(rep, formats=formats,
                                                  basename=str(args.get("basename") or ""),
                                                  export_dir=args.get("output_dir") or None)})


def t_dialog(args: dict) -> str:
    from dialog_renderer import render_dialog
    rep = _report_payload(args)
    return render_dialog(rep, verbose=bool(args.get("verbose", False)))


def t_list_dimensions(args: dict) -> str:
    from text_analysis import get_rules
    rules = get_rules()
    want = set(args.get("codes") or [])
    rows = []
    for dim in rules["dimensions"]:
        if want and dim["code"] not in want:
            continue
        rows.append({"code": dim["code"], "name": dim["name"], "category": dim["category"],
                     "weight": dim.get("weight"), "veto": bool(dim.get("veto")),
                     "legal_basis": dim.get("legal_basis") or [],
                     "strong_keywords": list((dim["tiers"].get("strong") or {}).get("keywords") or [])[:8]})
    return _dumps({"ok": True, "count": len(rows), "dimensions": rows})


def t_list_platforms(args: dict) -> str:
    from source_base import iter_platform_entries, load_registry
    registry = load_registry()
    rows = [{"group": group, "key": key, "name": entry.get("name"),
             "layer": entry.get("layer"), "homepage": entry.get("homepage"),
             "needs_login": bool(entry.get("needs_login")),
             "dimensions": entry.get("dimensions") or []}
            for group, key, entry in iter_platform_entries(registry)]
    return _dumps({"ok": True, "count": len(rows), "platforms": rows,
                   "search_engines": list((registry.get("search_engines") or {}))})


def t_legal_reference(args: dict) -> str:
    from formatting import articles_for
    from dimension_detectors import legal_index
    ids = [str(i) for i in (args.get("ids") or []) if i]
    keyword = str(args.get("keyword") or "").strip()
    if ids:
        return _dumps({"ok": True, "articles": articles_for(ids)})
    if keyword:
        rows = [a for a in legal_index().values()
                if keyword in str(a.get("law", "")) or keyword in str(a.get("topic", ""))
                or keyword in str(a.get("summary", ""))]
        return _dumps({"ok": True, "articles": rows[:12], "total": len(rows)})
    return _fail("请给 ids（法条编号列表）或 keyword（主题词）")


def t_minimum_wage(args: dict) -> str:
    from salary_analysis import minimum_wage_for
    city = str(args.get("city") or "").strip()
    if not city:
        return _fail("请给出城市")
    row = minimum_wage_for(city)
    note = ("快照数据，须以当地人社部门现行标准为准；"
            "本工具不据快照直接认定违法")
    return _dumps({"ok": bool(row.get("amount")), "city": city, **row, "notice": note})


def t_mcp_sources(args: dict) -> str:
    import mcp_registry
    action = str(args.get("action") or "list")
    if action == "list":
        return _dumps({"ok": True, **mcp_registry.summary()})
    if action == "register":
        entry = mcp_registry.register_source(
            str(args.get("name") or ""), str(args.get("command") or ""),
            categories=args.get("categories"), env=args.get("env"),
            enabled=bool(args.get("enabled", True)), note=str(args.get("note") or ""))
        return _dumps({"ok": True, "registered": entry, **mcp_registry.summary()})
    if action == "enable":
        return _dumps({"ok": mcp_registry.set_enabled(str(args.get("name") or ""), True),
                       **mcp_registry.summary()})
    if action == "disable":
        return _dumps({"ok": mcp_registry.set_enabled(str(args.get("name") or ""), False),
                       **mcp_registry.summary()})
    if action == "remove":
        return _dumps({"ok": mcp_registry.remove_source(str(args.get("name") or "")),
                       **mcp_registry.summary()})
    return _fail(f"未知 action：{action}（可用 list/register/enable/disable/remove）")


def t_evidence_ledger(args: dict) -> str:
    from evidence_store import EvidenceStore
    store = EvidenceStore()
    action = str(args.get("action") or "stats")
    company = str(args.get("company") or "")
    if action == "stats":
        return _dumps({"ok": True, "stats": store.stats(), "companies": store.companies()})
    if action == "get":
        if not company:
            return _fail("get 需要 company")
        return _dumps({"ok": True, "evidence": [e.to_dict() for e in store.get(company)]})
    if action == "remove":
        return _dumps({"ok": True, "removed": store.remove(company=company,
                                                           evidence_id=str(args.get("evidence_id") or ""))})
    if action == "clear":
        if not company:
            return _fail("clear 必须指定 company：清空整本台账请直接用 clean.py，不走这个工具")
        return _dumps({"ok": True, "cleared": store.clear(company)})
    return _fail(f"未知 action：{action}（可用 stats/get/remove/clear）")


def t_health_check(args: dict) -> str:
    from clean import check, lint_package
    from mcp_registry import summary as sources_summary
    from text_analysis import get_rules
    rules = get_rules()
    problems = lint_package()
    # 技能包不携带市场头像（头像属于专家包）；保留字段供旧调用方兼容
    avatar = next((str(p) for p in (ROOT.parent / "avatars" / "expert.png",
                                    ROOT.parent.parent / "avatars" / "expert.png")
                   if p.exists()), "")
    return _dumps({
        "ok": not problems,
        "version": VERSION,
        "dimensions": len(rules["dimensions"]),
        "patterns": sum(len(d["patterns"]) for d in rules["dimensions"]),
        "artifacts": check(),
        "structure_problems": problems,
        "packaging": {"version": VERSION, "tools": len(TOOLS), "layout": "skill",
                      "avatar_found": avatar, "avatar_ready": bool(avatar)},
        "external_mcp": {k: v for k, v in sources_summary().items() if k != "sources"},
        "requests_installed": _has_requests(),
        "notice": "requests 缺失只影响第②层直连抓取；第①层 MCP 桥与第③层人工回填清单照常工作。",
    })


def _has_requests() -> bool:
    try:
        import requests                                    # noqa: F401
        return True
    except ImportError:
        return False


# ---------------------------------------------------------------------------
# 工具注册表
# ---------------------------------------------------------------------------

def _schema(properties: dict, required: list) -> dict:
    return {"type": "object", "properties": properties, "required": required}


_S = {"type": "string"}
_N = {"type": "number"}
_B = {"type": "boolean"}
_STRARR = {"type": "array", "items": _S}
_EV = {"type": "array", "description": "Evidence 字典数组；也可直接给纯文本数组（当作第③层粘贴材料）",
       "items": {"type": "object"}}

TOOLS = [
    {"name": "run_vetting", "description":
     "跑一次完整背调（三层采集→评分→五个专项→报告）。返回对话框文本、文件路径与结构化报告。",
     "inputSchema": _schema({
         "request": _S | {"description": "用户原话，用于识别公司名/城市/行业/模式"},
         "companies": {"type": "array", "items": _S, "description": "显式公司清单（优先于原话抽取）"},
         "city": _S, "industry": _S,
         "mode": _S | {"description": "single_company | region_industry | multi_compare"},
         "dimensions": _STRARR | {"description": "只查指定风险维度代码"},
         "formats": _STRARR | {"description": "dialog / markdown / html / csv"},
         "layers": _STRARR | {"description": "mcp / fetch / manual 的子集；离线跑只留 manual"},
         "pasted_texts": _STRARR, "urls": _STRARR,
         "inputs": {"type": "object", "description": "offer / jd / benchmark_samples / hr_messages / workday_hours 等专项输入"},
         "company_profiles": {"type": "object", "description": "按公司名覆盖 inputs 与工商字段"},
         "max_items": _N | {"description": "本轮最多采集多少条证据，默认 40"},
         "unit_type": _S | {"description": "显式声明单位类型代码（央企/事业单位/医院…），留空则自动判定"},
         "store": _B | {"description": "把证据写进台账（供下次只补第③层）"},
         "full_report": _B | {"description": "true 时返回 run() 的原始完整结构"},
     }, ["request"])},
    {"name": "quick_verdict", "description":
     "只要一句话结论与命中的风险维度，不渲染报告（群聊/列表页用）。",
     "inputSchema": _schema({"request": _S, "companies": {"type": "array", "items": _S},
                             "city": _S, "industry": _S, "layers": _STRARR,
                             "pasted_texts": _STRARR, "unit_type": _S}, ["request"])},
    {"name": "scan_text", "description":
     "对一段文本跑规则引擎，返回命中维度、置信度、档位与被否定/被豁免的命中。不联网、不打分。",
     "inputSchema": _schema({"text": _S, "codes": _STRARR}, ["text"])},
    {"name": "score_evidence", "description":
     "对已有证据列表做评分（维度分/综合分/等级/一票否决）。",
     "inputSchema": _schema({"evidence": _EV, "company": _S, "unit_type": _S}, ["evidence"])},
    {"name": "collect_evidence", "description":
     "只跑三层采集不做报告：返回证据、逐层状态、覆盖缺口与人工核查清单。blocked 会如实回报。",
     "inputSchema": _schema({"company": _S, "city": _S, "industry": _S,
                             "dimensions": _STRARR, "layers": _STRARR,
                             "max_items": _N, "pasted_texts": _STRARR, "urls": _STRARR,
                             "unit_type": _S},
                            ["company"])},
    {"name": "analyze_overtime", "description":
     "工时专项：班次识别、周工时推算、加班费估算与法律定性。缺输入就不出数。",
     "inputSchema": _schema({"evidence": _EV, "company": _S, "city": _S, "pay_base": _N,
                             "workday_hours": _N, "rest_day_days": _N,
                             "statutory_holidays": _N, "months": _N}, ["evidence"])},
    {"name": "analyze_salary", "description":
     "薪酬专项：offer 解析、市场分位（样本 <5 不输出区间）、最低工资对照、结构红旗。",
     "inputSchema": _schema({"evidence": _EV, "company": _S, "offer": _S,
                             "benchmark_samples": {"type": "array", "items": {"type": "number"}},
                             "city": _S, "position": _S, "years": _N}, ["evidence"])},
    {"name": "analyze_recruitment", "description":
     "招聘真实性专项：JD 与现实落差、长期挂网、HR 套方案/要数据/收费/扣证件模式、招转培特征。",
     "inputSchema": _schema({"evidence": _EV, "company": _S, "jd": _S, "hr_messages": _S},
                            ["evidence"])},
    {"name": "analyze_reviews", "description":
     "口碑专项：HR/领导/同事/考核目标/待遇等主题的正负分布与交叉矩阵。",
     "inputSchema": _schema({"evidence": _EV, "company": _S, "focus": _STRARR}, ["evidence"])},
    {"name": "analyze_turnover", "description":
     "人员流动专项：裁员批次、仲裁量级、招聘规模与参保人数落差。",
     "inputSchema": _schema({"evidence": _EV, "company": _S, "company_name": _S,
                             "hiring_scale": _S, "insured_count": _N,
                             "claimed_headcount": _N}, ["evidence"])},
    {"name": "compare_evidence", "description":
     "横向对比多家公司：对比矩阵、排名、显著差异维度与可比性说明。",
     "inputSchema": _schema({"groups": {"type": "array", "items": {"type": "object", "properties": {
         "company": _S, "evidence": _EV}, "required": ["company", "evidence"]}},
         "dimensions": _STRARR}, ["groups"])},
    {"name": "timeline_evidence", "description":
     "纵向时间线：按发布时间分桶看各维度证据密度是恶化还是改善。",
     "inputSchema": _schema({"groups": {"type": "array", "items": {"type": "object"}},
                             "company": _S, "evidence": _EV,
                             "buckets": _STRARR, "dimensions": _STRARR}, [])},
    {"name": "build_checklist", "description":
     "第③层人工核查清单：按平台×维度给出可点开的深链、检索式与「看什么 / 为什么看」。",
     "inputSchema": _schema({"company": _S, "city": _S, "industry": _S,
                             "dimensions": _STRARR, "include_positive": _B,
                             "unit_type": _S}, ["company"])},
    {"name": "render_report", "description":
     "把 run_vetting 返回的 report 重新渲染成文档（markdown/html/csv 写文件并回传路径）。",
     "inputSchema": _schema({"report": {"type": "object"}, "formats": _STRARR, "basename": _S,
                             "output_dir": _S | {"description": "导出目录；留空用系统临时目录"}},
                            ["report"])},
    {"name": "dialog", "description":
     "把 report 渲染成对话框文本（verbose=true 展开全部维度、法条与采集状态）。",
     "inputSchema": _schema({"report": {"type": "object"}, "verbose": _B}, ["report"])},
    {"name": "unit_types", "description":
     "列出本工具认识的全部单位类型（央企/国企及分支/事业单位/机关/医院/学校/工厂/工作室/私营/外企/合资/小微/公务员…）："
     "代码、名称、所属家族与识别词。",
     "inputSchema": _schema({"family": _S | {"description": "只列某一家族（state/enterprise/public_institution/…），留空列全部"}}, [])},
    {"name": "unit_playbook", "description":
     "按单位类型代码取玩法手册：主体与用工分层、典型风险口径、常见误读、面试必问、专项核查渠道、评级说明。",
     "inputSchema": _schema({"unit_type": _S | {"description": "unit_types 返回的 code"}}, ["unit_type"])},
    {"name": "identify_unit_type", "description":
     "给一个单位说法（可带用户原话）判单位类型：返回判定依据、置信、分支机构形态、用工身份（编外/派遣/外包）、"
     "以及该类型的手册。用于报告前确认口径，不改变任何分数。",
     "inputSchema": _schema({"company": _S, "question": _S, "city": _S}, ["company"])},
    {"name": "list_dimensions", "description": "列出风险维度规则库：代码、名称、权重、是否一票否决、法条。",
     "inputSchema": _schema({"codes": _STRARR}, [])},
    {"name": "list_platforms", "description": "列出已登记的数据平台与所属层（招聘/点评/社媒/论坛/权威源）。",
     "inputSchema": _schema({}, [])},
    {"name": "legal_reference", "description": "按法条 id 或主题词查法律依据原文（查不到就返回空，不编法条）。",
     "inputSchema": _schema({"ids": _STRARR, "keyword": _S}, [])},
    {"name": "minimum_wage", "description": "查内置最低工资快照（一律标 verify_needed，不得据此定违法）。",
     "inputSchema": _schema({"city": _S}, ["city"])},
    {"name": "mcp_sources", "description": "第①层外部 MCP 源的注册表：list/register/enable/disable/remove。",
     "inputSchema": _schema({"action": _S | {"description": "list | register | enable | disable | remove"},
                             "name": _S, "command": _S, "categories": _STRARR,
                             "env": {"type": "object"}, "note": _S, "enabled": _B}, ["action"])},
    {"name": "evidence_ledger", "description": "证据台账：stats/get/remove/clear（clear 必须指定公司）。",
     "inputSchema": _schema({"action": _S, "company": _S, "evidence_id": _S}, ["action"])},
    {"name": "health_check", "description":
     "自检：规则库规模、依赖是否可用、包内有无运行期产物与结构问题。",
     "inputSchema": _schema({}, [])},
]

_DISPATCH = {
    "run_vetting": t_run_vetting,
    "quick_verdict": t_quick_verdict,
    "scan_text": t_scan_text,
    "score_evidence": t_score_evidence,
    "collect_evidence": t_collect_evidence,
    "analyze_overtime": t_analyze_overtime,
    "analyze_salary": t_analyze_salary,
    "analyze_recruitment": t_analyze_recruitment,
    "analyze_reviews": t_analyze_reviews,
    "analyze_turnover": t_analyze_turnover,
    "compare_evidence": t_compare_evidence,
    "timeline_evidence": t_timeline_evidence,
    "build_checklist": t_build_checklist,
    "render_report": t_render_report,
    "dialog": t_dialog,
    "list_dimensions": t_list_dimensions,
    "unit_types": t_unit_types,
    "unit_playbook": t_unit_playbook,
    "identify_unit_type": t_identify_unit_type,
    "list_platforms": t_list_platforms,
    "legal_reference": t_legal_reference,
    "minimum_wage": t_minimum_wage,
    "mcp_sources": t_mcp_sources,
    "evidence_ledger": t_evidence_ledger,
    "health_check": t_health_check,
}


def call_tool(name: str, args: dict):
    """返回 (text, is_error)。工具异常一律转文本，不能打断协议循环。"""
    fn = _DISPATCH.get(name)
    if not fn:
        return _dumps({"ok": False, "error": f"未知工具：{name}"}), True
    try:
        return fn(args or {}), False
    except ValueError as exc:
        return _fail(exc), True
    except Exception as exc:                                    # noqa: BLE001
        _log(f"tool {name} error: {type(exc).__name__}: {exc}")
        return _fail(f"{type(exc).__name__}: {exc}"), True


def handle_request(req: dict):
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        text, is_err = call_tool(str(params.get("name") or ""), params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "content": [{"type": "text", "text": text}], "isError": is_err}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if str(method or "").startswith("notifications/"):
        return None
    if rid is not None:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def _write(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


def serve_stdio() -> None:
    """行分隔 JSON-RPC 循环。stdout 专供协议帧，诊断信息一律走 stderr。"""
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except ValueError:
            _log(f"bad json: {raw[:80]}")
            _write({"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32700, "message": "Parse error"}})
            continue
        with _silent():
            resp = handle_request(req)
        if resp is not None:
            _write(resp)


def _selftest() -> int:
    """离线自检：不联网，只验证工具能跑出真结构。结果打到 stdout（非协议模式）。"""
    paste = ("测试公司A 面试要我按他们的思路做完整投放方案，交了就说没通过；"
             "常态 22 点才下班，加班费一分钱没有；上个月一次性裁了 30%，赔偿只给 N")
    checks = [
        ("health_check", {}, "dimensions"),
        ("list_dimensions", {}, "overtime_996"),
        ("scan_text", {"text": paste}, "overtime_996"),
        ("run_vetting", {"request": "背调测试公司A", "layers": ["manual"],
                         "pasted_texts": [paste], "formats": ["dialog"]}, "雇主背调"),
        ("quick_verdict", {"request": "背调测试公司A", "layers": ["manual"],
                           "pasted_texts": [paste]}, "hit_dimensions"),
        ("build_checklist", {"company": "测试公司A", "city": "杭州"}, "platform_name"),
        ("minimum_wage", {"city": "杭州"}, "verify_needed"),
        ("legal_reference", {"keyword": "加班"}, "articles"),
        ("mcp_sources", {"action": "list"}, "registered"),
        ("evidence_ledger", {"action": "stats"}, "stats"),
    ]
    ok = True
    for name, args, expect in checks:
        text, is_err = call_tool(name, args)
        hit = (expect in text) and not is_err
        ok = ok and hit
        print(f"  {'OK  ' if hit else 'FAIL'} {name}（期望含 {expect!r}）", file=sys.stderr)
    if not ok:
        print("SELFTEST FAIL", flush=True)
        return 1
    print(f"SELFTEST PASS tools={len(TOOLS)}", flush=True)
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    _log(f"starting stdio server, tools={len(TOOLS)}")
    serve_stdio()
