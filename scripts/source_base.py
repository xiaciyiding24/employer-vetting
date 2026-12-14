"""适配器基类与跨层共享工具。

为什么这样设计：
  - platforms.json 是第②③层的唯一事实源，适配器不硬编码平台 URL / block_reason，
    平台政策变了只改数据文件，不用改代码。
  - direct_fetch 只有严格 True 才允许写抓取代码；false/partial 一律返回 blocked。
    对登录墙+签名风控的平台写抓取代码只会拿到反爬页，把反爬页当数据比"没查到"更糟。
  - search() 是模板方法：capable() 判定环境依赖，子类只实现 fetch()，
    失败路径统一收敛到 blocked + block_reason 原文，保证如实报告状态。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

from models import (
    Evidence, LAYER_FETCH, LAYER_USER,
    SOURCE_AUTHORITATIVE, SOURCE_FORUM, SOURCE_RECRUITMENT,
    SOURCE_REVIEW, SOURCE_SOCIAL, SOURCE_USER,
)
from text_analysis import annotate, dimension_meta
from utils import (
    clean_text, get_logger, load_config, load_platforms, render_template, url_host,
)

logger = get_logger("base")

# platforms.json 顶层分组 → 注册表条目 category 的映射（entry.category 优先）
_GROUP_DEFAULT_CATEGORY = {
    "recruitment": "recruitment",
    "social_media": "social",
    "forums": "forum",
    "authoritative": "authoritative",
}

_CATEGORY_SOURCE_TYPE = {
    "recruitment": SOURCE_RECRUITMENT,
    "recruitment+forum": SOURCE_RECRUITMENT,
    "review": SOURCE_REVIEW,
    "social": SOURCE_SOCIAL,
    "forum": SOURCE_FORUM,
    "authoritative": SOURCE_AUTHORITATIVE,
}

_REGISTRY: Optional[Dict[str, Any]] = None


def load_registry() -> Dict[str, Any]:
    """惰性读取平台注册表；缺失时返回 {}，由调用方降级为通用建议。"""
    global _REGISTRY
    if _REGISTRY is None:
        payload = load_platforms()
        if not payload:
            logger.warning("platforms.json 缺失或为空，第②③层只能给出通用链接")
            _REGISTRY = {}
        else:
            _REGISTRY = payload
    return _REGISTRY


def reset_registry_cache() -> None:
    """测试注入用：替换注册表前清空模块级缓存。"""
    global _REGISTRY
    _REGISTRY = None


def entry_categories(entry: Dict[str, Any]) -> List[str]:
    raw = str(entry.get("category") or "").split("+")
    return [c.strip() for c in raw if c.strip()]


def entry_source_type(entry: Dict[str, Any]) -> str:
    for cat in entry_categories(entry):
        if cat in _CATEGORY_SOURCE_TYPE:
            return _CATEGORY_SOURCE_TYPE[cat]
    return SOURCE_USER


def iter_platform_entries(registry: Optional[Dict[str, Any]] = None,
                          groups: Optional[Tuple[str, ...]] = None
                          ) -> List[Tuple[str, str, Dict[str, Any]]]:
    """产出 (group, platform_key, entry)。search_engines/query_recipe 不是平台，跳过。"""
    registry = registry if registry is not None else load_registry()
    out: List[Tuple[str, str, Dict[str, Any]]] = []
    for group in (groups or tuple(_GROUP_DEFAULT_CATEGORY)):
        block = registry.get(group) or {}
        if not isinstance(block, dict):
            continue
        for key, entry in block.items():
            if isinstance(entry, dict) and entry.get("name"):
                out.append((group, key, entry))
    return out


def find_entry(platform_key: str, registry: Optional[Dict[str, Any]] = None
               ) -> Optional[Dict[str, Any]]:
    for _, key, entry in iter_platform_entries(registry):
        if key == platform_key:
            return entry
    return None


def _mapping(company: str, city: str, industry: str, keyword: str = "") -> Dict[str, str]:
    city = city or ""
    industry = industry or ""
    return {
        "company": company,
        "company_encoded": _enc(company),
        "keyword": keyword or company,
        "keyword_encoded": _enc(keyword or company),
        "city": city,
        "city_encoded": _enc(city),
        "industry": industry,
        "industry_encoded": _enc(industry),
    }


def _enc(text: str) -> str:
    from utils import encode_query
    return encode_query(text)


def blocked_result(reason: str, note: str = "") -> Dict[str, Any]:
    return {"status": "blocked", "blocked": True, "evidence": [], "note": note, "reason": reason}


def unavailable_result(reason: str) -> Dict[str, Any]:
    return {"status": "unavailable", "blocked": True, "evidence": [], "note": reason, "reason": reason}


# ---------------------------------------------------------------------------
# 检索式与深链（第③层的核心原料，第②层复用）
# ---------------------------------------------------------------------------

def recipe_dimensions(registry: Optional[Dict[str, Any]] = None) -> List[str]:
    registry = registry if registry is not None else load_registry()
    return list(((registry.get("query_recipe") or {}).get("templates_by_dimension") or {}).keys())


def resolve_dimensions(dimensions: Optional[List[str]], registry: Optional[Dict[str, Any]] = None
                       ) -> List[str]:
    """把维度代码/中文名统一成注册表里存在的代码；None → 全部负面对照维度。"""
    available = recipe_dimensions(registry)
    if not dimensions:
        return available
    names = {dimension_meta(c).get("name", ""): c for c in available}
    out: List[str] = []
    for item in dimensions:
        item = str(item or "").strip()
        if not item:
            continue
        if item in available:
            out.append(item)
        elif item in names:
            out.append(names[item])
        else:
            logger.debug("忽略未知维度标识：%s", item)
    return list(dict.fromkeys(out))


def dimension_queries_for(company: str, dimensions: List[str],
                          registry: Optional[Dict[str, Any]] = None,
                          per_dimension: int = 2) -> Dict[str, List[str]]:
    """按维度渲染 query_recipe.templates_by_dimension，返回 {维度: [检索式]}。"""
    registry = registry if registry is not None else load_registry()
    table = (registry.get("query_recipe") or {}).get("templates_by_dimension") or {}
    out: Dict[str, List[str]] = {}
    for dim in dimensions:
        templates = table.get(dim) or []
        rendered = [render_template(t, _mapping(company, "", "", "")) for t in templates[:per_dimension]]
        if rendered:
            out[dim] = [r for r in rendered if r]
    return out


def general_queries(company: str, city: str = "", industry: str = "",
                    registry: Optional[Dict[str, Any]] = None) -> List[str]:
    registry = registry if registry is not None else load_registry()
    recipe = registry.get("query_recipe") or {}
    mapping = _mapping(company, city, industry)
    out = [render_template(t, mapping) for t in (recipe.get("general_templates") or [])[:4]]
    if city and industry:
        out += [render_template(t, mapping) for t in (recipe.get("region_industry_templates") or [])[:2]]
    return [q for q in out if q]


def site_scoped_queries(company: str, entry: Dict[str, Any],
                        registry: Optional[Dict[str, Any]] = None, cap: int = 2) -> List[str]:
    """用站内限定式覆盖 partial/false 平台：不写平台抓取代码，改走搜索引擎 site: 检索。

    这样第②层对『脉脉/知乎/看准网』等平台仍可能有真实产出，而无需触碰其风控。
    """
    host = url_host(str(entry.get("deeplink") or ""))
    if not host:
        return []
    mapping = _mapping(company, "", "")
    out: List[str] = []
    for template in (entry.get("search_templates") or [])[:cap]:
        rendered = render_template(template, mapping)
        if rendered:
            out.append(f"site:{host} {rendered}")
    return out


def build_deeplinks(platform: str, platform_name: str, entry: Dict[str, Any],
                    company: str, city: str = "", industry: str = "",
                    dimensions: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """把一个平台条目展开成可直接点开的深链清单条目。"""
    mapping = _mapping(company, city, industry)
    dims = dimensions or []
    why_parts = [str(v) for v in (entry.get("value") or [])[:3]]
    dim_names = [dimension_meta(d).get("name", d) for d in dims if dimension_meta(d).get("name") or True]
    if dims:
        why_parts.append("重点维度：" + "、".join(dim_names))
    queries = [render_template(t, mapping) for t in (entry.get("search_templates") or [])[:3]]
    for dim in dims:
        queries.extend((dimension_queries_for(company, [dim], None, per_dimension=1).get(dim) or []))
    urls: List[str] = []
    for field in ("deeplink", "mobile_deeplink"):
        if entry.get(field):
            urls.append(render_template(str(entry[field]), mapping))
    for alt in (entry.get("alt_deeplinks") or []):
        urls.append(render_template(str(alt), mapping))
    return [{
        "platform": platform,
        "platform_name": platform_name,
        "url": urls[0] if urls else "",
        "alt_urls": urls[1:],
        "category": entry.get("category", ""),
        "queries": [q for q in dict.fromkeys(queries) if q],
        "why": "；".join(p for p in why_parts if p),
        "steps": list(entry.get("manual_steps") or []),
        "dimensions": list(dims),
    }] if urls else []


# ---------------------------------------------------------------------------
# Evidence 装配
# ---------------------------------------------------------------------------

def make_evidence(company: str, title: str, content: str, url: str = "", platform: str = "",
                  source_type: str = SOURCE_USER, layer: str = LAYER_USER,
                  author: str = "", published_at: str = "",
                  dimensions: Optional[List[str]] = None,
                  legal_basis: Optional[List[str]] = None,
                  meta: Optional[Dict[str, Any]] = None) -> Evidence:
    """统一构造 Evidence 并就地 annotate。

    dimensions 先写再 annotate：annotate 不会覆盖显式维度，只做补充命中，
    这样结构化回填（工商/司法字段）的判定不会被关键词引擎反向洗掉。
    """
    ev = Evidence(
        company=company, title=clean_text(title, max_length=200), content=clean_text(content),
        url=(url or "").strip(), platform=platform, source_type=source_type, layer=layer,
        author=author, published_at=published_at,
        dimensions=list(dimensions or []),
        legal_basis=list(legal_basis or []),
        meta=dict(meta or {}),
    )
    return annotate(ev)


def attach_legal_basis(evidence: Evidence) -> Evidence:
    """按维度从 risk_taxonomy 补法条 id（id 已由 core 层校验存在于 legal_reference.json 的写法）。"""
    basis: List[str] = []
    for code in evidence.dimensions or []:
        basis.extend(dimension_meta(code).get("legal_basis") or [])
    evidence.legal_basis = list(dict.fromkeys(list(basis) + list(evidence.legal_basis or [])))
    return evidence


# ---------------------------------------------------------------------------
# 基类
# ---------------------------------------------------------------------------

class SourceAdapter:
    """所有平台适配器的基类。子类只需实现 fetch()，且只有 direct_fetch=true 才该实现。"""

    platform: str = ""
    source_type: str = SOURCE_USER
    category: str = ""
    #: 依赖名（如 "requests"）；缺失时 capable() 为 False 并给出 unavailable 状态
    requires: Tuple[str, ...] = ()

    def __init__(self, platforms: Optional[Dict[str, Any]] = None,
                 config: Optional[Dict[str, Any]] = None) -> None:
        self._platforms = platforms
        self._config = config if config is not None else (load_config() or {})
        self._entry: Optional[Dict[str, Any]] = None
        if not self.platform:
            raise ValueError(f"{type(self).__name__} 必须声明 platform")

    # -- 注册表 -------------------------------------------------------------

    @property
    def registry(self) -> Dict[str, Any]:
        return self._platforms if self._platforms is not None else load_registry()

    @property
    def entry(self) -> Dict[str, Any]:
        if self._entry is None:
            self._entry = find_entry(self.platform, self.registry) or {}
        return self._entry

    @property
    def platform_name(self) -> str:
        return str(self.entry.get("name") or self.platform)

    def direct_flag(self) -> Any:
        return self.entry.get("direct_fetch", False)

    # -- 能力判定 -----------------------------------------------------------

    def _dependency_missing(self) -> str:
        if not self.requires:
            return ""
        from http_base import http_base
        for dep in self.requires:
            if dep == "requests" and not http_base.REQUESTS_AVAILABLE:
                return dep
        return ""

    def capable(self) -> bool:
        """依据 platforms.json 的 direct_fetch 严格判定 + 环境依赖是否齐全。"""
        return self.direct_flag() is True and not self._dependency_missing()

    def unavailable_reason(self) -> str:
        dep = self._dependency_missing()
        if dep:
            return f"缺少依赖 {dep}，第②层直连抓取降级"
        flag = self.direct_flag()
        if flag is True:
            return ""
        if flag == "partial":
            return str(self.entry.get("block_reason") or "仅部分页面公开，不做直连抓取")
        return str(self.entry.get("block_reason") or "该平台无可抓取的公开端点")

    # -- 统一入口 -----------------------------------------------------------

    def search(self, company: str, dimensions: Optional[List[str]] = None, city: str = "",
               industry: str = "", limit: int = 20) -> Dict[str, Any]:
        """模板方法：不可抓取时绝不发起网络请求，直接 blocked + block_reason 原文。"""
        dims = resolve_dimensions(dimensions, self.registry)
        deeplinks = build_deeplinks(self.platform, self.platform_name, self.entry,
                                    company, city, industry, dims)
        # 平台级不重复泛搜，站内限定式（site:）交给引擎层统一跑，避免检索式爆炸
        queries = [q for q in site_scoped_queries(company, self.entry, self.registry, cap=3)]
        base = {"evidence": [], "status": "ok", "queries": queries, "deeplinks": deeplinks,
                "blocked_reason": "", "note": "", "platform": self.platform,
                "platform_name": self.platform_name}
        if self.capable():
            try:
                extra = self.fetch(company, dims, city, industry, limit) or {}
            except Exception as exc:  # 抓取失败绝不能崩掉整层，但要留下真实原因
                logger.warning("适配器 %s 抓取异常：%s", self.platform, exc)
                base.update({"status": "blocked", "blocked_reason": f"抓取异常：{exc}"[:200],
                             "note": "端点访问失败，转第③层人工核查"})
                return base
            out = dict(base)
            out["evidence"] = list(extra.get("evidence") or [])
            out["status"] = str(extra.get("status") or "ok")
            out["blocked_reason"] = str(extra.get("blocked_reason") or "")
            out["note"] = str(extra.get("note") or "")
            out["deeplinks"] = list(extra.get("deeplinks") or []) or deeplinks
            out["queries"] = list(extra.get("queries") or []) or queries
            if out["status"] == "ok" and not out["evidence"]:
                out["note"] = (out["note"] + " 抓取成功但本页面无命中结果").strip()
            return out
        # false / partial：不写抓取代码，交棒第③层（深链与站内限定式已在上面备好）
        out = dict(base)
        out["status"] = "blocked"
        out["blocked_reason"] = self.unavailable_reason()
        out["note"] = "该平台无稳定公开端点，请使用 deeplinks 人工核查后回填"
        return out

    def fetch(self, company: str, dimensions: List[str], city: str, industry: str,
              limit: int) -> Dict[str, Any]:
        """子类（direct_fetch=true 的平台）实现真正的抓取与解析。"""
        raise NotImplementedError

    def empty_result(self, status: str, reason: str = "") -> Dict[str, Any]:
        return {"evidence": [], "status": status, "queries": [], "deeplinks": [],
                "blocked_reason": reason if status == "blocked" else "",
                "note": reason, "platform": self.platform,
                "platform_name": self.platform_name}


def clone_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """给测试注入用的深拷贝，避免用例间互相污染。"""
    return copy.deepcopy(entry) if entry else {}
