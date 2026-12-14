"""权威源适配器 + 结构化文本解析器（工商/司法/行政）。

这一层的定位不是"抓不到就完蛋"，而是吃用户粘贴的公开页面文本产出高可信证据：
裁判文书网/执行信息公开网/ gsxt 都有验证码，机器过不去；但人点得过去。
人把页面复制回来，本模块负责把「参保人数/失信被执行人/案由=劳动争议」等字段
抽成带法条 id 的 Evidence——字段与维度映射写死在表里，判定不靠猜关键词。

法条 id 全部从 data/legal_reference.json 的 articles 里取：
taxonomy 的 legal_basis 引用了部分法律库中不存在的 id（如 labor_contract_law_30），
必须过滤，否则会向报告里注入查无此条的"法条"。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from models import (
    Evidence, LAYER_USER, SOURCE_AUTHORITATIVE,
)
from text_analysis import annotate, dimension_meta
from utils import clean_text, get_logger, load_legal_reference, url_host

from source_base import SourceAdapter, find_entry, load_registry

logger = get_logger("authoritative")

_legal_cache: Optional[Dict[str, Dict[str, Any]]] = None


def legal_articles(registry_file: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """{id: article}；registry_file 参数仅供测试注入，缺省读包内法律库。"""
    global _legal_cache
    if registry_file is not None:
        return {a["id"]: a for a in (registry_file.get("articles") or []) if a.get("id")}
    if _legal_cache is None:
        payload = load_legal_reference() or {}
        _legal_cache = {str(a.get("id")): a for a in (payload.get("articles") or [])
                        if isinstance(a, dict) and a.get("id")}
    return _legal_cache


def legal_ids_for(dimensions: List[str]) -> List[str]:
    """维度 → 法条 id，且只保留法律库里真实存在的 id。"""
    available = legal_articles()
    out: List[str] = []
    for code in dimensions:
        for basis in dimension_meta(code).get("legal_basis") or []:
            if basis in available:
                out.append(basis)
    return list(dict.fromkeys(out))


def sanitize_legal_basis(evidence: Evidence) -> Evidence:
    """把 legal_basis 过滤到法律库真实存在的 id。

    为什么必须做：core.text_analysis.annotate 会按 taxonomy 原样追加 legal_basis，
    而 taxonomy 引用了若干法律库中不存在的 id（labor_contract_law_30 等）。
    报告里出现查无此条的法条就是编造，所以在 sources 出口统一清洗。
    """
    available = legal_articles()
    evidence.legal_basis = [i for i in (evidence.legal_basis or []) if i in available]
    return evidence


# ---------------------------------------------------------------------------
# 字段解析表：(字段名, 抽取正则, 命中维度, 极性)
# 为什么用显式表而不是交给关键词引擎：这些字段出现在官方页面上时是"登记事实"，
# 置信度不应由措辞决定；而且案由、限高这类词不会自然出现在吐槽帖里。
# ---------------------------------------------------------------------------

_FIELD_SPECS: List[Tuple[str, str, List[str], str]] = [
    ("social_insured_count", r"参保人数[^\d]{0,12}([\d,，]+)\s*人?", [], "neutral"),
    ("business_abnormal", r"经营异常(?:名录)?", ["business_risk"], "negative"),
    ("serious_violation", r"严重违法(?:失信)?名单", ["business_risk"], "negative"),
    ("dishonest_debtor", r"失信被执行人", ["labor_arbitration", "business_risk"], "negative"),
    ("consumption_restrict", r"(限制消费令|限制高消费)", ["labor_arbitration", "business_risk"], "negative"),
    ("final_case", r"终本案件", ["business_risk"], "negative"),
    ("judgment_debtor", r"被执行人", ["business_risk"], "negative"),
    ("admin_penalty", r"行政处罚(?:决定书)?", ["business_risk"], "negative"),
    ("labor_penalty", r"(劳动保障|工资|劳动报酬|社保|社会保险)[^。；\n]{0,12}(处罚|责令|支付|追缴)",
     ["wage_arrears"], "negative"),
    ("tax_arrears", r"欠税(?:公告)?", ["business_risk"], "negative"),
    ("migrant_wage_blacklist", r"拖欠农民工工资[^。；\n]{0,16}(黑名单|惩戒)",
     ["wage_arrears", "labor_arbitration"], "negative"),
    ("labor_case", r"案由[:：]?\s*(劳动争议|劳动合同纠纷|追索劳动报酬(?:纠纷)?|劳务派遣合同纠纷|社会保险纠纷)",
     ["labor_arbitration"], "negative"),
    ("case_count", r"(?:司法案件|涉诉案件|裁判文?书?案件|劳动争议案件|案件数量)[^\d]{0,10}(\d+)\s*(?:件|起|条)",
     ["labor_arbitration"], "negative"),
    ("hearing_notice", r"开庭公告[^\d]{0,10}(\d+)", ["labor_arbitration"], "negative"),
    ("lawsuit_amount", r"(?:执行标的|涉诉金额|涉案金额|欠款金额)[:：约为\s]*([\d,，.]+\s*(?:万)?元)",
     ["labor_arbitration"], "negative"),
]

_COMPILED = [(name, re.compile(pat), dims, polarity) for name, pat, dims, polarity in _FIELD_SPECS]

#: 有数值语义的字段单独存放进 facts，供 Company 画像用，不冒充风险证据
_NUMERIC_FACT_FIELDS = {"social_insured_count": "social_insured_count",
                        "case_count": "labor_case_count",
                        "hearing_notice": "hearing_notice_count"}


def _context_snippet(text: str, match: re.Match, span: int = 60) -> str:
    start = max(0, match.start() - span)
    end = min(len(text), match.end() + span)
    return clean_text(text[start:end].replace("\n", " "), max_length=240)


def parse_pasted(text: str, company: str = "", platform_hint: str = "",
                 registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """从粘贴的工商/司法页面文本抽取结构化证据。

    返回 {"evidence":[Evidence], "facts":{...}, "matched_fields":[...]}；
    没命中任何字段时 evidence 为空并如实说明——空结果在这里的含义是
    "这段文本里没有风险字段"，与"该平台查不到"要分开报告。
    """
    body = clean_text(text or "", max_length=20000)
    out: Dict[str, Any] = {"evidence": [], "facts": {}, "matched_fields": []}
    if not body:
        out["note"] = "粘贴文本为空"
        return out
    urls = [u for u in re.findall(r"https?://[^\s<>\"'，。；]+", body)]
    page_url = urls[0] if urls else ""
    source_platform = platform_hint or platform_for_url(page_url) or ""

    for name, pattern, dims, polarity in _COMPILED:
        match = pattern.search(body)
        if not match:
            continue
        out["matched_fields"].append(name)
        captured = match.group(1) if match.groups() else ""
        if name in _NUMERIC_FACT_FIELDS:
            digits = re.sub(r"[^\d]", "", captured or "")
            if digits:
                out["facts"][_NUMERIC_FACT_FIELDS[name]] = int(digits)
                if name == "social_insured_count" and int(digits) == 0:
                    dims = ["social_insurance_gap"]
                    polarity = "negative"
        title = f"权威源字段：{name}"
        evidence = Evidence(
            company=company, title=title, content=_context_snippet(body, match),
            url=page_url, platform=source_platform or "工商/司法公开信息",
            source_type=SOURCE_AUTHORITATIVE, layer=LAYER_USER,
            dimensions=list(dims),
            legal_basis=legal_ids_for(dims),
            quote=_context_snippet(body, match, span=30),
            meta={"field": name, "raw_value": clean_text(captured or match.group(0), max_length=120),
                  "intake": "authoritative_paste"},
        )
        if polarity == "negative" and not dims:
            evidence.polarity = "negative"
        annotate(evidence)
        sanitize_legal_basis(evidence)
        if polarity == "neutral" and not evidence.dimensions:
            evidence.polarity = "neutral"
        out["evidence"].append(evidence)

    if not out["matched_fields"]:
        out["note"] = "未识别出工商/司法结构化字段（参保人数/失信/限高/案由/案件数等），按普通回填文本处理"
    return out


# ---------------------------------------------------------------------------
# 域名 → 平台反查（manual_intake 也会用到）
# ---------------------------------------------------------------------------

_EXTRA_HOSTS = {
    "wenshu.court.gov.cn": "court_document", "zxgk.court.gov.cn": "zxgk",
    "gsxt.gov.cn": "gsxt", "qcc.com": "qichacha", "tianyancha.com": "tianyancha",
    "aiqicha.baidu.com": "aiqicha", "mohrss.gov.cn": "hrs_12333",
    "12333.gov.cn": "hrs_12333", "chinatax.gov.cn": "tax_social",
    "zhipin.com": "boss_zhipin", "liepin.com": "liepin", "lagou.com": "lagou",
    "zhaopin.com": "zhilian", "51job.com": "job51", "maimai.cn": "maimai",
    "kanzhun.com": "kanzhun", "jobui.com": "jobui", "offershow.cn": "offershow",
    "weixin.sogou.com": "wechat_mp", "mp.weixin.qq.com": "wechat_mp",
    "weibo.com": "weibo", "s.weibo.com": "weibo", "m.weibo.cn": "weibo",
    "xiaohongshu.com": "xiaohongshu", "douyin.com": "douyin", "kuaishou.com": "kuaishou",
    "bilibili.com": "bilibili", "meipian.cn": "meipian", "zhihu.com": "zhihu",
    "v2ex.com": "v2ex", "douban.com": "douban", "tieba.baidu.com": "tieba",
    "nowcoder.com": "nowcoder", "nowcoder.cn": "nowcoder",
    "1point3acres.com": "1point3acres", "glassdoor.com": "reddit_glassdoor",
    "reddit.com": "reddit_glassdoor", "teamblind.com": "reddit_glassdoor",
}

_HOST_INDEX: Optional[Dict[str, str]] = None


def host_index(registry: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """host → platform_key。静态补充表兜住注册表 deeplink 没覆盖的域名（如 mp.weixin.qq.com）。"""
    global _HOST_INDEX
    if _HOST_INDEX is None:
        registry = registry if registry is not None else load_registry()
        index: Dict[str, str] = {}
        from source_base import iter_platform_entries
        for _, key, entry in iter_platform_entries(registry):
            for field in ("deeplink", "mobile_deeplink", "api_endpoint"):
                host = url_host(str(entry.get(field) or ""))
                if host:
                    index.setdefault(host.split("://")[-1].lstrip(), key)
            for alt in entry.get("alt_deeplinks") or []:
                host = url_host(str(alt))
                if host:
                    index.setdefault(host, key)
        index.update(_EXTRA_HOSTS)
        _HOST_INDEX = index
    return _HOST_INDEX


def platform_for_url(url: str) -> str:
    host = url_host(url)
    if not host:
        return ""
    index = host_index()
    if host in index:
        return index[host]
    for known, key in index.items():
        if host.endswith("." + known) or known in host:
            return key
    return ""


# ---------------------------------------------------------------------------
# 适配器：全部不写抓取代码（验证码墙），价值在深链 + 回填解析入口
# ---------------------------------------------------------------------------

class _AuthoritativeAdapter(SourceAdapter):
    category = "authoritative"
    source_type = SOURCE_AUTHORITATIVE

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError  # 官方源均有验证码/动态 token，见模块 docstring

    def search(self, company: str, dimensions=None, city: str = "", industry: str = "",
               limit: int = 20) -> Dict[str, Any]:
        out = super().search(company, dimensions, city, industry, limit)
        out["note"] = (out.get("note") or "") + " 本页为官方权威源：人工点开后可直接粘贴文本给 authoritative.parse_pasted"
        return out


class GsxtAdapter(_AuthoritativeAdapter):
    platform = "gsxt"


class CourtDocumentAdapter(_AuthoritativeAdapter):
    platform = "court_document"


class ZxgkAdapter(_AuthoritativeAdapter):
    platform = "zxgk"


class QichachaAdapter(_AuthoritativeAdapter):
    platform = "qichacha"


class TianyanchaAdapter(_AuthoritativeAdapter):
    platform = "tianyancha"


class AiqichaAdapter(_AuthoritativeAdapter):
    platform = "aiqicha"


class Hrs12333Adapter(_AuthoritativeAdapter):
    platform = "hrs_12333"


class TaxSocialAdapter(_AuthoritativeAdapter):
    platform = "tax_social"


ADAPTER_CLASSES = [
    GsxtAdapter, CourtDocumentAdapter, ZxgkAdapter, QichachaAdapter,
    TianyanchaAdapter, AiqichaAdapter, Hrs12333Adapter, TaxSocialAdapter,
]


def build_adapters(platforms: Any = None, config: Any = None) -> List[SourceAdapter]:
    return [cls(platforms=platforms, config=config) for cls in ADAPTER_CLASSES]


def find_authoritative_entry(platform_key: str) -> Dict[str, Any]:
    return find_entry(platform_key, load_registry()) or {}
