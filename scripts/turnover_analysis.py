"""人员流动专项分析：离职/淘汰强度、裁员批次时间聚集、仲裁量年度趋势、参保人数缺口。

这里的核心是把「听说他们离职率很高」拆成四类可核验事实：
  1. 流动信号强度：证据里出现了哪些可量化的表述（离职率、几个月走多少、淘汰率）。
  2. 裁员批次聚集：按发布时间与正文月份把裁员信号聚成批次，看是不是连续多轮。
  3. 涉诉量与趋势：命中 labor_arbitration 的证据条数、年份分布，趋势复用
     core.risk_scoring.dimension_trend（不重写算法）。
  4. 参保人数 vs 招聘/宣称规模：国家企业信用信息公示系统的参保人数与岗位数量、
     自述员工数对比，比例异常是「大量外包/派遣/不缴社保」的线索。

反编造：抽不到百分比就不给百分比；没有参保人数或没有招聘规模就不算比例，
只写缺哪个输入。所有基于工商快照的判断都带 verify_needed=true（参保人数有公示滞后）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models import Company, Evidence, POLARITY_NEG
from utils import (
    clean_text, evidence_text, get_logger, load_config, parse_date_loose, safe_float, time_bucket,
)

logger = get_logger("turnover")

TURNOVER_CODES: Tuple[str, ...] = ("malicious_layoff", "management_chaos", "labor_arbitration",
                                   "abuse_oppression", "contract_violation")

# 流动信号关键词 → 强度权重。权重只是排序用的经验值，不参与任何「分数」口径。
_SIGNALS: List[Tuple[str, Tuple[str, ...], float]] = [
    ("显式离职率/流动率", ("离职率", "流动率", "人员流动", "流失率", "turnover"), 1.0),
    ("短时间内大批离开", ("走了一半", "半年走光", "三个月走", "跑光了", "人走空", "裁员一批", "优化一批", "毕业"), 0.9),
    ("高频淘汰/末位", ("末位淘汰", "每月淘汰", "淘汰率", "绩效打C", "强制分布", "不达标就走"), 0.9),
    ("长期挂岗招人", ("一直在招", "常年招聘", "天天在招", "永远在招", "岗位要求低还一直招"), 0.8),
    ("入职即离职/试用期裁", ("试用期裁", "试用期快结束就裁", "干不满三个月", "入职就裁员", "试岗完不要"), 0.9),
    ("招聘冻结/缩编", ("hc冻结", "缩编", "暂停招聘", "砍hc", "组织架构反复调整"), 0.7),
    ("交接与离职流程受阻", ("离职证明拖", "不给离职证明", "交接三个月", "不给办离职"), 0.7),
]

_PCT_RE = re.compile(r"(\d{1,3})\s*[%％]")
_MONTH_IN_TEXT_RE = re.compile(r"(?:^|[^0-9])(\d{1,2})\s*月(?:份)?[^0-9]{0,4}(裁员|优化|裁掉|裁了|辞退|裁撤)")
_YEAR_MONTH_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})?\s*月?")
_HEADCOUNT_RE = re.compile(r"(员工|职工|团队|公司)?[^0-9]{0,6}(\d{2,6})\s*(?:多|余)?\s*(人|名|员工)")
_CASE_COUNT_RE = re.compile(r"(\d{1,4}|几十|上百|数十|百余)\s*(起|件|宗)\s*(劳动仲裁|仲裁|官司|劳动争议)?")
_FUZZY = {"数十": 30.0, "几十": 30.0, "百余": 100.0, "上百": 100.0}


def text_of(item: Evidence) -> str:
    return evidence_text(item, max_length=3000)


def _relevant_items(evidence: Sequence[Evidence]) -> List[Evidence]:
    """取与流动/裁员/涉诉相关的负面证据。"""
    out: List[Evidence] = []
    for item in evidence or []:
        if item is None:
            continue
        if item.polarity != POLARITY_NEG:
            continue
        if any(code in (item.dimensions or []) for code in TURNOVER_CODES):
            out.append(item)
    return out


def turnover_signals(evidence: Sequence[Evidence]) -> Dict[str, Any]:
    """按信号表扫描，返回强度与出处。抽不到任何信号时 level=unknown。"""
    items = _relevant_items(evidence)
    hits: List[Dict[str, Any]] = []
    percentages: List[float] = []
    by_category: Dict[str, int] = {}
    for item in items:
        body = text_of(item)
        for label, keywords, weight in _SIGNALS:
            for keyword in keywords:
                pos = body.lower().find(keyword.lower())
                if pos < 0:
                    continue
                hits.append({"category": label, "keyword": keyword, "evidence_id": item.id,
                             "weight": weight,
                             "context": clean_text(body[max(0, pos - 26):pos + 34], max_length=80),
                             "confidence": round(item.confidence, 2)})
                by_category[label] = by_category.get(label, 0) + 1
                break
        match = _PCT_RE.search(body)
        if match and re.search(r"离职率|流动率|流失率|淘汰率", body):
            value = safe_float(match.group(1))
            if value and 0 < value <= 100:
                percentages.append(value)
    hits.sort(key=lambda h: (-h["weight"], -h["confidence"]))
    unique_categories = sorted(by_category)
    score = 0.0
    seen: set = set()
    for hit in hits:
        key = (hit["category"], hit["evidence_id"])
        if key in seen:
            continue
        seen.add(key)
        score += hit["weight"] * max(0.2, hit["confidence"])
    level = "unknown"
    if not hits:
        level = "unknown"
    elif score >= 6.0 or len(unique_categories) >= 4:
        level = "high"
    elif score >= 3.0 or len(unique_categories) >= 2:
        level = "medium"
    else:
        level = "low"
    return {"level": level, "weighted_signal": round(score, 2),
            "categories": by_category, "hit_count": len(hits),
            "evidence_ids": list(dict.fromkeys(h["evidence_id"] for h in hits)),
            "reported_rates_percent": sorted(set(percentages)),
            "top_hits": hits[:8],
            "insufficient_data": not hits,
            "missing": [] if hits else ["可量化的流动/淘汰描述（证据未给出离职率、淘汰率或批次信息）"]}


def _batch_missing(dated: Dict[str, List[str]], undated: List[str],
                   items: Sequence[Evidence]) -> List[str]:
    """按「有没有带日期的批次」给出确切缺口，不给模糊说法。"""
    if dated:
        return []
    if undated:
        return [f"带发布日期的裁员证据（现有 {len(undated)} 条无日期，无法判断批次时间）"]
    if items:
        return [f"带发布日期的裁员证据（{len(items)} 条相关证据的日期均无法解析）"]
    return ["裁员/缩编信号（证据未出现相关表述）"]


def layoff_batches(evidence: Sequence[Evidence], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把裁员相关证据按时间聚成批次。日期缺失的单列一堆，不参与批次结论。"""
    cfg = config or load_config()
    buckets = ((cfg.get("compare") or {}).get("timeline_buckets")) or ["0-6月", "6-12月", "1-2年", "2-3年", "3年以上"]
    items = [i for i in _relevant_items(evidence)
             if re.search(r"裁员|优化|裁撤|辞退|毕业|缩编|砍hc", text_of(i), re.IGNORECASE)]
    dated: Dict[str, List[str]] = {}
    undated: List[str] = []
    month_mentions: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        stamp = parse_date_loose(item.published_at) if item.published_at else None
        if stamp:
            dated.setdefault(stamp[:7], []).append(item.id)      # 按年月聚批
        else:
            undated.append(item.id)
        body = text_of(item)
        seen_months = set()
        for match in _MONTH_IN_TEXT_RE.finditer(body):
            key = (match.group(1), item.id)
            if key in seen_months:
                continue
            seen_months.add(key)
            month_mentions.setdefault(match.group(1), []).append(
                {"evidence_id": item.id, "context": clean_text(match.group(0), max_length=40)})

    months = sorted(dated)
    batches: List[Dict[str, Any]] = []
    for month in months:
        batches.append({"month": month, "evidence_ids": dated[month], "size": len(dated[month]),
                        "quote_hint": f"{month} 前后出现裁员信号（按发布时间归档）"})
    waves: List[List[str]] = []
    current: List[str] = []
    previous: Optional[int] = None
    for month in months:
        index = int(month[:4]) * 12 + int(month[5:7])
        if previous is not None and index - previous > 3:        # 间隔超过 3 个月视为不同波次
            waves.append(current)
            current = []
        current.append(month)
        previous = index
    if current:
        waves.append(current)

    aged: Dict[str, int] = {}
    for month, ids in dated.items():
        aged[time_bucket(f"{month}-01", buckets)] = aged.get(time_bucket(f"{month}-01", buckets), 0) + len(ids)

    span_months = None
    if len(months) >= 2:
        first = int(months[0][:4]) * 12 + int(months[0][5:7])
        last = int(months[-1][:4]) * 12 + int(months[-1][5:7])
        span_months = last - first
    return {
        "batches": batches,
        "waves": waves,
        "wave_count": len(waves),
        "distinct_months": len(months),
        "span_months": span_months,
        "by_age_bucket": aged,
        "undated_evidence_ids": undated,
        "in_text_month_mentions": {k: v[:3] for k, v in list(month_mentions.items())[:6]},
        "insufficient_data": not dated,
        "missing": _batch_missing(dated, undated, items),
        "note": "批次按证据发布时间归档，只能说明『什么时候有人发帖』，不等于公司真实裁员时点。",
    }


def arbitration_volume(evidence: Sequence[Evidence], config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """涉诉量与年度趋势。趋势直接调用 risk_scoring.dimension_trend。"""
    cfg = config or load_config()
    items = [i for i in _relevant_items(evidence) if "labor_arbitration" in (i.dimensions or [])]
    counts: List[float] = []
    for item in items:
        body = text_of(item)
        for match in _CASE_COUNT_RE.finditer(body):
            raw = match.group(1)
            value = _FUZZY.get(raw)
            if value is None:
                value = safe_float(raw)
            if value and 0 < value <= 2000:
                counts.append(value)
    yearly: Dict[str, int] = {}
    undated = 0
    for item in items:
        stamp = parse_date_loose(item.published_at) if item.published_at else None
        if not stamp:
            undated += 1
            continue
        year = stamp[:4]
        yearly[year] = yearly.get(year, 0) + 1
    trend = "unknown"
    recent_days = int(((cfg.get("scoring") or {}).get("recent_days")) or 180)
    if len([d for d in items if d.published_at]) >= 3:
        from risk_scoring import dimension_trend  # 延迟导入：复用既有趋势算法

        trend = dimension_trend("labor_arbitration", items, recent_days=recent_days)
    return {
        "evidence_count": len(items),
        "evidence_ids": [i.id for i in items],
        "stated_case_counts": sorted(set(counts)),
        "estimated_cases": max(counts) if counts else None,
        "yearly_evidence_counts": dict(sorted(yearly.items())),
        "undated_evidence": undated,
        "trend": trend,
        "insufficient_data": not items,
        "missing": ([] if items else ["涉诉/仲裁证据（该维度无命中）"]) +
                   (["明确的案件数量（证据未写出多少起）"] if not counts else []) +
                   (["带日期的涉诉证据（趋势无法判定）"] if len(yearly) < 2 else []),
        "note": "案件数量来自证据文本自述或条数统计；真实数量应以裁判文书网、执行信息公开网按公司全称核验。",
    }


def headcount_gap(company: Any = None, hiring_scale: Optional[Any] = None,
                  insured_count: Optional[Any] = None, claimed_headcount: Optional[Any] = None,
                  evidence: Optional[Sequence[Evidence]] = None) -> Dict[str, Any]:
    """参保人数 vs 招聘规模/自述人数。缺任一项就不算比例。"""
    spec = Company.parse(company) if company is not None else None
    insured = safe_float(insured_count)
    if insured is None and spec is not None:
        insured = safe_float(spec.social_insured_count)
    hiring = safe_float(hiring_scale)
    claimed = safe_float(claimed_headcount)
    bodies = [text_of(i) for i in (evidence or [])]
    extracted: List[float] = []
    for body in bodies:
        for match in _HEADCOUNT_RE.finditer(body):
            value = safe_float(match.group(2))
            if value and 10 <= value <= 2_000_000:
                extracted.append(value)
    signals = [b for b in bodies if re.search(r"外包|派遣|劳务|第三方签|人力公司签|不缴社保|挂靠", b)]

    notes: List[str] = [
        "参保人数来自国家企业信用信息公示系统的年报数据，存在公示滞后、只含总公司不含分公司、"
        "以及派遣/外包人员不计入等情况，比例异常只是线索，不能直接下结论。",
    ]
    missing: List[str] = []
    ratios: Dict[str, Any] = {}
    findings: List[str] = []
    if insured is None:
        missing.append("gsxt 参保人数（可用 query_company_registry / 国家企业信用信息公示系统获取）")
    elif insured <= 0:
        missing.append("gsxt 参保人数为 0 或未公示，无法计算任何比例")
    if hiring is None:
        missing.append("在招岗位数或招聘规模")
    if claimed is None:
        missing.append("公司自述/宣称员工数")

    if insured and hiring and hiring > 0:
        ratios["insured_per_opening"] = round(insured / hiring, 2)
        if hiring >= max(1.0, insured * 0.5):
            findings.append("在招规模接近或超过参保人数，符合『大量用人但不缴社保』或『以外包/派遣为主』的特征，"
                            "需重点核实社保缴纳主体与合同签署主体是否一致。")
    if insured and claimed and claimed > 0:
        ratio = insured / claimed
        ratios["insured_vs_claimed"] = round(ratio, 3)
        if ratio < 0.5:
            findings.append(f"参保人数约为宣称人数的 {ratio:.0%}，缺口明显；"
                            "常见于外包/派遣、异地主体签约、试用期不缴或按最低基数缴。")
        elif ratio < 0.8:
            findings.append(f"参保人数为宣称人数的 {ratio:.0%}，偏低但可能由分公司/关联主体分担，需逐主体核对。")
    return {
        "insured_count": insured, "hiring_scale": hiring, "claimed_headcount": claimed,
        "headcount_numbers_in_evidence": sorted(set(extracted))[:8],
        "ratios": ratios, "findings": findings,
        "outsourcing_signals": len(signals),
        "verify_needed": True,
        "insufficient_data": not insured or ((not hiring) and (not claimed)),
        "missing": [m.strip() for m in missing],
        "notes": notes,
        "official_channel": "国家企业信用信息公示系统 gsxt.gov.cn（企业年报中的『从业人数』与『参保人数』）",
    }


def analyze(evidence: List[Evidence], company: Any = None, hiring_scale: Optional[Any] = None,
            insured_count: Optional[Any] = None, claimed_headcount: Optional[Any] = None,
            config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """人员流动专项总入口。"""
    cfg = config or load_config()
    items = _relevant_items(evidence or [])
    signals = turnover_signals(evidence or [])
    batches = layoff_batches(evidence or [], config=cfg)
    arbitration = arbitration_volume(evidence or [], config=cfg)
    gap = headcount_gap(company=company, hiring_scale=hiring_scale, insured_count=insured_count,
                        claimed_headcount=claimed_headcount, evidence=evidence or [])

    missing: List[str] = []
    if signals["insufficient_data"]:
        missing.extend(signals.get("missing") or [])
    if batches["insufficient_data"]:
        missing.extend(batches.get("missing") or [])
    if arbitration["insufficient_data"]:
        missing.extend(arbitration.get("missing") or [])
    if gap["insufficient_data"]:
        missing.extend(gap.get("missing") or [])

    return {
        "subject": clean_text((company.display_name if isinstance(company, Company) else
                               (Company.parse(company).display_name if company else "")) or "未指定公司",
                              max_length=80),
        "signals": signals,
        "layoff_batches": batches,
        "arbitration": arbitration,
        "headcount_gap": gap,
        "relevant_evidence_count": len(items),
        "relevant_evidence_ids": [i.id for i in items],
        "insufficient_data": signals["insufficient_data"] and batches["insufficient_data"]
                             and arbitration["insufficient_data"],
        "missing": list(dict.fromkeys(missing)),
        "notes": [
            "流动率不等于离职率：高流动可能是业务扩张招聘、也可能是压榨离职，需与工时/裁员维度交叉看。",
            "本模块不重复打分，恶意裁员与仲裁维度的分数由 core.risk_scoring.evaluate 计算。",
        ],
        "disclaimer": ("流动与批次结论基于公开发帖与用户提供的样本，发帖时间不等于事件发生时间；"
                       "参保人数受公示滞后与用工主体拆分影响，同名或关联公司数据可能被混用，"
                       "所有比例仅供追问与核验，不作为最终定论。"),
    }


__all__ = [
    "analyze", "turnover_signals", "layoff_batches", "arbitration_volume", "headcount_gap",
    "TURNOVER_CODES",
]
