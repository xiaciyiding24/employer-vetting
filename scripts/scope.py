"""背调范围解析：把用户的一句话变成可执行的 Scope。

三种模式对应三种真实求职处境：
- single_company：拿到一个 offer，查这一家；
- region_industry：还没定去处，想看"杭州互联网行业整体怎么样"；
- multi_compare：手上有几个 offer/候选，要横纵对比。
模式判错会让整个流程跑偏（比如把"对比这三家"当成单家来查），
所以识别逻辑要保守：拿不准就回落到 single_company 并说明原因。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from models import Company
import unit_types as ut
from utils import (get_logger, load_config, load_salary_benchmarks,
                        normalize_company_name)

logger = get_logger("workflow.scope")

MODE_SINGLE = "single_company"
MODE_REGION = "region_industry"
MODE_COMPARE = "multi_compare"
MODES = (MODE_SINGLE, MODE_REGION, MODE_COMPARE)

#: 触发对比模式的词。要求出现"多个对象 + 比较意图"，单有"对比"不够。
COMPARE_HINTS = ("对比", "比较", "哪家好", "哪个更好", "选哪", "横评", "vs", "PK",
                 "排名", "排序", "优劣势", "之间")
REGION_HINTS = ("行业", "圈子", "这一片", "同类", "这类", "都", "整体", "普遍",
                "怎么样", "避雷", "排行")
MULTI_SEPARATORS = ("、", "，", ",", " 和 ", " vs ", " 与 ", " / ")
_SPLIT_RE = re.compile(r"、|，|,|;|；|\n| 和 | 与 | vs | VS | / ")

#: 触发词之后才是对象名；把"帮我背调阿里"里的"帮我背调"洗掉。
_TRIGGER_RE = re.compile(r"(帮我|请|麻烦)?(做|进行|来)?(背调|调查|调查一下|查一下|查一查|查查|"
                         r"查|了解|看看|看看|对比|比较|评估|分析)")
#: 对象名之后的诉求/疑问表达，到此为止截断。
_TAIL_RE = re.compile(r"(怎么样|咋样|能不能去|值不值得|值不值|适不适合|合不合适|好不好|如何|"
                      r"哪家|哪个|去哪|排名|避雷|的(情况|信息|评价|风险|口碑)|吗|呢|[?？])")

_SUFFIX_NOISE = re.compile(r"(有限公司|股份有限公司|集团|科技|信息|技术)$")

#: 问句子句里没有主体："背调中建三局杭州分公司，劳务派遣岗能去吗" 的后半句是追问，
#: 当成第二家公司会把单家背调误升成两家对比，还会给一个不存在的对象出结论。
_ASK_CLAUSE = re.compile(r"(能去|能不能|不能去|去不去|值得|要不要|好不好|好吗|行不行|累不累|"
                         r"怎么样|怎样|如何|多久|多长时间|多少钱|算不算|严不严|坑不坑|"
                         r"有没有|是不是|哪些|什么|怎么办|靠谱吗|难不难|忙不忙)")

#: 诉求/身份描述词：出现这些词又不带主体后缀的片段是在说条件，不是在点名单位。
#: "背调杭州市第一人民医院，编外合同制待遇怎么样" 的后半句如果被当成第二家单位，
#: 单家背调会被误升成两家对比，第二家还是一家不存在的单位。
_DESCRIPTOR_WORDS = ("编外", "编内", "在编", "合同制", "备案制", "员额制", "派遣", "外包",
                     "临时工", "日结", "返费", "试用期", "岗位", "职位", "工种", "待遇",
                     "福利", "公积金", "社保", "五险一金", "年终奖", "绩效", "加班", "夜班",
                     "轮班", "大小周", "996", "007", "工时", "面试", "薪资", "工资", "底薪",
                     "提成", "裁员", "解雇", "仲裁", "招聘", "校招", "社招", "实习", "规培")
#: 能证明"这是一类主体"的结构后缀，出现时不按描述词处理。
_ENTITY_SUFFIX = re.compile(r"(公司|集团|厂|院|局|中心|所|行|社|协会|事务所|银行|大学|"
                            r"学院|医院|部|站|点|工作室|工场|基地|园区)$")

#: 整类扫描的入口不能只靠调用方传参：用户说的是"杭州跨境电商公司普遍怎么样"。
_INDUSTRY_WORDS = (
    "互联网", "跨境电商", "电商", "物流", "快递", "制造业", "制造", "金融", "银行",
    "证券", "保险", "基金", "教培", "教育培训", "培训", "教育", "医疗", "医药", "生物", "制药",
    "房地产", "地产", "建筑", "物业", "新能源", "光伏", "汽车", "半导体", "芯片",
    "游戏", "传媒", "广告", "直播", "零售", "快消", "餐饮", "旅游", "酒店", "软件",
    "人工智能", "外包", "人力资源", "猎头", "化工", "机械", "电子", "家电", "服装",
    "供应链", "云计算", "数据安全", "政企业务",
)
#: 城市名从内置最低工资快照里取，避免再维护一份名单（快照缺城市时退回显式传参）。
_CITY_CACHE: Dict[str, str] = {}
_NOISE_TAIL = re.compile(r"(普遍|整体|一般|大多|都|们|的|情况|信息|评价|风险|口碑|怎么样|如何|咋样)+$")
_GENERIC_TAILS = ("", "行业", "产业", "领域", "圈子", "圈", "公司", "企业", "单位",
                  "大厂", "厂", "公司们", "企业们", "大厂们")


def _city_map() -> Dict[str, str]:
    """city → province，来自 data/salary_benchmarks.json（快照缺城市时退回显式传 city）。"""
    if not _CITY_CACHE:
        entries = ((load_salary_benchmarks() or {})
                   .get("minimum_wage_monthly") or {}).get("entries") or []
        for row in entries:
            if isinstance(row, dict) and row.get("city"):
                _CITY_CACHE[str(row["city"])] = str(row.get("province") or "")
    return _CITY_CACHE


def infer_geo_industry(text: str) -> Dict[str, str]:
    """从原话里认"城市 + 行业"。识别不到就返回空，绝不猜。"""
    body = text or ""
    cities = _city_map()
    hit_city = next((c for c in cities if c and c in body), "")
    hit_industry = next((i for i in _INDUSTRY_WORDS if i in body), "")
    return {"city": hit_city, "province": cities.get(hit_city, ""),
            "industry": hit_industry}


def _has_region_hint(text: str) -> bool:
    return any(h in (text or "") for h in REGION_HINTS)


def is_collective_phrase(name: str, city: str) -> bool:
    """判断"杭州跨境电商公司"这类说法指的是集合，不是某一家主体。

    两条判定线：
    ① 行业词形状 —— "行业词 + 泛指名词"（跨境电商公司）或行业词后跟复数/整体标记；
    ② 单位类型形状 —— "杭州的事业单位""苏州外资工厂"（交给 unit_types.looks_like_category）。
    "上海钢联电子商务股份有限公司"里也有"公司"，但它带有限公司后缀，是一家真实主体，
    剔掉就等于漏查。
    """
    if ut.looks_like_category(name, city):
        return True
    body = _NOISE_TAIL.sub("", (name or "").strip())
    if re.search(r"(有限公司|股份有限公司|集团|事务所|银行|医院|大学|学院)$", body):
        return False
    if city and body.startswith(city):
        body = body[len(city):]
    body = re.sub(r"^[的了和与跟]+", "", body).strip()
    if not body:
        return False
    if body.endswith(("行业", "产业", "领域", "圈子")):
        return any(ind in body for ind in _INDUSTRY_WORDS)
    for ind in _INDUSTRY_WORDS:
        if body.startswith(ind):
            rest = body[len(ind):]
            if rest in _GENERIC_TAILS:
                return True
            if any(m in rest for m in ("类", "圈子", "们", "都", "整体", "普遍", "排行")):
                return True
    return body in _GENERIC_TAILS


@dataclass
class Scope:
    mode: str = MODE_SINGLE
    companies: List[Company] = field(default_factory=list)
    city: str = ""
    province: str = ""
    industry: str = ""
    #: 用户问的是"一类单位"时的类型 code（整类扫描按 地区×行业×单位类型 收口）
    unit_type: str = ""
    unit_type_label: str = ""
    unit_type_hits: List[Dict[str, Any]] = field(default_factory=list)
    #: 范围是集合而不是主体名单；报告层据此把综合分钉成 0 分 / 不评级
    is_category_scan: bool = False
    dimensions: List[str] = field(default_factory=list)
    question: str = ""
    formats: List[str] = field(default_factory=list)
    reason: str = ""
    notes: List[str] = field(default_factory=list)

    @property
    def primary(self) -> Optional[Company]:
        return self.companies[0] if self.companies else None

    @property
    def company_names(self) -> List[str]:
        return [c.display_name or c.name for c in self.companies if (c.display_name or c.name)]

    def to_dict(self) -> Dict[str, Any]:
        return {"mode": self.mode, "companies": [c.to_dict() for c in self.companies],
                "city": self.city, "province": self.province, "industry": self.industry,
                "unit_type": self.unit_type, "unit_type_label": self.unit_type_label,
                "unit_type_hits": list(self.unit_type_hits),
                "is_category_scan": self.is_category_scan,
                "dimensions": list(self.dimensions), "question": self.question,
                "formats": list(self.formats), "reason": self.reason,
                "notes": list(self.notes)}


def _is_demand_clause(part: str) -> bool:
    """片段是在说条件还是在点名单位：含诉求/身份词且不带任何主体后缀就算条件。"""
    return bool(part) and not _ENTITY_SUFFIX.search(part) and any(
        w in part for w in _DESCRIPTOR_WORDS)


def split_company_list(text: str) -> List[str]:
    """把"阿里、字节 和 美团"拆成干净的公司名列表。

    先过一遍 _candidate_segment：调用方经常直接把整句诉求丢进来，
    不切掉"帮我背调…哪家加班最狠"这种外壳就会把动词当公司名。
    逗号在中文里更多是分句边界而不是列项分隔，所以"单位名，编外待遇怎样"
    这种后半句必须当诉求丢掉，否则会凭空多出一家不存在的对比对象。
    """
    body = _candidate_segment((text or "")).strip()
    if not body:
        return []
    parts = re.split(_SPLIT_RE, body)
    cleaned: List[str] = []
    for raw in parts:
        part = raw.strip()
        # 后半句的诉求噪声：'小鹏的裁员情况' → '小鹏'
        part = re.split(r"的(裁员|加班|待遇|情况|信息|评价|风险|口碑|怎么样|如何)", part)[0]
        part = re.sub(r"[\s]*(待遇|情况|信息|评价|风险|口碑|靠谱|怎么样|如何|吗|呢|"
                      r"加班|夜班|轮班|裁员|薪资|工资|薪酬|福利|五险一金|[?？])+[\s]*$", "", part)
        part = normalize_company_name(part)
        if len(part) < 2:
            continue
        # 剔除"这家公司/那家公司"之类的指代，它们不是名字
        if re.fullmatch(r"(这|那|该|本)(个|家|些)?(公司|企业|单位|offer)?(靠谱|好吗|行吗)?", part):
            continue
        if _ASK_CLAUSE.search(part):
            continue
        # 已经点到名了，后面的身份/诉求片段就不再是第二家单位（"杭州市第一人民医院，
        # 编外合同制…"会被逗号切成两段）。整句都是诉求时保留，让类型识别判断是否整类扫描。
        if cleaned and _is_demand_clause(part) and not ut.category_hits(part):
            continue
        cleaned.append(part)
    if len(cleaned) >= 2:
        cleaned = [p for p in cleaned
                   if not _is_demand_clause(p) or bool(ut.category_hits(p))]
    return list(dict.fromkeys(cleaned))


def detect_mode(text: str, companies: Sequence[str], city: str, industry: str,
                unit_type: str = "") -> Dict[str, Any]:
    """返回 {mode, reason}。判定顺序：显式指定 > 多公司 > 地区行业/单位类型 > 单公司。"""
    body = (text or "").lower()
    count = len([c for c in companies if c])
    if count >= 2 and any(h.lower() in body for h in COMPARE_HINTS):
        return {"mode": MODE_COMPARE, "reason": f"识别到 {count} 家单位且有比较意图"}
    if count >= 2:
        return {"mode": MODE_COMPARE, "reason": f"识别到 {count} 家单位，默认横向对比"}
    if city and industry and count == 0:
        return {"mode": MODE_REGION, "reason": f"未指定单位，按 {city} + {industry} 做整类扫描"}
    if count == 0 and unit_type:
        label = ut.type_meta(unit_type).get("name") or unit_type
        return {"mode": MODE_REGION,
                "reason": f"未指定具体单位，按「{label}」这一类单位做整类扫描"
                          + (f"（{city}）" if city else "")}
    if count == 1 and _has_region_hint(text) and (city or industry) \
            and is_collective_phrase(companies[0], city):
        return {"mode": MODE_REGION, "reason": "只点名了一类单位（地名+类型词），按整类扫描"}
    if count == 1:
        return {"mode": MODE_SINGLE, "reason": "点名了具体单位，'怎么样'问的是这一家而不是这一类"}
    if _has_region_hint(text) and (city or industry):
        return {"mode": MODE_REGION, "reason": "问法指向一类单位而非具体某家"}
    return {"mode": MODE_SINGLE, "reason": "信息不足，回落单家背调；可补充城市+行业、"
                                          "单位类型（央企/事业单位/医院/工厂…）或第二个公司名"}


def parse(request: Any, companies: Optional[Sequence[Any]] = None,
          city: str = "", industry: str = "", mode: str = "",
          dimensions: Optional[Sequence[str]] = None,
          formats: Optional[Sequence[str]] = None,
          text: str = "", unit_type: str = "") -> Scope:
    """构造 Scope。`request` 是用户的原话，用于抽公司名与判模式。"""
    cfg = load_config() or {}
    statement = text or (request if isinstance(request, str) else "")
    picked = list(companies or [])
    if not picked and isinstance(request, (list, tuple)):
        picked = list(request)
    if not picked:
        picked = split_company_list(statement)
    explicit_companies = bool(list(companies or []) or
                              (request if isinstance(request, (list, tuple)) else []))
    company_objs = [Company.parse(spec) for spec in picked]
    company_objs = [c for c in company_objs if c.name or c.legal_name]

    resolved_city = (city or "").strip()
    resolved_industry = (industry or "").strip()
    resolved_province = ""
    if not resolved_city or not resolved_industry:
        inferred = infer_geo_industry(statement)
        resolved_city = resolved_city or inferred["city"]
        resolved_industry = resolved_industry or inferred["industry"]
        if resolved_city == inferred["city"]:
            resolved_province = inferred["province"]

    collective = (not explicit_companies) and any(
        is_collective_phrase(c.name, resolved_city) for c in company_objs)
    hits = ut.category_hits(statement)
    declared = (unit_type or "").strip()
    scope_unit_type = declared if declared in ut.known_codes() and declared != ut.UNKNOWN else ""
    if not scope_unit_type and (collective or not company_objs):
        # 只有"问的是一类单位"时类型词才是范围；单家背调里它是主体名上的一段字。
        scope_unit_type = str(hits[0]["code"]) if hits else ""
    unit_label = (ut.category_label(hits) if (collective or not company_objs) else "") \
        or (str(ut.type_meta(scope_unit_type).get("name") or scope_unit_type)
            if scope_unit_type else "")
    if hits and company_objs and not collective:
        names = "、".join(c.display_name or c.name for c in company_objs)
        terms = [str(h.get("term") or "") for h in hits
                 if str(h.get("term") or "") and str(h.get("term") or "") not in names]
        claim = "、".join(list(dict.fromkeys(terms))[:2])
        for c in company_objs:
            if c.nature or not claim:
                continue
            own = ut.classify(c.display_name or c.name)
            if own["code"] == ut.UNKNOWN or own["confidence"] < 0.6:
                # 名称本身给不出可靠类型时，采信用户直说的性质（报告里仍标"待确认"）。
                c.nature = claim
    # 行业词只有在"问的是一类单位"时才是范围。单家背调里它多半是公司名上的一段字
    # ——把"上海钢联电子商务股份有限公司"的"电子"当行业范围，报告口径就错了。
    if resolved_industry and not (industry or "").strip() and not collective \
            and not _has_region_hint(statement):
        resolved_industry = ""
    if collective:
        company_objs = [c for c in company_objs
                        if not is_collective_phrase(c.name, resolved_city)]

    max_companies = int((cfg.get("compare") or {}).get("max_companies") or 20)
    notes: List[str] = []
    if not company_objs:
        notes.append("没有识别出具体单位名。"
                     + (f"本轮按「{unit_label or scope_unit_type}」这一类单位走整类扫描；"
                        if scope_unit_type else "")
                     + "需要单家结论请给出公司全称/简称，或指定 城市 + 行业/单位类型。")
    if len(company_objs) > max_companies:
        notes.append(f"对比单位数超过上限 {max_companies}，已截断，"
                     f"其余 {len(company_objs) - max_companies} 家请分批查")
        company_objs = company_objs[:max_companies]

    resolved_mode = (mode or "").strip()
    if resolved_mode not in MODES:
        verdict = detect_mode(statement, [c.name for c in company_objs],
                              resolved_city, resolved_industry, scope_unit_type)
        resolved_mode, reason = verdict["mode"], verdict["reason"]
    else:
        reason = f"调用方显式指定 mode={resolved_mode}"
        if resolved_mode == MODE_SINGLE and len(company_objs) > 1:
            notes.append("显式指定单家模式，其余公司名仅作别名参考")
            company_objs = company_objs[:1]
        elif resolved_mode == MODE_REGION:
            company_objs = []

    if resolved_mode == MODE_REGION and hits:
        # 整类扫描一定要带上类型口径：只写"苏州"会扫成"苏州所有单位"，
        # 用户问的其实是苏州的外资工厂。
        scope_unit_type = scope_unit_type or str(hits[0]["code"])
        unit_label = ut.category_label(hits) or unit_label
    if resolved_mode == MODE_REGION:
        # 整类扫描的对象是"地区×行业×单位类型"这个集合，不是某家单位。
        # 把"杭州互联网公司"当成公司名去查，会得到一条空证据的假背调；
        # 但调用方显式传了 companies 时尊重传入值。
        notes.append("整类扫描模式：结论按"
                     + "·".join([x for x in (resolved_city, unit_label, resolved_industry) if x])
                     + " 的样本给出，不针对单一单位下判断")
        if company_objs and not explicit_companies:
            company_objs = []

    default_formats = list((cfg.get("report") or {}).get("default_formats") or ["dialog"])
    return Scope(
        mode=resolved_mode,
        companies=company_objs,
        city=resolved_city,
        province=resolved_province,
        industry=resolved_industry,
        unit_type=scope_unit_type,
        unit_type_label=unit_label,
        unit_type_hits=list(hits) if (collective or not company_objs or scope_unit_type) else [],
        is_category_scan=bool(collective or resolved_mode == MODE_REGION),
        dimensions=[str(d) for d in (dimensions or []) if d],
        question=(request if isinstance(request, str) else statement) or "",
        formats=list(formats) if formats else default_formats,
        reason=reason,
        notes=notes,
    )


def _candidate_segment(statement: str) -> str:
    """从整句话里切出"可能是公司名"的片段：触发动词之后、诉求疑问之前。"""
    body = (statement or "").strip()
    if not body:
        return ""
    match = _TRIGGER_RE.search(body)
    tail = body[match.end():] if match else body
    head = _TAIL_RE.split(tail, maxsplit=1)[0]
    head = re.sub(r"^[\s的了对和与跟，,]+", "", head).strip()
    return head or body


def requires_comparison(scope: Scope) -> bool:
    return scope.mode in (MODE_COMPARE, MODE_REGION)
