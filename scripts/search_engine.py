"""搜索引擎 HTML 结果页解析与 Evidence 转换。

为什么不写站内抓取而写引擎解析：必应/搜狗/DuckDuckGo 的 HTML 版是注册表里
唯一直连可用的通用入口，站内限定式（site:maimai.cn 等）借它们覆盖登录墙平台。
解析用正则而不是解析器依赖：结果页结构常年漂移，标准库里只有 re 可用；
抽不到就返回空列表并如实标注，绝不猜。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

from models import LAYER_FETCH, SOURCE_USER, company_match_key
from text_analysis import annotate, scan_hits
from utils import clean_text, get_logger, strip_tags, url_host

from source_base import (
    dimension_queries_for, general_queries, iter_platform_entries, load_registry,
    resolve_dimensions, site_scoped_queries,
)

logger = get_logger("search")

#: 引擎自身/广告/备案页的链接前缀，结果里出现即丢弃
_JUNK_HOSTS = re.compile(
    r"(bing\.com|microsoft|sogou\.com|duckduckgo\.com|www\.baidu\.com/(s|wf)"
    r"|miibeian|icp\.|example\.com)", re.IGNORECASE)


def _abs_url(href: str) -> str:
    href = (href or "").strip().replace("&amp;", "&")
    if href.startswith("//"):
        href = "https:" + href
    if not href.startswith("http"):
        return ""
    return href


def _unwrap_ddg(href: str) -> str:
    """DuckDuckGo 用 /l/?uddg=<urlencoded> 重定向，还原真实目标。"""
    if "uddg=" not in href:
        return href
    try:
        query = urlparse(href).query
        for part in query.split("&"):
            if part.startswith("uddg="):
                return unquote(part[5:])
    except ValueError:
        return href
    return href


def _looks_real(url: str) -> bool:
    host = url_host(url)
    return bool(host) and "." in host and not _JUNK_HOSTS.search(url)


def _blocks(html: str, marker: str) -> List[str]:
    """按结果条目边界切块。为什么切块而不是一个大正则：
    结果页标签层级常年漂移，"先切条目再在条目内分别抽 标题/链接/摘要"
    对结构差异的容忍度远高于一条脆弱的全匹配正则。"""
    parts = re.split(marker, html)
    return parts[1:] if len(parts) > 1 else []


def parse_bing(html: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for block in _blocks(html, r'<li class="b_algo"')[:30]:
        anchor = re.search(r'<h2[^>]*>\s*<a[^>]+href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>',
                           block, re.S | re.I)
        if not anchor:
            continue
        url = _abs_url(anchor.group("url"))
        title = clean_text(strip_tags(anchor.group("title")), max_length=200)
        sm = re.search(r"<p[^>]*>(?P<snippet>.*?)</p>", block[anchor.end():], re.S | re.I)
        snippet = clean_text(strip_tags(sm.group("snippet"))) if sm else ""
        if url and title and _looks_real(url):
            out.append({"title": title, "url": url, "snippet": snippet})
    return out


def parse_sogou(html: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for block in _blocks(html, r'<h3[^>]*class="[^"]*(?:vr-title|tw-title)[^"]*"')[:30] \
            or _blocks(html, r'<h3[^>]*>')[:30]:
        anchor = re.search(r'<a[^>]+href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>',
                           block, re.S | re.I)
        if not anchor:
            continue
        url = _abs_url(anchor.group("url"))
        # 搜狗跳转链 /link?url=... 没有直达信息量：留空而非造假链接
        if url and "/link?" in url:
            url = ""
        title = clean_text(strip_tags(anchor.group("title")), max_length=200)
        sm = re.search(r'<(?:div|p)[^>]*class="[^"]*(?:text-muted|str-text-info|ft__txt)[^"]*"[^>]*>'
                       r'(?P<snippet>.*?)</(?:div|p)>', block[anchor.end():anchor.end() + 1500], re.S | re.I)
        snippet = clean_text(strip_tags(sm.group("snippet"))) if sm else ""
        if title and (not url or _looks_real(url)):
            out.append({"title": title, "url": url, "snippet": snippet})
    return out


def parse_duckduckgo(html: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="(?P<url>[^"]+)"[^>]*>'
                         r'(?P<title>.*?)</a>', html, re.S | re.I):
        url = _unwrap_ddg(_abs_url(m.group("url")))
        title = clean_text(strip_tags(m.group("title")), max_length=200)
        tail = html[m.end():m.end() + 2500]
        sm = re.search(r'<a[^>]+class="result__snippet[^"]*"[^>]*>(?P<snippet>.*?)</a>',
                       tail, re.S | re.I)
        snippet = clean_text(strip_tags(sm.group("snippet"))) if sm else ""
        if url and title and _looks_real(url):
            out.append({"title": title, "url": url, "snippet": snippet})
    return out


_PARSERS = {"bing": parse_bing, "sogou": parse_sogou, "duckduckgo": parse_duckduckgo}


def _query_params(engine_cfg: Dict[str, Any], query: str) -> Dict[str, str]:
    params = {}
    for key, template in (engine_cfg.get("params") or {}).items():
        params[key] = str(template).replace("{query}", query)
    return params


def engine_search(query: str, fetcher, limit: int = 10,
                  registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按注册表优先级依次尝试 direct_fetch=true 的引擎，成功即返回。

    返回 {"status":"ok|blocked|unavailable","engine":..,"results":[..],"note":..}
    """
    registry = registry if registry is not None else load_registry()
    engines = registry.get("search_engines") or {}
    ordered = sorted(
        [(k, v) for k, v in engines.items()
         if isinstance(v, dict) and v.get("direct_fetch") is True and k in _PARSERS],
        key=lambda kv: int(kv[1].get("priority") or 99))
    if not ordered:
        return {"status": "unavailable", "engine": "", "results": [], "note": "注册表无可用引擎"}
    if not fetcher.available():
        return {"status": "unavailable", "engine": "", "results": [],
                "note": fetcher.unavailable_reason()}
    last: Dict[str, Any] = {"status": "blocked", "engine": "", "results": [], "note": "未发起请求"}
    for key, cfg in ordered:
        resp = fetcher.get(str(cfg.get("endpoint") or ""), params=_query_params(cfg, query))
        if resp["blocked"]:
            last = {"status": "blocked", "engine": key, "results": [],
                    "note": f"{cfg.get('name', key)}：{resp['blocked_reason']}"}
            continue
        if not resp["ok"]:
            last = {"status": "blocked", "engine": key, "results": [],
                    "note": f"{cfg.get('name', key)}：{resp.get('error') or resp.get('status_code')}"}
            continue
        results = _PARSERS[key](resp["text"])[:limit]
        return {"status": "ok", "engine": key, "results": results,
                "note": f"来自 {cfg.get('name', key)}，解析 {len(results)} 条"}
    return last


# ---------------------------------------------------------------------------
# 结果 → Evidence 过滤
# ---------------------------------------------------------------------------

def _company_in_text(item: Dict[str, str], company: str) -> bool:
    key = company_match_key(company)
    if not key:
        return False
    blob = (item.get("title", "") + " " + item.get("snippet", "") + " " + item.get("url", "")).lower()
    return key.lower() in blob


def results_to_evidence(results: List[Dict[str, str]], company: str,
                        platform_label: str, source_type: str = SOURCE_USER,
                        queries_seen: Optional[Dict[str, str]] = None) -> List[Any]:
    """只有命中风险维度或命中公司名的结果才转 Evidence，其余直接丢弃。

    为什么：泛搜结果里大量无关导航/百科页，全部入库会稀释可信度并把评分做脏。
    """
    out = []
    for item in results:
        text = f"{item.get('title', '')}。{item.get('snippet', '')}"
        if not scan_hits(text) and not _company_in_text(item, company):
            continue
        from models import Evidence
        ev = Evidence(
            company=company, title=item.get("title", ""), content=text,
            url=item.get("url", ""), platform=platform_label,
            source_type=source_type, layer=LAYER_FETCH,
            meta={"via_query": (queries_seen or {}).get(item.get("url", ""), ""),
                  "snippet": item.get("snippet", "")[:400]},
        )
        out.append(annotate(ev))
    return out


def build_queries(company: str, city: str = "", industry: str = "",
                  dimensions: Optional[List[str]] = None,
                  registry: Optional[Dict[str, Any]] = None,
                  include_site_scoped: bool = True,
                  max_queries: int = 18) -> List[Dict[str, str]]:
    """汇总第②层要跑的检索式：泛搜模板 + 维度模板 + 平台站内限定式。"""
    registry = registry if registry is not None else load_registry()
    dims = resolve_dimensions(dimensions, registry)
    queries: List[Dict[str, str]] = []
    seen = set()

    def add(q: str, kind: str, dim: str = "", platform: str = "") -> None:
        q = clean_text(q, max_length=160)
        if q and q not in seen:
            seen.add(q)
            queries.append({"query": q, "kind": kind, "dimension": dim, "platform": platform})

    for q in general_queries(company, city, industry, registry):
        add(q, "general")
    for dim, rendered in dimension_queries_for(company, dims, registry, per_dimension=2).items():
        for q in rendered:
            add(q, "dimension", dim)
    if include_site_scoped:
        for _, key, entry in iter_platform_entries(registry):
            # 登录墙平台靠 site: 域名限定借引擎覆盖，不碰平台自己的风控
            for q in site_scoped_queries(company, entry, registry, cap=1):
                add(q, "site", "", key)
    return queries[:max_queries]


def collect_via_engines(company: str, city: str = "", industry: str = "",
                        dimensions: Optional[List[str]] = None, limit: int = 30,
                        config: Optional[Dict[str, Any]] = None,
                        fetcher=None, registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """引擎扫描主入口。缺 requests / 全引擎被反爬时如实返回 blocked/unavailable。"""
    from http_base import HttpFetcher
    registry = registry if registry is not None else load_registry()
    fetcher = fetcher or HttpFetcher(config)
    out: Dict[str, Any] = {"status": "ok", "evidence": [], "queries_run": 0,
                           "engine": "", "engines_tried": [], "note": "",
                           "blocked_details": []}
    if not fetcher.available():
        out.update({"status": "unavailable", "note": fetcher.unavailable_reason()})
        return out
    queries = build_queries(company, city, industry, dimensions, registry)
    evidence = []
    ok_engines = 0
    for spec in queries:
        res = engine_search(spec["query"], fetcher, limit=6, registry=registry)
        out["queries_run"] += 1
        if res["status"] != "ok":
            out["blocked_details"].append({"query": spec["query"], "note": res["note"]})
            continue
        ok_engines += 1
        out["engine"] = out["engine"] or res["engine"]
        evidence.extend(results_to_evidence(
            res["results"], company,
            platform_label=f"搜索引擎:{res['engine']}",
            queries_seen={r.get("url", ""): spec["query"] for r in res["results"]}))
    out["evidence"] = evidence[:limit]
    if ok_engines == 0:
        out["status"] = "blocked"
        out["note"] = "所有检索式均被反爬/网络失败拦截，请使用第③层清单人工核查"
    elif len(out["blocked_details"]) > ok_engines:
        out["status"] = "partial"
        out["note"] = f"{len(out['blocked_details'])} 条检索式失败，仅 {ok_engines} 条成功"
    else:
        out["note"] = f"{ok_engines}/{len(queries)} 条检索式有引擎响应"
    return out
