"""analysis — 维度专项深挖与横向/纵向对比（扁平聚合层）。

Skill 包只支持两级目录，引擎模块必须平铺在 scripts/ 下；本文件替代原来的
analysis/ 子包，对外暴露与旧版一致的公开 API：

  - core.risk_scoring 负责分数、等级与一票否决；
  - 本层只产出「可核验的结构化事实」与「摆在一起看的对比结果」，不重复打分。

所有模块都是纯函数：输入 Evidence 列表（加显式参数），返回 dict；
不联网、不写文件、不打印。缺数据一律走 insufficient_data + missing，
不用常识或「典型情况」填充数字。导入本模块不读任何数据文件。
"""
from __future__ import annotations

from cross_compare import assess_comparability, compare_companies, compare_region_industry, timeline
from dimension_detectors import NEGATIVE_CODES, detect_all, legal_index
from overtime_analysis import analyze as analyze_overtime
from recruitment_authenticity import analyze as analyze_recruitment
from review_sentiment import analyze as analyze_reviews
from salary_analysis import analyze as analyze_salary
from turnover_analysis import analyze as analyze_turnover

__all__ = [
    "NEGATIVE_CODES",
    "detect_all",
    "analyze_overtime",
    "analyze_salary",
    "analyze_turnover",
    "analyze_recruitment",
    "analyze_reviews",
    "compare_companies",
    "compare_region_industry",
    "timeline",
    "assess_comparability",
    "legal_index",
]
