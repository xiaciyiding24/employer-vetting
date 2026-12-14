"""评论与帖子的倾向/主题聚类：把「大家怎么看他家」拆成可核对的分主题样本统计。

主题维度取自 data/risk_taxonomy.json 的 topic_tags（HR / 部门领导 / 同事 / 考核目标 /
待遇 / 工时 / 成长 / 文化 / 面试 / 裁员），共 10 个对象；每个对象给正负比例、
加权净倾向、代表原文与样本量。人群维度用 Evidence.insider 加文本自述线索分成
在职 / 离职 / 面试者 / 未知，避免把候选人的面试体验和员工的在职体验混在一起。

★ 反编造与小样本约束：
  - 主题样本 < 3 条时只标 low_sample，不给任何倾向结论。
  - 结论只描述样本内的正负分布，不外推为「全体员工都认为」。
  - 每条代表原文都必须来自具体证据（带 evidence_id），不做改写或拼接。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from models import Evidence, POLARITY_NEG, POLARITY_NEU, POLARITY_POS, SOURCE_USER
from text_analysis import dimension_meta, tag_topics
from utils import clean_text, clamp, evidence_text, get_logger, load_config, load_taxonomy

logger = get_logger("sentiment")

MIN_TOPIC_SAMPLES = 3
MAX_QUOTES_PER_TOPIC = 2

# 与 risk_taxonomy.topic_tags 的键一一对应；文案只用于展示。
TOPIC_LABELS: Dict[str, str] = {
    "hr": "HR/面试官", "leader": "部门领导", "colleague": "同事", "target": "考核目标",
    "compensation": "待遇", "workload": "工时", "growth": "成长", "culture": "文化",
    "interview": "面试", "layoff": "裁员",
}

_STATUS_CUES: List[Tuple[str, Tuple[str, ...]]] = [
    ("离职", ("已离职", "离职后", "离职那天", "前员工", "以前在这", "从这家离开", "被裁",
              "优化走了", "已毕业", "待过两年", "曾在这", "老东家")),
    ("在职", ("在职", "还在里面", "目前在这", "本人就在", "还在干", "仍在这", "刚下班", "正加班")),
    ("面试者", ("面试时", "约面", "一面", "二面", "三面", "笔试", "面完", "刚面", "候选人",
                 "面过这家", "面了三次", "拿了这个offer", "还没入职")),
]

_LEAK_CUES = ("听说", "据说", "朋友说", "我老公", "我朋友在", "面试完感觉")


def text_of(item: Evidence) -> str:
    return evidence_text(item, max_length=3000)


def topics_of(item: Evidence) -> List[str]:
    """优先用 annotate 已写入的 topics，缺失时现算，保证单独调用也能跑。"""
    tags = [t for t in (item.topics or []) if t in TOPIC_LABELS]
    if tags:
        return tags
    try:
        return [t for t in tag_topics(text_of(item)) if t in TOPIC_LABELS]
    except Exception:                      # 主题引擎异常不应影响统计输出
        return []


def weight_of(item: Evidence) -> float:
    """单条证据的统计权重 = 置信度 × 可信度（缺可信度时退回置信度）。"""
    confidence = clamp(float(item.confidence or 0.0), 0.0, 1.0)
    credibility = clamp(float(item.credibility or confidence), 0.0, 1.0)
    return round(confidence * credibility, 4)


def status_of(item: Evidence) -> str:
    """判断发帖人身份口径：在职 / 离职 / 面试者 / 外部传闻 / 未知。"""
    body = text_of(item)
    for status, cues in _STATUS_CUES:
        if any(cue in body for cue in cues):
            return status
    if item.insider:
        return "在职" if item.polarity != POLARITY_NEU else "内部人（状态未明）"
    if any(cue in body for cue in _LEAK_CUES):
        return "外部传闻"
    if item.source_type == SOURCE_USER:
        return "用户提供（身份未明）"
    return "未知"


def _quote_of(item: Evidence, limit: int = 160) -> str:
    return clean_text(item.quote or item.excerpt or item.content or item.title, max_length=limit)


def polarity_counts(items: Sequence[Evidence]) -> Dict[str, Any]:
    """一组证据的极性计数与加权净倾向。净倾向区间 [-1, 1]，只看样本内分布。"""
    counts = {POLARITY_NEG: 0, POLARITY_POS: 0, POLARITY_NEU: 0}
    weighted = {POLARITY_NEG: 0.0, POLARITY_POS: 0.0, POLARITY_NEU: 0.0}
    for item in items:
        polarity = item.polarity if item.polarity in counts else POLARITY_NEU
        counts[polarity] += 1
        weighted[polarity] += weight_of(item)
    total = sum(weighted.values())
    net = round((weighted[POLARITY_POS] - weighted[POLARITY_NEG]) / total, 3) if total else 0.0
    ratio = round(counts[POLARITY_NEG] / len(items), 3) if items else 0.0
    positive_ratio = round(counts[POLARITY_POS] / len(items), 3) if items else 0.0
    return {"samples": len(items), "negative": counts[POLARITY_NEG], "positive": counts[POLARITY_POS],
            "neutral": counts[POLARITY_NEU], "negative_ratio": ratio, "positive_ratio": positive_ratio,
            "weighted_negative": round(weighted[POLARITY_NEG], 3),
            "weighted_positive": round(weighted[POLARITY_POS], 3),
            "weighted_total": round(total, 3), "net_sentiment": net}


def label_for(net: float, samples: int) -> str:
    """净倾向的文字标签。样本 <3 时一律『不足以判断』。"""
    if samples < MIN_TOPIC_SAMPLES:
        return "样本不足，不作判断"
    if net <= -0.5:
        return "明显偏负面"
    if net <= -0.2:
        return "偏负面"
    if net < 0.2:
        return "褒贬不一"
    if net < 0.5:
        return "偏正面"
    return "明显偏正面"


def topic_breakdown(evidence: Sequence[Evidence],
                    codes: Optional[Sequence[str]] = None) -> Dict[str, Dict[str, Any]]:
    """按主题对象分别统计。样本不足的主题不给结论。codes 缺省时覆盖全部 10 个主题。"""
    items = [i for i in (evidence or []) if i is not None]
    selected = [(c, TOPIC_LABELS[c]) for c in codes if c in TOPIC_LABELS] if codes else list(TOPIC_LABELS.items())
    out: Dict[str, Dict[str, Any]] = {}
    for code, label in selected:
        picked = [i for i in items if code in topics_of(i)]
        stats = polarity_counts(picked)
        samples = stats["samples"]
        low = samples < MIN_TOPIC_SAMPLES
        ranked = sorted(picked, key=lambda i: -weight_of(i))
        quotes: List[Dict[str, Any]] = []
        negative_first = [i for i in ranked if i.polarity == POLARITY_NEG]
        positive_first = [i for i in ranked if i.polarity == POLARITY_POS]
        for item in (negative_first[:1] + positive_first[:1] + ranked):
            if len(quotes) >= MAX_QUOTES_PER_TOPIC:
                break
            text = _quote_of(item)
            if not text or any(q["quote"] == text for q in quotes):
                continue
            quotes.append({"quote": text, "evidence_id": item.id, "polarity": item.polarity,
                           "platform": item.platform or item.source_type,
                           "published_at": item.published_at or "", "status": status_of(item)})
        detail = ""
        if not low:
            if not negative_first:
                detail = "样本内无负面表述"
            else:
                codes = sorted({d for i in negative_first for d in (i.dimensions or []) if d})
                names = list(dict.fromkeys(
                    clean_text(str(dimension_meta(c).get("name") or c), max_length=20) for c in codes))
                detail = ("负面集中在：" + "、".join(names)) if names else                     "负面表述未带维度标注，请回看代表原文"
        out[code] = {
            "code": code, "label": label,
            **stats,
            "low_sample": low,
            "min_samples_required": MIN_TOPIC_SAMPLES,
            "conclusion": "" if low else label_for(stats["net_sentiment"], samples),
            "representative_quotes": quotes,
            "negative_detail": detail,
            "evidence_ids": [i.id for i in picked],
            "missing": [f"{label}主题样本 {samples} 条（<{MIN_TOPIC_SAMPLES} 条不出结论）"] if low else [],
        }
    return out


def group_by_status(evidence: Sequence[Evidence]) -> Dict[str, Dict[str, Any]]:
    """按发帖人身份分组，看不同人群的不满是否指向同一主题。"""
    items = [i for i in (evidence or []) if i is not None]
    groups: Dict[str, List[Evidence]] = {}
    for item in items:
        groups.setdefault(status_of(item), []).append(item)
    out: Dict[str, Dict[str, Any]] = {}
    for name, picked in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        stats = polarity_counts(picked)
        topic_hits: Dict[str, int] = {}
        for item in picked:
            for code in topics_of(item):
                topic_hits[code] = topic_hits.get(code, 0) + 1
        top_topics = sorted(topic_hits.items(), key=lambda kv: -kv[1])[:5]
        out[name] = {
            "status": name, **stats,
            "top_topics": [{"code": c, "label": TOPIC_LABELS.get(c, c), "count": n} for c, n in top_topics],
            "insider_count": sum(1 for i in picked if i.insider),
            "evidence_ids": [i.id for i in picked],
            "note": ("该组样本 < %d，倾向差异不可解读" % MIN_TOPIC_SAMPLES
                     if stats["samples"] < MIN_TOPIC_SAMPLES else
                     "组内主题分布只描述本组样本，不代表全体员工"),
        }
    return out


def cross_matrix(evidence: Sequence[Evidence]) -> Dict[str, Any]:
    """主题 × 身份 的交叉计数，供 output/ 直接画表。"""
    items = [i for i in (evidence or []) if i is not None]
    statuses = sorted({status_of(i) for i in items})
    rows: List[Dict[str, Any]] = []
    for code, label in TOPIC_LABELS.items():
        row: Dict[str, Any] = {"code": code, "label": label, "cells": {}}
        negatives: Dict[str, int] = {}
        total = 0
        for status in statuses:
            picked = [i for i in items if status_of(i) == status and code in topics_of(i)]
            row["cells"][status] = len(picked)
            negatives[status] = sum(1 for i in picked if i.polarity == POLARITY_NEG)
            total += len(picked)
        row["negative_cells"] = negatives
        row["total"] = total
        row["low_sample"] = total < MIN_TOPIC_SAMPLES
        rows.append(row)
    return {"statuses": statuses, "rows": rows,
            "note": "交叉表用于定位『哪类人更不满哪个主题』；单元格计数 <3 时不要读出差异。"}


def overall(evidence: Sequence[Evidence]) -> Dict[str, Any]:
    """总体口径：样本量、平台分布、正负比例与最集中的主题。"""
    items = [i for i in (evidence or []) if i is not None]
    stats = polarity_counts(items)
    breakdown = topic_breakdown(items)
    ranked = sorted([b for b in breakdown.values() if not b["low_sample"]],
                    key=lambda b: b["net_sentiment"])
    platforms: Dict[str, int] = {}
    for item in items:
        key = item.platform or item.source_type or "未标注来源"
        platforms[key] = platforms.get(key, 0) + 1
    corroboration = sum(1 for i in items if (i.corroborated_by or []))
    return {
        **stats,
        "platforms": platforms,
        "corroborated_samples": corroboration,
        "most_negative_topics": [{"code": b["code"], "label": b["label"],
                                  "net_sentiment": b["net_sentiment"], "samples": b["samples"]}
                                 for b in ranked[:3]],
        "most_positive_topics": [{"code": b["code"], "label": b["label"],
                                  "net_sentiment": b["net_sentiment"], "samples": b["samples"]}
                                 for b in list(reversed(ranked))[:3] if b["net_sentiment"] > 0],
        "insufficient_topics": [b["label"] for b in breakdown.values() if b["low_sample"]],
        "usability": "usable" if stats["samples"] >= MIN_TOPIC_SAMPLES else "too_few_samples",
    }


def analyze(evidence: List[Evidence], config: Optional[Dict[str, Any]] = None,
            focus: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """评论倾向与主题聚类总入口。focus 可限定只看某几个主题代码。"""
    cfg = config or load_config()
    items = [i for i in (evidence or []) if i is not None]
    allowed = [f for f in (focus or []) if f in TOPIC_LABELS]
    if allowed:
        wanted = set(allowed)
        items = [i for i in items if wanted & set(topics_of(i))]
    breakdown = topic_breakdown(items, allowed or None)
    summary = overall(items)
    groups = group_by_status(items)
    matrix = cross_matrix(items)

    note_source = (load_taxonomy() or {}).get("topic_tags", {}).get("note", "")
    # 只有『有样本但不够 3 条』的主题才算缺口；压根没样本的主题不算数据缺失。
    insufficient_topics = [b["label"] for b in breakdown.values()
                           if b["low_sample"] and b["samples"] > 0]
    return {
        "overall": summary,
        "topics": breakdown,
        "status_groups": groups,
        "cross_matrix": matrix,
        "sample_total": len(items),
        "min_topic_samples": MIN_TOPIC_SAMPLES,
        "insufficient_topics": insufficient_topics,
        "insufficient_data": len(items) < MIN_TOPIC_SAMPLES,
        "missing": ([] if len(items) >= MIN_TOPIC_SAMPLES
                    else [f"评论/帖子样本（现有 {len(items)} 条，少于 {MIN_TOPIC_SAMPLES} 条时整体倾向不可用）"]) +
                   [f"{t}主题样本不足" for t in insufficient_topics],
        "notes": [
            note_source or "主题标签取自 risk_taxonomy.topic_tags。",
            "同一帖子可能命中多个主题，因此各主题样本数之和可能大于总样本数。",
            "身份分组依据文本自述线索，误分不可避免；重要结论请回到原始帖子核对。",
        ],
        "disclaimer": ("评价类样本存在自选择偏差（不满的人更爱发帖），正负比例不能等同于全员满意度；"
                       "平台水军与竞品发帖、离职者情绪化表述都会影响分布；"
                       "本模块只呈现样本内分布与原文，不给『公司文化好/坏』这类超出样本的结论。"),
    }


__all__ = [
    "analyze", "topic_breakdown", "group_by_status", "cross_matrix", "overall",
    "polarity_counts", "status_of", "topics_of", "weight_of", "label_for",
    "TOPIC_LABELS", "MIN_TOPIC_SAMPLES",
]
