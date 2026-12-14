"""编排层：一句话请求 → 范围解析 → 三层采集 → 评分与专项 → 报告 → 四路交付。

这里的纪律只有一条：**本层不产生任何新事实**。
- 分数只来自 core.risk_scoring.evaluate；
- 事实只来自 analysis/ 的纯函数与 sources/dispatcher 的证据；
- 采集没成功就写 blocked/partial 原文，不写"未发现问题"。

多单位模式下综合分取"本批最差口径"而不是证据池平均：
把四家公司的证据混在一个池子里打一个分，会让人以为这批公司整体安全，
而实际上只要有一家命中否决项，对用户来说就是真实的坑。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from analysis import (
    analyze_overtime, analyze_recruitment, analyze_reviews, analyze_salary,
    analyze_turnover, compare_companies, compare_region_industry, detect_all, timeline,
)
from models import (
    Company, DimensionScore, Evidence, VettingReport, dedup_evidence,
)
from risk_scoring import evaluate, grade_for, total_score
import unit_types as ut
from text_analysis import dimension_meta
from utils import clean_text, company_match_key, get_logger, load_config
from output import deliver, generate_interview_questions
from formatting import coverage_gaps
from dispatcher import collect_evidence

from scope import (
    MODE_COMPARE, MODE_REGION, MODE_SINGLE, Scope, parse as parse_scope,
    requires_comparison,
)

logger = get_logger("workflow.pipeline")

DEFAULT_LAYERS: tuple = ("mcp", "fetch", "manual")


def _cfg(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return config if config is not None else (load_config() or {})


def _company_of(spec: Any, city: str = "", industry: str = "",
                profiles: Optional[Dict[str, Dict[str, Any]]] = None) -> Company:
    """把字符串/dict/Company 归一成 Company，并用 profiles 补齐工商侧已知字段。"""
    company = Company.parse(spec)
    profile = (profiles or {}).get(company.display_name or company.name) or {}
    for field in ("legal_name", "city", "province", "industry", "scale", "nature",
                  "founded", "registered_capital", "business_status",
                  "official_registry_url", "notes"):
        if not getattr(company, field, "") and profile.get(field):
            setattr(company, field, profile[field])
    if not company.city and city:
        company.city = city
    if not company.industry and industry:
        company.industry = industry
    if profile.get("social_insured_count") is not None and company.social_insured_count is None:
        try:
            company.social_insured_count = int(profile["social_insured_count"])
        except (TypeError, ValueError):
            pass
    if profile.get("aliases"):
        for alias in profile["aliases"]:
            if alias and alias not in company.aliases:
                company.aliases.append(alias)
    return company


def _unit_inputs(base: Dict[str, Any], company: Company,
                 profiles: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """公司级输入覆盖全局输入：对比模式下四家公司各有各的 offer/JD 要核。"""
    merged = dict(base or {})
    profile = (profiles or {}).get(company.display_name or company.name) or {}
    for key in ("offer", "benchmark_samples", "position", "years", "jd", "hr_messages",
                "insured_count", "claimed_headcount", "hiring_scale", "pay_base",
                "workday_hours", "rest_day_days", "statutory_holidays", "months",
                "review_focus", "pasted_texts", "urls", "question"):
        if profile.get(key) is not None:
            merged[key] = profile[key]
    return merged


def _route_pasted(texts: Sequence[str], names: Sequence[str]) -> Dict[str, List[str]]:
    """把用户粘贴的长文本按公司名分派。

    多单位模式下用户经常一次粘一大段（里面同时讲了两三家）。分派不出来时
    宁可整段只归给第一家并在 notes 里说明，也不要每家都算一遍——那会让
    同一条抱怨被三家重复计分。
    匹配先用全名，再用宽松键（去掉"有限公司/集团"等后缀）兜住简称——
    用户粘"邵逸夫医院"时，名单里是"杭州邵逸夫医院"，全名匹配不上会错归给第一家。
    最后再用"去掉城市前缀"的短名兜一次，但要满足两个条件才算命中：
    短名至少 2 个字，且只匹配上一家——多家都含"人民医院"时不能乱归，
    这种歧义文本进 _ambiguous 桶，由调用方转成 warning 提示用户补全名。
    """
    buckets: Dict[str, List[str]] = {n: [] for n in names if n}
    unassigned: List[str] = []
    for text in texts or []:
        body = text or ""
        hit = next((n for n in names if n and n in body), "")
        if not hit:
            hit = next((n for n in names
                        if n and company_match_key(n) and company_match_key(n) in body), "")
        if not hit:
            candidates = [n for n in names if n and len(n) >= 4
                          and len(n) - len(n.lstrip("0123456789")) == 0
                          and len(_strip_city_prefix(n)) >= 2
                          and _strip_city_prefix(n) in body]
            if len(candidates) == 1:
                hit = candidates[0]
            elif len(candidates) > 1:
                # 短名同时命中多家（"人民医院"对宁波/杭州两家都成立）——
                # 这种文本归给谁都不对，连"归第一家"的兜底都不能用，
                # 否则同一条抱怨会被静默算到不相干的单位头上。
                buckets.setdefault("_ambiguous", []).append(body)
                continue
        if hit:
            buckets[hit].append(body)
        else:
            unassigned.append(body)
    if unassigned and names:
        buckets.setdefault(names[0], []).extend(unassigned)
    elif unassigned:
        buckets["_unassigned"] = unassigned
    return buckets


def _strip_city_prefix(name: str) -> str:
    """去掉开头的城市/省份前缀，返回剩余部分。没有前缀时返回原名。"""
    for token in ("省", "市", "区", "县"):
        idx = name.find(token)
        if 0 < idx < len(name) - 1:
            return name[idx + 1:]
    # 没有"市/区/县"后缀的城市名（如"杭州""北京"）也要剥掉
    for city in ("北京", "上海", "天津", "重庆", "广州", "深圳", "杭州", "南京",
                 "苏州", "成都", "武汉", "西安", "长沙", "郑州", "合肥", "福州",
                 "济南", "青岛", "大连", "宁波", "厦门", "无锡", "佛山", "东莞"):
        if name.startswith(city) and len(name) > len(city) + 1:
            return name[len(city):]
    return name


def _manual_inputs(base: Dict[str, Any], pasted_texts: Optional[Sequence[str]],
                   urls: Optional[Sequence[str]]) -> Dict[str, Any]:
    """单主体路径：顶层粘贴文本/链接直接并入输入。

    多主体路径不能这么干——同一段文本发给三家会把一条抱怨算三次，
    所以那边交给 _route_pasted 按公司名分派。
    """
    merged = dict(base or {})
    if not merged.get("pasted_texts"):
        merged["pasted_texts"] = list(pasted_texts or [])
    if not merged.get("urls"):
        merged["urls"] = list(urls or [])
    return merged


# ---------------------------------------------------------------------------
# 单个主体的采集 + 专项
# ---------------------------------------------------------------------------

def collect_unit(company: Company, *, city: str = "", industry: str = "",
                 dimensions: Optional[Sequence[str]] = None,
                 layers: Sequence[str] = DEFAULT_LAYERS,
                 inputs: Optional[Dict[str, Any]] = None,
                 max_items: int = 40,
                 config: Optional[Dict[str, Any]] = None,
                 question: str = "", unit_type: str = "") -> Dict[str, Any]:
    """一家公司：单位类型画像 + 三层采集 + 评分 + 五个专项。返回装配报告需要的全部材料。

    unit_type 只在名称本身认不出类型时兜底（整类扫描的主体是"城市+类型"这种短语）。
    question 只在单主体路径传：对比模式下原话里"A 是央企"的类型词会串染到 B 的画像上。
    """
    cfg = _cfg(config)
    inp = dict(inputs or {})
    name = company.display_name or company.name
    profile = ut.profile_for(company, question=question or str(inp.get("question") or ""),
                             city=city or company.city, industry=industry or company.industry)
    if profile["is_unknown"] and unit_type:
        fallback = ut.classify(name="", code=unit_type, city=city or company.city)
        if not fallback["is_unknown"]:
            fallback["subject"] = profile.get("subject") or name
            profile = fallback
    resolved_type = "" if profile["is_unknown"] else str(profile["code"])
    collected = collect_evidence(
        company, city=city or company.city, industry=industry or company.industry,
        dimensions=list(dimensions or []) or None, layers=tuple(layers),
        max_items=max_items, pasted_texts=inp.get("pasted_texts"),
        urls=inp.get("urls"), config=cfg, unit_type=resolved_type)
    evidence: List[Evidence] = list(collected.get("evidence") or [])

    scoring = evaluate(evidence, cfg, unit_type=resolved_type)
    detected = detect_all(evidence, city or company.city, cfg)
    specials = {
        "overtime": analyze_overtime(evidence, cfg, city or company.city,
                                     pay_base=inp.get("pay_base"),
                                     workday_hours=inp.get("workday_hours"),
                                     rest_day_days=inp.get("rest_day_days"),
                                     statutory_holidays=inp.get("statutory_holidays"),
                                     months=inp.get("months")),
        "salary": analyze_salary(evidence, offer=inp.get("offer"),
                                 benchmark_samples=inp.get("benchmark_samples"),
                                 city=city or company.city,
                                 position=inp.get("position") or "",
                                 years=inp.get("years"), config=cfg),
        "recruitment": analyze_recruitment(evidence, jd=inp.get("jd"),
                                           hr_messages=inp.get("hr_messages"), config=cfg),
        "reviews": analyze_reviews(evidence, cfg, focus=inp.get("review_focus")),
        "turnover": analyze_turnover(evidence, company=company,
                                     hiring_scale=inp.get("hiring_scale"),
                                     insured_count=inp.get("insured_count")
                                     if inp.get("insured_count") is not None
                                     else company.social_insured_count,
                                     claimed_headcount=inp.get("claimed_headcount"),
                                     config=cfg),
    }
    vertical = timeline(evidence, config=cfg)
    return {"company": company, "evidence": evidence, "scoring": scoring,
            "detected": detected, "specials": specials, "vertical": vertical,
            "unit_profile": profile, "unit_type": resolved_type,
            "collection": collected}


def _timeline_block(unit: Dict[str, Any]) -> Dict[str, Any]:
    """把人员流动专项与纵向分桶合成报告里的一条时间线。

    turnover_analysis 给的是批次/仲裁/参保缺口，cross_compare.timeline 给的是
    维度趋势，渲染层（formatting.timeline_facts）按同一套键读两者。
    """
    block = dict(unit["specials"].get("turnover") or {})
    vertical = unit.get("vertical") or {}
    combined = vertical.get("combined") or {}
    trends = [{"code": d.get("code", ""), "name": d.get("name", ""),
               "trend": d.get("trend", "unknown"), "hits": d.get("total_hits", 0)}
              for d in (combined.get("per_dimension") or []) if isinstance(d, dict)]
    block["dimension_trends"] = [t for t in trends if t["hits"]] or trends
    block["buckets"] = combined.get("buckets") or {}
    if vertical.get("missing"):
        block["missing"] = list(dict.fromkeys(list(block.get("missing") or [])
                                              + list(vertical["missing"])))
    if vertical.get("notes"):
        block["notes"] = list(dict.fromkeys(list(block.get("notes") or [])
                                            + list(vertical["notes"])))
    return block


def _special_headline(kind: str, payload: Dict[str, Any]) -> str:
    from formatting import (
        overtime_facts, recruitment_facts, review_facts, salary_facts,
    )
    reader = {"overtime": overtime_facts, "salary": salary_facts,
              "recruitment": recruitment_facts, "reviews": review_facts}.get(kind)
    if reader is None:
        return ""
    facts = reader(payload)
    if facts.get("empty"):
        return ""
    if facts.get("headline"):
        return str(facts["headline"])
    if facts.get("insufficient"):
        return "样本/输入不足，本轮不出结论"
    return "有数据但无突出结论"


# ---------------------------------------------------------------------------
# 报告装配
# ---------------------------------------------------------------------------

def _aggregate_dimensions(units: Sequence[Dict[str, Any]],
                          cfg: Dict[str, Any]) -> List[DimensionScore]:
    """多单位模式的报告级维度 = 每个维度上"本批最差那家"的分。

    hits 汇总的是证据条数而不是公司家数，因为渲染层把 hits 印成"证据 N 条"。
    """
    merged: Dict[str, Dict[str, Any]] = {}
    for unit in units:
        for dim in (unit["scoring"].get("dimensions") or []):
            slot = merged.setdefault(dim.code, {
                "dim": dim, "weighted": 0.0, "hits": 0, "ids": [], "quotes": [],
                "legal": [], "positive": dim.category == "positive"})
            if dim.score > slot["dim"].score:
                slot["dim"] = dim
            slot["weighted"] += float(dim.weighted_hits or 0)
            slot["hits"] += int(dim.hits or 0)
            slot["ids"].extend(dim.evidence_ids or [])
            slot["quotes"].extend(dim.top_quotes or [])
            slot["legal"].extend(dim.legal_basis or [])
    out: List[DimensionScore] = []
    for code, slot in merged.items():
        base = slot["dim"]
        out.append(DimensionScore(
            code=base.code, name=base.name, short=base.short, category=base.category,
            score=base.score, level=base.level, hits=slot["hits"],
            weighted_hits=round(slot["weighted"], 3),
            evidence_ids=list(dict.fromkeys(slot["ids"])),
            legal_basis=list(dict.fromkeys(slot["legal"])),
            insufficient_data=slot["hits"] == 0,
            top_quotes=list(dict.fromkeys(slot["quotes"]))[:3],
            trend=base.trend, unit_note=base.unit_note))
    out.sort(key=lambda d: (d.category, -d.score))
    return out


def _merged_collection(units: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """多单位的采集实况：逐层合并状态，被拦渠道前缀上公司名。

    blocked 必须原样进报告，否则四家里三家被拦、报告只有一行"partial"，
    用户会以为数据都取到了。
    """
    layers: Dict[str, Any] = {}
    checklist: List[Dict[str, Any]] = []
    covered: List[str] = []
    missing: List[str] = []
    warnings: List[str] = []
    per_company: Dict[str, Any] = {}
    statuses: Dict[str, str] = {}
    for unit in units:
        name = unit["company"].display_name or unit["company"].name
        collected = unit["collection"]
        statuses[name] = str(collected.get("status") or "")
        for key, block in (collected.get("layers") or {}).items():
            if not isinstance(block, dict):
                continue
            slot = layers.setdefault(key, {"status": "partial", "adapters": [],
                                           "sources": [], "evidence_count": 0, "note": ""})
            if block.get("status") == "ok":
                slot["status"] = "ok" if slot["status"] in ("partial",) else slot["status"]
            for chan in ("adapters", "sources"):
                for item in (block.get(chan) or []):
                    if isinstance(item, dict):
                        marked = dict(item)
                        marked["platform_name"] = f"{name}·{item.get('platform_name') or item.get('platform') or '渠道'}"
                        slot[chan].append(marked)
            slot["evidence_count"] += int(block.get("evidence_count") or 0)
            for note in ([block.get("note")] if block.get("note") else []):
                slot["note"] = (slot["note"] + "；" if slot["note"] else "") + f"{name}：{note}"
        for item in (collected.get("checklist") or []):
            if isinstance(item, dict):
                marked = dict(item)
                marked["platform_name"] = f"{name}·{item.get('platform_name') or item.get('platform') or '渠道'}"
                marked["company"] = name
                checklist.append(marked)
        coverage = collected.get("coverage") or {}
        covered += list(coverage.get("covered_dimensions") or [])
        missing += list(coverage.get("missing_dimensions") or [])
        warnings += [str(w) for w in (collected.get("warnings") or []) if w]
        per_company[name] = {"status": collected.get("status"),
                             "evidence_count": len(collected.get("evidence") or []),
                             "insufficient_data": collected.get("insufficient_data"),
                             "progress": collected.get("progress")}
    worst = "blocked"
    order = ["ok", "partial", "blocked", "unavailable"]
    picked = [s for s in statuses.values() if s in order]
    overall = max(picked, key=order.index) if picked else "blocked"
    return {"layers": layers, "checklist": checklist,
            "coverage": {"covered_dimensions": list(dict.fromkeys(covered)),
                         "missing_dimensions": list(dict.fromkeys(missing))},
            "status": overall, "companies": per_company,
            "warnings": list(dict.fromkeys(warnings))}


def _base_disclaimers(mode: str) -> List[str]:
    common = [
        "本报告只陈述公开证据与出处，不含对任何个人的人身评价；对外转发时请保留来源链接。",
        "『未检出』只代表本轮三层采集没有拿到证据，不等于没有问题；被反爬拦截的渠道需按核查清单人工补。",
        "发帖时间不等于事件发生时间，评价样本存在自选择偏差（不满的人更爱发帖），比例数字仅供追问使用。",
    ]
    if mode == MODE_SINGLE:
        return common
    return common + ["多单位对比只在同一评分口径下有意义：行业、规模、城市不同的单位之间分差"
                     "可能来自业务性质而非用工品质，排名不构成录用建议。"]


def _assemble(subject: str, mode: str, *, company: Optional[Company] = None,
              companies: Optional[List[Company]] = None, question: str = "",
              dimensions: Optional[List[DimensionScore]] = None,
              total: float = 0.0, band: Optional[Dict[str, Any]] = None,
              vetoes: Optional[List[Dict[str, Any]]] = None,
              evidence: Optional[List[Evidence]] = None,
              collection: Optional[Dict[str, Any]] = None,
              comparison: Optional[Dict[str, Any]] = None,
              meta: Optional[Dict[str, Any]] = None,
              salary: Optional[Dict[str, Any]] = None,
              timeline_block: Optional[Dict[str, Any]] = None,
              legal_basis: Optional[List[Dict[str, Any]]] = None,
              scope_notes: Optional[Sequence[str]] = None,
              extra_gaps: Optional[Sequence[str]] = None,
              config: Optional[Dict[str, Any]] = None) -> VettingReport:
    cfg = _cfg(config)
    band = band or {}
    dims = list(dimensions or [])
    advice = clean_text(str(band.get("advice") or ""), max_length=400)
    # 等级带的兜底话术不能和维度表自相矛盾：A 级也可能是"有轻微信号但不足定论"
    signalled = [d for d in dims
                 if getattr(d, "score", 0) > 0 and not getattr(d, "insufficient_data", False)]
    if signalled and ("未检出" in advice):
        advice = (f"检出 {len(signalled)} 项轻微信号（{ '、'.join(d.name for d in signalled[:3]) }），"
                  f"强度不足以单独定论，也可能是样本过少所致；"
                  f"按下面各维度的证据逐条核对，别按'干净'处理。")[:400]
    report = VettingReport(
        subject=subject, mode=mode, company=company, companies=list(companies or []),
        question=clean_text(question, max_length=300),
        total_score=float(total or 0),
        grade=str(band.get("grade") or "N/A"),
        grade_label=str(band.get("label") or ""),
        color=str(band.get("color") or "grey"),
        advice=advice,
        dimensions=list(dimensions or []), veto_items=list(vetoes or []),
        evidence=list(evidence or []), collection=dict(collection or {}),
        comparison=comparison, timeline=timeline_block, salary=salary,
        legal_basis=list(legal_basis or []), meta=dict(meta or {}),
        disclaimers=_base_disclaimers(mode))
    gaps = list(coverage_gaps(report))
    gaps += [str(g) for g in (collection or {}).get("warnings", []) if g]
    gaps += [str(n) for n in (scope_notes or []) if n]
    gaps += [str(g) for g in (extra_gaps or []) if g]
    if (collection or {}).get("layers", {}).get("fetch", {}).get("status") == "unavailable":
        gaps.append("第②层依赖的 requests 未安装：直连抓取与引擎扫描全部未执行")
    report.gaps = list(dict.fromkeys(g for g in gaps if g))
    if (cfg.get("report") or {}).get("include_interview_questions", True):
        report.interview_questions = generate_interview_questions(
            report, limit=12, include_offer_stage=mode == MODE_SINGLE)
    return report


def _type_gaps(profiles: Sequence[Dict[str, Any]]) -> List[str]:
    """判不出单位类型是一件真缺口：类型决定解读口径与核查渠道，判错等于整份报告口径错。"""
    total = len([p for p in profiles if p])
    if not total:
        return []
    unknown = [p for p in profiles if p and p.get("is_unknown")]
    if unknown and len(unknown) == total:
        return ["未能判定单位类型：本轮按通用企业口径出具，"
                "编制/派遣/外包等身份差异需先确认合同主体与用工形式"]
    if unknown:
        return [f"{len(unknown)}/{total} 家未能判定单位类型，"
                "这几家按通用口径处理，横向排名对它们只能当线索"]
    weak = [p for p in profiles if p and float(p.get("confidence") or 0) < 0.45]
    if weak:
        return [f"{len(weak)}/{total} 家的类型判定信号不足 0.45，报告中按待确认处理"]
    return []


def build_single_report(scope: Scope, unit: Dict[str, Any],
                        config: Optional[Dict[str, Any]] = None) -> VettingReport:
    cfg = _cfg(config)
    company = unit["company"]
    scoring = unit["scoring"]
    specials = unit["specials"]
    profile = unit.get("unit_profile") or {}
    meta = {"scope": scope.to_dict(), "layers_used": None,
            "unit_profile": profile,
            "unit_calibration": scoring.get("unit_calibration") or [],
            "detector_results": (unit["detected"] or {}).get("by_dimension") or {},
            "detector_summary": (unit["detected"] or {}).get("summary") or [],
            "overtime": specials.get("overtime"),
            "recruitment": specials.get("recruitment"),
            "reviews": specials.get("reviews"),
            "recruitment_checklist": (specials.get("recruitment") or {}).get("checklist") or [],
            "vertical": unit.get("vertical")}
    collected = unit["collection"]
    meta["layers_used"] = list(collected.get("layers") or {})
    band = scoring.get("grade") or {}
    if collected.get("insufficient_data"):
        band = dict(band)
        band["label"] = f"{band.get('label', '数据不足')}（样本不足，结论待人工回填）"
    return _assemble(
        subject=company.display_name or company.name, mode=MODE_SINGLE,
        company=company, question=scope.question,
        dimensions=scoring.get("dimensions"), total=scoring.get("total_score"),
        band=band, vetoes=scoring.get("veto_items"), evidence=unit["evidence"],
        collection={"layers": collected.get("layers"), "coverage": collected.get("coverage"),
                    "checklist": collected.get("checklist"), "status": collected.get("status"),
                    "warnings": collected.get("warnings"),
                    "progress": collected.get("progress"),
                    "requested_dimensions": collected.get("requested_dimensions")},
        meta=meta, salary=specials.get("salary"), timeline_block=_timeline_block(unit),
        legal_basis=(unit["detected"] or {}).get("legal_basis") if (cfg.get("report") or {}).get(
            "include_legal_basis", True) else [],
        scope_notes=scope.notes, extra_gaps=_type_gaps([profile]),
        config=cfg)


def build_comparison_report(scope: Scope, units: List[Dict[str, Any]],
                            comparison: Dict[str, Any],
                            config: Optional[Dict[str, Any]] = None) -> VettingReport:
    cfg = _cfg(config)
    mode = scope.mode
    pooled = dedup_evidence([e for unit in units for e in unit["evidence"]])
    dims = _aggregate_dimensions(units, cfg)
    score = total_score(dims, cfg)
    has_veto = any(bool(u["scoring"].get("veto_items")) for u in units)
    band = grade_for(score, has_veto=has_veto)
    band = dict(band)
    band["label"] = f"本批最差口径 · {band.get('label', '')}"
    if has_veto:
        band["advice"] = ("批内存在命中一票否决的单位，" + str(band.get("advice") or "")).strip()
    vetoes = [dict(v, company=unit["company"].display_name or unit["company"].name)
              for unit in units for v in (unit["scoring"].get("veto_items") or [])]
    headlines = []
    for unit in units:
        name = unit["company"].display_name or unit["company"].name
        entry = {"company": name}
        for kind, label in (("overtime", "工时"), ("salary", "薪酬"),
                            ("recruitment", "招聘"), ("reviews", "口碑")):
            text = _special_headline(kind, (unit["specials"] or {}).get(kind) or {})
            if text:
                entry[label] = text
        headlines.append(entry)
    detector_results: Dict[str, Any] = {}
    legal_ids: List[str] = []
    for unit in units:
        for code, block in ((unit["detected"] or {}).get("by_dimension") or {}).items():
            named = dict(block)
            named["company"] = unit["company"].display_name or unit["company"].name
            detector_results.setdefault(code, named)
        legal_ids.extend([a.get("id") for a in ((unit["detected"] or {}).get("legal_basis") or [])])
    names = [c.display_name or c.name for c in scope.companies]
    subject = (f"{scope.city}·{scope.industry} 整类扫描" if mode == MODE_REGION and not units
               else "、".join(names[:6]) + (f" 等 {len(names)} 家" if len(names) > 6 else ""))
    return _assemble(
        subject=subject, mode=mode, companies=[u["company"] for u in units],
        question=scope.question, dimensions=dims, total=score, band=band,
        vetoes=vetoes, evidence=pooled,
        collection=_merged_collection(units), comparison=comparison,
        meta={"scope": scope.to_dict(), "detector_results": detector_results,
              "special_headlines": headlines,
              "unit_profiles": [{"company": u["company"].display_name or u["company"].name,
                                 "profile": u.get("unit_profile") or {}} for u in units],
              "per_company_status": {u["company"].display_name or u["company"].name:
                                     u["collection"].get("status") for u in units},
              "legal_basis_ids": list(dict.fromkeys(i for i in legal_ids if i))},
        scope_notes=scope.notes,
        extra_gaps=_type_gaps([u.get("unit_profile") or {} for u in units]), config=cfg)


def _compare_payload(units: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """对比输入带上单位类型，让 assess_comparability 把"跨类比较"记成差异字段。

    央企三级子公司与小微企业的分差主要是业务形态差，不标出来就会被读成用工品质差。
    """
    out: List[Dict[str, Any]] = []
    for unit in units:
        payload = unit["company"].to_dict()
        profile = unit.get("unit_profile") or {}
        if profile and not profile.get("is_unknown"):
            payload["unit_type"] = str(profile.get("short") or "")
        out.append({"company": payload, "evidence": unit["evidence"]})
    return out


def _line_layer(report: VettingReport, scope: Scope) -> VettingReport:
    """把"只拿到城市/行业、没有点名任何单位"的这一轮降级成线索层。

    必须强制 0 分：否则读者会把"杭州跨境电商行业的公开线索"读成
    某一家公司的风险结论，而这条线索其实是拿来点名单位用的。
    """
    report.grade = "不评级"
    report.grade_label = "整类扫描·线索层"
    report.total_score = 0.0
    report.comparison = {"mode": MODE_REGION, "groups": [], "ranking": [],
                         "insufficient_data": True,
                         "scope": {"city": scope.city, "industry": scope.industry},
                         "missing": ["被背调单位清单（整类扫描需要先点名 3 家以上单位）"],
                         "sufficiency": {"statement":
                             "本轮只拿到地区+行业的公开线索，未对任何单一单位下判断。"
                             "请用清单里的招聘/点评入口点出 3~5 家单位名，再逐个或对比背调。"},
                         "disclaimer": "整类线索不等于任何一家的结论，也不构成对任何单位的评价。"}
    report.advice = ("先按核查清单点名单位，再以 多个公司名 + 对比 模式复跑；"
                     "本轮综合分刻意留 0，避免把地区线索读成单位结论。")
    return report


def _region_subject_unit(scope: Scope, cfg: Dict[str, Any],
                         layers: Sequence[str],
                         inputs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """整类扫描但没给具体单位时：把"城市+行业"当线索主体采一轮。

    这一轮的产出是线索与核查清单，不是任何一家公司的结论——
    所以主体名写成"{city}{industry}行业"，报告里也照这个口径说明。
    """
    phrase = f"{scope.city}{scope.industry}".strip() or "目标地区行业"
    proxy = Company(name=phrase, city=scope.city, industry=scope.industry)
    return collect_unit(proxy, city=scope.city, industry=scope.industry,
                        dimensions=scope.dimensions, layers=layers,
                        inputs=inputs, config=cfg, unit_type=scope.unit_type,
                        question=scope.question)


def _group_for_region(scope: Scope, units: List[Dict[str, Any]],
                      cfg: Dict[str, Any]) -> List[Any]:
    """按行业（缺行业时按城市）分组，组内仍是多公司对比。"""
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for unit in units:
        company = unit["company"]
        key = company.industry or company.city or scope.industry or scope.city or "未分组"
        buckets.setdefault(key, []).append(_compare_payload([unit])[0])
    return list(buckets.items())


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def run(request: Any = "", companies: Optional[Sequence[Any]] = None, city: str = "",
        industry: str = "", mode: str = "", dimensions: Optional[Sequence[str]] = None,
        formats: Optional[Sequence[str]] = None, layers: Sequence[str] = DEFAULT_LAYERS,
        pasted_texts: Optional[Sequence[str]] = None, urls: Optional[Sequence[str]] = None,
        inputs: Optional[Dict[str, Any]] = None,
        company_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
        max_items: int = 40, config: Optional[Dict[str, Any]] = None,
        text: str = "", store: bool = False, unit_type: str = "") -> Dict[str, Any]:
    """跑一次背调。返回 {"ok","status","scope","report","dialog","outputs","warnings"}。

    layers 里去掉 "fetch" 可以完全离线（不发包 HTTP），去掉 "manual" 则不生成回填清单。
    unit_type 是给"用户直接说这是央企/医院"这类显式声明用的，留空则靠名称与问法推断。
    """
    cfg = _cfg(config)
    base_inputs = dict(inputs or {})
    scope = parse_scope(request, companies=companies, city=city, industry=industry,
                        mode=mode, dimensions=dimensions, formats=formats, text=text,
                        unit_type=unit_type)

    warnings: List[str] = [str(n) for n in scope.notes]
    report: Optional[VettingReport] = None

    if scope.mode == MODE_SINGLE:
        target = scope.primary
        if target is None:
            unit = (_region_subject_unit(scope, cfg, layers, _manual_inputs(base_inputs, pasted_texts, urls))
                    if (scope.city or scope.industry) else None)
            if unit is None:
                report = _empty_report(scope, cfg,
                                       "未识别出背调对象：请给出公司全称/简称，或指定 城市 + 行业。")
            else:
                report = _line_layer(build_single_report(scope, unit, cfg), scope)
        else:
            company = _company_of(target, scope.city, scope.industry, company_profiles)
            unit_inputs = _manual_inputs(_unit_inputs(base_inputs, company, company_profiles),
                                         pasted_texts, urls)
            unit = collect_unit(company, city=scope.city, industry=scope.industry,
                                dimensions=scope.dimensions, layers=layers,
                                inputs=unit_inputs,
                                max_items=max_items, config=cfg,
                                question=scope.question, unit_type=scope.unit_type)
            report = build_single_report(scope, unit, cfg)

    elif scope.mode == MODE_COMPARE:
        units = []
        names = [c.display_name or c.name for c in scope.companies]
        routed = _route_pasted(pasted_texts or [], names)
        if routed.get("_ambiguous"):
            warnings.append(
                f"有 {len(routed['_ambiguous'])} 段粘贴文本同时匹配多家单位的简称"
                "（如「人民医院」对应多家），为避免错记已不计入任何一家；"
                "请在文本中写全单位名后重发。")
        for company in scope.companies:
            full = _company_of(company, scope.city, scope.industry, company_profiles)
            key = full.display_name or full.name
            unit_inputs = _unit_inputs(base_inputs, full, company_profiles)
            if not (unit_inputs.get("pasted_texts") or []):
                unit_inputs["pasted_texts"] = routed.get(key) or []
            if not unit_inputs.get("urls"):
                unit_inputs["urls"] = list(urls or [])
            units.append(collect_unit(full, city=scope.city, industry=scope.industry,
                                      dimensions=scope.dimensions, layers=layers,
                                      inputs=unit_inputs, max_items=max_items, config=cfg,
                                      unit_type=scope.unit_type))
        if len(units) < 2:
            report = build_single_report(scope, units[0], cfg) if units else _empty_report(
                scope, cfg, "对比模式至少需要两家单位。")
        else:
            comparison = compare_companies(
                _compare_payload(units),
                cfg, dimensions=scope.dimensions or None)
            report = build_comparison_report(scope, units, comparison, cfg)

    else:  # MODE_REGION
        units = []
        names = [c.display_name or c.name for c in scope.companies]
        routed = _route_pasted(pasted_texts or [], names)
        if routed.get("_ambiguous"):
            warnings.append(
                f"有 {len(routed['_ambiguous'])} 段粘贴文本同时匹配多家单位的简称"
                "（如「人民医院」对应多家），为避免错记已不计入任何一家；"
                "请在文本中写全单位名后重发。")
        for company in scope.companies:
            full = _company_of(company, scope.city, scope.industry, company_profiles)
            unit_inputs = _unit_inputs(base_inputs, full, company_profiles)
            if not unit_inputs.get("pasted_texts"):
                unit_inputs["pasted_texts"] = routed.get(full.display_name or full.name) or []
            if not unit_inputs.get("urls"):
                unit_inputs["urls"] = list(urls or [])
            units.append(collect_unit(full, city=scope.city, industry=scope.industry,
                                      dimensions=scope.dimensions, layers=layers,
                                      inputs=unit_inputs, max_items=max_items, config=cfg,
                                      unit_type=scope.unit_type))
        if units:
            groups = _group_for_region(scope, units, cfg)
            comparison = compare_region_industry(groups, scope.city, scope.industry, cfg)
            report = build_comparison_report(scope, units, comparison, cfg)
        else:
            unit = _region_subject_unit(scope, cfg, layers,
                                        _manual_inputs(base_inputs, pasted_texts, urls))
            report = _line_layer(build_single_report(scope, unit, cfg), scope)

    if report is not None and scope.dimensions:
        report.meta["requested_dimensions"] = list(scope.dimensions)
    if report is not None:
        warnings += [str(w) for w in (report.collection or {}).get("warnings", []) if w]

    if store and report is not None:
        warnings.append(_store_evidence(report))

    outputs = deliver(report, formats=list(scope.formats or ["dialog"])) if report else {}
    return {"ok": bool(report and (report.collection or {}).get("status") != "blocked"),
            "status": (report.collection or {}).get("status") if report else "blocked",
            "scope": scope.to_dict(),
            "report": report.to_dict() if report else None,
            "dialog": outputs.get("dialog", ""),
            "outputs": outputs,
            "warnings": list(dict.fromkeys(w for w in warnings if w))}


def _empty_report(scope: Scope, cfg: Dict[str, Any], reason: str) -> VettingReport:
    return _assemble(subject=scope.city + scope.industry or "未指定对象",
                     mode=scope.mode, question=scope.question,
                     band={"grade": "N/A", "label": "无法开始", "color": "grey",
                           "advice": reason},
                     collection={"layers": {}, "checklist": [],
                                 "coverage": {"missing_dimensions": []},
                                 "status": "blocked", "warnings": [reason]},
                     scope_notes=scope.notes, config=cfg)


def _store_evidence(report: VettingReport) -> str:
    """把证据落进台账，供下次只补第③层回填。落盘失败不能影响本轮交付。"""
    try:
        from evidence_store import EvidenceStore
        result = EvidenceStore().add(list(report.evidence),
                                     company=(report.company.display_name if report.company
                                              else report.subject))
        return f"证据已入台账：新增 {result.get('added', 0)} 条，重复 {result.get('duplicated', 0)} 条"
    except Exception as exc:                          # noqa: BLE001 - 台账是加分项
        logger.warning("台账写入失败：%s", exc)
        return f"台账未写入（{type(exc).__name__}），本轮结论不受影响"


__all__ = ["DEFAULT_LAYERS", "run", "collect_unit", "build_single_report",
           "build_comparison_report"]
