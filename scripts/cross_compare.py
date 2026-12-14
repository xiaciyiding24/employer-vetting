"""横向（多公司）与纵向（时间轴）对比。

分工边界：所有分数、等级、一票否决一律来自 core.risk_scoring.evaluate，
本模块只做「摆在一起看」的动作——矩阵、排名、差距、分组与时间趋势，
不重新打分、不调权重，也不产生任何新的数值口径。

三块能力：
  1. compare_companies：多公司维度×公司矩阵、综合排名、逐维度最优/最差、显著差异维度。
  2. compare_region_industry：按地区/行业分组对比，并给出该地区该行业的普遍风险与取样充分性说明。
  3. timeline：按 compare.timeline_buckets 分桶看证据密度变化，趋势复用
     core.risk_scoring.dimension_trend（日期未知的证据不参与）。

★ 可比性必须被说出来：行业、规模、城市、成立年限不同的公司放在一起排名，
  差异可能来自公司性质而不是用工问题；本模块会把不同字段逐项列出并降低可比性等级。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from models import Company, Evidence, POLARITY_NEG
from risk_scoring import dimension_trend, evaluate
from text_analysis import all_dimension_names, dimension_meta
from utils import (
    clean_text, clamp, get_logger, load_config, percentile, safe_float, time_bucket,
)

logger = get_logger("compare")

SCORE_GAP_SIGNIFICANT = 20.0
TIE_BREAK_WINDOW = 2.0
COMMON_RISK_HIT_RATE = 0.5
MIN_GROUP_COMPANIES = 2

# 排名次级键的说明文字，输出里会原样带上，避免读者以为排序只看总分。
_TIE_KEYS = ["total_score", "negative_dimensions_hit", "weighted_negative_hits",
             "evidence_count", "company_name"]


def _entry(item: Any) -> Tuple[Company, List[Evidence]]:
    """把一条对比项解析成 (Company, [Evidence])。支持 dict / (Company|str, [Evidence]) / Company。"""
    if isinstance(item, Company):
        return item, []
    if isinstance(item, Evidence):
        return Company(name=item.company or ""), [item]
    if isinstance(item, tuple) and len(item) >= 1:
        company = Company.parse(item[0])
        evidence = list(item[1]) if len(item) > 1 and item[1] else []
        return company, evidence
    if isinstance(item, dict):
        company = Company.parse(item.get("company") or item.get("name") or "")
        evidence = list(item.get("evidence") or item.get("items") or [])
        return company, evidence
    return Company(name=str(item or "")), []


def _group_items(items: Optional[Sequence[Any]]) -> List[Tuple[Company, List[Evidence]]]:
    out: List[Tuple[Company, List[Evidence]]] = []
    for raw in items or []:
        company, evidence = _entry(raw)
        if company is None:
            continue
        out.append((company, [e for e in evidence if isinstance(e, Evidence)]))
    return out


def _label(company: Company, used: Dict[str, int]) -> str:
    """公司展示名；同名必须区分开，否则读者会把两家公司当一家。"""
    base = clean_text(company.display_name or "未命名公司", max_length=60) or "未命名公司"
    index = used.get(base, 0) + 1
    used[base] = index
    return base if index == 1 else f"{base}#{index}"


def _dimension_names() -> Dict[str, str]:
    try:
        return all_dimension_names()
    except Exception:                      # 规则库异常时退回代码本身，不让对比整体失败
        return {}


def _score_map(dims: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for dim in dims or []:
        payload = dim.to_dict() if hasattr(dim, "to_dict") else dict(dim or {})
        code = str(payload.get("code") or "")
        if not code:
            continue
        out[code] = payload
    return out


def compare_companies(items: Sequence[Any], config: Optional[Dict[str, Any]] = None,
                      dimensions: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """多公司横向对比矩阵 + 排名 + 显著差异维度 + 可比性说明。"""
    cfg = config or load_config()
    compare_cfg = (cfg or {}).get("compare") or {}
    max_companies = int(compare_cfg.get("max_companies") or 20)
    default_dims = list(compare_cfg.get("default_dimensions") or [])
    names = _dimension_names()

    entries = _group_items(items)
    truncated = len(entries) > max_companies
    if truncated:
        entries = entries[:max(1, max_companies)]

    used: Dict[str, int] = {}
    companies: List[Dict[str, Any]] = []
    for company, evidence in entries:
        result = evaluate(evidence, cfg)
        dims = _score_map(result.get("dimensions") or [])
        negative = [d for d, payload in dims.items()
                    if (dimension_meta(d).get("category") or "negative") == "negative"
                    and (safe_float(payload.get("score")) or 0.0) > 0]
        companies.append({
            "key": _label(company, used),
            "company": company.to_dict(),
            "evidence_count": len(evidence),
            "counted_evidence": result.get("counted_evidence", 0),
            "total_score": round(safe_float(result.get("total_score")) or 0.0, 1),
            "grade": (result.get("grade") or {}).get("grade", "N/A"),
            "grade_label": (result.get("grade") or {}).get("label", ""),
            "has_veto": bool(result.get("has_veto")),
            "veto_items": [{"code": v.get("code"), "dimension": v.get("dimension"),
                            "reason": v.get("reason", ""), "evidence_ids": v.get("evidence_ids") or []}
                           for v in (result.get("veto_items") or [])],
            "negative_hits": len(negative),
            "weighted_negative_hits": round(sum(
                safe_float(dims[d].get("weighted_hits")) or 0.0 for d in negative), 3),
            "dimensions": {code: {
                "score": round(safe_float(payload.get("score")) or 0.0, 1),
                "level": payload.get("level", "none"),
                "hits": int(safe_float(payload.get("hits")) or 0),
                "weighted_hits": round(safe_float(payload.get("weighted_hits")) or 0.0, 3),
                "trend": payload.get("trend", "") or "",
                "evidence_ids": payload.get("evidence_ids") or [],
            } for code, payload in dims.items()},
        })

    codes: List[str] = []
    if dimensions:
        codes = [c for c in dimensions if c]
    else:
        codes = list(default_dims)
    for entry in companies:
        for code, payload in entry["dimensions"].items():
            if code not in codes and (safe_float(payload.get("score")) or 0) > 0:
                codes.append(code)

    matrix: List[Dict[str, Any]] = []
    significant: List[Dict[str, Any]] = []
    for code in codes:
        category = dimension_meta(code).get("category") or "negative"
        cells: Dict[str, Any] = {}
        scored: List[Tuple[str, float]] = []
        for entry in companies:
            payload = entry["dimensions"].get(code) or {}
            score = round(safe_float(payload.get("score")) or 0.0, 1)
            cells[entry["key"]] = {"score": score, "level": payload.get("level", "none"),
                                   "hits": payload.get("hits", 0), "trend": payload.get("trend", ""),
                                   "evidence_ids": payload.get("evidence_ids") or []}
            scored.append((entry["key"], score))
        if not scored:
            continue
        scored.sort(key=lambda kv: -kv[1])
        gap = round(scored[0][1] - scored[-1][1], 1)
        worst_key, best_key = (scored[0][0], scored[-1][0]) if category == "negative" else (scored[-1][0], scored[0][0])
        row = {"code": code, "name": names.get(code, code), "category": category,
               "cells": cells, "gap": gap,
               "worst": {"key": worst_key, "score": dict(scored).get(worst_key, 0.0)},
               "best": {"key": best_key, "score": dict(scored).get(best_key, 0.0)},
               "significant": gap > SCORE_GAP_SIGNIFICANT,
               "note": ("负面维度：分高者更差。" if category == "negative"
                        else "正向维度：分高者更好（如薪资竞争力、成长空间）。")}
        matrix.append(row)
        if row["significant"]:
            significant.append({"code": code, "name": row["name"], "gap": gap,
                                "worst": row["worst"], "best": row["best"],
                                "hint": f"{row['worst']['key']} 在「{row['name']}」上明显更差，"
                                        f"分差 {gap:g}（阈值 {SCORE_GAP_SIGNIFICANT:g}），"
                                        f"这一项应作为主要决策因素。"})

    ranked = sorted(companies, key=lambda e: (
        not e["has_veto"], -e["total_score"], -e["negative_hits"],
        -e["weighted_negative_hits"], -e["evidence_count"], e["key"]))
    for index, entry in enumerate(ranked, start=1):
        entry["rank"] = index
    close_pairs = []
    for left, right in zip(ranked, ranked[1:]):
        if abs(left["total_score"] - right["total_score"]) <= TIE_BREAK_WINDOW:
            close_pairs.append({
                "pair": [left["key"], right["key"]],
                "score_diff": round(abs(left["total_score"] - right["total_score"]), 1),
                "decided_by": ("一票否决" if left["has_veto"] != right["has_veto"]
                               else "命中负面维度数" if left["negative_hits"] != right["negative_hits"]
                               else "加权命中强度" if left["weighted_negative_hits"] != right["weighted_negative_hits"]
                               else "证据条数" if left["evidence_count"] != right["evidence_count"]
                               else "名称字典序（说明前几项都相同，排名实质无差异）"),
                "note": "综合分差在 %.1f 分以内，名次先后不能当作实质差异解读。" % TIE_BREAK_WINDOW,
            })

    comparability = assess_comparability([c["company"] for c in companies])
    scores = [e["total_score"] for e in companies]
    spread = {"min": round(min(scores), 1), "max": round(max(scores), 1),
              "median": round(percentile(scores, 0.5) or 0.0, 1),
              "mean": round(sum(scores) / len(scores), 1)} if scores else {}

    missing: List[str] = []
    if not companies:
        missing.append("对比公司（未传入任何公司条目）")
    empty_evidence = [c["key"] for c in companies if c["evidence_count"] == 0]
    if empty_evidence:
        missing.append(f"以下公司无证据，分数为 0 只是『没有数据』而不是『没问题』：" + "、".join(empty_evidence))
    if len(companies) < MIN_GROUP_COMPANIES:
        missing.append("至少 2 家公司才能做横向对比")

    return {
        "mode": "companies",
        "companies": ranked,
        "matrix": matrix,
        "ranking": [{"rank": e["rank"], "key": e["key"], "total_score": e["total_score"],
                     "grade": e["grade"], "has_veto": e["has_veto"],
                     "evidence_count": e["evidence_count"]} for e in ranked],
        "tie_break_keys": _TIE_KEYS,
        "close_pairs": close_pairs,
        "significant_dimensions": significant,
        "comparability": comparability,
        "score_spread": spread,
        "dimensions_shown": codes,
        "company_count": len(companies),
        "truncated": truncated,
        "insufficient_data": len(companies) < MIN_GROUP_COMPANIES,
        "missing": missing,
        "notes": [
            "分数、等级与否决全部来自 core.risk_scoring.evaluate，本模块未重新计算。",
            "样本条数少的公司分数天然偏低（曲线按证据量收敛），排名靠前不一定更安全。",
        ],
        "disclaimer": ("对比仅在同一评分口径下有意义：行业、规模、城市、成立年限不同的公司，"
                       "分差可能来自业务性质而非用工品质；同名或关联主体可能被拆成多条或误并为一条，"
                       "排名不构成录用建议，请结合可比性说明与各自证据条数判断。"),
    }


def assess_comparability(company_payloads: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """逐项检查行业/城市/规模/性质/单位类型差异，并给出可比性等级。"""
    fields = {"industry": "行业", "city": "城市", "scale": "规模", "nature": "所有制/性质",
              "unit_type": "单位类型"}
    diffs: List[Dict[str, Any]] = []
    for field, label in fields.items():
        values = [str(c.get(field) or "").strip() for c in company_payloads or []]
        filled = [v for v in values if v]
        distinct = sorted(set(filled))
        diffs.append({"field": field, "label": label, "values": values,
                      "distinct": distinct, "filled": len(filled),
                      "missing_values": len(values) - len(filled),
                      "same": len(distinct) <= 1})
    differing = [d["label"] for d in diffs if len(d["distinct"]) > 1]
    unknown = [d["label"] for d in diffs if d["missing_values"] > 0]
    if not company_payloads:
        level = "unknown"
    elif differing:
        level = "low" if len(differing) >= 3 else ("medium" if len(differing) >= 2 else "fair")
    else:
        level = "high" if not unknown else "unknown"
    return {"level": level, "differing_fields": differing, "unfilled_fields": unknown, "detail": diffs,
            "note": ("差异字段：" + "、".join(differing) + "。这些字段不同会削弱可比性，"
                     "跨行业/跨规模/跨单位类型的对比只能看同一维度内的相对位置，"
                     "不能把分差直接当作用工品质差异。")
                    if differing else "行业/城市/规模/性质/单位类型一致或未知，可比性按同口径处理。",
            "threshold_hint": "差异字段越多，排名越只能当参考。"}


def _group_payload(raw_groups: Any) -> List[Tuple[str, List[Any]]]:
    """把 dict 或 list 形式的分组统一成 [(标签, 条目列表)]。"""
    if isinstance(raw_groups, dict):
        return [(str(key), list(value or [])) for key, value in raw_groups.items()]
    out: List[Tuple[str, List[Any]]] = []
    for entry in raw_groups or []:
        if isinstance(entry, dict):
            label = str(entry.get("group") or entry.get("region") or entry.get("label")
                        or entry.get("city") or entry.get("industry") or "未命名分组")
            out.append((label, list(entry.get("items") or entry.get("companies") or [])))
        elif isinstance(entry, (list, tuple)) and entry:
            out.append((str(entry[0]), list(entry[1:]) if len(entry) > 1 else []))
    return out


def compare_region_industry(company_groups: Any, city: str = "", industry: str = "",
                            config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """地区/行业分组对比：组内排名 + 组间普遍风险 + 取样充分性声明。"""
    cfg = config or load_config()
    names = _dimension_names()
    groups: List[Dict[str, Any]] = []
    for label, raw_items in _group_payload(company_groups) or []:
        comparison = compare_companies(raw_items, cfg)
        companies = comparison.get("companies") or []
        evidence_total = sum(c["evidence_count"] for c in companies)
        per_dimension: Dict[str, Dict[str, Any]] = {}
        for row in comparison.get("matrix") or []:
            if row["category"] != "negative":
                continue
            hit_keys = [key for key, cell in row["cells"].items() if cell["score"] > 0]
            per_dimension[row["code"]] = {
                "code": row["code"], "name": row["name"],
                "hit_companies": hit_keys, "hit_count": len(hit_keys),
                "hit_rate": round(len(hit_keys) / len(companies), 3) if companies else 0.0,
                "avg_score": round(sum(cell["score"] for cell in row["cells"].values())
                                   / len(companies), 1) if companies else 0.0,
                "max_score": round(max((cell["score"] for cell in row["cells"].values()), default=0.0), 1),
            }
        common = [d for d in per_dimension.values()
                  if d["hit_rate"] >= COMMON_RISK_HIT_RATE and d["hit_count"] >= MIN_GROUP_COMPANIES]
        common.sort(key=lambda d: (-d["hit_rate"], -d["avg_score"]))
        groups.append({
            "group": label,
            "scope": {"city": city, "industry": industry},
            "company_count": len(companies),
            "evidence_total": evidence_total,
            "avg_total_score": comparison["score_spread"].get("mean", 0.0),
            "median_total_score": comparison["score_spread"].get("median", 0.0),
            "worst_company": (comparison.get("ranking") or [{}])[0].get("key", ""),
            "best_company": (comparison.get("ranking") or [{}])[-1].get("key", "") if companies else "",
            "ranking": comparison.get("ranking") or [],
            "matrix": comparison.get("matrix") or [],
            "significant_dimensions": comparison.get("significant_dimensions") or [],
            "comparability": comparison.get("comparability") or {},
            "common_risks": common,
            "insufficient_data": comparison.get("insufficient_data", True),
            "missing": comparison.get("missing") or [],
        })

    region_summary: List[Dict[str, Any]] = []
    pooled: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        for dimension in group["matrix"]:
            if dimension["category"] != "negative":
                continue
            entry = pooled.setdefault(dimension["code"], {"code": dimension["code"],
                                                          "name": dimension["name"],
                                                          "groups": [], "hits": 0, "companies": 0})
            entry["groups"].append(group["group"])
            entry["hits"] += sum(1 for cell in dimension["cells"].values() if cell["score"] > 0)
            entry["companies"] += len(dimension["cells"])
    for entry in pooled.values():
        entry["hit_rate"] = round(entry["hits"] / entry["companies"], 3) if entry["companies"] else 0.0
        entry["group_count"] = len(set(entry["groups"]))
        entry.pop("groups", None)
    region_summary = sorted([e for e in pooled.values() if e["hits"] > 0],
                            key=lambda e: (-e["hit_rate"], -e["group_count"]))

    total_companies = sum(g["company_count"] for g in groups)
    total_evidence = sum(g["evidence_total"] for g in groups)
    sufficiency = {
        "group_count": len(groups),
        "company_total": total_companies,
        "evidence_total": total_evidence,
        "companies_per_group": [g["company_count"] for g in groups],
        "usable": len(groups) >= 2 and total_companies >= 2 * MIN_GROUP_COMPANIES
                  and total_evidence >= MIN_GROUP_COMPANIES * 2,
        "statement": (
            f"本次分组覆盖 {len(groups)} 个分组、{total_companies} 家公司、{total_evidence} 条证据。"
            + ("每组公司数较少，组间差异只能作为线索，不能推断为『该地区/行业普遍如此』。"
               if total_companies < 6 or any(g["company_count"] < MIN_GROUP_COMPANIES for g in groups)
               else "样本量可支持组间相对排序，但仍不等同于对整个地区/行业的统计结论。")),
        "scope_note": (f"标注口径：city={city or '未指定'}，industry={industry or '未指定'}。"
                       "范围标签来自调用方输入，本模块不会自动扩展取样。"),
    }
    missing: List[str] = []
    if len(groups) < 2:
        missing.append("至少 2 个分组才能做地区/行业对比")
    for group in groups:
        if group["insufficient_data"]:
            missing.append(f"分组「{group['group']}」：公司数或证据不足")

    return {
        "mode": "region_industry",
        "scope": {"city": city, "industry": industry},
        "groups": groups,
        "regional_common_risks": region_summary,
        "sufficiency": sufficiency,
        "insufficient_data": not sufficiency["usable"],
        "missing": missing,
        "notes": [
            "普遍风险按『该维度在组内有多少比例的公司得分 >0』统计，命中率高说明问题集中，"
            "但受各家公司证据条数影响，证据多的公司更容易命中。",
            "组间平均分只用于排序提示，不代表统计显著性。",
        ],
        "disclaimer": ("分组结论受取样偏差支配：能被搜到评论的公司往往已经是舆论活跃公司；"
                       "同城同行业的判定也依赖调用方给出的标签是否准确。"
                       "普遍风险描述的是『本批样本内的共性』，不能外推为地区或行业整体评价。"),
    }


def timeline(items: Any, buckets: Optional[Sequence[str]] = None,
             config: Optional[Dict[str, Any]] = None,
             dimensions: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """纵向对比：按发布时间分桶看每个维度的证据密度变化。"""
    cfg = config or load_config()
    bucket_labels = list(buckets or ((cfg.get("compare") or {}).get("timeline_buckets")
                                     or ["0-6月", "6-12月", "1-2年", "2-3年", "3年以上"]))
    names = _dimension_names()
    flat = [i for i in (items or []) if isinstance(i, Evidence)]
    if flat and len(flat) == len(items or []):
        entries = [(Company(name=flat[0].company or ""), flat)]      # 直接喂 Evidence 列表时视为同一主体
    else:
        entries = _group_items(items)

    def _pool(evidence: Sequence[Evidence]) -> Dict[str, Any]:
        """把一批证据按发布时间桶统计每个维度的命中数与加权密度。"""
        dated: Dict[str, List[Evidence]] = {label: [] for label in bucket_labels}
        undated: List[Evidence] = []
        for item in evidence:
            label = time_bucket(item.published_at, bucket_labels)
            if label == "未知时间":
                undated.append(item)
                continue
            dated.setdefault(label, []).append(item)
        counts: Dict[str, Dict[str, int]] = {}
        weighted: Dict[str, Dict[str, float]] = {}
        for label, picked in dated.items():
            row: Dict[str, int] = {}
            weight_row: Dict[str, float] = {}
            for item in picked:
                for code in item.dimensions or []:
                    row[code] = row.get(code, 0) + 1
                    weight_row[code] = round(weight_row.get(code, 0.0)
                                             + clamp(float(item.confidence or 0.0), 0.0, 1.0), 3)
            counts[label] = row
            weighted[label] = weight_row
        codes = list(dimensions) if dimensions else sorted({c for row in counts.values() for c in row})
        recent_days = int(((cfg.get("scoring") or {}).get("recent_days")) or 180)
        per_dimension: List[Dict[str, Any]] = []
        for code in codes:
            series = {label: counts[label].get(code, 0) for label in bucket_labels}
            weight_series = {label: weighted[label].get(code, 0.0) for label in bucket_labels}
            dated_for_code = [e for e in evidence if code in (e.dimensions or []) and e.published_at]
            trend = dimension_trend(code, list(evidence), recent_days=recent_days) if dated_for_code else "unknown"
            total_hits = sum(series.values())
            per_dimension.append({
                "code": code, "name": names.get(code, code),
                "series": series, "weighted_series": weight_series,
                "total_hits": total_hits,
                "trend": trend if total_hits else "unknown",
                "conclusion": _trend_text(trend if total_hits else "unknown", series,
                                          bucket_labels, names.get(code, code)),
                "participating_evidence": len(dated_for_code),
                "excluded_undated": sum(1 for e in evidence
                                        if code in (e.dimensions or []) and not e.published_at),
            })
        return {"buckets": {label: len(dated.get(label, [])) for label in bucket_labels},
                "per_dimension": per_dimension,
                "undated_evidence": len(undated),
                "undated_evidence_ids": [i.id for i in undated]}

    scoped = [_pool(evidence) for _, evidence in entries]
    combined = _pool([e for _, evidence in entries for e in evidence])
    per_company = []
    for (company, evidence), result in zip(entries, scoped):
        per_company.append({"key": company.display_name or "未命名公司", "evidence_count": len(evidence),
                            "buckets": result["buckets"], "per_dimension": result["per_dimension"],
                            "undated_evidence": result["undated_evidence"]})

    worsening = [d for d in combined["per_dimension"] if d["trend"] == "worsening"]
    improving = [d for d in combined["per_dimension"] if d["trend"] == "improving"]
    missing: List[str] = []
    if combined["undated_evidence"]:
        missing.append(f"{combined['undated_evidence']} 条证据无发布时间，不参与趋势判定")
    if not combined["per_dimension"]:
        missing.append("带维度标注且带日期的证据（现有证据无法定位时间）")

    return {
        "mode": "timeline",
        "buckets": bucket_labels,
        "combined": combined,
        "per_company": per_company,
        "worsening_dimensions": [{"code": d["code"], "name": d["name"], "series": d["series"]}
                                 for d in worsening],
        "improving_dimensions": [{"code": d["code"], "name": d["name"], "series": d["series"]}
                                 for d in improving],
        "insufficient_data": not combined["per_dimension"] or combined["undated_evidence"]
                             >= max(1, sum(combined["buckets"].values())),
        "missing": missing,
        "notes": [
            "分桶依据是证据的发布时间（published_at），不是事件发生时间；发帖时间可能滞后于事件。",
            "日期未知的证据只列出条数，不参与任何趋势判断，避免用未知时间污染曲线。",
            "趋势口径复用 core.risk_scoring.dimension_trend：近 180 天与更早时段的加权密度比较。",
        ],
        "disclaimer": ("证据密度上升也可能只是媒体曝光增加或平台改版导致的可见度变化，"
                       "不必然代表用工问题恶化；样本较少的维度趋势为 unknown 或 insufficient_history，"
                       "不应读作好转或恶化。"),
    }


_TREND_LABELS = {
    "worsening": "该维度近期证据密度上升，呈恶化趋势。",
    "improving": "该维度近期证据密度下降，呈改善趋势（也可能是关注度下降）。",
    "stable": "该维度各时间桶密度接近，保持平稳。",
    "unknown": "样本或日期不足，无法判定趋势。",
    "insufficient_history": "只有近期数据，缺少历史对照，无法判定趋势。",
}


def _trend_text(trend: str, series: Dict[str, int], bucket_labels: Sequence[str], name: str) -> str:
    """把趋势码翻译成一句带出处的描述，不编造幅度。"""
    hits = [int(series.get(label, 0)) for label in bucket_labels]
    base = _TREND_LABELS.get(trend, "未定义趋势，需复核。")
    if not any(hits):
        return f"「{name}」在各时间桶内均无命中。" + base
    return f"「{name}」分桶命中 " + "、".join(
        f"{label} {series.get(label, 0)} 条" for label in bucket_labels) + "。" + base


__all__ = [
    "compare_companies", "compare_region_industry", "timeline", "assess_comparability",
    "SCORE_GAP_SIGNIFICANT", "TIE_BREAK_WINDOW", "COMMON_RISK_HIT_RATE",
]
