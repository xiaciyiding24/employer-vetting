"""薪资专项分析：分位数落位、结构风险、试用期合法性与到手工资反推。

★ 本技能不自带薪资行情数据（见 data/salary_benchmarks.json 的 note），因此：
  - 分位数只在样本 ≥5 条时输出；<5 条一律 insufficient_data=true 且不给出任何区间数字，
    禁止用行业常识填充。
  - 内置最低工资 / 生活成本系数都是快照值，凡引用处必带 verify_needed=true。
  - 到手工资只按 benchmarks 文件里的费率与税率表反推，输入缺失就不算，不编数字。

纯函数模块：输入 Evidence 列表与显式参数，输出结构化字典；不联网、不写文件、不打印。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from models import Evidence
from utils import (
    clamp, clean_text, evidence_text, get_logger, load_config, load_salary_benchmarks,
    money_range, monthly_salary_from_annual, percentile, safe_float,
)

logger = get_logger("salary")

MIN_BENCHMARK_SAMPLES = 5
MONTHS_FLOOR = 12
MONTHS_CEIL = 24

# 结构红旗：把 benchmarks 里的 pattern 文本映射到可抽取的证据关键词。
# 只做「文本里真的出现过」的判定，不做推测。
_STRUCTURE_PATTERNS: List[Tuple[str, Tuple[str, ...]]] = [
    ("底薪极低 + 高提成", ("低底薪", "底薪2000", "无责底薪", "有责底薪", "靠提成", "提成占大头", "底薪+提成")),
    ("绩效占比 > 40%", ("绩效占", "绩效工资占", "浮动部分", "薪资结构：绩效", "4成绩效", "一半绩效")),
    ("薪资拆分发放（一部分走私人账户/报销）",
     ("拆分发放", "走私人账户", "个人卡发", "现金发一部分", "以报销名义", "两张卡", "分两张卡")),
    ("口头承诺年终奖，不写入合同", ("口头承诺年终奖", "年终奖口头", "年底再说", "奖金不写进合同", "年终奖看情况")),
    ("13薪写成『视公司经营情况发放』", ("视公司经营情况", "视经营情况", "13薪视情况", "年终奖根据实际情况")),
    ("期权/股票占大头且无行权细则", ("期权为主", "股票代替工资", "以期权抵薪", "期权不写行权", "薪资大头是期权")),
    ("薪资面议且拒绝给区间", ("面议", "薪资面谈", "面谈为准", "到岗后再定", "面试后定价")),
    ("入职后要求签『薪酬确认单』低于 offer", ("薪酬确认单", "入职重谈薪资", "签的比offer低", "确认单低于", "重新定薪")),
]

_MONTHS_SALARY_RE = re.compile(r"(\d{2})\s*薪")
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
              "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}
_CN_NUMBER = r"(?:\d+(?:\.\d+)?|[一二两三四五六七八九十]{1,3})"
_PROBATION_TERM_RE = re.compile(rf"(试用期|考察期|试岗期)[^。；,]{{0,12}}?({_CN_NUMBER})\s*个?月")
_CONTRACT_TERM_RE = re.compile(rf"((?:劳动)?合同(?:期限)?)[^。；,]{{0,14}}?({_CN_NUMBER})\s*年")
_NET_PAY_RE = re.compile(r"(到手|实发|税后)[^。；,]{0,10}?(\d{1,3}(?:[,，]\d{3}|\d{1,3})(?:\.\d+)?|\d{4,6}(?:\.\d+)?)\s*(k|K|千|万|元|块)?")
_NET_MONTHLY_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*(?:k|K)\s*(?:到手|实发|税后)")


def _to_number(token: Any) -> Optional[float]:
    """阿拉伯数字直接取；中文数字只认 1-12（试用期/合同期限够用），认不出就返回 None。"""
    text = str(token or "").strip()
    if not text:
        return None
    value = safe_float(text)
    if value is not None:
        return value
    return float(_CN_DIGITS[text]) if text in _CN_DIGITS else None


def _text(item: Evidence) -> str:
    return evidence_text(item, max_length=3000)


# ---------------------------------------------------------------------------
# Offer 解析
# ---------------------------------------------------------------------------

def parse_offer(offer: Any) -> Dict[str, Any]:
    """解析 offer：支持「12-18K·14薪」「20k」「年薪30万」「15000-20000」与 dict 输入。

    解析不出来时返回 {parsed: False, raw: ...}，绝不猜一个数填进去。
    """
    result: Dict[str, Any] = {"raw": "", "parsed": False, "monthly_low": None, "monthly_high": None,
                              "monthly_point": None, "salary_months": None, "annual_cny": None,
                              "面议": False, "notes": []}
    if offer is None:
        result["notes"].append("未提供 offer")
        return result
    if isinstance(offer, dict):
        payload = {str(k).strip(): v for k, v in offer.items()}
        for key in ("monthly_low", "月薪低", "base_monthly"):
            value = safe_float(payload.get(key))
            if value:
                result["monthly_low"] = value
        for key in ("monthly_high", "月薪高", "max_monthly"):
            value = safe_float(payload.get(key))
            if value:
                result["monthly_high"] = value
        for key in ("monthly", "月薪", "month_salary"):
            value = safe_float(payload.get(key))
            if value:
                result["monthly_low"] = result["monthly_low"] or value
                result["monthly_high"] = result["monthly_high"] or value
        for key in ("annual", "年薪", "yearly"):
            value = safe_float(payload.get(key))
            if value:
                result["annual_cny"] = value
        value = safe_float(payload.get("salary_months") or payload.get("薪月数") or payload.get("months"))
        if value and MONTHS_FLOOR <= value <= MONTHS_CEIL:
            result["salary_months"] = int(value)
        text = str(payload.get("text") or payload.get("raw") or "")
        result["raw"] = clean_text(text, max_length=120)
        if payload.get("面议"):
            result["面议"] = True
    else:
        text = str(offer or "")
        result["raw"] = clean_text(text, max_length=120)
        if any(k in text for k in ("面议", "面谈", "薪资面议")):
            result["面议"] = True
        lo, hi = money_range(text)
        result["monthly_low"], result["monthly_high"] = lo, hi
        months = _MONTHS_SALARY_RE.search(text)
        if months and MONTHS_FLOOR <= int(months.group(1)) <= MONTHS_CEIL:
            result["salary_months"] = int(months.group(1))
        annual = re.search(r"年薪?[^0-9]{0,4}(\d+(?:\.\d+)?)\s*万", text)
        if annual:
            value = safe_float(annual.group(1))
            result["annual_cny"] = round((value or 0) * 10000, 2)

    if result["annual_cny"] and not result["monthly_low"]:
        monthly = monthly_salary_from_annual(f"{result['annual_cny']}{result.get('salary_months') and str(result['salary_months']) + '薪' or ''}")
        if monthly:
            result["monthly_low"] = result["monthly_high"] = round(monthly, 2)
            result["notes"].append("年薪按 12 个月折算（若为 N 薪请按实际月数复核）")

    point = result["monthly_low"]
    if point is not None:
        low = safe_float(result["monthly_low"]) or 0.0
        high = safe_float(result["monthly_high"]) or low
        result["monthly_point"] = round((low + high) / 2.0 if high > low else low, 2)
        result["parsed"] = True
    elif result["annual_cny"]:
        result["parsed"] = True
    if not result["parsed"]:
        result["notes"].append("offer 文本中抽不到可用数字，未做任何估算")
    return result


# ---------------------------------------------------------------------------
# 证据中的薪资信号
# ---------------------------------------------------------------------------

def collect_salary_signals(evidence: Sequence[Evidence], include_all: bool = False) -> List[Dict[str, Any]]:
    """从证据正文抽薪资数值。含面价/区间/年薪三类，全部带出处。"""
    out: List[Dict[str, Any]] = []
    for item in evidence or []:
        if item is None:
            continue
        body = _text(item)
        if not include_all and not re.search(r"薪|工资|月薪|年包|到手|待遇|offer", body, re.IGNORECASE):
            continue
        lo, hi = money_range(body)
        values: List[float] = []
        if lo and hi:
            values = [lo, hi] if hi != lo else [lo]
        annual = monthly_salary_from_annual(body)
        for value in values:
            if 500 <= value <= 1_000_000:
                out.append({"monthly": round(value, 2), "kind": "区间端点", "evidence_id": item.id,
                            "platform": item.platform or item.source_type,
                            "quote": clean_text(item.quote or body[:120], max_length=180),
                            "confidence": round(item.confidence, 2)})
        if annual and 500 <= annual <= 200_000:
            out.append({"monthly": round(annual, 2), "kind": "年薪折算", "evidence_id": item.id,
                        "platform": item.platform or item.source_type,
                        "quote": clean_text(item.quote or body[:120], max_length=180),
                        "confidence": round(item.confidence, 2),
                        "verify_needed": True})
    out.sort(key=lambda s: -s["confidence"])
    return out


# ---------------------------------------------------------------------------
# 基准分位数
# ---------------------------------------------------------------------------

def build_benchmark(benchmark_samples: Optional[Sequence[Any]] = None,
                    evidence_signals: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """样本 ≥5 才给 P25/P50/P75；不足 5 条时不输出任何区间数字。"""
    raw: List[float] = []
    sources: List[str] = []
    for sample in benchmark_samples or []:
        if isinstance(sample, dict):
            lo = safe_float(sample.get("monthly_low") or sample.get("月薪低"))
            hi = safe_float(sample.get("monthly_high") or sample.get("月薪高") or sample.get("monthly") or sample.get("月薪"))
            if lo and hi and hi > lo:
                raw.append(round((lo + hi) / 2.0, 2))
            else:
                value = hi or lo
                if value:
                    raw.append(round(value, 2))
            if sample.get("source"):
                sources.append(str(sample["source"]))
        else:
            value = safe_float(sample)
            if value:
                raw.append(round(value, 2))
    for signal in evidence_signals or []:
        value = safe_float(signal.get("monthly"))
        if value:
            raw.append(value)
            sources.append(f"证据 {signal.get('evidence_id', '')}")

    values = [v for v in raw if v and 500 <= v <= 1_000_000]
    count = len(values)
    if count < MIN_BENCHMARK_SAMPLES:
        # 关键反编造点：不足样本时不返回区间，也不返回「先凑一个」的估计值。
        return {
            "sample_count": count,
            "insufficient_data": True,
            "required_samples": MIN_BENCHMARK_SAMPLES,
            "missing": [f"同岗位同城市薪资样本（现有 {count} 条，需 ≥{MIN_BENCHMARK_SAMPLES} 条）"],
            "note": "样本不足时禁止用行业常识填充区间；请补充 OfferShow / 脉脉 / 职友集等来源的样本后重跑。",
            "sources": list(dict.fromkeys(sources))[:10],
        }
    return {
        "sample_count": count,
        "insufficient_data": False,
        "required_samples": MIN_BENCHMARK_SAMPLES,
        "p25": round(percentile(values, 0.25) or 0.0, 2),
        "p50": round(percentile(values, 0.50) or 0.0, 2),
        "p75": round(percentile(values, 0.75) or 0.0, 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
        "values_sample": values[:20],
        "sources": list(dict.fromkeys(sources))[:10],
        "note": "分位数由本次输入样本计算，仅适用于该岗位/城市/年限组合，换口径需重新计算。",
    }


def _rule_for(code: str) -> Dict[str, Any]:
    framework = (load_salary_benchmarks() or {}).get("salary_percentile_framework") or {}
    for rule in framework.get("verdict_rules") or []:
        if rule.get("code") == code:
            return rule
    return {}


def judge_percentile(offer_monthly: Optional[float], benchmark: Dict[str, Any],
                     monthly_minimum_wage: Optional[float] = None) -> Dict[str, Any]:
    """按 salary_percentile_framework.verdict_rules 落位。文案取自数据文件，不自行编写。"""
    offer = safe_float(offer_monthly)
    if offer is None:
        return {"verdict": None, "insufficient_data": True,
                "missing": ["offer 月薪数值（未提供或抽不出来）"]}
    if monthly_minimum_wage and offer < monthly_minimum_wage:
        rule = _rule_for("below_minimum_wage")
        return {"verdict": "below_minimum_wage", "level": rule.get("level", "illegal"),
                "message": rule.get("message", ""), "offer_monthly": offer,
                "legal_basis": [], "verify_needed": True,
                "basis_note": "verdict 文案来自 data/salary_benchmarks.json 的 verdict_rules，其中提到《劳动法》"
                              "第四十八条；该条未收录进技能包法条库，因此 legal_basis 留空，请核对官方文本。",
                "insufficient_data": False}
    if benchmark.get("insufficient_data"):
        return {"verdict": None, "insufficient_data": True,
                "offer_monthly": offer,
                "missing": benchmark.get("missing") or [f"基准样本不足（{benchmark.get('sample_count', 0)} 条）"],
                "note": "没有可用分位数，因此不给出高于/低于市场的判断。"}
    p25 = safe_float(benchmark.get("p25")) or 0.0
    p50 = safe_float(benchmark.get("p50")) or 0.0
    p75 = safe_float(benchmark.get("p75")) or 0.0
    code = "at_market"
    if p75 and offer > p75 * 1.8:
        code = "suspiciously_high"
    elif p75 and offer > p75:
        code = "above_market"
    elif p25 and offer < p25 * 0.85:
        code = "far_below_market"
    elif p50 and offer < p50:
        code = "below_market"
    rule = _rule_for(code)
    position = None
    span = p75 - p25
    if span > 0:
        position = round(clamp((offer - p25) / span, -0.5, 1.5), 3)
    return {"verdict": code, "level": rule.get("level", ""), "message": rule.get("message", ""),
            "condition": rule.get("condition", ""), "offer_monthly": offer,
            "reference": {"p25": p25, "p50": p50, "p75": p75},
            "relative_position_in_iqr": position, "insufficient_data": False, "verify_needed": False}


def minimum_wage_for(city: str) -> Dict[str, Any]:
    """内置月最低工资快照。永远带 verify_needed。"""
    data = load_salary_benchmarks() or {}
    entries = ((data.get("minimum_wage_monthly") or {}).get("entries")) or []
    target = clean_text(city or "", max_length=20).rstrip("市")
    entry = None
    if target:
        entry = next((e for e in entries
                      if target and (target in str(e.get("city", "")) or str(e.get("city", "")) in target)), None)
    if not entry:
        return {"amount": None, "city": city, "found": False, "verify_needed": True,
                "missing": [f"当地最低工资标准（city={city or '未填'}，快照未收录或未提供城市）"],
                "note": "技能包内置快照仅覆盖部分城市，需以当地人社部门公布值核对。"}
    return {"amount": safe_float(entry.get("amount")), "city": entry.get("city", ""),
            "province": entry.get("province", ""), "as_of": entry.get("as_of", ""),
            "source": entry.get("source", ""), "found": True, "verify_needed": True,
            "unit": "元/月", "note": "第一档全日制月最低工资，快照值可能已过期。"}


# ---------------------------------------------------------------------------
# 结构红旗 / 试用期 / 到手反推
# ---------------------------------------------------------------------------

def structure_red_flags(evidence: Sequence[Evidence], offer_text: str = "") -> List[Dict[str, Any]]:
    """命中 benchmarks 里的 8 条结构红旗；文本与风险描述均来自数据文件。"""
    framework = (load_salary_benchmarks() or {}).get("salary_percentile_framework") or {}
    flags = framework.get("structure_red_flags") or {}
    catalog = {str(f.get("pattern", "")): f for f in flags.get("flags") or []}
    corpus: List[Tuple[str, Evidence]] = [(clean_text(offer_text, max_length=1500), None)]
    for item in evidence or []:
        corpus.append((_text(item), item))
    out: List[Dict[str, Any]] = []
    for pattern, keywords in _STRUCTURE_PATTERNS:
        meta = catalog.get(pattern)
        if not meta:
            continue
        hits: List[Dict[str, Any]] = []
        for body, item in corpus:
            low = (body or "").lower()
            for keyword in keywords:
                pos = low.find(keyword.lower())
                if pos < 0:
                    continue
                hits.append({"evidence_id": item.id if item else "user_offer",
                             "keyword": keyword,
                             "context": clean_text(body[max(0, pos - 24):pos + 34], max_length=80)})
                break
        if hits:
            out.append({"pattern": pattern, "risk": meta.get("risk", ""), "severity": meta.get("severity", ""),
                        "hits": hits[:5], "hit_count": len(hits),
                        "legal_basis": ["labor_law_50", "labor_contract_law_20"],
                        "action": "要求把薪酬结构（固定/浮动部分、年终奖、发放形式）写进合同或书面 offer 附件。"})
    return out


def _probation_cap(contract_years: Optional[float]) -> Optional[float]:
    """《劳动合同法》第19条的试用期上限（月）。"""
    term = safe_float(contract_years)
    if not term:
        return None
    if term < 1:
        return 1.0 if term >= 0.25 else 0.0
    if term < 3:
        return 2.0
    return 6.0


def probation_check(evidence: Sequence[Evidence], offer_monthly: Optional[float] = None,
                    city: str = "") -> Dict[str, Any]:
    """试用期合法性核对：长度按第19条、工资下限按第20条。缺输入只标注待核。"""
    signals: List[Dict[str, Any]] = []
    probation_months: List[float] = []
    probation_pay: List[float] = []
    contract_years: List[float] = []
    no_probation_pay = False
    for item in evidence or []:
        body = _text(item)
        match = _PROBATION_TERM_RE.search(body)
        if match:
            value = _to_number(match.group(2))
            if value and 0 < value <= 12:
                probation_months.append(value)
                signals.append({"evidence_id": item.id, "kind": "试用期长度",
                                "context": clean_text(body[max(0, match.start() - 10):match.end() + 20], max_length=80)})
        term = _CONTRACT_TERM_RE.search(body)
        if term:
            value = _to_number(term.group(2))
            if value and 0 < value <= 10:
                contract_years.append(value)
        pay = re.search(r"试用期[^0-9]{0,8}(\d{1,3}(?:\.\d+)?)\s*(k|K|万|元)", body)
        if pay:
            unit = (pay.group(2) or "").lower()
            base = safe_float(pay.group(1)) or 0.0
            amount = base * (10000 if unit == "万" else 1000 if unit == "k" else 1.0)
            if 500 <= amount <= 200_000:
                probation_pay.append(round(amount, 2))
                signals.append({"evidence_id": item.id, "kind": "试用期工资",
                                "context": clean_text(body[max(0, pay.start() - 10):pay.end() + 16], max_length=80)})
        if any(k in body for k in ("试用期无薪", "试用期不发工资", "试岗没有工资", "试用期只发一半")):
            no_probation_pay = True
            signals.append({"evidence_id": item.id, "kind": "试用期无薪/压薪表述", "context": ""})

    checks: List[Dict[str, Any]] = []
    cap = _probation_cap(max(contract_years) if contract_years else None)
    if probation_months:
        longest = max(probation_months)
        if cap is None:
            checks.append({"check": "试用期长度是否超上限", "result": "needs_input",
                           "detail": f"证据显示试用期 {longest:g} 个月，但没有劳动合同期限，无法套用第19条上限。",
                           "needs_input": ["劳动合同期限（几年）"],
                           "legal_basis": ["labor_contract_law_19"]})
        else:
            violation = longest > cap
            checks.append({"check": "试用期长度是否超上限", "result": "violation" if violation else "within_limit",
                           "detail": (f"合同期限约 {max(contract_years):g} 年，第19条上限为 {cap:g} 个月；"
                                      f"证据中的试用期 {longest:g} 个月"
                                      + ("已超上限，超出部分应按已试用期限以约定工资标准支付并可能涉及赔偿。"
                                         if violation else "未超上限（不代表其他条款合规）。")),
                           "limit_months": cap, "observed_months": longest,
                           "legal_basis": ["labor_contract_law_19"]})
    offer_value = safe_float(offer_monthly)
    if probation_pay and offer_value:
        ratio = max(probation_pay) / offer_value if offer_value else None
        if ratio:
            checks.append({"check": "试用期工资 < 约定工资 80%", "result": "violation" if ratio < 0.8 else "within_limit",
                           "detail": f"试用期约 {max(probation_pay):,.0f} 元 / 约定 {offer_value:,.0f} 元 = {ratio:.0%}，"
                                     f"{'低于 80% 下限，违反第20条。' if ratio < 0.8 else '不低于 80%（仍需核对当地最低工资）。'}",
                           "ratio": round(ratio, 3), "legal_basis": ["labor_contract_law_20"]})
    wage = minimum_wage_for(city)
    if probation_pay and wage.get("amount"):
        lowest = min(probation_pay)
        checks.append({"check": "试用期工资 < 当地最低工资",
                       "result": "violation" if lowest < wage["amount"] else "not_below",
                       "detail": (f"试用期最低约 {lowest:,.0f} 元，对照内置最低工资快照 {wage['amount']:,.0f} 元"
                                  f"（{wage.get('as_of', '')}，{wage.get('city', '')}）。"
                                  + ("疑似低于下限，须以当地最新公布值确认。" if lowest < wage["amount"]
                                     else "不低于快照值，不构成合规结论。")),
                       "snapshot": wage, "verify_needed": True,
                       "legal_basis": ["labor_contract_law_20"]})
    if no_probation_pay:
        checks.append({"check": "试用期/试岗无薪", "result": "violation",
                       "detail": "实际提供劳动即建立劳动关系，试用期内必须支付不低于第20条下限的工资，"
                                 "『试用期无薪』『试岗不给钱』不合法。",
                       "legal_basis": ["labor_contract_law_20", "labor_law_50"]})

    missing = []
    if not probation_months and not probation_pay and not no_probation_pay:
        missing.append("试用期约定（长度或工资，证据未给出）")
    if not offer_value:
        missing.append("约定月薪（用于核对试用期工资 80% 下限）")
    if not wage.get("amount"):
        missing.append((wage.get("missing") or ["当地最低工资标准"])[0])
    return {"signals": signals[:8], "checks": checks,
            "observed": {"probation_months": sorted(set(probation_months)),
                         "contract_years": sorted(set(contract_years)),
                         "probation_pay": sorted(set(probation_pay))},
            "insufficient_data": not checks, "missing": missing,
            "legal_basis": ["labor_contract_law_19", "labor_contract_law_20"]}


def _iit_monthly(taxable_monthly: float) -> float:
    """按年度税率表折算月度预扣个税（不含专项附加扣除）。"""
    data = load_salary_benchmarks() or {}
    iit = ((data.get("social_insurance_rates") or {}).get("individual_income_tax")) or {}
    threshold = safe_float(iit.get("threshold")) or 0.0
    taxable = max(0.0, taxable_monthly - threshold)
    annual = taxable * 12.0
    brackets = iit.get("brackets_annual") or []
    rate, quick = 0.03, 0.0
    for bracket in brackets:
        up_to = safe_float(bracket.get("up_to"))
        if up_to is not None and annual <= up_to:
            rate = safe_float(bracket.get("rate")) or 0.0
            quick = safe_float(bracket.get("quick_deduction")) or 0.0
            break
    else:
        if brackets:
            last = brackets[-1]
            rate = safe_float(last.get("rate")) or 0.0
            quick = safe_float(last.get("quick_deduction")) or 0.0
    annual_tax = max(0.0, annual * rate - quick)
    return round(annual_tax / 12.0, 2)


def net_pay_reverse(offer_monthly: Optional[float], stated_net: Optional[float] = None,
                    housing_rate: Optional[float] = None) -> Dict[str, Any]:
    """反推到手并检测「到手高得可疑」——通常意味着社保按最低基数缴或拆分避税。"""
    data = load_salary_benchmarks() or {}
    rates = (data.get("social_insurance_rates")) or {}
    employee_total = safe_float(((rates.get("employee_rates")) or {}).get("total"))
    fund_range = [safe_float(v) for v in (rates.get("housing_fund_rate_range") or [])]
    fund_low = fund_range[0] if len(fund_range) > 0 and fund_range[0] else 0.05
    fund_high = fund_range[1] if len(fund_range) > 1 and fund_range[1] else 0.12
    chosen = safe_float(housing_rate)
    if chosen is None:
        chosen = (fund_low + fund_high) / 2.0
    base = safe_float(offer_monthly)
    result: Dict[str, Any] = {
        "assumptions": {
            "employee_social_insurance_rate": employee_total,
            "housing_fund_rate": round(chosen, 4),
            "housing_fund_rate_range": [fund_low, fund_high],
            "iit_threshold_monthly": ((rates.get("individual_income_tax") or {}).get("threshold")),
            "excludes": "专项附加扣除（子女教育/房贷利息/房租/赡养老人等）与补充公积金，各地口径有差异",
        },
        "verify_needed": True,
    }
    if not base or base <= 0:
        result.update({"estimate": None, "insufficient_data": True,
                       "missing": ["税前月薪（未提供或抽不出来）"]})
        return result
    if employee_total is None:
        result.update({"estimate": None, "insufficient_data": True,
                       "missing": ["社保个人缴纳比例合计（数据文件缺字段）"]})
        return result
    personal = base * employee_total
    fund = base * chosen
    taxable = base - personal - fund
    tax = _iit_monthly(taxable)
    net = round(taxable - tax, 2)
    result["estimate"] = {"gross_monthly": round(base, 2), "social_insurance_personal": round(personal, 2),
                          "housing_fund_personal": round(fund, 2), "individual_income_tax": tax,
                          "net_monthly": net, "net_annual": round(net * 12.0, 2)}
    result["insufficient_data"] = False
    stated = safe_float(stated_net)
    signals: List[Dict[str, Any]] = []
    if stated and stated > 0:
        ratio = stated / net if net else 0.0
        result["stated_net"] = {"value": round(stated, 2), "expected_net": net,
                                "ratio_to_expected": round(ratio, 3)}
        if ratio >= 1.25:
            signals.append({
                "signal": "到手明显高于按足额基数反推的结果",
                "detail": (f"声称到手约 {stated:,.0f} 元，按税前 {base:,.0f} 元足额缴纳反推约 {net:,.0f} 元"
                           f"（{ratio:.0%}）。差额最可能来自社保/公积金按最低基数缴纳，或一部分工资走"
                           "私人账户/现金/报销以规避个税与社保。"),
                "legal_basis": ["social_insurance_law_60", "labor_law_50", "housing_fund_regulation_15"],
                "action": "核对社保个人权益记录单上的缴费基数是否等于实际工资；不一致可向社保经办或 12333 投诉要求补缴。",
                "verify_needed": True,
            })
        elif ratio <= 0.7:
            signals.append({"signal": "到手明显低于反推值",
                            "detail": f"声称到手约 {stated:,.0f} 元，反推约 {net:,.0f} 元，"
                                      "可能存在额外扣款、绩效占比过高或克扣。",
                            "legal_basis": ["labor_law_50", "labor_contract_law_85"],
                            "action": "索要工资条逐项核对扣款依据。", "verify_needed": True})
    result["signals"] = signals
    result["formula"] = "到手 = 税前 - 税前×社保个人比例 - 税前×公积金比例 - 个税(税前-个人缴纳-5000起征)"
    result["note"] = ((rates.get("detection_hints") or [""])[0]) or ""
    return result


def extract_stated_net(evidence: Sequence[Evidence], extra_text: str = "") -> Optional[float]:
    """从证据/用户描述里抽『到手 N』这类税后口径数字。"""
    bodies = [_text(i) for i in evidence or []]
    if extra_text:
        bodies.append(clean_text(extra_text, max_length=1500))
    values: List[float] = []
    for body in bodies:
        for match in _NET_PAY_RE.finditer(body):
            value = safe_float((match.group(2) or "").replace(",", "").replace("，", ""))
            unit = (match.group(3) or "").lower()
            if not value:
                continue
            amount = value * (10000 if unit == "万" else 1000 if unit in ("k", "千") else 1.0)
            if 500 <= amount <= 300_000:
                values.append(round(amount, 2))
        for match in _NET_MONTHLY_RE.finditer(body):
            value = safe_float(match.group(1))
            if value:
                amount = value * 1000
                if 500 <= amount <= 300_000:
                    values.append(round(amount, 2))
    return max(values) if values else None


def cost_of_living(city: str, monthly: Optional[float] = None) -> Dict[str, Any]:
    """跨城市归一只用于排序，系数是粗略值，不能当精算依据。"""
    framework = (load_salary_benchmarks() or {}).get("salary_percentile_framework") or {}
    table = (framework.get("cost_of_living_multiplier") or {})
    values = table.get("values") or {}
    target = clean_text(city or "", max_length=20).rstrip("市")
    multiplier = values.get(target) or values.get("default") or 1.0
    known = target in values
    out: Dict[str, Any] = {
        "city": city, "multiplier": round(float(multiplier), 2),
        "matched_snapshot": known, "baseline": "二线城市 = 1.0",
        "verify_needed": True,
        "note": table.get("note", "") + "（仅供横向排序，不可用于精确计算或谈薪报价）",
    }
    value = safe_float(monthly)
    if value:
        out["adjusted_for_ranking"] = round(value / float(multiplier), 2)
        out["adjusted_note"] = "adjusted_for_ranking = 名义月薪 ÷ 生活成本系数，仅用于不同城市 offer 的粗排。"
    return out


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def analyze(evidence: List[Evidence], offer: Any = None,
            benchmark_samples: Optional[Sequence[Any]] = None, city: str = "", position: str = "",
            years: Optional[Any] = None, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """薪资专项总入口。所有子结论都带出处或缺失说明。"""
    cfg = config or load_config()
    items = list(evidence or [])
    salary_items = [i for i in items if any(k in (i.dimensions or [])
                                            for k in ("wage_arrears", "malicious_layoff", "contract_violation"))] \
        or [i for i in items if re.search(r"薪|工资|待遇", _text(i))]
    parsed_offer = parse_offer(offer)
    signals = collect_salary_signals(items)
    benchmark = build_benchmark(benchmark_samples, ())
    effective_monthly = parsed_offer["monthly_point"] if parsed_offer["parsed"] else None
    wage = minimum_wage_for(city)
    verdict = judge_percentile(effective_monthly, benchmark, wage.get("amount"))
    stated_net = extract_stated_net(salary_items, str(parsed_offer.get("raw") or ""))
    net = net_pay_reverse(effective_monthly, stated_net=stated_net)
    structure = structure_red_flags(salary_items, str(parsed_offer.get("raw") or ""))
    probation = probation_check(salary_items, offer_monthly=effective_monthly, city=city)
    living = cost_of_living(city, effective_monthly)

    missing: List[str] = []
    if not parsed_offer["parsed"]:
        missing.append("offer 薪资金额（未提供或文本中无可核验数字）")
    if benchmark.get("insufficient_data"):
        missing.extend(benchmark.get("missing") or [])
    if not wage.get("amount"):
        missing.extend(wage.get("missing") or [])
    missing.extend([m for m in (probation.get("missing") or []) if m])

    notes = [
        "本模块不含内置岗位薪资行情；分位数完全来自本次输入的样本或用户提供的基准。",
        "最低工资与生活成本系数均为技能包内置快照，均需以官方最新公布值核对（verify_needed=true）。",
        "insufficient_data=true 专指缺少可比薪资样本，此时不输出任何分位数区间；"
        "结构红旗、试用期、到手反推等子结论仍按已抽到的证据独立给出。",
    ]
    if position or years is not None:
        notes.append(f"当前口径：城市={city or '未填'}，岗位={position or '未填'}，年限={years if years is not None else '未填'}；"
                     "换口径需重新收集样本，分位数不可跨岗位复用。")

    scopes: List[str] = []
    if benchmark.get("insufficient_data"):
        scopes.append("benchmark")
    if verdict.get("verdict") is None:
        scopes.append("verdict")
    if not parsed_offer["parsed"]:
        scopes.append("offer")
    if not net.get("estimate"):
        scopes.append("net_pay")
    if probation.get("insufficient_data"):
        scopes.append("probation")
    if not wage.get("amount"):
        scopes.append("minimum_wage")

    return {
        "subject": {"city": city, "position": position, "years": years},
        "offer": parsed_offer,
        "evidence_salary_signals": signals[:12],
        "benchmark": benchmark,
        "verdict": verdict,
        "minimum_wage": wage,
        "structure_red_flags": structure,
        "probation": probation,
        "net_pay": net,
        "cost_of_living": living,
        "insufficient_data": bool(benchmark.get("insufficient_data")),
        "insufficient_scopes": scopes,
        "missing": list(dict.fromkeys(missing)),
        "notes": notes,
        "evidence_count": len(salary_items),
        "evidence_ids": [i.id for i in salary_items],
        "disclaimer": ("薪资结论只对本次输入的岗位/城市/年限口径负责；样本可能来自不同年份与不同职级，"
                       "同名公司或外包岗位薪资口径差异大；分位数不等于个人应得，谈薪请结合书面 offer 与合同条款。"),
    }


__all__ = [
    "analyze", "parse_offer", "collect_salary_signals", "build_benchmark", "judge_percentile",
    "minimum_wage_for", "structure_red_flags", "probation_check", "net_pay_reverse",
    "extract_stated_net", "cost_of_living", "MIN_BENCHMARK_SAMPLES",
]
