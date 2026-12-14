"""范围解析：模式判定与噪声处理。

判错模式会让整条流水线跑偏（把"对比三家"当单家查），
所以每种模式的边界都要有用例。
"""
from __future__ import annotations

import pytest

from scope import (
    MODE_COMPARE, MODE_REGION, MODE_SINGLE, detect_mode, infer_geo_industry,
    is_collective_phrase, parse, requires_comparison, split_company_list,
)


@pytest.mark.parametrize("text,expected", [
    ("阿里、字节 和 美团 哪家加班最狠", ["阿里", "字节", "美团"]),
    ("对比 蔚来 与 小鹏 的裁员情况", ["蔚来", "小鹏"]),
    ("某某科技有限公司", ["某某科技有限公司"]),
])
def test_split_company_list(text, expected):
    assert split_company_list(text) == expected


def test_split_drops_demonstratives():
    assert split_company_list("这个公司靠谱吗") == []
    assert split_company_list("") == []


def test_single_company_mode():
    scope = parse("帮我背调某某科技有限公司")
    assert scope.mode == MODE_SINGLE
    assert scope.company_names == ["某某科技有限公司"]
    assert not requires_comparison(scope)


def test_compare_mode_from_multiple_names():
    scope = parse("背调 A公司 和 B公司")
    assert scope.mode == MODE_COMPARE
    assert requires_comparison(scope)


def test_region_mode_needs_city_or_industry():
    scope = parse("杭州互联网公司普遍怎么样", city="杭州", industry="互联网")
    assert scope.mode == MODE_REGION
    assert scope.companies == []          # 整类扫描不绑定单一主体
    assert any("整类扫描" in n for n in scope.notes)


def test_explicit_mode_wins():
    scope = parse("背调 甲公司 和 乙公司", mode=MODE_SINGLE)
    assert scope.mode == MODE_SINGLE
    assert len(scope.companies) == 1
    assert any("单家" in n for n in scope.notes)


def test_unknown_mode_string_falls_back_to_detection():
    scope = parse("帮我背调某某科技有限公司", mode="weird")
    assert scope.mode in (MODE_SINGLE, MODE_COMPARE, MODE_REGION)


def test_no_company_extracted_produces_note():
    scope = parse("这个公司靠谱吗")
    assert scope.company_names == []
    assert any("单位名" in n for n in scope.notes)


def test_compare_list_truncated_at_cap():
    many = "、".join(f"测试公司{i}" for i in range(25))
    scope = parse(many)
    assert len(scope.companies) <= 20
    assert any("上限" in n for n in scope.notes)


def test_detect_mode_prefers_compare_over_region():
    verdict = detect_mode("对比 蔚来 与 小鹏 在杭州的行业口碑", ["蔚来", "小鹏"], "杭州", "汽车")
    assert verdict["mode"] == MODE_COMPARE


def test_detect_mode_insufficient_info_falls_back_single():
    assert detect_mode("嗯", [], "", "")["mode"] == MODE_SINGLE


def test_dimensions_and_formats_passed_through():
    scope = parse("帮我背调某某科技", dimensions=["wage_arrears", "overtime_996"],
                  formats=["dialog", "html"])
    assert scope.dimensions == ["wage_arrears", "overtime_996"]
    assert scope.formats == ["dialog", "html"]


def test_formats_default_from_config():
    scope = parse("帮我背调某某科技")
    assert scope.formats  # config.report.default_formats 非空


def test_scope_to_dict_roundtrip():
    scope = parse("帮我背调某某科技有限公司", city="上海")
    payload = scope.to_dict()
    assert payload["mode"] == MODE_SINGLE
    assert payload["companies"][0]["name"] == "某某科技有限公司"


def test_company_objects_accept_dicts_and_companies():
    from models import Company
    scope = parse("背调", companies=[{"name": "甲科技有限公司"}, Company(name="乙科技有限公司")])
    assert scope.company_names == ["甲科技有限公司", "乙科技有限公司"]
    assert scope.mode == MODE_COMPARE


# ---------------------------------------------------------------------------
# 从原话里认"城市 + 行业"：整类扫描的主入口
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,city,industry", [
    ("杭州跨境电商公司普遍怎么样", "杭州", "跨境电商"),
    ("杭州互联网行业整体怎么样", "杭州", "互联网"),
    ("北京教育培训这类公司坑多吗", "北京", "教育培训"),
])
def test_region_mode_from_plain_language(text, city, industry):
    scope = parse(text)
    assert scope.mode == MODE_REGION, (text, scope.mode)
    assert scope.city == city and scope.industry == industry
    assert scope.company_names == []


def test_collective_phrase_detection_is_conservative():
    assert is_collective_phrase("杭州跨境电商公司", "杭州")
    assert is_collective_phrase("互联网行业", "")
    # 带法定后缀的是真实主体，剔掉就等于漏查
    assert not is_collective_phrase("上海钢联电子商务股份有限公司", "上海")
    assert not is_collective_phrase("字节跳动", "")


def test_real_company_keeps_suffix_and_stays_single():
    scope = parse("背调上海钢联电子商务股份有限公司")
    assert scope.mode == MODE_SINGLE
    assert scope.company_names == ["上海钢联电子商务股份有限公司"]
    # 公司名里的"电子"不能被当成行业范围，否则报告口径会跑偏
    assert scope.industry == ""


def test_explicit_params_beat_inference():
    scope = parse("杭州跨境电商公司普遍怎么样", city="深圳", industry="物流")
    assert (scope.city, scope.industry) == ("深圳", "物流")


def test_province_comes_from_city_lookup():
    assert parse("杭州互联网行业整体怎么样").province == "浙江省"


def test_infer_geo_industry_returns_empty_when_unknown():
    assert infer_geo_industry("这家公司靠谱吗") == {"city": "", "province": "", "industry": ""}


# ---------------------------------------------------------------------------
# 单位类型范围：央企/事业单位/医院这类说法既是"一类单位"，也是核查口径
# ---------------------------------------------------------------------------

def test_unit_type_phrase_becomes_category_scan():
    scope = parse("北京的央企")
    assert scope.mode == MODE_REGION
    assert scope.unit_type == "central_soe"
    assert scope.is_category_scan is True
    assert scope.company_names == []


def test_unit_type_scan_keeps_city_and_label():
    scope = parse("杭州的事业单位怎么样")
    assert (scope.city, scope.unit_type) == ("杭州", "public_institution")
    assert "事业单位" in scope.unit_type_label


def test_region_scan_adopts_type_even_without_industry():
    """只说"苏州外资工厂普遍加班"也要把类型口径带进范围，否则扫成"苏州所有单位"。"""
    scope = parse("苏州外资工厂普遍加班情况")
    assert scope.mode == MODE_REGION
    assert scope.unit_type in ("factory", "foreign_enterprise")
    assert scope.unit_type_hits


def test_single_company_does_not_become_a_category():
    for text in ("帮我背调宁波市第一医院", "背调上海钢联电子商务股份有限公司",
                 "某县人民医院编外待遇"):
        scope = parse(text)
        assert scope.mode == MODE_SINGLE, text
        assert scope.unit_type == "", text
        assert scope.is_category_scan is False, text


def test_user_claimed_nature_fills_a_weak_name():
    scope = parse("这家外企加班严重吗", companies=["杭州点点有限公司"])
    assert scope.companies[0].nature == "外企"
    assert scope.mode == MODE_SINGLE


def test_type_word_inside_the_name_is_not_a_claim():
    """公司名自带的"股份有限公司"不能反过来当"用户自述性质"。"""
    scope = parse("背调上海钢联电子商务股份有限公司")
    assert scope.companies[0].nature == ""


def test_explicit_unit_type_param_is_respected():
    scope = parse("帮我看一下", mode=MODE_REGION, unit_type="hospital")
    assert scope.mode == MODE_REGION and scope.unit_type == "hospital"
    assert "医院" in scope.unit_type_label
    assert scope.is_category_scan is True


def test_compare_mode_still_wins_over_category():
    scope = parse("对比 中石化 和 阿里巴巴")
    assert scope.mode == MODE_COMPARE
    assert scope.is_category_scan is False


def test_named_unit_beats_the_region_hint():
    """点名的单位 + "待遇怎么样"仍是单家背调。

    "怎么样"是整类扫描的触发词，但"杭州市第一人民医院"是一家真实主体，
    被触发词带走就等于用户拿不到他要的那一家。
    """
    scope = parse("背调杭州市第一人民医院，编外合同制待遇怎么样")
    assert scope.mode == MODE_SINGLE
    assert scope.company_names == ["杭州市第一人民医院"]
    assert scope.is_category_scan is False


def test_identity_clause_is_not_a_second_company():
    """身份/诉求片段不是单位名，否则凭空多出一家不存在的对比对象。"""
    assert split_company_list("背调中建三局杭州分公司，劳务派遣岗能去吗") == ["中建三局杭州分公司"]
    assert split_company_list("背调杭州市第一人民医院，编外合同制待遇怎么样") == ["杭州市第一人民医院"]


def test_demand_tail_is_cut_from_named_unit():
    assert split_company_list("对比 宁波市第一医院 和 杭州邵逸夫医院 加班情况") == [
        "宁波市第一医院", "杭州邵逸夫医院"]
