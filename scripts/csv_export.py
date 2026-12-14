"""CSV 导出：给要进 Excel 继续算的用户。

三张表分开，因为混在一张表里维度得分会被证据行数重复放大：
- evidence.csv  一行一条证据（含全部可核验字段）
- dimensions.csv 一行一个维度得分
- comparison.csv 一行一家公司 × 一个维度（多公司模式才有）
统一用 utf-8-sig，Excel 打开中文不乱码——这一点比"标准 UTF-8"重要。
"""
from __future__ import annotations

import csv
import io
from typing import Any, Dict, List, Union

from models import Evidence, VettingReport
from formatting import as_report, comparison_facts, level_label

EVIDENCE_COLUMNS = [
    "id", "company", "dimension_names", "polarity", "confidence", "credibility",
    "source_type", "layer", "platform", "author", "published_at", "collected_at",
    "url", "quote", "title", "insider", "corroborated_by", "topics", "legal_basis",
]

DIMENSION_COLUMNS = [
    "company", "unit_type", "code", "name", "category", "score", "level", "hits",
    "weighted_hits", "trend", "insufficient_data", "evidence_ids", "legal_basis",
]

COMPARE_COLUMNS = [
    "group", "rank", "company", "unit_type", "grade", "total_score", "evidence_count",
    "dimension_code", "dimension_name", "dimension_category", "dimension_score",
    "hits", "level", "trend", "worst_on_dimension", "has_veto",
]


def _unit_labels(report: VettingReport) -> Dict[str, str]:
    """主体名 → 单位类型标签（含置信）。Excel 里按类型筛同一口径的行才有意义：
    央企三级子公司和私企的加班数字不该直接相减。"""
    meta = report.meta or {}
    def _one(profile: Any) -> str:
        if not isinstance(profile, dict) or not profile:
            return ""
        if profile.get("is_unknown"):
            return "未判定"
        short = str(profile.get("short") or profile.get("name") or "")
        if not short:
            return ""
        return f"{short}({float(profile.get('confidence') or 0):.2f})"

    out: Dict[str, str] = {}
    single = meta.get("unit_profile")
    if isinstance(single, dict) and single:
        # 单家模式的主题名可能是简称而画像记的是全称，所以额外挂一个 __single__ 兜底键。
        out["__single__"] = _one(single)
        out[str(single.get("subject") or report.subject or "")] = _one(single)
    for entry in (meta.get("unit_profiles") or []):
        if isinstance(entry, dict):
            name = str(entry.get("company") or "")
            label = _one(entry.get("profile"))
            if name and label:
                out[name] = label
    return out


def _join(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return " | ".join(str(v) for v in value if str(v))
    return str(value)


def evidence_rows(evidence: List[Evidence]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for ev in evidence or []:
        rows.append({
            "id": ev.id,
            "company": ev.company,
            "dimension_names": _join(ev.dimensions),
            "polarity": ev.polarity,
            "confidence": f"{ev.confidence:.3f}",
            "credibility": f"{ev.credibility:.3f}",
            "source_type": ev.source_type,
            "layer": ev.layer,
            "platform": ev.platform,
            "author": ev.author,
            "published_at": ev.published_at,
            "collected_at": ev.collected_at,
            "url": ev.url,
            "quote": ev.quote or ev.excerpt or "",
            "title": ev.title,
            "insider": "是" if ev.insider else "",
            "corroborated_by": _join(ev.corroborated_by),
            "topics": _join(ev.topics),
            "legal_basis": _join(ev.legal_basis),
        })
    return rows


def dimension_rows(report: VettingReport, company: str = "") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    labels = _unit_labels(report)
    owner = company or report.subject or (report.company.display_name if report.company else "")
    unit_type = labels.get(str(owner), "") or labels.get("__single__", "")
    for d in report.dimensions:
        out.append({
            "company": owner,
            "unit_type": unit_type,
            "code": d.code,
            "name": d.name,
            "category": d.category,
            "score": f"{d.score:.1f}",
            "level": level_label(d.level),
            "hits": d.hits,
            "weighted_hits": d.weighted_hits,
            "trend": d.trend or "",
            "insufficient_data": "是" if d.insufficient_data else "",
            "evidence_ids": _join(d.evidence_ids),
            "legal_basis": _join(d.legal_basis),
        })
    return out


def compare_rows(report: VettingReport) -> List[Dict[str, Any]]:
    """把对比矩阵摊平成 CSV：一行 = 一家公司在一个维度上的得分。

    cross_compare 给的是 matrix[维度].cells[公司]，而 Excel 里好用的是长表
    （可以按维度筛、按公司透视），所以这里按 (维度, 公司) 展开而不是照搬矩阵。
    """
    comp = report.comparison or {}
    facts = comparison_facts(comp)
    if facts.get("empty"):
        return []

    rank_by_key: Dict[str, Dict[str, Any]] = {}
    for group in facts["groups"]:
        for r in group["ranking"]:
            rank_by_key[str(r["name"])] = {**r, "group": group["name"]}

    def _matrix_of(group_name: str) -> List[Dict[str, Any]]:
        if not (comp.get("groups") or []) and group_name == "对比样本":
            return [m for m in (comp.get("matrix") or []) if isinstance(m, dict)]
        for g in (comp.get("groups") or []):
            if isinstance(g, dict) and str(g.get("group") or g.get("name") or "分组") == group_name:
                return [m for m in (g.get("matrix") or []) if isinstance(m, dict)]
        return []

    rows: List[Dict[str, Any]] = []
    labels = _unit_labels(report)
    for group in facts["groups"]:
        matrix = _matrix_of(group["name"])
        for row in matrix:
            cells = row.get("cells") or {}
            for key in sorted(cells):
                cell = cells[key] if isinstance(cells[key], dict) else {}
                rank = rank_by_key.get(str(key), {})
                rows.append({
                    "group": group["name"], "rank": rank.get("rank", ""), "company": str(key),
                    "unit_type": labels.get(str(key), ""),
                    "grade": rank.get("grade", ""), "total_score": rank.get("total_score", ""),
                    "evidence_count": rank.get("evidence_count", ""),
                    "dimension_code": row.get("code", ""),
                    "dimension_name": row.get("name", row.get("code", "")),
                    "dimension_category": row.get("category", ""),
                    "dimension_score": float(cell.get("score") or 0),
                    "hits": cell.get("hits", 0),
                    "level": cell.get("level", ""),
                    "trend": cell.get("trend", ""),
                    "worst_on_dimension": "是" if str((row.get("worst") or {}).get("key")) == str(key) else "",
                    "has_veto": "是" if rank.get("has_veto") else "",
                })
    if rows:
        return rows
    # 没有矩阵时至少给出排名行，CSV 使用者不该拿到一个空文件还以为对比失败
    for key, rank in rank_by_key.items():
        rows.append({"group": rank.get("group", ""), "rank": rank.get("rank", ""),
                     "company": key, "unit_type": labels.get(str(key), ""),
                     "grade": rank.get("grade", ""),
                     "total_score": rank.get("total_score", ""),
                     "evidence_count": rank.get("evidence_count", ""),
                     "has_veto": "是" if rank.get("has_veto") else ""})
    return rows


def to_csv(rows: List[Dict[str, Any]], columns: List[str]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore",
                            lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _join(row.get(k)) for k in columns})
    return buf.getvalue()


def _label(report: VettingReport) -> str:
    from formatting import subject_label
    return subject_label(report).replace(" ", "")[:24] or "report"


def export_files(report: Union[VettingReport, Dict[str, Any]],
                 directory: Any, basename: str = "") -> List[Any]:
    """写 evidence/dimensions/(comparison).csv，返回落盘路径列表。"""
    from pathlib import Path
    rep = as_report(report)
    directory = Path(str(directory))
    directory.mkdir(parents=True, exist_ok=True)
    stem = basename or _label(rep)
    written: List[Any] = []
    datasets = [
        (f"{stem}_evidence.csv", evidence_rows(rep.evidence), EVIDENCE_COLUMNS),
        (f"{stem}_dimensions.csv", dimension_rows(rep), DIMENSION_COLUMNS),
    ]
    if rep.comparison:
        datasets.append((f"{stem}_comparison.csv", compare_rows(rep), COMPARE_COLUMNS))
    for name, rows, columns in datasets:
        if not rows:
            continue
        path = directory / name
        path.write_text("\ufeff" + to_csv(rows, columns), encoding="utf-8")
        written.append(path)
    return written
