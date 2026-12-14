"""单位类型识别层的测试。

这一层的价值全在"判定纪律"上，所以测试重点不是覆盖率而是两类反向用例：
① 各种单位说法都要能被认出（正向矩阵）；
② 真实主体名不能被当成"一类单位"（浙江大学 ≠ 浙江的大学）——
   误判成集合等于整家漏查，比认不出类型严重得多。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import unit_types as ut
from utils import load_taxonomy

DATA = Path(__file__).resolve().parents[1] / "references" / "unit_types.json"
REQUIRED_TYPE_KEYS = ("code", "name", "short", "family", "category_terms", "recognize",
                      "entity_layers", "employment_layers", "key_risks", "pitfalls",
                      "must_ask", "dimension_notes", "channels", "compare_points",
                      "grade_note")


@pytest.fixture(autouse=True)
def _fresh_asset_cache():
    """识别层是全局缓存的；缺类型骨架一旦漏进后续用例会造成雪崩式假失败。"""
    ut.reset_cache_for_test()
    yield
    ut.reset_cache_for_test()


# ---------------------------------------------------------------------------
# 知识库自身的完整性
# ---------------------------------------------------------------------------

def test_asset_is_well_formed_and_complete():
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    types = payload.get("types") or []
    assert len(types) >= 17, "单位类型覆盖不全（央企/国企/事业/医院/学校/工厂/工作室/私营/小微/外企/合资/金融/机关/社会组织…）"
    codes = [t["code"] for t in types]
    assert len(codes) == len(set(codes))
    for entry in types:
        for key in REQUIRED_TYPE_KEYS:
            assert key in entry, f"{entry.get('code')} 缺字段 {key}"
        assert entry["family"] in ("public", "market", "mixed"), entry["code"]
        assert entry["recognize"].get("keywords") or entry["recognize"].get("name_patterns") \
            or entry["code"] == "unknown", f"{entry['code']} 没有任何识别信号"
        assert entry["channels"], f"{entry['code']} 没有核查渠道"
        assert entry["must_ask"], f"{entry['code']} 没有面谈话术"
        for risk in entry["key_risks"]:
            assert risk.get("signal") and risk.get("check"), entry["code"]


def test_every_dimension_reference_is_real():
    """类型库里引用的维度码必须存在于 risk_taxonomy，否则报告会出现查无此维度的口径。"""
    valid = {d["code"] for d in (load_taxonomy().get("dimensions") or [])}
    payload = json.loads(DATA.read_text(encoding="utf-8"))
    bad = []
    for entry in payload["types"]:
        for key in ("dimension_notes",):
            bad += [(entry["code"], code) for code in entry.get(key) or {} if code not in valid]
        bad += [(entry["code"], r.get("dimension")) for r in entry.get("key_risks") or []
                if r.get("dimension") not in valid]
        bad += [(entry["code"], f"rare:{d}") for d in entry.get("rare_dimensions") or []
                if d not in valid]
    assert not bad, f"unit_types 引用了不存在的维度：{bad}"


def test_asset_quotes_have_no_ascii_double_quotes():
    """JSON 字符串内部一律用「」，防止再次出现引号把结构打断的事故。

    strict=True 顺带拒绝字符串里的裸控制字符；这两类都曾在手改知识库时炸过整个包。
    """
    payload = json.loads(DATA.read_text(encoding="utf-8"), strict=True)

    def strings(node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for k, v in node.items():
                yield str(k)
                yield from strings(v)
        elif isinstance(node, list):
            for v in node:
                yield from strings(v)

    bad = [s for s in strings(payload) if '"' in s]
    assert not bad, f"字段值里仍有裸引号：{bad[:3]}"


def test_missing_asset_degrades_to_unknown_instead_of_crashing(monkeypatch):
    ut.reset_cache_for_test({"types": [], "families": {}})
    monkeypatch.setattr(ut, "load_json_asset", lambda *a, **k: {})
    profile = ut.classify("某某公司")
    assert profile["code"] == ut.UNKNOWN
    assert profile["is_unknown"] is True
    ut.reset_cache_for_test()


# ---------------------------------------------------------------------------
# 正向识别矩阵
# ---------------------------------------------------------------------------

CLASSIFY_CASES = [
    ("中国石油天然气集团有限公司", "central_soe"),
    ("国家电网湖南省电力公司长沙供电公司", "central_soe"),
    ("中铁十一局集团第五工程有限公司", "central_soe"),
    ("城投集团有限公司", "local_soe"),
    ("中共杭州市委组织部", "gov_agency"),
    ("杭州市人力资源和社会保障局", "gov_agency"),
    ("北京市通州区市场监督管理局", "gov_agency"),
    ("某某县教育局", "gov_agency"),
    ("杭州市疾病预防控制中心", "public_institution"),
    ("浙江省工业职业技术学院", "school"),
    ("浙江大学", "school"),
    ("宁波市第一医院", "hospital"),
    ("东莞市第三人民医院", "hospital"),
    ("苏州电子厂厂区", "factory"),
    ("深圳外卖配送站点", "platform_gig"),
    ("三福设计工作室", "startup_studio"),
    ("杭州某科技有限公司", "private_company"),
    ("街角便利店", "micro_business"),
    ("招商银行杭州分行", "financial_institution"),
    ("中国平安人寿保险", "financial_institution"),
    ("浙江省青年企业家研究会", "ngo_association"),
    ("中国狮子联会", "ngo_association"),
    ("博世华域转向系统有限公司", "private_company"),
    ("", "unknown"),
    ("Unknown Consulting LLC", "unknown"),
]


@pytest.mark.parametrize("name,expected", CLASSIFY_CASES)
def test_classify_matrix(name, expected):
    assert ut.classify(name)["code"] == expected, name


def test_explicit_nature_wins_over_name_shape():
    """"XX中心"这种万金油后缀不该压过用户直说的单位性质。"""
    profile = ut.classify("苏州市某中心", nature="中外合资")
    assert profile["code"] == "joint_venture"
    assert profile["confidence"] >= 0.9


def test_industry_word_is_only_a_hint():
    """行业≠性质：只给行业词时结论必须带"未经核验"标记。"""
    profile = ut.classify("某某有限公司", industry="制造业")
    assert profile["code"] in ("factory", "private_company")
    assert any("未经" in f or "待" in f or "推断" in f or "不足" in f
               for f in profile["identity_flags"]), profile["identity_flags"]


def test_state_name_never_asserts_state_ownership():
    """"中国/国字头"只触发穿透提醒，绝不写成"国企"结论。"""
    profile = ut.classify("中国野鸡大学研究会")
    assert any("穿透" in f for f in profile["identity_flags"])
    assert "国有" not in profile["name"] or profile["confidence"] < 0.7


def test_weak_signal_is_marked_for_confirmation():
    profile = ut.classify("幸福烤肉店", industry="")
    assert profile["confidence"] < 0.7
    assert profile["primary_signal"]["kind"] in ("suffix", "keyword", "weak_keyword",
                                                 "name_pattern", "fallback_suffix",
                                                 "industry_hint")


def test_alternatives_carry_conflicting_signals():
    """名称里"中字头 + 有限公司"这类冲突要留在 alternatives 里供报告提示。"""
    profile = ut.classify("中电建环境集团有限公司")
    assert profile["code"] == "central_soe"
    assert any(a["code"] == "private_company" for a in profile["alternatives"])


def test_every_type_is_reachable_and_fleshed_out():
    """每一类都要能靠"用户直说性质"取回完整口径，包括渠道与面谈话术。"""
    for code in ut.known_codes():
        if code == ut.UNKNOWN:
            continue
        profile = ut.classify("", nature=ut.type_meta(code)["short"])
        assert profile["code"] == code, code
        assert profile["employment_layers"] and profile["pitfalls"], code
        assert profile["channels"] and profile["compare_points"], code


# ---------------------------------------------------------------------------
# 分支机构形态
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,form", [
    ("中国石油天然气集团有限公司华东销售分公司", "分公司/办事处"),
    ("杭州某某劳务派遣有限公司苏州办事处", "分公司/办事处"),
    ("招商银行杭州分行", "分支网点"),
    ("宁波市第一医院方桥院区", "院区/分支"),
    ("浙江大学城市学院校区", "校区/分校"),
    ("中铁十一局集团第一工程有限公司西南事业部", "事业部/基地"),
])
def test_branch_forms(name, form):
    assert ut.branch_form(name) == form, name


@pytest.mark.parametrize("name", [
    "杭州市疾病预防控制中心",      # "中心"是主体本身
    "深圳外卖配送站点",            # "站点"是主体本身
    "浙江大学",
])
def test_standalone_entities_are_not_branches(name):
    assert ut.branch_form(name) == "", name


def test_branch_adds_subject_split_flag():
    profile = ut.classify("中国石油天然气集团有限公司华东销售分公司")
    assert profile["is_branch"] is True
    assert any("合同主体" in f and "用工地点" in f for f in profile["identity_flags"])


# ---------------------------------------------------------------------------
# 用工身份
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,term", [
    ("这个岗位是事业编还是备案制", "事业编"),
    ("和劳务派遣公司签合同", "劳务派遣"),
    ("医院规培第三年", "规培"),
    ("骑手是众包身份", "众包"),
    ("说是给期权不折现", "期权"),
    ("个体户挂靠", "个体户"),
])
def test_identity_terms_are_detected(text, term):
    hits = ut.detect_identity(text)
    assert any(h["term"] == term for h in hits), (text, hits)


def test_multiple_identity_hits_are_kept():
    """医院里"备案制 + 规培"同时出现是常态，不能只留一个。"""
    hits = ut.detect_identity("备案制编制，还在规培第二年")
    terms = {h["term"] for h in hits}
    assert {"备案制", "规培"} <= terms


def test_identity_flows_into_profile():
    profile = ut.classify("宁波市第一医院", question="招的是派遣护理还是自有编制")
    assert profile["identity_terms"], "身份词应进入画像，评级口径要绑定身份"


# ---------------------------------------------------------------------------
# 集合说法（整类扫描入口）—— 反向用例是这一层的命门
# ---------------------------------------------------------------------------

CATEGORY_TRUE = [
    ("杭州的事业单位", "杭州"), ("北京的央企", "北京"), ("苏州外资工厂", ""),
    ("成都的三甲医院", "成都"), ("深圳的民办学校", "深圳"), ("市属国企", ""),
    ("央企分公司们", ""), ("各地事业单位", ""), ("外资工厂", ""),
    ("县城的私立学校", ""), ("民营口腔医院", ""), ("苏州工厂", ""),
    ("东莞的电子厂", ""), ("北京的外企", ""), ("上海的创业工作室", "上海"),
    ("乡镇卫生院", ""), ("区属国企", ""), ("三甲医院", ""),
]
CATEGORY_FALSE = [
    ("杭州跨境电商公司", "杭州"),
    ("上海钢联电子商务股份有限公司", ""), ("浙江大学", ""),
    ("大众自动变速箱（天津）有限公司", ""), ("杭州市第三人民医院", "杭州"),
    ("某县教育局", ""), ("中国地质装备集团", ""),
    ("北京中公教育科技股份有限公司", ""), ("深圳市疾病预防控制中心", ""),
    ("广州某某协会", ""), ("上海银行", ""), ("成都华西医院", ""),
    ("杭州网易公司", ""), ("宁波市第二医院", ""), ("北京市朝阳区人民法院", ""),
    ("苏州某某劳务派遣有限公司", ""), ("浙江省人民医院", ""),
    ("北京市第三人民医院", ""), ("深圳市南山区医院", ""),
    ("北京协和医院", ""), ("上海复旦大学", ""), ("中城环境集团", ""),
]


@pytest.mark.parametrize("name,city", CATEGORY_TRUE)
def test_category_phrases(name, city):
    assert ut.looks_like_category(name, city) is True, name


@pytest.mark.parametrize("name,city", CATEGORY_FALSE)
def test_real_entities_are_not_categories(name, city):
    """把真实主体判成集合 = 这一家整轮漏查，比认不出类型严重。"""
    assert ut.looks_like_category(name, city) is False, name


def test_category_hits_and_label():
    hits = ut.category_hits("想了解杭州的事业单位和三甲医院待遇")
    codes = {h["code"] for h in hits}
    assert {"public_institution", "hospital"} <= codes
    assert "事业单位" in ut.category_label(hits)
    assert ut.category_label([]) == ""


def test_category_hits_ignores_unknown():
    assert ut.category_hits("一家普通公司怎么样") == []


# ---------------------------------------------------------------------------
# 维度校准与渠道
# ---------------------------------------------------------------------------

def test_dimension_note_returns_calibration_text():
    profile = ut.classify("杭州市人力资源和社会保障局")
    assert ut.dimension_note(profile, "labor_arbitration")
    assert ut.dimension_note("gov_agency", "labor_arbitration")
    assert ut.dimension_note(profile, "nonexistent_dimension") == ""


def test_rare_dimension_is_flagged():
    """少出现≠干净：报告要对这些维度显式说明口径缺失。"""
    assert ut.is_rare_dimension("gov_agency", "hr_scheme_theft") is True
    assert ut.is_rare_dimension("private_company", "hr_scheme_theft") is False


def test_channels_for_shape_matches_manual_checklist():
    profile = ut.classify("宁波市第一医院")
    items = ut.channels_for(profile, company="宁波市第一医院", city="宁波")
    assert items
    for item in items:
        assert set(("platform", "platform_name", "url", "alt_urls", "category",
                    "queries", "why", "steps", "dimensions", "unit_type_channel",
                    "verify_needed")) <= set(item)
        assert item["unit_type_channel"] is True
        assert item["why"], "渠道必须自带「看什么」，否则清单不可执行"


def test_channels_for_keeps_search_fallback_when_no_deeplink():
    profile = ut.classify("某某街道办事处")
    items = ut.channels_for(profile, company="某某街道办事处", city="杭州")
    assert any(i["url"] for i in items)


def test_playbook_and_catalog():
    book = ut.playbook("central_soe")
    assert book["ok"] is True
    assert book["entity_layers"] and book["must_ask"] and book["grade_note"]
    missing = ut.playbook("no_such_type")
    assert missing["ok"] is False and missing["note"]
    catalog = ut.catalog()
    assert len(catalog) >= 17
    assert {"code", "name", "short", "family", "category_terms"} <= set(catalog[0])


def test_profile_for_accepts_dict_and_company():
    from models import Company

    by_dict = ut.profile_for({"name": "宁波一院", "legal_name": "宁波市第一医院",
                              "city": "宁波"})
    assert by_dict["code"] == "hospital"
    company = Company.parse("宁波市第一医院（宁波）")
    by_object = ut.profile_for(company, question="编外合同")
    assert by_object["code"] == "hospital"
    assert by_object["subject"]


def test_profile_for_flags_short_name_conflict():
    """简称和全称判到不同类时必须留痕，不能静默换成其中一个。"""
    profile = ut.profile_for({"name": "钢联电商", "legal_name": "上海钢联电子商务股份有限公司"})
    assert profile.get("name_conflict") or profile["code"] == ut.classify(
        "上海钢联电子商务股份有限公司")["code"]


# ---------------------------------------------------------------------------
# 与采集层/评分层的接缝（单位类型必须真的走到清单和口径里）
# ---------------------------------------------------------------------------

def test_checklist_carries_unit_type_channels():
    from manual_intake import build_checklist

    plain = build_checklist("宁波市第一医院", city="宁波")
    typed = build_checklist("宁波市第一医院", city="宁波", unit_type="hospital")
    assert any(i.get("unit_type_channel") for i in typed)
    assert not any(i.get("unit_type_channel") for i in plain)
    assert len(typed) >= len(plain)
    # 同一平台同一深链不重复列，清单长了但不会长出两条一样的入口
    keys = [(i["platform"], i["url"]) for i in typed]
    assert len(keys) == len(set(keys))


def test_dispatcher_forwards_unit_type_and_reports_it():
    from dispatcher import collect_evidence

    res = collect_evidence("宁波市第一医院", city="宁波", layers=("manual",),
                           pasted_texts=["医院 夜班 没有夜班费 派遣合同"],
                           unit_type="hospital")
    assert res["unit_type"] == "hospital"
    assert any(i.get("unit_type_channel") for i in res["checklist"])


def test_rare_dimension_warning_explains_the_caliber():
    """机关/事业类"零仲裁"是口径不覆盖，警告里必须带上这句，否则用户读成"没问题"。"""
    from dispatcher import collect_evidence

    res = collect_evidence("某某街道办事处", city="杭州", layers=("manual",),
                           dimensions=["labor_arbitration"], unit_type="gov_agency")
    joined = " ".join(res["warnings"])
    assert "口径提示" in joined, res["warnings"]


def test_unit_type_annotation_never_moves_the_score():
    """评级口径只能加解释，不能改分数——这是这一层的硬约束。"""
    from models import Evidence
    from risk_scoring import evaluate
    from text_analysis import annotate

    def ev(text):
        e = Evidence(company="某某街道办事处", title="t", content=text,
                     url="https://example.com/x", platform="manual", layer="user")
        return annotate(e)

    evidence = [ev("拖欠工资三个月，员工去申请劳动仲裁立案"),
                ev("月休两天，加班没有加班费")]
    generic = evaluate(evidence)
    typed = evaluate(evidence, unit_type="gov_agency")
    assert generic["total_score"] == typed["total_score"]
    assert generic["grade"] == typed["grade"]
    assert typed["unit_calibration"]
    assert any(d.unit_note for d in typed["dimensions"])
    assert not any(d.unit_note for d in generic["dimensions"])


def test_unknown_unit_type_adds_no_notes():
    from risk_scoring import apply_unit_calibration
    assert apply_unit_calibration([], "unknown") == []
    assert apply_unit_calibration([], "") == []


# ---------------------------------------------------------------------------
# 编排与三种输出形态（画像要真的走到用户眼前）
# ---------------------------------------------------------------------------

def _offline_run(text, **kw):
    import pipeline

    kw.setdefault("layers", ("manual",))
    return pipeline.run(text, **kw)


def _report(payload):
    from formatting import as_report

    return as_report(payload)


def test_single_report_puts_unit_profile_in_meta_and_all_forms():
    from output import html_report, markdown_report

    res = _offline_run("背调杭州市第一人民医院，编外合同制夜班待遇怎么样",
                       pasted_texts=["医院 编外 夜班 没有夜班费 绩效只发一半"])
    meta = res["report"]["meta"]
    profile = meta["unit_profile"]
    assert profile["code"] == "hospital"
    assert [t["term"] for t in profile["identity_terms"]] == ["编外"]
    assert meta["unit_calibration"]
    assert "单位类型与口径" in res["dialog"]
    for name, render in (("markdown", markdown_report.render_markdown),
                         ("html", html_report.render_html)):
        body = render(_report(res["report"]))
        assert "单位类型与口径" in body, name
    assert any("口径" in line for line in res["dialog"].splitlines())


def test_comparison_report_carries_per_company_profiles():
    res = _offline_run("对比 宁波市第一医院 和 杭州邵逸夫医院 裁员情况",
                       pasted_texts=["宁波市第一医院 编外 合同到期不续签",
                                     "邵逸夫医院 派遣 夜班费拖欠"])
    profiles = res["report"]["meta"]["unit_profiles"]
    assert [p["company"] for p in profiles] == ["宁波市第一医院", "杭州邵逸夫医院"]
    assert {p["profile"]["code"] for p in profiles} == {"hospital"}
    assert "各单位类型口径" in res["dialog"]


def test_csv_rows_carry_unit_type():
    from csv_export import dimension_rows

    res = _offline_run("背调宁波市第一医院 加班情况",
                       pasted_texts=["宁波市第一医院 长期加班 没有加班费"])
    rows = dimension_rows(_report(res["report"]))
    assert rows and all("宁波市第一医院" in str(r["company"]) for r in rows)
    assert "医院" in rows[0]["unit_type"]


def test_cross_compare_treats_unit_type_as_comparability_field():
    import cross_compare
    from cross_compare import assess_comparability

    same = assess_comparability([{"name": "甲医院", "industry": "医疗", "unit_type": "hospital"},
                                 {"name": "乙医院", "industry": "医疗", "unit_type": "hospital"}])
    mixed = assess_comparability([{"name": "甲医院", "industry": "医疗", "unit_type": "hospital"},
                                  {"name": "乙工厂", "industry": "制造", "unit_type": "factory"}])
    assert "单位类型" not in same["differing_fields"]
    assert "单位类型" in mixed["differing_fields"]



def test_explicit_code_is_a_grounded_signal_not_a_bypass():
    """显式声明类型要按最高权重进信号池，但仍得挂'未经核验'的旗。"""
    profile = ut.classify(name="某某贸易", code="factory")
    assert profile["code"] == "factory" and profile["confidence"] >= 0.8
    assert profile["primary_signal"]["kind"] == "explicit"
    assert any("未经" in flag for flag in profile["identity_flags"])
    # 不认识的代码不许伪造画像
    assert ut.classify(name="某某贸易", code="no_such_type")["code"] == ut.UNKNOWN
