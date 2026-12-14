"""HTML 单文件报告：纯内联 CSS + 手写 SVG，零外部依赖、零 CDN。

为什么不用图表库：技能包要在离线环境、内网机器上都能打开，
引 Chart.js/echarts 就等于把可用性外包给 CDN。SVG 由分数直接算坐标，
渲染结果确定，也便于截图进汇报材料。
"""
from __future__ import annotations

import html as _html
import math
from typing import Any, Dict, List, Sequence, Tuple, Union

from models import VettingReport
from formatting import (
    COLOR_HEX, TREND_LABELS, _INSUFFICIENT, articles_for, as_report, checklist_items,
    color_for, comparison_facts, evidence_row, findings_by_dimension, legal_reference,
    negative_dimensions,
    official_links, overtime_facts, positive_dimensions, remedy_for, recruitment_facts,
    review_facts, salary_facts,
    short_detail, short_why, source_status_lines, subject_label, timeline_facts, unit_facts,
    unit_matrix_facts, veto_lines,
)

_esc = lambda s: _html.escape(str(s if s is not None else ""), quote=True)


# ---------------------------------------------------------------------------
# SVG 基元
# ---------------------------------------------------------------------------

def _polar(cx: float, cy: float, radius: float, index: int, total: int) -> Tuple[float, float]:
    angle = -math.pi / 2 + 2 * math.pi * index / max(1, total)
    return cx + radius * math.cos(angle), cy + radius * math.sin(angle)


def radar_svg(values: Sequence[Tuple[str, float]], size: int = 380,
              color: str = "#f46d43") -> str:
    """维度雷达图。values = [(短标签, 0~100 分)]，少于 3 个维度时雷达无意义，退回条形图。"""
    pts = [(str(label), max(0.0, min(100.0, float(v or 0)))) for label, v in values]
    if len(pts) < 3:
        return bars_svg(pts, width=size, color=color)
    cx = cy = size / 2
    radius = size / 2 - 62
    n = len(pts)
    rings = []
    for frac in (0.25, 0.5, 0.75, 1.0):
        ring = " ".join("%.1f,%.1f" % _polar(cx, cy, radius * frac, i, n) for i in range(n))
        rings.append(f'<polygon points="{ring}" fill="none" stroke="#dcdcdc" stroke-width="1"/>')
    spokes, labels = [], []
    for i, (label, _) in enumerate(pts):
        x, y = _polar(cx, cy, radius, i, n)
        spokes.append(f'<line x1="{cx:.1f}" y1="{cy:.1f}" x2="{x:.1f}" y2="{y:.1f}" '
                      f'stroke="#e8e8e8" stroke-width="1"/>')
        lx, ly = _polar(cx, cy, radius + 22, i, n)
        anchor = "middle" if abs(lx - cx) < 12 else ("start" if lx > cx else "end")
        short = label if len(label) <= 7 else label[:6] + "…"
        labels.append(f'<text x="{lx:.1f}" y="{ly + 4:.1f}" font-size="11" fill="#444" '
                      f'text-anchor="{anchor}">{_esc(short)}</text>')
    data = " ".join("%.1f,%.1f" % _polar(cx, cy, radius * (v / 100.0), i, n)
                    for i, (_, v) in enumerate(pts))
    dots = "".join(
        '<circle cx="%.1f" cy="%.1f" r="3" fill="%s"/>' %
        (*_polar(cx, cy, radius * (v / 100.0), i, n), color)
        for i, (_, v) in enumerate(pts))
    return (f'<svg viewBox="0 0 {size} {size}" width="{size}" height="{size}" '
            f'role="img" aria-label="维度雷达图" xmlns="http://www.w3.org/2000/svg">'
            f'{"".join(rings)}{"".join(spokes)}'
            f'<polygon points="{data}" fill="{color}" fill-opacity="0.24" '
            f'stroke="{color}" stroke-width="2"/>{dots}{"".join(labels)}</svg>')


def bars_svg(values: Sequence[Tuple[str, float]], width: int = 380,
             color: str = "#f46d43") -> str:
    pts = [(str(label), max(0.0, min(100.0, float(v or 0)))) for label, v in values]
    if not pts:
        return '<p class="muted">无可展示维度</p>'
    row_h, bar_h, label_w = 26, 14, 110
    height = row_h * len(pts) + 8
    track = max(20, width - label_w - 56)
    rows = []
    for i, (label, v) in enumerate(pts):
        y = 6 + i * row_h
        w = track * v / 100.0
        rows.append(
            f'<text x="{label_w - 6}" y="{y + bar_h - 2}" font-size="11" fill="#444" '
            f'text-anchor="end">{_esc(label if len(label) <= 9 else label[:8] + "…")}</text>'
            f'<rect x="{label_w}" y="{y}" width="{track}" height="{bar_h}" rx="3" fill="#f0f0f0"/>'
            f'<rect x="{label_w}" y="{y}" width="{w:.1f}" height="{bar_h}" rx="3" fill="{color}"/>'
            f'<text x="{label_w + track + 6}" y="{y + bar_h - 2}" font-size="11" fill="#666">'
            f'{v:.0f}</text>')
    return (f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
            f'role="img" aria-label="维度条形图" xmlns="http://www.w3.org/2000/svg">'
            f'{"".join(rows)}</svg>')


def _grade_suffix(grade: str) -> str:
    # "不评级"/"N/A" 不是等级，拼"级"字会读成"不评级 级"
    return " 级" if grade in ("A", "B", "C", "D", "E") else ""


def gauge_svg(score: float, grade: str, color: str, size: int = 132) -> str:
    s = max(0.0, min(100.0, float(score or 0)))
    cx = cy = size / 2
    r = size / 2 - 12
    circumference = 2 * math.pi * r
    dash = circumference * s / 100.0
    return (f'<svg viewBox="0 0 {size} {size}" width="{size}" height="{size}" '
            f'role="img" aria-label="综合风险分" xmlns="http://www.w3.org/2000/svg">'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#eeeeee" stroke-width="10"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="10" '
            f'stroke-dasharray="{dash:.1f} {circumference:.1f}" stroke-linecap="round" '
            f'transform="rotate(-90 {cx} {cy})"/>'
            f'<text x="{cx}" y="{cy - 2}" text-anchor="middle" font-size="24" font-weight="700" '
            f'fill="{color}">{s:.0f}</text>'
            f'<text x="{cx}" y="{cy + 18}" text-anchor="middle" font-size="12" fill="#666">'
            f'{_esc(grade)}{_grade_suffix(grade)}</text></svg>')


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------

_CSS = """
:root{--ink:#1c1c1c;--muted:#6b6b6b;--line:#e6e6e6;--bg:#f7f7f8}
*{box-sizing:border-box}
body{margin:0;padding:28px 20px 60px;background:var(--bg);color:var(--ink);
font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
line-height:1.7;font-size:14.5px}
.wrap{max-width:980px;margin:0 auto}
h1{font-size:24px;margin:0 0 6px}
h2{font-size:18px;margin:34px 0 10px;padding-left:10px;border-left:4px solid #333}
h3{font-size:15px;margin:18px 0 6px}
.card{background:#fff;border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:14px}
.hero{display:flex;gap:22px;align-items:center;flex-wrap:wrap}
.hero-meta{flex:1;min-width:240px}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12.5px;
color:#fff;margin-right:6px}
.muted{color:var(--muted);font-size:13px}
table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13.5px}
th,td{border:1px solid var(--line);padding:7px 9px;text-align:left}
th{background:#fafafa;font-weight:600}
td.num{text-align:right;font-variant-numeric:tabular-nums}
ul,ol{margin:6px 0;padding-left:22px}
li{margin:3px 0}
blockquote{margin:8px 0;padding:8px 12px;background:#fbfbf6;border-left:3px solid #d8c98a;
color:#3a3a3a;font-size:13.5px}
.veto{background:#fff2f0;border:1px solid #ffbbb0;border-radius:10px;padding:12px 16px;margin:10px 0}
.veto ul{margin:0}
li.veto{background:#fff2f0;border:1px solid #ffbbb0;padding:6px 10px;margin:4px 0;list-style:none}
span.veto{color:#b71c1c;font-weight:600;background:none;border:none;padding:0}
ol.rank{padding-left:6px;list-style:none}
ol.rank li{border-bottom:1px dashed var(--line);padding:4px 0}
.ev{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:8px 0;background:#fff}
.ev .hd{font-size:12.5px;color:var(--muted)}
.charts{display:flex;gap:20px;flex-wrap:wrap;align-items:center;justify-content:center}
a{color:#1668c3;word-break:break-all}
code{background:#f2f2f4;padding:1px 5px;border-radius:4px;font-size:12.5px}
.foot{margin-top:30px;color:var(--muted);font-size:12.5px}
"""


def _hero(report: VettingReport) -> str:
    color = color_for(report.color)
    dims = negative_dimensions(report)
    shown = [(str(d.get("short") or d.get("name")), float(d.get("score") or 0)) for d in dims
             if not d.get("insufficient_data")]
    if len(shown) < 3:
        shown = [(str(d.get("short") or d.get("name")), float(d.get("score") or 0)) for d in dims[:8]]
    chart = radar_svg(shown, color=color)
    unit = unit_facts((report.meta or {}).get("unit_profile"))
    pill = ""
    if not unit.get("empty"):
        label = unit["short"] if not unit.get("unknown") else "类型未判定"
        conf = (f" · 置信 {unit['confidence']:.2f}" if not unit.get("unknown") else "")
        pill = (f"<span class='pill' style='background:#5b6ba0'>{_esc(label + conf)}</span>")
    return (
        f'<div class="card hero"><div>{gauge_svg(report.total_score, report.grade, color)}'
        f'<div class="muted" style="text-align:center">风险分越高越危险</div></div>'
        f'<div class="hero-meta"><h1>雇主背景调查报告</h1>'
        f'<div style="font-size:16px;margin:4px 0 8px">{_esc(subject_label(report))}</div>'
        f'<div><span class="pill" style="background:{color}">{_esc(report.grade)}'
        f'{_grade_suffix(report.grade)} · '
        f'{_esc(report.grade_label)}</span>{pill}'
        f'<span class="muted">生成于 {_esc(report.generated_at)}</span></div>'
        + (f'<p>{_esc(report.question)}</p>' if report.question else "")
        + (f'<p><strong>建议：</strong>{_esc(report.advice)}</p>' if report.advice else "")
        + f'</div><div>{chart}</div></div>')


def _profile(report: VettingReport) -> str:
    c = report.company
    if c is None:
        return ""
    pairs = [("单位名称", c.display_name or c.name), ("工商注册名", c.legal_name),
             ("别名", "、".join(c.aliases)),
             ("所在地", " ".join(x for x in (c.province, c.city) if x)),
             ("行业", c.industry), ("规模", c.scale), ("性质", c.nature),
             ("成立日", c.founded), ("注册资本", c.registered_capital),
             ("经营状态", c.business_status),
             ("社保参保人数", "" if c.social_insured_count is None else str(c.social_insured_count)),
             ("工商公示链接", c.official_registry_url)]
    rows = [(k, v) for k, v in pairs if v]
    if not rows:
        return ""
    body = "".join(f"<tr><th>{_esc(k)}</th><td>{_link(v)}</td></tr>" for k, v in rows)
    return f'<h2>单位画像</h2><div class="card"><table>{body}</table></div>'


def _link(value: Any) -> str:
    text = str(value or "")
    if text.startswith("http"):
        return f'<a href="{_esc(text)}" target="_blank" rel="noopener">{_esc(text)}</a>'
    return _esc(text)


def _verdict(report: VettingReport) -> str:
    if not report.veto_items:
        return ""
    lis = "".join(f"<li>{_esc(l)}</li>" for l in veto_lines(report))
    return f'<div class="veto"><h3>⛔ 一票否决项</h3><ul>{lis}</ul></div>'


def _dimensions(report: VettingReport) -> str:
    dims = negative_dimensions(report)
    rows = []
    for d in dims:
        if d.get("insufficient_data") or float(d.get("score") or 0) <= 0:
            rows.append(f"<tr><td>{_esc(d.get('name'))}</td>"
                        f"<td colspan='4' class='muted'>{_INSUFFICIENT}</td></tr>")
            continue
        rows.append(
            f"<tr><td>{_esc(d.get('name'))}</td>"
            f"<td class='num'>{float(d.get('score') or 0):.0f}</td>"
            f"<td>{_esc(d.get('level'))}</td>"
            f"<td class='num'>{d.get('hits', 0)}</td>"
            f"<td>{_esc(TREND_LABELS.get(str(d.get('trend') or ''), '—'))}</td></tr>")
    table = ("<table><thead><tr><th>维度</th><th>得分</th><th>等级</th>"
             "<th>证据数</th><th>趋势</th></tr></thead><tbody>"
             + "".join(rows) + "</tbody></table>")
    findings = findings_by_dimension(report)
    quotes = []
    for d in dims:
        if d.get("insufficient_data") or float(d.get("score") or 0) <= 0:
            continue
        code = str(d.get("code") or "")
        block = findings.get(code) or []
        for f in block[:3]:
            detail = f"<div class='muted'>{_esc(short_detail(f.get('detail', '')))}</div>" \
                if f.get("detail") else ""
            src = (f"<div class='hd'>出处 <a href='{_esc(f['url'])}' target='_blank' "
                   f"rel='noopener'>{_esc(f['url'][:60])}</a></div>") if f.get("url") else ""
            quotes.append(f"<blockquote><strong>{_esc(d.get('name'))}</strong>："
                          f"{_esc(f.get('statement', ''))}{detail}{src}</blockquote>")
        if not block:
            for q in [q for q in (d.get("top_quotes") or []) if q][:2]:
                quotes.append(f"<blockquote><strong>{_esc(d.get('name'))}</strong> 原话："
                              f"{_esc(q)}</blockquote>")
    pos = positive_dimensions(report)
    strengths = ""
    if pos:
        items = "".join(f"<li><strong>{_esc(p.get('name'))}</strong> "
                        f"{float(p.get('score') or 0):.0f}/100（{_esc(p.get('hits', 0))} 条）</li>"
                        for p in pos)
        strengths = f"<h3>正向信号</h3><ul>{items}</ul>"
    return f"<h2>风险维度明细</h2><div class='card'>{table}{strengths}{''.join(quotes)}</div>"


def _comparison(report: VettingReport) -> str:
    facts = comparison_facts(report.comparison)
    if facts.get("empty"):
        return ""
    parts = [f"<p><strong>{_esc(facts['headline'])}</strong></p>"]
    scope = facts.get("scope") or {}
    if isinstance(scope, dict) and (scope.get("city") or scope.get("industry")):
        parts.append(f"<p class='muted'>范围口径：city={_esc(scope.get('city') or '未指定')}，"
                     f"industry={_esc(scope.get('industry') or '未指定')}</p>")
    for g in facts["groups"]:
        head = (f"{g['name']}：{g['company_count']} 家、{g['evidence_total']} 条证据"
                + (f"，中位综合分 {g['avg_total_score']}" if g["avg_total_score"] is not None else ""))
        parts.append(f"<h3>{_esc(head)}{'（数据不足）' if g['insufficient_data'] else ''}</h3>")
        if g["ranking"]:
            parts.append("<ol class='rank'>" + "".join(
                f"<li>{_esc(r['name'])}：<span class='num'>{_esc(r['total_score'])}</span> 分 · "
                f"{_esc(r['grade'])}"
                + ("　<span class='veto'>⛔ 含一票否决</span>" if r["has_veto"] else "")
                + f"（证据 {r['evidence_count']} 条）</li>" for r in g["ranking"]) + "</ol>")
        table = g["table"]
        if table["rows"]:
            thead = "".join(f"<th>{_esc(h)}</th>" for h in table["head"])
            tbody = "".join("<tr><td>" + _esc(row[0]) + "</td>"
                            + "".join(f"<td class='num'>{_esc(c)}</td>" for c in row[1:]) + "</tr>"
                            for row in table["rows"])
            parts.append(f"<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>"
                         f"<p class='muted'>{_esc(table['note'])}</p>")
        if g["common_risks"]:
            parts.append("<h3>组内普遍风险</h3><ul>" + "".join(
                f"<li>{_esc(d['name'])}：{float(d['hit_rate'] or 0):.0%} 的公司命中"
                f"（{_esc(d['hit_count'])} 家，平均分 {_esc(d['avg_score'])}）</li>"
                for d in g["common_risks"]) + "</ul>")
    if facts["avoid"]:
        parts.append("<h3>建议优先排除</h3><ul>"
                     + "".join(f"<li class='veto'>{_esc(a)}</li>" for a in facts["avoid"]) + "</ul>")
    if facts["significant"]:
        parts.append("<h3>分差显著的维度</h3><ul>" + "".join(
            f"<li>{_esc(s['name'])}：分差 {_esc(s['gap'])} —— {_esc(s['hint'])}</li>"
            for s in facts["significant"]) + "</ul>")
    if facts["close_pairs"]:
        parts.append("<h3>名次接近，别当结论</h3><ul>" + "".join(
            f"<li>{_esc(c['pair'])}：分差 {_esc(c['diff'])}，名次由「{_esc(c['decided_by'])}」决定</li>"
            for c in facts["close_pairs"]) + "</ul>")
    if facts["regional"]:
        parts.append("<h3>跨组共性</h3><ul>" + "".join(
            f"<li>{_esc(r['name'])}：命中占比 {float(r['hit_rate'] or 0):.0%}，覆盖 {_esc(r['group_count'])} 个分组</li>"
            for r in facts["regional"]) + "</ul>")
    if facts["comparability"]:
        parts.append(f"<p class='muted'>可比性：{_esc(facts['comparability'])}</p>")
    for s in facts["sufficiency"]:
        parts.append(f"<p class='muted'>{_esc(s)}</p>")
    for m in facts["missing"]:
        parts.append(f"<p class='muted'>缺口：{_esc(m)}</p>")
    if facts["disclaimer"]:
        parts.append(f"<p class='muted'>{_esc(facts['disclaimer'])}</p>")
    return "<h2>横向对比</h2><div class='card'>" + "".join(parts) + "</div>"


def _special(title: str, facts: Dict[str, Any]) -> str:
    """专项（工时/薪酬/时间线）的 HTML 展开。数据不足的子块保留并标灰，
    空白不渲染成'没问题'。"""
    if facts.get("empty"):
        return ""
    head = f"<p><strong>{_esc(facts.get('headline', ''))}</strong></p>" if facts.get("headline") else ""
    blocks = []
    for block in (facts.get("blocks") or []):
        lines = [str(l) for l in (block.get("lines") or []) if str(l).strip()]
        if not lines:
            continue
        cls = " class='muted'" if block.get("insufficient") else ""
        inner = "".join(f"<li>{_esc(l.lstrip('- '))}</li>" for l in lines)
        tag = "（数据不足）" if block.get("insufficient") else ""
        blocks.append(f"<div{cls}><h3>{_esc(block.get('title', ''))}{tag}</h3><ul>{inner}</ul></div>")
    if not blocks:
        blocks.append("<p class='muted'>本节无可核验输入，未给出任何数字。</p>")
    missing = [str(m) for m in (facts.get("missing") or []) if m]
    if missing:
        blocks.append("<p class='muted'><strong>缺口</strong>：" + _esc("；".join(missing)) + "</p>")
    scopes = facts.get("insufficient_scopes") or []
    if scopes:
        blocks.append("<p class='muted'>以下口径因样本不足本轮不输出结论："
                      + _esc("、".join(str(s) for s in scopes)) + "</p>")
    notes = [f"<p class='muted'>{_esc(n)}</p>" for n in (facts.get("notes") or [])]
    if facts.get("disclaimer"):
        notes.append(f"<p class='muted'>{_esc(facts['disclaimer'])}</p>")
    table_html = ""
    table = facts.get("table") or {}
    if isinstance(table, dict) and table.get("rows"):
        head = "".join(f"<th>{_esc(h)}</th>" for h in table["head"])
        body = "".join("<tr>" + "".join(
            f"<td>{_esc(c)}</td>" if i == 0 else f"<td class='num'>{_esc(c)}</td>"
            for i, c in enumerate(row)) + "</tr>" for row in table["rows"])
        table_html = (f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
                      + (f"<p class='muted'>{_esc(table.get('note', ''))}</p>" if table.get("note") else ""))
    return (f"<h2>{_esc(title)}</h2><div class='card'>" + head + "".join(blocks)
            + table_html + "".join(notes) + "</div>")


def _overtime(report: VettingReport) -> str:
    return _special("工时与加班专项", overtime_facts((report.meta or {}).get("overtime")))


def _salary(report: VettingReport) -> str:
    return _special("薪酬核验专项", salary_facts(report.salary))


def _recruitment(report: VettingReport) -> str:
    return _special("招聘真实性专项", recruitment_facts((report.meta or {}).get("recruitment")))


def _reviews(report: VettingReport) -> str:
    return _special("口碑主题分布", review_facts((report.meta or {}).get("reviews")))


def _timeline(report: VettingReport) -> str:
    return _special("纵向时间线", timeline_facts(report.timeline))


def _unit(report: VettingReport) -> str:
    """单位类型口径章节：单家给完整画像，多单位给类型矩阵。"""
    meta = report.meta or {}
    facts = unit_facts(meta.get("unit_profile"), meta.get("unit_calibration") or [])
    if not facts.get("empty"):
        return _special("单位类型与口径", facts)
    return _special("各单位类型口径", unit_matrix_facts(meta.get("unit_profiles")))


def _special_headlines(report: VettingReport) -> str:
    items = [h for h in ((report.meta or {}).get("special_headlines") or []) if isinstance(h, dict)]
    if not items:
        return ""
    lis = []
    for entry in items:
        name = _esc(str(entry.get("company") or ""))
        bits = [f"{k}：{v}" for k, v in entry.items() if k != "company" and v]
        if bits:
            lis.append(f"<li><strong>{name}</strong> ｜ {_esc('；'.join(str(b) for b in bits))}</li>")
    if not lis:
        return ""
    return ("<h2>各家专项要点</h2><div class='card'>"
            "<p class='muted'>对比模式下只列要点行；空着不代表该公司没有这个问题，"
            "单家背调才会展开完整专项。</p>"
            f"<ul>{''.join(lis)}</ul></div>")


def _checklist(report: VettingReport) -> str:
    check = checklist_items(report)
    if not check:
        return ""
    blocks = []
    for item in check:
        if not isinstance(item, dict):
            continue
        name = item.get("platform_name") or item.get("platform") or "渠道"
        urls = ([item.get("url")] if item.get("url") else []) + list(item.get("alt_urls") or [])[:2]
        link_html = "".join(f"<li>{_link(u)}</li>" for u in urls if u)
        q_html = "".join(f"<li><code>{_esc(q)}</code></li>" for q in (item.get("queries") or [])[:4])
        s_html = "".join(f"<li>{_esc(s)}</li>" for s in (item.get("steps") or [])[:4])
        why = f"<p class='muted'>{_esc(short_why(item))}</p>" if item.get("why") else ""
        blocks.append(f"<div class='ev'><h3>{_esc(name)}</h3>{why}"
                      f"<div class='muted'>直达链接</div><ul>{link_html or '<li>（无）</li>'}</ul>"
                      f"<div class='muted'>建议检索式</div><ul>{q_html or '<li>（无）</li>'}</ul>"
                      f"<div class='muted'>核查步骤</div><ol>{s_html}</ol></div>")
    return ("<h2>人工核查清单</h2>"
            "<div class='card'><p class='muted'>以下渠道无稳定公开端点，工具不替它们编造内容；"
            "点开链接按检索式自查即可补齐证据。</p>" + "".join(blocks) + "</div>")


def _questions(report: VettingReport) -> str:
    if not report.interview_questions:
        return ""
    lis = "".join(f"<li>{_esc(q)}</li>" for q in report.interview_questions)
    return f"<h2>面试反问清单</h2><div class='card'><ol>{lis}</ol></div>"


def _evidence(report: VettingReport) -> str:
    if not report.evidence:
        return ""
    blocks = []
    ordered = sorted(report.evidence,
                     key=lambda e: (not e.is_negative, -(e.confidence * (e.credibility or e.confidence))))
    for i, ev in enumerate(ordered, start=1):
        tag = "负面" if ev.is_negative else ("正面" if ev.is_positive else "中性")
        body = ev.quote or ev.excerpt or ev.content or ""
        blocks.append(
            f"<div class='ev'><div class='hd'>证据 {i} ｜ {tag} ｜ {_esc(ev.short_label())} ｜ "
            f"置信 {ev.confidence:.2f} ／ 可信 {ev.credibility:.2f}"
            + (" ｜ 内部人士" if ev.insider else "") + "</div>"
            + (f"<h3>{_esc(ev.title)}</h3>" if ev.title else "")
            + (f"<blockquote>{_esc(body)}</blockquote>" if body else "")
            + (f"<div class='muted'>维度：{_esc('、'.join(ev.dimensions))}</div>" if ev.dimensions else "")
            + (f"<div>{_link(ev.url)}</div>" if ev.url else "") + "</div>")
    return (f"<h2>证据附录（{len(report.evidence)} 条）</h2>"
            "<div class='card'><p class='muted'>引文为原文摘录，本报告不作改写。</p>"
            + "".join(blocks) + "</div>")


def _legal(report: VettingReport) -> str:
    arts = ([a for a in report.legal_basis if isinstance(a, dict)] if report.legal_basis
            else articles_for(list(dict.fromkeys(
                i for d in report.dimensions for i in (d.legal_basis or [])))))
    if not arts:
        return ""
    blocks = "".join(
        f"<div class='ev'><h3>《{_esc(a.get('law'))}》{_esc(a.get('article'))}"
        f"（{_esc(a.get('topic'))}）</h3>"
        f"<p>{_esc(a.get('summary'))}</p>"
        + (f"<p class='muted'>实务要点：{_esc(a.get('practical'))}</p>" if a.get("practical") else "")
        + "</div>" for a in arts)
    ref = legal_reference().get("official_links") or {}
    links = "".join(f"<li>{_esc(ref.get(f'{k}_name') or k)}：<a href='{_esc(v)}' target='_blank' "
                    f"rel='noopener'>{_esc(v)}</a></li>"
                    for k, v in official_links().items())
    return (f"<h2>法律依据</h2>{blocks}"
            f"<div class='card'><h3>权威核验入口</h3><ul>{links}</ul></div>")


def _remedy(report: VettingReport) -> str:
    codes = [str(d.get("code") or "") for d in negative_dimensions(report)
             if not d.get("insufficient_data")]
    channels = report.remedy_channels or remedy_for(codes)
    if not channels:
        return ""
    lis = "".join(
        f"<li><strong>{_esc(ch.get('name'))}</strong>（成本 {_esc(ch.get('cost'))}／"
        f"时限 {_esc(ch.get('timeline'))}）<br>{_esc(ch.get('how'))}</li>" for ch in channels)
    pres = (legal_reference().get("evidence_preservation") or {}).get("items") or []
    groups = "".join(f"<li><strong>{_esc(g.get('type'))}</strong>：{_esc('；'.join(g.get('items') or []))}</li>"
                     for g in pres)
    tips = "".join(f"<blockquote>{_esc(t)}</blockquote>"
                   for t in (legal_reference().get("evidence_preservation") or {}).get("key_reminders") or [])
    return (f"<h2>维权路径与取证</h2><div class='card'><ol>{lis}</ol>"
            f"<h3>取证清单</h3><ul>{groups}</ul>{tips}</div>")


def _meta(report: VettingReport) -> str:
    status = source_status_lines(report)
    parts = []
    if status:
        parts.append("<h3>各渠道状态</h3><ul>" +
                     "".join(f"<li>{_esc(s.lstrip('- '))}</li>" for s in status) + "</ul>")
    if report.gaps:
        parts.append("<h3>本次缺口</h3><ul>" +
                     "".join(f"<li>{_esc(g)}</li>" for g in report.gaps) + "</ul>")
    if report.disclaimers:
        parts.append("<h3>声明</h3><ul>" +
                     "".join(f"<li>{_esc(d)}</li>" for d in report.disclaimers) + "</ul>")
    if not parts:
        return ""
    return "<h2>数据来源实况</h2><div class='card'>" + "".join(parts) + "</div>"


_CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
           "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八"]


def _numbered(sections: List[str]) -> str:
    """按实际出现的章节顺序补中文编号。专项章节会因缺数据整节消失，
    写死编号就会出现断号，看起来像报告漏印了一页。"""
    out: List[str] = []
    index = 0
    for html in sections:
        if not html:
            continue
        if "<h2>" in html:
            index += 1
            label = _CN_NUM[index - 1] if index <= len(_CN_NUM) else str(index)
            html = html.replace("<h2>", f"<h2>{label}、", 1)
        out.append(html)
    return "".join(out)


def render_html(report: Union[VettingReport, Dict[str, Any]], title: str = "") -> str:
    rep = as_report(report)
    head = (f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{_esc(title or ('雇主背调 · ' + subject_label(rep)))}</title>"
            f"<style>{_CSS}</style></head><body><div class='wrap'>")
    body = _hero(rep) + _numbered([
        _profile(rep), _unit(rep), _verdict(rep), _dimensions(rep),
        _overtime(rep), _salary(rep), _recruitment(rep), _reviews(rep), _timeline(rep),
        _special_headlines(rep), _comparison(rep),
        _checklist(rep), _questions(rep), _evidence(rep),
        _legal(rep), _remedy(rep), _meta(rep),
    ])
    return head + body + ("<div class='foot'>本报告由 employer-vetting 生成，仅陈述事实与出处，"
                          "不构成法律意见。对外传播请勿附加人身评价。</div></div></body></html>")
