"""维度专项检测器：把「命中了关键词」升级成「可核验的结构化事实」。

与 risk_scoring 的分工是硬边界：综合分、维度分、等级、一票否决全部由
`core.risk_scoring.evaluate` 负责，本模块**不重复打分**，只在维度内部抽取细节
（拖欠几个月、赔的是 N 还是 2N、周工时推算到多少、风险载体是哪一种）。

反编造规则（本模块所有函数共同遵守）：
  - 每条 finding 必须带 evidence_id 与 quote，能回指到具体一条证据。
  - 数字抽不出来就是 None / 空列表，并写进 missing，绝不补一个「典型值」。
  - legal_basis 只允许出现 data/legal_reference.json 里真实存在的 id；
    维度定义里引用了但法条库里没有的条号会被丢弃（不展开写死在文本里）。
  - 涉及内置最低工资快照的结论一律带 verify_needed=True。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from models import Evidence, POLARITY_NEG, POLARITY_POS
from text_analysis import dimension_meta, extract_quote
from utils import (
    clean_text, clamp, evidence_text, get_logger, load_config, load_legal_reference, safe_float,
)

logger = get_logger("detectors")

# 13 个负面维度（与 data/risk_taxonomy.json 的 category=negative 一致）。
# 写死是为了让 detect_all 的键顺序稳定，便于 output/ 渲染成固定表格。
NEGATIVE_CODES: Tuple[str, ...] = (
    "wage_arrears", "overtime_996", "abuse_oppression", "malicious_layoff",
    "risk_transfer", "labor_arbitration", "hr_scheme_theft", "fake_recruitment",
    "social_insurance_gap", "contract_violation", "management_chaos",
    "business_risk", "discrimination",
)

# ---------------------------------------------------------------------------
# 法条索引：只承认法条库里真实存在的 id
# ---------------------------------------------------------------------------

_LEGAL_LOADED = False
_LEGAL_INDEX: Dict[str, Dict[str, Any]] = {}

MAX_FINDINGS_DEFAULT = 12


def legal_index() -> Dict[str, Dict[str, Any]]:
    """惰性加载法条库。导入本模块不读文件，避免 MCP 导入期副作用。"""
    global _LEGAL_LOADED
    if _LEGAL_LOADED:
        return _LEGAL_INDEX
    payload = load_legal_reference() or {}
    for article in payload.get("articles") or []:
        if isinstance(article, dict) and article.get("id"):
            _LEGAL_INDEX[str(article["id"])] = article
    _LEGAL_LOADED = True
    return _LEGAL_INDEX


def legal_ids() -> List[str]:
    return sorted(legal_index())


def _legal(*ids: str) -> List[str]:
    """过滤成法条库里存在的 id。宁可不引法条，也不输出编造的条号。"""
    index = legal_index()
    return list(dict.fromkeys(i for i in ids if i and i in index))


def legal_basis_detail(ids: Iterable[str]) -> List[Dict[str, Any]]:
    """把 id 展开成 {id, law, article, summary, practical}，供 output/ 直接渲染脚注。"""
    index = legal_index()
    out = []
    for aid in dict.fromkeys([i for i in (ids or []) if i in index]):
        article = index[aid]
        out.append({
            "id": aid,
            "law": article.get("law", ""),
            "article": article.get("article", ""),
            "topic": article.get("topic", ""),
            "summary": article.get("summary", ""),
            "practical": article.get("practical", ""),
        })
    return out


# ---------------------------------------------------------------------------
# 证据取数
# ---------------------------------------------------------------------------

def texts_of(item: Evidence) -> str:
    return evidence_text(item, max_length=6000)


def items_for(evidence: List[Evidence], code: str, polarity: str = POLARITY_NEG) -> List[Evidence]:
    """取某维度的证据。假定 annotate() 已跑过，dimensions 里不含被否定/弱档命中。"""
    picked = []
    for item in evidence or []:
        if code not in (item.dimensions or []):
            continue
        if polarity and item.polarity != polarity:
            continue
        picked.append(item)
    picked.sort(key=lambda e: -(e.confidence * (e.credibility or e.confidence)))
    return picked


def _strength(item: Evidence) -> float:
    return clamp(item.confidence * (item.credibility or item.confidence), 0.0, 1.0)


def _confidence(items: Sequence[Evidence], cap: Optional[float] = None) -> float:
    if not items:
        return 0.0
    value = max(_strength(i) for i in items)
    if cap is not None:
        value = min(value, cap)
    return round(value, 2)


def _quote_for(item: Evidence, position: int = -1, keyword: str = "") -> str:
    """优先用证据自带引文；命中词不在引文里时按命中位置重截一句。"""
    if not item:
        return ""
    body = texts_of(item)
    if keyword and item.quote and keyword in item.quote:
        return item.quote
    if position < 0 and keyword and body:
        position = body.lower().find(keyword.lower())
    if item.quote and (position < 0 or not body):
        return item.quote
    if position < 0:
        position = 0
    fresh = extract_quote(body, max(0, position), span=40, max_len=180)
    return fresh or item.quote or item.excerpt or ""


def finding(statement: str, detail: str = "", item: Optional[Evidence] = None,
            items: Sequence[Evidence] = (), legal: Sequence[str] = (),
            action_hint: str = "", quote: str = "", confidence: Optional[float] = None,
            position: int = -1, keyword: str = "", extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """统一的 finding 结构。evidence_id 指向主要来源，evidence_ids 覆盖同条结论的全部来源。"""
    primary = item if item is not None else (items[0] if items else None)
    pool = list(items) or ([primary] if primary is not None else [])
    payload: Dict[str, Any] = {
        "statement": clean_text(statement, max_length=160),
        "detail": clean_text(detail, max_length=800),
        "quote": clean_text(quote or _quote_for(primary, position, keyword), max_length=240),
        "evidence_id": primary.id if primary is not None else "",
        "evidence_ids": [i.id for i in pool],
        "platform": (primary.platform or primary.source_type) if primary is not None else "",
        "url": primary.url if primary is not None else "",
        "published_at": primary.published_at if primary is not None else "",
        "matched_term": keyword or "",
        "legal_basis": _legal(*legal),
        "confidence": confidence if confidence is not None else _confidence(pool),
        "action_hint": clean_text(action_hint, max_length=400),
    }
    if extra:
        payload.update(extra)
    return payload


def _result(findings: List[Dict[str, Any]], metrics: Dict[str, Any], items: Sequence[Evidence],
            missing: Optional[Sequence[str]] = None, notes: Optional[Sequence[str]] = None,
            limit: int = MAX_FINDINGS_DEFAULT) -> Dict[str, Any]:
    """打包单维度结果：insufficient_data 只由「有没有 findings」决定，缺什么写进 missing。"""
    keep = findings[:limit] if limit else findings
    return {
        "findings": keep,
        "metrics": metrics or {},
        "insufficient_data": not keep,
        "missing": [m for m in (missing or []) if m],
        "notes": [n for n in (notes or []) if n],
        "evidence_count": len(items or []),
        "evidence_ids": [i.id for i in (items or [])],
        "dropped_findings": max(0, len(findings) - len(keep)),
    }


# ---------------------------------------------------------------------------
# 数字抽取（全部返回 None 而不是抛异常）
# ---------------------------------------------------------------------------

_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
    "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12, "十三": 13, "半": 0.5,
}
_CN_INT_RE = r"(?:\d{1,3}|十一|十二|两|[一二三四五六七八九十])"


def to_int(token: Any) -> Optional[int]:
    text = str(token or "").strip()
    if text.isdigit():
        return int(text)
    value = _CN_NUM.get(text)
    return int(value) if isinstance(value, (int, float)) and float(value).is_integer() else None


def to_number(token: Any) -> Optional[float]:
    return safe_float(token)


_MONTH_RE = re.compile(rf"({_CN_INT_RE})\s*个?月")
_MONTH_UNITS = ("月",)
_ARREARS_HINTS = ("拖欠", "欠", "没发", "未发", "不发", "少发", "克扣", "压", "拖", "未支付", "打款")

_PERCENT_RE = re.compile(r"(\d{1,3})\s*[%％]")
_CHENG_RE = re.compile(r"(一|两|二|三|四|五|六|七|八|九|十)\s*成")
_CUT_HINTS = ("降薪", "减薪", "砍", "压薪", "打折", "腰斩", "少发", "只发", "绩效清零", "调低")
_AMOUNT_HINTS = ("万", "千", "元", "块", "k", "K", "w", "W")


_DATE_SUFFIX = ("开始", "初", "中", "底", "份", "号", "日", "月", "前", "起")
_DATE_PREFIX = ("从", "于", "年", "到", "至", "月份", "公元", "截止")


def months_arrears(text: str) -> List[Dict[str, Any]]:
    """抽拖欠月数。两个约束：附近要有欠薪语义；不能是日历月（「11月开始」不是拖11个月）。"""
    body = text or ""
    out: List[Dict[str, Any]] = []
    for match in _MONTH_RE.finditer(body):
        window = body[max(0, match.start() - 12):match.end() + 12]
        if not any(h in window for h in _ARREARS_HINTS):
            continue
        after = body[match.end():match.end() + 3]
        before = body[max(0, match.start() - 3):match.start()]
        explicit_unit = "个" in match.group(0)          # 「三个月」是时长，「3月」多半是日历月
        if not explicit_unit and (any(after.startswith(x) for x in _DATE_SUFFIX)
                                  or any(x in before for x in _DATE_PREFIX)):
            continue
        months = to_int(match.group(1))
        if months is None or months <= 0 or months > 60:
            continue
        out.append({"months": months, "position": match.start(), "context": clean_text(window, max_length=60)})
    return out


def percent_cuts(text: str) -> List[Dict[str, Any]]:
    """抽降薪幅度百分比。'三成'→30，'腰斩'→50；数字必须在降薪语义附近。"""
    body = text or ""
    out: List[Dict[str, Any]] = []
    for match in _PERCENT_RE.finditer(body):
        window = body[max(0, match.start() - 14):match.end() + 8]
        if not any(h in window for h in _CUT_HINTS):
            continue
        value = to_int(match.group(1))
        if value is None or not (1 <= value <= 90):
            continue
        out.append({"percent": float(value), "position": match.start(), "kind": "numeric",
                    "context": clean_text(window, max_length=60)})
    for match in _CHENG_RE.finditer(body):
        window = body[max(0, match.start() - 14):match.end() + 8]
        if not any(h in window for h in _CUT_HINTS):
            continue
        cheng = to_int(match.group(1))
        if not cheng or cheng > 10:
            continue
        before = body[max(0, match.start() - 4):match.start()]
        # 「只发三成」是发放比例（降七成），「砍了三成」才是降幅，两种说法必须分开换算。
        if any(k in before for k in ("只发", "发到", "发", "按", "剩", "留", "给")):
            percent = max(0.0, (10.0 - float(cheng)) * 10.0)
            kind = "成（按发放比例换算）"
        else:
            percent = float(cheng) * 10.0
            kind = "成"
        if percent <= 0:
            continue
        out.append({"percent": percent, "position": match.start(), "kind": kind,
                    "context": clean_text(window, max_length=60)})
    if "腰斩" in body and not out:
        out.append({"percent": 50.0, "position": body.find("腰斩"), "kind": "腰斩",
                    "context": clean_text(body[max(0, body.find("腰斩") - 10):body.find("腰斩") + 10], max_length=60)})
    return out


_MONEY_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块|人民币|RMB)?")
_UNIT_MULT = {"万": 10000.0, "千": 1000.0, "w": 10000.0, "W": 10000.0, "k": 1000.0, "K": 1000.0}


def money_near(text: str, position: int, radius: int = 26) -> List[float]:
    """在命中位置附近抽金额。没有单位（万/千/元/k）的裸数字一律不采信——
    "拖欠3个月" 里的 3 不是钱。宁可少报也不臆造金额。"""
    body = text or ""
    if not body:
        return []
    window = body[max(0, position - radius):position + radius]
    out: List[float] = []
    for match in _MONEY_RE.finditer(window):
        value = safe_float(match.group(1))
        if value is None or value <= 0:
            continue
        unit = match.group(2)
        if unit:
            amount = value * _UNIT_MULT.get(unit, 1.0)
        else:
            if not any(k in (match.group(0) + window) for k in ("元", "块", "人民币", "RMB")):
                continue
            amount = value
        if amount < 100 or amount > 1e9:
            continue
        out.append(round(amount, 2))
    return out


def format_money(value: Optional[float]) -> str:
    if value is None:
        return ""
    if value >= 10000:
        return f"{value / 10000:.2f} 万元"
    return f"{value:,.0f} 元"


def format_list(values: Sequence[Any]) -> str:
    return "、".join(str(v) for v in values if v not in (None, "", [], {}))


# ---------------------------------------------------------------------------
# 通用「分类扫描器」
# ---------------------------------------------------------------------------

Category = Dict[str, Any]


def scan_categories(items: Sequence[Evidence], table: Sequence[Category],
                    limit_per_category: int = 3, statement_prefix: str = "") -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """按类别关键词表扫描证据，返回 (findings, metrics)。

    metrics 结构：{"categories": {label: 命中条数}, "matched": [{label, evidence_id, keyword}]}
    """
    findings: List[Dict[str, Any]] = []
    categories: Dict[str, int] = {}
    matched: List[Dict[str, Any]] = []
    for entry in table:
        label = entry.get("label", "")
        keywords = [k for k in (entry.get("keywords") or []) if k]
        hits: List[Tuple[Evidence, str, int]] = []
        for item in items:
            body = texts_of(item)
            low = body.lower()
            best: Optional[Tuple[str, int]] = None
            for kw in keywords:
                pos = low.find(kw.lower())
                if pos >= 0 and (best is None or pos < best[1]):
                    best = (kw, pos)
            if best:
                hits.append((item, best[0], best[1]))
        categories[label] = len(hits)
        if not hits:
            continue
        hits.sort(key=lambda t: -_strength(t[0]))
        legal = list(entry.get("legal") or [])
        for item, keyword, position in hits[:limit_per_category]:
            findings.append(finding(
                statement=f"{statement_prefix}{label}",
                detail=entry.get("detail", ""),
                item=item, legal=legal, action_hint=entry.get("action", ""),
                position=position, keyword=keyword,
                extra={"category": label, "verify_needed": bool(entry.get("verify_needed"))},
            ))
            matched.append({"category": label, "evidence_id": item.id, "keyword": keyword})
    metrics = {"categories": categories, "matched": matched,
               "hit_categories": [k for k, v in categories.items() if v]}
    return findings, metrics


def _city_matches(entry_city: str, city: str) -> bool:
    if not entry_city or not city:
        return False
    target = clean_text(city, max_length=20).rstrip("市")
    return bool(target) and (target in entry_city or entry_city in target)


# ---------------------------------------------------------------------------
# 1) wage_arrears 薪酬拖欠压降
# ---------------------------------------------------------------------------

def detect_wage_arrears(evidence: List[Evidence], city: str = "",
                        config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "wage_arrears")
    if not items:
        return _result([], {"arrears_months": None, "amounts_cny": [], "pay_cut_percent": []},
                       items, missing=["该维度无负面证据"])

    limit = int(((config or {}).get("report") or {}).get("max_evidence_per_dimension") or MAX_FINDINGS_DEFAULT)
    findings: List[Dict[str, Any]] = []
    months_found: List[Dict[str, Any]] = []
    amounts: List[float] = []
    cuts: List[float] = []
    missing: List[str] = []

    for item in items:
        body = texts_of(item)
        for hit in months_arrears(body):
            months_found.append({**hit, "evidence_id": item.id})
            findings.append(finding(
                statement=f"拖欠工资约 {hit['months']} 个月",
                detail="《劳动法》第50条要求工资以货币形式按月支付，不得克扣或无故拖欠；"
                       "长期拖欠还可能触及拒不支付劳动报酬的刑事门槛。"
                       f"原文片段：{hit['context']}",
                item=item, legal=["labor_law_50", "labor_contract_law_85", "criminal_law_276_1"],
                position=hit["position"], keyword="",
                action_hint="先做书面催告（邮件/微信留痕）；仍不支付可拨 12333 向劳动监察投诉，"
                            "并可依《劳动合同法》第85条主张加付赔偿金。在职期间追讨欠薪不受一年仲裁时效限制。",
                extra={"months": hit["months"], "verify_needed": False},
            ))
        for hit in percent_cuts(body):
            cuts.append(hit["percent"])
            findings.append(finding(
                statement=f"降薪幅度约 {hit['percent']:.0f}%",
                detail=f"单方降薪需与劳动者协商一致并采用书面形式；"
                       f"以考核/架构调整为名强降，实质是变更劳动合同。原文片段：{hit['context']}",
                item=item, legal=["labor_contract_law_85", "labor_law_50"],
                position=hit["position"], keyword="",
                action_hint="要求出具书面调薪通知并留存；不同意可拒绝签字并按原约定主张差额。",
                extra={"percent": hit["percent"], "cut_kind": hit["kind"]},
            ))
        for keyword in ("拖欠", "欠薪", "克扣", "少发", "不发工资", "提成不发", "年终奖不发", "报销不报"):
            pos = body.find(keyword)
            if pos < 0:
                continue
            for amount in money_near(body, pos):
                amounts.append(amount)
                findings.append(finding(
                    statement=f"涉及欠付金额约 {format_money(amount)}",
                    detail=f"金额来自证据原文：{clean_text(body[max(0, pos - 20):pos + 26], max_length=80)}",
                    item=item, legal=["labor_law_50"], position=pos, keyword=keyword,
                    action_hint="把金额与月份写进仲裁请求；银行流水、工资条、个税APP记录是核对口径。",
                    extra={"amount_cny": amount},
                ))
                break

    only_base = [i for i in items if any(k in texts_of(i) for k in
                                        ("只发基本工资", "工资打折发", "底薪", "绩效清零", "提成不发"))]
    if only_base:
        findings.append(finding(
            statement="实发被压缩为基本工资/绩效清零",
            detail="把约定薪资中的绩效、提成部分随意归零，等于把固定报酬变成公司单方解释的浮动部分，"
                   "同时会拉低社保基数与经济补偿金基数。",
            items=only_base, legal=["labor_law_50", "social_insurance_law_60", "labor_contract_law_47"],
            action_hint="要求提供书面薪酬结构与考核规则；核对社保缴费基数是否按实际工资申报。",
            extra={"category": "薪资结构压降"},
        ))

    split_pay = [i for i in items if any(k in texts_of(i) for k in
                                         ("走私人账户", "现金发一部分", "工资拆分", "以报销名义", "分两张卡"))]
    if split_pay:
        findings.append(finding(
            statement="存在工资拆分发放（私人账户/现金/报销名义）的信号",
            detail="拆分发放会直接压低社保公积金基数与经济补偿金基数，也影响贷款额度认定；"
                   "对劳动者而言举证难度上升。",
            items=split_pay, legal=["labor_law_50", "social_insurance_law_60"],
            action_hint="保留全部到账流水（含私人账户转账记录），以便日后主张实际工资口径。",
            extra={"category": "拆分发放"},
        ))

    min_wage_check = _minimum_wage_signal(items, city)
    if min_wage_check.get("verdict"):
        findings.append(finding(
            statement=min_wage_check["verdict"],
            detail=min_wage_check["detail"],
            items=items, legal=["labor_contract_law_20"],
            action_hint="低于当地最低工资标准的，可向劳动监察投诉并要求补足差额。",
            extra={"verify_needed": True, "minimum_wage": min_wage_check.get("minimum_wage")},
        ))
    elif min_wage_check.get("missing"):
        missing.append(min_wage_check["missing"])

    months_values = [h["months"] for h in months_found]
    metrics = {
        "arrears_months": max(months_values) if months_values else None,
        "arrears_months_all": sorted(set(months_values)),
        "amounts_cny": sorted(set(amounts)),
        "pay_cut_percent": sorted(set(cuts)),
        "split_payment_signal": bool(split_pay),
        "base_salary_only_signal": bool(only_base),
        "minimum_wage_check": min_wage_check,
        "insider_ratio": round(sum(1 for i in items if i.insider) / len(items), 2) if items else 0.0,
    }
    if not months_values:
        missing.append("拖欠月数（证据文本未给出可核验的月数）")
    if not amounts:
        missing.append("涉及金额（证据文本未给出带单位的金额）")
    if not cuts:
        missing.append("降薪幅度（证据文本未给出百分比或成数）")
    return _result(findings, metrics, items, missing=missing, limit=limit)


def _minimum_wage_signal(items: Sequence[Evidence], city: str) -> Dict[str, Any]:
    """用内置最低工资快照做对照。快照标了 verify_needed，因此本函数只给「疑似」，不给定论。"""
    from utils import load_salary_benchmarks  # 延迟导入：避免导入期读文件

    benchmark = load_salary_benchmarks() or {}
    entries = ((benchmark.get("minimum_wage_monthly") or {}).get("entries")) or []
    entry = next((e for e in entries if _city_matches(str(e.get("city", "")), city)), None) if city else None
    if not entry:
        return {"verdict": "", "missing": f"当地最低工资标准（城市未提供或未收录在快照中：city={city or '未填'}）"}

    salaries: List[float] = []
    for item in items:
        body = texts_of(item)
        if not any(k in body for k in ("低于最低工资", "最低工资", "实发", "月薪", "到手", "底薪")):
            continue
        lo, hi = _money_range_from_text(body)
        for value in (lo, hi):
            if value and 500 <= value <= 100000:
                salaries.append(value)
    minimum = safe_float(entry.get("amount"))
    if not salaries or not minimum:
        return {"verdict": "", "minimum_wage": minimum, "city": entry.get("city", ""),
                "missing": "可比较的月薪数字（证据里没写明具体月薪）"}
    lowest = min(salaries)
    if lowest < minimum:
        return {
            "verdict": f"疑似低于当地月最低工资标准（{lowest:,.0f} 元 < {minimum:,.0f} 元）",
            "detail": "对照值为技能包内置快照，可能已过期，需以当地人社部门最新公布标准核对；"
                      "确认为低的，涉嫌违反最低工资制度（内置基准文件的 below_minimum_wage 规则亦作此提示）。",
            "minimum_wage": minimum, "city": entry.get("city", ""),
            "as_of": entry.get("as_of", ""), "source": entry.get("source", ""),
            "monthly_salary": lowest, "verify_needed": True,
        }
    return {"verdict": "", "minimum_wage": minimum, "city": entry.get("city", ""),
            "as_of": entry.get("as_of", ""), "note": "抽到的月薪不低于内置最低工资快照，不构成合规结论。",
            "verify_needed": True}


def _money_range_from_text(text: str) -> Tuple[Optional[float], Optional[float]]:
    from utils import money_range  # 延迟导入保持函数内聚

    return money_range(text or "")


# ---------------------------------------------------------------------------
# 2) overtime_996 超时加班
# ---------------------------------------------------------------------------

def detect_overtime_996(evidence: List[Evidence], city: str = "",
                        config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import overtime_analysis  # 延迟导入：overtime_analysis 复用本模块的工具函数

    items = items_for(evidence, "overtime_996")
    if not items:
        return _result([], {"schedule_types": [], "weekly_hours_estimated": None}, items,
                       missing=["该维度无负面证据"])
    detail = overtime_analysis.analyze(evidence, config=config)
    findings: List[Dict[str, Any]] = []

    for schedule in detail.get("schedules", [])[:6]:
        item = next((i for i in items if i.id == schedule.get("evidence_id")), items[0])
        findings.append(finding(
            statement=f"识别到工作制形态：{schedule.get('label', '')}",
            detail=schedule.get("detail", ""),
            item=item, legal=schedule.get("legal") or ["labor_law_36", "labor_law_41", "supreme_court_996_case"],
            position=-1, keyword=schedule.get("matched", ""),
            action_hint=schedule.get("action", ""),
            extra={"schedule_type": schedule.get("type"), "verify_needed": False},
        ))

    weekly = detail.get("weekly_hours") or {}
    if weekly.get("estimated") is not None:
        estimate = float(weekly["estimated"])
        legal = ["labor_law_36", "labor_law_41"]
        if estimate > 40:
            monthly_ot = weekly.get("monthly_overtime_hours")
            over_36 = isinstance(monthly_ot, (int, float)) and monthly_ot > 36
            legal = legal + (["labor_law_44", "supreme_court_996_case"] if over_36 else ["labor_law_44"])
            statement = f"推算周工时约 {estimate:.1f} 小时，超出标准工时"
            detail_text = (f"推算口径：{format_list(weekly.get('basis') or [])}。"
                           f"{'；'.join(weekly.get('assumptions') or [])}"
                           + (f" 折算月加班约 {monthly_ot:.1f} 小时，超过《劳动法》第41条每月36小时上限。"
                              if over_36 else " 折算月加班未超出《劳动法》第41条每月36小时上限（按推算口径）。"))
            findings.append(finding(
                statement=statement, detail=detail_text, items=items, legal=legal,
                action_hint="导出打卡记录、加班审批单与深夜群消息时间戳；"
                            "超时部分可主张加班费（平时150%/休息日200%/法定休假日300%）。",
                extra={"weekly_hours": estimate, "monthly_overtime_hours": monthly_ot,
                       "exceeds_36h_cap": over_36, "assumptions": weekly.get("assumptions") or []},
            ))
    elif weekly.get("insufficient_data"):
        findings.append(finding(
            statement="识别到加班信号，但无法推算周工时",
            detail="证据文本里没有可核验的上下班时刻或每日工时数字，因此不输出工时估算值。"
                   "可提供打卡记录截图或明确的班次描述后重跑。",
            items=items, legal=["labor_law_36", "labor_law_41"],
            action_hint="向在职者索要具体班次（几点到几点、每周几天），或导出钉钉/企业微信考勤。",
            extra={"insufficient_data": True},
        ))

    pay = detail.get("overtime_pay") or {}
    if pay.get("estimate"):
        estimate = pay["estimate"]
        findings.append(finding(
            statement=f"加班费应得估算：{estimate.get('range_text', '')}",
            detail=estimate.get("detail", ""), items=items,
            legal=["labor_law_44", "labor_contract_law_85"],
            action_hint="以计算基数与实际加班时长为准，仲裁时会要求用人单位提供考勤与工资台账。",
            extra={"formula": pay.get("formula", ""), "inputs_used": estimate.get("inputs_used", {})},
        ))

    unpaid = [i for i in items if any(k in texts_of(i) for k in
                                      ("没有加班费", "不给加班费", "无偿加班", "加班费为零", "义务加班", "不让打卡算加班"))]
    if unpaid:
        findings.append(finding(
            statement="证据指向加班不支付加班费",
            detail="休息日加班可以先安排补休，但工作日延时加班与法定节假日加班必须支付加班费，"
                   "不能以调休替代法定节假日的300%报酬。",
            items=unpaid, legal=["labor_law_44", "labor_contract_law_85", "labor_contract_law_38"],
            action_hint="未足额支付加班费可依《劳动合同法》第38条解除并主张经济补偿，同时向劳动监察投诉。",
            extra={"category": "加班费缺失"},
        ))

    metrics = {
        "schedule_types": [s.get("type") for s in detail.get("schedules", [])],
        "weekly_hours_estimated": (detail.get("weekly_hours") or {}).get("estimated"),
        "monthly_overtime_hours": (detail.get("weekly_hours") or {}).get("monthly_overtime_hours"),
        "exceeds_36h_cap": (detail.get("weekly_hours") or {}).get("exceeds_36h_cap"),
        "overtime_pay_unpaid_signal": bool(unpaid),
        "legal_conclusions": [c.get("conclusion") for c in detail.get("legal_assessment", [])],
        "avoidance_feasible": (detail.get("mitigation") or []),
    }
    missing = [] if findings else ["可核验的工作制描述"]
    return _result(findings, metrics, items, missing=missing,
                   notes=detail.get("notes") or [],
                   limit=int(((config or {}).get("report") or {}).get("max_evidence_per_dimension") or MAX_FINDINGS_DEFAULT))


# ---------------------------------------------------------------------------
# 3) abuse_oppression 欺压与 PUA
# ---------------------------------------------------------------------------

_ABUSE_TABLE: List[Category] = [
    {"label": "辱骂/人格侮辱", "keywords": ["辱骂", "当众骂", "当众羞辱", "侮辱", "骂到哭", "人身攻击", "语言暴力", "贬低"],
     "legal": ["labor_law_96", "labor_contract_law_88", "civil_code_1024"],
     "detail": "公然侮辱劳动者属《劳动法》第96条列举的应受治安处罚行为，情节严重可追刑责；民事上侵害名誉权。",
     "action": "保留录音、群聊截图、在场证人联系方式；可报警并主张人格权侵害赔偿。"},
    {"label": "体罚/变相体罚", "keywords": ["罚站", "罚跑", "罚跪", "体罚", "做俯卧撑", "罚抄", "操场跑圈"],
     "legal": ["labor_law_96", "labor_contract_law_88"],
     "detail": "体罚不是「管理风格」问题，而是《劳动法》第96条明令禁止并可由公安机关处罚的行为。",
     "action": "直接报警（110）并向劳动监察投诉；可同时依《劳动合同法》第38条解除并主张经济补偿。"},
    {"label": "以罚款代管理", "keywords": ["动不动罚款", "罚款名目", "迟到罚款", "罚款500", "罚款1000", "罚钱", "负激励"],
     "legal": ["labor_law_50", "labor_contract_law_85"],
     "detail": "企业对员工的一般性「罚款」缺乏法律授权（1982年《企业职工奖惩条例》已废止），"
                "从工资中直接扣钱易被认定为克扣工资。具体口径请以当地仲裁实践与官方文本核对。",
     "action": "索要罚款制度依据与每次扣款明细，核对工资条；无依据扣款可要求返还。",
     "verify_needed": True},
    {"label": "职场霸凌/冷暴力", "keywords": ["霸凌", "冷暴力", "边缘化", "排挤", "孤立", "不分配工作", "踢出群"],
     "legal": ["labor_contract_law_38"],
     "detail": "长期冷暴力与边缘化常是逼退的前置动作，也可能构成未按约定提供劳动条件。",
     "action": "记录具体事件（时间/在场人/内容），作为被迫解除与后续主张补偿的事实基础。"},
    {"label": "甩锅/让下属背锅", "keywords": ["甩锅", "背锅", "让下属担责", "责任全推", "推卸责任", "出结果你签"],
     "legal": [],
     "detail": "把决策责任推给执行层，通常伴随书面追责与绩效处罚，是风险转嫁的前兆（与 risk_transfer 交叉看）。",
     "action": "重要指令要求文字确认（邮件/群内回复），避免口头担责。"},
    {"label": "PUA/精神打压", "keywords": ["职场PUA", "PUA", "洗脑", "感恩教育", "打鸡血", "否定式管理", "打压式管理", "服从性测试", "狼性文化"],
     "legal": [],
     "detail": "PUA 本身不是法定概念，但常与辱骂、超时加班、无偿加班共同出现，是管理健康的强负面信号。",
     "action": "面试时观察面试官是否贬低候选人；重点核查加班与离职率维度是否同时命中。"},
]

_VIOLENCE_KEYS = ("殴打", "动手打人", "打员工", "暴力", "威胁员工", "恐吓", "拘禁", "限制人身自由",
                  "非法搜身", "锁门", "不让走", "扣留", "搜包")


def detect_abuse_oppression(evidence: List[Evidence], city: str = "",
                           config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "abuse_oppression")
    if not items:
        return _result([], {"behavior_types": []}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _ABUSE_TABLE, statement_prefix="出现行为类型：")

    violence: List[Tuple[Evidence, str]] = []
    liberty: List[Tuple[Evidence, str]] = []
    fines: List[float] = []
    for item in items:
        body = texts_of(item)
        for key in _VIOLENCE_KEYS:
            pos = body.find(key)
            if pos < 0:
                continue
            if key in ("殴打", "动手打人", "打员工", "暴力", "扣留", "搜包"):
                violence.append((item, key))
            if key in ("威胁员工", "恐吓", "拘禁", "限制人身自由", "非法搜身", "锁门", "不让走"):
                liberty.append((item, key))
            for amount in money_near(body, pos):
                fines.append(amount)
                break
        for match in re.finditer(r"(罚款|罚|扣)\s*(\d+(?:\.\d+)?)\s*(元|块|万|千|[kKwW])?", body):
            amount = money_near(body, match.start(), radius=8)
            if amount:
                fines.append(amount[0])

    if violence:
        findings.append(finding(
            statement="涉及暴力或人身侵害，可立即报警",
            detail="《劳动法》第96条明确：以暴力、威胁或非法限制人身自由手段强迫劳动，"
                   "或侮辱、体罚、殴打、非法搜查和拘禁劳动者的，由公安机关对责任人处罚；"
                   "构成犯罪的追究刑责。这不是劳动仲裁能解决的问题，先报警再仲裁。",
            items=[i for i, _ in violence], legal=["labor_law_96", "labor_contract_law_88"],
            keyword=violence[0][1], position=texts_of(violence[0][0]).find(violence[0][1]),
            action_hint="110 报警 + 验伤 + 保留监控与就诊记录；同时可向劳动监察投诉。",
            extra={"report_police": True},
        ))
    if liberty:
        findings.append(finding(
            statement="涉及威胁、恐吓或限制人身自由",
            detail="非法限制人身自由、强迫劳动属治安与刑事范畴，同时也是《劳动合同法》第38条"
                   "劳动者可立即解除且不需预告的情形。",
            items=[i for i, _ in liberty], legal=["labor_law_96", "labor_contract_law_88", "labor_contract_law_38"],
            keyword=liberty[0][1], position=texts_of(liberty[0][0]).find(liberty[0][1]),
            action_hint="确保人身安全优先，离开现场后报警并保留证据；离职可主张经济补偿。",
            extra={"report_police": True},
        ))

    fine_amounts = sorted(set(fines))
    if fine_amounts:
        findings.append(finding(
            statement=f"证据出现扣款/罚款金额（最高约 {format_money(max(fine_amounts))}）",
            detail="罚款与扣款的具体依据与次数需向公司索要书面制度与工资条核对；"
                   "无制度依据的扣款可主张返还。",
            items=items, legal=["labor_law_50", "labor_contract_law_85"],
            action_hint="索取员工手册签收记录与每次扣款事由，核对银行流水。",
            extra={"fine_amounts": fine_amounts, "verify_needed": True},
        ))

    metrics["behavior_types"] = metrics.get("hit_categories", [])
    metrics["involves_violence"] = bool(violence)
    metrics["involves_liberty_restriction"] = bool(liberty)
    metrics["fine_amounts_cny"] = sorted(set(fines))
    metrics["can_report_police"] = bool(violence or liberty)
    missing = [] if findings else ["可归类的行为类型描述"]
    if not fine_amounts:
        missing.append("罚款金额（证据未给出带单位金额）")
    return _result(findings, metrics, items, missing=missing)


# ---------------------------------------------------------------------------
# 4) malicious_layoff 恶意裁员
# ---------------------------------------------------------------------------

_SEVERITY_PATTERN = re.compile(r"(2N|N\+1|N\s*\+\s*1|2\s*倍|\d+\s*倍|经济补偿|赔偿金)")
_NO_PAY_PATTERN = re.compile(r"(不|没|未|拒|拖着|谈崩|不给|拒不)(给|赔|支付|同意|兑现)?[^。，,]{0,6}(N\+1|2N|赔偿|补偿|钱)")


def detect_malicious_layoff(evidence: List[Evidence], city: str = "",
                            config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "malicious_layoff")
    if not items:
        return _result([], {"compensation_forms": []}, items, missing=["该维度无负面证据"])
    findings: List[Dict[str, Any]] = []
    forms: Dict[str, List[str]] = {}

    def record(form: str, item: Evidence, keyword: str, position: int, statement: str,
               detail: str, legal: Sequence[str], action: str) -> None:
        forms.setdefault(form, []).append(item.id)
        findings.append(finding(statement=statement, detail=detail, item=item, legal=legal,
                                action_hint=action, position=position, keyword=keyword,
                                extra={"compensation_form": form}))

    for item in items:
        body = texts_of(item)
        for match in re.finditer(r"2\s*N(?![A-Za-z])|2\s*倍", body):
            record("2N（违法解除赔偿金口径）", item, match.group(0), match.start(),
                   "赔偿争议集中在 2N（违法解除赔偿金）",
                   "用人单位违法解除时，劳动者可要求继续履行，或按《劳动合同法》第87条"
                   "依第47条经济补偿标准的二倍主张赔偿金。",
                   ["labor_contract_law_87", "labor_contract_law_47", "labor_contract_law_48"],
                   "核对解除通知写的理由，若能证明解除违法，可主张 2N；保留解除通知原件与谈话录音。")
            break
        for match in re.finditer(r"N\s*\+\s*1(?!\S{0,2}(给|支付|爽))", body):
            record("N+1", item, match.group(0), match.start(),
                   "出现 N+1 相关争议",
                   "《劳动合同法》第40条的「额外一个月工资」只适用于医疗期满、不能胜任、"
                   "客观情况重大变化三种无过失性辞退，且需提前三十日书面通知或代通知金；"
                   "协商解除与经济性裁员的法定标准是 N（第46、47条）。",
                   ["labor_contract_law_46", "labor_contract_law_47"],
                   "确认公司主张的是哪一种解除路径；把月工资口径（含奖金提成）算清楚再签字。",)
            break
        if _NO_PAY_PATTERN.search(body):
            match = _NO_PAY_PATTERN.search(body)
            record("拒不赔偿", item, match.group(0) if match else "", match.start() if match else -1,
                   "存在拒绝支付补偿/赔偿的信号",
                   "解除或终止劳动合同应依法支付经济补偿；拒付时可依第48条主张违法解除赔偿金。",
                   ["labor_contract_law_46", "labor_contract_law_47", "labor_contract_law_87", "labor_contract_law_85"],
                   "不要在「个人原因离职」的文件上签字——主动辞职通常拿不到经济补偿。")
        if re.search(r"(逼|劝|变相|强制|自己提)\s*[^。，,]{0,4}(离职|辞职|走人|退出|主动辞)", body):
            pos = re.search(r"(逼|劝|变相)", body)
            record("逼退/劝退（变相解除）", item, (pos.group(0) if pos else ""), pos.start() if pos else -1,
                   "出现逼你主动离职的套路",
                   "调岗降薪、边缘化、增加无法完成的工作量以逼人自己辞职，实质规避经济补偿。"
                   "可通过书面「依第38条解除」并说明事由，再主张经济补偿。",
                   ["labor_contract_law_38", "labor_contract_law_46", "labor_contract_law_47"],
                   "拒绝签署「个人原因离职」，改用 EMS/邮件书面通知解除并列明公司违规事实。")
        if re.search(r"(离职证明|退工单|档案|社保关系转移)", body) and re.search(
                r"(不给|不开|拒|卡|拖|迟迟|没开|压着)", body):
            pos = body.find("离职证明")
            record("卡离职证明", item, "离职证明", max(pos, 0),
                   "以不予出具离职证明相要挟",
                   "《劳动合同法》第50条要求解除或终止时出具证明并在十五日内办理档案与社保关系转移；"
                   "违反并造成损害的应承担赔偿责任。",
                   ["labor_contract_law_50"],
                   "书面催告并留痕；因此无法入职新单位造成的工资损失可主张赔偿。")
        if re.search(r"(三期|孕期|怀孕|产期|哺乳期|产假)", body) and re.search(
                r"(裁|辞|退|解除|优化|调岗|降薪|逼)", body):
            pos = max(body.find("怀孕"), body.find("三期"), body.find("哺乳期"), 0)
            record("三期女职工", item, "三期/孕期/哺乳期", pos,
                   "涉及孕期、产期、哺乳期女职工的解除",
                   "《劳动合同法》第42条禁止用人单位依第40、41条解除三期女职工的劳动合同；"
                   "违反即属违法解除，可要求继续履行或主张 2N。",
                   ["labor_contract_law_42", "labor_contract_law_87", "law_on_protection_of_womens_rights_43"],
                   "保留医院证明与解除通知；三期解除案件在实践中通常优先要求恢复劳动关系。")
        if re.search(r"(经济性裁员|裁员(二十|20|一百|上百|大批|全员|整个部门)|裁掉整个)", body):
            has_procedure = any(k in body for k in ("提前三十", "工会", "听取意见", "报告劳动行政", "劳动行政部门"))
            pos = body.find("经济性裁员") if "经济性裁员" in body else max(body.find("裁员"), 0)
            if has_procedure:
                record("经济性裁员程序（证据提及）", item, "经济性裁员/大规模裁员", pos,
                       "证据提及经济性裁员的程序要素",
                       "《劳动合同法》第41条要求：裁减 20 人以上或不足 20 人但占职工总数 10% 以上的，"
                       "需提前三十日向工会或全体职工说明情况、听取意见，并将方案向劳动行政部门报告。",
                       ["labor_contract_law_41", "labor_contract_law_46", "labor_contract_law_47"],
                       "要求公司出示说明记录与向劳动行政部门报告的凭证。")
            else:
                record("经济性裁员（未见程序要素）", item, "经济性裁员/大规模裁员", pos,
                       "出现大规模裁员表述，但证据里没有第41条的程序要素",
                       "《劳动合同法》第41条要求裁减 20 人以上（或占职工总数 10% 以上）时，"
                       "提前三十日向工会或全体职工说明情况、听取意见，并将裁减人员方案向劳动行政部门报告。"
                       "证据未提及不等于程序未履行，需向公司或劳动行政部门核实。",
                       ["labor_contract_law_41"],
                       "向在场同事询问是否有工会说明会与方案报备；无程序的批量解除可能构成违法解除（2N）。",)
        if re.search(r"(末位淘汰|绩效打\s*[CD]|强制分布|考核不达标就)", body):
            pos = max(body.find("末位淘汰"), body.find("强制分布"), 0)
            record("末位淘汰式解除", item, "末位淘汰/绩效强制分布", pos,
                   "以末位淘汰/绩效排名直接辞退",
                   "仅凭绩效排名末位不等同于「不能胜任工作」；即使不能胜任，"
                   "也需经过培训或调整岗位仍不能胜任的程序（第40条），且需支付 N+1 或提前三十日通知。",
                   ["labor_contract_law_46", "labor_contract_law_47"],
                   "要求公司书面说明解除依据与已履行的培训/调岗程序。",)

    metrics = {
        "compensation_forms": sorted(forms),
        "form_evidence_map": {k: sorted(set(v)) for k, v in forms.items()},
        "article_41_procedure": "mentioned" if any(k.startswith("经济性裁员程序") for k in forms)
                                else ("not_mentioned" if any(k.startswith("经济性裁员") for k in forms) else "no_mass_layoff_signal"),
        "third_phase_female": "孕期/产期/哺乳期" in format_list(sorted(forms)),
        "withholding_exit_certificate": "卡离职证明" in format_list(sorted(forms)),
        "layoff_batches": _layoff_batch_hint(items),
    }
    return _result(findings, metrics, items,
                   missing=[] if findings else ["赔偿形态/裁员程序的可核验描述"],
                   notes=["赔偿金额（N/N+1/2N 的具体数额）需要月工资与司龄才能计算，"
                          "本模块不臆造基数；如需估算请提供月平均工资与入职、离职日期。"])


def _layoff_batch_hint(items: Sequence[Evidence]) -> List[Dict[str, Any]]:
    """按发布月份给出裁员批次的粗聚集，供 turnover_analysis 做完整聚类。"""
    buckets: Dict[str, int] = {}
    for item in items:
        if not item.published_at:
            continue
        month = str(item.published_at)[:7]
        if len(month) == 7:
            buckets[month] = buckets.get(month, 0) + 1
    return [{"month": k, "evidence_count": v} for k, v in sorted(buckets.items())]


# ---------------------------------------------------------------------------
# 5) risk_transfer 风险转嫁
# ---------------------------------------------------------------------------

# 法定后果与解除难度只写能从现有法条库支撑的部分；法条库缺的条号不写进 legal_basis。
_RISK_CARRIERS: List[Category] = [
    {"label": "挂名法定代表人", "keywords": ["挂名法人", "让当法人", "当法人", "做法定代表人", "变更法人", "法定代表人变更为你"],
     "legal": [], "verify_needed": True,
     "detail": "法定代表人对外代表公司，被登记后要承担被限高、被强制执行、被列为失信、"
                "甚至被追究单位犯罪直接责任的风险；工商变更需要股东配合，"
                "员工离职后常常无法自行解除登记（解除难度：高）。"
                "具体法律依据请以国家法律法规数据库核对《公司法》相关条文。",
     "action": "★ 拒绝。若已挂名，尽快以书面方式要求公司办理变更，必要时提起「请求变更登记」诉讼，"
               "并向登记机关提交撤销/变更申请。"},
    {"label": "挂名股东/股权代持", "keywords": ["挂名股东", "让员工当股东", "股权代持", "代持股份", "占个股份"],
     "legal": [], "verify_needed": True,
     "detail": "登记股东可能在公司未实缴、抽逃出资或被执行时被封查个人财产、被要求承担出资责任；"
                "退出需其他股东配合并办理变更登记（解除难度：高）。",
     "action": "★ 拒绝。已登记的应要求公司出具代持协议并尽快办理减资/转让变更登记。"},
    {"label": "为员工/公司为员工担保、连带责任", "keywords": ["做担保人", "签担保协议", "连带责任", "无限责任", "保证人", "担保协议"],
     "legal": [], "verify_needed": True,
     "detail": "签字做担保人意味着以个人全部财产对公司债务承担清偿责任，风险无上限且解除需债权人同意"
                "（解除难度：极高）。",
     "action": "★ 拒绝签署任何担保、连带责任的文书；已签的立即咨询律师评估撤销可能。"},
    {"label": "扣押证件", "keywords": ["扣押身份证", "扣身份证", "押证件", "扣押毕业证", "押证书", "扣押学历证", "收走证件"],
     "legal": ["labor_contract_law_9"],
     "detail": "《劳动合同法》第9条明令不得扣押居民身份证等证件、不得要求提供担保或以其他名义收取财物。",
     "action": "当场拒绝并留证；已被扣押的可向劳动监察投诉要求责令退还。"},
    {"label": "押金/保证金/收财物", "keywords": ["交押金", "收押金", "押金", "保证金", "收服装费", "收体检费", "报名费", "扣发工资作保证金"],
     "legal": ["labor_contract_law_9"],
     "detail": "以担保或其他名义向劳动者收取财物属第9条禁止情形，劳动行政部门可责令退还并处罚。",
     "action": "保留收据与转账记录；拨 12333 投诉，可同时申请劳动仲裁要求返还。"},
    {"label": "培训贷/自费培训", "keywords": ["培训贷", "贷款培训", "分期付培训费", "签贷款协议", "交钱培训", "自费培训", "先交钱"],
     "legal": ["labor_contract_law_9", "hr_market_regulation_24"],
     "detail": "以招聘为诱饵签订培训与贷款协议，是「招转培」模式的典型形态：工作没影子、债先背上，"
                "且贷款合同主体是个人，解除难度高（需与金融机构协商并主张合同可撤销）。",
     "action": "★ 直接放弃并保留宣传页与聊天记录；已签的报警并向市场监管、人社部门举报。"},
    {"label": "无偿竞业/全员竞业", "keywords": ["竞业限制不给补偿", "无偿竞业", "全员竞业", "普通岗位签竞业", "应届生也签竞业"],
     "legal": ["labor_contract_law_23", "labor_contract_law_24"],
     "detail": "竞业限制的人员限于高管、高级技术人员和其他负有保密义务的人员，期限不超过二年，"
                "且应在竞业限制期内按月给予经济补偿；对普通岗位全员签署通常难获支持（解除难度：中，"
                "可主张协议对本人不适用或未支付补偿而解除）。",
     "action": "签字前确认是否属于法定可约定人群、补偿标准与期限；未支付补偿满一定期限可请求解除。"},
    {"label": "天价违约金/服务期违约金", "keywords": ["天价违约金", "高额违约金", "违约要赔", "服务期违约金", "签卖身契", "赔偿协议"],
     "legal": ["labor_contract_law_25", "labor_contract_law_23"],
     "detail": "《劳动合同法》第25条：除服务期（第22条）与竞业限制（第23条）两种情形外，"
                "用人单位不得约定由劳动者承担违约金。所谓「提前离职赔偿公司损失」通常无据。",
     "action": "要求在合同里写明违约金依据；已签的可主张该条款无效，但不要口头承诺任何金额。"},
    {"label": "员工垫付/以个人名义借款", "keywords": ["员工垫付", "先垫钱", "垫资", "以个人名义借款", "让员工办信用卡", "自己先充值"],
     "legal": ["labor_contract_law_9"],
     "detail": "让员工垫付推广费、货款或以个人名义借款给公司使用，等于把经营风险与债务转到个人身上；"
                "公司一旦资金链断裂，垫付款与贷款仍由个人承担（解除难度：高）。",
     "action": "拒绝以个人名义承担公司业务款项；确需垫付时保留审批单、发票与用途说明。"},
    {"label": "让员工顶包/签字担责", "keywords": ["顶包", "让员工签字担责", "出事员工担", "责任承诺", "签承诺书", "个人承担损失", "责任转嫁"],
     "legal": [],
     "detail": "以「承诺书」把安全、质量、合规责任推给个人；涉及行政或刑事责任时，"
                "签字者可能被认定为直接责任人员（解除难度：极高）。",
     "action": "★ 拒签任何把法定义务转给个人的承诺书；已被迫签署的保留指示来源证据。"},
]


def detect_risk_transfer(evidence: List[Evidence], city: str = "",
                         config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "risk_transfer")
    if not items:
        return _result([], {"carriers": []}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _RISK_CARRIERS, statement_prefix="风险载体：")

    penalties: List[float] = []
    for item in items:
        body = texts_of(item)
        for match in re.finditer(r"违约金[^。，,]{0,10}?(\d+(?:\.\d+)?\s*[万kK]?)", body):
            amount = safe_float(match.group(1).replace("万", "0000").replace("k", "1000").replace("K", "1000"))
            if amount and amount > 0:
                penalties.append(amount)
    if penalties:
        findings.append(finding(
            statement=f"证据出现违约金数额（最高约 {format_money(max(penalties))}）",
            detail="《劳动合同法》第25条限定只有服务期与竞业限制两种情形可以约定劳动者违约金，"
                   "其余约定的违约金条款通常不获支持。",
            items=items, legal=["labor_contract_law_25"],
            action_hint="签字前要求删除或改为你可接受的口径；已签的保留合同文本，仲裁时主张条款无效。",
            extra={"penalty_amounts_cny": sorted(set(penalties)), "verify_needed": False},
        ))

    difficulty = {"挂名法定代表人": "高", "挂名股东/股权代持": "高", "为员工/公司为员工担保、连带责任": "极高",
                  "培训贷/自费培训": "高", "押金/保证金/收财物": "低（责令退还即可）",
                  "扣押证件": "低（责令退还即可）", "无偿竞业/全员竞业": "中",
                  "天价违约金/服务期违约金": "中", "员工垫付/以个人名义借款": "高",
                  "让员工顶包/签字担责": "极高"}
    hit_labels = metrics.get("hit_categories", [])
    metrics["carriers"] = hit_labels
    metrics["release_difficulty"] = {k: difficulty.get(k, "未评估") for k in hit_labels}
    metrics["irreversible_carrier_present"] = any(
        k in hit_labels for k in ("挂名法定代表人", "挂名股东/股权代持",
                                  "为员工/公司为员工担保、连带责任", "让员工顶包/签字担责"))
    metrics["veto_dimension"] = bool(dimension_meta("risk_transfer").get("veto"))
    missing = [] if findings else ["风险载体的具体形式描述"]
    if not penalties:
        missing.append("违约金数额（证据未给出具体金额）")
    return _result(findings, metrics, items, missing=missing)


# ---------------------------------------------------------------------------
# 6) labor_arbitration 仲裁涉诉
# ---------------------------------------------------------------------------

_CASE_COUNT_RE = re.compile(r"(\d{1,4}|几十|上百|数十|百余|多)\s*(起|件|宗|条|个|次)\s*(劳动仲裁|仲裁|官司|劳动争议|开庭公告|诉讼)?")
_CLAUSE_MAP = [
    ("劳动报酬/欠薪", ("劳动报酬", "欠薪", "工资", "拖欠工资")),
    ("加班费", ("加班费", "延时加班", "休息日加班")),
    ("经济补偿/赔偿金", ("经济补偿", "赔偿金", "N+1", "2N", "解除")),
    ("社会保险争议", ("社保", "社会保险", "公积金")),
    ("确认劳动关系", ("确认劳动关系", "事实劳动关系")),
    ("工伤待遇", ("工伤", "职业病")),
    ("竞业限制", ("竞业限制", "竞业")),
    ("劳动合同订立/二倍工资", ("二倍工资", "未签劳动合同", "双倍工资")),
]

_ENFORCEMENT_FLAGS = [
    ("失信被执行人", ["失信被执行人", "失信被执行", "失信"]),
    ("被执行人", ["被执行人", "被列为执行", "强制执行"]),
    ("限制消费", ["限制消费", "限高"]),
    ("经营异常名录", ["经营异常名录", "经营异常"]),
    ("严重违法失信名单", ["严重违法失信", "重大劳动保障违法", "欠薪黑名单"]),
    ("股权冻结", ["股权冻结"]),
    ("行政处罚", ["行政处罚"]),
    ("拒不支付劳动报酬", ["拒不支付劳动报酬"]),
]


def detect_labor_arbitration(evidence: List[Evidence], city: str = "",
                            config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "labor_arbitration")
    if not items:
        return _result([], {"estimated_cases": None, "case_clauses": []}, items,
                       missing=["该维度无负面证据（注意：未查到仲裁记录 ≠ 没有劳动纠纷）"])
    findings: List[Dict[str, Any]] = []
    counts: List[int] = []
    clauses: Dict[str, List[str]] = {}
    flags: Dict[str, List[str]] = {}

    for item in items:
        body = texts_of(item)
        match = _CASE_COUNT_RE.search(body)
        if match:
            raw = match.group(1)
            value = to_int(raw)
            if value is None:
                value = {"几十": 30, "数十": 30, "百余": 100, "上百": 100, "多": None}.get(raw)
            if isinstance(value, int) and value > 0:
                counts.append(value)
                findings.append(finding(
                    statement=f"证据提及约 {value} 起仲裁/诉讼案件",
                    detail=f"数字来自原文：{clean_text(body[max(0, match.start() - 12):match.end() + 12], max_length=80)}。"
                           "注意：这是证据自述的量级，需用裁判文书网/企查查开庭公告逐条核验后才能定案数。",
                    item=item, legal=["labor_dispute_mediation_arbitration_law_2"],
                    position=match.start(), keyword=match.group(0),
                    action_hint="用公司全称在「中国裁判文书网 + 中国执行信息公开网 + 国家企业信用信息公示系统」交叉核对。",
                    extra={"stated_case_count": value, "verify_needed": True},
                ))
        for label, keys in _CLAUSE_MAP:
            for key in keys:
                pos = body.find(key)
                if pos >= 0:
                    clauses.setdefault(label, []).append(item.id)
                    break
        for label, keys in _ENFORCEMENT_FLAGS:
            for key in keys:
                pos = body.find(key)
                if pos >= 0:
                    flags.setdefault(label, []).append(item.id)
                    findings.append(finding(
                        statement=f"出现{label}相关记录",
                        detail=_enforcement_detail(label),
                        item=item, legal=_enforcement_legal(label), position=pos, keyword=key,
                        action_hint=_enforcement_action(label),
                        extra={"enforcement_flag": label},
                    ))
                    break

    for label, ids in clauses.items():
        uniq = list(dict.fromkeys(ids))
        findings.append(finding(
            statement=f"案由分布中出现：{label}",
            detail="案由直接反映用工问题集中在哪个环节；劳动报酬与违法解除类占比高，"
                   "说明问题是结构性的而非个案。",
            items=[i for i in items if i.id in uniq],
            legal=["labor_dispute_mediation_arbitration_law_2"],
            action_hint="追索劳动报酬、经济补偿等小额争议（不超过当地月最低工资 12 个月金额）可争取一裁终局。",
            extra={"clause": label, "evidence_count": len(uniq)},
        ))

    dated = [i for i in items if i.published_at]
    yearly: Dict[str, int] = {}
    for item in dated:
        year = str(item.published_at)[:4]
        yearly[year] = yearly.get(year, 0) + 1

    trend = ""
    if len(dated) >= 3:
        from risk_scoring import dimension_trend  # 延迟导入：复用既有趋势算法，不重写打分

        recent_days = int(((config or {}).get("scoring") or {}).get("recent_days") or 180)
        trend = dimension_trend("labor_arbitration", items, recent_days=recent_days)

    findings.append(finding(
        statement="仲裁时效提示",
        detail="《劳动争议调解仲裁法》第27条：仲裁时效一年，自知道或应当知道权利被侵害之日起计算；"
               "劳动关系存续期间因拖欠劳动报酬发生争议的，不受一年限制，但劳动关系终止后应在终止之日起一年内提出。"
               "加班费通常按一年时效掌握，所以要在职就开始存证据。",
        items=items, legal=["labor_dispute_mediation_arbitration_law_27"],
        action_hint="离职后一年内必须申请仲裁；时效内的欠薪、经济补偿、加班费一次性列全请求项。",
    ))

    metrics = {
        "estimated_cases": max(counts) if counts else None,
        "stated_case_counts": sorted(set(counts)),
        "case_clauses": sorted(clauses),
        "enforcement_flags": sorted(flags),
        "has_dishonest_record": any(k in flags for k in ("失信被执行人", "严重违法失信名单")),
        "has_restriction_on_consumption": "限制消费" in flags,
        "yearly_evidence_counts": yearly,
        "trend": trend or "unknown",
        "dated_evidence": len(dated),
        "undated_evidence": len(items) - len(dated),
    }
    missing = []
    if not counts:
        missing.append("案件数量（证据未给出可核验的量词数字）")
    if not clauses:
        missing.append("案由分布（证据未写明争议类型）")
    if len(dated) < 3:
        missing.append("年度趋势（带日期的证据不足 3 条）")
    return _result(findings, metrics, items, missing=missing)


def _enforcement_detail(label: str) -> str:
    return {
        "失信被执行人": "已被人民法院纳入失信被执行人名单，说明有生效法律文书确定的给付义务未履行。",
        "被执行人": "存在进入强制执行程序的案件，公司对员工的给付义务可能长期得不到履行。",
        "限制消费": "单位或法定代表人被限制高消费，通常与未履行生效裁判相关。",
        "经营异常名录": "市场监管部门列入经营异常，常见于登记信息不实或未按期公示年报。",
        "严重违法失信名单": "被市场监管或人社部门列入严重违法失信，属官方背书的负面记录。",
        "股权冻结": "股东股权被司法冻结，常伴随债务纠纷，公司治理与付款能力都可能受影响。",
        "行政处罚": "存在行政处罚记录，需看处罚事由是否与用工、社保、安全生产相关。",
        "拒不支付劳动报酬": "涉嫌拒不支付劳动报酬罪：以转移财产、逃匿等方法逃避支付或有能力支付而不支付，"
                            "数额较大且经政府有关部门责令支付仍不支付。",
    }.get(label, "")


def _enforcement_legal(label: str) -> Sequence[str]:
    # 法条库没有对应条目的（如失信名单的民诉法依据）保持空列表，
    # 由 _legal() 统一过滤，确保输出里不出现库外条号。
    return {
        "拒不支付劳动报酬": ["criminal_law_276_1"],
        "失信被执行人": [],
    }.get(label, [])


def _enforcement_action(label: str) -> str:
    if label in ("失信被执行人", "被执行人", "限制消费", "股权冻结"):
        return "在中国执行信息公开网按公司全称核验案号与金额，作为判断付款能力的直接依据。"
    if label == "拒不支付劳动报酬":
        return "涉及欠薪且经责令仍不支付的，可向公安机关报案并向劳动监察投诉。"
    if label in ("经营异常名录", "严重违法失信名单", "行政处罚"):
        return "在国家企业信用信息公示系统核验处罚决定文号、事由与是否已修复。"
    return "到官方渠道核验记录真实性，避免用二手截图定论。"


# ---------------------------------------------------------------------------
# 7) hr_scheme_theft 套取面试者方案
# ---------------------------------------------------------------------------

_THEFT_FORMS: List[Category] = [
    {"label": "面试要求提交方案/策划", "keywords": ["面试让做方案", "面试要求提交方案", "面试让写运营方案", "先出方案再谈offer", "面试作业"],
     "legal": ["copyright_law_3", "anti_unfair_competition_law_9"],
     "detail": "以面试考察为名索取可直接执行的方案，成果往往被直接采用而不必发 offer。",
     "action": "只交脱敏的思路框架与过往公开作品；核心数据、报价、供应商名单不给。"},
    {"label": "无偿试稿/骗稿", "keywords": ["试稿不给钱", "无偿试稿", "骗稿", "白嫖创意", "免费方案"],
     "legal": ["copyright_law_3"],
     "detail": "创作作品的自然人是作者，著作权归属不因「当面试作业」而转移；未约定许可范围时对方无权商用。",
     "action": "交付时写明「仅供面试评估，未经授权不得使用」，并保留带时间戳的原稿与沟通记录。"},
    {"label": "无偿试岗/试工", "keywords": ["无偿试岗", "试工不给钱", "先干一周不给钱", "免费劳动力", "白干三天", "试用期无薪", "考察期无薪"],
     "legal": ["labor_law_50", "labor_contract_law_20"],
     "detail": "只要实际提供了劳动并接受管理，就已建立劳动关系，「试岗/试工」不是免付工资的法定理由；"
                "试用期工资不得低于约定工资的 80% 且不低于当地最低工资。",
     "action": "要求书面确认试岗期间的报酬与工时；已无偿干过的保留排班、成果与考勤证据可主张报酬。"},
    {"label": "笔试题即真实业务需求", "keywords": ["笔试题就是实际业务", "面试题是真实需求", "让你解决他们的真实问题", "笔试让写代码上线"],
     "legal": ["anti_unfair_competition_law_9"],
     "detail": "题目是公司在推进中的真实项目时，笔试答案本身就有商业价值，属于低成本套取思路。",
     "action": "识别信号：题目带真实品牌名/内部数据/上线时间要求。可拒绝或只做方法论层面的作答。"},
    {"label": "作品集/创意被实际使用", "keywords": ["方案被用了", "拿走我的方案", "方案直接上线", "创意被抄", "作品集被拿去用", "代码被用了"],
     "legal": ["copyright_law_3", "anti_unfair_competition_law_9"],
     "detail": "已实际使用是套取行为成立的直接证据，可主张著作权侵权或不正当竞争。",
     "action": "做使用比对（截图+时间戳），书面要求停止使用并赔偿；平等就业权之外此类可直接向法院起诉，不须仲裁前置。"},
    {"label": "要求带客户/带资源入职", "keywords": ["面试让带客户", "带资源", "把手上的客户带过来", "带供应商"],
     "legal": ["anti_unfair_competition_law_9"],
     "detail": "索取原单位客户与供应商信息，可能把候选人推向侵犯商业秘密的位置，风险由个人承担。",
     "action": "★ 拒绝提供前雇主非公开客户信息；此类要求本身就是合规风险的红旗。"},
]


def detect_hr_scheme_theft(evidence: List[Evidence], city: str = "",
                          config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "hr_scheme_theft")
    if not items:
        return _result([], {"forms": [], "actually_used": False}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _THEFT_FORMS, statement_prefix="套取形式：")

    used = [i for i in items if any(k in texts_of(i) for k in
                                    ("被用", "已上线", "直接上线", "拿去用", "采用了", "用了我的", "已在用", "变成公司产品"))]
    metrics["actually_used"] = bool(used)
    metrics["forms"] = metrics.get("hit_categories", [])

    deliverables: List[str] = []
    for item in items:
        body = texts_of(item)
        for kind in ("方案", "设计稿", "代码", "策划", "报告", "运营计划", "作品集", "课件"):
            if kind in body and kind not in deliverables:
                deliverables.append(kind)
    metrics["deliverable_kinds"] = deliverables

    findings.append(finding(
        statement="著作权归属提示：面试作业的成果权默认归创作者",
        detail="《著作权法》规定创作作品的自然人是作者；未签订书面转让或许可合同、"
               "也未约定「为完成工作任务创作」的，公司不因收到方案而获得使用权。"
               "因此对方「用了就是他的」是不成立的。",
        items=items, legal=["copyright_law_3"],
        action_hint="交付时加一句书面授权范围的声明；发现被使用后，可先固定证据再主张停止侵害与赔偿。",
    ))

    metrics["low_confidence_note"] = (
        "套取方案的证据多来自面试者单方转述，缺少交付物与使用比对的，结论置信度会明显下降。"
        if any(i.source_type == "user_input" for i in items) else "")

    missing = [] if metrics["forms"] else ["套取形式的具体描述"]
    if not used:
        missing.append("是否已实际使用（证据未显示成果被采用）")
    return _result(findings, metrics, items, missing=missing)


# ---------------------------------------------------------------------------
# 8) fake_recruitment 虚假招聘
# ---------------------------------------------------------------------------

_FAKE_FORMS: List[Category] = [
    {"label": "挂岗不招/常年挂岗", "keywords": ["挂岗不招", "长期挂着", "常年有效", "招满还挂着", "永远在招聘", "骗简历", "储备简历", "岗位不存在"],
     "legal": ["hr_market_regulation_24", "network_recruitment_regulation_15"],
     "detail": "招聘信息应当真实合法。长期挂岗常见目的：收简历储备、刷活跃度、收集市场情报、给在职者制造危机感。",
     "action": "在平台内举报并要求下架；同时看该岗位是否连续多季出现在同一公司名下。"},
    {"label": "薪资虚标", "keywords": ["薪资虚标", "薪资造假", "高薪诱饵", "8千写成2万", "薪资与实发不符", "写的和实际不一样"],
     "legal": ["hr_market_regulation_24"],
     "detail": "基本劳动报酬是招聘信息应当真实的内容之一；虚标区间通常意味着最终 offer 会大幅缩水。",
     "action": "谈薪时要求把数字与结构写进书面 offer；只给区间的按区间下限判断。"},
    # 只收钱≠招转培：招转培必须是「以招转为名目让求职者掏钱培训」，故此处只认自费/交钱类说法，
    # 单纯的「培训费」金额放到下面的「以招聘名义收费」分类里识别。
    {"label": "招转培", "keywords": ["招转培", "招聘转培训", "面试变培训", "交钱培训", "先交钱", "培训贷", "贷款培训",
                                    "自费培训", "交培训费", "培训费自理", "入职先培训", "岗前培训收费"],
     "legal": ["hr_market_regulation_24", "labor_contract_law_9"],
     "detail": "以招聘为诱饵转成收费培训甚至贷款，求职者未获得劳动给付却背上债务，属高风险一票否决形态。",
     "action": "★ 立即退出并报警；向人社部门与市场监管部门举报，保留协议与付款记录。"},
    {"label": "传销/拉人头", "keywords": ["传销", "拉人头", "发展下线", "交会费", "买产品才能入职"],
     "legal": [],
     "detail": "以发展下线、按人头计酬为特征的招聘涉嫌组织、领导传销活动，属刑事范畴。"
                "法条库未收录对应条文，此处不写条号，请以官方渠道核对《禁止传销条例》与刑法相关规定。",
     "action": "★ 不要签署任何文件、不要付款；直接报警并向市场监管部门举报（涉及人身安全优先撤离现场）。",
     "verify_needed": True},
    {"label": "以招聘名义收费", "keywords": ["收中介费", "收服装费", "指定医院体检费", "报名费", "收押金", "工服费", "办卡费",
                                        "培训费", "实训费", "资料费", "建档费", "收培训费"],
     "legal": ["labor_contract_law_9"],
     "detail": "用人单位不得以担保或其他名义向劳动者收取财物；指定医院高额体检、工服费、培训/实训费都是典型违规收费。",
     "action": "拒绝付款并保留收费要求原文；向劳动监察投诉要求责令退还。"},
    {"label": "岗位与实际不符", "keywords": ["岗位与描述不符", "挂羊头卖狗肉", "面试变推销", "实际做的是", "入职后换成", "招聘引流", "加微信卖课"],
     "legal": ["hr_market_regulation_24"],
     "detail": "工作内容、工作地点、招聘条件等招聘信息应真实；到岗内容与JD严重偏离即属虚假招聘信号。",
     "action": "入职前用书面形式确认岗位职责与汇报线；被诱导做销售的，可作为举报材料。"},
]

_FEE_RE = re.compile(r"(中介费|服装费|体检费|报名费|押金|培训费|实训费|资料费|工服费|办卡费|会费)[^。，,]{0,8}?(\d+(?:\.\d+)?\s*[万kK]?)?")


def detect_fake_recruitment(evidence: List[Evidence], city: str = "",
                           config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "fake_recruitment")
    if not items:
        return _result([], {"forms": [], "fees_cny": []}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _FAKE_FORMS, statement_prefix="虚假形式：")
    metrics["forms"] = metrics.get("hit_categories", [])

    fees: List[float] = []
    for item in items:
        body = texts_of(item)
        for match in _FEE_RE.finditer(body):
            amount = money_near(body, match.start(), radius=12)
            if amount:
                fees.append(amount[0])
    if fees:
        findings.append(finding(
            statement=f"证据出现向求职者收费的金额（最高约 {format_money(max(fees))}）",
            detail="用人单位向劳动者收取财物为《劳动合同法》第9条所禁止，劳动行政部门可责令限期退还并处罚款。",
            items=items, legal=["labor_contract_law_9"],
            action_hint="拒绝支付；已支付的要求出具收据并保留转账记录，向劳动监察投诉要求退还。",
            extra={"fee_amounts_cny": sorted(set(fees))},
        ))

    channels = ["招聘平台内举报（要求下架并记录举报回执）", "当地人社局/12333 举报虚假招聘与违规收费",
                "公安机关报案（传销、诈骗、拒不支付劳动报酬）"]
    if "招转培" in metrics["forms"] or "传销/拉人头" in metrics["forms"]:
        channels.append("向市场监管部门举报（培训收费、传销）")
    metrics["report_channels"] = channels
    metrics["veto_relevant"] = any(f in metrics["forms"] for f in ("招转培", "传销/拉人头"))

    missing = [] if metrics["forms"] else ["虚假形式的具体描述"]
    if not fees:
        missing.append("收费金额（证据未给出带单位的金额）")
    return _result(findings, metrics, items, missing=missing,
                   notes=["未检出虚假招聘信号不等于岗位真实，建议对照在招时长与 JD 落差自查。"])


# ---------------------------------------------------------------------------
# 9) social_insurance_gap 社保公积金
# ---------------------------------------------------------------------------

_INSURANCE_FORMS: List[Category] = [
    {"label": "完全未缴", "keywords": ["不交社保", "没有社保", "不缴社保", "不给交社保", "不交五险一金", "没有公积金", "不缴公积金"],
     "legal": ["social_insurance_law_58", "social_insurance_law_60", "labor_contract_law_38", "housing_fund_regulation_15"],
     "detail": "用工之日起三十日内应办理社保登记并按时足额缴纳；未缴可直接依《劳动合同法》第38条解除并主张经济补偿。",
     "action": "向社保费征收机构/税务与公积金管理中心举报要求补缴（不需先仲裁）；离职主张补偿需走仲裁。"},
    {"label": "试用期不缴", "keywords": ["试用期不交社保", "转正才交社保", "转正后交社保", "前三个月不交"],
     "legal": ["social_insurance_law_58", "labor_contract_law_38"],
     "detail": "试用期也是劳动关系存续期间，「入职满X月再缴」没有法律依据。",
     "action": "查社保缴纳起始月是否等于入职当月；差额月份可要求补缴。"},
    {"label": "按最低基数缴", "keywords": ["按最低基数", "社保基数按最低", "基数不对", "未足额缴纳", "公积金比例最低"],
     "legal": ["social_insurance_law_60", "housing_fund_regulation_15"],
     "detail": "缴费基数应按本人上年度月平均工资申报（在当地上下限范围内）。压低基数会同时减少"
                "养老金积累、公积金余额与经济补偿金的计算口径争议空间。",
     "action": "对比个税APP年度收入与社保基数，差异明显时可要求补缴并向征收机构举报。"},
    {"label": "签自愿放弃社保承诺书", "keywords": ["自愿放弃社保", "放弃社保承诺书", "签承诺书不交社保", "社保折现到工资", "以补贴名义替代社保"],
     "legal": ["social_insurance_law_60", "labor_contract_law_38"],
     "detail": "缴纳社保是法定强制义务，个人「自愿放弃」的承诺不免除单位义务；"
                "把社保折现进工资也不能替代缴费，且折现部分通常随时可被停发。",
     "action": "★ 保留承诺书与工资条；即使签过，仍可要求补缴，但折现部分可能需要退回，先算清再决定。"},
    {"label": "挂靠第三方/异地缴纳", "keywords": ["社保挂靠第三方", "异地缴纳社保", "第三方代缴", "挂靠人力公司缴"],
     "legal": ["social_insurance_law_58"],
     "detail": "参保主体与用工主体不一致会影响工伤认定、购房购车资格与医保报销，"
                "挂靠代缴还可能被认定为虚构参保。",
     "action": "核实参保单位名称是否与劳动合同主体一致；不一致的要求书面说明并承担相应损失。"},
    {"label": "商业险替代社保", "keywords": ["商业险代替社保", "只买意外险", "雇主责任险代替", "商业保险替代"],
     "legal": ["social_insurance_law_58", "social_insurance_law_60"],
     "detail": "商业意外险不能替代工伤保险，发生重大工伤时赔付口径差距极大。",
     "action": "确认是否依法参加工伤保险；未参加时工伤待遇由用人单位按法定标准全额承担。"},
    {"label": "五险一金不全", "keywords": ["五险一金不全", "只有五险没有一金", "没有公积金"],
     "legal": ["housing_fund_regulation_15"],
     "detail": "住房公积金应按《住房公积金管理条例》办理缴存登记并按时足额缴存，"
                "公积金管理中心可责令限期缴存。",
     "action": "到当地公积金管理中心投诉要求补缴；注意补缴通常有时效限制，越早越好。"},
]


def detect_social_insurance_gap(evidence: List[Evidence], city: str = "",
                               config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "social_insurance_gap")
    if not items:
        return _result([], {"forms": [], "waiver_signed": False}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _INSURANCE_FORMS, statement_prefix="缴纳形态：")
    metrics["forms"] = metrics.get("hit_categories", [])
    body_all = "\n".join(texts_of(i) for i in items)
    metrics["waiver_signed"] = any(k in body_all for k in ("自愿放弃", "放弃社保承诺书", "签承诺书"))
    metrics["fund_gap"] = "公积金" in body_all
    metrics["affected_labor_law_38"] = True
    metrics["remedy_channel"] = "社保费征收机构/税务 + 住房公积金管理中心举报（可责令补缴，无需先仲裁）"
    return _result(findings, metrics, items, missing=[] if metrics["forms"] else ["缴纳形态的具体描述"])


# ---------------------------------------------------------------------------
# 10) contract_violation 合同违规
# ---------------------------------------------------------------------------

_PROBATION_MAX_BY_TERM = (
    (lambda t: 3 <= t < 12, 1),
    (lambda t: 12 <= t < 36, 2),
    (lambda t: t >= 36, 6),
)

_CONTRACT_FORMS: List[Category] = [
    {"label": "未签/拖延签书面劳动合同", "keywords": ["不签合同", "没签劳动合同", "不签劳动合同", "拖延签合同", "只签三方不签劳动合同"],
     "legal": ["labor_contract_law_10", "labor_contract_law_82"],
     "detail": "已建立劳动关系未同时订立书面合同的，应自用工之日起一个月内订立；"
               "超过一个月不满一年未订立的，依第82条每月支付二倍工资。",
     "action": "保留入职通知、考勤与工资流水以证明用工起始日；二倍工资主张受一年仲裁时效限制，尽早提出。"},
    {"label": "阴阳合同/合同与实际不符", "keywords": ["阴阳合同", "合同与实际不符", "两份合同", "合同写最低工资", "薪资不写进合同", "口头约定不入合同"],
     "legal": ["labor_contract_law_10", "labor_law_50"],
     "detail": "把真实薪资藏在合同之外（口头/微信承诺），日后主张工资差额与补偿基数时举证困难。",
     "action": "要求把薪资结构、绩效口径、年终奖写入合同或附件；保留 offer 与沟通记录作为补充证据。"},
    {"label": "空白合同", "keywords": ["空白合同", "让签空白合同", "先签字后补内容"],
     "legal": ["labor_contract_law_10"],
     "detail": "在空白文本上签字等于放弃对关键条款的确认权，事后填写内容难以推翻。",
     "action": "★ 拒签或逐页拍照留证；已签的要求提供完整文本并核对是否被改动。"},
    {"label": "不给员工合同文本", "keywords": ["不给合同", "合同不给员工留存", "合同由公司保管", "不给劳动合同"],
     "legal": ["labor_contract_law_10"],
     "detail": "劳动合同文本应由双方各持一份，拒不交付使劳动者无法核对条款。",
     "action": "书面索要并注明日期；仲裁时用人单位仍须提供合同文本，举证责任在其一方。"},
    {"label": "劳务合同/外包替代", "keywords": ["劳务合同代替劳动合同", "签劳务协议", "假外包真用工", "劳务派遣规避", "被迫签外包", "假派遣"],
     "legal": ["labor_contract_law_10", "labor_contract_law_38"],
     "detail": "名为劳务/外包、实际接受考勤与业务管理的，可能被认定为事实劳动关系或与派遣单位的关系；"
                "但维权成本与举证难度显著上升（法条库未收录劳务派遣具体条文，口径请核对官方文本）。",
     "action": "识别关键区别：是否考勤、是否受管理、是否有固定岗位。已签外包的要求说明用工主体与社保缴纳主体。",
     "verify_needed": True},
    {"label": "单独签试用期合同", "keywords": ["单独签试用期合同", "先签试用期", "试用期合同"],
     "legal": ["labor_contract_law_19"],
     "detail": "试用期包含在劳动合同期限内；仅约定试用期的，试用期不成立，该期限即为劳动合同期限。",
     "action": "要求签署完整劳动合同并在其中约定试用期。"},
]


def detect_contract_violation(evidence: List[Evidence], city: str = "",
                             config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "contract_violation")
    if not items:
        return _result([], {"forms": [], "probation_months": None}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _CONTRACT_FORMS, statement_prefix="合同违规形态：")

    probation_months: List[int] = []
    probation_salary_ratio: List[float] = []
    for item in items:
        body = texts_of(item)
        for match in re.finditer(rf"试用期[^。，,]{{0,6}}?({_CN_INT_RE})\s*个?月", body):
            value = to_int(match.group(1))
            if value and 1 <= value <= 12:
                probation_months.append(value)
                legal = ["labor_contract_law_19"]
                if value > 6:
                    findings.append(finding(
                        statement=f"试用期约定约 {value} 个月，超出法定上限",
                        detail="《劳动合同法》第19条：三个月以上不满一年，试用期不超过一个月；"
                               "一年以上不满三年，不超过二个月；三年以上固定期限及无固定期限，不超过六个月。"
                               "证据里没有合同期限，故只能标注超六个月必然违法，其余需按期限核对。",
                        item=item, legal=legal, position=match.start(), keyword=match.group(0),
                        action_hint="要求按合法上限纠正；超期已履行的部分可主张按转正工资补足差额。",
                        extra={"probation_months": value, "verify_needed": True},
                    ))
                else:
                    findings.append(finding(
                        statement=f"试用期约定约 {value} 个月，是否合法取决于合同期限",
                        detail="第19条按合同期限分档限定试用期上限（1/2/6 个月）。"
                               "本次证据未给出合同期限，因此不下违法结论。",
                        item=item, legal=legal, position=match.start(), keyword=match.group(0),
                        action_hint="把劳动合同期限与试用期一起核对；若为一年期合同却约定三个月试用期即违法。",
                        extra={"probation_months": value, "needs_input": "劳动合同期限"},
                    ))
        for match in re.finditer(r"试用期[^。，,]{0,8}?(?:工资|薪资|底薪)[^。，,]{0,6}?(\d{1,2})\s*%|试用期[^。，,]{0,6}(?:打|按)\s*(\d{1,2})折", body):
            raw = match.group(1) or str(int(match.group(2)) * 10) if match.group(2) else None
            ratio = safe_float(raw)
            if ratio is None:
                continue
            percent = ratio if match.group(1) else ratio
            try:
                percent = float(match.group(1)) if match.group(1) else float(match.group(2))
            except (TypeError, ValueError):
                continue
            probation_salary_ratio.append(percent)
            if percent < 80:
                findings.append(finding(
                    statement=f"试用期工资约为约定工资的 {percent:.0f}%，低于 80% 下限",
                    detail="《劳动合同法》第20条：试用期工资不得低于本单位相同岗位最低档工资或"
                           "劳动合同约定工资的 80%，并不得低于用人单位所在地最低工资标准。",
                    item=item, legal=["labor_contract_law_20"], position=match.start(), keyword=match.group(0),
                    action_hint="要求补足差额；同时核对试用期是否低于当地最低工资（内置快照需再核实）。",
                    extra={"probation_salary_percent": percent},
                ))
                break

    metrics["forms"] = metrics.get("hit_categories", [])
    metrics["probation_months"] = max(probation_months) if probation_months else None
    metrics["probation_months_all"] = sorted(set(probation_months))
    metrics["probation_salary_percent"] = sorted(set(probation_salary_ratio))
    metrics["probation_legality"] = (
        "over_six_months_definitely_illegal" if any(v > 6 for v in probation_months)
        else ("needs_contract_term" if probation_months else "unknown"))
    missing = []
    if probation_months and not any(v > 6 for v in probation_months):
        missing.append("劳动合同期限（判定试用期是否超档的必要输入）")
    if not metrics["forms"]:
        missing.append("合同违规形态的具体描述")
    return _result(findings, metrics, items, missing=missing)


# ---------------------------------------------------------------------------
# 11) management_chaos 管理混乱
# ---------------------------------------------------------------------------

_CHAOS_TABLE: List[Category] = [
    {"label": "决策摇摆/朝令夕改", "keywords": ["朝令夕改", "制度天天变", "拍脑袋", "战略摇摆", "说变就变", "频繁改方向"],
     "legal": [], "detail": "决策不稳定会直接转成无效加班与返工，也是绩效争议的上游原因。",
     "action": "面试问「最近一次方向调整是怎么发生、如何通知到执行层」。"},
    {"label": "流程缺失", "keywords": ["没有流程", "流程混乱", "全靠人肉", "没制度", "制度形同虚设"],
     "legal": [], "detail": "缺少流程意味着责任边界靠口头，出问题容易被推到执行者身上。",
     "action": "关键节点要求书面确认；观察是否有需求评审、验收、变更留痕。"},
    {"label": "权责不清/多头领导", "keywords": ["权责不清", "多头领导", "没人管", "不知道听谁的", "好几个领导", "互相推诿"],
     "legal": [], "detail": "多头指挥是背锅与考核争议的高发结构。",
     "action": "入职前确认汇报线与考核人是谁，写进邮件。"},
    {"label": "人事动荡", "keywords": ["频繁换领导", "高管频繁变动", "一年换一批", "组织架构频繁调整", "总监走了", "领导换人"],
     "legal": [], "detail": "管理层高频更替通常伴随战略中断与裁员，需与 malicious_layoff、business_risk 交叉验证。",
     "action": "看参保人数变化与在招岗位是否长期挂岗。"},
    {"label": "内斗/派系", "keywords": ["内斗", "派系", "站队", "政治斗争", "办公室政治"],
     "legal": [], "detail": "派系文化下绩效与晋升更多看关系而非结果。",
     "action": "问清团队成立时长、上一任为什么离开。"},
    {"label": "任人唯亲/裙带", "keywords": ["裙带", "关系户", "任人唯亲", "晋升看关系", "亲戚", "老板的人"],
     "legal": [], "detail": "晋升通道被关系占据，专业成长与调薪空间受限。",
     "action": "核对职级体系是否公开、有无书面晋升标准。"},
    {"label": "考核随意", "keywords": ["考核标准随时变", "指标随便改", "临时加指标", "绩效强制分布", "打分看领导"],
     "legal": [], "detail": "考核规则可单方更改时，绩效工资部分实际处于无保障状态，与 wage_arrears 联动。",
     "action": "要求书面考核规则与申诉渠道；保留每期指标原文。"},
    {"label": "形式主义/汇报文化", "keywords": ["汇报文化", "PPT文化", "开会多", "形式主义", "周报日报", "留痕"],
     "legal": [], "detail": "大量无效汇报会挤占产出时间并延长工时，常与 overtime_996 同时命中。",
     "action": "问实际工时构成与日报周报耗时。"},
]


def detect_management_chaos(evidence: List[Evidence], city: str = "",
                           config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "management_chaos")
    if not items:
        return _result([], {"types": []}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _CHAOS_TABLE, statement_prefix="混乱表现：")
    metrics["types"] = metrics.get("hit_categories", [])
    metrics["severity_note"] = "管理混乱属组织健康度信号（权重 medium），不是违法事实；" \
                              "它的价值在于解释其他维度为什么会发生。" if findings else ""
    for item in findings:
        item["legal_basis"] = _legal()  # 该维度无法条库依据，明确留空而不是引用不相干条文
    return _result(findings, metrics, items, missing=[] if findings else ["混乱表现的具体描述"])


# ---------------------------------------------------------------------------
# 12) business_risk 经营风险
# ---------------------------------------------------------------------------

_BUSINESS_TABLE: List[Category] = [
    {"label": "欠薪/发不出工资", "keywords": ["发不出工资", "拖欠供应商", "欠房租", "欠物业费", "欠费", "回款困难"],
     "legal": ["labor_law_50", "criminal_law_276_1"],
     "detail": "对外欠款与对内欠薪往往同源；若经责令支付仍不支付且数额较大，可能构成拒不支付劳动报酬罪。",
     "action": "先看劳动监察与法院执行记录，再决定是否入职。"},
    {"label": "资金链/现金流问题", "keywords": ["资金链断裂", "现金流断裂", "现金流紧张", "融资失败", "对赌失败"],
     "legal": ["criminal_law_276_1"],
     "detail": "现金流问题会先反映在报销周期、提成兑现与年终奖上。",
     "action": "把「高提成/高年终奖」折价看待；谈判时要求书面兑付条件。"},
    {"label": "跑路/实控人失联", "keywords": ["跑路", "老板跑路", "实控人失联", "被限高", "被抓", "出境不归", "办公室搬空"],
     "legal": ["criminal_law_276_1"],
     "detail": "以转移财产、逃匿等方式逃避支付劳动报酬是刑事风险的直接表现。",
     "action": "★ 立即报警并申请财产保全方向的法律援助；不再投入任何劳动或垫资。"},
    {"label": "破产/清算/注销", "keywords": ["破产清算", "破产重整", "破产", "清算", "注销", "吊销", "被吊销营业执照", "停业整顿"],
     "legal": [],
     "detail": "进入破产或注销程序时，职工债权虽在优先顺位，但受偿率取决于资产状况。"
                "（法条库未收录《企业破产法》相关条文，顺位规则请以官方文本核对。）",
     "action": "核实登记状态与是否已有清算组；已停业的应尽快申报债权。",
     "verify_needed": True},
    {"label": "股权/资产被冻结查封", "keywords": ["股权冻结", "资产查封", "账户冻结", "被强制执行"],
     "legal": [],
     "detail": "账户被冻结会直接影响工资与报销的支付能力。",
     "action": "到中国执行信息公开网与公示系统核对冻结记录时间与范围。",
     "verify_needed": True},
    {"label": "税务问题", "keywords": ["欠税公告", "重大税收违法", "偷税漏税", "被税务局"],
     "legal": [],
     "detail": "税务违法与「工资拆分避税」常互为表里，会连带影响社保基数与个人个税记录。",
     "action": "核对个税APP申报主体与实际发薪主体是否一致。",
     "verify_needed": True},
    {"label": "业务收缩/关店", "keywords": ["业务全线收缩", "关店潮", "裁员关店", "行业下行", "客户流失", "缩编"],
     "legal": [],
     "detail": "业务收缩通常先带来结构性裁员（第41条程序要求），再看赔偿是否到位。",
     "action": "关注裁员是否履行第41条程序，与 malicious_layoff 维度交叉。"},
    {"label": "大量开庭公告", "keywords": ["大量开庭公告", "开庭公告多", "官司缠身", "涉诉"],
     "legal": ["labor_dispute_mediation_arbitration_law_2"],
     "detail": "开庭公告数量是付款能力与合规水位的粗筛指标，需逐条看案由与对手方。",
     "action": "区分劳动仲裁、买卖合同、借款纠纷的占比，判断是资金问题还是用工问题。"},
]


def detect_business_risk(evidence: List[Evidence], city: str = "",
                        config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "business_risk")
    if not items:
        return _result([], {"signals": [], "veto_flags": []}, items,
                       missing=["该维度无负面证据（工商信息未采集时更应标注为未核验）"])
    findings, metrics = scan_categories(items, _BUSINESS_TABLE, statement_prefix="经营风险信号：")
    metrics["signals"] = metrics.get("hit_categories", [])
    metrics["veto_flags"] = [s for s in metrics["signals"] if s in
                             ("跑路/实控人失联", "破产/清算/注销", "股权/资产被冻结查封")]
    metrics["veto_dimension"] = bool(dimension_meta("business_risk").get("veto"))
    metrics["registry_note"] = "以上判断来自文本证据，未核验国家企业信用信息公示系统的登记状态；" \
                              "正式结论前应以公示系统为准。" if findings else ""
    return _result(findings, metrics, items, missing=[] if findings else ["经营状态的可核验描述"])


# ---------------------------------------------------------------------------
# 13) discrimination 就业歧视
# ---------------------------------------------------------------------------

_DISCRIMINATION_TABLE: List[Category] = [
    {"label": "性别限制", "keywords": ["只要男生", "限男性", "不要女生", "女性勿扰", "男士优先", "男女不同酬"],
     "legal": ["employment_promotion_law_3", "employment_promotion_law_27", "law_on_protection_of_womens_rights_43", "hr_market_regulation_24"],
     "detail": "除国家规定的不适合妇女的工种或岗位外，不得以性别为由拒绝录用；"
               "招录环节不得限定男性或规定男性优先。",
     "action": "截图保留招聘信息原文，可向人社部门举报，也可向法院主张平等就业权（不需仲裁前置）。"},
    {"label": "婚育询问/查孕", "keywords": ["查婚育计划", "问什么时候生孩子", "入职查婚育", "体检查孕", "要求提供婚育证明", "已婚已育优先", "未婚不要"],
     "legal": ["law_on_protection_of_womens_rights_43", "employment_promotion_law_27"],
     "detail": "招录时不得进一步询问或调查女性求职者的婚育情况，不得把妊娠测试作为入职体检项目。",
     "action": "记录提问人与问题原文；体检表被要求加做孕检的，保留体检项目清单。"},
    {"label": "年龄卡限", "keywords": ["年龄卡35", "35岁以上不要", "只要应届", "卡年龄", "35岁以内", "不超过35"],
     "legal": ["employment_promotion_law_3"],
     "detail": "年龄限制在招聘中常见，法律上对「年龄歧视」的救济不如性别歧视明确，"
                "但无合理岗位依据的一刀切限制可作为就业公平争议主张。",
     "action": "此项更多用于判断组织文化；主张权利前先评估当地司法口径。",
     "verify_needed": True},
    {"label": "学历/第一学历歧视", "keywords": ["非985不要", "第一学历歧视", "只要双一流", "不看往届", "卡学历", "只要全日制"],
     "legal": [],
     "detail": "学历门槛本身不违法，但与「同工不同酬、晋升限制」绑定时会放大不公平；"
                "法条库未收录对应条文，此处不写条号。",
     "action": "用作公司文化与制度成熟度的判断依据。"},
    {"label": "地域歧视", "keywords": ["地域歧视", "不要某省人", "本地户口优先", "外地不要"],
     "legal": ["employment_promotion_law_3", "hr_market_regulation_24"],
     "detail": "不得因民族、种族、性别、宗教信仰等不同受歧视；地域性排除条件属招聘信息真实性与公平性问题。",
     "action": "保留招聘信息原文并可向人社部门举报。"},
    {"label": "健康/乙肝歧视", "keywords": ["歧视乙肝", "查乙肝", "健康证卡", "携带者不要"],
     "legal": ["employment_promotion_law_3"],
     "detail": "对传染病病原携带者的录用限制有明确政策取向，入职检查项目应受限制。",
     "action": "核对入职体检项目是否包含被禁止的检测项；保留体检单。",
     "verify_needed": True},
    {"label": "三期/产假报复", "keywords": ["怀孕就辞退", "三期被裁", "产假就调岗", "哺乳期边缘化"],
     "legal": ["labor_contract_law_42", "law_on_protection_of_womens_rights_43"],
     "detail": "孕期、产期、哺乳期不得依第40、41条解除；产假后调岗边缘化属变相解除路径。",
     "action": "优先要求恢复劳动关系；同时可主张工资差额。"},
]


def detect_discrimination(evidence: List[Evidence], city: str = "",
                          config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    items = items_for(evidence, "discrimination")
    if not items:
        return _result([], {"types": []}, items, missing=["该维度无负面证据"])
    findings, metrics = scan_categories(items, _DISCRIMINATION_TABLE, statement_prefix="歧视类型：")
    metrics["types"] = metrics.get("hit_categories", [])
    metrics["direct_litigation_available"] = any(
        t in metrics["types"] for t in ("性别限制", "婚育询问/查孕", "地域歧视", "健康/乙肝歧视"))
    metrics["note"] = "平等就业权纠纷可直接向法院起诉，不以劳动仲裁为前置（见维权路径 rank 6 的说明）。" \
        if metrics["direct_litigation_available"] else ""
    return _result(findings, metrics, items, missing=[] if findings else ["歧视条件的具体描述"])


# ---------------------------------------------------------------------------
# 一站式入口
# ---------------------------------------------------------------------------

DETECTORS: Dict[str, Callable[[List[Evidence], str, Optional[Dict[str, Any]]], Dict[str, Any]]] = {
    "wage_arrears": detect_wage_arrears,
    "overtime_996": detect_overtime_996,
    "abuse_oppression": detect_abuse_oppression,
    "malicious_layoff": detect_malicious_layoff,
    "risk_transfer": detect_risk_transfer,
    "labor_arbitration": detect_labor_arbitration,
    "hr_scheme_theft": detect_hr_scheme_theft,
    "fake_recruitment": detect_fake_recruitment,
    "social_insurance_gap": detect_social_insurance_gap,
    "contract_violation": detect_contract_violation,
    "management_chaos": detect_management_chaos,
    "business_risk": detect_business_risk,
    "discrimination": detect_discrimination,
}


def detect_all(evidence: List[Evidence], city: str = "",
               config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """对 13 个负面维度跑专项检测。只做维度内深挖，不产出分数（分数交给 risk_scoring）。"""
    cfg = config or load_config()
    by_dimension: Dict[str, Dict[str, Any]] = {}
    summary: List[Dict[str, Any]] = []
    legal_union: List[str] = []
    missing_evidence_codes: List[str] = []

    for code in NEGATIVE_CODES:
        detector = DETECTORS.get(code)
        if detector is None:
            continue
        try:
            result = detector(list(evidence or []), city=city, config=cfg)
        except Exception as exc:  # 单个检测器异常不应毁掉整份报告
            logger.exception("维度 %s 检测异常", code)
            result = {"findings": [], "metrics": {}, "insufficient_data": True,
                      "missing": [f"检测器异常：{type(exc).__name__}"], "notes": [],
                      "evidence_count": 0, "evidence_ids": [], "dropped_findings": 0}
        meta = dimension_meta(code) or {}
        result["code"] = code
        result["name"] = meta.get("name", code)
        result["severity"] = meta.get("severity", "")
        result["veto"] = bool(meta.get("veto"))
        by_dimension[code] = result
        if result["insufficient_data"]:
            missing_evidence_codes.append(code)
        findings = result.get("findings") or []
        legal_union.extend([i for f in findings for i in (f.get("legal_basis") or [])])
        top = findings[0] if findings else None
        summary.append({
            "code": code,
            "name": result["name"],
            "insufficient_data": result["insufficient_data"],
            "findings_count": len(findings),
            "evidence_count": result.get("evidence_count", 0),
            "top_statement": top["statement"] if top else "",
            "action_hint": top["action_hint"] if top else "",
            "missing": result.get("missing") or [],
        })

    flagged = [s["code"] for s in summary if s["findings_count"] > 0]
    return {
        "by_dimension": by_dimension,
        "summary": summary,
        "flagged_dimensions": flagged,
        "insufficient_dimensions": missing_evidence_codes,
        "legal_basis": legal_basis_detail(dict.fromkeys(legal_union)),
        "evidence_total": len(evidence or []),
        "dimensions_checked": len(NEGATIVE_CODES),
        "known_negative_codes": list(NEGATIVE_CODES),
        "note": "本模块只给结构化事实，不重复计算维度分与综合分；"
                "评分请看 core.risk_scoring.evaluate 的输出。",
    }


__all__ = [
    "NEGATIVE_CODES", "DETECTORS", "detect_all", "finding", "items_for", "texts_of",
    "legal_index", "legal_ids", "legal_basis_detail", "scan_categories",
    "months_arrears", "percent_cuts", "money_near", "format_money", "to_int",
]
