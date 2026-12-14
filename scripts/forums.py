"""论坛社区适配器：知乎/V2EX/豆瓣/贴吧/牛客/一亩三分地/Glassdoor·Reddit·Blind。

direct_fetch=true 的三个写了真实抓取：
  - V2EX search.xml（RSS，正则抽 item/title/link/description）
  - 贴吧 站内搜索结果页（公开可读）
  - （B站在 social_media.py）
知乎/豆瓣/牛客/一亩三分地/Glassdoor 均为 partial/false：搜索接口需登录或限流，
不写抓取代码，其内容覆盖交给 search_engine 的 site: 限定式与第③层深链。
V2EX 注册表 deeplink 指向 google site: 检索——deeplink 本身就是"人工怎么查"的答案。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from models import Evidence, SOURCE_FORUM
from text_analysis import annotate
from utils import clean_text, get_logger, strip_tags, unescape_html

from source_base import SourceAdapter

logger = get_logger("forums")


class ZhihuAdapter(SourceAdapter):
    platform = "zhihu"
    source_type = SOURCE_FORUM
    category = "forum"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class DoubanAdapter(SourceAdapter):
    platform = "douban"
    source_type = SOURCE_FORUM
    category = "forum"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class NowcoderAdapter(SourceAdapter):
    platform = "nowcoder"
    source_type = SOURCE_FORUM
    category = "forum"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class OnePoint3AcresAdapter(SourceAdapter):
    platform = "1point3acres"
    source_type = SOURCE_FORUM
    category = "forum"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class RedditGlassdoorAdapter(SourceAdapter):
    platform = "reddit_glassdoor"
    source_type = SOURCE_FORUM
    category = "forum"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class V2exAdapter(SourceAdapter):
    """V2EX 提供公开 RSS 式搜索端点，帖子标题/正文自带高信息密度。"""

    platform = "v2ex"
    source_type = SOURCE_FORUM
    category = "forum"
    requires = ("requests",)

    _ITEM_RE = re.compile(
        r"<item>\s*<title>(?P<title>.*?)</title>\s*<link>(?P<link>.*?)</link>\s*"
        r"(?:<pubDate>(?P<date>.*?)</pubDate>)?.*?(?:<description>(?P<desc>.*?)</description>)?",
        re.S)

    def fetch(self, company: str, dimensions: List[str], city: str, industry: str,
              limit: int) -> Dict[str, Any]:
        from http_base import HttpFetcher
        fetcher = HttpFetcher(self._config)
        endpoint = str(self.entry.get("api_endpoint") or
                       "https://www.v2ex.com/api/topics/search.xml")
        resp = fetcher.get(endpoint, params={"from": "all", "q": company}, use_cache=True)
        if not resp["ok"]:
            reason = resp["blocked_reason"] or resp.get("error") or f"HTTP {resp.get('status_code')}"
            return {"status": "blocked", "evidence": [],
                    "blocked_reason": f"V2EX search.xml：{reason}",
                    "note": "改用 deeplink（google site:v2ex.com）人工核查"}
        evidence = self._parse(resp["text"], company, limit)
        return {"status": "ok", "evidence": evidence,
                "note": f"V2EX 解析 {len(evidence)} 条命中主题", "blocked_reason": ""}

    def _parse(self, xml_text: str, company: str, limit: int) -> List[Evidence]:
        out: List[Evidence] = []
        for m in list(self._ITEM_RE.finditer(xml_text or ""))[:limit]:
            title = clean_text(unescape_html(strip_tags(m.group("title") or "")), max_length=200)
            link = (m.group("link") or "").strip()
            desc = clean_text(unescape_html(strip_tags(m.group("desc") or "")), max_length=2000)
            date = clean_text(unescape_html(m.group("date") or ""), max_length=40)
            if not title and not desc:
                continue
            ev = Evidence(
                company=company, title=title, content=f"{title}。{desc}".strip(),
                url=link if link.startswith("http") else "", platform="V2EX",
                source_type=SOURCE_FORUM, layer="fetch", published_at=date,
            )
            out.append(annotate(ev))
        return out


class TiebaAdapter(SourceAdapter):
    """百度贴吧站内搜索结果页公开可读，帖子标题常直接写公司名+实况。"""

    platform = "tieba"
    source_type = SOURCE_FORUM
    category = "forum"
    requires = ("requests",)

    _THREAD_RE = re.compile(
        r'<a[^>]+href="(?P<href>/p/\d+[^"]*)"[^>]*>(?P<title>.*?)</a>'
        r'(?P<tail>.{0,600}?)</div>', re.S)

    def fetch(self, company: str, dimensions: List[str], city: str, industry: str,
              limit: int) -> Dict[str, Any]:
        from http_base import HttpFetcher
        fetcher = HttpFetcher(self._config)
        resp = fetcher.get("https://tieba.baidu.com/f/search/res",
                           params={"qw": company, "ie": "utf-8"}, use_cache=True)
        if not resp["ok"]:
            reason = resp["blocked_reason"] or resp.get("error") or f"HTTP {resp.get('status_code')}"
            return {"status": "blocked", "evidence": [],
                    "blocked_reason": f"贴吧搜索页：{reason}", "note": "转人工深链"}
        html = resp["text"]
        evidence: List[Evidence] = []
        seen = set()
        for m in self._THREAD_RE.finditer(html):
            href = m.group("href")
            url = "https://tieba.baidu.com" + href.split("&")[0]
            if url in seen:
                continue
            seen.add(url)
            title = clean_text(strip_tags(m.group("title")), max_length=200)
            tail = clean_text(strip_tags(m.group("tail")), max_length=800)
            if not title or company not in (title + tail):
                # 贴吧结果页会混入无关热帖；不含公司名的标题不足以指向本主体，丢弃而不是入库
                continue
            ev = Evidence(
                company=company, title=title,
                content=f"{title}。{tail}".strip(), url=url, platform="百度贴吧",
                source_type=SOURCE_FORUM, layer="fetch",
            )
            evidence.append(annotate(ev))
            if len(evidence) >= limit:
                break
        return {"status": "ok", "evidence": evidence,
                "note": f"贴吧解析 {len(evidence)} 条含公司名帖子", "blocked_reason": ""}


ADAPTER_CLASSES = [
    ZhihuAdapter, V2exAdapter, DoubanAdapter, TiebaAdapter,
    NowcoderAdapter, OnePoint3AcresAdapter, RedditGlassdoorAdapter,
]


def build_adapters(platforms: Any = None, config: Any = None) -> List[SourceAdapter]:
    return [cls(platforms=platforms, config=config) for cls in ADAPTER_CLASSES]
