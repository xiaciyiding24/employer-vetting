"""Markdown 完整报告：交付给用户的正式文档。

结构与 dialog 版共用同一批格式化函数，只在"展开程度"上不同：
文档要能单独存在，所以证据附录、法条全文、核查清单、维权路径都必须完整写入。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from models import VettingReport
from formatting import (
    _INSUFFICIENT, articles_for, as_report, checklist_items, color_for, comparison_facts,
    dimension_line, evidence_row, findings_by_dimension, grade_badge, legal_reference,
    negative_dimensions, official_links, overtime_facts, positive_dimensions, remedy_for,
    recruitment_facts, review_facts, salary_facts, short_detail, short_why,
    source_status_lines, subject_label, timeline_facts, unit_facts, unit_matrix_facts,
    veto_lines,
)

_METHODOLOGY = (
    "本报告按三层取证生成：①外部 MCP 数据源桥 → ②公开端点直连抓取 → "
    "③检索式与深链人工核查后回填。任一通道取不到数都会如实标注 blocked/unavailable，"
    "不会以空结果冒充『没有问题』。"
)


def _title(report: VettingReport) -> List[str]:
    lines = [f"# 雇主背景调查报告 · {subject_label(report)}", ""]
    lines.append(f"> 综合评级：**{report.grade}（{report.grade_label}）** ｜ "
                 f"综合风险分 **{report.total_score:.1f}/100** ｜ 生成时间 {report.generated_at}")
    lines.append("")
    if report.question:
        lines.append(f"**背调诉求**：{report.question}")
        lines.append("")
    return lines


def _profile(report: VettingReport) -> List[str]:
    c = report.company
    if c is None:
        return []
    pairs = [
        ("单位名称", c.display_name or c.name),
        ("工商注册名", c.legal_name),
        ("别名/简称", "、".join(c.aliases)),
        ("所在地", " ".join(x for x in (c.province, c.city) if x)),
        ("行业", c.industry),
        ("规模", c.scale),
        ("单位性质", c.nature),
        ("成立日", c.founded),
        ("注册资本", c.registered_capital),
        ("经营状态", c.business_status),
        ("社保参保人数", "" if c.social_insured_count is None else str(c.social_insured_count)),
        ("工商公示链接", c.official_registry_url),
    ]
    shown = [(k, v) for k, v in pairs if v]
    if not shown:
        return []
    lines: List[str] = ["## 单位画像", "", "| 项目 | 内容 |", "| --- | --- |"]
    for k, v in shown:
        lines.append(f"| {k} | {v} |")
    if c.notes:
        lines += ["", f"备注：{c.notes}"]
    lines.append("")
    return lines


def _unit(report: VettingReport) -> List[str]:
    """单位类型口径：先讲清"这是什么单位"，后面的分数才有读法。

    单家模式给完整画像（判定依据/分层/典型风险/必问/误读/校准），
    多单位模式给一张类型矩阵——跨类对比的分差可能只是业务形态差异。
    """
    meta = report.meta or {}
    facts = unit_facts(meta.get("unit_profile"), meta.get("unit_calibration") or [])
    out = _special_section("单位类型与口径", facts)
    if out:
        return out
    return _special_section("各单位类型口径", unit_matrix_facts(meta.get("unit_profiles")))


def _verdict(report: VettingReport) -> List[str]:
    lines: List[str] = ["## 结论", ""]
    if report.veto_items:
        lines.append("### ⛔ 一票否决项")
        lines.append("")
        lines += [f"- {l}" for l in veto_lines(report)]
        lines.append("")
    lines.append(f"**建议**：{report.advice or '（评分环节未产出等级带，本报告仅陈述证据与采集状态）'}")
    lines.append("")
    return lines


def _dimensions(report: VettingReport) -> List[str]:
    dims = negative_dimensions(report)
    lines: List[str] = ["## 风险维度明细", "",
                        "| 维度 | 得分 | 等级 | 证据数 | 趋势 | 加权命中 |",
                        "| --- | --- | --- | --- | --- | --- |"]
    from formatting import TREND_LABELS, level_label
    for d in dims:
        if d.get("insufficient_data") or float(d.get("score") or 0) <= 0:
            lines.append(f"| {d.get('name')} | — | {_INSUFFICIENT} | 0 | — | 0 |")
            continue
        lines.append(
            f"| {d.get('name')} | {d.get('score'):.0f} | {level_label(str(d.get('level')))} "
            f"| {d.get('hits', 0)} | {TREND_LABELS.get(str(d.get('trend') or ''), '—')} "
            f"| {d.get('weighted_hits', 0)} |")
    lines.append("")
    findings = findings_by_dimension(report)
    for d in dims:
        if d.get("insufficient_data") or float(d.get("score") or 0) <= 0:
            continue
        code = str(d.get("code") or "")
        for f in (findings.get(code) or [])[:4]:
            line = f"- **{d.get('name')}**：{f.get('statement', '')}"
            if f.get("detail"):
                line += f" —— {short_detail(f['detail'])}"
            if f.get("url"):
                line += f"（来源 {f['url'][:70]}）"
            lines.append(line)
        if code not in findings:
            for q in [q for q in (d.get("top_quotes") or []) if q][:2]:
                lines.append(f"  - 原话摘录：『{q}』")
    if lines and lines[-1] != "":
        lines.append("")
    return lines


def _strengths(report: VettingReport) -> List[str]:
    pos = positive_dimensions(report)
    if not pos:
        return []
    lines: List[str] = ["## 正向信号", ""]
    for d in pos:
        lines.append(f"- **{d.get('name')}** {d.get('score'):.0f}/100（证据 {d.get('hits', 0)} 条）")
        for q in [q for q in (d.get("top_quotes") or []) if q][:2]:
            lines.append(f"  - 『{q}』")
    lines.append("")
    return lines


def _evidence_appendix(report: VettingReport, limit_per_dim: int = 12) -> List[str]:
    if not report.evidence:
        return []
    lines: List[str] = [f"## 证据附录（共 {len(report.evidence)} 条）", "",
                        "> 每条证据必须可独立点开核验。引文为原文摘录，非本报告改写。", ""]
    ordered = sorted(report.evidence,
                     key=lambda e: (not e.is_negative, -(e.confidence * (e.credibility or e.confidence))))
    for i, ev in enumerate(ordered, start=1):
        tag = "负面" if ev.is_negative else ("正面" if ev.is_positive else "中性")
        lines.append(f"### 证据 {i} ｜ {tag} ｜ {ev.short_label()}")
        if ev.title:
            lines.append(f"- 标题：{ev.title}")
        if ev.dimensions:
            lines.append(f"- 命中维度：{', '.join(ev.dimensions)}")
        if ev.topics:
            lines.append(f"- 主题：{', '.join(ev.topics)}")
        if ev.url:
            lines.append(f"- 链接：{ev.url}")
        lines.append(f"- 采集：{ev.collected_at} ｜ 层级：{ev.layer} ｜ 来源类型：{ev.source_type}")
        lines.append(f"- 置信度：{ev.confidence:.2f} ｜ 可信度：{ev.credibility:.2f}"
                     + (" ｜ 内部人士自述" if ev.insider else ""))
        if ev.credibility_notes:
            lines.append(f"- 可信度说明：{'; '.join(ev.credibility_notes[:4])}")
        if ev.corroborated_by:
            lines.append(f"- 交叉印证：{', '.join(ev.corroborated_by)}")
        body = ev.quote or ev.excerpt or ev.content
        if body:
            lines.append("")
            lines.append(f"> {body}")
            lines.append("")
    return lines


def _special_section(title: str, facts: Dict[str, Any]) -> List[str]:
    """专项块的 Markdown 展开：标题 → 一句话要点 → 各子块 → 缺口/口径说明 → 免责声明。

    数据不足的子块也照样输出（带「数据不足」标记），这样读者知道
    这里是"没查到"而不是"查了没问题"。
    """
    if facts.get("empty"):
        return []
    lines: List[str] = [f"## {title}", ""]
    if facts.get("headline"):
        lines += [f"**{facts['headline']}**", ""]
    for block in (facts.get("blocks") or []):
        body = [str(l) for l in (block.get("lines") or []) if str(l).strip()]
        if not body:
            continue
        lines.append(f"### {block.get('title', '')}"
                     + ("（数据不足）" if block.get("insufficient") else ""))
        lines += body
        lines.append("")
    missing = [str(m) for m in (facts.get("missing") or []) if m]
    if missing:
        lines.append("**缺口**：" + "；".join(missing))
        lines.append("")
    scopes = facts.get("insufficient_scopes") or []
    if scopes:
        lines.append(f"以下口径因样本不足本轮不输出结论：{'、'.join(str(s) for s in scopes)}")
        lines.append("")
    for n in (facts.get("notes") or []):
        lines.append(f"> {n}")
    if facts.get("notes"):
        lines.append("")
    if facts.get("disclaimer"):
        lines.append(f"> {facts['disclaimer']}")
        lines.append("")
    table = facts.get("table") or {}
    if isinstance(table, dict) and table.get("rows"):
        lines.append("| " + " | ".join(str(h) for h in table["head"]) + " |")
        lines.append("| " + " | ".join(["---"] * len(table["head"])) + " |")
        for row in table["rows"]:
            lines.append("| " + " | ".join(str(c) for c in row) + " |")
        lines.append("")
        if table.get("note"):
            lines.append(f"> {table['note']}")
            lines.append("")
    return lines


def _overtime(report: VettingReport) -> List[str]:
    return _special_section("工时与加班专项", overtime_facts((report.meta or {}).get("overtime")))


def _salary(report: VettingReport) -> List[str]:
    return _special_section("薪酬核验专项", salary_facts(report.salary))


def _recruitment(report: VettingReport) -> List[str]:
    return _special_section("招聘真实性专项", recruitment_facts((report.meta or {}).get("recruitment")))


def _reviews(report: VettingReport) -> List[str]:
    return _special_section("口碑主题分布", review_facts((report.meta or {}).get("reviews")))


def _timeline(report: VettingReport) -> List[str]:
    return _special_section("纵向时间线", timeline_facts(report.timeline))


def _special_headlines(report: VettingReport) -> List[str]:
    """多单位模式：每家只给一行专项要点，完整分析回到单家模式再跑。"""
    items = [h for h in ((report.meta or {}).get("special_headlines") or []) if isinstance(h, dict)]
    if not items:
        return []
    lines: List[str] = ["## 各家专项要点", "",
                        "> 对比模式下只列要点行，避免把 N 家公司的完整专项铺开；"
                        "空着不代表该公司没有这个问题，需要单家背调才会展开。", ""]
    for entry in items:
        name = str(entry.get("company") or "")
        bits = [f"{k}：{v}" for k, v in entry.items() if k != "company" and v]
        if bits:
            lines.append(f"- **{name}** ｜ " + "；".join(str(b) for b in bits))
    lines.append("")
    return lines


def _comparison(report: VettingReport) -> List[str]:
    facts = comparison_facts(report.comparison)
    if facts.get("empty"):
        return []
    lines: List[str] = ["## 横向对比", "", f"**{facts['headline']}**", ""]
    scope = facts.get("scope") or {}
    if isinstance(scope, dict) and (scope.get("city") or scope.get("industry")):
        lines.append(f"范围口径：city={scope.get('city') or '未指定'}，"
                     f"industry={scope.get('industry') or '未指定'}")
        lines.append("")
    for g in facts["groups"]:
        head = (f"{g['name']}：{g['company_count']} 家、{g['evidence_total']} 条证据"
                + (f"，中位综合分 {g['avg_total_score']}" if g["avg_total_score"] is not None else ""))
        lines.append("### " + head + ("（数据不足）" if g["insufficient_data"] else ""))
        lines.append("")
        if g["ranking"]:
            lines += [f"- #{r['rank']} {r['name']}：{_num(r['total_score'])} 分 · {r['grade']}"
                      + ("　⛔ 含一票否决" if r["has_veto"] else "")
                      + f"（证据 {r['evidence_count']} 条）" for r in g["ranking"]]
            lines.append("")
        table = g["table"]
        if table["rows"]:
            lines.append("| " + " | ".join(table["head"]) + " |")
            lines.append("| " + " | ".join(["---"] * len(table["head"])) + " |")
            for row in table["rows"]:
                lines.append("| " + " | ".join(row) + " |")
            lines += ["", f"> {table['note']}", ""]
        if g["common_risks"]:
            lines.append("**组内普遍风险**")
            lines += [f"- {d['name']}：{float(d['hit_rate'] or 0):.0%} 的公司命中"
                      f"（{d['hit_count']} 家，平均分 {d['avg_score']}）" for d in g["common_risks"]]
            lines.append("")
    if facts["avoid"]:
        lines += ["**建议优先排除**", ""] + [f"- {a}" for a in facts["avoid"]] + [""]
    if facts["significant"]:
        lines += ["**分差显著的维度（应作为主要决策因素）**", ""]
        lines += [f"- {s['name']}：分差 {_num(s['gap'])} —— {s['hint']}" for s in facts["significant"]]
        lines.append("")
    if facts["close_pairs"]:
        lines += ["**名次接近，别当结论**", ""]
        lines += [f"- {c['pair']}：分差 {_num(c['diff'])}，名次由「{c['decided_by']}」决定。{c['note']}"
                  for c in facts["close_pairs"]]
        lines.append("")
    if facts["regional"]:
        lines += ["**跨组共性**", ""]
        lines += [f"- {r['name']}：命中占比 {float(r['hit_rate'] or 0):.0%}，"
                  f"覆盖 {r['group_count']} 个分组（{'/' if r['hits'] else ''}{r['hits']} 家命中）"
                  for r in facts["regional"]]
        lines.append("")
    if facts["comparability"]:
        lines += [f"> 可比性：{facts['comparability']}", ""]
    for n in facts["sufficiency"]:
        lines.append(f"> {n}")
    if facts["sufficiency"]:
        lines.append("")
    for m in facts["missing"]:
        lines.append(f"- 缺口：{m}")
    if facts["missing"]:
        lines.append("")
    if facts["disclaimer"]:
        lines += [f"> {facts['disclaimer']}", ""]
    return lines


def _checklist(report: VettingReport) -> List[str]:
    """第③层核查清单：报告里可点开的链接 + 检索式。这是工具的产出而不是补救措施。"""
    collection = report.collection or {}
    check = checklist_items(report)
    if not check:
        return []
    lines: List[str] = ["## 人工核查清单（点开自查）", "",
                        "> 以下渠道无稳定公开端点，工具不会替它们编造内容；"
                        "点开链接用给出的检索式自查 30 秒即可完成一个。", ""]
    for item in check:
        if not isinstance(item, dict):
            continue
        name = item.get("platform_name") or item.get("platform") or "渠道"
        url = item.get("url") or ""
        lines.append(f"### {name}")
        if url:
            lines.append(f"- 直达：{url}")
        for alt in (item.get("alt_urls") or [])[:2]:
            lines.append(f"- 备用：{alt}")
        for q in (item.get("queries") or [])[:4]:
            lines.append(f"- 检索式：`{q}`")
        for step in (item.get("steps") or [])[:4]:
            lines.append(f"- 步骤：{step}")
        if item.get("why"):
            lines.append(f"- 为什么查它：{short_why(item)}")
        lines.append("")
    return lines


def _questions(report: VettingReport) -> List[str]:
    if not report.interview_questions:
        return []
    lines: List[str] = ["## 面试反问清单", ""]
    for i, q in enumerate(report.interview_questions, start=1):
        lines.append(f"{i}. {q}")
    lines.append("")
    return lines


def _legal(report: VettingReport) -> List[str]:
    if not report.legal_basis:
        ids: List[str] = []
        for d in report.dimensions:
            ids.extend(d.legal_basis or [])
        arts = articles_for(list(dict.fromkeys(ids)))
    else:
        arts = [a for a in report.legal_basis if isinstance(a, dict)]
    if not arts:
        return []
    lines: List[str] = ["## 涉及法律条文", "",
                        f"> 原文核验入口：{legal_reference().get('disclaimer', '')}", ""]
    for a in arts:
        lines.append(f"### 《{a.get('law')}》{a.get('article')}（{a.get('topic')}）")
        lines.append(f"- 条文：{a.get('summary', '')}")
        if a.get("practical"):
            lines.append(f"- 实务要点：{a['practical']}")
        lines.append("")
    links = official_links()
    if links:
        lines.append("**权威核验渠道**")
        ref = legal_reference().get("official_links") or {}
        for key, url in links.items():
            name = ref.get(f"{key}_name") or key
            lines.append(f"- {name}：{url}")
        lines.append("")
    return lines


def _remedy(report: VettingReport) -> List[str]:
    codes = [str(d.get("code") or "") for d in negative_dimensions(report)
             if not d.get("insufficient_data")]
    channels = report.remedy_channels or remedy_for(codes)
    if not channels:
        return []
    lines: List[str] = ["## 维权路径（按成本从低到高）", ""]
    for ch in channels:
        lines.append(f"{ch.get('rank', '')}. **{ch.get('name')}** ｜ 成本 {ch.get('cost', '未知')}"
                     f" ／ 时限 {ch.get('timeline', '未知')}")
        lines.append(f"   - 怎么做：{ch.get('how', '')}")
        lines.append("")
    preservation = (legal_reference().get("evidence_preservation") or {}).get("items") or []
    if preservation:
        lines.append("### 取证清单")
        for group in preservation:
            lines.append(f"- **{group.get('type')}**：" + "；".join(group.get("items") or []))
        lines.append("")
    for tip in (legal_reference().get("evidence_preservation") or {}).get("key_reminders") or []:
        lines.append(f"> {tip}")
        lines.append("")
    return lines


def _meta(report: VettingReport) -> List[str]:
    lines: List[str] = ["## 数据来源实况与缺口", ""]
    status = source_status_lines(report)
    if status:
        lines.append("### 各渠道状态")
        lines += status
        lines.append("")
    if report.gaps:
        lines.append("### 本次缺口")
        lines += [f"- {g}" for g in report.gaps]
        lines.append("")
    if report.disclaimers:
        lines.append("### 声明")
        lines += [f"- {d}" for d in report.disclaimers]
        lines.append("")
    lines.append(f"### 方法论\n\n{_METHODOLOGY}")
    lines.append("")
    return lines


def _num(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def _name_of(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("name") or item.get("company") or item.get("subject") or "")
    return str(item)


_CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
           "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八"]


def _numbered(parts: List[List[str]]) -> List[List[str]]:
    """按实际出现的章节顺序编号。章节会随数据有无而消失，
    写死编号会让目录出现『三、四、六』这种断号，读者以为漏印了。"""
    out: List[List[str]] = []
    index = 0
    for part in parts:
        if not part:
            out.append(part)
            continue
        if part[0].startswith("## "):
            index += 1
            label = _CN_NUM[index - 1] if index <= len(_CN_NUM) else str(index)
            part = [f"## {label}、{part[0][3:]}"] + part[1:]
        out.append(part)
    return out


def render_markdown(report: Union[VettingReport, Dict[str, Any]]) -> str:
    rep = as_report(report)
    parts: List[List[str]] = [
        _title(rep), _profile(rep), _unit(rep), _verdict(rep), _dimensions(rep), _strengths(rep),
        _overtime(rep), _salary(rep), _recruitment(rep), _reviews(rep), _timeline(rep),
        _special_headlines(rep), _comparison(rep), _checklist(rep),
        _questions(rep), _evidence_appendix(rep), _legal(rep), _remedy(rep), _meta(rep),
    ]
    body: List[str] = []
    for part in _numbered(parts):
        body += part
    while body and body[-1] == "":
        body.pop()
    return "\n".join(body) + "\n"
