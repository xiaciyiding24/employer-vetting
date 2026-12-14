"""对话框渲染：把报告压成一屏内可读的分级摘要。

设计取舍：用户在看对话框时最先要的是"这家能不能去、为什么、下一步问什么"，
不是全部证据。所以默认只展开有信号的维度 + 一票否决 + 三条最关键证据，
把"无信号维度"折叠成一行统计，避免 18 行"未检出"淹没结论。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from models import VettingReport
from formatting import (
    _INSUFFICIENT, as_report, checklist_items, comparison_facts, dimension_line,
    evidence_row, findings_by_dimension, grade_badge, negative_dimensions, official_links,
    overtime_facts, positive_dimensions, remedy_for, recruitment_facts, review_facts,
    salary_facts, source_status_lines, subject_label, timeline_facts, unit_facts,
    unit_matrix_facts, veto_lines,
)


def _header(report: VettingReport) -> List[str]:
    lines = [f"## 雇主背调 · {subject_label(report)}", grade_badge(report)]
    if report.question:
        lines.append(f"诉求：{report.question}")
    lines.append(f"生成时间：{report.generated_at}")
    return lines


def _conclusion(report: VettingReport) -> List[str]:
    lines = ["", "### 结论"]
    if report.veto_items:
        lines += veto_lines(report)
    if report.advice:
        lines.append(report.advice)
    else:
        lines.append("（本报告未携带评级建议——评分环节没有产出等级带，"
                     "结论以证据与采集状态为准）")
    return lines


def _unit(report: VettingReport, verbose: bool) -> List[str]:
    """单位类型口径块。放在风险维度之前：读者得先知道"这是什么单位"，
    才知道下面的分数该怎么读（机关的零仲裁、央企三级子公司的派遣岗）。"""
    meta = report.meta or {}
    facts = unit_facts(meta.get("unit_profile"),
                       meta.get("unit_calibration") or [], include_calibration=False)
    if not facts.get("empty"):
        lines = _special_block("单位类型与口径", facts,
                               99 if verbose else 4, 99 if verbose else 4)
        if lines:
            lines.insert(0, "")
            if verbose and facts.get("disclaimer"):
                lines.append(f"> {facts['disclaimer']}")
            else:
                lines.append("（完整的分层口径、常见误读与必问清单见导出文档）")
            return lines
    matrix = unit_matrix_facts(meta.get("unit_profiles"))
    if matrix.get("empty"):
        return []
    lines = _special_block("各单位类型口径", matrix, 99 if verbose else 2,
                           99 if verbose else 2)
    if not lines:
        return []
    lines.insert(0, "")
    for n in (matrix.get("notes") or [])[:1]:
        lines.append(f"> {n}")
    return lines


def _risks(report: VettingReport, max_quote: int) -> List[str]:
    dims = negative_dimensions(report)
    findings = findings_by_dimension(report)
    hits = [d for d in dims if not d.get("insufficient_data") and float(d.get("score") or 0) > 0]
    silent = [d for d in dims if d not in hits]
    lines: List[str] = ["", "### 风险维度"]
    if not hits:
        lines.append(f"负面维度均无信号。注意：{_INSUFFICIENT}，"
                     f"下列采集状态里被拦截的渠道仍可能藏有证据。")
    for dim in hits:
        lines.append(dimension_line(dim, max_quote=max_quote,
                                    findings=findings.get(str(dim.get("code") or ""))))
    if silent:
        names = "、".join(str(d.get("short") or d.get("name") or d.get("code")) for d in silent)
        lines.append(f"· 无信号维度（{len(silent)} 项）：{names}")
    return lines


def _strengths(report: VettingReport) -> List[str]:
    pos = positive_dimensions(report)
    if not pos:
        return []
    lines: List[str] = ["", "### 正向信号"]
    for dim in pos:
        lines.append(f"✓ {dim.get('name')}：{dim.get('score'):.0f}/100"
                     f"（证据 {dim.get('hits', 0)} 条）")
    return lines


def _key_evidence(report: VettingReport, limit: int) -> List[str]:
    items = [e for e in report.evidence if e.is_negative]
    if not items:
        items = list(report.evidence)
    ranked = sorted(items, key=lambda e: -(e.confidence * (e.credibility or e.confidence)))
    if not ranked:
        return []
    lines: List[str] = ["", f"### 关键证据（共 {len(ranked)} 条负面证据，显示前 {min(limit, len(ranked))} 条）"]
    for ev in ranked[:limit]:
        lines.append("- " + evidence_row(ev).replace("\n", "\n  "))
    return lines


def _special_block(title: str, facts: Dict[str, Any], block_limit: int,
                   line_limit: int) -> List[str]:
    """专项块在对话框里只展开有内容的块，并标出哪些口径是『无法判定』——
    数据不足时把空白藏起来，用户会误读成『查过了，没问题』。"""
    if facts.get("empty"):
        return []
    lines: List[str] = [f"### {title}"]
    if facts.get("headline"):
        lines.append(facts["headline"])
    shown = 0
    for block in (facts.get("blocks") or [])[:block_limit]:
        body = [str(l) for l in (block.get("lines") or []) if str(l).strip()][:line_limit]
        if not body:
            continue
        flag = "（数据不足）" if block.get("insufficient") else ""
        lines.append(f"· {block.get('title', '')}{flag}")
        lines.extend("  " + l for l in body)
        shown += 1
    if not shown:
        lines.append("（本节无可核验输入，未给出任何数字）")
    missing = [str(m) for m in (facts.get("missing") or []) if m]
    if missing:
        lines.append("口径缺口：" + "；".join(missing[:4]))
    scopes = facts.get("insufficient_scopes") or []
    if scopes:
        lines.append("本轮不输出的口径：" + "、".join(str(s) for s in scopes))
    table = facts.get("table") or {}
    if isinstance(table, dict) and table.get("rows"):
        lines.append("| " + " | ".join(str(h) for h in table["head"]) + " |")
        lines.append("| " + " | ".join(["---"] * len(table["head"])) + " |")
        for row in table["rows"][:12]:
            lines.append("| " + " | ".join(str(c) for c in row) + " |")
        if table.get("note"):
            lines.append(str(table["note"]))
    return lines


def _specials(report: VettingReport, verbose: bool) -> List[str]:
    """工时 / 薪酬 / 招聘真实性 / 口碑 / 时间线五个专项。缺整节就不出现，但一旦出现就把
    '数据不足'的块也显示出来，免得用户把空白当成结论。"""
    meta = report.meta or {}
    specs = (("工时与加班专项", overtime_facts(meta.get("overtime"))),
             ("薪酬核验专项", salary_facts(report.salary)),
             ("招聘真实性专项", recruitment_facts(meta.get("recruitment"))),
             ("口碑主题分布", review_facts(meta.get("reviews"))),
             ("纵向时间线", timeline_facts(report.timeline)))
    block_limit = 99 if verbose else 5
    line_limit = 99 if verbose else 3
    out: List[str] = []
    for title, facts in specs:
        if facts.get("empty"):
            continue
        out.append("")
        out += _special_block(title, facts, block_limit, line_limit)
        if verbose:
            for n in (facts.get("notes") or [])[:2]:
                out.append(f"> {n}")
            if facts.get("disclaimer"):
                out.append(f"> {facts['disclaimer']}")
    return out


def _special_headlines(report: VettingReport) -> List[str]:
    """多单位模式下，各家专项只给一行要点。把四家公司的完整专项都铺开，
    对话框就变成文档了；要点 + 引导去文档看细节是这里该有的取舍。"""
    items = [h for h in ((report.meta or {}).get("special_headlines") or []) if isinstance(h, dict)]
    if not items:
        return []
    lines: List[str] = ["", "### 各家专项要点"]
    for entry in items[:10]:
        name = str(entry.get("company") or "")
        bits = [f"{k}：{v}" for k, v in entry.items() if k != "company" and v]
        if not bits:
            continue
        lines.append(f"- {name} ｜ " + "；".join(str(b) for b in bits[:4]))
    lines.append("（完整专项分析见导出文档；本轮未铺开的口径不代表没有问题）")
    return lines


def _comparison(report: VettingReport) -> List[str]:
    """对话框里的对比只给排名 + 显著分差 + 取样声明。
    完整矩阵在文档里 —— 屏幕上摆 18 行 × N 列的表没人能读。"""
    facts = comparison_facts(report.comparison)
    if facts.get("empty"):
        return []
    lines: List[str] = ["", "### 横向对比", facts["headline"]]
    for group in facts["groups"][:3]:
        lines.append(f"· {group['name']}（{group['company_count']} 家 / "
                     f"{group['evidence_total']} 条证据）"
                     + ("（数据不足）" if group["insufficient_data"] else ""))
        for r in group["ranking"][:5]:
            lines.append(f"  #{r['rank']} {r['name']}：{r['total_score']} 分 · {r['grade']}"
                         + ("　⛔含否决" if r["has_veto"] else "")
                         + f"（证据 {r['evidence_count']} 条）")
        if len(group["ranking"]) > 5:
            lines.append(f"  …另有 {len(group['ranking']) - 5} 家见导出文档")
        for d in group["common_risks"][:3]:
            lines.append(f"  普遍风险：{d['name']} 在 {float(d['hit_rate'] or 0):.0%} 的公司上命中")
    if facts["avoid"]:
        lines.append("优先排除：" + "；".join(facts["avoid"][:3]))
    if facts["significant"]:
        lines.append("分差显著的维度：" + "；".join(
            f"{s['name']} 差 {s['gap']}" for s in facts["significant"][:3]))
    if facts["close_pairs"]:
        lines.append("名次接近，别当结论：" + "；".join(
            f"{c['pair']} 差 {c['diff']}，由「{c['decided_by']}」决定" for c in facts["close_pairs"][:2]))
    if facts["comparability"]:
        lines.append(f"可比性：{facts['comparability']}")
    for s in facts["sufficiency"][:2]:
        lines.append(str(s))
    for m in facts["missing"][:3]:
        lines.append(f"缺口：{m}")
    return lines


def _collection(report: VettingReport) -> List[str]:
    lines = source_status_lines(report)
    if not lines:
        return []
    blocked = [l for l in lines if ("被拦截" in l or "未配置" in l or "环境不支持" in l)]
    head: List[str] = ["", "### 数据来源实况"]
    head.append(f"三层共 {len(lines)} 个渠道有状态记录，其中 {len(blocked)} 个未能取数。"
                if blocked else f"三层共 {len(lines)} 个渠道取数正常。")
    show = lines if len(lines) <= 12 else blocked[:6] + ["- …（其余从略，完整版见导出文档）"]
    return head + show


def _questions(report: VettingReport, limit: int) -> List[str]:
    if not report.interview_questions:
        return []
    lines: List[str] = ["", "### 面试反问清单"]
    for q in report.interview_questions[:limit]:
        lines.append(f"- {q}")
    if len(report.interview_questions) > limit:
        lines.append(f"- …另有 {len(report.interview_questions) - limit} 条见导出文档")
    return lines


def _next_steps(report: VettingReport, with_remedy: bool) -> List[str]:
    lines: List[str] = ["", "### 下一步"]
    checklist = checklist_items(report)
    if checklist:
        lines.append(f"- 第③层人工核查清单已生成：{len(checklist)} 个渠道。"
                     f"被拦截的渠道只能靠这一步补证据，导出文档里有可点开的链接与检索式。")
    if with_remedy:
        codes = [str(d.get("code") or "") for d in negative_dimensions(report)
                 if not d.get("insufficient_data")]
        for ch in remedy_for(codes)[:3]:
            lines.append(f"- {ch.get('rank', '')}. {ch.get('name')}（成本 {ch.get('cost', '未知')}"
                         f"／{ch.get('timeline', '时限未知')}）：{str(ch.get('how', ''))[:120]}")
    links = official_links()
    if links:
        picks = [f"{name}：{links[key]}" for key, name in (
            ("gsxt", "企业信用公示"), ("court_document", "裁判文书网"), ("hrs_12333", "12333"))
            if key in links]
        if picks:
            lines.append("- 自查入口：" + " ｜ ".join(picks))
    return lines


def _foot(report: VettingReport, brief: bool) -> List[str]:
    lines: List[str] = []
    if report.gaps and not brief:
        lines += ["", "### 本次缺口"] + [f"- {g}" for g in report.gaps[:6]]
    if report.disclaimers:
        lines += ["", "### 声明"] + [f"- {d}" for d in report.disclaimers[:3]]
    return lines


def render_dialog(report: Union[VettingReport, Dict[str, Any]],
                  verbose: bool = False,
                  evidence_limit: int = 3,
                  question_limit: int = 5,
                  max_quote: int = 0) -> str:
    """对话框文本。verbose=True 时展开全部维度、全部采集状态与法条。"""
    rep = as_report(report)
    out: List[str] = _header(rep)
    out += _conclusion(rep)
    out += _unit(rep, verbose=verbose)
    out += _risks(rep, max_quote=max_quote if not verbose else 80)
    out += _strengths(rep)
    out += _specials(rep, verbose=verbose)
    out += _special_headlines(rep)
    out += _comparison(rep)
    out += _key_evidence(rep, evidence_limit if not verbose else max(evidence_limit, 20))
    out += _collection(rep)
    if verbose:
        out += _legal(rep)
    out += _questions(rep, question_limit)
    out += _next_steps(rep, with_remedy=True)
    out += _foot(rep, brief=not verbose)
    return "\n".join(out).strip() + "\n"


def _legal(report: VettingReport) -> List[str]:
    from formatting import articles_for
    ids: List[str] = []
    for d in report.dimensions:
        ids.extend(d.legal_basis or [])
    for item in report.veto_items or []:
        ids.extend(articles_hint(item))
    arts = articles_for(list(dict.fromkeys(ids)))
    if not arts:
        return []
    lines: List[str] = ["", "### 涉及法条"]
    for a in arts[:8]:
        lines.append(f"- 《{a.get('law')}》{a.get('article')}（{a.get('topic')}）："
                     f"{str(a.get('summary'))[:90]}")
    return lines


def articles_hint(item: Dict[str, Any]) -> List[str]:
    from text_analysis import dimension_meta
    return list(dimension_meta(str(item.get("dimension") or "")).get("legal_basis") or [])


def one_line_verdict(report: Union[VettingReport, Dict[str, Any]]) -> str:
    """群聊/列表页用的单行结论。"""
    rep = as_report(report)
    dims = negative_dimensions(rep)
    hits = [d for d in dims if not d.get("insufficient_data")]
    top = hits[0].get("name", "") if hits else "无"
    veto = "，含一票否决项" if rep.veto_items else ""
    return f"{subject_label(rep)}：{grade_badge(rep)}{veto}；最强信号「{top}」，命中维度 {len(hits)} 个"
