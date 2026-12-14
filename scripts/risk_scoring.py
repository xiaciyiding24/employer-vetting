"""风险评分：把证据集合折算成维度分、综合分、等级与一票否决项。

曲线用 100*(1-exp(-k*加权命中))：单条强证据不会顶格，证据越多边际递减。
证据不足的维度分数记 0 且标 insufficient_data —— 这是"未检出"而不是"没问题"，
报告层必须把这句话显示出来。
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

from models import (
    DimensionScore, Evidence, POLARITY_NEG, POLARITY_POS, SOURCE_AUTHORITATIVE,
)
from text_analysis import dimension_meta, get_rules
from utils import age_days, clamp, get_logger, load_taxonomy

logger = get_logger("scoring")

_LEVELS = [
    (0.0, "none"), (10.0, "minimal"), (25.0, "low"),
    (40.0, "moderate"), (60.0, "elevated"), (80.0, "severe"),
]

_MIN_CONFIDENCE_DEFAULT = 0.30


def _level_for(score: float, category: str) -> str:
    if category == "positive":
        return "strength" if score >= 25 else "minimal"
    level = "none"
    for threshold, name in _LEVELS:
        if score >= threshold:
            level = name
    return level


def _group(evidence: List[Evidence], min_confidence: float) -> Dict[str, List[Evidence]]:
    buckets: Dict[str, List[Evidence]] = {}
    for item in evidence:
        if item.confidence < min_confidence and item.source_type != SOURCE_AUTHORITATIVE:
            continue
        for code in (item.dimensions or []):
            meta = dimension_meta(code)
            if not meta:
                continue
            # 只把极性匹配的证据计入该维度，避免一条含"不加班"的中立句被算进 996 维度
            if meta["category"] == "negative" and item.polarity != POLARITY_NEG:
                continue
            if meta["category"] == "positive" and item.polarity != POLARITY_POS:
                continue
            buckets.setdefault(code, []).append(item)
    return buckets


def _weighted_hits(items: List[Evidence]) -> float:
    """Σ(置信度 × 可信度)，再对同源重复衰减：同一 dedup_key 的第二条起权重减半。"""
    seen: Dict[str, int] = {}
    total = 0.0
    for item in items:
        conf = clamp(item.confidence, 0.0, 1.0)
        cred = clamp(item.credibility if item.credibility else conf, 0.0, 1.0)
        key = item.dedup_key
        seen[key] = seen.get(key, 0) + 1
        decay = 1.0 if seen[key] == 1 else 0.5 ** (seen[key] - 1)
        total += conf * cred * decay
    return total


def score_dimension(code: str, items: List[Evidence], k: float = 0.55) -> DimensionScore:
    meta = dimension_meta(code) or {"code": code, "name": code, "category": "negative"}
    weighted = _weighted_hits(items) if items else 0.0
    score = 100.0 * (1.0 - math.exp(-k * weighted)) if weighted > 0 else 0.0
    quotes: List[str] = []
    ids: List[str] = []
    legal: List[str] = []
    ranked = sorted(items, key=lambda e: -(e.confidence * (e.credibility or e.confidence)))
    for item in ranked:
        ids.append(item.id)
        if item.quote and len(quotes) < 3 and item.quote not in quotes:
            quotes.append(item.quote)
        legal.extend(item.legal_basis or [])
    legal = list(dict.fromkeys(legal or (meta.get("legal_basis") or [])))
    return DimensionScore(
        code=code,
        name=meta.get("name", code),
        short=meta.get("short", code),
        category=meta.get("category", "negative"),
        score=round(score, 1),
        level=_level_for(score, meta.get("category", "negative")),
        hits=len(items),
        weighted_hits=round(weighted, 3),
        evidence_ids=ids,
        legal_basis=legal,
        insufficient_data=not items,
        top_quotes=quotes,
    )


def score_all(evidence: List[Evidence], config: Optional[Dict[str, Any]] = None,
              only_negative: bool = False) -> List[DimensionScore]:
    cfg = (config or {}).get("scoring") or {}
    k = float(cfg.get("k") or get_rules().get("grading", {}).get("dimension_score_curve", {}).get("k", 0.55))
    min_conf = float(cfg.get("min_confidence_to_count") or _MIN_CONFIDENCE_DEFAULT)
    rules = get_rules()
    buckets = _group(list(evidence or []), min_conf)

    scores: List[DimensionScore] = []
    for dim in rules["dimensions"]:
        if only_negative and dim["category"] != "negative":
            continue
        scores.append(score_dimension(dim["code"], buckets.get(dim["code"], []), k=k))
    # 规则库外的自定义维度也要计入，否则会静默丢失
    for code in buckets:
        if code not in {s.code for s in scores}:
            scores.append(score_dimension(code, buckets[code], k=k))
    return scores


# ---------------------------------------------------------------------------
# 综合分与等级
# ---------------------------------------------------------------------------

def total_score(dimensions: List[DimensionScore], config: Optional[Dict[str, Any]] = None) -> float:
    cfg = (config or {}).get("scoring") or {}
    curve = get_rules().get("grading", {}).get("dimension_weights_in_total", {})
    crit_mult = float(curve.get("critical_multiplier", 1.2))
    max_counted = int(curve.get("max_dimensions_counted", 12))

    negative = [d for d in dimensions if d.category == "negative" and d.score > 0]
    if not negative:
        return 0.0
    negative.sort(key=lambda d: -d.score)
    counted = negative[:max_counted]

    weighted_sum = 0.0
    weight_total = 0.0
    for item in counted:
        meta = dimension_meta(item.code)
        weight = float(meta.get("weight") or 1.0)
        if meta.get("severity") == "critical":
            weight *= crit_mult
        weighted_sum += item.score * weight
        weight_total += weight
    if weight_total <= 0:
        return 0.0
    base = weighted_sum / weight_total

    # 广度加成：命中维度越多越可能是系统性问题，而不是个别差评
    breadth = min(1.0, len(counted) / 6.0)
    cfg_k = float(cfg.get("critical_multiplier") or crit_mult)
    critical_present = any(dimension_meta(d.code).get("severity") == "critical" for d in counted)
    adjusted = base * (0.72 + 0.28 * breadth)
    if critical_present:
        adjusted *= min(1.15, cfg_k)
    return round(clamp(adjusted, 0.0, 100.0), 1)


def grade_for(score: float, has_veto: bool = False) -> Dict[str, Any]:
    grading = get_rules().get("grading") or {}
    bands = grading.get("bands") or []
    if has_veto:
        forced = str(grading.get("veto_forces_grade") or "E")
        for band in bands:
            if band.get("grade") == forced:
                return dict(band)
        if bands:
            return dict(bands[-1])
    for band in bands:
        if score <= float(band.get("max", 100)):
            return dict(band)
    return bands[-1] if bands else {"grade": "N/A", "label": "数据不足", "color": "grey", "advice": ""}


# ---------------------------------------------------------------------------
# 一票否决
# ---------------------------------------------------------------------------

def detect_vetoes(evidence: List[Evidence], config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """按 veto_rules 匹配。trigger 命中的证据必须是负面极性，否则"没有欠薪黑名单"会误触发。"""
    rules = get_rules().get("veto_rules") or []
    found: List[Dict[str, Any]] = []
    for rule in rules:
        triggers = [t for t in (rule.get("trigger") or []) if t]
        matched: List[Evidence] = []
        for item in evidence or []:
            if item.polarity != POLARITY_NEG:
                continue
            haystack = f"{item.title}\n{item.content}\n{item.quote}"
            if any(t.lower() in haystack.lower() for t in triggers):
                matched.append(item)
        if not matched:
            continue
        min_needed = int(rule.get("min_evidence") or 1)
        if len(matched) < min_needed:
            continue
        found.append({
            "code": rule.get("code", ""),
            "dimension": rule.get("dimension", ""),
            "reason": rule.get("reason", ""),
            "matched_triggers": sorted({t for t in triggers
                                        if any(t.lower() in f'{m.title}\n{m.content}\n{m.quote}'.lower() for m in matched)}),
            "evidence_ids": [m.id for m in matched],
            "sources": sorted({m.platform or m.source_type for m in matched}),
            "severity": "veto",
        })

    # 规则库外：维度自身 veto=True 且分数极高，也按否决处理
    for dim in get_rules()["dimensions"]:
        if not dim.get("veto") or dim["category"] != "negative":
            continue
        if any(f.get("dimension") == dim["code"] for f in found):
            continue
        strong = [e for e in (evidence or []) if e.polarity == POLARITY_NEG
                  and dim["code"] in (e.dimensions or []) and e.confidence >= 0.85]
        if len(strong) >= 2:
            found.append({
                "code": f"veto_dimension_{dim['code']}",
                "dimension": dim["code"],
                "reason": f"「{dim['name']}」维度出现多条高置信度证据，该维度被规则库标记为一票否决。",
                "matched_triggers": [e.meta.get("matched_terms", {}).get(dim["code"], "") for e in strong],
                "evidence_ids": [e.id for e in strong],
                "sources": sorted({e.platform or e.source_type for e in strong}),
                "severity": "veto",
            })
    return found


# ---------------------------------------------------------------------------
# 趋势（纵向）
# ---------------------------------------------------------------------------

def dimension_trend(code: str, evidence: List[Evidence], recent_days: int = 180) -> str:
    """按发布时间把证据分成近期/远期，比较密度得出恶化/改善/稳定。日期未知的不参与。"""
    dated = [(age_days(e.published_at), e) for e in evidence or []]
    dated = [(age, e) for age, e in dated if age is not None and code in (e.dimensions or [])]
    if len(dated) < 3:
        return "unknown"
    recent = [e for age, e in dated if age <= recent_days]
    older = [e for age, e in dated if age > recent_days]
    if not older:
        return "insufficient_history"
    r_score = _weighted_hits(recent) / max(1, 1)
    o_score = _weighted_hits(older) / max(1, len(dated) - len(recent)) * len(recent) if recent else 0.0
    recent_density = _weighted_hits(recent) / max(1, len(recent))
    older_density = _weighted_hits(older) / max(1, len(older))
    if recent_density > older_density * 1.3 and r_score > 0:
        return "worsening"
    if recent_density < older_density * 0.7:
        return "improving"
    return "stable"


# ---------------------------------------------------------------------------
# 一站式
# ---------------------------------------------------------------------------

def apply_unit_calibration(dimensions: List[DimensionScore],
                           unit_type: str = "") -> List[Dict[str, Any]]:
    """把单位类型的解读口径挂到各维度上。**只挂说明，不动任何分数。**

    为什么需要：同一句"没有劳动争议记录"在机关/事业单位是口径不覆盖
    （人事争议不进劳动争议裁判文书），在市场公司是另一回事。分数公式对
    所有单位一视同仁，含义必须由这一层补上，否则报告会拿"零仲裁"表扬机关。
    """
    if not unit_type:
        return []
    import unit_types
    calibration: List[Dict[str, Any]] = []
    for item in dimensions:
        rare = unit_types.is_rare_dimension(unit_type, item.code)
        note = unit_types.dimension_note(unit_type, item.code)
        if rare and not note:
            note = ("此类单位很少在该维度留下公开证据（统计口径不覆盖），"
                    "命中 0 条不代表这一项干净")
        if not note:
            continue
        item.unit_note = note
        calibration.append({"code": item.code, "name": item.name, "short": item.short,
                            "note": note, "rare": rare, "hits": item.hits})
    return calibration


def evaluate(evidence: List[Evidence], config: Optional[Dict[str, Any]] = None,
             include_positive: bool = True,
             unit_type: str = "") -> Dict[str, Any]:
    """返回 dimensions / total_score / grade / veto_items，供 report 组装。"""
    dims = score_all(evidence, config, only_negative=not include_positive)
    vetoes = detect_vetoes(evidence, config)
    score = total_score(dims, config)
    band = grade_for(score, has_veto=bool(vetoes))
    negative = [d for d in dims if d.category == "negative"]
    recent_days = int(((config or {}).get("scoring") or {}).get("recent_days") or 180)
    for item in negative:
        item.trend = dimension_trend(item.code, evidence, recent_days=recent_days)
    return {
        "dimensions": dims,
        "negative_dimensions": negative,
        "positive_dimensions": [d for d in dims if d.category == "positive"],
        "total_score": score,
        "grade": band,
        "veto_items": vetoes,
        "has_veto": bool(vetoes),
        "unit_type": unit_type,
        "unit_calibration": apply_unit_calibration(dims, unit_type),
        "counted_evidence": len([e for e in (evidence or []) if e.confidence >= _MIN_CONFIDENCE_DEFAULT]),
    }


def rank_dimensions(dims: Iterable[DimensionScore], category: str = "negative",
                    limit: int = 0) -> List[DimensionScore]:
    items = [d for d in dims if d.category == category and d.score > 0]
    items.sort(key=lambda d: -d.score)
    return items[:limit] if limit else items
