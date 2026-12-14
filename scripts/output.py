"""output — 报告的四种出口：对话框 / Markdown / HTML / CSV（扁平聚合层）。

约定：所有渲染器都接受 VettingReport 或其 dict 形式（从台账读回来的就是 dict），
不做网络与写盘副作用；只有 deliver() 会落文件，且一律写导出目录而非技能包内。
本文件替代原来的 output/ 子包，公开 API 与旧版一致。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

import csv_export
import dialog_renderer
import formatting
import html_report
import interview_questions
import markdown_report
from csv_export import (
    COMPARE_COLUMNS, DIMENSION_COLUMNS, EVIDENCE_COLUMNS,
    compare_rows, dimension_rows, evidence_rows, to_csv,
)
from dialog_renderer import one_line_verdict, render_dialog
from html_report import bars_svg, gauge_svg, radar_svg, render_html
from interview_questions import (
    OFFER_STAGE, QUESTION_BANK, UNIVERSAL, generate as generate_interview_questions,
    questions_by_dimension,
)
from markdown_report import render_markdown
from utils import get_logger

logger = get_logger("output")

__all__ = [
    "render_dialog", "render_markdown", "render_html", "one_line_verdict",
    "generate_interview_questions", "questions_by_dimension",
    "evidence_csv", "dimension_csv", "compare_csv", "deliver", "FORMATS",
    "salary_facts", "overtime_facts", "timeline_facts",
    "recruitment_facts", "review_facts", "unit_facts", "unit_matrix_facts",
    "csv_export", "dialog_renderer", "formatting", "html_report",
    "interview_questions", "markdown_report",
]

FORMATS = ("dialog", "markdown", "html", "csv")


def evidence_csv(report: Union[Any, Dict[str, Any]]) -> str:
    from formatting import as_report
    return to_csv(evidence_rows(as_report(report).evidence), EVIDENCE_COLUMNS)


def dimension_csv(report: Union[Any, Dict[str, Any]]) -> str:
    from formatting import as_report
    return to_csv(dimension_rows(as_report(report)), DIMENSION_COLUMNS)


def compare_csv(report: Union[Any, Dict[str, Any]]) -> str:
    from formatting import as_report
    return to_csv(compare_rows(as_report(report)), COMPARE_COLUMNS)


def deliver(report: Union[Any, Dict[str, Any]],
            formats: Optional[List[str]] = None,
            basename: str = "",
            export_dir: Optional[Any] = None) -> Dict[str, Any]:
    """按格式产出。dialog 只返回文本，其余写文件并回传路径。

    dialog 是默认格式：多数用户在对话框里看完结论就够了，
    文档是用来转发给别人和留档的。
    """
    from formatting import as_report
    rep = as_report(report)
    formats = list(formats or ["dialog"])
    unknown = [f for f in formats if f not in FORMATS]
    if unknown:
        raise ValueError(f"未知导出格式 {unknown}，可选：{list(FORMATS)}")

    result: Dict[str, Any] = {"formats": formats, "files": {}, "errors": {}}
    if "dialog" in formats:
        result["dialog"] = render_dialog(rep)

    file_formats = [f for f in formats if f != "dialog"]
    if not file_formats:
        return result

    if export_dir is None:
        from utils import resolve_export_dir
        export_dir = resolve_export_dir("reports")
    stem = basename or _stem(rep)

    for fmt in file_formats:
        try:
            if fmt == "markdown":
                path = _write(export_dir, f"{stem}.md", render_markdown(rep))
            elif fmt == "html":
                path = _write(export_dir, f"{stem}.html", render_html(rep))
            elif fmt == "csv":
                from csv_export import export_files
                paths = export_files(rep, export_dir, stem)
                result["files"][fmt] = [str(p) for p in paths]
                continue
            else:  # pragma: no cover - FORMATS 已校验
                continue
            result["files"][fmt] = str(path)
        except OSError as exc:
            logger.warning("导出 %s 失败：%s", fmt, exc)
            result["errors"][fmt] = str(exc)
    return result


def _stem(rep: Any) -> str:
    from formatting import subject_label
    safe = subject_label(rep).replace("/", "_").replace("\\", "_").replace(" ", "")
    return (safe or "report")[:40]


def _write(directory: Any, name: str, content: str):
    from pathlib import Path
    path = Path(str(directory))
    path.mkdir(parents=True, exist_ok=True)
    target = path / name
    target.write_text(content, encoding="utf-8")
    return target
