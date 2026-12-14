"""output 层渲染契约测试。

关注点不是像素，而是三条底线：
1. 反编造——无证据维度必须显示"未检出≠没有问题"，不能显示成 0 分安全；
2. 状态如实——blocked 渠道要在报告里出现，且带原样原因；
3. 四出口一致——dialog/markdown/html/csv 对同一事实的表述不能互相打架。
"""
from __future__ import annotations

import pytest

from models import Company, Evidence, VettingReport
from text_analysis import annotate
from output import (
    compare_csv, deliver, dimension_csv, evidence_csv, generate_interview_questions,
    one_line_verdict, radar_svg, render_dialog, render_html, render_markdown,
)
from formatting import (
    articles_for, checklist_items, coverage_gaps, level_label,
    remedy_for, source_status_lines,
)


def _report(sample_evidence):
    import risk_scoring
    res = risk_scoring.evaluate(sample_evidence)
    return VettingReport(
        subject="测试科技有限公司",
        company=Company(name="测试科技有限公司", legal_name="测试科技有限公司杭州分公司"),
        total_score=res["total_score"], grade=res["grade"]["grade"],
        grade_label=res["grade"]["label"], color=res["grade"]["color"],
        advice=res["grade"]["advice"], dimensions=res["dimensions"],
        veto_items=res["veto_items"], evidence=sample_evidence,
        collection={
            "layers": {
                "mcp": {"status": "not_configured", "evidence_count": 0,
                        "note": "未注册外部 MCP 源", "sources": []},
                "fetch": {"status": "partial", "evidence_count": 3,
                          "adapters": [
                              {"platform": "maimai", "platform_name": "脉脉",
                               "status": "blocked",
                               "blocked_reason": "需登录，无稳定公开端点", "evidence_count": 0},
                              {"platform": "bing", "platform_name": "必应搜索",
                               "status": "ok", "evidence_count": 3}]},
                "manual": {"status": "ok", "evidence_count": 0},
            },
            "checklist": [{"platform": "zhihu", "platform_name": "知乎",
                            "url": "https://www.zhihu.com/search?q=%E6%B5%8B%E8%AF%95",
                            "queries": ["测试科技有限公司 知乎 加班"],
                            "steps": ["搜公司名+避雷"], "why": "在职员工吐槽集中地"}],
            "coverage": {"covered_dimensions": ["wage_arrears"],
                         "missing_dimensions": ["risk_transfer", "labor_arbitration"]},
        },
    )


def test_dialog_shows_grade_and_advice(sample_evidence):
    text = render_dialog(_report(sample_evidence))
    assert "雇主背调" in text
    assert "级" in text
    assert "结论" in text


def test_dialog_marks_silent_dimensions(sample_evidence):
    text = render_dialog(_report(sample_evidence))
    assert "未检出" in text or "无信号维度" in text


def test_dialog_reports_blocked_channels_verbatim(sample_evidence):
    text = render_dialog(_report(sample_evidence))
    assert "脉脉" in text
    assert "需登录" in text
    assert "未配置" in text


def test_negative_dimension_polarity_not_reversed(sample_evidence):
    rep = _report(sample_evidence)
    dims = {d.code: d for d in rep.dimensions}
    assert dims["wage_arrears"].category == "negative"
    assert dims["wage_arrears"].score > 0
    # "从不拖欠工资" 只应进正面维度，绝不能进 wage_arrears
    good = [e for e in sample_evidence if "从不拖欠" in e.content]
    assert good and all("wage_arrears" not in e.dimensions for e in good)


def test_markdown_contains_required_sections(sample_evidence):
    md = render_markdown(_report(sample_evidence))
    for needle in ("单位画像", "结论", "风险维度", "人工核查清单", "证据附录",
                   "涉及法律条文", "维权路径", "数据来源实况"):
        assert needle in md
    assert "知乎" in md
    assert "https://www.zhihu.com" in md


def test_html_is_self_contained(sample_evidence):
    html = render_html(_report(sample_evidence))
    assert html.startswith("<!DOCTYPE html>")
    assert "<svg" in html
    # 零外部依赖：不能有 CDN 引用
    for forbidden in ("cdn.", "googleapis", "unpkg", "jsdelivr", "<link", "<script src"):
        assert forbidden not in html.lower()


def test_html_escapes_hostile_content():
    ev = annotate(Evidence(company="X", content="<script>alert(1)</script> 拖欠工资",
                           platform="tieba"))
    rep = VettingReport(subject="X", evidence=[ev])
    html = render_html(rep)
    assert "<script>alert(1)</script>" not in html


def test_csv_has_one_row_per_evidence(sample_evidence):
    rep = _report(sample_evidence)
    text = evidence_csv(rep)
    assert text.splitlines()[0].startswith("id,company")
    assert len(text.strip().splitlines()) == len(rep.evidence) + 1


def test_dimension_csv_flags_insufficient(sample_evidence):
    text = dimension_csv(_report(sample_evidence))
    rows = text.strip().splitlines()[1:]
    assert rows
    assert any(row.count("是") >= 1 for row in rows)   # insufficient_data / 无维度证据


def test_compare_csv_only_with_comparison(sample_evidence):
    rep = _report(sample_evidence)
    assert compare_csv(rep).strip().splitlines()[1:] == []
    # 用 cross_compare 的真实产物，而不是渲染层早年猜的形状。
    # 注意 compare_companies 自己打分，输入是 (公司, 证据)，不是分数。
    from models import Evidence
    from text_analysis import annotate
    import cross_compare

    def _ev(company, text, platform, pid):
        return annotate(Evidence(company=company, content=text, platform=platform,
                                 source_type="forum", layer="manual",
                                 url=f"https://{platform}.com/{pid}",
                                 published_at="2026-03-0%d" % (int(pid) % 8 + 1)))

    rep.comparison = cross_compare.compare_companies([
        {"company": {"name": "甲公司", "industry": "互联网", "city": "杭州"},
         "evidence": [_ev("甲公司", "拖欠工资三个月，至今没补", "maimai", "1"),
                      _ev("甲公司", "全员996，没有加班费", "nowcoder", "2")]},
        {"company": {"name": "乙公司", "industry": "互联网", "city": "杭州"},
         "evidence": [_ev("乙公司", "偶尔赶项目加两天班，有调休", "kanzhun", "3")]},
    ])
    rows = compare_csv(rep).strip().splitlines()
    assert len(rows) > 2             # 每家 × 每个有信号的维度
    assert "拖欠工资" in "\n".join(rows)
    assert "▲" not in "\n".join(rows)             # CSV 不放显示符号
    assert "worst_on_dimension" in rows[0]
    worst = [r for r in rows[1:] if ",是," in r or r.endswith("是")]
    assert any("甲公司" in r for r in worst), "欠薪维度上最差的一方必须标出来"


def test_radar_falls_back_to_bars_below_three_dimensions():
    svg = radar_svg([("欠薪", 40.0)], color="#f00")
    assert "<svg" in svg
    assert "<rect" in svg          # 少于 3 维退回条形图
    assert "aria-label=\"维度条形图\"" in svg
    wide = radar_svg([("欠薪", 40.0), ("加班", 30.0), ("仲裁", 20.0)])
    assert "aria-label=\"维度雷达图\"" in wide
    assert "<polygon" in wide


def test_deliver_writes_outside_package(sample_evidence, export_dir, tmp_path):
    target = tmp_path / "out"
    res = deliver(_report(sample_evidence), formats=["dialog", "markdown", "html", "csv"],
                  basename="unit", export_dir=target)
    assert res["dialog"]
    assert set(res["files"]) == {"markdown", "html", "csv"}
    assert (target / "unit.md").exists()
    assert (target / "unit.html").exists()
    assert any(p.name.startswith("unit_evidence") for p in target.iterdir())
    assert not res["errors"]


def test_deliver_rejects_unknown_format(sample_evidence):
    with pytest.raises(ValueError):
        deliver(_report(sample_evidence), formats=["pdf"])


def test_interview_questions_prefer_veto_dimensions():
    evs = [annotate(Evidence(company="X", content="要求签个体户合同，出了事员工个人全责",
                             platform="zhihu")),
           annotate(Evidence(company="X", content="拖欠工资两个月", platform="maimai"))]
    import risk_scoring
    res = risk_scoring.evaluate(evs)
    rep = VettingReport(subject="X", dimensions=res["dimensions"],
                        veto_items=res["veto_items"], evidence=evs)
    qs = generate_interview_questions(rep, limit=6)
    assert qs
    assert any("个体户" in q or "垫资" in q or "押金" in q for q in qs)


def test_questions_are_tied_to_detected_dimensions(sample_evidence):
    rep = _report(sample_evidence)
    qs = generate_interview_questions(rep, limit=20)
    codes = {d.code for d in rep.dimensions if not d.insufficient_data and d.score > 0}
    labels = "".join(qs)
    for code in codes:
        from text_analysis import dimension_meta
        assert dimension_meta(code).get("name", "")[:2] in labels or code not in (
            "abuse_oppression", "management_chaos", "business_risk")


def test_articles_for_rejects_unknown_ids():
    assert articles_for(["labor_law_36"])
    assert articles_for(["not_a_real_article"]) == []
    assert articles_for([]) == []


def test_remedy_channels_match_dimension():
    channels = remedy_for(["social_insurance_gap"])
    names = " ".join(str(c.get("name")) for c in channels)
    assert "公积金" in names or "社保" in names or "监察" in names


def test_coverage_gaps_are_marked_not_silent():
    rep = _report([])
    gaps = coverage_gaps(rep)
    assert len(gaps) == 2
    assert all("未检出" in g or "≠" in g for g in gaps)


def test_checklist_items_found_in_both_shapes(sample_evidence):
    rep = _report(sample_evidence)
    assert checklist_items(rep)
    rep.collection = {"layers": {"manual": {"checklist": [{"platform": "x",
                                                           "platform_name": "X",
                                                           "url": "https://x.com"}]}}}
    assert checklist_items(rep)[0]["platform_name"] == "X"


def test_detector_findings_preferred_over_quotes():
    """有结构化结论时，报告要说『拖欠 3 个月』这种事实，而不是只贴原话。"""
    ev = annotate(Evidence(company="X", content="拖欠工资三个月", platform="maimai",
                           url="https://maimai.com/p/1"))
    import risk_scoring
    res = risk_scoring.evaluate([ev])
    rep = VettingReport(subject="X", dimensions=res["dimensions"], evidence=[ev])
    rep.meta["detector_results"] = {
        "wage_arrears": {"findings": [{"statement": "拖欠 3 个月工资",
                                       "detail": "多个帖子口径一致",
                                       "url": "https://maimai.com/p/1"}],
                         "insufficient_data": False}}
    assert "拖欠 3 个月工资" in render_dialog(rep, verbose=True)
    assert "拖欠 3 个月工资" in render_markdown(rep)
    assert "拖欠 3 个月工资" in render_html(rep)


def test_renderers_fall_back_to_quotes_without_findings(sample_evidence):
    rep = _report(sample_evidence)
    assert "detector_results" not in (rep.meta or {})
    assert "原话" in render_markdown(rep) or "『" in render_markdown(rep)


def test_all_dimensions_listed_even_when_silent(sample_evidence):
    md = render_markdown(_report(sample_evidence))
    # 13 个负面维度都要出现，缺证据的显示"未检出"而不是被删掉
    assert md.count("未检出") >= 5


def test_empty_report_renders_without_crash():
    rep = VettingReport(subject="空公司")
    assert render_dialog(rep)
    assert render_markdown(rep)
    assert render_html(rep)
    assert one_line_verdict(rep)


def test_dict_form_accepted_by_all_renderers(sample_evidence):
    payload = _report(sample_evidence).to_dict()
    assert render_dialog(payload)
    assert render_markdown(payload)
    assert render_html(payload)
    assert evidence_csv(payload)


def test_level_labels_cover_all_levels():
    for level in ("none", "minimal", "low", "moderate", "elevated", "severe", "strength"):
        assert level_label(level) != level
