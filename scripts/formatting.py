"""渲染层的共用格式化：等级配色、进度条、证据行、采集状态。

为什么单独一层：dialog / markdown / html / csv 四种出口的措辞必须一致，
否则同一份报告在对话框里说"中低风险"、在文档里说"低风险"，用户会怀疑工具本身。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from models import Evidence, VettingReport
from text_analysis import dimension_meta
from unit_types import type_meta
from utils import get_logger, load_json_asset

logger = get_logger("output.format")

LEVEL_LABELS = {
    "none": "未检出",
    "minimal": "极轻微",
    "low": "轻微",
    "moderate": "中等",
    "elevated": "较高",
    "severe": "严重",
    "strength": "明显优势",
    "unknown": "无法判定",
    "insufficient_history": "历史数据不足",
}

_VERDICT_LEVEL_LABELS = {
    "illegal": "涉嫌违法",
    "high_risk": "高风险",
    "medium_risk": "中风险",
    "normal": "合理区间",
    "positive": "偏正向",
    "warn": "需要警惕",
}

_SEVERITY_LABELS = {"high": "高", "medium": "中", "low": "低"}

_CHECK_RESULT_LABELS = {
    "violation": "不符",
    "within_limit": "在限度内",
    "not_below": "未低于",
    "unknown": "无法判定",
}

TREND_LABELS = {
    "worsening": "近期恶化",
    "improving": "近期改善",
    "stable": "基本稳定",
    "unknown": "时间信息不足",
    "insufficient_history": "缺少历史对照",
    "": "—",
}

COLOR_HEX = {
    "green": "#1a9850",
    "green-yellow": "#91cf60",
    "yellow": "#fdae61",
    "orange": "#f46d43",
    "red": "#b71c1c",
    "grey": "#9e9e9e",
}

STATUS_LABELS = {
    "ok": "已取到数据",
    "partial": "部分成功",
    "blocked": "被拦截/无公开端点",
    "unavailable": "环境不支持",
    "not_configured": "未配置",
    "error": "运行异常",
    "no_source": "无可用来源",
}

_LAYER_NAMES = {"mcp": "①MCP 桥", "fetch": "②直连抓取", "manual": "③人工回填"}

_INSUFFICIENT = "未检出信号（不等于没有问题）"


def as_report(payload: Union[VettingReport, Dict[str, Any]]) -> VettingReport:
    if isinstance(payload, VettingReport):
        return payload
    return VettingReport.from_dict(payload or {})


def level_label(level: str) -> str:
    return LEVEL_LABELS.get(level, level or "未检出")


def color_for(report_color: str) -> str:
    return COLOR_HEX.get(report_color, "#9e9e9e")


def score_bar(score: float, width: int = 20, filled: str = "█", empty: str = "░") -> str:
    """把 0~100 分画成定宽字符条，对话框里也能对齐。"""
    try:
        value = max(0.0, min(100.0, float(score or 0)))
    except (TypeError, ValueError):
        value = 0.0
    count = int(round(width * value / 100.0))
    return filled * count + empty * (width - count)


def short_detail(text: Any, limit: int = 180) -> str:
    body = str(text or "").replace("\n", " ").strip()
    return body if len(body) <= limit else body[:limit] + "…"


def findings_by_dimension(report: VettingReport) -> Dict[str, List[Dict[str, Any]]]:
    """从 meta['detector_results'] 取结构化结论，按维度分组。

    没有检测器结果时返回 {}，渲染退回 top_quotes —— 报告不能因为没有
    analysis 层就少说话，只能说弱一点的话。
    """
    results = (report.meta or {}).get("detector_results") or {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for code, block in results.items():
        if not isinstance(block, dict):
            continue
        findings = [f for f in (block.get("findings") or []) if isinstance(f, dict)]
        if findings:
            out[str(code)] = findings
    return out


def dimension_line(dim: Dict[str, Any], max_quote: int = 0,
                   findings: Optional[List[Dict[str, Any]]] = None) -> str:
    name = str(dim.get("name") or dim.get("code") or "")
    note = str(dim.get("unit_note") or "")
    if dim.get("insufficient_data"):
        # 无信号时口径说明最要紧：机关"零仲裁"是统计口径不覆盖，不是用工规范。
        return f"· {name}：{_INSUFFICIENT}" + (f"\n    口径：{short_detail(note, 120)}" if note else "")
    parts = [
        f"· {name}",
        f"{dim.get('score', 0):.0f}/100 {level_label(str(dim.get('level') or ''))}",
        f"证据 {dim.get('hits', 0)} 条",
    ]
    trend = TREND_LABELS.get(str(dim.get("trend") or ""), "")
    if trend and trend != "—":
        parts.append(trend)
    line = " ｜ ".join(parts)
    # 结论行优先用维度检测器的结构化结论——"拖欠 3 个月"比"命中'拖欠工资'"有用得多。
    for f in (findings or [])[:2]:
        line += f"\n    → {str(f.get('statement', ''))[:110]}"
        url = str(f.get("url") or "")
        if url:
            line += f"（{url[:70]}）"
    if not findings and max_quote:
        quotes = [q for q in (dim.get("top_quotes") or []) if q][:1]
        if quotes:
            line += f"\n    原话：『{quotes[0][:max_quote]}』"
    if note:
        line += f"\n    口径：{short_detail(note, 120)}"
    return line


def evidence_row(ev: Evidence) -> str:
    """一条证据一行：出处、时间、可信度、链接，缺一不可 —— 反编造硬规则要求可核验。"""
    bits = [ev.platform or ev.source_type or "未标注来源"]
    if ev.author:
        bits.append(f"作者 {ev.author}")
    bits.append(ev.published_at or "日期未知")
    bits.append(f"置信 {ev.confidence:.2f}/可信 {ev.credibility:.2f}")
    head = "（" + " · ".join(bits) + "）"
    body = ev.quote or ev.excerpt or ev.content or ev.title or "（无正文）"
    line = f"{head} {body}".strip()
    if ev.url:
        line += f"\n      链接：{ev.url}"
    return line


def _split_hits(dims: List[Dict[str, Any]], limit: int = 0) -> List[Dict[str, Any]]:
    """有信号的排前面（按分数），无信号的保留在后面——报告要显示全维度，
    否则用户不知道还剩 13 个维度没查，容易把'没显示'读成'没问题'。"""
    hits = [d for d in dims if not d.get("insufficient_data") and float(d.get("score") or 0) > 0]
    misses = [d for d in dims if d not in hits]
    hits.sort(key=lambda d: -float(d.get("score") or 0))
    if limit:
        hits = hits[:limit]
    return hits + misses


def negative_dimensions(report: VettingReport, limit: int = 0) -> List[Dict[str, Any]]:
    dims = [d.to_dict() for d in report.dimensions if d.category != "positive"]
    return _split_hits(dims, limit)


def positive_dimensions(report: VettingReport) -> List[Dict[str, Any]]:
    dims = [d.to_dict() for d in report.dimensions if d.category == "positive"]
    out = [d for d in dims if not d.get("insufficient_data") and float(d.get("score") or 0) > 0]
    out.sort(key=lambda d: -float(d.get("score") or 0))
    return out


def source_status_lines(report: VettingReport) -> List[str]:
    """第①②③层的真实采集状态。blocked 必须原样呈现，不能省略成"没查到"。

    兼容三种 collection 写法：dispatcher 的 {layer:{status, adapters|sources}}、
    外层再包一层的 {"layers": {...}}，以及测试里的 {layer:{name:{status}}}。
    """
    collection = report.collection or {}
    layers = collection.get("layers") if isinstance(collection.get("layers"), dict) else collection
    lines: List[str] = []
    for key in ("mcp", "fetch", "manual"):
        block = layers.get(key)
        if not isinstance(block, dict):
            continue
        name = _LAYER_NAMES.get(key, key)
        status = str(block.get("status") or "")
        head_bits = [STATUS_LABELS.get(status, status or "未知状态")]
        count = block.get("evidence_count")
        if isinstance(count, int):
            head_bits.append(f"证据 {count} 条")
        for extra in ("queries_run", "engine"):
            val = block.get(extra)
            if val not in (None, "", 0):
                head_bits.append(f"{extra}={val}")
        note = str(block.get("note") or "")
        lines.append(f"- [{name}] 层状态：" + "，".join(head_bits)
                     + (f" ｜ {note}" if note else ""))
        lines.extend(_channel_lines(block.get("adapters") or [], key))
        lines.extend(_channel_lines(block.get("sources") or [], key))
        for sub_key, info in sorted(block.items()):
            if sub_key in ("status", "note", "adapters", "sources", "evidence",
                           "checklist", "blocked_platforms", "evidence_count"):
                continue
            if isinstance(info, dict) and info.get("status"):
                lines.append(f"- [{name}] {sub_key}：{STATUS_LABELS.get(str(info['status']), info['status'])}"
                             + (f" ｜ {info.get('reason') or info.get('blocked_reason') or ''}"
                                if (info.get("reason") or info.get("blocked_reason")) else ""))
    return lines


def _channel_lines(items: List[Any], layer_key: str) -> List[str]:
    lines: List[str] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("platform_name") or item.get("name")
                    or item.get("platform") or item.get("source") or "渠道")
        status = str(item.get("status") or "")
        count = item.get("evidence_count")
        reason = str(item.get("blocked_reason") or item.get("reason") or "")
        tail = f"，证据 {count} 条" if isinstance(count, int) else ""
        lines.append(f"- [{_LAYER_NAMES.get(layer_key, layer_key)}] {label}："
                     f"{STATUS_LABELS.get(status, status or '未知状态')}{tail}"
                     + (f" ｜ {reason[:90]}" if reason else ""))
    return lines


def checklist_items(report: VettingReport) -> List[Dict[str, Any]]:
    """第③层核查清单。dispatcher 把它放在返回值顶层，workflow 可能塞进 manual 层，两处都找。"""
    collection = report.collection or {}
    layers = collection.get("layers") if isinstance(collection.get("layers"), dict) else {}
    manual = layers.get("manual") if isinstance(layers.get("manual"), dict) else {}
    for candidate in (collection.get("checklist"), collection.get("manual_checklist"),
                      manual.get("checklist")):
        if isinstance(candidate, list) and candidate:
            return [c for c in candidate if isinstance(c, dict)]
    return []


def short_why(item: Dict[str, Any], limit: int = 80) -> str:
    """核查清单里的『为什么查它』会带上全部重点维度，长到没法读——按字数截。"""
    why = str(item.get("why") or "")
    if len(why) <= limit:
        return why
    cut = why[:limit]
    return cut + "…"


def coverage_gaps(report: VettingReport) -> List[str]:
    coverage = (report.collection or {}).get("coverage") or {}
    out: List[str] = []
    for code in (coverage.get("missing_dimensions") or []):
        name = dimension_meta(str(code)).get("name") or str(code)
        out.append(f"「{name}」暂无证据（未检出 ≠ 没有问题），需人工核查回填")
    return out


def veto_lines(report: VettingReport) -> List[str]:
    out: List[str] = []
    for item in report.veto_items or []:
        dim = item.get("dimension") or ""
        name = dimension_meta(dim).get("name", dim) if dim else ""
        reason = str(item.get("reason") or "")
        sources = "、".join(str(s) for s in (item.get("sources") or []) if s)
        triggers = "、".join(str(t) for t in (item.get("matched_triggers") or []) if t)
        text = f"⛔ {name or item.get('code', '')}：{reason}"
        if triggers:
            text += f"（命中关键词：{triggers}）"
        if sources:
            text += f"（来源：{sources}）"
        out.append(text)
    return out


def legal_reference() -> Dict[str, Any]:
    return load_json_asset("legal_reference.json") or {}


def articles_for(ids: List[str]) -> List[Dict[str, Any]]:
    """按 id 取法条原文条目；找不到的 id 直接丢弃，绝不合成一条假法条。"""
    want = [str(i) for i in (ids or []) if i]
    if not want:
        return []
    articles = legal_reference().get("articles") or []
    by_id = {str(a.get("id")): a for a in articles if isinstance(a, dict)}
    return [by_id[i] for i in want if i in by_id]


def remedy_for(codes: List[str]) -> List[Dict[str, Any]]:
    channels = (legal_reference().get("remedy_channels") or {}).get("channels") or []
    wanted = set(codes or [])
    out: List[Dict[str, Any]] = []
    for ch in channels:
        applicable = set(str(a) for a in (ch.get("applicable") or []))
        if not applicable or applicable & {"所有", "所有劳动争议"} or applicable & wanted:
            out.append(ch)
    return out


def official_links() -> Dict[str, str]:
    links = legal_reference().get("official_links") or {}
    return {k: v for k, v in links.items() if isinstance(v, str) and v.startswith("http")}
def comparison_facts(comp: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 cross_compare 的返回转成渲染可直接铺的表。

    cross_compare 给的是 matrix[{code, name, category, cells:{key:{score,hits}}}] 加
    ranking[{rank, key, total_score, grade, has_veto, evidence_count}]，不是渲染层
    以前假定的 dimensions/rows。这里两种形状都吃，且分组模式（region_industry）
    会把每个 group 单独成表——把组间和组内混在一张表里会读出错。
    """
    if not isinstance(comp, dict) or not comp:
        return {"empty": True, "groups": [], "headline": "", "notes": [], "missing": [],
                "significant": [], "close_pairs": [], "avoid": [], "comparability": ""}

    def _table(matrix: List[Dict[str, Any]], keys: List[str]) -> Dict[str, Any]:
        header = ["维度"] + [str(k) for k in keys]
        rows: List[List[str]] = []
        for row in matrix:
            if not isinstance(row, dict):
                continue
            cells = row.get("cells") or {}
            worst_key = str((row.get("worst") or {}).get("key") or "")
            is_negative = row.get("category") != "positive"
            vals = [f"{row.get('name', row.get('code', ''))}"
                    + ("" if is_negative else "（正向）")]
            for key in keys:
                cell = cells.get(key) or {}
                if not isinstance(cell, dict):
                    cell = {}
                score = float(cell.get("score") or 0)
                hits = cell.get("hits", 0)
                text = "—" if not cell else _num_score(score)
                if cell and score > 0:
                    text += f"（{hits}）"
                    if is_negative and key == worst_key:
                        text += " ▲"
                vals.append(text)
            rows.append(vals)
        return {"head": header, "rows": rows,
                "note": "单元格为「维度分（命中证据条数）」，▲ 是该维度上相对最差的一家。"
                        "0 只说明本批样本未命中，不等于没有问题。"}

    def _rank(ranking: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out = []
        for r in ranking or []:
            if not isinstance(r, dict):
                continue
            out.append({"rank": r.get("rank", ""), "name": r.get("key") or r.get("name") or "",
                        "total_score": r.get("total_score"), "grade": r.get("grade", ""),
                        "has_veto": bool(r.get("has_veto")), "evidence_count": r.get("evidence_count", 0)})
        return out

    groups: List[Dict[str, Any]] = []
    raw_groups = comp.get("groups")
    if isinstance(raw_groups, list) and raw_groups:
        for g in raw_groups:
            if not isinstance(g, dict):
                continue
            matrix = [m for m in (g.get("matrix") or []) if isinstance(m, dict)]
            keys = [str(r.get("key") or r.get("name") or "") for r in (g.get("ranking") or [])
                    if isinstance(r, dict)]
            groups.append({"name": str(g.get("group") or g.get("name") or "分组"),
                           "ranking": _rank(g.get("ranking") or []),
                           "table": _table(matrix, keys),
                           "company_count": g.get("company_count", len(keys)),
                           "evidence_total": g.get("evidence_total", 0),
                           "avg_total_score": g.get("avg_total_score"),
                           "worst_company": g.get("worst_company", ""),
                           "best_company": g.get("best_company", ""),
                           "common_risks": [{"name": d.get("name", d.get("code", "")),
                                             "hit_rate": d.get("hit_rate", 0),
                                             "hit_count": d.get("hit_count", 0),
                                             "avg_score": d.get("avg_score", 0)}
                                            for d in (g.get("common_risks") or [])
                                            if isinstance(d, dict)],
                           "insufficient_data": bool(g.get("insufficient_data"))})
    else:
        matrix = [m for m in (comp.get("matrix") or []) if isinstance(m, dict)]
        ranking = comp.get("ranking") or comp.get("companies") or []
        keys = [str(r.get("key") or r.get("name") or "") for r in ranking if isinstance(r, dict)]
        groups.append({"name": "对比样本",
                       "ranking": _rank(ranking), "table": _table(matrix, keys),
                       "company_count": comp.get("company_count", len(keys)),
                       "evidence_total": sum(int(r.get("evidence_count") or 0) for r in ranking
                                             if isinstance(r, dict)),
                       "avg_total_score": (comp.get("score_spread") or {}).get("median"),
                       "worst_company": "", "best_company": "", "common_risks": [],
                       "insufficient_data": bool(comp.get("insufficient_data"))})

    significant = [{"name": s.get("name", s.get("code", "")), "gap": s.get("gap", 0),
                    "hint": s.get("hint", "")}
                   for s in (comp.get("significant_dimensions") or []) if isinstance(s, dict)]
    close_pairs = [{"pair": " vs ".join(str(p) for p in (c.get("pair") or [])),
                    "diff": c.get("score_diff", 0), "decided_by": c.get("decided_by", ""),
                    "note": c.get("note", "")}
                   for c in (comp.get("close_pairs") or []) if isinstance(c, dict)]

    comparability = comp.get("comparability") or {}
    comp_text = ""
    if comparability:
        comp_text = str(comparability.get("level", ""))
        if comparability.get("differing_fields"):
            comp_text += "｜差异字段：" + "、".join(str(f) for f in comparability["differing_fields"])
        if comparability.get("unfilled_fields"):
            comp_text += "｜未填：" + "、".join(str(f) for f in comparability["unfilled_fields"])

    regional = [{"name": r.get("name", r.get("code", "")), "hit_rate": r.get("hit_rate", 0),
                 "group_count": r.get("group_count", 0), "hits": r.get("hits", 0)}
                for r in (comp.get("regional_common_risks") or []) if isinstance(r, dict)]

    suff = comp.get("sufficiency") or {}
    suff_lines = [str(suff[k]) for k in ("statement", "scope_note") if suff.get(k)]
    headline = str(suff.get("statement") or "")
    if not headline:
        total = sum(len(g["ranking"]) for g in groups)
        headline = f"共 {total} 家单位参与对比"

    avoid: List[str] = []
    for g in groups:
        for name in (g["worst_company"], ):
            if name:
                avoid.append(f"{g['name']} 内风险最高：{name}")
        for r in g["ranking"]:
            if r["has_veto"]:
                avoid.append(f"{r['name']}：含一票否决项，建议直接排除")

    return {
        "empty": not groups or all(not g["ranking"] and not g["table"]["rows"] for g in groups),
        "groups": groups, "headline": headline,
        "significant": significant, "close_pairs": close_pairs,
        "regional": regional, "comparability": comp_text,
        "avoid": list(dict.fromkeys(avoid)),
        "sufficiency": suff_lines, "usable": suff.get("usable"),
        "scope": comp.get("scope") or {},
        "missing": [str(m) for m in (comp.get("missing") or []) if m],
        "notes": [str(n) for n in (comp.get("notes") or []) if n],
        "disclaimer": str(comp.get("disclaimer") or ""),
        "insufficient": bool(comp.get("insufficient_data")),
    }


def _num_score(value: Any) -> str:
    try:
        return f"{float(value or 0):.1f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(value or "")


def subject_label(report: VettingReport) -> str:
    if report.company is not None and (report.company.display_name or report.company.name):
        return report.company.display_name or report.company.name
    if report.companies:
        return f"{len(report.companies)} 家单位横向对比"
    return report.subject or "未指定背调对象"


def grade_badge(report: VettingReport) -> str:
    grade = report.grade or "N/A"
    label = report.grade_label or "数据不足"
    # "不评级"/"N/A" 不是等级，拼"级"字会读成"不评级 级"
    suffix = " 级" if grade in ("A", "B", "C", "D", "E") else ""
    return f"{grade}{suffix} · {label} · 综合风险分 {report.total_score:.1f}/100"


def _fmt_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def company_field(company: Optional[VettingReport], name: str) -> str:  # pragma: no cover
    return _fmt_value(name)


def _money(value: Any) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{v:,.0f}" if v >= 1000 else f"{v:,.2f}".rstrip("0").rstrip(".")


def salary_facts(salary: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 salary_analysis.analyze() 的真实返回压成渲染可直接用的块。

    反编造要点：insufficient_data 只否掉「分位数/市场判断」这一块，
    结构红旗、试用期、到手反推各有自己的证据，不能被一起抹掉；
    反过来样本不足时这里一个区间数字都不会编出来。
    """
    if not isinstance(salary, dict) or not salary:
        return {"empty": True, "blocks": [], "missing": [], "notes": [], "headline": ""}

    subject = salary.get("subject") or {}
    offer = salary.get("offer") or {}
    benchmark = salary.get("benchmark") or {}
    verdict = salary.get("verdict") or {}
    wage = salary.get("minimum_wage") or {}
    probation = salary.get("probation") or {}
    net = salary.get("net_pay") or {}
    living = salary.get("cost_of_living") or {}

    blocks: List[Dict[str, Any]] = []

    scope_bits: List[str] = []
    if subject.get("city"):
        scope_bits.append(f"城市 {subject['city']}")
    if subject.get("position"):
        scope_bits.append(f"岗位 {subject['position']}")
    if subject.get("years") not in (None, ""):
        scope_bits.append(f"年限 {subject['years']}")
    offer_line = ""
    if offer.get("parsed"):
        low, high = _money(offer.get("monthly_low")), _money(offer.get("monthly_high"))
        offer_line = f"offer：{low}" + (f"~{high}" if high and high != low else "") + " 元/月"
        if offer.get("salary_months"):
            offer_line += f" · {offer['salary_months']} 薪"
        if offer.get("annual_cny"):
            offer_line += f"（年薪约 {_money(offer['annual_cny'])} 元）"
        if offer.get("raw"):
            offer_line += f" ｜ 原文：{str(offer['raw'])[:60]}"
    else:
        offer_line = "offer：未提供或未抽到可核验数字（本模块不做任何估算）"
    blocks.append({"title": "口径",
                   "lines": [" / ".join(scope_bits + [offer_line]) if scope_bits else offer_line],
                   "insufficient": False})

    if benchmark.get("insufficient_data"):
        blocks.append({"title": "市场基准",
                       "lines": [f"样本不足（{benchmark.get('sample_count', 0)} 条，"
                                 f"需 ≥{benchmark.get('required_samples', 5)} 条），不输出分位数区间"],
                       "insufficient": True})
    else:
        ref = ", ".join(f"P{k[1:]} {_money(benchmark.get(k))}"
                        for k in ("p25", "p50", "p75") if benchmark.get(k) is not None)
        lines = [f"样本 {benchmark.get('sample_count', 0)} 条 ｜ {ref}"
                 + (f" ｜ 极值 {_money(benchmark.get('min'))}~{_money(benchmark.get('max'))}"
                    if benchmark.get("min") is not None else "")]
        if benchmark.get("note"):
            lines.append(str(benchmark["note"]))
        blocks.append({"title": "市场基准", "lines": lines, "insufficient": False})

    if verdict.get("verdict"):
        level = _VERDICT_LEVEL_LABELS.get(str(verdict.get("level")), str(verdict.get("level") or ""))
        line = f"{level}：{verdict.get('message', '')}".rstrip("：")
        ref = verdict.get("reference") or {}
        if ref.get("p50") is not None:
            line += (f"（对照 P25 {_money(ref.get('p25'))} / P50 {_money(ref.get('p50'))}"
                     f" / P75 {_money(ref.get('p75'))}）")
        if verdict.get("condition"):
            line += f" ｜ 判据：{verdict['condition']}"
        lines = [line]
        if verdict.get("basis_note"):
            lines.append(f"注：{verdict['basis_note']}")
        blocks.append({"title": "市场判断", "lines": lines,
                       "insufficient": bool(verdict.get("insufficient_data"))})
    else:
        why = "; ".join(str(m) for m in (verdict.get("missing") or []) if m) or "缺少可比样本或 offer 数值"
        blocks.append({"title": "市场判断",
                       "lines": [f"无法判定 —— {why}（不给出高于/低于市场的结论）"],
                       "insufficient": True})

    if wage.get("amount") is not None:
        blocks.append({"title": "当地最低工资",
                       "lines": [f"{wage.get('city', '')} { _money(wage['amount'])} 元/月"
                                 f"（快照 {wage.get('as_of', '日期未知')}，须以最新公布值核对）"],
                       "insufficient": False})
    else:
        blocks.append({"title": "当地最低工资",
                       "lines": ["; ".join(str(m) for m in (wage.get("missing") or ["未提供城市"]) if m)],
                       "insufficient": True})

    flags = [f for f in (salary.get("structure_red_flags") or []) if isinstance(f, dict)]
    if flags:
        lines = []
        for f in flags:
            hit = (f.get("hits") or [{}])[0]
            context = str(hit.get("context") or "").strip()
            lines.append(f"⚠ {f.get('pattern', '')}（严重度 {_SEVERITY_LABELS.get(str(f.get('severity')), f.get('severity', ''))}，"
                         f"命中 {f.get('hit_count', len(f.get('hits') or []))} 处）：{f.get('risk', '')}"
                         + (f" ｜ 原文片段『{context}』" if context else ""))
            if f.get("action"):
                lines.append(f"   → {f['action']}")
        blocks.append({"title": "薪酬结构红旗", "lines": lines, "insufficient": False})
    else:
        blocks.append({"title": "薪酬结构红旗",
                       "lines": ["未检出（不等于结构没问题——请要求书面列明固定/浮动部分）"],
                       "insufficient": True})

    checks = [c for c in (probation.get("checks") or []) if isinstance(c, dict)]
    if checks:
        blocks.append({"title": "试用期合规",
                       "lines": [f"- {c.get('check', '')}：{_CHECK_RESULT_LABELS.get(str(c.get('result')), c.get('result', ''))}"
                                 f" —— {c.get('detail', '')}" for c in checks],
                       "insufficient": False})
    else:
        blocks.append({"title": "试用期合规",
                       "lines": ["无法核对：" + "; ".join(str(m) for m in (probation.get("missing") or []) if m)
                                 or "缺少试用期约定"],
                       "insufficient": True})

    estimate = net.get("estimate") or {}
    if estimate:
        lines = [f"按税前 {_money(estimate.get('gross_monthly'))} 元、足额基数反推："
                 f"社保个人 {_money(estimate.get('social_insurance_personal'))}、"
                 f"公积金个人 {_money(estimate.get('housing_fund_personal'))}、"
                 f"个税 {_money(estimate.get('individual_income_tax'))} → "
                 f"到手约 {_money(estimate.get('net_monthly'))} 元/月"
                 f"（年约 {_money(estimate.get('net_annual'))} 元）"]
        stated = net.get("stated_net") or {}
        if stated.get("value") is not None:
            lines.append(f"声称到手 {_money(stated['value'])} 元 vs 反推 {_money(stated.get('expected_net'))} 元"
                         f"（{float(stated.get('ratio_to_expected') or 0):.0%}）")
        for sig in [s for s in (net.get("signals") or []) if isinstance(s, dict)][:3]:
            lines.append(f"⚠ {sig.get('signal', '')}：{sig.get('detail', '')}")
            if sig.get("action"):
                lines.append(f"   → {sig['action']}")
        lines.append(f"假设：公积金比例 {net.get('assumptions', {}).get('housing_fund_rate', '')}，"
                     f"{net.get('assumptions', {}).get('excludes', '')}；为粗估，须以工资条与社保权益记录单核对")
        blocks.append({"title": "到手反推", "lines": lines,
                       "insufficient": bool(net.get("insufficient_data"))})
    else:
        blocks.append({"title": "到手反推",
                       "lines": ["; ".join(str(m) for m in (net.get("missing") or ["未提供税前月薪"]) if m)],
                       "insufficient": True})

    if living.get("multiplier") is not None:
        line = (f"生活成本系数 {living.get('multiplier')}（基准：{living.get('baseline', '二线=1.0')}，"
                f"{'命中快照' if living.get('matched_snapshot') else '未收录该城市，取默认值'}）")
        if living.get("adjusted_for_ranking") is not None:
            line += f"；跨城粗排等效月薪 {_money(living['adjusted_for_ranking'])} 元"
        line += "。仅供排序，不可用于精算或谈薪报价"
        blocks.append({"title": "跨城市可比", "lines": [line], "insufficient": False})

    signals = [s for s in (salary.get("evidence_salary_signals") or []) if isinstance(s, dict)]
    if signals:
        blocks.append({"title": "证据里的薪资数字",
                       "lines": [f"- {_money(s.get('monthly'))} 元/月（{s.get('kind', '')}，"
                                 f"{s.get('platform') or '未标注来源'}，置信 {s.get('confidence', '')}）"
                                 f"『{str(s.get('quote', ''))[:60]}』" for s in signals[:8]],
                       "insufficient": False})

    headline = ""
    if verdict.get("verdict") and not verdict.get("insufficient_data"):
        headline = f"{_VERDICT_LEVEL_LABELS.get(str(verdict.get('level')), '')}｜{verdict.get('message', '')[:60]}"
    elif salary.get("insufficient_data"):
        headline = "可比样本不足 —— 本节只给结构性核对，不给市场位次"

    return {
        "empty": False,
        "headline": headline,
        "blocks": blocks,
        "missing": [str(m) for m in (salary.get("missing") or []) if m],
        "insufficient_scopes": [str(s) for s in (salary.get("insufficient_scopes") or []) if s],
        "notes": [str(n) for n in (salary.get("notes") or []) if n],
        "disclaimer": str(salary.get("disclaimer") or ""),
        "evidence_count": salary.get("evidence_count", len(signals)),
    }


def overtime_facts(overtime: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """工时专项（overtime_analysis.analyze 的真实返回）→ 渲染块。

    这里所有小时数都带"假设"字样：文本自述推不出工时时模块返回
    insufficient_data，我们把它原样说出来，绝不拿行业平均值补。
    """
    if not isinstance(overtime, dict) or not overtime:
        return {"empty": True, "blocks": [], "missing": [], "notes": [], "headline": ""}

    weekly = overtime.get("weekly_hours") or {}
    schedules = [s for s in (overtime.get("schedules") or []) if isinstance(s, dict)]
    status = overtime.get("payment_status") or {}
    pay = overtime.get("overtime_pay") or {}
    legal = [a for a in (overtime.get("legal_assessment") or []) if isinstance(a, dict)]
    mitigation = [m for m in (overtime.get("mitigation") or []) if isinstance(m, dict)]
    limits = overtime.get("limits") or {}

    blocks: List[Dict[str, Any]] = []

    if schedules:
        lines = []
        for s in schedules[:8]:
            mark = "" if s.get("polarity") != "positive" else "✓"
            lines.append(f"- {mark} {s.get('label', '')}"
                         + (f"（原文『{s.get('matched')}』）" if s.get("matched") else "")
                         + f"：{short_detail(s.get('detail', ''), 90)}")
            if s.get("quote"):
                lines.append(f"  出处原话『{str(s['quote'])[:70]}』")
            if s.get("action"):
                lines.append(f"  → {short_detail(s['action'], 90)}")
        blocks.append({"title": "识别到的工作制", "lines": lines, "insufficient": False})
    else:
        blocks.append({"title": "识别到的工作制",
                       "lines": ["证据里没有可识别的班次/工时描述 —— 不等于不加班，面谈时必须直接问"],
                       "insufficient": True})

    if weekly.get("insufficient_data") or weekly.get("estimated") is None:
        blocks.append({"title": "周工时推算",
                       "lines": ["无法推算：" + ("；".join(str(m) for m in (weekly.get("missing") or []) if m)
                                               or "缺少每日小时数或每周天数"),
                                 "（本模块不引用行业平均值代替缺失数据）"],
                       "insufficient": True})
    else:
        std = limits.get("standard_weekly_hours", weekly.get("standard_weekly_hours", 40))
        line = (f"推算约 {weekly.get('estimated')} 小时/周"
                + (f"（区间 {weekly.get('low')}~{weekly.get('high')}）" if weekly.get("low") is not None else "")
                + f"，法定标准 {std} 小时")
        if weekly.get("monthly_overtime_hours") is not None:
            cap = limits.get("monthly_overtime_cap_hours", weekly.get("monthly_overtime_cap_hours", 36))
            line += f"；折算月加班约 {weekly['monthly_overtime_hours']} 小时" \
                    f"（月上限 {cap} 小时，{'已超' if weekly.get('exceeds_36h_cap') else '未见超'}）"
        lines = [line]
        for b in (weekly.get("basis") or [])[:3]:
            lines.append(f"  · 依据：{short_detail(b, 100)}")
        for a in list(dict.fromkeys(weekly.get("assumptions") or []))[:3]:
            lines.append(f"  · 假设：{short_detail(a, 90)}")
        blocks.append({"title": "周工时推算", "lines": lines, "insufficient": False})

    unpaid = [u for u in (status.get("unpaid_signals") or []) if isinstance(u, dict)]
    substitute = [s for s in (status.get("substitute_practices") or []) if isinstance(s, dict)]
    lines = [f"{status.get('summary', '')}"]
    for u in unpaid[:4]:
        lines.append(f"⚠ {u.get('term', '')}：『{u.get('context', '')}』")
    for s in substitute[:3]:
        lines.append(f"⚠ {s.get('note', '')}")
    blocks.append({"title": "加班报酬", "lines": [l for l in lines if l],
                   "insufficient": not unpaid and not substitute})

    if pay.get("estimate"):
        est = pay["estimate"]
        blocks.append({"title": "加班费估算",
                       "lines": [est.get("range_text", ""), f"明细：{est.get('detail', '')}"]
                                + [f"- {p.get('kind', '')} ×{p.get('multiplier', '')} → {p.get('amount_cny', '')} 元"
                                   for p in (est.get("parts") or []) if isinstance(p, dict)],
                       "insufficient": False})
    else:
        blocks.append({"title": "加班费估算",
                       "lines": ["缺少输入，未计算（不会代拟加班基数）："
                                 + "、".join(str(m) for m in (pay.get("missing_inputs") or []) if m)],
                       "insufficient": True})

    if legal:
        blocks.append({"title": "法律定性",
                       "lines": [f"- {a.get('conclusion', '')}"
                                 + (f"（依据：{'、'.join(str(x) for x in (a.get('legal_basis') or []))}）"
                                    if a.get("legal_basis") else "") for a in legal[:5]],
                       "insufficient": False})

    headline = ""
    if weekly.get("exceeds_36h_cap"):
        headline = f"月加班推算 {weekly.get('monthly_overtime_hours')} 小时，超《劳动法》第41条 36 小时上限"
    elif weekly.get("estimated"):
        headline = f"推算周工时约 {weekly['estimated']} 小时"

    return {
        "empty": False,
        "headline": headline,
        "blocks": blocks,
        "mitigation": [f"- {m.get('agreement', '')}：{m.get('conclusion', '')}" for m in mitigation[:3]],
        "missing": [str(m) for m in (overtime.get("missing") or []) if m],
        "notes": [str(n) for n in (overtime.get("notes") or []) if n],
        "disclaimer": str(overtime.get("disclaimer") or ""),
        "insufficient": bool(overtime.get("insufficient_data")),
        "evidence_count": overtime.get("evidence_count", 0),
    }


def timeline_facts(timeline: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """纵向时间线的统一读法。既接受 turnover_analysis.analyze() 的真实结构
    （layoff_batches/arbitration/headcount_gap/signals），也接受通用的
    {buckets, dimension_trends} 形式。输出与 salary/overtime 一致的 blocks 形状，
    三个渲染器共用一套展开逻辑。"""
    if not isinstance(timeline, dict) or not timeline:
        return {"empty": True, "blocks": [], "rows": [], "trends": [], "notes": [], "missing": []}

    blocks: List[Dict[str, Any]] = []
    batches = timeline.get("layoff_batches") or {}

    bucket_lines: List[str] = []
    for b in (batches.get("batches") or []):
        if isinstance(b, dict):
            size = int(b.get("size") or len(b.get("evidence_ids") or []))
            bucket_lines.append(f"- {b.get('month', '')}：{size} 条 "
                                + score_bar(min(100.0, size * 20.0), width=10))
    aged = batches.get("by_age_bucket") or timeline.get("buckets") or {}
    if isinstance(aged, dict) and aged:
        bucket_lines.append("- 按距今时长：" + "、".join(
            f"{k} {v} 条" for k, v in sorted(aged.items(), key=lambda kv: str(kv[0]))))
    elif isinstance(aged, (list, tuple)):
        for bucket in aged:
            if isinstance(bucket, dict):
                label = str(bucket.get("label") or bucket.get("bucket") or "")
                count = bucket.get("count", bucket.get("negative_count",
                              bucket.get("evidence_count", len(bucket.get("evidence_ids") or []))))
                bucket_lines.append(f"- {label}：{count} 条")
            elif isinstance(bucket, (list, tuple)) and len(bucket) == 2:
                bucket_lines.append(f"- {bucket[0]}：{bucket[1]} 条")
            elif isinstance(bucket, str):
                bucket_lines.append(f"- {bucket}")
    if batches.get("undated_evidence_ids"):
        bucket_lines.append(f"- 无法定日期：{len(batches['undated_evidence_ids'])} 条"
                            "（不计入批次，只作背景）")
    waves = batches.get("waves") if isinstance(batches, dict) else None
    if waves:
        bucket_lines.append(f"- 集中裁员波次：{len(waves)} 波（"
                            + "、".join("、".join(w) if isinstance(w, (list, tuple)) else str(w)
                                        for w in waves[:3]) + "）")
    if isinstance(batches, dict) and batches.get("span_months") is not None:
        bucket_lines.append(f"- 跨度 {batches['span_months']} 个月，"
                            f"出现月份 {batches.get('distinct_months', len(waves or []))} 个")
    if bucket_lines:
        blocks.append({"title": "裁员/缩编批次", "lines": bucket_lines,
                       "insufficient": bool(batches.get("insufficient_data"))})
    elif isinstance(batches, dict) and batches:
        blocks.append({"title": "裁员/缩编批次",
                       "lines": ["无法归批：" + ("；".join(str(m) for m in (batches.get("missing") or []) if m)
                                               or "没有带日期的裁员证据")],
                       "insufficient": True})

    arb = timeline.get("arbitration") or {}
    if arb:
        trend = TREND_LABELS.get(str(arb.get("trend") or ""), str(arb.get("trend") or ""))
        counts = arb.get("stated_case_counts") or []
        lines = [f"证据 {arb.get('evidence_count', 0)} 条"
                 + (f"，自述案件数 {'、'.join(str(c) for c in counts[:5])}" if counts else "")
                 + (f"，趋势 {trend}" if trend and trend != "—" else "")]
        yearly = arb.get("yearly_evidence_counts") or {}
        if yearly:
            lines.append("年度分布：" + "、".join(f"{k} {v} 条" for k, v in list(yearly.items())[-6:]))
        if arb.get("note"):
            lines.append(f"注：{arb['note']}")
        blocks.append({"title": "涉诉与仲裁", "lines": lines,
                       "insufficient": bool(arb.get("insufficient_data"))})

    gap = timeline.get("headcount_gap") or {}
    if gap:
        ratios = gap.get("ratios") or {}
        bits = []
        if ratios.get("insured_per_opening") is not None:
            bits.append(f"参保/在招 = {ratios['insured_per_opening']}")
        if ratios.get("insured_vs_claimed") is not None:
            bits.append(f"参保/宣称 = {float(ratios['insured_vs_claimed']):.0%}")
        if gap.get("outsourcing_signals"):
            bits.append(f"外包/派遣表述 {gap['outsourcing_signals']} 条")
        lines = []
        if gap.get("insufficient_data"):
            why = "、".join(str(m) for m in (gap.get("missing") or []) if m) or "缺少参保或招聘口径"
            lines.append(f"无法计算 —— 缺 {why}")
        else:
            lines.append("，".join(bits) or "有数据但未形成可比值")
        lines.extend(f"⚠ {f}" for f in (gap.get("findings") or [])[:2])
        blocks.append({"title": "参保 vs 招聘规模", "lines": lines,
                       "insufficient": bool(gap.get("insufficient_data"))})

    sig = timeline.get("signals") or {}
    if sig:
        if sig.get("insufficient_data"):
            blocks.append({"title": "流动/淘汰信号",
                           "lines": ["未检出（不等于人员稳定——请核查清单里的招聘与参保口径）"],
                           "insufficient": True})
        else:
            line = (f"等级 {level_label(str(sig.get('level') or ''))}，命中 {sig.get('hit_count', 0)} 条"
                    + (f"，帖内自述比例 {'/'.join(str(p) for p in sig.get('reported_rates_percent') or [])}%"
                       if sig.get("reported_rates_percent") else ""))
            blocks.append({"title": "流动/淘汰信号", "lines": [line], "insufficient": False})

    trends: List[str] = []
    for dim in (timeline.get("dimension_trends") or []):
        if isinstance(dim, dict):
            trends.append(f"- {dim.get('name', '')}："
                          f"{dim.get('trend_label') or TREND_LABELS.get(str(dim.get('trend') or ''), dim.get('trend', ''))}")
    if trends:
        blocks.append({"title": "维度趋势", "lines": trends, "insufficient": False})

    rows = [l for b in blocks for l in b["lines"]]
    notes: List[str] = []
    if isinstance(batches, dict) and batches.get("note"):
        notes.append(str(batches["note"]))
    notes += [str(n) for n in (timeline.get("notes") or []) if n]
    if timeline.get("note"):
        notes.append(str(timeline["note"]))
    return {
        "empty": not blocks,
        "blocks": blocks,
        "rows": rows,
        "trends": trends,
        "notes": list(dict.fromkeys(notes)),
        "missing": [str(m) for m in (timeline.get("missing") or []) if m],
        "disclaimer": str(timeline.get("disclaimer") or ""),
        "insufficient": bool(timeline.get("insufficient_data")),
    }


_PATTERN_LABELS = {
    "scheme_extraction": "套取方案/试稿", "data_request": "索要前公司数据或客户名单",
    "fee_collection": "以招聘名义收费", "paid_referral": "付费内推",
    "document_retention": "扣押证件", "privacy_probing": "盘问婚育等隐私",
    "recruit_to_train": "招转培（先培训后入职）",
}


def recruitment_facts(recruit: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """招聘真实性（虚假招聘 / HR 套方案）的统一读法。

    反编造要点：JD 缺失时不做薪资落差判断，这里就把"未做"说出来；
    招转培只有在同时出现"收钱"与"低门槛/包就业"时才给结论，
    单项特征只写"不足以认定"。
    """
    if not isinstance(recruit, dict) or not recruit:
        return {"empty": True, "blocks": [], "missing": [], "notes": [], "headline": ""}

    gap = recruit.get("jd_gap") or {}
    behavior = recruit.get("hr_patterns") or {}
    training = recruit.get("recruit_to_train") or {}
    persist = recruit.get("posting_persistence") or gap.get("permanence") or {}
    blocks: List[Dict[str, Any]] = []

    findings = [f for f in (gap.get("findings") or []) if isinstance(f, dict)]
    lines: List[str] = []
    for f in findings[:6]:
        flag = "（需核实）" if f.get("verify_needed") else ""
        lines.append(f"- {f.get('issue', '')}{flag}：{short_detail(f.get('detail', ''), 110)}")
        if f.get("action"):
            lines.append(f"  → {short_detail(f['action'], 100)}")
        for s in (f.get("gap_samples") or [])[:2]:
            if isinstance(s, dict):
                lines.append(f"  · 自述 {s.get('reported_monthly', '')} 元 vs JD {s.get('jd_monthly_low', '')} 元"
                             f"（低 {float(s.get('gap_ratio') or 0):.0%}，出处 {s.get('platform', '')}）")
    if not lines:
        lines.append("- 未识别到岗位真实性问题"
                     + (f"（缺 {short_detail('、'.join(str(m) for m in (gap.get('missing') or []) if m), 80)}）"
                        if gap.get("missing") else ""))
    blocks.append({"title": "JD 与现实的落差", "lines": lines,
                   "insufficient": bool(gap.get("insufficient_data"))})

    signals = [s for s in (persist.get("signals") or []) if isinstance(s, dict)]
    if signals:
        blocks.append({"title": "岗位长期挂网",
                       "lines": [f"- {s.get('issue') or s.get('detail', '')}"
                                 f"：{short_detail(s.get('detail', ''), 90)}"
                                 + (f"（出处 {s.get('evidence_id', '')}）" if s.get("evidence_id") else "")
                                 for s in signals[:3]],
                       "insufficient": False})

    flags = [f for f in (behavior.get("risk_flags") or []) if isinstance(f, dict)]
    lines = []
    for f in flags[:6]:
        label = _PATTERN_LABELS.get(str(f.get("type")), str(f.get("type")))
        sample = f.get("sample") or {}
        lines.append(f"⚠ {label}：命中 {f.get('hit_count', 0)} 条"
                     + (f"，原文『{short_detail(sample.get('context', ''), 60)}』" if sample else ""))
        if f.get("action_hint"):
            lines.append(f"  → {short_detail(f['action_hint'], 100)}")
        if f.get("verify_needed"):
            lines.append("  · 需凭证/官方核查后才可定性，本工具不做违法认定")
    if behavior.get("fee_amount_text"):
        lines.append(f"- 文本中出现的收费金额：{behavior['fee_amount_text']} 元"
                     "（仅摘录，需以付款凭证为准）")
    if lines:
        blocks.append({"title": "HR/面试官行为模式", "lines": lines, "insufficient": False})
    else:
        blocks.append({"title": "HR/面试官行为模式",
                       "lines": ["未命中套方案/要数据/收费/扣证件等模式"
                                 "（不等于没有发生——面试现场留意并留痕）"],
                       "insufficient": True})

    traits = training.get("traits") or {}
    if traits:
        lines = ["- 特征分布：" + "、".join(f"{k} {v} 条" for k, v in sorted(traits.items()))]
        if training.get("verdict"):
            lines.append(f"判断：{training['verdict']}")
        if training.get("amount_text"):
            lines.append(f"- 涉及金额：{training['amount_text']} 元（以协议与收据为准）")
        for h in (training.get("hits") or [])[:3]:
            if isinstance(h, dict):
                lines.append(f"  · 『{h.get('keyword', '')}』上下文：{short_detail(h.get('context', ''), 70)}")
        blocks.append({"title": "招转培特征", "lines": lines,
                       "insufficient": bool(training.get("insufficient_data"))})

    check = [c for c in (recruit.get("checklist") or []) if isinstance(c, dict)]
    if check:
        blocks.append({"title": "面试前自检动作",
                       "lines": [f"- {c.get('step', '')}：{short_detail(c.get('how', ''), 100)}"
                                 for c in check[:10]],
                       "insufficient": False})

    red = [str(r) for r in (recruit.get("red_flags") or []) if r]
    return {
        "empty": False,
        "headline": "红旗信号：" + "、".join(red[:3]) if red else "",
        "blocks": blocks,
        "red_flags": red,
        "missing": [str(m) for m in (recruit.get("missing") or []) if m],
        "notes": [str(n) for n in (recruit.get("notes") or []) if n],
        "disclaimer": str(recruit.get("disclaimer") or ""),
        "insufficient": bool(recruit.get("insufficient_data")),
    }


def review_facts(review: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """论坛/自媒体口碑的统一读法：分主题正负 + 分人群 + 交叉表。

    小样本是这里的主要风险：主题样本 <3 条时 analysis 只给 low_sample 不给结论，
    渲染层必须把这层意思原样传出去，不能因为"看起来有数"就读成倾向。
    """
    if not isinstance(review, dict) or not review:
        return {"empty": True, "blocks": [], "missing": [], "notes": [], "headline": ""}

    overall = review.get("overall") or {}
    topics = review.get("topics") or {}
    groups = review.get("status_groups") or {}
    matrix = review.get("cross_matrix") or {}
    blocks: List[Dict[str, Any]] = []

    samples = int(overall.get("samples") or 0)
    lines = [f"- 样本 {samples} 条：负面 {overall.get('negative', 0)}／正面 {overall.get('positive', 0)}"
             f"／中立 {overall.get('neutral', 0)}"
             + (f"，负面占比 {float(overall.get('negative_ratio') or 0):.0%}" if samples else "")]
    platforms = overall.get("platforms") or {}
    if platforms:
        lines.append("- 来源分布：" + "、".join(
            f"{k} {v} 条" for k, v in sorted(platforms.items(), key=lambda kv: -kv[1])[:6]))
    if overall.get("corroborated_samples"):
        lines.append(f"- 多平台互相印证：{overall['corroborated_samples']} 条")
    if overall.get("usability") != "usable":
        lines.append(f"- 样本不足 {samples} 条，整体倾向本轮不作判断"
                     f"（门槛 {review.get('min_topic_samples', 3)} 条）")
    blocks.append({"title": "样本与来源", "lines": lines,
                   "insufficient": overall.get("usability") != "usable"})

    lines = []
    ranked = sorted([t for t in topics.values() if isinstance(t, dict) and t.get("samples")],
                    key=lambda t: (bool(t.get("low_sample")), float(t.get("net_sentiment") or 0)))
    for t in ranked:
        tag = "（样本不足，不作判断）" if t.get("low_sample") else ""
        lines.append(f"- {t.get('label', '')}：{t.get('conclusion') or '—'}"
                     f"｜负 {t.get('negative', 0)}／正 {t.get('positive', 0)}／共 {t.get('samples', 0)} 条{tag}")
        if t.get("negative_detail"):
            lines.append(f"  · {short_detail(t['negative_detail'], 90)}")
    if lines:
        blocks.append({"title": "分主题口碑（HR/领导/同事/考核目标/待遇…）",
                       "lines": lines, "insufficient": not ranked})
    else:
        blocks.append({"title": "分主题口碑（HR/领导/同事/考核目标/待遇…）",
                       "lines": ["各主题均无样本 —— 未检出 ≠ 没有人抱怨，"
                                 "请按核查清单去脉脉/看准网/职友集补样本"],
                       "insufficient": True})

    quotes: List[str] = []
    for t in ranked[:6]:
        for q in (t.get("representative_quotes") or [])[:1]:
            if not isinstance(q, dict):
                continue
            who = {"negative": "负", "positive": "正"}.get(str(q.get("polarity")), "中")
            quotes.append(f"- 【{t.get('label', '')}·{who}·{q.get('platform', '')}"
                          f"·{q.get('status', '')}／{q.get('published_at') or '日期未知'}】"
                          f"『{short_detail(q.get('quote', ''), 90)}』")
    if quotes:
        blocks.append({"title": "代表原文（逐条回链）", "lines": quotes[:6], "insufficient": False})

    lines = []
    for name, g in (groups.items() if isinstance(groups, dict) else []):
        if not isinstance(g, dict):
            continue
        top = "、".join(f"{x.get('label', '')}({x.get('count', 0)})"
                        for x in (g.get("top_topics") or [])[:3] if isinstance(x, dict))
        lines.append(f"- {name}：样本 {g.get('samples', 0)} 条"
                     f"（负 {g.get('negative', 0)}／正 {g.get('positive', 0)}）"
                     + (f"，集中在 {top}" if top else ""))
    if lines:
        blocks.append({"title": "分人群口径（在职/离职/面试者）", "lines": lines,
                       "insufficient": samples < int(review.get("min_topic_samples") or 3)})

    table: Dict[str, Any] = {}
    rows = [r for r in (matrix.get("rows") or []) if isinstance(r, dict)]
    statuses = [str(s) for s in (matrix.get("statuses") or []) if s]
    if rows and statuses:
        table = {"head": ["主题 \\ 人群"] + statuses + ["合计"],
                 "rows": [[str(r.get("label", ""))] +
                          [str((r.get("cells") or {}).get(s, 0)) for s in statuses] +
                          [str(r.get("total", 0)) + ("＊" if r.get("low_sample") else "")]
                          for r in rows if r.get("total")],
                 "note": str(matrix.get("note") or "") + "（＊=该行合计 <3，差异不可读）"}

    headline = ""
    worst = [str(t.get("label", "")) for t in ranked if not t.get("low_sample")
             and float(t.get("net_sentiment") or 0) <= -0.2]
    best = [str(t.get("label", "")) for t in ranked if not t.get("low_sample")
            and float(t.get("net_sentiment") or 0) >= 0.2]
    if worst:
        headline = "负面集中在：" + "、".join(worst[:3])
    if best:
        headline += ("；正面集中在：" if headline else "正面集中在：") + "、".join(best[:3])

    return {
        "empty": False,
        "headline": headline,
        "blocks": blocks,
        "table": table,
        "insufficient_topics": [str(t) for t in (review.get("insufficient_topics") or []) if t],
        "missing": [str(m) for m in (review.get("missing") or []) if m],
        "notes": [str(n) for n in (review.get("notes") or []) if n],
        "disclaimer": str(review.get("disclaimer") or ""),
        "insufficient": bool(review.get("insufficient_data")),
    }


# ---------------------------------------------------------------------------
# 单位类型口径
# ---------------------------------------------------------------------------

#: 类型只影响"怎么读证据"，不影响"证据有多强"。这句话必须出现在报告里，
#: 否则读者会以为换了单位类型分数就会变，进而怀疑评分被口径左右。
_UNIT_DISCLAIMER = ("单位类型只改变解读口径与核查渠道，不改变任何维度的分数："
                    "同一句证据在央企或在私企算同样强度，差别在怎么读、去哪里核。")

_SIGNAL_KIND_LABELS = {
    "keyword": "名称关键词",
    "keyword_in_question": "问法里的类型词",
    "name_pattern": "名称形态",
    "suffix": "名称后缀",
    "state_name_form": "『中国/国/中字头』名号",
    "nature": "单位性质声明",
    "explicit": "调用方显式指定",
    "industry_hint": "行业词推断",
    "weak_keyword": "弱信号词",
    "fallback_suffix": "公司/厂/店后缀兜底",
    "none": "无可用信号",
}

_IDENTITY_HINTS = {
    "dispatch": "派遣/外包身份的劳动关系在中介或外包公司，仲裁被申请人与追责对象都要按合同主体重新认",
    "public": "编制身份以编制部门登记与招聘公告为准，单位口头确认不算",
    "mixed": "备案制/员额制不等价于实名编制，待遇与晋升通道需看当地公告",
}


def _confidence_label(value: Any) -> str:
    try:
        x = float(value or 0)
    except (TypeError, ValueError):
        return "未知"
    if x >= 0.8:
        return "高"
    if x >= 0.6:
        return "中"
    if x >= 0.45:
        return "低"
    return "很弱"


def _str_list(payload: Dict[str, Any], key: str) -> List[str]:
    return [str(x) for x in (payload.get(key) or []) if x]


def unit_facts(profile: Optional[Dict[str, Any]],
               calibration: Optional[List[Dict[str, Any]]] = None,
               include_calibration: bool = True) -> Dict[str, Any]:
    """单位类型画像 → 可直接渲染的口径块。没有画像或认不出类型时如实给『未能判定』。

    calibration 是 risk_scoring.apply_unit_calibration 的产物（维度级口径说明），
    渲染层只读它，不再自己查知识库——否则口径文案改了报告不会跟着改。
    include_calibration=False 给对话框用：那里每条维度行已经带了口径，
    同一句话在同一个屏幕上出现两次会让人怀疑报告是拼模板拼坏的。
    """
    if not isinstance(profile, dict) or not profile:
        return {"empty": True, "blocks": [], "missing": [], "notes": [], "table": {}}

    blocks: List[Dict[str, Any]] = []
    code = str(profile.get("code") or "")
    unknown = bool(profile.get("is_unknown")) or code == "unknown"

    head_bits = [str(profile.get("subject") or "")] if profile.get("subject") else []
    if unknown:
        headline = "未能判定单位类型：本轮按通用口径出具，不预设单位性质"
    else:
        headline = (f"类型判定：{profile.get('name') or code}"
                    f"（{(profile.get('family_label') or '').strip() or '未归口'}）"
                    f" ｜ 置信 {float(profile.get('confidence') or 0):.2f}"
                    f"（{_confidence_label(profile.get('confidence'))}）")

    sig = profile.get("primary_signal") or {}
    judge = [f"- 主要依据：{_SIGNAL_KIND_LABELS.get(str(sig.get('kind') or ''), str(sig.get('kind') or ''))}"
             f"『{short_detail(sig.get('value', ''), 60)}』"]
    alts = [a for a in (profile.get("alternatives") or []) if isinstance(a, dict)]
    if alts:
        judge.append("- 备选类型：" + "；".join(
            f"{type_meta(str(a.get('code') or '')).get('short') or a.get('code')}"
            f"（{float(a.get('score') or 0):.2f}，依据『{short_detail(a.get('signal', ''), 40)}』）"
            for a in alts[:3]))
    if profile.get("name_conflict"):
        judge.append(f"- ⚠ {profile['name_conflict']}（以合同盖章主体为准）")
    blocks.append({"title": "判定依据", "lines": judge, "insufficient": unknown})

    layers = []
    entity = _str_list(profile, "entity_layers")
    employ = _str_list(profile, "employment_layers")
    if entity:
        layers.append(f"- 主体层级：{' → '.join(entity)}")
    if employ:
        layers.append(f"- 用工层级：{'、'.join(employ)}")
    identities = [i for i in (profile.get("identity_terms") or []) if isinstance(i, dict)]
    if identities:
        layers.append("- 用工身份：" + "；".join(
            f"{i.get('label', '')}（原话『{i.get('term', '')}』）" for i in identities[:3]))
        kinds = {str(i.get("kind") or "") for i in identities}
        for kind in ("dispatch", "public", "mixed"):
            if kind in kinds:
                layers.append(f"  · {_IDENTITY_HINTS[kind]}")
    if profile.get("is_branch"):
        layers.append(f"- 分支形态：{profile.get('branch_form') or '分支/下属实体'}"
                      "——合同主体、社保缴纳单位、实际用工地点可能分属不同法人，评价总部口碑不能套到本页")
    if layers:
        blocks.append({"title": "主体与用工分层", "lines": layers, "insufficient": False})

    risks = []
    for item in (profile.get("key_risks") or []):
        if not isinstance(item, dict):
            continue
        name = dimension_meta(str(item.get("dimension") or "")).get("name") or item.get("dimension")
        risks.append(f"- 【{name}】{short_detail(item.get('signal', ''), 90)}")
        if item.get("check"):
            risks.append(f"  怎么核：{short_detail(item['check'], 90)}")
    if risks:
        blocks.append({"title": "此类单位的典型风险口径", "lines": risks, "insufficient": False})

    must = _str_list(profile, "must_ask")
    if must:
        blocks.append({"title": "面试必问", "lines": [f"- {q}" for q in must[:5]],
                       "insufficient": False})

    pitfalls = _str_list(profile, "pitfalls")
    if pitfalls:
        blocks.append({"title": "常见误读", "lines": [f"- {p}" for p in pitfalls],
                       "insufficient": False})

    calib_lines = []
    for c in ([x for x in (calibration or []) if isinstance(x, dict)]
              if include_calibration else []):
        calib_lines.append(f"- 【{c.get('name') or c.get('code')}】{short_detail(c.get('note', ''), 110)}"
                           + (f"（本轮命中 {c.get('hits', 0)} 条）" if c.get("hits") else ""))
    if calib_lines:
        blocks.append({"title": "维度解读校准", "lines": calib_lines, "insufficient": False})

    channels = [c for c in (profile.get("channels") or []) if isinstance(c, dict)]
    if channels:
        blocks.append({"title": "类型专项核查渠道", "insufficient": False, "lines": [
            "- 已并入下方人工核查清单：" + "、".join(
                str(c.get("name") or c.get("platform") or "") for c in channels[:8]),
            "- 这些渠道无稳定公开端点，工具不代填结论；点开按检索式自查即可"]})

    missing = _str_list(profile, "identity_flags")
    if profile.get("confirm_hint"):
        missing.append(f"类型核验：{short_detail(profile['confirm_hint'], 100)}")
    grade_note = str(profile.get("grade_note") or "")
    return {
        "empty": False,
        "unknown": unknown,
        "headline": headline,
        "code": code,
        "name": str(profile.get("name") or ""),
        "short": str(profile.get("short") or ""),
        "confidence": float(profile.get("confidence") or 0),
        "blocks": blocks,
        "missing": [m for m in missing if m],
        "notes": [grade_note] if grade_note else [],
        "must_ask": must,
        "compare_points": _str_list(profile, "compare_points"),
        "disclaimer": _UNIT_DISCLAIMER,
    }


def unit_matrix_facts(items: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """多单位模式：一表看各家的类型口径，并把跨类差异写成可比性提示。

    对比四家单位时，读者最容易忽略的是"根本不是同一类主体"：
    央企三级子公司和小微企业的加班差别不是用工品质差别，而是业务形态差别。
    """
    rows_src = [i for i in (items or []) if isinstance(i, dict) and i.get("profile")]
    if not rows_src:
        return {"empty": True, "blocks": [], "missing": [], "notes": [], "table": {}}
    rows = []
    for entry in rows_src:
        p = entry.get("profile") or {}
        identities = [str(i.get("label") or "") for i in (p.get("identity_terms") or [])
                      if isinstance(i, dict)]
        rows.append([
            str(entry.get("company") or p.get("subject") or ""),
            str(p.get("short") or p.get("name") or "未判定"),
            f"{float(p.get('confidence') or 0):.2f}",
            str(p.get("branch_form") or "—"),
            "、".join(identities[:2]) or "—",
        ])
    codes = [str((e.get("profile") or {}).get("code") or "unknown") for e in rows_src]
    distinct = list(dict.fromkeys(codes))
    notes: List[str] = []
    if len(distinct) > 1:
        notes.append(
            f"本批涉及 {len(distinct)} 种单位类型（{'、'.join(distinct[:6])}）："
            "不同类型之间分差可能来自业务形态与统计口径，而不是用工品质，排名只作线索。")
    else:
        notes.append("本批单位类型一致，横向分差可直接读作用工差异（仍受样本量限制）。")
    points: List[str] = []
    for entry in rows_src:
        for pt in _str_list(entry.get("profile") or {}, "compare_points")[:2]:
            label = str((entry.get("profile") or {}).get("short") or "")
            line = f"- 【{label}】{pt}"
            if line not in points:
                points.append(line)
    blocks = [{"title": "各家类型口径要点", "lines": points[:8], "insufficient": False}] \
        if points else []
    return {
        "empty": False,
        "headline": f"{len(rows)} 家单位的类型判定与用工身份",
        "table": {"head": ["单位", "类型", "置信", "分支形态", "用工身份"], "rows": rows,
                  "note": "类型由名称/问法信号判定，置信 <0.6 的行按待确认处理"},
        "blocks": blocks,
        "missing": [],
        "notes": notes,
        "disclaimer": _UNIT_DISCLAIMER,
    }

