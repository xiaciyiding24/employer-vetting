"""专项分析（工时 / 薪酬 / 时间线）与渲染层之间的契约测试。

这些测试存在的理由：analysis 返回的是嵌套结构，渲染层以前按猜的键名读，
读不到就静默跳过 —— 报告看起来"完整"，实际整节是空的。
这里直接把 analysis 的真实产物灌进三个渲染器，键名对不上就会红。
"""
from __future__ import annotations

import pytest


@pytest.fixture()
def salary_result(sample_evidence):
    import salary_analysis
    return salary_analysis.analyze(sample_evidence, offer="12-18K·14薪", city="杭州",
                                   position="后端开发", years=3,
                                   benchmark_samples=[13000, 15000, 16000, 14500, 17000, 12000])


@pytest.fixture()
def salary_result_thin(sample_evidence):
    import salary_analysis
    return salary_analysis.analyze(sample_evidence, offer="12-18K", city="杭州",
                                   benchmark_samples=[13000, 15000])


@pytest.fixture()
def overtime_result(sample_evidence):
    import overtime_analysis
    return overtime_analysis.analyze(sample_evidence, city="杭州")


@pytest.fixture()
def turnover_result(sample_evidence):
    import turnover_analysis
    return turnover_analysis.analyze(sample_evidence, company="测试科技有限公司",
                                     insured_count=80, hiring_scale=300,
                                     claimed_headcount=1000)


def _report_with(sample_report, salary=None, overtime=None, timeline=None):
    sample_report.salary = salary
    sample_report.timeline = timeline
    sample_report.meta = dict(sample_report.meta or {})
    sample_report.meta["overtime"] = overtime
    return sample_report


# ---------------------------------------------------------------------------
# 薪酬
# ---------------------------------------------------------------------------

def test_salary_facts_reads_real_analysis_shape(salary_result):
    from formatting import salary_facts
    facts = salary_facts(salary_result)
    titles = [b["title"] for b in facts["blocks"]]
    assert "市场基准" in titles and "市场判断" in titles
    assert "薪酬结构红旗" in titles and "到手反推" in titles
    assert facts["headline"]


def test_salary_benchmark_percentiles_present_when_enough_samples(salary_result):
    from formatting import salary_facts
    blocks = {b["title"]: b for b in salary_facts(salary_result)["blocks"]}
    assert "P25" in " ".join(blocks["市场基准"]["lines"])


def test_salary_no_percentile_when_samples_insufficient(salary_result_thin):
    """反编造核心：样本不足时整份输出里不能出现任何分位数数字。"""
    from formatting import salary_facts
    facts = salary_facts(salary_result_thin)
    joined = " ".join(l for b in facts["blocks"] for l in b["lines"])
    assert "不输出分位数" in joined
    assert "P25" not in joined and "P50" not in joined
    assert facts["insufficient_scopes"]


def test_salary_offer_range_is_grounded_in_input(salary_result):
    from formatting import salary_facts
    joined = " ".join(l for b in salary_facts(salary_result)["blocks"] for l in b["lines"])
    assert "15,000" in joined or "12,000" in joined   # 区间中点/端点，均来自 offer 原文
    assert "14 薪" in joined


def test_salary_section_renders_in_all_formats(sample_report, salary_result):
    from output import render_dialog, render_html, render_markdown
    rep = _report_with(sample_report, salary=salary_result)
    for text in (render_markdown(rep), render_html(rep)):
        assert "薪酬核验" in text
        assert "口径" in text or "offer" in text
    dialog = render_dialog(rep)
    assert "薪酬核验专项" in dialog


def test_salary_absent_section_is_not_fabricated(sample_report):
    from output import render_markdown
    text = render_markdown(_report_with(sample_report, salary=None))
    assert "薪酬核验" not in text


# ---------------------------------------------------------------------------
# 工时
# ---------------------------------------------------------------------------

def test_overtime_hours_carry_their_assumptions(overtime_result):
    from formatting import overtime_facts
    facts = overtime_facts(overtime_result)
    blocks = {b["title"]: b for b in facts["blocks"]}
    assert "周工时推算" in blocks
    lines = " ".join(blocks["周工时推算"]["lines"])
    if not blocks["周工时推算"]["insufficient"]:
        assert "假设" in lines or "依据" in lines


def test_overtime_unpaid_signal_survives_to_render(overtime_result):
    from formatting import overtime_facts
    blocks = {b["title"]: b for b in overtime_facts(overtime_result)["blocks"]}
    assert "加班报酬" in blocks
    assert any("没有加班费" in l or "加班" in l for l in blocks["加班报酬"]["lines"])


def test_overtime_mitigation_answers_the_elastic_workday_excuse(overtime_result):
    from formatting import overtime_facts
    facts = overtime_facts(overtime_result)
    assert facts["mitigation"], "『弹性工作制』免责说明必须随工时结论一起给出"


def test_overtime_renders_without_analysis_input(sample_report):
    """meta 里没有 overtime 时三个渲染器都不能出现这一节，也不能报错。"""
    from output import render_dialog, render_html, render_markdown
    rep = _report_with(sample_report, overtime=None)
    assert "工时与加班" not in render_dialog(rep)
    assert "工时与加班" not in render_markdown(rep)
    assert "工时与加班" not in render_html(rep)


def test_overtime_section_renders_in_all_formats(sample_report, overtime_result):
    from output import render_dialog, render_html, render_markdown
    rep = _report_with(sample_report, overtime=overtime_result)
    for text in (render_dialog(rep), render_markdown(rep), render_html(rep)):
        assert "工时与加班" in text


# ---------------------------------------------------------------------------
# 时间线
# ---------------------------------------------------------------------------

def test_timeline_layoff_batches_and_arbitration_are_separate_blocks(turnover_result):
    from formatting import timeline_facts
    facts = timeline_facts(turnover_result)
    titles = [b["title"] for b in facts["blocks"]]
    assert "裁员/缩编批次" in titles
    assert "涉诉与仲裁" in titles
    assert "参保 vs 招聘规模" in titles


def test_timeline_headcount_gap_flags_insured_mismatch(turnover_result):
    from formatting import timeline_facts
    blocks = {b["title"]: b for b in timeline_facts(turnover_result)["blocks"]}
    joined = " ".join(blocks["参保 vs 招聘规模"]["lines"])
    assert "参保/宣称" in joined
    assert "8%" in joined or "缺口明显" in joined or "偏低" in joined


def test_timeline_states_undated_evidence_instead_of_hiding_it():
    from models import Evidence
    from text_analysis import annotate
    from formatting import timeline_facts
    import turnover_analysis
    items = [annotate(Evidence(company="X", content="去年裁了一批人", platform="maimai",
                               source_type="forum", layer="manual"))]
    facts = timeline_facts(turnover_analysis.analyze(items, company="X"))
    joined = " ".join(l for b in facts["blocks"] for l in b["lines"])
    assert "无法归批" in joined or "缺" in joined or "发帖" in joined


def test_timeline_section_renders_in_all_formats(sample_report, turnover_result):
    from output import render_dialog, render_html, render_markdown
    rep = _report_with(sample_report, timeline=turnover_result)
    for text in (render_dialog(rep), render_markdown(rep), render_html(rep)):
        assert "纵向时间线" in text


def test_generic_timeline_dict_still_reads():
    """workflow 之外（比如从台账读回来的旧报告）可能给的是通用结构。"""
    from formatting import timeline_facts
    facts = timeline_facts({"buckets": [{"label": "近6个月", "count": 3}],
                            "dimension_trends": [{"name": "加班强度", "trend": "worsening"}],
                            "note": "按发布时间归档"})
    joined = " ".join(b["title"] + " ".join(b["lines"]) for b in facts["blocks"])
    assert "近6个月" in joined and "近期恶化" in joined
    assert "按发布时间归档" in facts["notes"]


# ---------------------------------------------------------------------------
# 章节编号：专项章节会随数据消失，编号不能断
# ---------------------------------------------------------------------------

def _cmp_evidence(company, rows):
    from models import Evidence
    from text_analysis import annotate
    return [annotate(Evidence(company=company, content=text, platform=platform,
                              source_type="forum", layer="manual",
                              url=f"https://{platform}.com/{i}",
                              published_at=f"2026-0{(i % 8) + 1}-15"))
            for i, (text, platform) in enumerate(rows)]


@pytest.fixture()
def compare_result():
    import cross_compare
    return cross_compare.compare_companies([
        {"company": {"name": "甲公司", "industry": "互联网", "city": "杭州", "scale": "100-499人"},
         "evidence": _cmp_evidence("甲公司", [
             ("拖欠工资三个月，至今没补", "maimai"),
             ("全员996，没有加班费", "nowcoder"),
             ("入职要自己签个体户合同", "zhihu")])},
        {"company": {"name": "乙公司", "industry": "互联网", "city": "杭州", "scale": "100-499人"},
         "evidence": _cmp_evidence("乙公司", [
             ("偶尔赶项目加两天班，有调休", "kanzhun"),
             ("从不拖欠工资", "liepin")])},
    ])


@pytest.fixture()
def region_result():
    import cross_compare
    return cross_compare.compare_region_industry(
        {"杭州电商": [
            {"company": {"name": "甲公司", "industry": "电商", "city": "杭州"},
             "evidence": _cmp_evidence("甲公司", [("拖欠工资三个月", "maimai"),
                                                 ("强制签自愿离职协议", "nowcoder")])},
            {"company": {"name": "乙公司", "industry": "电商", "city": "杭州"},
             "evidence": _cmp_evidence("乙公司", [("周末双休不加班", "kanzhun")])}],
         "深圳硬件": [
            {"company": {"name": "丙公司", "industry": "硬件", "city": "深圳"},
             "evidence": _cmp_evidence("丙公司", [("试用期不缴社保", "zhihu"),
                                                 ("押金2000元", "xiaohongshu")])},
            {"company": {"name": "丁公司", "industry": "硬件", "city": "深圳"},
             "evidence": _cmp_evidence("丁公司", [("拖欠工资两个月", "maimai")])}]},
        city="", industry="")


def test_comparison_facts_transposes_matrix(compare_result):
    from formatting import comparison_facts
    facts = comparison_facts(compare_result)
    assert not facts["empty"]
    group = facts["groups"][0]
    assert group["table"]["head"][:3] == ["维度", "甲公司", "乙公司"]
    assert group["table"]["rows"]
    assert [r["name"] for r in group["ranking"]] == ["甲公司", "乙公司"]
    assert facts["headline"]


def test_comparison_marks_worst_company_per_dimension(compare_result):
    from formatting import comparison_facts
    rows = comparison_facts(compare_result)["groups"][0]["table"]["rows"]
    joined = " ".join(" ".join(r) for r in rows)
    assert "▲" in joined, "每个负面维度上最差的一方要标出来"


def test_comparison_veto_company_is_in_avoid_list():
    import cross_compare
    from formatting import comparison_facts
    comp = cross_compare.compare_companies([
        {"company": {"name": "甲公司"}, "evidence": _cmp_evidence("甲公司", [
            ("公司快倒闭了，工资已经拖欠三个月", "maimai"),
            ("大规模裁员不给赔偿", "nowcoder"),
            ("拖欠工资三个月，至今没补", "zhihu"),
            ("全员996没有加班费", "liepin")])},
        {"company": {"name": "乙公司"}, "evidence": _cmp_evidence("乙公司", [
            ("周末双休，从不拖欠工资", "kanzhun")])},
    ])
    facts = comparison_facts(comp)
    if comp.get("ranking") and comp["ranking"][0].get("has_veto"):
        assert any("甲公司" in a for a in facts["avoid"])


def test_comparison_renders_in_all_formats(sample_report, compare_result):
    from output import render_dialog, render_html, render_markdown
    rep = _report_with(sample_report, salary=None, overtime=None)
    rep.comparison = compare_result
    for text in (render_dialog(rep), render_markdown(rep), render_html(rep)):
        assert "横向对比" in text and "甲公司" in text and "乙公司" in text


def test_region_comparison_keeps_groups_separate(region_result):
    from formatting import comparison_facts
    facts = comparison_facts(region_result)
    names = [g["name"] for g in facts["groups"]]
    assert names == ["杭州电商", "深圳硬件"]
    assert all(g["table"]["rows"] or g["ranking"] for g in facts["groups"])
    assert facts["sufficiency"], "分组对比必须自带取样充分性声明"


def test_region_common_risks_are_honest_about_sample(region_result):
    from formatting import comparison_facts
    facts = comparison_facts(region_result)
    joined = " ".join(facts["sufficiency"])
    assert "本批样本" in joined or "不能推断" in joined or "线索" in joined
    for g in facts["groups"]:
        for d in g["common_risks"]:
            assert 0 <= float(d["hit_rate"]) <= 1


def test_region_comparison_renders(sample_report, region_result):
    from output import render_dialog, render_html, render_markdown
    rep = _report_with(sample_report)
    rep.comparison = region_result
    md = render_markdown(rep)
    assert "杭州电商" in md and "深圳硬件" in md
    assert "杭州电商" in render_html(rep)
    assert "杭州电商" in render_dialog(rep)


def test_comparison_empty_payload_is_silent():
    from output import render_markdown
    from formatting import comparison_facts
    assert comparison_facts(None)["empty"] is True
    assert comparison_facts({})["empty"] is True


def test_markdown_section_numbers_are_sequential(sample_report, salary_result):
    import re
    from output import render_markdown
    text = render_markdown(_report_with(sample_report, salary=salary_result))
    nums = re.findall(r"^## ([一二三四五六七八九十]+)、", text, flags=re.MULTILINE)
    assert nums == ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一"][:len(nums)]


def test_html_and_markdown_cover_the_same_specials_in_the_same_order(
        sample_report, salary_result, overtime_result):
    """两种文档的章节粒度本来可以不同（HTML 把正向信号并进维度卡片），
    但专项章节的顺序必须一致，否则对照阅读时会以为看的是两份不同结论。"""
    import re
    from output import render_html, render_markdown
    rep = _report_with(sample_report, salary=salary_result, overtime=overtime_result)
    keys = ("工时与加班", "薪酬核验", "纵向时间线", "横向对比", "人工核查清单", "证据附录")
    md = render_markdown(rep)
    hd = render_html(rep)
    md_order = [k for k in keys if k in md]
    hd_order = [k for k in keys if k in hd]
    assert md_order == hd_order and md_order
    for text, pattern in ((md, r"^## ([一二三四五六七八九十]+)、"),
                          (hd, r"<h2>([一二三四五六七八九十]+)、")):
        nums = re.findall(pattern, text, flags=re.MULTILINE)
        assert nums == ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
                        "十一", "十二", "十三"][:len(nums)], "章节编号断号"


# ---------------------------------------------------------------------------
# 招聘真实性 / 口碑主题（这两节是用户明确点名的要求，键名读错就整节空转）
# ---------------------------------------------------------------------------

@pytest.fixture()
def recruitment_result(sample_evidence):
    import recruitment_authenticity
    return recruitment_authenticity.analyze(
        sample_evidence,
        jd="岗位职责：后端开发。薪资 15-25K·15薪。岗位要求三年经验，周末双休。",
        hr_messages="HR 说先按我们的思路出一版完整投放方案，方案交了再聊薪资。")


@pytest.fixture()
def review_result(sample_evidence):
    import review_sentiment
    return review_sentiment.analyze(sample_evidence)


def test_recruitment_facts_reads_real_analysis_shape(recruitment_result):
    from formatting import recruitment_facts
    facts = recruitment_facts(recruitment_result)
    assert facts["empty"] is False
    titles = [b["title"] for b in facts["blocks"]]
    assert any("HR" in t or "面试官" in t or "行为模式" in t for t in titles), titles
    assert any("落差" in t or "JD" in t for t in titles)


def test_recruitment_no_hit_still_says_not_absence(recruitment_result):
    """没命中模式不等于没发生——这行必须出现在输出里，否则读者会读成"干净"。"""
    import recruitment_authenticity
    from models import Evidence
    from text_analysis import annotate
    from formatting import recruitment_facts
    clean = [annotate(Evidence(company="测试科技有限公司",
                               content="周末双休，年终奖两个月，加班按国家规定支付加班费"))]
    facts = recruitment_facts(recruitment_authenticity.analyze(clean))
    body = " ".join(str(l) for b in facts["blocks"] for l in (b["lines"] or []))
    assert ("不等于" in body) or ("未命中" in body and "留意" in body), body


def test_recruitment_section_renders_in_all_formats(sample_report, recruitment_result):
    from output import render_dialog, render_html, render_markdown
    rep = sample_report
    rep.meta = dict(rep.meta or {})
    rep.meta["recruitment"] = recruitment_result
    md = render_markdown(rep)
    assert "招聘真实性" in md
    assert "招聘真实性" in render_html(rep)
    assert "招聘真实性" in render_dialog(rep, verbose=True)


def test_review_facts_carries_topic_matrix(review_result):
    from formatting import review_facts
    facts = review_facts(review_result)
    assert facts["empty"] is False
    assert facts.get("table"), "交叉矩阵必须渲染成表格"
    assert "主题" in facts["table"]["head"][0]
    titles = [b["title"] for b in facts["blocks"]]
    assert any("口碑" in t or "主题" in t for t in titles)
    assert any("人群" in t or "在职" in t for t in titles)


def test_review_facts_empty_payload_is_silent():
    from formatting import review_facts
    assert review_facts(None)["empty"] is True
    assert review_facts({})["empty"] is True


def test_review_section_renders_in_all_formats(sample_report, review_result):
    from output import render_dialog, render_html, render_markdown
    rep = sample_report
    rep.meta = dict(rep.meta or {})
    rep.meta["reviews"] = review_result
    md = render_markdown(rep)
    assert "口碑" in md
    assert "口碑" in render_html(rep)
    assert "口碑" in render_dialog(rep, verbose=True)
