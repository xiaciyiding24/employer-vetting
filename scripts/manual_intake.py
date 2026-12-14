"""第③层：人工核查清单 + 用户回填解析。这是本工具真正的产出主力。

为什么它是主力而不是兜底：第①层取决于用户是否部署了外部 MCP，第②层绝大多数平台
被登录墙/风控挡住；只有"给深链 → 人去看 → 把看到的内容粘回来 → 结构化入库"
这条路径在任何环境下都成立。因此回填解析的质量决定整个工具的上限。

切分策略的取舍：粘贴内容最常见的分隔是空白行 + 时间戳抬头 + 分隔线，
先按强分隔（---/===/★线）切，再按"多个时间戳抬头"切；单块过长时不再盲切句子，
因为一条帖子被切成两半会把上下文（否定词、引号）切碎，反而制造误判。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from models import (
    Evidence, LAYER_USER, SOURCE_USER, company_match_key,
)
from text_analysis import annotate, dimension_meta
from utils import (
    clean_text, get_logger, parse_date_loose, strip_tags, url_host,
)

from source_base import (
    build_deeplinks, iter_platform_entries, load_registry, recipe_dimensions,
    resolve_dimensions,
)
from authoritative import parse_pasted, platform_for_url

logger = get_logger("manual")

_STRONG_SEP = re.compile(r"\n\s*(?:-{3,}|={3,}|\*{3,}|#{3,}|—{2,}|={2,} ?=*)\s*\n")
_TIMESTAMP_HEAD = re.compile(
    r"\n(?=\s*(?:发布于|发表于|时间[:：])?\s*20\d{2}[-/年]\s?\d{1,2}[-/月]\s?\d{1,2}日?)")
_DATE_INLINE = re.compile(r"(?:发布于|发表于|发布时间|时间[:：]?)\s*(20\d{2}[-/年.]\s?\d{1,2}(?:[-/月.]\s?\d{1,2})?日?)")
_DATE_LOOSE = re.compile(r"(20\d{2})[-/.年](\d{1,2})(?:[-/.月](\d{1,2}))?日?")
_AUTHOR_RES = [
    re.compile(r"(?:作者|楼主|发帖人|发言人|昵称|用户名)[:：\s]*([^\s，。:：@|]{1,24})"),
    re.compile(r"(?:^|\s)@([A-Za-z0-9_\u4e00-\u9fa5\.\-]{2,24})"),
]
_URL_LINE = re.compile(r"https?://[^\s<>\"'，。；、）)]+")
_PLATFORM_KEYWORDS = [
    ("脉脉", "maimai"), ("小红书", "xiaohongshu"), ("知乎", "zhihu"), ("微博", "weibo"),
    ("抖音", "douyin"), ("快手", "kuaishou"), ("B站", "bilibili"), ("b站", "bilibili"),
    ("贴吧", "tieba"), ("牛客", "nowcoder"), ("豆瓣", "douban"), ("V2EX", "v2ex"),
    ("看准网", "kanzhun"), ("企查查", "qichacha"), ("天眼查", "tianyancha"),
    ("爱企查", "aiqicha"), ("裁判文书", "court_document"), (" gsxt".strip(), "gsxt"),
    ("12333", "hrs_12333"), (" Glassdoor".strip(), "reddit_glassdoor"), ("Reddit", "reddit_glassdoor"),
]


# ---------------------------------------------------------------------------
# 深链清单
# ---------------------------------------------------------------------------

def _why_for_dimensions(dimensions: List[str]) -> str:
    parts = []
    for code in dimensions:
        meta = dimension_meta(code)
        if meta:
            parts.append(f"{meta.get('name', code)}（{code}）")
    return "、".join(parts)


def build_checklist(company: str, city: str = "", industry: str = "",
                    dimensions: Optional[List[str]] = None,
                    registry: Optional[Dict[str, Any]] = None,
                    include_positive: bool = False,
                    unit_type: str = "") -> List[Dict[str, Any]]:
    """按平台×维度生成可直接点开的核查清单。每个条目自带"看什么/为什么看"。

    unit_type 会追加该类单位特有的核查渠道（编制办公示、卫健委公告、 gsxt 出资人
    穿透等）——这些入口不在通用平台注册表里，却正是事业单位/央企/平台灵工的关键证据源。
    """
    registry = registry if registry is not None else load_registry()
    dims = resolve_dimensions(dimensions, registry)
    items: List[Dict[str, Any]] = []
    for group, key, entry in iter_platform_entries(registry):
        items.extend(build_deeplinks(key, str(entry.get("name") or key), entry,
                                     company, city, industry, dims))
    if unit_type:
        import unit_types
        seen = {(str(i.get("platform") or ""), str(i.get("url") or "")) for i in items}
        for extra in unit_types.channels_for(unit_type, company=company, city=city,
                                             registry=registry):
            key_pair = (str(extra.get("platform") or ""), str(extra.get("url") or ""))
            if key_pair in seen:
                continue
            seen.add(key_pair)
            extra["dimensions"] = list(dims) or extra.get("dimensions") or []
            items.append(extra)
    # 搜索引擎入口：清单里也给一条，用户自己查泛线索时用
    engines = (registry.get("search_engines") or {})
    from utils import render_template, encode_query
    for ekey in ("bing", "sogou", "duckduckgo"):
        cfg = engines.get(ekey) or {}
        if not isinstance(cfg, dict) or not cfg.get("endpoint"):
            continue
        query = f'"{company}" 怎么样 加班 裁员 仲裁'
        qs = "&".join(f"{k}={render_template(str(v), {'query': encode_query(query), 'company': company})}"
                      if "{query}" in str(v) else f"{k}={v}"
                      for k, v in (cfg.get("params") or {}).items())
        items.append({
            "platform": ekey, "platform_name": f"{cfg.get('name', ekey)}（泛搜兜底）",
            "url": f"{cfg.get('endpoint')}?{qs}", "alt_urls": [],
            "category": "search",
            "queries": [query],
            "why": "站内深链查不到时，用引擎组合式扫一遍全网线索" +
                   (f"；重点维度：{_why_for_dimensions(dims)}" if dims else ""),
            "steps": ["翻页看第 2~3 页：首页容易被公关稿和水军占满"],
            "dimensions": list(dims),
        })
    if include_positive:
        positives = [t for t in ((registry.get("query_recipe") or {}).get("positive_templates") or [])][:5]
        items.append({
            "platform": "positive_check", "platform_name": "正面信号核对",
            "url": "", "alt_urls": [], "category": "search",
            "queries": [p.replace("{company}", company) for p in positives],
            "why": "只查负面会把公司看扁；WLB/待遇好等正面信号需同等强度证据才计分",
            "steps": ["好评若全是抽象夸赞、无时间无细节，按水军降权"],
            "dimensions": [],
        })
    return [i for i in items if i.get("url") or i.get("queries")]


# ---------------------------------------------------------------------------
# 粘贴文本切分与抽取
# ---------------------------------------------------------------------------

def split_blocks(text: str, max_chunk: int = 4000) -> List[str]:
    """按分隔线/多时间戳抬头切块；过长时按空白行合并切，保证每块 ≤ max_chunk。"""
    body = re.sub(r"\r\n?", "\n", text or "").strip()
    if not body:
        return []
    blocks: List[str] = []
    for part in _STRONG_SEP.split(body):
        part = part.strip()
        if part:
            blocks.append(part)
    if len(blocks) == 1:
        stamps = _TIMESTAMP_HEAD.split(blocks[0])
        stamps = [s.strip() for s in stamps if s and s.strip()]
        if len(stamps) >= 3:
            blocks = stamps
    out: List[str] = []
    for block in blocks:
        if len(block) <= max_chunk:
            out.append(block)
            continue
        current = ""
        for para in re.split(r"\n{2,}", block):
            if len(current) + len(para) + 2 > max_chunk and current:
                out.append(current.strip())
                current = ""
            current += ("\n\n" if current else "") + para
        if current.strip():
            out.append(current.strip())
    # 单段无空行的超长文本（整段聊天记录/长帖）上面一步切不动，只能硬切——
    # 不切的话下游检测器拿到的只是开头一段，尾部证据会被静默丢掉。
    final: List[str] = []
    for block in out:
        if len(block) <= max_chunk:
            final.append(block)
            continue
        for i in range(0, len(block), max_chunk):
            final.append(block[i:i + max_chunk])
    return final


def extract_meta(chunk: str) -> Dict[str, str]:
    """抽 URL / 日期 / 作者 / 平台。日期解析不出来就留空——绝不猜。"""
    urls = _URL_LINE.findall(chunk)
    url = urls[0] if urls else ""
    date = ""
    m = _DATE_INLINE.search(chunk) or _DATE_LOOSE.search(chunk)
    if m:
        date = parse_date_loose(m.group(m.lastindex or 1) or m.group(0)) or ""
    author = ""
    for pattern in _AUTHOR_RES:
        am = pattern.search(chunk)
        if am:
            author = clean_text(am.group(1), max_length=30)
            break
    platform_key = platform_for_url(url) if url else ""
    if not platform_key:
        head = chunk[:300]
        for keyword, key in _PLATFORM_KEYWORDS:
            if keyword in head:
                platform_key = key
                break
    return {"url": url, "published_at": date, "author": author, "platform_key": platform_key,
            "extra_urls": urls[1:]}


def _platform_display(platform_key: str, registry: Optional[Dict[str, Any]] = None) -> str:
    if not platform_key:
        return "用户回填"
    from source_base import find_entry
    entry = find_entry(platform_key, registry) or {}
    return str(entry.get("name") or platform_key)


def ingest_texts(texts: List[str], company: str = "", source_hint: str = "",
                 registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """把用户粘贴的帖子/评论/OCR/文书/聊天记录切成 Evidence 并 annotate。

    先走 authoritative.parse_pasted：命中工商/司法字段时用带法条的结构化证据，
    未命中字段才退化为普通文本证据——两条路径的 layer 都是 user（用户回填）。
    """
    registry = registry if registry is not None else load_registry()
    evidence: List[Evidence] = []
    notes: List[str] = []
    chunks = 0
    for raw in texts or []:
        for chunk in split_blocks(raw):
            chunks += 1
            parsed = parse_pasted(chunk, company=company,
                                  platform_hint=source_hint if source_hint in
                                  ("gsxt", "court_document", "zxgk", "qichacha",
                                   "tianyancha", "aiqicha", "hrs_12333", "tax_social") else "")
            if parsed["matched_fields"]:
                evidence.extend(parsed["evidence"])
                if parsed["facts"]:
                    notes.append(f"抽取到结构化事实：{parsed['facts']}")
                continue
            meta = extract_meta(chunk)
            platform_key = meta["platform_key"] or (source_hint if platform_for_url(
                "http://" + source_hint) == source_hint else "")
            first_line = clean_text(chunk.splitlines()[0], max_length=120) if chunk else ""
            ev = Evidence(
                company=company, title=first_line, content=chunk,
                url=meta["url"], platform=_platform_display(platform_key, registry),
                source_type=SOURCE_USER, layer=LAYER_USER,
                author=meta["author"], published_at=meta["published_at"],
                meta={"intake": "manual_paste", "platform_key": platform_key,
                      "extra_urls": meta["extra_urls"], "matched_fields": parsed["matched_fields"]},
            )
            evidence.append(annotate(ev))
            if not evidence[-1].dimensions and not company_match_key(company):
                notes.append("未提供公司名：该条只按关键词命中维度，无法做主体归并")
    return {"evidence": evidence, "chunks": chunks, "notes": notes}


def ingest_urls(urls: List[str], company: str = "", config: Any = None,
                registry: Optional[Dict[str, Any]] = None, fetch_pages: bool = True) -> Dict[str, Any]:
    """用户贴链接：能安全抓的抓（走第②层同一套限速/反爬判定），抓不到就生成"待回填"占位。

    占位 Evidence 不带正文与维度——它的意义是提醒用户把正文粘回来，
    绝不能把"抓不到"入库成"这家公司没内容"。
    """
    registry = registry if registry is not None else load_registry()
    evidence: List[Evidence] = []
    blocked_notes: List[str] = []
    fetcher = None
    for url in urls or []:
        url = url.strip()
        if not url:
            continue
        platform_key = platform_for_url(url)
        entry_name = _platform_display(platform_key, registry)
        page_title, page_text, ok, reason = "", "", False, ""
        if fetch_pages:
            import http_base
            if not http_base.REQUESTS_AVAILABLE:
                reason = http_base._IMPORT_ERROR and "requests 不可用，未抓取页面"
            else:
                from http_base import HttpFetcher
                fetcher = fetcher or HttpFetcher(config)
                resp = fetcher.get(url, use_cache=True)
                if resp["ok"]:
                    ok = True
                    html = resp["text"]
                    tm = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
                    page_title = clean_text(strip_tags(tm.group(1)) if tm else "", max_length=160)
                    page_text = clean_text(strip_tags(html), max_length=4000)
                else:
                    reason = resp["blocked_reason"] or resp.get("error") or f"HTTP {resp.get('status_code')}"
        if ok and page_text:
            ev = Evidence(
                company=company, title=page_title, content=page_text, url=url,
                platform=entry_name, source_type=SOURCE_USER, layer=LAYER_USER,
                meta={"intake": "manual_url", "platform_key": platform_key},
            )
            evidence.append(annotate(ev))
        else:
            ev = Evidence(
                company=company, title=f"待回填页面：{url[:80]}",
                content=f"该页面未能抓取正文（{reason or '原因未知'}），请人工打开后把关键内容粘贴回来。",
                url=url, platform=entry_name, source_type=SOURCE_USER, layer=LAYER_USER,
                meta={"intake": "manual_url_placeholder", "needs_backfill": True,
                      "platform_key": platform_key},
            )
            evidence.append(ev)  # 占位不 annotate：没有正文，标维度就是编造
            blocked_notes.append(f"{entry_name} 页面未抓到：{reason or '未抓取'}")
    return {"evidence": evidence, "notes": blocked_notes}


# ---------------------------------------------------------------------------
# 回填进度
# ---------------------------------------------------------------------------

def coverage(evidence: List[Evidence], requested_dimensions: Optional[List[str]] = None,
             registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """哪些维度已有证据、哪些还是空白。missing 必须真实反映——analysis 层靠它判证据不足。"""
    registry = registry if registry is not None else load_registry()
    requested = resolve_dimensions(requested_dimensions, registry) or recipe_dimensions(registry)
    covered: Dict[str, List[str]] = {}
    for ev in evidence:
        for code in ev.dimensions or []:
            meta = dimension_meta(code)
            if meta.get("category") != "negative" and code not in requested:
                continue
            covered.setdefault(code, []).append(ev.id)
    covered_neg = [c for c in requested if c in covered]
    missing = [c for c in requested if c not in covered]
    return {
        "covered_dimensions": covered_neg,
        "missing_dimensions": missing,
        "evidence_per_dimension": {c: len(v) for c, v in covered.items()},
        "covered_positive": sorted(set(c for c in covered if c not in requested)),
    }


def next_steps(checklist: List[Dict[str, Any]], missing_dimensions: List[str],
               top_n: int = 6) -> List[Dict[str, Any]]:
    """按缺失维度挑最值得点开的链接，作为"下一步查哪个"的提示。"""
    ranked: List[Dict[str, Any]] = []
    for item in checklist:
        hit = [d for d in item.get("dimensions") or [] if d in missing_dimensions]
        queries = item.get("queries") or []
        if hit:
            ranked.append({**item, "missing_dimensions": hit,
                           "suggested_query": (queries or [""])[0]})
    if len(ranked) < top_n:
        # 没有任何深链直接覆盖缺失维度时，退回泛搜类条目，保证 progress 不空手而归
        for item in checklist:
            if item.get("category") == "search" and item not in ranked:
                ranked.append({**item, "missing_dimensions": list(missing_dimensions),
                               "suggested_query": (item.get("queries") or [""])[0]})
            if len(ranked) >= top_n:
                break
    return ranked[:top_n]


def backfill_progress(evidence: List[Evidence], company: str = "",
                      requested_dimensions: Optional[List[str]] = None,
                      checklist: Optional[List[Dict[str, Any]]] = None,
                      registry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """汇总回填进度：已有/空白 + 下一步建议。"""
    registry = registry if registry is not None else load_registry()
    cov = coverage(evidence, requested_dimensions, registry)
    checklist = checklist if checklist is not None else build_checklist(
        company, dimensions=requested_dimensions, registry=registry)
    return {
        **cov,
        "total_evidence": len(evidence),
        "pasted_evidence": len([e for e in evidence if e.layer == LAYER_USER]),
        "needs_backfill": len([e for e in evidence
                               if (e.meta or {}).get("needs_backfill")]),
        "next_links": next_steps(checklist, cov["missing_dimensions"]),
        "hint": ("以下维度仍为空白，点开 next_links 里的链接人工核查后粘贴回来：" +
                 "、".join(cov["missing_dimensions"])) if cov["missing_dimensions"]
                else "所有请求维度均已有证据覆盖",
    }
