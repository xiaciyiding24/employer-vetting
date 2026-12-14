"""pytest 全局夹具。

两件事必须在这里做，且顺序在前：
1. 把 scripts/ 加入 sys.path —— 引擎模块平铺在 scripts/ 下，用 `from xxx import` 绝对导入。
2. 把 DATA/EXPORT 目录重定向到会话级临时目录。
   否则测试会把证据台账和报告写进技能包，上传时会被二进制/产物检查拦下。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_ROOT = PROJECT_ROOT / "scripts"
for _path in (SCRIPTS_ROOT, PROJECT_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


@pytest.fixture(scope="session", autouse=True)
def _isolate_artifacts(tmp_path_factory):
    root = tmp_path_factory.mktemp("employer-vetting")
    data_dir = root / "data"
    export_dir = root / "export"
    for path in (data_dir, export_dir):
        path.mkdir(parents=True, exist_ok=True)
    os.environ["EMPLOYER_VETTING_DATA_DIR"] = str(data_dir)
    os.environ["EMPLOYER_VETTING_EXPORT_DIR"] = str(export_dir)
    yield {"data_dir": data_dir, "export_dir": export_dir}
    os.environ.pop("EMPLOYER_VETTING_DATA_DIR", None)
    os.environ.pop("EMPLOYER_VETTING_EXPORT_DIR", None)


@pytest.fixture()
def export_dir():
    from utils import resolve_export_dir
    return resolve_export_dir()


@pytest.fixture()
def sample_evidence():
    from models import Evidence
    from text_analysis import annotate
    rows = [
        ("拖欠工资三个月，投诉到劳动监察也没用", "maimai", "在职员工", True),
        ("全员996，周六也要打卡，没有加班费", "nowcoder", "匿名", False),
        ("要求员工自己签个体户合同，出了事个人全责", "zhihu", "前员工", True),
        ("HR面试要了完整方案，第二天岗位就下架了", "xiaohongshu", "匿名", False),
        ("我们团队不加班，周末双休，年终奖两个月", "kanzhun", "在职员工", True),
        ("从不拖欠工资，加班看项目节奏", "liepin", "匿名", False),
    ]
    out = []
    for i, (text, platform, author, insider) in enumerate(rows):
        out.append(annotate(Evidence(
            company="测试科技有限公司", content=text,
            url="https://%s.com/post/%d" % (platform, i), platform=platform,
            source_type="forum", layer="fetch", author=author, insider=insider,
            published_at="2026-0%d-15" % ((i % 8) + 1),
        )))
    return out


@pytest.fixture()
def sample_report(sample_evidence):
    import risk_scoring
    from models import Company, VettingReport
    from interview_questions import generate
    res = risk_scoring.evaluate(sample_evidence)
    report = VettingReport(
        subject="测试科技有限公司",
        company=Company(name="测试科技有限公司", city="杭州", industry="互联网"),
        question="校招 offer 能不能接",
        total_score=res["total_score"],
        grade=res["grade"]["grade"],
        grade_label=res["grade"]["label"],
        color=res["grade"]["color"],
        advice=res["grade"]["advice"],
        dimensions=res["dimensions"],
        veto_items=res["veto_items"],
        evidence=sample_evidence,
        collection={"fetch": {"maimai": {"status": "ok", "evidence_count": 2},
                              "zhihu": {"status": "blocked",
                                         "reason": "需登录，无稳定公开端点"}}},
    )
    report.interview_questions = generate(report, limit=8)
    report.gaps = ["小红书站内数据需人工核查"]
    report.disclaimers = ["本报告仅陈述事实与出处，不构成法律意见。"]
    return report
