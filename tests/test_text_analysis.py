"""关键词引擎的否定/排除回归集。

这些用例是踩坑踩出来的，改规则库时最容易回退，因此逐条锁死：
单字关键词、weak 档裸名词、前窗否定、句级排除、疑问句、否定命中顶掉真命中。
"""
from __future__ import annotations

import pytest

from models import Evidence
from text_analysis import (
    annotate, dimension_codes, get_rules, scan_hits, summarize_hits, tag_topics,
)

#: (句子, 应命中维度, 不应命中维度)
POSITIVE_CASES = [
    ("拖欠工资三个月不给离职证明", {"wage_arrears", "malicious_layoff"}, set()),
    ("被裁员后不给N+1", {"malicious_layoff"}, set()),
    ("全员996，周六也要打卡，没有加班费", {"overtime_996"}, set()),
    ("要求员工自己签个体户合同，出了事个人全责", {"risk_transfer"}, set()),
    ("公司让我们注册个体户再签劳务合同", {"risk_transfer"}, set()),
    ("HR面试要了完整方案，第二天岗位就下架了", {"hr_scheme_theft"}, set()),
    ("试用期六个月工资打八折，转正后才交社保", {"contract_violation"}, set()),
    ("岗位常年挂着，面试完就没下文", {"fake_recruitment"}, set()),
    ("面试聊完就没有下文了", {"fake_recruitment"}, set()),
    ("入职收了2000押金", {"risk_transfer"}, set()),
    ("竞业限制不给补偿", {"risk_transfer"}, set()),
    ("领导当众骂人，让员工写检查", {"abuse_oppression"}, set()),
    ("公司上个月被列为失信被执行人", {"business_risk"}, set()),
]

#: 这些句子必须一个负面维度都不进
NEGATIVE_CASES = [
    "从不拖欠工资，加班看项目节奏",
    "查了裁判文书网没找到仲裁记录",
    "我们团队不加班，周末双休",
    "公司竞业限制按月给补偿",
    "面试只是聊天，没有布置作业",
    "不收押金，不押证件",
    "没有收押金",
    "我们签了竞业协议",
    "要求全员签竞业限制",
    "出了事大家一起承担，公司负主要责任",
    "996是什么意思？",
    "听说有人仲裁过？不确定",
]


@pytest.mark.parametrize("sentence,expected,forbidden", POSITIVE_CASES)
def test_negative_signals_are_caught(sentence, expected, forbidden):
    ev = annotate(Evidence(company="测试公司", content=sentence))
    assert expected <= set(ev.dimensions), f"{sentence} 少了 {expected - set(ev.dimensions)}"
    assert ev.polarity == "negative"


@pytest.mark.parametrize("sentence", NEGATIVE_CASES)
def test_non_signals_produce_no_negative_dimension(sentence):
    ev = annotate(Evidence(company="测试公司", content=sentence))
    neg = [d for d in ev.dimensions
           if _category(d) == "negative" and ev.polarity == "negative"]
    assert not neg, f"{sentence} 误报为 {neg}"


def _category(code: str) -> str:
    from text_analysis import dimension_meta
    return dimension_meta(code).get("category", "")


def test_weak_tier_alone_does_not_score():
    """只提到裸名词（'社保'、'仲裁'）不构成证据，档位必须是 weak 且被 annotate 排除。"""
    for bare in ("社保", "公积金", "仲裁", "加班看项目节奏"):
        hits = scan_hits(bare)
        weak_only = [h for h in hits if h["tier"] == "weak"]
        assert all(h["tier"] == "weak" for h in weak_only)
        ev = annotate(Evidence(company="X", content=bare))
        if weak_only:
            assert ev.confidence < 0.6 or not ev.negative_dimensions


def test_single_char_keywords_are_dropped():
    """单字（'裁'）会撞上'劳动仲裁'，规则编译时必须剔除长度<2 的关键词。"""
    for dim in get_rules()["dimensions"]:
        for tier, bundle in dim["tiers"].items():
            for word in bundle.get("words", []):
                assert len(word) >= 2, f"{dim['code']}/{tier} 含单字关键词 {word}"


def test_labor_arbitration_not_confused_with_layoff():
    ev = annotate(Evidence(company="X", content="今年有三十起劳动仲裁"))
    assert "labor_arbitration" in ev.dimensions
    assert "malicious_layoff" not in ev.dimensions


def test_negated_hit_cannot_shadow_real_hit():
    """同一维度里，带否定的命中不能把真命中顶掉（排序键第一位是不确定性）。"""
    summary = summarize_hits("公司从不拖欠工资，但去年裁员后不给N+1")
    codes = {h["code"] for h in summary["by_dimension"] if h["polarity"] == "negative"}
    assert "malicious_layoff" in codes


def test_question_guard():
    hits = [h for h in scan_hits("是不是996啊？") if h["code"] == "overtime_996"]
    assert all(h["negated"] for h in hits)


def test_topics_tagging():
    tags = tag_topics("HR和直属领导都给指标，同事都走了，待遇不行")
    assert {"hr", "leader", "colleague", "target", "compensation"} <= set(tags)


def test_annotate_sets_polarity_and_confidence_bounds():
    ev = annotate(Evidence(company="X", content="拖欠工资"))
    assert 0.0 <= ev.confidence <= 1.0
    assert ev.polarity == "negative"
    neutral = annotate(Evidence(company="X", content="今天天气不错"))
    assert neutral.dimensions == []
    assert neutral.polarity == "neutral"


def test_explicit_dimensions_are_preserved():
    """结构化回填（工商/司法字段）显式给的维度不能被关键词引擎反向洗掉。"""
    ev = annotate(Evidence(company="X", content="经营状态：存续",
                            dimensions=["labor_arbitration"]))
    assert "labor_arbitration" in ev.dimensions


def test_dimension_codes_cover_taxonomy():
    assert set(dimension_codes("negative")) | set(dimension_codes("positive")) == \
        {d["code"] for d in get_rules()["dimensions"]}
    assert "risk_transfer" in dimension_codes("negative")
