"""单位类型识别：把"背调对象是哪一类单位"变成可核对的显式结论。

为什么必须有这一层：同一句证据在不同单位性质下的含义相反。
"社保按最低基数缴"在工厂是普遍违法、在央企多半是派遣/子公司口径差异、
在事业单位几乎一定指向编外岗位；"很少劳动仲裁"对机关是统计口径问题
（人事争议不进劳动争议裁判文书），不能当成"用工规范"的证据。
所以识别不出类型时可以降级为通用企业口径，但**不能不标类型**。

识别纪律（与项目其他部分一致）：
- 只认字面信号，命中什么写什么；分数表示信号强度，不表示"确信是国企"。
- 结构后缀（局/医院/学院/协会…）与前缀名号（中X、国X）冲突时，取信号更强的那个，
  并把另一个放进 alternatives 供报告提示。
- 认不出就返回 unknown，绝不猜。名称里出现"中国/国/集团"不等于国有，
  真央企/真国企要靠出资人穿透，本层只给 identity_flags 提醒，不下结论。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from utils import (
    clean_text, encode_query, get_logger, load_json_asset,
    load_salary_benchmarks, render_template,
)

logger = get_logger("unit_types")

ASSET = "unit_types.json"
UNKNOWN = "unknown"
_CACHE: Optional[Dict[str, Any]] = None

FAMILY_LABELS = {
    "public": "体制内/国有",
    "market": "体制外市场单位",
    "mixed": "公私混合或身份随岗位而变",
}

#: 结构后缀按"形态确定度"分两档：能定死形态的（医院/学院/协会/支行/项目部…）强，
#: 万金油后缀（中心/所/院/公司/厂）弱一档，避免把"交付中心"读成事业单位。
_SUFFIX_FORMS: List[Tuple[str, str, float]] = [
    (r"(人民政府|委员会|党委|党组|纪委|监察委员会|组织部|宣传部|统战部|政法委)$", "gov_agency", 0.72),
    (r"(法院|检察院)$", "gov_agency", 0.72),
    (r"(税务局|海关|海事局|管理局|监管局|监督管理局)$", "gov_agency", 0.7),
    (r"(局|厅|委|办)$", "gov_agency", 0.66),
    (r"(卫生院|保健院|医院|门诊部|诊所|疾控中心|急救中心|血液中心)$", "hospital", 0.72),
    (r"(大学|学院|学校|中学|小学|幼儿园|附中|附小|校区)$", "school", 0.72),
    (r"(协会|学会|联合会|促进会|商会|基金会|研究会|校友会|联会|同业公会)$", "ngo_association", 0.72),
    (r"(银行|支行|分行|信用社|农商行|村镇银行)$", "financial_institution", 0.7),
    (r"(证券|期货|信托|消费金融|网络小贷|保险代理)$", "financial_institution", 0.66),
    (r"(项目部|指挥部|工程处|施工队|劳务队)$", "construction", 0.72),
    (r"(工作室|工作坊|有限合伙|个人独资)$", "startup_studio", 0.68),
    (r"(站点|配送站|前置仓|直播基地)$", "platform_gig", 0.68),
    (r"(经营部|商行|商店|档口|门店|便利店|加盟店)$", "micro_business", 0.68),
    (r"(研究所|研究院|检测中心|评价中心|服务中心|信息中心|技术中心|数据中心|管理中心|档案馆|图书馆|博物馆|文化馆|气象台|地震台)$", "public_institution", 0.66),
    (r"(厂区|工业园|科技园|制造厂|工厂)$", "factory", 0.6),
    (r"(中心|站|所|院|台|馆|队)$", "public_institution", 0.5),
    (r"(有限责任公司|股份有限公司|有限公司|公司)$", "private_company", 0.55),
]
_COMPILED_SUFFIX = [(re.compile(pat), code, float(score))
                    for pat, code, score in _SUFFIX_FORMS]

#: 行业词只能给出弱提示：行业≠单位性质（有国有控股的制造企业，也有民办的学校）。
_INDUSTRY_HINTS: Dict[str, str] = {
    "制造业": "factory", "电子": "factory", "半导体": "factory", "汽车": "factory",
    "化工": "factory", "机械": "factory", "家电": "factory", "服装": "factory",
    "建筑": "construction", "市政": "construction", "房地产": "construction",
    "教育培训": "school", "教育": "school", "医疗": "hospital", "医药": "hospital",
    "生物": "hospital", "金融": "financial_institution", "银行": "financial_institution",
    "证券": "financial_institution", "保险": "financial_institution",
    "快递": "platform_gig", "物流": "platform_gig",
}

#: 用工身份词：用户经常直接说出身份，这一层比单位类型更能决定风险结构。
IDENTITY_TERMS: List[Tuple[str, str, str]] = [
    ("行政编", "公务员（行政编制）", "public"),
    ("参公", "参照公务员法管理", "public"),
    ("事业编", "事业编制", "public"),
    ("实名编制", "事业编制（实名）", "public"),
    ("备案制", "备案制/控制总量（非实名编）", "mixed"),
    ("员额制", "员额制（非实名编）", "mixed"),
    ("控制总量", "控制总量备案制", "mixed"),
    ("编制", "自称在编（需核验公告与编办登记）", "mixed"),
    ("人才派遣", "劳务派遣", "dispatch"),
    ("劳务派遣", "劳务派遣", "dispatch"),
    ("派遣", "派遣/外包（需看合同主体）", "dispatch"),
    ("外包", "业务外包", "dispatch"),
    ("人力资源服务", "人力资源/派遣外包主体（劳动关系归属需穿透）", "dispatch"),
    ("小时工", "临时工/小时工", "dispatch"),
    ("日结", "日结零工", "dispatch"),
    ("返费", "中介承诺返费", "dispatch"),
    ("临时工", "临时聘用", "dispatch"),
    ("临聘", "临时聘用", "dispatch"),
    ("编外", "编外聘用", "dispatch"),
    ("自聘", "单位自聘（非编）", "dispatch"),
    ("校聘", "校聘（非编）", "dispatch"),
    ("人事代理", "人事代理（非编）", "dispatch"),
    ("代课", "代课教师（非编）", "dispatch"),
    ("规培", "住院医师规范化培训学员", "training"),
    ("专培", "专科医师规范化培训", "training"),
    ("见习", "见习/实习", "training"),
    ("实习", "实习", "training"),
    ("顶岗", "顶岗实习", "training"),
    ("学徒", "学徒（可能无劳动合同）", "training"),
    ("众包", "平台众包（无合同）", "gig"),
    ("专送", "平台专送（与承包商签）", "gig"),
    ("个体工商户", "个体工商户身份（经营者个人担责）", "gig"),
    ("个体户", "个体工商户身份（经营者个人担责）", "gig"),
    ("承揽", "承揽/合作协议（非劳动关系）", "gig"),
    ("合作协议", "合作协议（是否劳动关系待认）", "gig"),
    ("经纪人约", "经纪/合作约（主播类）", "gig"),
    ("代理人", "保险代理（多为委托关系）", "gig"),
    ("合伙人", "名为合伙（劳动关系待认）", "gig"),
    ("期权", "含期权/股权承诺", "equity"),
    ("股权", "含股权承诺", "equity"),
    ("公益性岗位", "公益性岗位", "dispatch"),
]

#: 分支机构/下属实体的形态词：签约主体与用工地点常常不一致。
_BRANCH_PATTERNS: List[Tuple[str, str]] = [
    (r"(中国|集团|总公司).{0,12}(分公司|分部|办事处)$", "分公司/办事处"),
    (r"(分公司|分部|办事处|联络处)$", "分公司/办事处"),
    (r"(子公司|控股|参股)$", "子公司/参股企业"),
    (r"(项目部|指挥部|工程处|项目部)$", "项目部"),
    (r"(支行|分行|网点|营业厅|营业部)$", "分支网点"),
    (r"(院区|分院|门诊部|社区卫生服务中心)$", "院区/分支"),
    (r"(校区|分校|附属学校|附中|附小)$", "校区/分校"),
    # 中心/站点/基地 单独出现时往往是主体本身（杭州市疾病预防控制中心、外卖配送站点），
    # 只有前面还挂着一个母公司/总部名号时才叫分支机构。
    (r"(公司|集团|总公司|工厂|银行|医院|大学|学院|研究院)[^（(]{0,12}(事业部|中心|站点|前置仓|基地)$", "事业部/基地"),
]
_COMPILED_BRANCH = [(re.compile(pat), label) for pat, label in _BRANCH_PATTERNS]

#: 名号前缀只作弱信号：出现"中国/国/中字头"必须做出资人穿透才能认定国有。
_STATE_NAME_RE = re.compile(r"^(中国|国[新机电水银建]|中铁|中建|中电|中石|中油|中车|中建材|中化|中粮)")


def load_unit_types() -> Dict[str, Any]:
    """读取单位类型知识库；缺失时返回空骨架，让上层降级为通用口径而不是崩。"""
    global _CACHE
    if _CACHE is None:
        payload = load_json_asset(ASSET)
        if not payload or not payload.get("types"):
            logger.warning("%s 缺失或为空，单位类型识别降级为 unknown", ASSET)
            payload = {"types": [], "families": {}}
        _CACHE = payload
    return _CACHE


def reset_cache_for_test(payload: Optional[Dict[str, Any]] = None) -> None:
    """测试注入用。"""
    global _CACHE, _PLACE_CACHE, _POOL_CACHE
    _CACHE = payload
    _PLACE_CACHE = None
    _POOL_CACHE = None


def all_types() -> List[Dict[str, Any]]:
    return list(load_unit_types().get("types") or [])


def known_codes() -> List[str]:
    return [str(t.get("code")) for t in all_types() if t.get("code")]


def type_meta(code: str) -> Dict[str, Any]:
    for entry in all_types():
        if entry.get("code") == code:
            return entry
    return {}


def family_label(family: str) -> str:
    return FAMILY_LABELS.get(family, family or "")


# ---------------------------------------------------------------------------
# 信号采集
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"[\s（）()·\-—_/]+", "", clean_text(text or "", max_length=200))


def _suffix_signals(name: str) -> List[Dict[str, Any]]:
    body = _norm(name)
    out: List[Dict[str, Any]] = []
    for pattern, code, score in _COMPILED_SUFFIX:
        match = pattern.search(body)
        if match:
            out.append({"type": code, "kind": "suffix",
                        "value": match.group(0), "score": score})
    return out


def _state_name_signal(name: str) -> List[Dict[str, Any]]:
    """"中字头 + 集团/公司"只能提示需要穿透，不能当结论，所以分数刻意低于专名关键词。"""
    body = _norm(name)
    if _STATE_NAME_RE.search(body) and re.search(r"(集团|总公司|公司)$", body):
        return [{"type": "central_soe", "kind": "state_name_form",
                 "value": "名号含中国/国字头且以集团或公司结尾", "score": 0.64}]
    return []


def _keyword_signals(name: str, question: str) -> List[Dict[str, Any]]:
    """专名关键词按"越长越具体"计分；出现在名称里比只在问题里强。"""
    haystack_name = _norm(name)
    haystack_text = _norm(question)
    out: List[Dict[str, Any]] = []
    for entry in all_types():
        rec = entry.get("recognize") or {}
        code = str(entry.get("code"))
        for kw in sorted(rec.get("keywords") or [], key=len, reverse=True):
            token = str(kw)
            if len(token) < 2:
                continue
            score = min(0.85, 0.5 + 0.05 * len(token))
            if token in haystack_name:
                out.append({"type": code, "kind": "keyword", "value": token,
                            "score": score})
            elif token in haystack_text:
                out.append({"type": code, "kind": "keyword_in_question",
                            "value": token, "score": round(score * 0.7, 3)})
        for pat in rec.get("name_patterns") or []:
            try:
                if re.search(str(pat), haystack_name):
                    out.append({"type": code, "kind": "name_pattern",
                                "value": str(pat), "score": 0.55})
            except re.error:
                logger.warning("unit_types 规则 %s 正则无效，已跳过：%s", code, pat)
        for kw in rec.get("weak_keywords") or []:
            if str(kw) and str(kw) in haystack_name:
                out.append({"type": code, "kind": "weak_keyword",
                            "value": str(kw), "score": 0.3})
    return out


def _nature_signals(nature: str) -> List[Dict[str, Any]]:
    """调用方显式给了单位性质时优先采信，但仍要求信号可追溯。"""
    body = _norm(nature)
    if not body:
        return []
    out: List[Dict[str, Any]] = []
    for entry in all_types():
        code = str(entry.get("code"))
        terms = [str(entry.get("short") or ""), str(entry.get("name") or "")]
        terms += [str(t) for t in (entry.get("category_terms") or [])]
        best: Optional[Tuple[str, int]] = None
        for token in terms:
            needle = _norm(token)
            if len(needle) >= 2 and needle in body:
                # 取最长匹配：用户说"地方国企"时不能被 central_soe 的"国企"抢走。
                if best is None or len(needle) > best[1]:
                    best = (needle, len(needle))
        if best:
            out.append({"type": code, "kind": "nature", "value": body,
                        "score": round(min(0.95, 0.78 + 0.04 * best[1]), 3)})
    return out


def branch_form(name: str) -> str:
    """返回分支/下属实体形态标签，识别不出来返回空串。"""
    body = _norm(name)
    for pattern, label in _COMPILED_BRANCH:
        if pattern.search(body):
            return label
    return ""


def detect_identity(text: str) -> List[Dict[str, str]]:
    """从用户原话里认用工身份。命中多个就都保留（医院里"备案制+规培"是常态）。

    长词优先并吞掉它的子串："劳务派遣"命中后不该再算一遍"派遣"，
    否则报告里同一段原话会列出两个身份，读者以为有两种岗。
    """
    body = clean_text(text or "", max_length=400)
    hits: List[Dict[str, str]] = []
    used: set = set()
    for term, label, kind in sorted(IDENTITY_TERMS, key=lambda t: -len(t[0])):
        if term not in body or label in used:
            continue
        if any(term in h["term"] for h in hits):
            continue
        used.add(label)
        hits.append({"term": term, "label": label, "kind": kind})
    return hits


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def classify(name: str = "", question: str = "", nature: str = "",
             industry: str = "", city: str = "", code: str = "") -> Dict[str, Any]:
    """识别单位类型。返回带证据的类型画像，认不出返回 unknown 画像（不猜）。

    code 是调用方显式声明的类型（整类扫描的主体、或用户直接说"这是央企"）：
    它按最高权重进信号池，但仍然是"一条有出处的信号"，不是绕过判定。
    """
    signals: List[Dict[str, Any]] = []
    if all_types():
        # 知识库没加载成功时连硬编码后缀表也不许用：没有类型口径就没有资格给类型结论。
        signals += _nature_signals(nature)
        signals += _keyword_signals(name, question)
        signals += _suffix_signals(name)
        signals += _state_name_signal(name)
        explicit = _norm(code)
        if explicit and explicit != UNKNOWN and explicit in known_codes():
            signals.append({"type": explicit, "kind": "explicit",
                            "value": str(type_meta(explicit).get("name") or explicit),
                            "score": 0.9})
    hint_code = _INDUSTRY_HINTS.get(_norm(industry))
    if hint_code:
        signals.append({"type": hint_code, "kind": "industry_hint",
                        "value": industry, "score": 0.42})

    best_by_type: Dict[str, Dict[str, Any]] = {}
    for sig in signals:
        slot = best_by_type.get(sig["type"])
        if slot is None or sig["score"] > slot["score"]:
            best_by_type[sig["type"]] = sig

    if not best_by_type and type_meta("private_company") and _norm(name).endswith(("公司", "厂", "店", "部")):
        # 知识库缺失时连"私营企业"这个兜底桶都不存在，此时如实返回 unknown。
        best_by_type["private_company"] = {
            "type": "private_company", "kind": "fallback_suffix",
            "value": "名称含公司/厂/店后缀，无更具体类型信号", "score": 0.4}

    ranked = sorted(best_by_type.items(),
                    key=lambda kv: (-float(kv[1]["score"]), -len(str(kv[1]["value"])), kv[0]))
    ranked = [(code, sig) for code, sig in ranked if code != UNKNOWN]

    if ranked:
        code, top = ranked[0]
        confidence = float(top["score"])
        alternatives = [{"code": c, "score": float(s["score"]), "signal": s["value"],
                         "kind": s["kind"]}
                        for c, s in ranked[1:4] if float(s["score"]) >= 0.4]
    else:
        code, confidence, alternatives = UNKNOWN, 0.0, []
        top = {"kind": "none", "value": ""}

    entry = type_meta(code) or type_meta(UNKNOWN) or {}
    identity = detect_identity(f"{question} {nature}")
    branch = branch_form(name)
    flags: List[str] = []
    if _STATE_NAME_RE.search(_norm(name)):
        flags.append("名号含「中国/国/中字头」，是否国有须以 gsxt 出资人穿透结果为准")
    if branch:
        flags.append(f"识别到分支形态（{branch}）：合同主体、社保缴纳单位、实际用工地点可能分属不同法人")
    if (entry.get("recognize") or {}).get("needs_manual_confirm") and confidence < 0.7:
        flags.append("该类型判定信号偏弱，报告中按待确认处理，不写成既成事实")
    if (top.get("kind") or "") in ("keyword_in_question", "name_pattern", "weak_keyword",
                                   "fallback_suffix", "industry_hint", "explicit"):
        flags.append("类型由问法/形态词/行业词推断，未经工商或编制口径核验")
    if confidence < 0.45 and code != UNKNOWN:
        flags.append("可用信号不足 0.45，建议先补全称或单位性质再复跑")

    return {
        "code": code,
        "name": str(entry.get("name") or code),
        "short": str(entry.get("short") or entry.get("name") or code),
        "family": str(entry.get("family") or ""),
        "family_label": family_label(str(entry.get("family") or "")),
        "confidence": round(confidence, 3),
        "primary_signal": {k: top.get(k) for k in ("kind", "value", "score")},
        "signals": sorted(signals, key=lambda s: -float(s["score"]))[:12],
        "alternatives": alternatives,
        "is_branch": bool(branch),
        "branch_form": branch,
        "identity_terms": identity,
        "identity_flags": flags,
        "entity_layers": list(entry.get("entity_layers") or []),
        "employment_layers": list(entry.get("employment_layers") or []),
        "key_risks": list(entry.get("key_risks") or []),
        "pitfalls": list(entry.get("pitfalls") or []),
        "must_ask": list(entry.get("must_ask") or []),
        "dimension_notes": dict(entry.get("dimension_notes") or {}),
        "rare_dimensions": list(entry.get("rare_dimensions") or []),
        "channels": list(entry.get("channels") or []),
        "compare_points": list(entry.get("compare_points") or []),
        "grade_note": str(entry.get("grade_note") or ""),
        "confirm_hint": str((entry.get("recognize") or {}).get("confirm_hint") or ""),
        "is_unknown": code == UNKNOWN,
    }


def profile_for(company: Any, question: str = "", city: str = "",
                industry: str = "") -> Dict[str, Any]:
    """从 Company 对象或字符串生成画像。company 允许是 str/dict/Company。"""
    name = ""
    nature = ""
    comp_city = city or ""
    comp_industry = industry or ""
    legal = ""
    if isinstance(company, str):
        name = company
    elif isinstance(company, dict):
        name = str(company.get("name") or company.get("legal_name") or "")
        nature = str(company.get("nature") or "")
        legal = str(company.get("legal_name") or "")
        comp_city = comp_city or str(company.get("city") or "")
        comp_industry = comp_industry or str(company.get("industry") or "")
    else:
        name = str(getattr(company, "name", "") or "")
        legal = str(getattr(company, "legal_name", "") or "")
        nature = str(getattr(company, "nature", "") or "")
        comp_city = comp_city or str(getattr(company, "city", "") or "")
        comp_industry = comp_industry or str(getattr(company, "industry", "") or "")
    profile = classify(name=name or legal, question=question, nature=nature,
                       city=comp_city, industry=comp_industry)
    profile["subject"] = legal or name
    if legal and name and legal != name:
        extra = classify(name=legal, question=question, nature=nature,
                         city=comp_city, industry=comp_industry)
        if extra["code"] != profile["code"] and float(extra["confidence"]) >= float(
                profile["confidence"]):
            extra["name_conflict"] = f"简称「{name}」判为 {profile['short']}，全称判为 {extra['short']}"
            extra["subject"] = legal or name
            profile = extra
    return profile


# ---------------------------------------------------------------------------
# 整类扫描：把"杭州的事业单位""北京的央企"识别成范围而不是单位名
# ---------------------------------------------------------------------------

def category_hits(text: str) -> List[Dict[str, Any]]:
    """原话里出现的"单位类型集合词"。用于整类扫描入口，不做单家判定。"""
    body = clean_text(text or "", max_length=300)
    hits: List[Dict[str, Any]] = []
    for entry in all_types():
        code = str(entry.get("code"))
        if code == UNKNOWN:
            continue
        terms = [str(entry.get("short") or "")] + [str(t) for t in (entry.get("category_terms") or [])]
        for token in terms:
            token = token.strip()
            if len(token) >= 2 and token in body:
                hits.append({"code": code, "label": str(entry.get("name") or code),
                             "term": token})
                break
    return hits


def category_label(hits: Sequence[Dict[str, Any]]) -> str:
    """命中类型的简称拼接（工厂、外企）；报告标题用全称会串成一句话，读不动。"""
    if not hits:
        return ""
    labels: List[str] = []
    for h in hits:
        entry = type_meta(str(h.get("code") or ""))
        label = str(entry.get("short") or h.get("label") or h.get("code") or "")
        if label and label not in labels:
            labels.append(label)
    return "、".join(labels)


#: 集合说法里常见的修饰词与泛指尾词。用来区分"苏州外资工厂"（集合）
#: 与"大众自动变速箱（天津）有限公司"（一家真实主体）。
_CATEGORY_MODIFIERS = (
    "公立", "民办", "民营", "三甲", "三乙", "外资", "外商", "合资", "国有", "国营",
    "大型", "中小", "小微", "头部", "知名", "本地", "市属", "省属", "区属", "县属",
    "中央", "地方", "在编", "编外", "合同制", "派遣", "连锁", "加盟", "基层", "一线",
    "直属", "下属", "各地", "当地", "外地", "部属", "全国", "全省", "全市",
    "私立", "县城", "县级", "市级", "省级", "乡镇", "市直", "区直",
)
_GENERIC_TAILS = (
    "厂", "公司", "企业", "单位", "机构", "组织", "网点", "站点", "门店", "店",
    "行业", "系统", "圈子", "整体", "普遍", "情况", "信息", "评价", "风险", "口碑",
    "怎么样", "如何", "咋样", "类", "们", "都", "的", "些",
    "分公司", "子公司", "办事处", "部门", "分支机构", "体系", "系列",
)
#: 法律形态后缀：出现即说明这是一个可登记的主体名，不是"一类单位"的说法。
_LEGAL_FORM_SUFFIX = re.compile(
    r"(有限公司|股份有限公司|集团|事务所|研究院$|社|联盟)$")
#: 集合标记：没有这些字眼、又只剩一个地名时，就是专名（浙江大学）而不是集合（浙江的大学）。
_COLLECTIVE_MARK = re.compile(r"(的|们|都|些|类|普遍|整体|排行|各地|当地|多家|一批)")
#: 集合说法后面常挂着一串诉求词（"苏州外资工厂普遍加班情况"）。先剥掉再看形状，
#: 否则类型词夹在中间，前后缀匹配都够不着。只列纯诉求词，不含任何类型词。
_TAIL_ASK = re.compile(r"(普遍|整体|一般|大多|多数|都|的|情况|信息|评价|风险|口碑|怎么样|如何|咋样|"
                       r"加班|待遇|工资|薪资|裁员|招聘|校招|社招|避雷|排名|排序|区别|差别|好吗|靠谱|"
                       r"累不累|值不值得|能不能去|能去|能进|好进|好考|难进|难考|坑多|多不多|好不好)+$")
#: "苏州工厂""东莞外企"这种"地名 + 类型词、中间什么字都没有"的说法按集合处理。
#: 名单里只有泛指名词；大学/学院/医院/银行/协会这类词不进名单——
#: "上海银行""北京医院""浙江大学"都是真实主体，误判成集合就等于整家漏查。
_BARE_PLACE_FORMS = frozenset({
    "工厂", "厂区", "厂", "央企", "国企", "民企", "私企", "外企", "合资",
    "小微企业", "事业单位", "公务员单位", "工作室", "门店", "便利店", "加盟店",
    "工地", "项目部", "分公司", "子公司", "办事处", "网点", "站点",
})

_PLACE_CACHE: Optional[List[str]] = None
_POOL_CACHE: Optional[List[str]] = None


def _place_tokens() -> List[str]:
    """省市名，来自 data/salary_benchmarks.json；地名只允许出现在残差的**开头**。"""
    global _PLACE_CACHE
    if _PLACE_CACHE is None:
        entries = ((load_salary_benchmarks() or {})
                   .get("minimum_wage_monthly") or {}).get("entries") or []
        names: List[str] = []
        for row in entries:
            if not isinstance(row, dict):
                continue
            for field in ("city", "province"):
                token = _norm(str(row.get(field) or ""))
                if len(token) >= 2 and token not in names:
                    names.append(token)
        _PLACE_CACHE = sorted(names, key=len, reverse=True)
    return _PLACE_CACHE


def _category_tokens() -> List[str]:
    """所有可用的类型词（含集合说法里的 category_terms），按长度降序做前缀/后缀匹配。"""
    tokens: List[str] = []
    for entry in all_types():
        if entry.get("code") == UNKNOWN:
            continue
        for raw in [str(entry.get("short") or "")] + [str(t) for t in (entry.get("category_terms") or [])]:
            token = _norm(raw)
            # 两字词（央企、医院、外资）是集合说法的主力；专名误判由 _residue_is_generic 拦住
            if len(token) >= 2:
                tokens.append(token)
    return sorted(set(tokens), key=len, reverse=True)


def _residue_pool() -> List[str]:
    """可以出现在"类型词旁边"的泛指词：修饰词、泛指尾词、其它类型词。

    其它类型词也要收进池，否则"民营口腔医院"里的"口腔"会成为拆不掉的专名字。
    能不能判成集合不取决于这里拆得干净，而取决于下面的语气证据。
    """
    global _POOL_CACHE
    if _POOL_CACHE is None:
        _POOL_CACHE = sorted(set(_CATEGORY_MODIFIERS) | set(_GENERIC_TAILS)
                             | set(_category_tokens()), key=len, reverse=True)
    return _POOL_CACHE


def _residue_parse(residue: str) -> Tuple[bool, bool, bool]:
    """把类型词剩下的部分拆开，返回 (能否拆干净, 用过修饰词, 用过地名前缀)。

    地名前缀只在残差开头消费一次。"苏州外资工厂"里苏州是地名；剥完什么都不剩时
    （"浙江大学"的浙江）必须有修饰词或集合标记才判集合，否则当专名。
    """
    body = residue
    if not body:
        return True, False, False
    used_place = False
    for place in _place_tokens():
        if body.startswith(place):
            rest = body[len(place):]
            cut = re.match(r"^(省|市|区|县|旗|自治州|自治区)?的?", rest)
            body = rest[cut.end():]
            used_place = True
            break
    if not used_place:
        # 最低工资快照没收录的城市（东莞、义乌……）：靠"两三字 + 的"这个所有格形状认。
        match = re.match(r"^[\u4e00-\u9fa5]{2,3}的", body)
        if match:
            body = body[match.end():]
            used_place = True
    used_modifier = False
    pool = _residue_pool()
    while body:
        for token in pool:
            if token and body.startswith(token):
                body = body[len(token):]
                if token in _CATEGORY_MODIFIERS:
                    used_modifier = True
                break
        else:
            return False, used_modifier, used_place
    return True, used_modifier, used_place


def looks_like_category(name: str, city: str = "") -> bool:
    """"某地的事业单位/央企/外资工厂"这类说法指的是集合，不是某一家的名字。

    判定形状只有两种：① 类型词打头 + 只剩泛指尾词（"外资工厂""央企分公司们"）；
    ② 类型词收尾 + 前面只剩地名/修饰词（"三甲医院""市属国企""苏州外资工厂"）。
    除形状外还要求一个"集合语气"证据（修饰词或的/们/各地等标记），否则
    "浙江大学""中心书城"这类专名会被误判成集合，等于漏查一家真实主体。
    """
    body = _norm(name)
    if not body:
        return False
    if _LEGAL_FORM_SUFFIX.search(body):
        return False
    # 集合语气要在剥掉城市前缀和"的"之前看，否则"北京的央企"会被洗成光杆类型词。
    has_mark = bool(_COLLECTIVE_MARK.search(body))
    place_stripped = False
    if city and _norm(city) and body.startswith(_norm(city)):
        body = body[len(_norm(city)):]
        place_stripped = True
    if not place_stripped:
        for place in _place_tokens():
            if body.startswith(place):
                body = body[len(place):]
                place_stripped = True
                break
    body = re.sub(r"^[的了和与跟]+", "", body)
    candidates = [body]
    stripped = _TAIL_ASK.sub("", body).strip()
    if stripped and stripped != body:
        candidates.append(stripped)
    for probe in candidates:
        body = probe
        for token in _category_tokens():
            residues = []
            if body.startswith(token):
                residues.append(body[len(token):])
            if body.endswith(token):
                residues.append(body[:-len(token)])
            for residue in residues:
                ok, used_modifier, used_place = _residue_parse(residue)
                if not ok:
                    continue
                if used_modifier or has_mark:
                    return True
                # 白名单只收泛指类型词，"北京银行""浙江大学"这类真实主体不进名单。
                if (used_place or place_stripped) and token in _BARE_PLACE_FORMS:
                    return True
    return False


# ---------------------------------------------------------------------------
# 维度解读与核查渠道
# ---------------------------------------------------------------------------

def dimension_note(profile: Any, dimension: str) -> str:
    """该维度在此类单位下的解读校准；没有就返回空串。"""
    notes = _notes_of(profile)
    return str(notes.get(dimension) or "")


def _notes_of(profile: Any) -> Dict[str, Any]:
    if isinstance(profile, dict):
        return dict(profile.get("dimension_notes") or {})
    return dict(type_meta(str(profile)).get("dimension_notes") or {})


def is_rare_dimension(profile: Any, dimension: str) -> bool:
    """在此类单位结构上少见的维度：命中时优先怀疑主体识别错误而不是"问题严重"。"""
    if isinstance(profile, dict):
        return dimension in (profile.get("rare_dimensions") or [])
    return dimension in (type_meta(str(profile)).get("rare_dimensions") or [])


def _search_engine_url(query: str, registry: Optional[Dict[str, Any]] = None) -> str:
    if registry is None:
        from source_base import load_registry
        registry = load_registry()
    cfg = (registry.get("search_engines") or {}).get("bing") or {}
    endpoint = str(cfg.get("endpoint") or "")
    if not endpoint:
        return ""
    params = cfg.get("params") or {}
    mapping = {"query": encode_query(query), "company": query}
    qs = "&".join(
        f"{k}={render_template(str(v), mapping)}" if "{query}" in str(v) else f"{k}={v}"
        for k, v in params.items())
    return f"{endpoint}?{qs}" if qs else endpoint


def channels_for(profile: Any, company: str = "", city: str = "",
                 registry: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """把类型渠道转成与 manual_intake.build_checklist 同形状的核查条目。

    有注册表深链的平台沿用深链；官方站点类渠道只给站内/引擎检索式，
    并一律标 verify_needed——域名对不对由人点开前确认，不由脚本保证。
    """
    if registry is None:
        from source_base import load_registry
        registry = load_registry()
    if isinstance(profile, dict):
        channels = list(profile.get("channels") or [])
    else:
        channels = list(type_meta(str(profile)).get("channels") or [])
    from source_base import find_entry
    items: List[Dict[str, Any]] = []
    mapping = {"company": company or "{公司全称}", "city": city or "",
               "industry": "", "keyword": "", "dimension": ""}
    for ch in channels:
        key = str(ch.get("platform") or "")
        entry = find_entry(key, registry) if registry else {}
        urls: List[str] = []
        if entry:
            from source_base import build_deeplinks
            urls = [str(i.get("url") or "") for i in build_deeplinks(
                key, str(entry.get("name") or key), entry, company, city, "", []) if i.get("url")]
        queries = [render_template(str(t), mapping) for t in (ch.get("queries") or [])]
        queries = [q for q in dict.fromkeys(queries) if q]
        if not urls and queries:
            deep = _search_engine_url(queries[0], registry)
            if deep:
                urls = [deep]
        homepage = str(ch.get("homepage") or "")
        name = str(ch.get("name") or key)
        if homepage:
            name += f"（{homepage}，点开前先核对域名是否为官方站点）"
        steps = [str(s) for s in (ch.get("steps") or [])]
        steps = [render_template(s, mapping) for s in steps]
        items.append({
            "platform": key,
            "platform_name": name,
            "url": urls[0] if urls else "",
            "alt_urls": urls[1:],
            "category": "authoritative" if not entry else str(
                entry.get("category") or "authoritative"),
            "queries": queries,
            "why": str(ch.get("why") or ""),
            "steps": steps,
            "dimensions": [],
            "unit_type_channel": True,
            "verify_needed": bool(ch.get("verify_needed")) or bool(homepage),
        })
    return items


def playbook(code: str) -> Dict[str, Any]:
    """某一类的完整口径，供 MCP 工具直接返回。"""
    entry = type_meta(code)
    if not entry:
        return {"ok": False, "code": code, "note": "未知单位类型，可用 codes 查看支持列表"}
    return {"ok": True, "code": code, "name": entry.get("name"),
            "family": entry.get("family"), "family_label": family_label(str(entry.get("family"))),
            "entity_layers": entry.get("entity_layers"),
            "employment_layers": entry.get("employment_layers"),
            "key_risks": entry.get("key_risks"), "pitfalls": entry.get("pitfalls"),
            "must_ask": entry.get("must_ask"), "dimension_notes": entry.get("dimension_notes"),
            "rare_dimensions": entry.get("rare_dimensions"),
            "compare_points": entry.get("compare_points"), "grade_note": entry.get("grade_note"),
            "confirm_hint": (entry.get("recognize") or {}).get("confirm_hint")}


def catalog() -> List[Dict[str, Any]]:
    return [{"code": t.get("code"), "name": t.get("name"), "short": t.get("short"),
             "family": t.get("family"), "category_terms": t.get("category_terms")}
            for t in all_types()]
