"""社媒平台适配器：微信公众号/微博/小红书/抖音/快手/B站/美篇。

只有 B站（direct_fetch=true）写了真实抓取：搜索接口 api.bilibili.com/x/web-interface/search/type
先访问主站拿 buvid cookie 再调接口；其余平台（小红书 x-s 签名、抖音 a_bogus/X-Bogus、
快手签名、微博登录墙）不写抓取代码，理由与招聘类相同——拿到反爬页会污染证据库。
微信公众号特殊：注册表标注 bridge，提示复用同目录 wechat-article-scraper 技能。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List

from models import Evidence, SOURCE_SOCIAL
from text_analysis import annotate
from utils import clean_text, get_logger, strip_tags

from source_base import SourceAdapter, resolve_dimensions

logger = get_logger("social")


class WechatMpAdapter(SourceAdapter):
    """公众号：不给假抓取，给搜狗微信深链 + 指向 wechat-article-scraper 的桥接提示。"""

    platform = "wechat_mp"
    source_type = SOURCE_SOCIAL
    category = "social"

    def search(self, company: str, dimensions=None, city: str = "", industry: str = "",
               limit: int = 20) -> Dict[str, Any]:
        out = super().search(company, dimensions, city, industry, limit)
        skill = str(self.entry.get("bridge_skill") or "wechat-article-scraper")
        out["note"] = (out.get("note") or "") + f" 建议改用同目录技能『{skill}』抓公众号文章，再用 manual_intake 回填"
        out["meta"] = {"bridge_skill": skill}
        return out


class WeiboAdapter(SourceAdapter):
    platform = "weibo"
    source_type = SOURCE_SOCIAL
    category = "social"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class XiaohongshuAdapter(SourceAdapter):
    platform = "xiaohongshu"
    source_type = SOURCE_SOCIAL
    category = "social"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class DouyinAdapter(SourceAdapter):
    platform = "douyin"
    source_type = SOURCE_SOCIAL
    category = "social"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class KuaishouAdapter(SourceAdapter):
    platform = "kuaishou"
    source_type = SOURCE_SOCIAL
    category = "social"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class MeipianAdapter(SourceAdapter):
    platform = "meipian"
    source_type = SOURCE_SOCIAL
    category = "social"

    def fetch(self, company, dimensions, city, industry, limit):
        raise NotImplementedError


class BilibiliAdapter(SourceAdapter):
    """B站搜索接口公开可用（需先拿 buvid cookie），是第②层少数能真跑通的站内源。"""

    platform = "bilibili"
    source_type = SOURCE_SOCIAL
    category = "social"
    requires = ("requests",)

    _HOME = "https://www.bilibili.com/"

    def fetch(self, company: str, dimensions: List[str], city: str, industry: str,
              limit: int) -> Dict[str, Any]:
        from http_base import HttpFetcher
        fetcher = HttpFetcher(self._config)
        endpoint = str(self.entry.get("api_endpoint") or
                       "https://api.bilibili.com/x/web-interface/search/type")
        session = fetcher.session
        try:
            # 先访问主站领 buvid3 cookie：无 cookie 直接调接口会被 -412 拒
            session.get(self._HOME, timeout=fetcher.timeout, proxies=fetcher.proxies)
            resp = fetcher.get(endpoint, params={"search_type": "video", "keyword": company},
                               referer="https://search.bilibili.com/", use_cache=True)
        except Exception as exc:
            return {"status": "blocked", "evidence": [],
                    "blocked_reason": f"B站接口访问异常：{exc}"[:200], "note": ""}
        if not resp["ok"]:
            reason = resp["blocked_reason"] or resp.get("error") or f"HTTP {resp.get('status_code')}"
            return {"status": "blocked", "evidence": [],
                    "blocked_reason": f"B站搜索接口：{reason}", "note": "接口被风控，转人工深链"}
        try:
            payload = json.loads(resp["text"])
        except (json.JSONDecodeError, ValueError):
            return {"status": "blocked", "evidence": [],
                    "blocked_reason": "B站接口返回非 JSON（大概率风控页）", "note": ""}
        if payload.get("code") != 0:
            return {"status": "blocked", "evidence": [],
                    "blocked_reason": f"B站接口返回 code={payload.get('code')}", "note": ""}
        items = ((payload.get("data") or {}).get("result")) or []
        evidence: List[Evidence] = []
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            bvid = str(item.get("bvid") or "")
            url = f"https://www.bilibili.com/video/{bvid}" if bvid else ""
            title = clean_text(strip_tags(str(item.get("title") or "")), max_length=200)
            desc = clean_text(strip_tags(str(item.get("description") or "")), max_length=1200)
            published = ""
            ts = item.get("senddate") or item.get("pubdate")
            if isinstance(ts, (int, float)) and ts > 0:
                published = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
            ev = Evidence(
                company=company, title=title,
                content=f"{title}。{desc}".strip(), url=url,
                platform="B站", source_type=SOURCE_SOCIAL,
                layer="fetch", author=str(item.get("author") or ""),
                published_at=published,
                meta={"play": item.get("play"), "danmaku": item.get("video_review")},
            )
            evidence.append(annotate(ev))
        note = f"抓到 {len(evidence)} 条视频结果，其中含风险信号/公司名的保留"
        return {"status": "ok", "evidence": evidence, "note": note, "blocked_reason": ""}


ADAPTER_CLASSES = [
    WechatMpAdapter, WeiboAdapter, XiaohongshuAdapter, DouyinAdapter,
    KuaishouAdapter, BilibiliAdapter, MeipianAdapter,
]


def build_adapters(platforms: Any = None, config: Any = None) -> List[SourceAdapter]:
    return [cls(platforms=platforms, config=config) for cls in ADAPTER_CLASSES]
