"""数据模型：Evidence（最小事实单元）、Company、VettingReport。

所有上层模块只通过这些结构交换数据，不传裸 dict，避免字段漂移。
dict 之间互转用 to_dict / from_dict，保证可以原样落 JSON 台账。
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Iterable, List, Optional

from utils import (
    canonicalize_url, clean_text, company_match_key, content_fingerprint,
    normalize_company_name, now_iso, stable_id,
)

LAYER_MCP = "mcp"
LAYER_FETCH = "fetch"
LAYER_MANUAL = "manual"
LAYER_USER = "user"
LAYERS = (LAYER_MCP, LAYER_FETCH, LAYER_MANUAL, LAYER_USER)

SOURCE_RECRUITMENT = "recruitment"
SOURCE_SOCIAL = "social"
SOURCE_FORUM = "forum"
SOURCE_AUTHORITATIVE = "authoritative"
SOURCE_REVIEW = "review"
SOURCE_USER = "user_input"
SOURCE_TYPES = (SOURCE_RECRUITMENT, SOURCE_SOCIAL, SOURCE_FORUM,
                SOURCE_AUTHORITATIVE, SOURCE_REVIEW, SOURCE_USER)

POLARITY_NEG = "negative"
POLARITY_POS = "positive"
POLARITY_NEU = "neutral"


def _as_list(value: Any) -> List[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple, set)):
        return [v for v in value if v]
    return [value]


@dataclass
class Evidence:
    """一条可溯源的事实记录。一条帖子/一条判决/一段用户转述 = 一条 Evidence。"""

    company: str = ""
    title: str = ""
    content: str = ""
    url: str = ""
    platform: str = ""
    source_type: str = SOURCE_USER
    layer: str = LAYER_USER
    author: str = ""
    published_at: str = ""
    collected_at: str = ""
    dimensions: List[str] = field(default_factory=list)
    topics: List[str] = field(default_factory=list)
    polarity: str = POLARITY_NEU
    confidence: float = 0.5
    base_confidence: float = 0.0
    credibility: float = 0.5
    credibility_notes: List[str] = field(default_factory=list)
    quote: str = ""
    excerpt: str = ""
    location: str = ""
    industry: str = ""
    insider: bool = False
    corroborated_by: List[str] = field(default_factory=list)
    legal_basis: List[str] = field(default_factory=list)
    dedup_key: str = ""
    id: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.company = normalize_company_name(self.company)
        self.url = (self.url or "").strip()
        self.title = clean_text(self.title, max_length=200)
        self.content = clean_text(self.content, max_length=6000)
        self.quote = clean_text(self.quote, max_length=600)
        self.excerpt = clean_text(self.excerpt or self.content, max_length=400)
        self.collected_at = self.collected_at or now_iso()
        self.confidence = max(0.0, min(1.0, float(self.confidence or 0)))
        if not self.dedup_key:
            self.dedup_key = self._build_dedup_key()
        if not self.id:
            self.id = stable_id(self.dedup_key, self.company, self.platform)
        if self.layer not in LAYERS:
            self.layer = LAYER_USER
        if self.source_type not in SOURCE_TYPES:
            self.source_type = SOURCE_USER

    def _build_dedup_key(self) -> str:
        # 有链接时以链接为主键（同一页面的不同跟踪参数会归并）；
        # 无链接时退到内容指纹 + 平台 + 公司，避免不同来源的同篇内容重复计分。
        if self.url:
            return "u:" + stable_id(canonicalize_url(self.url))
        body = self.content or self.title
        return "c:" + content_fingerprint(body, extra=f"{self.platform}|{self.company}")

    @property
    def canonical_url(self) -> str:
        return canonicalize_url(self.url) if self.url else ""

    @property
    def match_key(self) -> str:
        return company_match_key(self.company)

    @property
    def is_negative(self) -> bool:
        return self.polarity == POLARITY_NEG

    @property
    def is_positive(self) -> bool:
        return self.polarity == POLARITY_POS

    @property
    def negative_dimensions(self) -> List[str]:
        return [d for d in (self.dimensions or []) if not d.startswith(("good_", "worklife_", "growth_", "stability_"))]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "Evidence":
        if isinstance(payload, cls):
            return payload
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        clean = {k: v for k, v in (payload or {}).items() if k in known}
        return cls(**clean)

    def short_label(self) -> str:
        who = self.author or "匿名"
        when = self.published_at or "日期未知"
        plat = self.platform or self.source_type
        return f"{plat}/{who}/{when}"


@dataclass
class Company:
    """被背调主体。同一实体不同写法通过 match_key 归并。"""

    name: str = ""
    legal_name: str = ""
    aliases: List[str] = field(default_factory=list)
    city: str = ""
    province: str = ""
    industry: str = ""
    scale: str = ""
    nature: str = ""
    founded: str = ""
    registered_capital: str = ""
    social_insured_count: Optional[int] = None
    business_status: str = ""
    official_registry_url: str = ""
    notes: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.name = normalize_company_name(self.name)
        self.legal_name = normalize_company_name(self.legal_name)
        self.aliases = [normalize_company_name(a) for a in _as_list(self.aliases) if a]

    @property
    def display_name(self) -> str:
        return self.legal_name or self.name

    @property
    def match_key(self) -> str:
        return company_match_key(self.display_name)

    @property
    def identity_keys(self) -> List[str]:
        keys = [company_match_key(n) for n in [self.name, self.legal_name, *self.aliases] if n]
        return sorted(set(k for k in keys if k))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "Company":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (payload or {}).items() if k in known})

    @classmethod
    def parse(cls, spec: Any) -> "Company":
        """接受字符串、dict 或 Company。"""
        if isinstance(spec, cls):
            return spec
        if isinstance(spec, dict):
            return cls.from_dict(spec)
        return cls(name=str(spec or ""))


@dataclass
class DimensionScore:
    code: str = ""
    name: str = ""
    short: str = ""
    category: str = "negative"
    score: float = 0.0
    level: str = "none"
    hits: int = 0
    weighted_hits: float = 0.0
    evidence_ids: List[str] = field(default_factory=list)
    legal_basis: List[str] = field(default_factory=list)
    insufficient_data: bool = True
    top_quotes: List[str] = field(default_factory=list)
    trend: str = ""
    #: 单位类型给出的解读校准（如机关"零仲裁"是口径缺失，不是用工规范）
    unit_note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "DimensionScore":
        if isinstance(payload, cls):
            return payload
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (payload or {}).items() if k in known})


@dataclass
class VettingReport:
    """一次背调的完整结论。可序列化后交给 output/ 渲染。"""

    subject: str = ""
    mode: str = "single_company"
    company: Optional[Company] = None
    companies: List[Company] = field(default_factory=list)
    question: str = ""
    generated_at: str = ""
    total_score: float = 0.0
    grade: str = "N/A"
    grade_label: str = "数据不足"
    color: str = "grey"
    advice: str = ""
    dimensions: List[DimensionScore] = field(default_factory=list)
    veto_items: List[Dict[str, Any]] = field(default_factory=list)
    evidence: List[Evidence] = field(default_factory=list)
    collection: Dict[str, Any] = field(default_factory=dict)
    comparison: Optional[Dict[str, Any]] = None
    timeline: Optional[Dict[str, Any]] = None
    salary: Optional[Dict[str, Any]] = None
    interview_questions: List[str] = field(default_factory=list)
    remedy_channels: List[Dict[str, Any]] = field(default_factory=list)
    legal_basis: List[Dict[str, Any]] = field(default_factory=list)
    gaps: List[str] = field(default_factory=list)
    disclaimers: List[str] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.generated_at = self.generated_at or now_iso()

    def dimension(self, code: str) -> Optional[DimensionScore]:
        for item in self.dimensions:
            if item.code == code:
                return item
        return None

    def negative_evidence(self) -> List[Evidence]:
        return [e for e in self.evidence if e.is_negative]

    def positive_evidence(self) -> List[Evidence]:
        return [e for e in self.evidence if e.is_positive]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "subject": self.subject,
            "mode": self.mode,
            "company": self.company.to_dict() if self.company else None,
            "companies": [c.to_dict() for c in self.companies],
            "question": self.question,
            "generated_at": self.generated_at,
            "total_score": round(float(self.total_score), 1),
            "grade": self.grade,
            "grade_label": self.grade_label,
            "color": self.color,
            "advice": self.advice,
            "dimensions": [d.to_dict() for d in self.dimensions],
            "veto_items": list(self.veto_items),
            "evidence": [e.to_dict() for e in self.evidence],
            "collection": dict(self.collection),
            "comparison": self.comparison,
            "timeline": self.timeline,
            "salary": self.salary,
            "interview_questions": list(self.interview_questions),
            "remedy_channels": list(self.remedy_channels),
            "legal_basis": list(self.legal_basis),
            "gaps": list(self.gaps),
            "disclaimers": list(self.disclaimers),
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "VettingReport":
        if isinstance(payload, cls):
            return payload
        payload = payload or {}
        report = cls(
            subject=payload.get("subject", ""),
            mode=payload.get("mode", "single_company"),
            company=Company.from_dict(payload.get("company")) if payload.get("company") else None,
            companies=[Company.from_dict(c) for c in _as_list(payload.get("companies"))],
            question=payload.get("question", ""),
            generated_at=payload.get("generated_at", ""),
            total_score=float(payload.get("total_score") or 0),
            grade=payload.get("grade", "N/A"),
            grade_label=payload.get("grade_label", ""),
            color=payload.get("color", "grey"),
            advice=payload.get("advice", ""),
            dimensions=[DimensionScore.from_dict(d) for d in _as_list(payload.get("dimensions"))],
            veto_items=list(_as_list(payload.get("veto_items"))),
            evidence=[Evidence.from_dict(e) for e in _as_list(payload.get("evidence"))],
            collection=dict(payload.get("collection") or {}),
            comparison=payload.get("comparison"),
            timeline=payload.get("timeline"),
            salary=payload.get("salary"),
            interview_questions=list(_as_list(payload.get("interview_questions"))),
            remedy_channels=list(_as_list(payload.get("remedy_channels"))),
            legal_basis=list(_as_list(payload.get("legal_basis"))),
            gaps=list(_as_list(payload.get("gaps"))),
            disclaimers=list(_as_list(payload.get("disclaimers"))),
            meta=dict(payload.get("meta") or {}),
        )
        return report


def evidence_from_dicts(items: Iterable[Dict[str, Any]]) -> List[Evidence]:
    out = []
    for item in items or []:
        if isinstance(item, Evidence):
            out.append(item)
        elif isinstance(item, dict):
            out.append(Evidence.from_dict(item))
    return out


def dedup_evidence(items: List[Evidence]) -> List[Evidence]:
    """按 dedup_key 保一，保留置信度更高、内容更长的那条，并合并维度与佐证来源。"""
    buckets: Dict[str, Evidence] = {}
    for item in items or []:
        existing = buckets.get(item.dedup_key)
        if existing is None:
            buckets[item.dedup_key] = item
            continue
        keep, drop = (item, existing) if item.confidence >= existing.confidence else (existing, item)
        merged_dims = list(dict.fromkeys(list(keep.dimensions) + list(drop.dimensions)))
        merged_topics = list(dict.fromkeys(list(keep.topics) + list(drop.topics)))
        merged_sources = list(dict.fromkeys(
            [drop.platform or drop.source_type] + list(keep.corroborated_by)))
        keep.dimensions, keep.topics = merged_dims, merged_topics
        keep.corroborated_by = [s for s in merged_sources if s]
        if not keep.url and drop.url:
            keep.url = drop.url
        if not keep.published_at and drop.published_at:
            keep.published_at = drop.published_at
        if not keep.quote and drop.quote:
            keep.quote = drop.quote
        keep.insider = keep.insider or drop.insider
        buckets[item.dedup_key] = keep
    return list(buckets.values())
