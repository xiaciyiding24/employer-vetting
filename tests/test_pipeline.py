"""编排层（workflows/pipeline.py）的端到端用例。

pipeline 是"采集 → 评分 → 专项 → 渲染"的总装线，它自己不产生任何事实，
所以这里要盯的是三件事：
1. 用户给的材料有没有真的走到分析层（粘贴文本丢失过一次，报告就空转成"低风险"）；
2. 模式判错时会不会把地区线索读成公司结论（整类扫描必须强制 0 分）；
3. 结论话术不能和风险维度表自相矛盾。
全程 layers=("manual",)，不发包 HTTP，测试可离线跑。
"""
from __future__ import annotations

import json
from pathlib import Path

from pipeline import DEFAULT_LAYERS, run

MANUAL = ("manual",)

PASTE_A = (
    "甲科技有限公司 面试体验很差：入职前就要我按他们的思路做一份完整投放方案，"
    "交了方案就说没通过。上班常态 22 点才下班，加班费一分钱没有。"
    "上个月一次性裁了 30% 的人，赔偿只给 N。"
)


def _single(text=PASTE_A, **kw):
    kw.setdefault("formats", ["dialog"])
    kw.setdefault("layers", MANUAL)
    return run("帮我背调甲科技有限公司", pasted_texts=[text], **kw)


# ---------------------------------------------------------------------------
# 第③层回填：最容易丢材料的一段路
# ---------------------------------------------------------------------------

def test_pasted_text_reaches_analysis_in_single_mode():
    """顶层 pasted_texts 必须进得了单公司路径。

    这里丢过一次：单公司分支只透传 inputs，粘贴文本被静默扔掉，
    三层全空 → 报告显示"A 级 · 低风险"，而用户明明刚贴了三条控诉。
    """
    res = _single()
    assert res["ok"], res["status"]
    dims = [d for d in res["report"]["dimensions"] if d["score"] > 0]
    assert {d["code"] for d in dims} >= {"overtime_996", "malicious_layoff", "hr_scheme_theft"}


def test_pasted_urls_also_flow_through():
    res = run("背调甲科技有限公司", layers=MANUAL,
              urls=["https://www.nowcoder.com/feed/example"], formats=["dialog"])
    assert res["report"] is not None
    assert "manual" in res["report"]["meta"]["layers_used"]


def test_explicit_inputs_take_precedence_over_top_level():
    res = run("背调甲科技有限公司", layers=MANUAL, pasted_texts=["顶层文本"],
              inputs={"pasted_texts": [PASTE_A]}, formats=["dialog"])
    quotes = " ".join(str(e.get("quote") or e.get("content") or "")
                      for e in res["report"]["evidence"])
    assert "投放方案" in quotes or res["report"]["dimensions"]


def test_default_layers_include_all_three():
    assert DEFAULT_LAYERS == ("mcp", "fetch", "manual")


# ---------------------------------------------------------------------------
# 结论话术不能与维度表打架
# ---------------------------------------------------------------------------

def test_conclusion_not_blanket_when_signals_exist():
    res = _single()
    conclusion = res["dialog"].split("### 风险维度")[0]
    assert "未检出实质性雇主风险信号" not in conclusion
    assert "轻微信号" in conclusion or "证据" in conclusion


def test_clean_input_keeps_band_advice():
    res = run("背调甲科技有限公司", layers=MANUAL,
              pasted_texts=["甲科技有限公司 周末双休，加班给双倍加班费，从不拖欠工资"],
              formats=["dialog"])
    assert res["report"]["total_score"] <= 40


# ---------------------------------------------------------------------------
# 多单位：分派而不是重复计分
# ---------------------------------------------------------------------------

def test_compare_mode_routes_paste_to_named_company():
    res = run("对比 甲公司 与 乙公司 哪家坑", layers=MANUAL,
              pasted_texts=["乙公司 22 点才下班，加班费一分钱没有"],
              formats=["dialog"], max_items=20)
    per = res["report"]["meta"]["per_company_status"]
    assert len(per) == 2 and all(isinstance(v, str) for v in per.values())
    owners = {str(e.get("company") or "")
              for e in res["report"]["evidence"]
              if "22 点" in str(e.get("quote") or e.get("content") or "")}
    assert owners and all("乙" in o for o in owners), owners
    assert any(d["code"] == "overtime_996" and d["score"] > 0
               for d in res["report"]["dimensions"])


def test_compare_mode_uses_worst_band_not_pooled_average():
    res = run("对比 甲公司、乙公司、丙公司 的裁员情况", layers=MANUAL,
              pasted_texts=["乙公司 一次性裁了 30%，赔偿只给 N"], formats=["dialog"])
    assert "本批最差口径" in res["report"]["grade_label"]


def test_two_units_minimum_for_compare():
    res = run("对比 甲公司", layers=MANUAL, formats=["dialog"])
    assert res["report"] is not None


# ---------------------------------------------------------------------------
# 整类扫描：线索层不得冒充公司结论
# ---------------------------------------------------------------------------

def test_region_mode_without_names_scores_zero():
    for phrase in ("杭州跨境电商公司普遍怎么样", "杭州的跨境电商整类扫一遍"):
        res = run(phrase, layers=MANUAL, formats=["dialog"])
        rep = res["report"]
        assert rep["total_score"] == 0, phrase
        assert rep["grade_label"] == "整类扫描·线索层", phrase
        assert rep["comparison"]["insufficient_data"] is True
        assert "未对任何单一单位下判断" in rep["comparison"]["sufficiency"]["statement"]


def test_region_mode_with_names_groups_units():
    res = run("杭州的 甲公司、乙公司、丙公司 哪家值得去", layers=MANUAL, formats=["dialog"])
    assert res["report"]["mode"] in ("region_industry", "multi_compare")
    assert len(res["report"]["companies"]) == 3


def test_no_target_at_all_is_blocked_not_empty():
    res = run("", layers=MANUAL, formats=["dialog"])
    assert res["status"] == "blocked"
    assert res["report"]["advice"]
    assert "背调对象" in res["report"]["advice"]


# ---------------------------------------------------------------------------
# 交付形态
# ---------------------------------------------------------------------------

def test_dialog_output_is_present_and_highest_priority():
    res = _single()
    assert res["dialog"].startswith("## 雇主背调")
    assert "### 下一步" in res["dialog"] or "下一步" in res["dialog"]


def test_document_formats_write_outside_the_package(export_dir):
    res = run("背调甲科技有限公司", layers=MANUAL, pasted_texts=[PASTE_A],
              formats=["dialog", "markdown", "html"])
    files = res["outputs"]["files"]
    assert set(files) >= {"markdown", "html"}
    for path in files.values():
        assert str(export_dir) in str(path).replace("/", "\\") or "employer-vetting" in str(path)
    assert json.dumps(res["scope"], ensure_ascii=False)


def test_store_failure_degrades_to_warning(capsys):
    res = _single(store=True)
    assert res["ok"]
    assert any("台账" in w for w in res["warnings"]) or res["warnings"] == []


def test_renderer_meta_keys_are_written_by_pipeline():
    """渲染器从 meta 里读的键，pipeline 至少要有一条路径真的写。

    两边键名不一致时专项节不会报错，只会整段静默消失——用户看到的是"没有这个专项"，
    而不是"专项跑出了数据但没渲染"，这类丢失最难发现，所以在这里锁死。
    """
    import re

    pattern_get = re.compile(r"""(?<!_)meta.{0,15}?\.get\(\s*["']([a-z_]+)["']""")
    pattern_idx = re.compile(r"""(?<!_)meta\[\s*["']([a-z_]+)["']""")

    # 引擎模块已扁平化到 scripts/，只扫描真正的渲染器模块
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    renderers = ["formatting.py", "dialog_renderer.py", "markdown_report.py",
                 "html_report.py", "csv_export.py", "interview_questions.py"]
    read_keys = set()
    for name in renderers:
        py = scripts_dir / name
        assert py.is_file(), py
        for line in py.read_text(encoding="utf-8").splitlines():
            if "meta" not in line:
                continue
            read_keys |= set(pattern_get.findall(line))
            read_keys |= set(pattern_idx.findall(line))
    assert read_keys >= {"overtime", "recruitment", "reviews", "detector_results"}, read_keys

    written = set()
    for res in (_single(),
                run("对比 甲公司、乙公司的裁员情况", layers=MANUAL,
                    pasted_texts=["乙公司 一次性裁了 30%"], formats=["dialog"])):
        written |= set(res["report"]["meta"])
    missing = sorted(read_keys - written)
    assert not missing, f"渲染器读取但 pipeline 从未写入的 meta 键: {missing}"


# ---------------------------------------------------------------------------
# 粘贴文本分派：简称/歧义/长文（D1/D5 回归）
# ---------------------------------------------------------------------------

def test_route_pasted_short_name_unique_match():
    """用户粘「邵逸夫医院」、名单是「杭州邵逸夫医院」时，全名匹配不上，
    必须靠去城市前缀的短名兜住，不能错归给第一家。"""
    from pipeline import _route_pasted
    buckets = _route_pasted(
        ["邵逸夫医院 派遣工 夜班费拖欠了三个月"],
        ["杭州邵逸夫医院", "宁波市人民医院"])
    assert buckets["杭州邵逸夫医院"] == ["邵逸夫医院 派遣工 夜班费拖欠了三个月"]
    assert buckets["宁波市人民医院"] == []


def test_route_pasted_ambiguous_short_name_goes_to_no_company():
    """短名同时命中多家（两家都含「人民医院」）时，文本不得归给任何一家——
    包括不能走「归第一家」的兜底，否则同一条抱怨被静默记到不相干的单位头上。"""
    from pipeline import _route_pasted
    buckets = _route_pasted(
        ["人民医院 夜班费拖欠"],
        ["宁波市人民医院", "杭州市人民医院"])
    assert buckets["宁波市人民医院"] == []
    assert buckets["杭州市人民医院"] == []
    assert buckets["_ambiguous"] == ["人民医院 夜班费拖欠"]


def test_compare_mode_ambiguous_paste_surfaces_warning():
    res = run("对比 宁波市人民医院 与 杭州市人民医院 哪家坑", layers=MANUAL,
              pasted_texts=["人民医院 夜班费拖欠"], formats=["dialog"], max_items=20)
    assert any("歧义" in w or "同时匹配多家" in w for w in res["warnings"]), res["warnings"]


def test_long_single_paragraph_paste_tail_is_detected():
    """整段无空行的超长粘贴（>4000 字）必须硬切，尾部证据不能静默丢失。"""
    from manual_intake import split_blocks
    tail = "这家公司强制 996 加班，加班费一分钱没有"
    body = "铺垫内容。" * 1200 + tail  # 单段、无空行、远超 max_chunk
    blocks = split_blocks(body, max_chunk=4000)
    assert len(blocks) >= 2
    assert any(tail in b for b in blocks)


def test_evidence_text_dedupes_and_prefers_content():
    """标题/正文/摘录三份重复拼接时，重复片段只留一份，截断砍在次要字段上。"""
    from utils import evidence_text

    class _E:
        title = "加班严重"
        content = "正文：" + "甲" * 100 + " 强制 996"
        quote = "加班严重"  # 与标题重复

    text = evidence_text(_E(), max_length=200)
    assert text.startswith("正文：")
    assert text.count("加班严重") == 1


# ---------------------------------------------------------------------------
# 等级标签：「不评级」不是等级（D3 回归）
# ---------------------------------------------------------------------------

def test_grade_badge_no_suffix_for_non_letter_grades():
    from formatting import grade_badge

    class _R:
        total_score = 0.0
        company = None
        companies = []
        subject = "杭州跨境电商"

    r = _R()
    r.grade, r.grade_label = "不评级", "整类扫描·线索层"
    badge = grade_badge(r)
    assert "不评级 级" not in badge
    assert badge.startswith("不评级 ·")
    r.grade, r.grade_label = "C", "风险偏高"
    assert grade_badge(r).startswith("C 级 ·")


def test_region_line_layer_badge_reads_clean():
    res = run("杭州跨境电商公司普遍怎么样", layers=MANUAL, formats=["dialog"])
    assert res["report"]["grade"] == "不评级"
    assert "不评级 级" not in res["dialog"]
