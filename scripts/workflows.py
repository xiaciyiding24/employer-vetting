"""workflows — 背调流程编排（扁平聚合层）。

scope 负责「这次到底要查什么」（单家 / 整类 / 多家对比），pipeline 负责
「按什么顺序跑、跑完怎么装配成报告」。两层都不产生事实：
分数来自 risk_scoring，事实来自 analysis，证据来自 dispatcher。
本文件替代原来的 workflows/ 子包，公开 API 与旧版一致。
"""
from __future__ import annotations

from pipeline import (
    DEFAULT_LAYERS, build_comparison_report, build_single_report, collect_unit, run,
)
from scope import (
    MODE_COMPARE, MODE_REGION, MODE_SINGLE, Scope, detect_mode, parse, split_company_list,
)

__all__ = [
    "run", "collect_unit", "build_single_report", "build_comparison_report",
    "DEFAULT_LAYERS", "Scope", "parse", "detect_mode", "split_company_list",
    "MODE_SINGLE", "MODE_REGION", "MODE_COMPARE",
]
