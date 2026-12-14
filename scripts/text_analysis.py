"""文本命中引擎：按 risk_taxonomy.json 做关键词/正则匹配、否定窗口反转、主题归类、置信度与可信度计算。

关键设计（这些是误判的来源，不是可选优化）：
  - 否定窗口：'不加班' 含 '加班'，若不做窗口检查会把好评算成负面证据。
  - 分档置信度：strong/medium/weak 三档，weak 单独出现不足以支撑结论。
  - 反向表述：positive_counters 命中时该维度按正面处理，避免'从不裁员'被裁维度吃掉。
  - 可信度是独立于命中强度的轴：孤证、超短、转述语气、三年前的信息都要扣分。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from models import (
    Evidence, POLARITY_NEG, POLARITY_NEU, POLARITY_POS, SOURCE_AUTHORITATIVE,
)
from utils import age_days, clamp, clean_text, get_logger, load_taxonomy

logger = get_logger("text")

_TIER_ORDER = ("strong", "medium", "weak")
_CN_ALT = lambda words: "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))

_cache: Dict[str, Any] = {}


# ---------------------------------------------------------------------------
# 规则装载
# ---------------------------------------------------------------------------

def get_rules(force: bool = False) -> Dict[str, Any]:
    if _cache and not force:
        return _cache
    taxonomy = load_taxonomy()
    dims = taxonomy.get("dimensions") or []
    tiers = taxonomy.get("confidence_by_tier") or {"strong": 0.9, "medium": 0.65, "weak": 0.35}
    negations = list(taxonomy.get("negations") or [])
    window = int(taxonomy.get("negation_window") or 6)

    compiled: List[Dict[str, Any]] = []
    for dim in dims:
        keywords = dim.get("keywords") or {}
        entry = {
            "code": dim.get("code", ""),
            "name": dim.get("name", ""),
            "short": dim.get("short", ""),
            "category": dim.get("category", "negative"),
            "severity": dim.get("severity", "medium"),
            "weight": float(dim.get("weight") or 1.0),
            "veto": bool(dim.get("veto")),
            "legal_basis": list(dim.get("legal_basis") or []),
            "tiers": {},
            "patterns": [],
            "counters": list(dim.get("positive_counters") or []),
        }
        for tier in _TIER_ORDER:
            raw_words = [w for w in (keywords.get(tier) or []) if w]
            # 单字关键词（裁/骂/雷/坑…）在中文里必然产生子串误伤：
            # "劳动仲裁" 会命中裁员维度的 "裁"。长度门槛是必要的，不是洁癖。
            words = [w for w in raw_words if len(w.strip()) >= 2]
            dropped = len(raw_words) - len(words)
            if dropped:
                logger.debug("维度 %s 丢弃 %d 个过短关键词", dim.get("code"), dropped)
            if not words:
                continue
            entry["tiers"][tier] = {
                "words": words,
                "confidence": float(tiers.get(tier, 0.5)),
                "regex": re.compile(_CN_ALT(words), re.IGNORECASE),
            }
        for raw in dim.get("patterns") or []:
            try:
                entry["patterns"].append((raw, re.compile(raw, re.IGNORECASE)))
            except re.error as exc:
                logger.warning("维度 %s 正则无法编译，已跳过：%s (%s)", dim.get("code"), raw, exc)
        entry["counter_regex"] = re.compile(_CN_ALT(entry["counters"]), re.IGNORECASE) if entry["counters"] else None
        compiled.append(entry)

    _cache.clear()
    _cache.update({
        "dimensions": compiled,
        "by_code": {d["code"]: d for d in compiled},
        "negations": negations,
        "negation_regex": re.compile(_CN_ALT(negations), re.IGNORECASE) if negations else None,
        "negation_window": max(1, window),
        "exculpatory_after": list(taxonomy.get("exculpatory_after") or []),
        "exculpatory_before": list(taxonomy.get("exculpatory_before") or []),
        "topic_tags": (taxonomy.get("topic_tags") or {}),
        "credibility": (taxonomy.get("credibility_rules") or {}),
        "veto_rules": (taxonomy.get("veto_rules") or []),
        "grading": (taxonomy.get("grading") or {}),
        "tier_confidence": tiers,
    })
    return _cache


def dimension_codes(category: Optional[str] = None) -> List[str]:
    rules = get_rules()
    return [d["code"] for d in rules["dimensions"] if category is None or d["category"] == category]


def dimension_meta(code: str) -> Dict[str, Any]:
    return get_rules()["by_code"].get(code, {})


def all_dimension_names() -> Dict[str, str]:
    return {d["code"]: d["name"] for d in get_rules()["dimensions"]}


# ---------------------------------------------------------------------------
# 否定检测
# ---------------------------------------------------------------------------

def _is_negated(text: str, start: int, rules: Dict[str, Any]) -> bool:
    """看关键词前方窗口内是否有否定词。窗口按字符数计，中文无需分词。"""
    neg_re = rules.get("negation_regex")
    if not neg_re:
        return False
    window = rules.get("negation_window", 6)
    prefix = text[max(0, start - window - 4):start]
    matches = list(neg_re.finditer(prefix))
    if not matches:
        return False
    last = matches[-1]
    gap = start - (last.end() + max(0, start - window - 4))
    return gap <= window + 2


def _is_exculpatory(text: str, start: int, end: int, rules: Dict[str, Any]) -> bool:
    """排除性表述检测。只查前窗会漏掉否定后置的句式：

      '查了裁判文书网没找到' / '网上看不到这家公司的仲裁记录'
      '有劳动仲裁吗？'        ← 提问不是陈述，不能当证据

    这三种在真实语料里都很常见，漏掉会让工具频繁误报。
    """
    after = text[end:end + 16]
    for phrase in rules.get("exculpatory_after") or []:
        if phrase and phrase in after:
            return True
    before = text[max(0, start - 14):start]
    for phrase in rules.get("exculpatory_before") or []:
        if phrase and phrase in before:
            return True
    # 句子级提问判定：命中点所在句子是疑问句
    left = max(text.rfind("。", 0, start), text.rfind("！", 0, start),
               text.rfind("？", 0, start), text.rfind("\n", 0, start), -1)
    right_candidates = [text.find(".", end), text.find("？", end), text.find("!", end),
                        text.find("\n", end), len(text)]
    right = min(c for c in right_candidates if c >= 0)
    sentence = text[left + 1:right + 1]
    if ("？" in sentence or "?" in sentence or sentence.rstrip().endswith("吗")
            or "吗？" in sentence or "么？" in sentence):
        return True
    return False


# ---------------------------------------------------------------------------
# 命中扫描
# ---------------------------------------------------------------------------

def scan_hits(text: str, code_filter: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """扫描文本，返回命中列表。每项含 code/tier/confidence/matched/position/polarity。"""
    body = clean_text(text or "", max_length=8000)
    if not body:
        return []
    rules = get_rules()
    wanted = set(code_filter) if code_filter else None
    hits: List[Dict[str, Any]] = []

    for dim in rules["dimensions"]:
        if wanted and dim["code"] not in wanted:
            continue
        best: Optional[Dict[str, Any]] = None

        for tier in _TIER_ORDER:
            bundle = dim["tiers"].get(tier)
            if not bundle:
                continue
            for m in bundle["regex"].finditer(body):
                matched = m.group(0)
                negated = _is_negated(body, m.start(), rules) or _is_exculpatory(
                    body, m.start(), m.end(), rules)
                cand = {
                    "code": dim["code"],
                    "dimension_name": dim["name"],
                    "category": dim["category"],
                    "tier": tier,
                    "confidence": bundle["confidence"],
                    "matched": matched,
                    "position": m.start(),
                    "negated": negated,
                    "kind": "keyword",
                }
                if best is None or _rank(cand) > _rank(best):
                    best = cand

        for raw, compiled in dim["patterns"]:
            m = compiled.search(body)
            if not m:
                continue
            # 正则的前窗否定要查，但窗口只到匹配起点为止：
            # "(裁|辞退).{0,6}(不|没|拒|未).{0,4}(赔|补偿)" 里的"不"在句式内部，
            # 前窗看到的是"公司"这类主语，不会误判；而"不收押金"的"不"在起点之前，
            # 属于真否定，必须挡掉——否则合规声明会被当成违规证据。
            negated = (_is_negated(body, m.start(), rules)
                       or _is_exculpatory(body, m.start(), m.end(), rules))
            # 正则一般写的是具体违规句式，置信度取 strong 与 medium 之间
            cand = {
                "code": dim["code"],
                "dimension_name": dim["name"],
                "category": dim["category"],
                "tier": "strong" if dim["tiers"].get("strong") else "medium",
                "confidence": min(0.9, (rules["tier_confidence"].get("strong", 0.9) + rules["tier_confidence"].get("medium", 0.65)) / 2),
                "matched": clean_text(m.group(0), max_length=80),
                "position": m.start(),
                "negated": negated,
                "kind": "pattern",
                "pattern": raw,
            }
            if best is None or _rank(cand) > _rank(best):
                best = cand

        if best is None:
            continue

        # 反向表述优先：命中 positive_counters 且位置更靠前/同级，则该维度按正面计
        counter_hit = None
        if dim["counter_regex"]:
            cm = dim["counter_regex"].search(body)
            if cm:
                counter_hit = cm

        if counter_hit and (best["negated"] or counter_hit.start() <= best["position"]
                            or best["tier"] == "weak"):
            hits.append({
                "code": dim["code"],
                "dimension_name": dim["name"],
                "category": dim["category"],
                "tier": "counter",
                "confidence": 0.75,
                "matched": clean_text(counter_hit.group(0), max_length=80),
                "position": counter_hit.start(),
                "negated": False,
                "kind": "counter",
                "polarity": POLARITY_POS,
            })
            continue

        if best["negated"]:
            # 否定掉的是负面关键词 → 该条本身是正面表述（如"不收押金"）
            hits.append({
                "code": dim["code"],
                "dimension_name": dim["name"],
                "category": dim["category"],
                "tier": "negated",
                "confidence": 0.6,
                "matched": clean_text(best["matched"], max_length=80),
                "position": best["position"],
                "negated": True,
                "kind": best["kind"],
                "polarity": POLARITY_POS if dim["category"] == "negative" else POLARITY_NEG,
            })
            continue

        hits.append({
            "code": best["code"],
            "dimension_name": dim["name"],
            "category": dim["category"],
            "tier": best["tier"],
            "confidence": best["confidence"],
            "matched": clean_text(best["matched"], max_length=80),
            "position": best["position"],
            "negated": False,
            "kind": best["kind"],
            "polarity": POLARITY_POS if dim["category"] == "positive" else POLARITY_NEG,
        })

    return hits


def _rank(hit: Dict[str, Any]) -> Tuple[int, int, int]:
    """排序先看不确定性再看档位：被否定/排除的命中绝不能盖掉同一维度里的真命中，
    否则一条违规句会被自己带否定词的兄弟命中顶掉。"""
    order = {"strong": 3, "counter": 3, "medium": 2, "negated": 2, "weak": 1}
    return (0 if hit.get("negated") else 1,
            order.get(hit.get("tier", "weak"), 0),
            len(hit.get("matched", "")))


def summarize_hits(text: str, code_filter: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """把 scan_hits 折成每维度一条，便于直接展示。"""
    hits = scan_hits(text, code_filter)
    per_dim: Dict[str, Dict[str, Any]] = {}
    for hit in hits:
        cur = per_dim.get(hit["code"])
        if cur is None or _rank(hit) > _rank(cur):
            per_dim[hit["code"]] = hit
    return {
        "hits": hits,
        "by_dimension": list(per_dim.values()),
        "negative_codes": [h["code"] for h in per_dim.values() if h["polarity"] == POLARITY_NEG and h["category"] == "negative"],
        "positive_codes": [h["code"] for h in per_dim.values() if h["polarity"] == POLARITY_POS],
    }


# ---------------------------------------------------------------------------
# 主题归类
# ---------------------------------------------------------------------------

def tag_topics(text: str) -> List[str]:
    """把评论归到用户关心的对象：HR/部门领导/同事/考核目标/待遇/工时/成长/文化/面试/裁员。"""
    body = clean_text(text or "", max_length=8000)
    if not body:
        return []
    tags_cfg = get_rules().get("topic_tags") or {}
    found = []
    for tag, words in tags_cfg.items():
        if tag in ("note",) or not isinstance(words, list):
            continue
        for word in words:
            if word and word.lower() in body.lower():
                found.append(tag)
                break
    return found


# ---------------------------------------------------------------------------
# 引文摘录
# ---------------------------------------------------------------------------

def extract_quote(text: str, around: int, span: int = 45, max_len: int = 200) -> str:
    """截取命中位置前后的上下文作为可核验引文，而不是整段正文。"""
    body = clean_text(text or "", max_length=8000)
    if not body:
        return ""
    start = max(0, around - span)
    end = min(len(body), around + span + 20)
    # 尽量按句子边界收，避免截半句话
    chunk = body[start:end]
    sentences = re.split(r"(?<=[。！？；!?;\n])", chunk)
    out = ""
    for sentence in sentences:
        if not sentence.strip():
            continue
        if len(out) + len(sentence) > max_len:
            break
        out += sentence
    return clean_text(out or chunk, max_length=max_len)


def find_best_quote(text: str, hit: Dict[str, Any]) -> str:
    body = clean_text(text or "", max_length=8000)
    matched = hit.get("matched") or ""
    pos = int(hit.get("position") or 0)
    if matched and body:
        idx = body.find(matched, max(0, pos - 5))
        if idx >= 0:
            pos = idx
    return extract_quote(body, pos)


# ---------------------------------------------------------------------------
# 可信度（独立于命中强度）
# ---------------------------------------------------------------------------

def compute_credibility(evidence: Evidence, corpus_size: int = 1) -> Tuple[float, List[str]]:
    """在 base_confidence 之上按来源与内容质量加减，返回 (credibility, 说明)。"""
    rules = get_rules().get("credibility") or {}
    value = float(evidence.base_confidence or evidence.confidence or 0.5)
    notes: List[str] = []

    def apply(delta: float, reason: str) -> None:
        nonlocal value
        value += delta
        notes.append(f"{reason}{'+' if delta >= 0 else ''}{delta:.2f}")

    for item in rules.get("high") or []:
        when, target = item.get("when"), item.get("equals")
        delta = float(item.get("delta") or 0)
        if when == "source_type" and evidence.source_type == target:
            apply(delta, item.get("reason", ""))
        elif when == "platform" and evidence.platform == target:
            apply(delta, item.get("reason", ""))
        elif when == "has_url" and target is True and evidence.url:
            apply(delta, item.get("reason", ""))
        elif when == "has_quote" and target is True and evidence.quote:
            apply(delta, item.get("reason", ""))
        elif when == "has_date" and target is True and evidence.published_at:
            apply(delta, item.get("reason", ""))
        elif when == "author_is_insider" and target is True and evidence.insider:
            apply(delta, item.get("reason", ""))
        elif when == "corroborated_by":
            count = len(evidence.corroborated_by or []) + 1
            if count >= int(item.get("min_count") or 3):
                apply(delta, f"{item.get('reason','')}（{count}个来源）")

    for item in rules.get("low") or []:
        when, target = item.get("when"), item.get("equals")
        delta = float(item.get("delta") or 0)
        if when == "source_type" and evidence.source_type == target:
            apply(delta, item.get("reason", ""))
        elif when == "content_too_short" and len(evidence.content or "") <= int(item.get("max_len") or 12):
            apply(delta, item.get("reason", ""))
        elif when == "single_source_only" and target is True and len(evidence.corroborated_by or []) == 0:
            apply(delta, item.get("reason", ""))
        elif when == "contains_hedging" and target is True:
            hedging = rules.get("hedging_words") or []
            if any(w in (evidence.content or "") for w in hedging):
                apply(delta, item.get("reason", ""))
        elif when == "age_over_days":
            age = age_days(evidence.published_at)
            if age is not None and age > int(item.get("max_age") or 1095):
                apply(delta, f"{item.get('reason','')}（{age}天前）")

    if evidence.layer == "user" and corpus_size == 0:
        apply(-0.05, "用户单方转述，无外部印证")

    return clamp(value, 0.1, 1.0), notes


# ---------------------------------------------------------------------------
# 证据标注：一条 Evidence 进来，补上维度/主题/引文/置信度
# ---------------------------------------------------------------------------

_INSIDER_RE = re.compile(
    r"(在职|离职|前员工|刚离职|待过|干过|在这家公司|我是(?:他们|该公司)员工|"
    r"员工回答|工牌|工号|应届入职|面过|面完|试用期|曾经在那|现在在这)", re.IGNORECASE)


def annotate(evidence: Evidence, code_filter: Optional[Iterable[str]] = None) -> Evidence:
    """就地把匹配结果写回 Evidence：dimensions / topics / polarity / quote / confidence / insider。

    已有显式 dimensions 的证据（例如工商司法侧的结构化结果）不会被覆盖，只做补充。
    """
    text = evidence.content or evidence.title
    hits = scan_hits(text, code_filter)
    if not hits and evidence.polarity == POLARITY_NEU and not evidence.dimensions:
        # 没命中任何规则：保持中立，置信度下调，避免"无信号"被当成"有信号"
        evidence.base_confidence = evidence.base_confidence or evidence.confidence or 0.35
        evidence.confidence = clamp(evidence.base_confidence * 0.8, 0.05, 1.0)
        evidence.topics = evidence.topics or tag_topics(text)
        if not evidence.quote:
            evidence.quote = extract_quote(text, min(60, max(0, len(text) // 3)))
        return evidence

    per_dim: Dict[str, Dict[str, Any]] = {}
    for hit in hits:
        cur = per_dim.get(hit["code"])
        if cur is None or _rank(hit) > _rank(cur):
            per_dim[hit["code"]] = hit

    negative = [h for h in per_dim.values()
                if h["category"] == "negative" and h["polarity"] == POLARITY_NEG and h["tier"] != "weak"]
    positive = [h for h in per_dim.values()
                if h["category"] == "positive" and h["polarity"] == POLARITY_POS and h["tier"] != "weak"]

    explicit = [d for d in (evidence.dimensions or []) if d]
    # weak 档只是"提到了这个词"，不构成信号：'加班看项目节奏' 不能算 996 证据。
    # 被否定/反向表述抵消的负面维度也不写入 dimensions——"从不拖欠工资"不是欠薪证据。
    negative_codes = list(dict.fromkeys(
        [h["code"] for h in negative if h["category"] == "negative"] + explicit))
    positive_codes = [h["code"] for h in positive if h["category"] == "positive"]

    if evidence.source_type == SOURCE_AUTHORITATIVE and negative:
        negative_codes = list(dict.fromkeys(negative_codes + explicit))

    evidence.dimensions = list(dict.fromkeys(negative_codes + positive_codes))
    contributing = [h for h in negative if h["category"] == "negative"] + positive
    if not contributing:
        # 只命中了被否定/反向抵消的负面词，或只命中了正面维度的裸名词：
        # 这是一条无信号文本，保持中立并压低置信度，不进入评分。
        evidence.polarity = POLARITY_NEU
        evidence.base_confidence = evidence.base_confidence or evidence.confidence or 0.35
        evidence.confidence = clamp(evidence.base_confidence * 0.8, 0.05, 1.0)
        evidence.topics = evidence.topics or tag_topics(text)
        if not evidence.quote:
            evidence.quote = extract_quote(text, min(60, max(0, len(text) // 3)))
        return evidence

    if negative and not positive:
        evidence.polarity = POLARITY_NEG
    elif positive and not negative:
        evidence.polarity = POLARITY_POS
    else:
        # 同一文本里正负都有：以置信度更高的一侧定性，另一侧保留在维度里
        worst = max(negative, key=lambda h: h["confidence"])
        best = max(positive, key=lambda h: h["confidence"])
        evidence.polarity = POLARITY_NEG if worst["confidence"] >= best["confidence"] else POLARITY_POS

    main = max(contributing, key=lambda h: (h["confidence"], h["position"]))
    evidence.confidence = clamp(max(h["confidence"] for h in contributing), 0.05, 1.0)
    evidence.base_confidence = evidence.confidence
    if not evidence.quote:
        evidence.quote = find_best_quote(text, main)
    evidence.excerpt = evidence.excerpt or extract_quote(text, main.get("position", 0), span=80, max_len=320)
    evidence.topics = evidence.topics or tag_topics(text)
    if not evidence.insider:
        evidence.insider = bool(_INSIDER_RE.search(text or ""))
    basis: List[str] = []
    for code in negative_codes:
        basis.extend(dimension_meta(code).get("legal_basis") or [])
    evidence.legal_basis = list(dict.fromkeys(list(basis) + list(evidence.legal_basis or [])))
    evidence.meta["matched_terms"] = {h["code"]: h["matched"] for h in per_dim.values()}
    evidence.meta["tiers"] = {h["code"]: h["tier"] for h in per_dim.values()}
    return evidence


def annotate_many(items: List[Evidence]) -> List[Evidence]:
    return [annotate(item) for item in items or []]


def dimension_weights() -> Dict[str, float]:
    return {d["code"]: float(d.get("weight") or 1.0) for d in get_rules()["dimensions"]}
